# K20 冒烟（手机任务答完 / 被停后端上状态不收口）：任务进入「做完待续 / 结束 / 被停」时，
# ① 任务条（chat.delegated）和「还在做几件」（agent.status.background）不再把它算成在做；② 状态在阶段变化时当场重发；
# ③ 用户在卡上停了任务，发起的对话里留一条隐藏说明，之后助手不再说「还在等你说 go」。
# 跑：uv run pytest tests/test_phone_terminal_state.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

import pytest

from pam.jobs import delegated
from pam.phone import phone_use
from pam.base.tool_api import ToolContext

pytestmark = pytest.mark.asyncio


def _run(app, rid: str, **kw) -> phone_use.Run:
    sid = app.session_store.main_session_id()
    run = phone_use.Run(token=f"t_{rid}", run_id=rid, node_id="phone-1", goal="读一下安卓版本", ctx=ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, **{'params': {}, **kw})
    run.job = asyncio.get_running_loop().create_future()  # 在途：job 没结束
    phone_use.RUNS[run.token] = run
    return run


def _statuses(app, sid="main"):
    return [(e["payload"]["activity"], e["payload"]["background"]) for e in app.bus.since(0, 10000)
            if e["event"] == "agent.status" and e["payload"]["session_id"] == sid]


def _hidden_notes(app, sid="main"):
    rows = app.db.all("SELECT content, meta FROM messages WHERE session_id=? ORDER BY created_at", (sid,))
    return [r["content"] for r in rows if json.loads(r["meta"] or "{}").get("runtime") == "phone_stopped"]


@pytest.fixture(autouse=True)
def _clean():
    yield
    phone_use.RUNS.clear()


async def test_parked_done_task_is_not_listed_as_working(app):
    run = _run(app, "prun_park")
    assert [(x["kind"], x["state"]) for x in delegated.items(app, "main")] == [("phone", "running")]
    assert app.agent.background_count("main") == 1
    assert [r.run_id for r in phone_use.going("main")] == ["prun_park"]
    run.phase = phone_use.PARKED  # 手机已回「做完了」，页面留着等下一句
    assert delegated.items(app, "main") == []
    assert app.agent.background_count("main") == 0
    assert phone_use.going("main") == []  # 停止汇报也不再说「手机上还在做」


async def test_status_is_resent_when_task_parks(app):
    run = _run(app, "prun_resend")
    app.agent.emit_status("main")
    assert _statuses(app)[-1] == ("idle", 1)
    run.phase = phone_use.PARKED
    phone_use._mark(app, run)
    assert _statuses(app)[-1] == ("idle", 0)


async def test_status_is_resent_when_task_ends(app):
    run = _run(app, "prun_end")
    app.agent.emit_status("main")
    assert _statuses(app)[-1] == ("idle", 1)
    run.result = {"ok": True, "outcome": "done", "answer": "Android 11"}
    run.phase = phone_use.ENDED
    phone_use._mark(app, run)
    assert _statuses(app)[-1] == ("idle", 0)
    assert delegated.items(app, "main") == []


async def test_user_stop_leaves_hidden_note_once_and_status_clears(app):
    run = _run(app, "prun_stop")
    app.agent.emit_status("main")
    run.stopping, run.stopped_by, run.stop_why = 1.0, "user", "用户停止"
    run.result = {"ok": False, "outcome": "stopped", "message": "已按要求停下"}
    run.phase = phone_use.ENDED
    phone_use._mark(app, run)
    await asyncio.sleep(0.1)
    notes = _hidden_notes(app)
    assert len(notes) == 1 and "读一下安卓版本" in notes[0]
    assert "没有任何东西在等他说「go」" in notes[0] and "重新用 phone.use run" in notes[0]
    assert _statuses(app)[-1] == ("idle", 0)
    phone_use._mark(app, run)  # 又一次收尾回调：不重复写
    await asyncio.sleep(0.1)
    assert len(_hidden_notes(app)) == 1


async def test_model_requested_stop_writes_no_note(app):
    run = _run(app, "prun_model_stop")
    run.stopping, run.stopped_by = 1.0, "model"  # 模型自己调的 phone.use stop：它知道，不用再说明
    run.result = {"ok": False, "outcome": "stopped", "message": "停了"}
    run.phase = phone_use.ENDED
    phone_use._mark(app, run)
    await asyncio.sleep(0.1)
    assert _hidden_notes(app) == []


async def test_stop_note_waits_for_running_turn(app, monkeypatch):
    run = _run(app, "prun_busy")
    run.stopping, run.stopped_by = 1.0, "user"
    run.result = {"ok": False, "outcome": "stopped", "message": "停了"}
    run.phase = phone_use.ENDED
    busy = {"v": True}
    monkeypatch.setattr(app.agent, "busy", lambda sid: busy["v"])
    phone_use._mark(app, run)
    await asyncio.sleep(0.7)
    assert _hidden_notes(app) == []  # 回合还在跑：不插进工具调用和结果中间
    busy["v"] = False
    await asyncio.sleep(0.8)
    assert len(_hidden_notes(app)) == 1


async def test_stop_note_is_english_when_language_is_english(app):
    app.cfg.language = "en"
    run = _run(app, "prun_en")
    run.stopping, run.stopped_by = 1.0, "user"
    run.result = {"ok": False, "outcome": "stopped", "message": "stopped"}
    run.phase = phone_use.ENDED
    phone_use._mark(app, run)
    await asyncio.sleep(0.1)
    notes = _hidden_notes(app)
    assert len(notes) == 1 and "nothing is waiting for them to say" in notes[0]
