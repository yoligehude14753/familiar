# 停止带来源（M16，Agent.cancel(sid, how=…)）：五种 how（user / follow_up / interrupt / host / handoff）收尾各不相同——
# 作废待批卡、写停止汇报、给输入打 meta.stopped；turn_done 只在 cancelled 时带 how；立即发送 / 清空对话不再多写一条停止汇报；
# 用户点停止时这一轮里用户本人触发的手机任务、浏览器任务一起停（定时 / 主动发起的、别的会话的、别的来源的不受影响；子任务、后台命令、工作流不连带）。
# 全用假模型、假手机运行、假浏览器管理器。
# 跑：uv run pytest tests/test_stop_how.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json
import time

import pytest

from conftest import tool_call
from pam.jobs import delegated
from pam.tools import message as message_tool
from pam.phone import phone_use
from pam.chat import user_input
from pam.base import input_source
from pam.turn.agent import STOP_HOWS
from pam.browser.lease import BrowserTask
from pam.browser.manager import BrowserManager, Entry
from pam.entry.rpc import Rpc
from pam.base.tool_api import ToolContext
from test_delegated import wf_row
from test_stop_report import _last_assistant, email, fake_mail, mt, rpc, wait_pending  # noqa: F401  fixtures

pytestmark = pytest.mark.asyncio


def _draft():
    return tool_call(message_tool.NAME, action="draft", channel="email", to="bob@example.com", subject="周报", body="草稿")


async def _running_turn(app, fake_llm, first=None):
    """起一轮：先做一步（起草，汇报里有内容），第二次调模型时挂住；返回 (turn 的 task, 已挂住的事件)。"""
    fake_llm.push(first or _draft(), "不会到这里")
    gate = asyncio.Event()
    hung = {"n": 0}

    async def hook(messages):
        if len(fake_llm.calls) >= 2 and not hung["n"]:
            hung["n"] = 1
            gate.set()
            await asyncio.sleep(30)

    fake_llm.hook = hook
    r = rpc(app)
    await r.call("chat.stream", {"text": "起草给 bob 的周报"})
    await asyncio.wait_for(gate.wait(), 5)
    return app.agent.turns.task("main")


def _input_meta(app):
    row = app.db.one("SELECT meta FROM messages WHERE session_id='main' AND role='user' ORDER BY created_at LIMIT 1")
    return json.loads(row["meta"] or "{}")


def _stop_reports(app):
    return [m for m in app.db.all("SELECT meta FROM messages WHERE session_id='main' AND role='assistant'") if json.loads(m["meta"] or "{}").get("stop_report")]


def _done_events(app):
    return [e["payload"] for e in app.bus.since(0, 10000) if e["event"] == "delta.turn_done" and e["payload"]["session_id"] == "main"]


# ---------- 五种来源各自的收尾 ----------
@pytest.mark.parametrize("how", STOP_HOWS)
async def test_each_how_closes_the_turn_its_own_way(mt, fake_llm, fake_mail, monkeypatch, how):
    app = mt
    expired = []
    real = app.agent._expire_turn_approvals
    monkeypatch.setattr(app.agent, "_expire_turn_approvals", lambda *a, **k: expired.append(1) or real(*a, **k))
    turn = await _running_turn(app, fake_llm)
    assert app.agent.cancel("main", how=how) is True
    await asyncio.wait({turn})
    fake_llm.hook = None
    assert bool(expired) == (how != "handoff")  # 作废待批卡：除 handoff（写权转走，卡留给接手的那边）都要
    assert bool(_stop_reports(app)) == (how == "user")  # 停止汇报：只有用户自己停
    assert _input_meta(app).get("stopped") is (True if how != "handoff" else None)  # 输入记「被停止」：除 handoff
    done = _done_events(app)[-1]
    assert done["status"] == "cancelled" and done["how"] == how


async def test_user_stop_voids_the_waiting_card_and_reports_it(mt, fake_llm, fake_mail):
    app, r = mt, rpc(mt)
    fake_llm.push(email(), "不会到这里")
    await r.call("chat.stream", {"text": "给 bob 发周报"})
    rows = await wait_pending(app)
    turn = app.agent.turns.task("main")
    app.agent.cancel("main", how="user")
    await asyncio.wait({turn})
    assert app.db.one("SELECT status FROM approvals WHERE approval_id=?", (rows[0]["approval_id"],))["status"] == "timed_out"
    assert "审批卡已作废，没有执行" in _last_assistant(app)["content"]


async def test_handoff_keeps_pending_cards_untouched(mt, fake_llm, fake_mail, monkeypatch):
    """写权转走：收尾既不收卡、也不写汇报、不给输入打记号（卡由接手的那边接着等）。"""
    app = mt
    called = []
    monkeypatch.setattr(app.agent, "_expire_turn_approvals", lambda *a, **k: called.append(1) or [])
    turn = await _running_turn(app, fake_llm)
    app.agent.cancel("main", how="handoff")
    await asyncio.wait({turn})
    fake_llm.hook = None
    assert called == [] and _stop_reports(app) == [] and "stopped" not in _input_meta(app)


async def test_turn_done_carries_how_only_when_cancelled(app, fake_llm):
    fake_llm.push("好的")
    await app.agent.run_turn("你好", session_id="main")
    done = _done_events(app)
    assert done and done[-1]["status"] == "done" and "how" not in done[-1]


async def test_unknown_how_is_refused_and_kv_stop_is_no_longer_read(app, fake_llm):
    """块1（C1-04）：停止来源只认五元组，写错的当场 ValueError；kv stop:<sid> 这条通道已删——
    没人读它、也没人清它，所以往里面写合法值（user）甚至旧版的时间戳，这一轮都照常跑完，那个键原样留着。"""
    with pytest.raises(ValueError):
        app.agent.cancel("main", how="voice")
    started = asyncio.Event()

    async def hook(msgs):
        started.set()
        await asyncio.sleep(0.6)

    fake_llm.hook = hook
    fake_llm.push("慢慢说完")
    t = asyncio.create_task(app.agent.run_turn("慢慢说", session_id="main"))
    await started.wait()
    app.db.kv_set("stop:main", "user")  # 旧通道：以前这会让本轮被停掉
    res = await asyncio.wait_for(t, 5)
    assert res["status"] == "done"  # 没有任何路径读 kv stop：回合不被打断
    assert app.db.kv_get("stop:main") == "user"  # 也没人消费 / 清空它（开轮时清标志那一步一起删了）
    assert app.db.one("SELECT stop_how FROM turns WHERE session_id='main' ORDER BY created_at DESC LIMIT 1")["stop_how"] is None
    app.db.kv_del("stop:main")  # 夹具里不留孤儿键


# ---------- 立即发送 / 清空对话不再多写停止汇报 ----------
async def test_send_now_writes_no_stop_report(mt, fake_llm, fake_mail, monkeypatch):
    from pam.model import concurrency

    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 1)
    app, r = mt, rpc(mt)
    turn = await _running_turn(app, fake_llm)
    ack = await r.call("chat.stream", {"text": "马上要这一条"})
    assert ack["delivery"] == "queue" and ack["queued"] is True
    queued = ack["message_id"]
    fake_llm.push("好，这一条")
    await r.call("chat.queue.send_now", {"message_id": queued})
    await asyncio.wait({turn})
    for _ in range(300):
        if not app.agent.busy("main") and not app.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE session_id='main' AND status IN ('queued','running')"):
            break
        await asyncio.sleep(0.02)
    fake_llm.hook = None
    assert _stop_reports(app) == []
    assert _done_events(app)[0]["how"] == "follow_up"
    assert _input_meta(app).get("stopped") is True  # 被停的那条输入照样记
    assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (queued,))["status"] == "succeeded"


async def test_clear_chat_writes_no_stop_report(mt, fake_llm, fake_mail):
    app, r = mt, rpc(mt)
    turn = await _running_turn(app, fake_llm)
    await r.call("chat.clear", {})
    await asyncio.wait({turn})
    fake_llm.hook = None
    assert _stop_reports(app) == []
    assert _done_events(app)[0]["how"] == "host"


async def test_chat_cancel_replies_with_how_user(app):
    # 块2（C1-04）：回执里多了 stopped / turn_id——有没有停下来、停的是哪一轮由回合账本回答，端上不再假设「返回了就是停了」
    assert (await rpc(app).call("chat.cancel", {"session_id": "main"})) == {"how": "user", "background": 0, "stopped": False, "turn_id": None}


# ---------- 用户点停止：这一轮派出的手机 / 浏览器任务一起停 ----------
class FakeBrowserManager:
    def __init__(self):
        self.entries: dict[str, Entry] = {}
        self.stopped: list[str] = []

    @staticmethod
    def steer_refusal(e: Entry) -> dict | None:  # M46：任务对象问「这个窗口现在收不收话」
        return BrowserManager.steer_refusal(e)

    def add(self, task_id: str, sid: str, title: str, started_by: str) -> Entry:
        task = BrowserTask(task_id=task_id, session_id=sid, title=title, started_by=started_by)
        task.set_status("running")
        e = Entry(task=task, parent_session_id=sid)
        self.entries[task_id] = e
        return e

    async def stop(self, task_id: str, by: str = "user") -> dict:
        e = self.entries[task_id]
        e.task.stopped_by = e.task.stopped_by or by
        e.task.stop()
        self.stopped.append(task_id)
        return {"stopped": True}


@pytest.fixture
def world(app, monkeypatch):
    """假浏览器管理器 + 假手机停止（只记谁被停了）。"""
    app._browser_manager = FakeBrowserManager()
    phone_stops: list[str] = []

    async def fake_stop(app_, run, why, force=False, by="user"):
        run.stopped_by = run.stopped_by or by
        run.stopping = time.time()
        phone_stops.append(run.run_id)
        return {"cancelled": True, "run_id": run.run_id, "status": "stopping"}

    monkeypatch.setattr(phone_use, "stop", fake_stop)
    yield type("W", (), {"mgr": app._browser_manager, "phone_stops": phone_stops})()
    phone_use.RUNS.clear()


def _phone(rid: str, sid: str, started_by: str, goal: str = "读一下安卓版本") -> phone_use.Run:
    run = phone_use.Run(token=f"t_{rid}", run_id=rid, node_id="phone-1", goal=goal, ctx=ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, started_by=started_by, params={})
    run.job = asyncio.get_running_loop().create_future()
    phone_use.RUNS[run.token] = run
    return run


async def test_user_stop_stops_this_turns_phone_and_browser_tasks(app, world):
    mine_p, mine_b = _phone("p1", "main", input_source.USER), world.mgr.add("b1", "main", "查物流", input_source.USER)
    other_session = _phone("p2", "side", input_source.USER)
    assert app.agent.cancel("main", how="user") is True  # 没有回合在跑，也算停了东西
    await asyncio.sleep(0.05)
    assert mine_p.stopped_by == "user" and world.phone_stops == ["p1"]
    assert mine_b.task.stopped_by == "user" and mine_b.task.status == "stopped" and world.mgr.stopped == ["b1"]
    assert other_session.stopped_by is None  # 别的会话不受影响
    assert delegated.items(app, "main") == [] and app.agent.background_count("main") == 0


async def test_scheduled_and_proactive_tasks_keep_running(app, world, fake_llm):
    p_out = _phone("p3", "main", user_input.OUTSIDE)
    b_out = world.mgr.add("b3", "main", "定时看价格", user_input.OUTSIDE)
    p_me = _phone("p4", "main", input_source.USER)
    r = rpc(app)
    got = await r.call("chat.cancel", {"session_id": "main"})
    await asyncio.sleep(0.05)
    assert p_me.stopped_by == "user" and p_out.stopped_by is None and b_out.task.stopped_by is None and b_out.task.status == "running"
    assert {k: got[k] for k in ("how", "background", "stopped")} == {"how": "user", "background": 2, "stopped": True}  # 被一起停掉的不计；没有在跑的回合时 stopped 只由派出去的事算
    assert {x["kind"] for x in delegated.items(app, "main")} == {"phone", "browser"}


@pytest.mark.parametrize("how", ["follow_up", "interrupt", "host", "handoff"])
async def test_other_hows_do_not_cascade(app, world, how):
    p, b = _phone("p5", "main", input_source.USER), world.mgr.add("b5", "main", "查物流", input_source.USER)
    app.agent.cancel("main", how=how)
    await asyncio.sleep(0.05)
    assert p.stopped_by is None and b.task.stopped_by is None and b.task.status == "running" and world.phone_stops == [] and world.mgr.stopped == []


async def test_sub_tasks_commands_and_workflows_are_not_cascaded(app, world):
    wf_row(app, "wf_9")
    app.agent.cancel("main", how="user")
    await asyncio.sleep(0.05)
    assert [x["kind"] for x in delegated.items(app, "main")] == ["workflow"]
    assert app.db.one("SELECT status FROM wf_runs WHERE run_id='wf_9'")["status"] == "running"


async def test_stop_report_lists_each_stopped_phone_and_browser_task(mt, fake_llm, fake_mail, world):
    app = mt
    _phone("p6", "main", input_source.USER, goal="淘宝看猫抓板物流")
    world.mgr.add("b6", "main", "查订单页面", input_source.USER)
    _phone("p7", "main", user_input.OUTSIDE, goal="每天看天气")  # 定时发起的：不停，另列
    world.mgr.add("b7", "main", "盯着价格", user_input.OUTSIDE)
    turn = await _running_turn(app, fake_llm)
    app.agent.cancel("main", how="user")
    await asyncio.wait({turn})
    fake_llm.hook = None
    text = _last_assistant(app)["content"]
    assert "已停：浏览器任务「查订单页面」" in text
    assert "已停：手机任务" in text and "没有跟着停" in text and "盯着价格" in text
    # 还在做的两件和另外没停的一起，由「后台还有 n 件」算进去；被一起停掉的不在里面
    assert "后台还有 2 件在做" in text


async def test_started_by_follows_the_turn_source_not_the_words(app):
    typed = ToolContext(session_id="main", turn={"input_source": user_input.source(user_input.TYPED)}, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    assert delegated.started_by(typed) == input_source.USER
    assert delegated.started_by(ToolContext(session_id="main", origin="schedule", turn={"hidden_input": True}, turn_id=NO_TURN, allow=ALLOW_ALL)) == user_input.OUTSIDE
    assert delegated.started_by(ToolContext(session_id="main", origin="proactive", turn={"hidden_input": True, "input_source": None}, turn_id=NO_TURN, allow=ALLOW_ALL)) == user_input.OUTSIDE
    assert _phone("p8", "main", "").started_by in (input_source.USER, user_input.OUTSIDE)  # 不传就按 ctx 算，不留空


async def test_interrupt_does_not_cancel_phone_photo_uploads_but_user_stop_does(app, monkeypatch):
    """审查 M46-M49-M56 F8：理解条改后重来（how=interrupt）只中止这一轮，派出去的事都不动（原 Agent.interrupt 的语义）；
    原来 cancel() 对任何来源都顺手停掉手机照片上传，interrupt 也把没传完的照片停了。用户点停止仍然停。"""
    from pam.tools import phone as mobile_tools

    sent = []
    monkeypatch.setattr(mobile_tools, "_cancel_upload", lambda app, node_id, uid: sent.append(uid) or asyncio.sleep(0))
    mobile_tools.UPLOADS["main"] = {"up1": "phone-1"}
    app.agent.cancel("main", how="interrupt")
    await asyncio.sleep(0.05)
    assert mobile_tools.UPLOADS.get("main") == {"up1": "phone-1"} and sent == []
    app.db.kv_set("stop:main", None)
    app.agent.cancel("main", how="user")
    await asyncio.sleep(0.05)
    assert "main" not in mobile_tools.UPLOADS and sent == ["up1"]
    app.db.kv_set("stop:main", None)
