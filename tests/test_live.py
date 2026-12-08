"""live: '오늘 진행 중' 카드. 가짜 Claude Code 로그 + 가짜 LLM. 네트워크 없음."""
import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from daybrief import live, progress
from daybrief.render import dashboard

KST = ZoneInfo("Asia/Seoul")
NOW = datetime(2026, 12, 8, 15, 0, tzinfo=KST)


def rec(kind, ts, cwd, sid="s-1", **kw):
    return {"type": kind, "timestamp": ts, "cwd": cwd, "sessionId": sid, **kw}


def user(ts, cwd, text, **kw):
    return rec("user", ts, cwd, message={"role": "user", "content": text}, **kw)


def edit(ts, cwd, path):
    return rec("assistant", ts, cwd, message={"content": [{"type": "tool_use", "name": "Edit",
                                                            "input": {"file_path": path}}]})


class FakeLLM:
    def __init__(self):
        self.calls = 0

    def complete(self, system, user, *, model, max_tokens=1024):
        self.calls += 1
        assert "SO FAR TODAY" in system and model == "cheap-model"
        return f"- 지금까지: 요약 {self.calls}\n- 진행 중: 테스트"


def setup(tmp_path: Path, records: list[dict]):
    rlv = tmp_path / "work" / "RLV"
    rlv.mkdir(parents=True)
    logs = tmp_path / "claude" / "proj"
    logs.mkdir(parents=True)
    (tmp_path / "privacy.yaml").write_text("redact:\n  - 홍길동\n", "utf-8")
    cfg = {"_base_dir": str(tmp_path), "data_dir": "data", "timezone": "Asia/Seoul",
           "llm": {"models": {"cheap": "cheap-model"}}, "dashboard": {"dir": "dashboard"},
           "progress": {"enabled": True, "privacy_file": "privacy.yaml",
                        "projects": [{"name": "RLV", "path": str(rlv)}]}}

    def write(recs):
        (logs / "s.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n", "utf-8")

    write(records)
    return cfg, rlv, tmp_path / "claude", write


def test_today_activity_listed_immediately_and_summarized_once(tmp_path: Path):
    # 2026-12-08 05:00 UTC = 14:00 KST (오늘)
    cfg, rlv, root, write = setup(tmp_path, [])
    recs = [user("2026-12-08T05:00:00Z", str(rlv), "홍길동 교수님 피드백 반영해서 sim 돌려줘"),
            edit("2026-12-08T05:10:00Z", str(rlv), str(rlv / "sim" / "run.py")),
            {"type": "ai-title", "aiTitle": "TVC 시뮬 수정", "sessionId": "s-1"}]
    write(recs)
    llm = FakeLLM()
    assert live.tick(cfg, NOW, llm, claude_root=root) is True
    [it] = live.visible(cfg, NOW.date())
    assert it["project"] == "RLV" and it["is_today"] and it["last_at"] == "14:10"
    assert it["titles"] == ["TVC 시뮬 수정"] and it["files"] == ["sim/run.py"]
    assert "홍길동" not in json.dumps(it, ensure_ascii=False)          # 실명 마스킹
    assert it["summary"].startswith("- 지금까지: 요약 1") and llm.calls == 1
    # 상태 파일은 대시보드 폴더에만, git 동기화되는 data/progress에는 아무것도 안 씀
    assert (tmp_path / "dashboard" / ".live.json").exists() and not (tmp_path / "data" / "progress").exists()

    # 로그가 그대로면 스캔·LLM 없음
    assert live.tick(cfg, NOW + timedelta(minutes=5), llm, claude_root=root) is False and llm.calls == 1

    # 새 활동: 목록은 바로 바뀌지만 요약은 60분이 지나야 다시
    write(recs + [user("2026-12-08T06:10:00Z", str(rlv), "그래프 다시 그려줘")])
    assert live.tick(cfg, NOW + timedelta(minutes=10), llm, claude_root=root) is True
    [it] = live.visible(cfg, NOW.date())
    assert it["requests"][-1] == "그래프 다시 그려줘" and llm.calls == 1 and "요약 1" in it["summary"]
    live.tick(cfg, NOW + timedelta(minutes=61), llm, claude_root=root)
    assert llm.calls == 2 and "요약 2" in live.visible(cfg, NOW.date())[0]["summary"]


def test_yesterday_stays_until_daily_summary_exists(tmp_path: Path):
    cfg, rlv, root, write = setup(tmp_path, [])
    write([user("2026-12-07T05:00:00Z", str(rlv), "어제 작업")])
    live.tick(cfg, NOW, None, claude_root=root)  # LLM 없이도 목록은 올라간다
    [it] = live.visible(cfg, NOW.date())
    assert not it["is_today"] and "summary" not in it
    daily = tmp_path / "data" / "progress" / "RLV" / "daily" / "2026-12-07.md"
    daily.parent.mkdir(parents=True)
    daily.write_text("# RLV 2026-12-07 (일간)\n\n- 한 일: x\n", "utf-8")
    assert live.visible(cfg, NOW.date()) == []  # 완성된 일간 요약이 생기면 그쪽이 보여 준다


def test_llm_failure_keeps_list_and_backs_off(tmp_path: Path):
    cfg, rlv, root, write = setup(tmp_path, [])
    write([user("2026-12-08T05:00:00Z", str(rlv), "작업")])

    class Broken:
        calls = 0

        def complete(self, *a, **k):
            Broken.calls += 1
            raise RuntimeError("credit balance too low")

    assert live.tick(cfg, NOW, Broken(), claude_root=root) is True
    assert live.visible(cfg, NOW.date())[0]["requests"] == ["작업"]
    live.tick(cfg, NOW + timedelta(minutes=5), Broken(), claude_root=root)
    assert Broken.calls == 1  # 한동안 다시 부르지 않는다


def test_daily_scan_still_skips_today_and_keeps_first_messages(tmp_path: Path):
    cfg, rlv, root, write = setup(tmp_path, [])
    write([user(f"2026-12-07T0{i}:00:00Z", str(rlv), f"m{i}") for i in range(5)]
          + [user("2026-12-08T05:00:00Z", str(rlv), "오늘")])
    projects, _ = progress.project_list(cfg)
    head = progress.scan_logs(root, projects, tz=KST, since=NOW.date() - timedelta(days=3), until=NOW.date(),
                              max_messages=2)
    tail = progress.scan_logs(root, projects, tz=KST, since=NOW.date() - timedelta(days=3), until=NOW.date(),
                              max_messages=2, tail=True)
    key = ("RLV", NOW.date() - timedelta(days=1))
    assert list(head) == [key] and head[key].messages == ["m0", "m1"] and tail[key].messages == ["m3", "m4"]


def test_dashboard_shows_live_card_escaped_on_top_of_right_column(tmp_path: Path):
    d = {"date": "2026-12-08", "generated_at": "", "failures": [],
         "entries": [{"item": {"id": "x:n", "source": "x", "kind": "notice", "title": "장학금 신청", "url": "https://e/n",
                               "published_at": None, "body": "", "meta": {"board": "b"}},
                      "judgement": {"item_id": "x:n", "relevant": True, "score": 0.9, "reason": "r", "model": "m"}}]}
    item = {"project": "RLV", "day": "2026-12-08", "is_today": True, "last_at": "14:10", "sessions": 1,
            "n_files": 1, "titles": ["<b>t</b>"], "requests": ["요청"], "files": ["sim/run.py"], "commits": [],
            "summary": "- 지금까지: x", "summary_at": "14:12"}
    daily = {"project": "RLV", "period": "daily", "label": "2026-12-07", "path": str(tmp_path / "x.md"),
             "text": "- 한 일: 어제"}
    out = dashboard.render([d], live_items=[item], progress_rows=[daily])
    assert "RLV · 오늘 14:10까지" in out and "&lt;b&gt;t&lt;/b&gt;" in out and "요약 14:12 기준" in out
    # '프로젝트 진행' 섹션 안, 완성된 일간 요약보다 위. 공지 열 위로 튀어나오지 않는다
    assert out.index("장학금 신청") < out.index("프로젝트 진행") < out.index("RLV · 오늘") < out.index("RLV · 2026-12-07")
    assert "RLV · 오늘" not in dashboard.render([d], progress_rows=[daily])
