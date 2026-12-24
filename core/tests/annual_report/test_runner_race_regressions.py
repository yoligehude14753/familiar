# 年报独立后台：转后台后的推卡顺序 / 最后渲染宽限 / force 绕过解析缓存回归。
from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from pam.annual_report import census, rpc, runner
from pam.jobs import bg as jobs_bg


class _Store:
    def __init__(self):
        self.posted: list[tuple[str, str, dict]] = []
        self.events: list[tuple[str, str]] = []

    def archived(self, sid: str) -> bool:
        return False

    def post_agent_message(self, sid: str, text: str, meta: dict | None = None) -> str:
        mid = f"msg_{len(self.posted) + 1}"
        self.posted.append((sid, text, dict(meta or {})))
        self.events.append(("card", sid))
        return mid


class _Presentations:
    def __init__(self):
        self.cards: dict[str, dict] = {
            "file_1": {"presentation_id": "file_1", "kind": "file", "session_id": None, "message_id": None,
                       "data": {"artifact_id": "art_1"}},
            "wgt_1": {"presentation_id": "wgt_1", "kind": "html_widget", "session_id": None, "message_id": None,
                      "data": {"artifact_id": "art_1", "html": "<html>ok</html>"}},
        }
        self.attached: list[tuple[list[str], str, str]] = []

    def get(self, pid: str) -> dict:
        if pid not in self.cards:
            raise KeyError(pid)
        return self.cards[pid]

    def attach_ids(self, pids: list[str], sid: str, mid: str) -> list[dict]:
        self.attached.append((list(pids), sid, mid))
        return []


class _Turns:
    def __init__(self, turn_id: str | None):
        self.holder_obj = SimpleNamespace(turn_id=turn_id) if turn_id else None

    def holder(self, sid: str):
        return self.holder_obj

    def busy(self, sid: str) -> bool:
        return self.holder_obj is not None


def _app(tmp_path: Path, *, turn_id: str | None = "turn_origin"):
    store = _Store()
    agent = SimpleNamespace(turns=_Turns(turn_id), emit_status=lambda sid: None)
    return SimpleNamespace(
        cfg=SimpleNamespace(data_dir=tmp_path / "data", language="zh"),
        session_store=store,
        presentations=_Presentations(),
        agent=agent,
    )


def _ok_result() -> dict:
    return {
        "ok": True, "year": 2026, "language": "zh", "title": "2026 年度总结",
        "artifact_id": "art_1", "presentation_id": "file_1", "embed_token": "[[card:file_1]]",
        "preview": {"presentation_id": "wgt_1", "embed_token": "[[card:wgt_1]]"},
    }


def _reset(monkeypatch):
    bg = jobs_bg.Bg(None)
    monkeypatch.setattr(jobs_bg, "_current", bg, raising=False)
    monkeypatch.setattr(runner, "_JOBS", {})
    monkeypatch.setattr(runner, "_JOB_TASKS", {})
    monkeypatch.setattr(runner, "_RECENT_JOBS", {})
    return bg


def test_background_card_waits_until_origin_turn_persists_reply(tmp_path, monkeypatch):
    """后台在发起回合结束前完成时，推卡必须等「已转入后台」的回复落盘之后，绝不倒挂到它前面。"""
    _reset(monkeypatch)
    monkeypatch.setattr(runner, "INLINE_WAIT_S", 0.05)
    app = _app(tmp_path, turn_id="turn_origin")
    release = threading.Event()

    def slow_generate(app_, **kw):
        release.wait(5)
        return _ok_result()

    monkeypatch.setattr(rpc, "generate", slow_generate)
    ctx = SimpleNamespace(session_id="ses_race", turn={}, turn_id="turn_origin")

    async def scenario():
        inline, payload = await runner.run_generate(app, ctx, force=True, language=None, exclude=None)
        assert inline is False and payload["background"] is True
        job = runner._find_job(payload["job_id"])
        assert job is not None and job.origin_run_id == "turn_origin"
        release.set()
        for _ in range(300):
            if job.done_event.is_set():
                break
            await asyncio.sleep(0.01)
        assert job.done_event.is_set()
        await asyncio.sleep(0.1)
        assert app.session_store.posted == [], "发起回合还没结束，后台卡片不能抢先发出"

        # 发起回合把「正在重扫」那句回复落库并交还会话
        app.session_store.events.append(("reply", "ses_race"))
        app.agent.turns.holder_obj = None
        for _ in range(300):
            if app.session_store.posted:
                break
            await asyncio.sleep(0.01)
        assert len(app.session_store.posted) == 1
        assert [e[0] for e in app.session_store.events] == ["reply", "card"]

    asyncio.run(scenario())


def test_final_rendering_stage_gets_short_grace_instead_of_hard_detach(tmp_path, monkeypatch):
    """INLINE_WAIT_S 到点时已经进入最后 rendering 阶段：短宽限内完成就当场返回结果，不硬拆成两条消息。"""
    _reset(monkeypatch)
    monkeypatch.setattr(runner, "INLINE_WAIT_S", 0.05)
    monkeypatch.setattr(runner, "FINAL_STAGE_WAIT_S", 2.0)
    app = _app(tmp_path, turn_id="turn_render")

    def rendering_generate(app_, **kw):
        stage_cb = rpc._STAGE_CB.get()
        if stage_cb:
            stage_cb("rendering", "正在生成 5 屏年度总结…")
        time.sleep(0.15)
        return _ok_result()

    monkeypatch.setattr(rpc, "generate", rendering_generate)
    ctx = SimpleNamespace(session_id="ses_render", turn={}, turn_id="turn_render")

    async def scenario():
        inline, payload = await runner.run_generate(app, ctx, force=True, language=None, exclude=None)
        assert inline is True and payload.get("ok") is True
        assert payload.get("background") is not True

    asyncio.run(scenario())


def test_runner_force_true_sets_scan_cache_bypass_for_generate(tmp_path, monkeypatch):
    """force=true 时工作线程里的 rpc.generate 必须处于绕过解析缓存的上下文；普通生成不绕过。"""
    _reset(monkeypatch)
    app = _app(tmp_path)
    seen: list[bool] = []

    def fast_generate(app_, **kw):
        seen.append(census.bypass_cache_enabled())
        return _ok_result()

    monkeypatch.setattr(rpc, "generate", fast_generate)
    ctx = SimpleNamespace(session_id="ses_bypass", turn={}, turn_id="turn_bypass")

    async def scenario():
        for force in (True, False):
            inline, payload = await runner.run_generate(app, ctx, force=force, language=None, exclude=None)
            assert inline is True and payload.get("ok") is True

    asyncio.run(scenario())
    assert seen == [True, False]
