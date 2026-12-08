"""'오늘 진행 중' 카드 (항목 6 보완): 끝난 날만 요약하는 progress와 달리, 오늘(과 아직 일간 요약이 없는 어제)
활동을 몇 분마다 바탕화면에 올린다. daybrief serve의 백그라운드 루프가 tick()을 부른다.

- 상태는 대시보드 폴더(.gitignore)의 .live.json 하나. data/progress/(git 동기화)에는 절대 쓰지 않는다
  → 반쪽짜리 오늘 요약이 일간·주간 요약을 막거나 오염시키지 않는다.
- 즉시 목록(세션 제목·최근 요청·편집 파일·커밋)은 LLM 없이 매 tick.
- 짧은 요약은 저가 모델로, 활동이 바뀌었고 마지막 요약 후 summary_minutes가 지났을 때만 (첫 요약은 바로).
- 원본 로그는 기기 밖으로 나가지 않는다. LLM에는 progress와 같은 마스킹·절단된 활동 기록만.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from daybrief import progress
from daybrief.llm import LLM

log = logging.getLogger("daybrief.live")

STATE_FILE = ".live.json"

LIVE_SYSTEM = """You write a short in-progress log of what a researcher has done SO FAR TODAY on ONE project, in Korean.
The day is not over. Input: their requests to an AI coding assistant (most recent last), files edited,
shell commands, and git commits. Use ONLY this record. Never guess results that are not stated.
Format exactly:
- 지금까지: 2~4개 불릿. 구체적으로 (파일·스크립트 이름은 기록에 있는 그대로)
- 진행 중: 가장 최근 요청들 기준으로 지금 하고 있는 일 한 줄
Do not write personal names, e-mail addresses, keys or tokens even if they appear."""


def settings(cfg: dict[str, Any]) -> dict[str, Any] | None:
    """progress가 켜져 있고 progress.live가 false가 아니면 {minutes, summary_minutes, summarize}."""
    pcfg = cfg.get("progress") or {}
    if not pcfg.get("enabled") or not pcfg.get("projects"):
        return None
    lcfg = pcfg.get("live", {})
    if lcfg is False:
        return None
    lcfg = lcfg if isinstance(lcfg, dict) else {}
    return {"minutes": float(lcfg.get("minutes", 5)), "summary_minutes": float(lcfg.get("summary_minutes", 60)),
            "summarize": bool(lcfg.get("summarize", True))}


def state_path(cfg: dict[str, Any]) -> Path:
    dcfg = cfg.get("dashboard") or {}
    return Path(cfg["_base_dir"]) / dcfg.get("dir", "dashboard") / STATE_FILE


def load(cfg: dict[str, Any]) -> dict[str, Any]:
    try:
        return json.loads(state_path(cfg).read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def write_atomic(path: Path, text: str) -> None:
    """임시 파일에 쓰고 바꿔 끼운다 → 바탕화면이 반쯤 쓴 파일을 읽지 않게.
    Windows에서 읽는 쪽이 파일을 잡고 있어 교체가 막히면 잠시 뒤 다시, 끝내 안 되면 그냥 덮어쓴다."""
    import time

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, "utf-8")
    for _ in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.2)
    path.write_text(text, "utf-8")
    tmp.unlink(missing_ok=True)


def visible(cfg: dict[str, Any], today: date) -> list[dict[str, Any]]:
    """대시보드에 올릴 항목: 오늘, 또는 어제인데 아직 이 기기의 일간 요약이 없는 것.
    상태 파일만 읽는다 (로그 스캔 없음)."""
    out = []
    for it in (load(cfg).get("items") or {}).values():
        try:
            d = date.fromisoformat(it["day"])
        except (KeyError, ValueError):
            continue
        if d == today or (d == today - timedelta(days=1) and not progress.daily_exists(cfg, it["project"], d)):
            out.append({**it, "is_today": d == today})
    return sorted(out, key=lambda it: (not it["is_today"], it["project"]))


def _fingerprint(root: Path, repos: dict[str, list[str]], since: date, tz: ZoneInfo, today: date) -> str:
    """로그 파일(크기·수정 시각)과 git HEAD 기록이 그대로면 다시 스캔하지 않는다."""
    parts = [today.isoformat()]
    if root.exists():
        for f in sorted(root.glob("*/*.jsonl")):
            st = f.stat()
            if datetime.fromtimestamp(st.st_mtime, tz).date() >= since:
                parts.append(f"{f.name}:{st.st_size}:{int(st.st_mtime)}")
    for paths in repos.values():
        for r in paths:
            head = Path(r) / ".git" / "logs" / "HEAD"
            if head.exists():
                parts.append(f"{r}:{int(head.stat().st_mtime)}")
    return hashlib.sha1("|".join(parts).encode()).hexdigest()


def snapshot(cfg: dict[str, Any], now: datetime, *, claude_root: Path | None = None
             ) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """(항목들, 요약 입력 텍스트들). 키는 '프로젝트|날짜'. LLM 호출 없음."""
    projects, repos = progress.project_list(cfg)
    tz = ZoneInfo(cfg["timezone"])
    today = now.astimezone(tz).date()
    terms = progress.load_terms(cfg)  # 실명 마스킹 (일간 요약과 같은 목록)
    acts = progress.scan_logs(claude_root or Path.home() / ".claude" / "projects", projects, tz=tz,
                              since=today - timedelta(days=1), until=today + timedelta(days=1),
                              terms=terms, tail=True)
    items: dict[str, dict[str, Any]] = {}
    texts: dict[str, str] = {}
    for (name, d), act in sorted(acts.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        if d < today and progress.daily_exists(cfg, name, d):
            continue  # 어제 것은 일간 요약이 생기면 그쪽이 보여 준다
        for repo in repos.get(name, []):
            act.commits += progress.git_commits(Path(repo), d, tz, terms)
        if act.empty():
            continue
        key = f"{name}|{d.isoformat()}"
        text = progress.activity_text(act)
        texts[key] = text
        items[key] = {
            "project": name, "day": d.isoformat(), "sessions": len(act.sessions), "titles": act.titles[:8],
            "requests": act.messages[-5:], "files": [p for p, _ in act.files.most_common(8)],
            "n_files": len(act.files), "commits": act.commits[:10],
            "last_at": act.last_at.strftime("%H:%M") if act.last_at else "",
            "sig": hashlib.sha1(text.encode("utf-8")).hexdigest(),
        }
    return items, texts


def _due(item: dict[str, Any], old: dict[str, Any], now: datetime, minutes: float) -> bool:
    if item["sig"] == old.get("summary_sig"):
        return False  # 마지막 요약 이후 활동이 그대로
    if not old.get("summary_ts"):
        return True   # 첫 요약은 바로
    try:
        return now - datetime.fromisoformat(old["summary_ts"]) >= timedelta(minutes=minutes)
    except ValueError:
        return True


def tick(cfg: dict[str, Any], now: datetime, llm: LLM | None, *, claude_root: Path | None = None) -> bool:
    """한 번 갱신. 상태가 바뀌었으면 True (→ 대시보드 다시 쓰기).
    로그·커밋이 그대로이고 밀린 요약이 없으면 스캔하지 않는다."""
    ls = settings(cfg)
    if ls is None:
        return False
    tz = ZoneInfo(cfg["timezone"])
    now = now.astimezone(tz)
    today = now.date()
    _, repos = progress.project_list(cfg)
    root = claude_root or Path.home() / ".claude" / "projects"
    fp = _fingerprint(root, repos, today - timedelta(days=1), tz, today)
    state = load(cfg)
    prev: dict[str, dict[str, Any]] = state.get("items") or {}
    pending = any(it.get("sig") != it.get("summary_sig") for it in prev.values()) and ls["summarize"] and llm
    if state.get("fp") == fp and not pending:
        return False
    items, texts = snapshot(cfg, now, claude_root=claude_root)
    model = ((cfg.get("llm") or {}).get("models") or {}).get("cheap", "claude-haiku-5-5")
    backoff_until = state.get("llm_backoff_until", "")
    for key, it in items.items():
        old = prev.get(key, {})
        for k in ("summary", "summary_at", "summary_ts", "summary_sig"):  # 지난 요약은 새 요약이 나올 때까지 유지
            if k in old:
                it[k] = old[k]
        if not (ls["summarize"] and llm) or not _due(it, old, now, ls["summary_minutes"]):
            continue
        if backoff_until and now.isoformat() < backoff_until:
            continue  # 크레딧 소진 등으로 실패했으면 한동안 다시 부르지 않는다
        try:
            text = llm.complete(LIVE_SYSTEM, texts[key], model=model, max_tokens=600).strip()
        except Exception as e:  # noqa: BLE001 — 요약이 실패해도 즉시 목록은 올린다
            log.warning("live summary failed for %s: %s", key, f"{type(e).__name__}: {e}"[:200])
            backoff_until = (now + timedelta(minutes=ls["summary_minutes"])).isoformat()
            continue
        if text:
            it.update(summary=text, summary_at=now.strftime("%H:%M"), summary_ts=now.isoformat(),
                      summary_sig=it["sig"])
    new_state = {"date": today.isoformat(), "updated": now.strftime("%H:%M"), "fp": fp, "items": items}
    if backoff_until and now.isoformat() < backoff_until:
        new_state["llm_backoff_until"] = backoff_until
    changed = {k: {x: v for x, v in it.items() if x != "summary_ts"} for k, it in items.items()} != \
        {k: {x: v for x, v in it.items() if x != "summary_ts"} for k, it in prev.items()}
    write_atomic(state_path(cfg), json.dumps(new_state, ensure_ascii=False, indent=1))
    return changed or state.get("date") != today.isoformat()
