# 手机冒烟第 2 轮 N-2（任务答案出来后顶栏一直「努力工作中」、对话区「正在思考…」，手动点停止才恢复）的 Core 侧事件序列：
# 根因 = 点手机任务卡上的按钮（「现在可以」）由 chat.option.select 直接送回手机任务、不起主模型回合，端上点选时已乐观进入「回复中」，
# Core 却没有收一句 delta.turn_done；回合本身的收尾（正常结束 / 停止 / 做完待续 / 收尾出错 / 断线后补推）也各锁一条，
# 保证「最后一条状态是 idle、turn_done 一定到」。
# 跑：uv run pytest tests/test_turn_terminal_state.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio

import pytest
from conftest import tool_call

from pam.phone import phone_use
from pam.entry.rpc import Rpc
from pam.base.tool_api import ToolContext

pytestmark = pytest.mark.asyncio


def _seq(app, sid="main"):
    """这个会话的状态 / 回合结束事件，按发出顺序：('status', activity, background) | ('turn_done', status, source)。"""
    out = []
    for e in app.bus.since(0, 10000):
        p = e["payload"]
        if p.get("session_id") != sid:
            continue
        if e["event"] == "agent.status":
            out.append(("status", p["activity"], p["background"]))
        elif e["event"] == "delta.turn_done":
            out.append(("turn_done", p["status"], p.get("source")))
    return out


def _phone_run(app, rid="prun_card"):
    sid = app.session_store.main_session_id()
    run = phone_use.Run(token=f"t_{rid}", run_id=rid, node_id="phone-1", goal="读一下安卓版本", ctx=ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    run.job = asyncio.get_running_loop().create_future()
    phone_use.RUNS[run.token] = run
    return run


@pytest.fixture(autouse=True)
def _clean():
    yield
    phone_use.RUNS.clear()


# ---------- 正常结束 ----------
async def test_normal_turn_ends_with_turn_done_and_idle(app, fake_llm):
    fake_llm.push("好的")
    await app.agent.run_turn("你好", session_id="main")
    seq = _seq(app)
    assert seq[0] == ("status", "working", 0)
    assert ("turn_done", "done", None) in seq
    assert seq[-1] == ("status", "idle", 0)
    assert app.agent.status_of("main")["activity"] == "idle"


# ---------- 停止 ----------
async def test_stopped_turn_ends_with_cancelled_turn_done_and_idle(app, fake_llm):
    gate = asyncio.Event()

    async def hook(msgs):
        gate.set()
        await asyncio.sleep(30)

    fake_llm.hook = hook
    fake_llm.push("不会走到这里")
    turn = asyncio.create_task(app.agent.run_turn("慢一点的事", session_id="main"))
    await asyncio.wait_for(gate.wait(), 5)
    assert app.agent.status_of("main")["activity"] == "working"
    await Rpc(app, background=lambda c: None).call("chat.cancel", {"session_id": "main"}, None)
    await asyncio.wait_for(asyncio.gather(turn, return_exceptions=True), 5)
    seq = _seq(app)
    assert ("turn_done", "cancelled", None) in seq
    assert seq[-1] == ("status", "idle", 0)


# ---------- 做完待续 ----------
async def test_parked_phone_task_leaves_chat_idle_with_no_background(app, fake_llm):
    fake_llm.push("我去手机上看看")
    run = _phone_run(app)
    await app.agent.run_turn("读一下安卓版本", session_id="main")
    run.phase = phone_use.PARKED  # 手机已回「做完了」，页面留着等下一句
    phone_use._mark(app, run)
    assert _seq(app)[-1] == ("status", "idle", 0)
    assert app.agent.status_snapshot() == [{"session_id": "main", "activity": "idle", "background": 0}]


# ---------- 手机任务卡按钮（M49）：和打字同一条路，起一轮主模型；这一轮自己收口，不再手工补发 turn_done ----------
async def test_phone_card_button_goes_through_the_gate_and_card_stays_open_until_acted(app, fake_llm):
    run = _phone_run(app)
    pres = app.presentations.create("option", {"prompt": "要占用你的屏幕，现在可以吗", "options": [{"text": "现在可以", "action": "answer"}, {"text": "先不用", "action": "answer"}],
                                               "phone": {"run_id": run.run_id, "kind": "ask", "ask_id": ""}}, "main")
    fake_llm.responder = lambda m, ro, t: "好的"
    r = Rpc(app, background=asyncio.ensure_future)
    out = await r.call("chat.option.select", {"presentation_id": pres["presentation_id"], "index": 1}, None)
    assert out["text"] == "现在可以" and "phone" not in out
    for _ in range(300):
        if not app.agent.busy("main") and not app.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE status IN ('queued','running')"):
            break
        await asyncio.sleep(0.02)
    seq = _seq(app)
    assert ("turn_done", "done", "phone_card") not in seq  # 不再有手工补的收口
    assert any(x[0] == "turn_done" for x in seq)  # 主模型那一轮自己收口
    assert not app.presentations.get(pres["presentation_id"])["state"].get("selectedText")  # 模型没把动作送进任务：卡还能点


# ---------- 收尾出错也要把「空闲」发出去 ----------
async def test_idle_status_is_sent_even_when_reply_notification_fails(app, fake_llm, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("通知发不出去")

    monkeypatch.setattr(app.session_store, "emit_bot_message", boom)
    fake_llm.push("答案在这里")
    with pytest.raises(RuntimeError):
        await app.agent.run_turn("问个问题", session_id="main")
    seq = _seq(app)
    assert ("turn_done", "done", None) in seq
    assert seq[-1] == ("status", "idle", 0)  # 修之前：emit_bot_message 抛错就跳过最后一次 emit_status，端上挂在「努力工作中」


# ---------- 切后台后重连 ----------
async def test_reconnect_after_missed_events_gets_idle_snapshot_and_replay(app, fake_llm):
    """客户端切后台、连接断了：回合在断线期间结束。重连时 hello_ok.status 是整体快照（idle），带 last_seq 的补推里也有 turn_done 和最后的 idle。"""
    fake_llm.push("开始")
    await app.agent.run_turn("先说一句", session_id="main")
    last_seen = app.bus.last_seq()  # 客户端最后收到的一条
    fake_llm.push("断线期间做完的这一轮")
    await app.agent.run_turn("再说一句", session_id="main")
    missed = [(e["event"], e["payload"].get("activity") or e["payload"].get("status")) for e in app.bus.since(last_seen, 10000)
              if e["event"] in ("agent.status", "delta.turn_done") and e["payload"].get("session_id") == "main"]
    assert missed[0] == ("agent.status", "working") and ("delta.turn_done", "done") in missed and missed[-1] == ("agent.status", "idle")
    assert app.agent.status_snapshot() == [{"session_id": "main", "activity": "idle", "background": 0}]
    rows = (await Rpc(app, background=lambda c: None).call("sessions.list", {}, None))["sessions"]
    assert rows[0]["status"] == "idle"  # 端上的「超时兜底」就是拿 sessions.list 的 status 核对


# ---------- 返回前台：手机任务做完后，进度条的 working 不再残留 ----------
async def test_return_to_foreground_after_phone_task_finishes_shows_idle(app, fake_llm):
    fake_llm.push(tool_call("cron.list"), "查完了：Android 15")
    run = _phone_run(app, "prun_fg")
    await app.agent.run_turn("读一下安卓版本", session_id="main")
    run.result = {"ok": True, "outcome": "done", "answer": "Android 15"}
    run.phase = phone_use.ENDED
    phone_use._mark(app, run)
    await asyncio.sleep(0.05)
    # 手机任务结束后 Core 会起一轮隐藏的交回回合（安静回合，端上不理它的 turn_done），所以最后一条不一定是 status；看最后一条 status 即可，且之后不能再亮 working
    sts = [x for x in _seq(app) if x[0] == "status"]
    assert sts[-1] == ("status", "idle", 0), _seq(app)
    assert ("status", "working", 0) not in sts[1:] and ("status", "working", 1) not in sts[1:], _seq(app)
    assert app.agent.status_of("main") == {"session_id": "main", "activity": "idle", "background": 0}


# ---------- 回合收尾自己出错（非存储错误）：turn_done 仍要到，排着的话仍要接着回 ----------
async def test_turn_done_still_sent_when_close_out_crashes(app, fake_llm, monkeypatch):
    def boom(turn_id):
        raise RuntimeError("收尾里某一步坏了")

    monkeypatch.setattr(app.sentinel, "end_turn", boom)
    fake_llm.push("答案")
    with pytest.raises(RuntimeError):
        await app.agent.run_turn("问个问题", session_id="main")
    seq = _seq(app)
    assert ("turn_done", "error", None) in seq  # 修之前：_close_out 抛错直接跳过 _announce_end，端上一直等不到 turn_done
    assert ("status", "idle", 0) in seq and app.agent.status_of("main")["activity"] == "idle"
    assert not app.agent.busy("main")


async def test_normal_close_out_sends_exactly_one_turn_done(app, fake_llm):
    fake_llm.push("好的")
    res = await app.agent.run_turn("你好", session_id="main")
    assert res["status"] == "done"
    assert [x for x in _seq(app) if x[0] == "turn_done"] == [("turn_done", "done", None)]
