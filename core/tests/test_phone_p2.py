"""手机任务第二批（T-170 卡住收尾的说法）。"""

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin
from pam.phone import phone_card, phone_use
from pam.base.tool_api import ToolContext


def _run(result: dict) -> phone_use.Run:
    run = phone_use.Run(token="t_p2", run_id="prun_p2", node_id="phone-1", goal="看拼多多待收货", ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    run.result = result
    run.phase = phone_use.ENDED
    return run


def test_stuck_result_says_where_and_does_not_invite_blind_retry():
    msg = "在「拼多多 · 订单列表」卡了 5 分钟没有进展，我先收了（停在第 7 步，最后一下是「点 @e3 「待收货」 → no_effect」）"
    v = phone_use._view_body(_run({"ok": False, "outcome": "failed", "stuck": True, "message": msg}))
    assert v["kind"] == "not_done" and v["message"] == msg
    assert "卡住了" in v["note"] and "不要马上原样重发" in v["note"]
    plain = phone_use._view_body(_run({"ok": False, "outcome": "failed", "message": "没做成"}))
    assert "note" not in plain


def test_stuck_line_shows_on_the_card():
    msg = "在「拼多多 · 订单列表」卡了 5 分钟没有进展，我先收了（停在第 7 步）"
    run = _run({"ok": False, "outcome": "failed", "stuck": True, "message": msg})
    card = phone_card.view(None, run)
    assert card["state"] == "not_done" and "订单列表" in card["line"] and "第 7 步" in card["line"]


# ---------- T-174：这一轮发出去的长手机命令也能停 ----------
import asyncio  # noqa: E402

import pytest  # noqa: E402

from pam.tools import phone as mobile_tools
from pam.runtime import shutdown

PHONE = "phone-p2"


@pytest.fixture(autouse=True)
def _clean_uploads():
    """mobile_tools.UPLOADS 是进程级的表（会话 → 上传），同一个 xdist worker 里先跑的别的文件（test_t4_media_chain 的 upload 用例）会在「main」下留一条没收尾的记录，
    这里按「main」精确比较的断言就随分配到哪个 worker、排在谁后面而偶发失败（整批并发下的根因）：每个用例前后都清空。"""
    mobile_tools.UPLOADS.clear()
    yield
    mobile_tools.UPLOADS.clear()


PCMDS = [{"name": n, "timeout_ms": 120_000} for n in
         ("calendar.create", "phone.task", "photos.upload", "photos.upload_status", "photos.upload_cancel")]


def _phone(app, frames: list):
    async def send_(frame):
        frames.append(frame)
    app.nodes.register(PHONE, "测试手机", "android", PCMDS)
    app.nodes.attach(PHONE, send_)


async def _frame(frames: list, typ: str, n: int = 1) -> list[dict]:
    for _ in range(2000):  # 等「帧发出去」这个事件，上限 10 秒只是兜底，不是用例要的时间
        hit = [f for f in frames if f["type"] == typ]
        if len(hit) >= n:
            return hit
        await asyncio.sleep(0.005)
    raise AssertionError(f"没发 {typ}")


@pytest.mark.asyncio
async def test_stopping_the_turn_stops_a_batch_calendar_write_on_the_phone(app, monkeypatch):
    frames: list = []
    _phone(app, frames)
    t = asyncio.ensure_future(app.nodes.invoke(PHONE, "calendar.create", {"events_json": [{"title": "a"}] * 20}))
    inv = (await _frame(frames, "invoke"))[0]
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert [f["id"] for f in await _frame(frames, "invoke.cancel")] == [inv["id"]]

    # 手机任务不走 invoke.cancel（停它走 phone.task.cancel）；Familiar 关停时也不叫手机停
    frames.clear()
    t = asyncio.ensure_future(app.nodes.invoke(PHONE, "phone.task", {"goal": "看看"}))
    await _frame(frames, "invoke")
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    monkeypatch.setattr(shutdown, "stopping", lambda: True)
    t = asyncio.ensure_future(app.nodes.invoke(PHONE, "calendar.create", {}))
    await _frame(frames, "invoke", 2)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    await asyncio.sleep(0.02)
    assert not [f for f in frames if f["type"] == "invoke.cancel"]


async def _answer(app, frames: list, n: int, result: dict) -> None:
    inv = (await _frame(frames, "invoke", n))[n - 1]
    assert app.nodes.resolve(inv["id"], True, result, owner={PHONE})


@pytest.mark.asyncio
async def test_chat_stop_cancels_this_sessions_photo_upload(app):
    frames: list = []
    _phone(app, frames)
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    up = asyncio.ensure_future(mobile_tools._photos(app, ctx, {"action": "upload", "photo_ids": ["11", "12", "13"]}))
    await _answer(app, frames, 1, {"upload_id": "pu_a", "status": "running", "total": 3})
    await up
    assert mobile_tools.UPLOADS["main"] == {"pu_a": PHONE}

    app.agent.cancel("main")
    inv = (await _frame(frames, "invoke", 2))[1]
    assert inv["command"] == "photos.upload_cancel" and inv["params"] == {"upload_id": "pu_a"}
    assert app.nodes.resolve(inv["id"], True, {"upload_id": "pu_a", "status": "stopped", "done": 1, "total": 3}, owner={PHONE})
    assert "main" not in mobile_tools.UPLOADS


@pytest.mark.asyncio
async def test_finished_upload_is_not_cancelled_later(app):
    frames: list = []
    _phone(app, frames)
    ctx = ToolContext(session_id="side-1", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    up = asyncio.ensure_future(mobile_tools._photos(app, ctx, {"action": "upload", "photo_ids": ["21"]}))
    await _answer(app, frames, 1, {"upload_id": "pu_b", "status": "running", "total": 1})
    await up
    st = asyncio.ensure_future(mobile_tools._photos(app, ctx, {"action": "upload_status", "upload_id": "pu_b"}))
    await _answer(app, frames, 2, {"upload_id": "pu_b", "status": "done", "files": [], "resumed": 1})
    await st
    assert "side-1" not in mobile_tools.UPLOADS
    assert mobile_tools.stop_uploads(app, "side-1") == 0


# ---------- T-281：Core 重启 / 手机长断线后手机任务状态如实 ----------
from pam.phone import phone_tasks  # noqa: E402
from pam.mesh.nodes import UNKNOWN, NodeError  # noqa: E402


def _card_row(app, run_id: str, card: dict) -> None:
    app.session_store.add_message("main", "tool", "{}", tool_call_id="call_p2", name="phone.use", meta={"status": "ok", "phone": card})


SAVED = {"run_id": "prun_r", "title": "美团 · 买水", "state": "working", "started_ms": 1000, "steps": [{"n": 1, "text": "打开美团"}],
         "message_id": "msg_a", "tool_call_id": "call_p2", "question": "要哪个？"}


def test_card_of_a_task_that_could_not_be_picked_up_says_interrupted(app):
    phone_tasks.record(app, "prun_r", "phone-1", "main", "chat", "在美团买水", "美团")
    assert phone_card.fresh(app, SAVED)["state"] == "working"  # 账上还在途（手机还没连回来）：照旧
    phone_tasks.update(app, "prun_r", status="interrupted", outcome="interrupted", message="Familiar 重启")
    v = phone_card.fresh(app, SAVED)
    assert v["state"] == "not_done" and v["outcome"] == "interrupted" and v["line"] == phone_card.INTERRUPTED_LINE["zh"]
    assert "question" not in v and v["ended_ms"] > 0 and v["steps"] == SAVED["steps"]


def test_interrupted_card_is_redrawn_live(app, monkeypatch):
    sent = []
    monkeypatch.setattr(app.bus, "emit_ephemeral", lambda t, p: sent.append(p))
    _card_row(app, "prun_r", SAVED)
    phone_tasks.record(app, "prun_r", "phone-1", "main", "chat", "在美团买水", "美团")
    phone_tasks.update(app, "prun_r", status="interrupted", outcome="interrupted", message="Familiar 重启")
    phone_card.redraw(app, phone_tasks.lookup(app, "prun_r"))
    assert sent and sent[0]["tool_call_id"] == "call_p2" and sent[0]["phone"]["state"] == "not_done"
    assert sent[0]["phone"]["outcome"] == "interrupted"


def test_picked_up_task_hangs_back_on_its_original_card(app, monkeypatch):
    sent = []
    monkeypatch.setattr(app.bus, "emit_ephemeral", lambda t, p: sent.append(p))
    _card_row(app, "prun_r", SAVED)
    run = phone_use.Run(token="t_r", run_id="prun_r", node_id="phone-1", goal="在美团买水", ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    assert run.card is None
    assert phone_card.relink(app, run)
    assert run.card == ("msg_a", "call_p2") and sent and sent[-1]["phone"]["run_id"] == "prun_r"
    run2 = phone_use.Run(token="t_x", run_id="prun_none", node_id="phone-1", goal="x", ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    assert not phone_card.relink(app, run2)  # 找不到原来的卡：不乱挂


@pytest.mark.asyncio
async def test_long_disconnect_is_recorded_uncertain_not_failed(app, monkeypatch):
    class Nodes:
        async def invoke(self, *a, **kw):
            raise NodeError("手机断开超过 10 分钟没连回来，结果未知", UNKNOWN)

    monkeypatch.setattr(app, "nodes", Nodes())
    monkeypatch.setattr(phone_use, "finish", lambda app_, run_: None)
    run = phone_use.Run(token="t_u", run_id="prun_u", node_id="phone-1", goal="在美团付款", ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    await phone_use._execute(app, run, {"run_id": "prun_u"})
    assert run.result["outcome"] == phone_use.UNSURE and "不确定" in run.result["message"]
    run.phase = phone_use.ENDED
    v = phone_use._view_body(run)
    assert v["kind"] == "not_done" and "不要对用户说没做成" in v["note"] and "不要直接重做" in v["note"]
    run.stopping = True  # 他自己停的：照旧记停下
    await phone_use._execute(app, run, {"run_id": "prun_u"})
    assert run.result["outcome"] == "stopped"


# ---------- T-228：App 巡视前先问 Core 停没停 ----------
async def test_app_watch_gate_follows_proactive_switch_and_background_pause(app):
    from pam.base import design
    from pam.entry.rpc import Rpc

    saved = dict(design._state)
    rpc = Rpc(app, background=lambda c: None)
    try:
        app.modules.set("proactive", True)
        assert await rpc.call("app_watch.gate", {}) == {"paused": None}
        await rpc.call("proactive.settings.update", {"snooze_until": "2099-01-01T00:00"})
        assert (await rpc.call("app_watch.gate", {}))["paused"] is None  # 暂停主动消息只停打扰，照常巡视
        app.background.set_paused(True)
        assert (await rpc.call("app_watch.gate", {}))["paused"] == "后台暂停中"
        app.background.set_paused(False)
        await rpc.call("proactive.settings.update", {"enabled": False})
        assert (await rpc.call("app_watch.gate", {}))["paused"] == "主动消息关着"
        app.modules.set("proactive", False)
        assert (await rpc.call("app_watch.gate", {}))["paused"] == "主动消息模块关着"
    finally:
        design._state.update(saved)
