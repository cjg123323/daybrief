"""daybrief CLI. run (수집 → 필터 → 요약 → digest JSON + MD + 바탕화면 HTML), render (HTML만 재생성)."""
from __future__ import annotations

import argparse
import json
import sys
import threading
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from daybrief import config as config_mod
from daybrief import http, progress, sync
from daybrief.digest import merge_digest
from daybrief.llm import make_llm
from daybrief.pipeline import filter as flt
from daybrief.render import dashboard, markdown
from daybrief.sources.base import get_source, registered
from daybrief.store import Store


def cmd_run(args: argparse.Namespace) -> int:
    cfg = config_mod.load(args.config)
    base = Path(cfg["_base_dir"])
    data_dir = base / cfg["data_dir"]
    store = Store(data_dir / "daybrief.sqlite")
    # Actions 러너는 UTC → 날짜가 하루 밀리지 않도록 설정 타임존 기준
    now = datetime.now(ZoneInfo(cfg["timezone"]))
    since = now - timedelta(days=cfg["lookback_days"])
    profile = config_mod.profile_text(cfg)
    models = cfg["llm"]["models"]

    items, failures = [], []
    # 작업 스케줄러가 로그온 직후 돌리면 네트워크가 아직 없을 수 있다 → 최대 2분 기다린 뒤 시작
    if not http.wait_for_network():
        print("[net] 2분 기다려도 네트워크 없음 — 그대로 진행", file=sys.stderr)
    do_sync = sync.enabled(cfg) and not args.dry_run
    if do_sync and (err := sync.pull(cfg)):  # 다른 기기의 digest·progress를 먼저 받는다
        failures.append({"source": "sync", "error": err})
        print(f"[sync] {err}", file=sys.stderr)
    for name, scfg in (cfg.get("sources") or {}).items():
        if not scfg.get("enabled") or (args.only and name not in args.only):
            continue
        src = get_source(name)
        if args.where != "all" and src.run_on != args.where:
            continue
        try:
            got = src.fetch(since, scfg)
            print(f"[{name}] {len(got)} items", file=sys.stderr)
            items += got
        except Exception as e:  # noqa: BLE001 — 원칙 7: 소스 하나 실패해도 계속
            failures.append({"source": name, "error": f"{type(e).__name__}: {e}"[:200]})
            print(f"[{name}] FAILED: {e}", file=sys.stderr)

    new = store.new_only(items, record=not args.dry_run) if not args.no_dedupe else items
    cand = flt.prefilter(new, cfg["filter"])
    print(f"new={len(new)} after_prefilter={len(cand)}", file=sys.stderr)
    if args.dry_run:
        # 상태(SQLite)·다이제스트를 쓰지 않는다. 키워드 튜닝용으로 1차 필터 결과만 보여준다.
        print("dry-run: LLM 판정·저장 없음. 1차 필터 통과 항목:", file=sys.stderr)
        for it in cand:
            print(f"  - [{it.source}] {it.title}  {it.url}", file=sys.stderr)
        return 0

    llm_failed = False
    try:
        llm = make_llm(cfg["llm"]["provider"])
        judgements = flt.judge(cand, llm, profile=profile, feedback=store.feedback_examples(),
                               model=models.get("cheap", "claude-haiku-5-5"))
    except Exception as e:  # noqa: BLE001 — 원칙 7: LLM이 죽어도 수집 실패를 브리핑에 띄우고 항목은 다음 실행으로 미룬다
        llm_failed = True
        judgements = []
        msg = f"{type(e).__name__}: {e}"
        if "credit balance" in msg:
            msg = "API 크레딧 소진 (console.anthropic.com → Plans & Billing)"
        failures.append({"source": "llm", "error": msg[:200]})
        n = store.forget_unjudged([it.id for it in cand])
        print(f"[llm] FAILED: {msg[:200]} — {n} items deferred to next run", file=sys.stderr)
    # 배치 일부만 실패(잘림·JSON 아님)해도 판정 못 받은 항목은 '본 적 없음'으로 되돌려 다음 실행에서 재판정
    judged = {j.item_id for j in judgements}
    missing = [it.id for it in cand if it.id not in judged]
    if missing and not llm_failed and not args.no_dedupe:
        print(f"[judge] {store.forget_unjudged(missing)} unjudged items deferred to next run", file=sys.stderr)
    by_id = {it.id: it for it in cand}
    entries = []
    kept = sorted((j for j in judgements
                   if j.relevant and j.score >= flt.threshold_for(cfg["filter"], by_id[j.item_id].kind)),
                  key=lambda j: -j.score)
    n_sum = 0
    for j in judgements:
        store.save_judgement(j)
    for j in kept:
        it = by_id[j.item_id]
        entry = {"item": it.to_dict(), "judgement": asdict(j)}
        if (it.kind == "paper" and j.score >= cfg["filter"]["summarize_threshold"]
                and it.body and n_sum < cfg["filter"]["max_summaries"]):
            try:
                s = flt.summarize(it, llm, profile=profile, model=models.get("smart", "claude-sonnet-5-5"))
                store.save_summary(s)
                entry["summary"] = asdict(s)
                n_sum += 1
            except Exception as e:  # noqa: BLE001 — 요약 실패는 판정 결과를 버릴 이유가 아니다
                failures.append({"source": "llm-summary", "error": f"{type(e).__name__}: {e}"[:200]})
                n_sum = cfg["filter"]["max_summaries"]  # 같은 오류로 반복 호출하지 않음
        entries.append(entry)

    # 항목 6: 프로젝트 진행 요약 (로컬 전용). --only를 줬으면 'progress'가 포함될 때만
    made: list[dict[str, str]] = []
    if (cfg.get("progress") or {}).get("enabled") and args.where != "cloud" \
            and (not args.only or "progress" in args.only):
        try:
            made = progress.update(cfg, make_llm(cfg["llm"]["provider"]), now.date(),
                                   model_daily=models.get("cheap", "claude-haiku-5-5"),
                                   model_period=models.get("smart", "claude-sonnet-5-5"))
            print(f"[progress] {len(made)} summaries written", file=sys.stderr)
        except Exception as e:  # noqa: BLE001 — 원칙 7. 만든 파일은 남고, 못 만든 날은 다음 실행에서 재시도
            msg = f"{type(e).__name__}: {e}"
            if "credit balance" in msg:
                msg = "API 크레딧 소진 (console.anthropic.com → Plans & Billing)"
            failures.append({"source": "progress", "error": msg[:200]})
            llm_failed = True
            print(f"[progress] FAILED: {msg[:200]}", file=sys.stderr)

    today = now.strftime("%Y-%m-%d")
    digest = {"date": today, "generated_at": now.isoformat(),
              "failures": failures, "entries": entries, "progress": made}
    out = data_dir / "digest"
    out.mkdir(parents=True, exist_ok=True)
    json_path = out / f"{today}.json"
    if json_path.exists():  # 같은 날 두 번째 실행: 앞서 찾은 항목을 지우지 않는다
        digest = merge_digest(json.loads(json_path.read_text("utf-8")), digest,
                              rejudged=[j.item_id for j in judgements])
    json_path.write_text(json.dumps(digest, ensure_ascii=False, indent=2), "utf-8")
    (out / f"{today}.md").write_text(markdown.render(digest, library=cfg.get("library")), "utf-8")
    print(f"wrote {out / today}.{{json,md}} ({len(digest['entries'])} entries, {len(entries)} new)", file=sys.stderr)
    print(f"wrote {dashboard.write(cfg)}", file=sys.stderr)
    sync_failed = False
    if do_sync:
        if err := sync.push(cfg, f"daybrief {today} ({sync.device_name()})"):
            sync_failed = True  # 다음 실행의 pull/push가 다시 시도한다
            print(f"[sync] {err}", file=sys.stderr)
        else:
            print("[sync] pushed", file=sys.stderr)
    return 1 if llm_failed or sync_failed else 0  # 작업 스케줄러 '마지막 실행 결과'에 실패가 보이도록


def cmd_render(args: argparse.Namespace) -> int:
    """3단계: 저장된 digest JSON → dashboard/index.html만 다시 생성. 수집·LLM 없음 (스타일 수정 후, 로그온 직후)."""
    cfg = config_mod.load(args.config)
    print(f"wrote {dashboard.write(cfg)}", file=sys.stderr)
    return 0


def cmd_progress(args: argparse.Namespace) -> int:
    """항목 6 점검용: LLM 없이 요약 대상(끝난 날 중 요약이 없는 날)의 활동량을 보여준다.
    --preview면 LLM에 보낼 텍스트(마스킹 후)를 data/logs/progress_preview.txt에 저장. 실제 요약은 `daybrief run`."""
    cfg = config_mod.load(args.config)
    tz = ZoneInfo(cfg["timezone"])
    acts = progress.collect(cfg, datetime.now(tz).date())
    if not (cfg.get("progress") or {}).get("projects"):
        print("progress.projects가 비어 있습니다 (profile.yaml).", file=sys.stderr)
        return 1
    for a in acts:
        print(f"{a.project:12} {a.day}  세션 {len(a.sessions):2}  요청 {len(a.messages):2}  "
              f"파일 {len(a.files):2}  명령 {len(a.commands):2}  커밋 {len(a.commits):2}")
    print(f"요약 대상 {len(acts)}일 (LLM 일간 호출 수와 같음)", file=sys.stderr)
    if args.preview:
        f = Path(cfg["_base_dir"]) / cfg["data_dir"] / "logs" / "progress_preview.txt"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("\n\n==========\n\n".join(progress.activity_text(a) for a in acts), "utf-8")
        print(f"LLM에 보낼 내용(마스킹 후): {f}", file=sys.stderr)
    return 0


def cmd_resolve(args: argparse.Namespace) -> int:
    from daybrief.sources.openalex import resolve_journals

    for line in resolve_journals(Path(args.path), args.mailto):
        print(line)
    print("\n※ verify: true 항목은 이름이 맞는지 확인하고, SJR에서 Q1 여부를 확인한 뒤 verify 줄을 지우세요.")
    return 0


def cmd_init_profile(args: argparse.Namespace) -> int:
    """0단계: 로컬 근거 → profile.proposed.yaml (+ journals.proposed.yaml). 기존 profile.yaml은 건드리지 않음."""
    import yaml

    from daybrief.profiling import collect, synthesize

    roots = [Path(r).expanduser() for r in args.roots]
    out = Path(args.out_dir)
    # daybrief 자체를 다룬 세션(엔진 레포, private 설정 레포)은 연구 근거가 아님
    claude_exclude = [p for p in (collect.engine_root(), out.resolve()) if p]
    privacy: dict = {}
    if args.privacy:
        privacy = yaml.safe_load(Path(args.privacy).read_text(encoding="utf-8")) or {}
    signals, venues = collect.collect_all(
        roots,
        claude_root=Path("/nonexistent") if args.no_claude_logs else None,
        claude_exclude=claude_exclude,
        zotero_db=Path(args.zotero) if args.zotero else None,
        exclude=privacy.get("exclude") or [],
        redact_terms=[str(t) for t in privacy.get("redact") or []],
    )
    counts: dict[str, int] = {}
    for s in signals:
        counts[s.kind] = counts.get(s.kind, 0) + 1
    print(f"signals: {counts}  venues: {len(venues)}", file=sys.stderr)
    out.mkdir(parents=True, exist_ok=True)

    payload, _ = synthesize.build_payload(signals)
    if args.preview:
        f = out / "profile_evidence.preview.txt"
        f.write_text(payload, "utf-8")
        print(f"LLM에 보낼 내용(마스킹 후)을 {f} 에 저장했습니다. 확인 후 --preview 없이 다시 실행하세요.")
        return 0
    if not signals:
        print("근거가 하나도 없습니다. --roots 경로를 확인하세요.", file=sys.stderr)
        return 1

    llm = make_llm(args.provider)
    data = synthesize.synthesize(signals, llm, model=args.model)
    keywords = data.pop("include_keywords", [])
    proposed = {"research": data, "filter": {"include_keywords": keywords}}
    header = ("# init-profile 생성 결과 (제안). 각 주제의 evidence가 실제로 맞는지 확인하고,\n"
              "# uncertain 항목에 답한 뒤 profile.yaml의 research / filter.include_keywords로 옮기세요.\n")
    (out / "profile.proposed.yaml").write_text(
        header + yaml.safe_dump(proposed, allow_unicode=True, sort_keys=False), "utf-8")
    if venues:
        (out / "journals.proposed.yaml").write_text(
            yaml.safe_dump(synthesize.journal_candidates(venues), allow_unicode=True, sort_keys=False), "utf-8")
    print(f"wrote {out / 'profile.proposed.yaml'}" + (" + journals.proposed.yaml" if venues else ""))
    return 0


def cmd_init_journals(args: argparse.Namespace) -> int:
    """0단계 보조: 로컬 PDF → OpenAlex → journals.proposed.yaml. LLM 호출 없음, 네트워크는 OpenAlex만."""
    import yaml

    from daybrief.profiling import journals

    roots = [Path(r).expanduser() for r in args.roots]
    privacy: dict = {}
    if args.privacy:
        privacy = yaml.safe_load(Path(args.privacy).read_text(encoding="utf-8")) or {}
    found, missed = journals.scan(roots, exclude=privacy.get("exclude") or [], mailto=args.mailto)
    print(f"resolved {len(found)} pdfs, unresolved {len(missed)}", file=sys.stderr)
    for m in missed:
        print(f"  unresolved: {m}", file=sys.stderr)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    data = journals.propose(found)
    (out / "journals.proposed.yaml").write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), "utf-8")
    print(f"wrote {out / 'journals.proposed.yaml'} ({len(data['journals'])} venues)")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    """바탕화면 '저장' 버튼용 로컬 서버 (127.0.0.1) + '진행 중' 카드 갱신 루프.
    로그온 시 작업 스케줄러가 띄운다 (install_windows.ps1)."""
    import logging

    from daybrief import serve

    cfg = config_mod.load(args.config)
    log_dir = Path(cfg["_base_dir"]) / cfg["data_dir"] / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [logging.FileHandler(log_dir / "serve.log", encoding="utf-8")]
    if sys.stderr is not None:  # pythonw(창 없이 실행)에는 stderr가 없다
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)
    srv = serve.make_server(cfg, args.port)
    logging.getLogger("daybrief.serve").info("listening on http://127.0.0.1:%d", srv.server_address[1])
    stop = threading.Event()
    threading.Thread(target=_live_loop, args=(args.config, stop), daemon=True, name="live").start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
    return 0


def _live_loop(config_path: str, stop: threading.Event) -> None:
    """'진행 중' 카드 갱신 (live.py). 설정은 매번 다시 읽는다 (서버는 며칠씩 떠 있으므로).
    실패해도 서버는 계속 돈다."""
    import logging

    from daybrief import live

    log = logging.getLogger("daybrief.live")
    log.info("live loop started")
    llm = None
    while True:
        wait = 300.0
        try:
            cfg = config_mod.load(config_path)
            ls = live.settings(cfg)
            if ls is not None:
                wait = max(60.0, ls["minutes"] * 60)
                if llm is None and ls["summarize"]:
                    try:
                        llm = make_llm(cfg["llm"]["provider"])
                    except Exception as e:  # noqa: BLE001 — SDK·키가 없으면 요약 없이 목록만
                        log.warning("live: LLM unavailable (%s) — list only", type(e).__name__)
                now = datetime.now(ZoneInfo(cfg["timezone"]))
                if live.tick(cfg, now, llm if ls["summarize"] else None):
                    dashboard.write(cfg)
                    log.info("live: dashboard updated")
        except Exception:  # noqa: BLE001
            log.exception("live tick failed")
        if stop.wait(wait):
            return


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="daybrief")
    sub = p.add_subparsers(dest="cmd", required=True)
    ip = sub.add_parser("init-profile", help="0단계: 로컬 파일 근거로 연구 프로필 제안 생성")
    ip.add_argument("--roots", nargs="+", required=True, help="연구 폴더들 (git 레포, 논문 PDF, .bib가 있는 곳)")
    ip.add_argument("--out-dir", default=".")
    ip.add_argument("--zotero", help="zotero.sqlite 경로 (기본: ~/Zotero/zotero.sqlite)")
    ip.add_argument("--no-claude-logs", action="store_true", help="Claude Code 세션 로그 제외")
    ip.add_argument("--privacy", help="제외 경로(exclude glob)·마스킹 이름(redact) YAML. 개인 레포에 둘 것")
    ip.add_argument("--preview", action="store_true", help="LLM 호출 없이 전송될 내용만 파일로 저장")
    ip.add_argument("--provider", default="anthropic")
    ip.add_argument("--model", default="claude-sonnet-5-5")
    ip.set_defaults(func=cmd_init_profile)
    ij = sub.add_parser("init-journals",
                        help="0단계 보조: 로컬 PDF를 OpenAlex로 조회해 저널 후보 생성 (Zotero 없을 때)")
    ij.add_argument("--roots", nargs="+", required=True)
    ij.add_argument("--out-dir", default=".")
    ij.add_argument("--privacy", help="init-profile과 같은 privacy YAML (exclude만 적용)")
    ij.add_argument("--mailto", help="OpenAlex polite pool용 메일 (선택)")
    ij.set_defaults(func=cmd_init_journals)
    r = sub.add_parser("run", help="수집 → 필터 → 요약 → digest")
    r.add_argument("--config", required=True)
    r.add_argument("--only", nargs="*", help="특정 소스만")
    r.add_argument("--where", choices=["all", "cloud", "local"], default="all")
    r.add_argument("--dry-run", action="store_true", help="LLM 호출 없이")
    r.add_argument("--no-dedupe", action="store_true", help="이미 본 항목도 다시 처리")
    r.set_defaults(func=cmd_run)
    pg = sub.add_parser("progress", help="진행 요약 대상 점검 (LLM 없음). 실제 요약은 run이 만든다")
    pg.add_argument("--config", required=True)
    pg.add_argument("--preview", action="store_true", help="LLM에 보낼 텍스트를 data/logs/에 저장")
    pg.set_defaults(func=cmd_progress)
    rd = sub.add_parser("render", help="저장된 digest JSON으로 바탕화면 HTML만 재생성 (LLM·네트워크 없음)")
    rd.add_argument("--config", required=True)
    rd.set_defaults(func=cmd_render)
    sv = sub.add_parser("serve", help="바탕화면 논문 '저장' 버튼용 로컬 서버 (127.0.0.1)")
    sv.add_argument("--config", required=True)
    sv.add_argument("--port", type=int, help="기본: profile.yaml의 save.port (8765)")
    sv.set_defaults(func=cmd_serve)
    jr = sub.add_parser("resolve-journals", help="journals.yaml의 빈 ISSN을 OpenAlex로 채움")
    jr.add_argument("path")
    jr.add_argument("--mailto")
    jr.set_defaults(func=cmd_resolve)
    s = sub.add_parser("sources", help="등록된 소스 목록")
    s.set_defaults(func=lambda a: print("\n".join(registered())) or 0)
    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
