# 手机队头不被「没人能答的问句」占死（11-19 prun_526b0）：占屏同意问句无人应答 5 分钟收为 needs_user 放队头；RPC 上限不短于等待；
# 手机断线后挂着的问句到点判定；同意卡建在用户看得到的对话、通知带真实消息 id；「现在可以」送给正在等回答的那件；后台屏黑后改主屏重排并完成。
# 跑：uv run pytest tests/test_phone_queue_head.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio

import pytest

from pam.base import limits
from pam.base.tool_api import ToolContext
from pam.jobs import task_steer
from pam.phone import phone_center, phone_tasks, phone_use
from pam.store.events import BOT_MESSAGE

from test_phone_center import NEW, Phone, done, drain, on, rpc, until, use  # noqa: F401

pytestmark = pytest.mark.asyncio
EXCLUSIVE = {"sdk": 35, "low_ram": False, "user_max": 2, "exclusive": True, "pausable": True}
CONSENT = ["现在可以", "等我用完再做"]


def _asker(options, answers=None, key="a1"):
    async def script(ph, params):
        r = await ph.call("phone.task.ask", {"run_token": params["run_token"], "kind": "ask", "question": "要占用你的屏幕，现在可以吗？", "options": options, "ask_key": key})
        if answers is not None:
            answers.append(r)
        if r.get("stop"):
            await asyncio.Event().wait()
        return done("好了")
    return script


def _phone(on, monkeypatch, scripts):
    ph = Phone(rpc(on), scripts, cmds=NEW, parallel=EXCLUSIVE)
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    return ph


def _hidden(on):
    """主动核实的执行会话：kind=task，parent_id 是任务 id 不是会话（所以 visible_session 以前找不到可见会话——F20 的结构原因）。"""
    return on.session_store.new_session("task", title="主动核实：查票", context={"proactive_work": "work_1"})


async def _run(on, sid, goal, **kw):
    out = await use(on)(on, ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": goal, **kw})
    return phone_use._by_id(out["run_id"])


async def test_unanswered_consent_ask_frees_the_head(on, monkeypatch):
    monkeypatch.setattr(phone_use, "CONSENT_ASK_WAIT_S", 0.15)
    _phone(on, monkeypatch, {"12306": _asker(CONSENT), "淘宝": lambda ph, p: _done()})
    head = await _run(on, "main", "12306查票")
    nxt = await _run(on, "ses_b", "淘宝看物流")
    assert await until(lambda: head.phase == phone_center.WAITING_USER) and nxt.phase == phone_center.QUEUED
    assert await until(lambda: head.terminal)
    assert head.result["outcome"] == "needs_user" and "现在可以" in head.result["message"]
    row = phone_tasks.lookup(on, head.run_id)
    assert row["status"] == "failed" and row["reason_code"] == "needs_user" and row["ended_at"]
    assert await until(lambda: nxt.phase != phone_center.QUEUED)  # 队头放了，后面的开始


async def _done():
    return done("好了")


async def test_ordinary_question_is_not_cut_by_the_consent_limit(on, monkeypatch):
    monkeypatch.setattr(phone_use, "CONSENT_ASK_WAIT_S", 0.1)
    _phone(on, monkeypatch, {"美团": _asker(["甲店", "乙店"], key="s1")})
    run = await _run(on, "main", "美团买水")
    assert await until(lambda: run.phase == phone_center.WAITING_USER)
    await asyncio.sleep(0.4)
    assert run.phase == phone_center.WAITING_USER and not run.terminal
    run.inbox.pending.future.cancel()


async def test_rpc_limit_is_not_shorter_than_core_waits(on):
    routes = {r.name: r for r in phone_use.routes(on)}
    ask_wait = max(phone_use.ASK_WAIT_S, phone_use.HANDOVER_WAIT_S, phone_use.PARK_S) + phone_use.REPLY_MARGIN_S
    appr_wait = max(on.sentinel.timeout_for(True), on.sentinel.timeout_for(False)) + phone_use.REPLY_MARGIN_S
    assert limits.route_limits(routes["phone.task.ask"])[0] >= ask_wait
    assert limits.route_limits(routes["phone.task.approve"])[0] >= appr_wait


async def test_dropped_ask_connection_is_judged_without_waiting_for_the_ask_timeout(on, monkeypatch):
    monkeypatch.setattr(phone_use, "ASK_REATTACH_S", 0.15)
    ph = _phone(on, monkeypatch, {"美团": _hang})
    run = await _run(on, "main", "美团买水")
    call = asyncio.ensure_future(ph.call("phone.task.ask", {"run_token": run.token, "kind": "ask", "question": "选哪家？", "options": ["甲店", "乙店"], "ask_key": "k1"}))
    assert await until(lambda: run.phase == phone_center.WAITING_USER)
    call.cancel()  # 手机的连接断了：这条请求没了，问还挂着
    assert await until(lambda: run.terminal)
    assert run.result["outcome"] == phone_use.UNSURE
    assert phone_tasks.lookup(on, run.run_id)["status"] != "running"


async def test_reconnected_ask_with_same_key_keeps_waiting(on, monkeypatch):
    monkeypatch.setattr(phone_use, "ASK_REATTACH_S", 0.2)
    ph = _phone(on, monkeypatch, {"美团": _hang})
    run = await _run(on, "main", "美团买水")
    args = {"run_token": run.token, "kind": "ask", "question": "选哪家？", "options": ["甲店", "乙店"], "ask_key": "k1"}
    call = asyncio.ensure_future(ph.call("phone.task.ask", args))
    assert await until(lambda: run.phase == phone_center.WAITING_USER)
    call.cancel()
    again = asyncio.ensure_future(ph.call("phone.task.ask", args))  # 手机重连后用同一个 key 重发
    await asyncio.sleep(0.5)
    assert not run.terminal and run.phase == phone_center.WAITING_USER
    run.inbox.answer("甲店", "k1")
    assert (await again)["text"] == "甲店"
    run.inbox.close()


async def _hang(ph, params):
    await asyncio.Event().wait()


async def test_consent_card_lives_in_the_visible_chat_with_a_real_message_id(on, monkeypatch):
    from pam.chat import presentations as pres_mod  # noqa: PLC0415

    pres_mod.hidden_hosts.clear()
    _phone(on, monkeypatch, {"12306": _asker(CONSENT)})
    hid = _hidden(on)
    run = await _run(on, hid, "12306查票")
    assert await until(lambda: run.inbox.pending is not None and run.inbox.pending.card)
    assert not pres_mod.hidden_hosts  # 没有把卡建在看不到的 task 会话里
    pid = run.inbox.pending.card
    row = on.db.one("SELECT session_id, message_id FROM presentations WHERE presentation_id=?", (pid,))
    assert row["session_id"] == "main" and row["message_id"]
    assert on.db.one("SELECT 1 AS x FROM messages WHERE message_id=? AND session_id='main'", (row["message_id"],))  # 点通知找得到
    pushed = [e["payload"] for e in on.bus.since(0, 10000) if e["event"] == BOT_MESSAGE and e["payload"].get("session_id") == "main"]
    assert pushed and pushed[-1]["message_id"] == row["message_id"] and not pushed[-1]["message_id"].startswith("wgt_")
    assert on.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (pushed[-1]["message_id"],))
    run.inbox.pending.future.cancel()


async def test_yes_in_main_chat_goes_to_the_task_that_is_waiting(on, monkeypatch):
    answers = []
    _phone(on, monkeypatch, {"12306": _asker(CONSENT, answers), "淘宝": lambda ph, p: _done()})
    head = await _run(on, _hidden(on), "12306查票")
    queued = await _run(on, "main", "淘宝看物流")  # 主聊天自己的，排在后面
    assert await until(lambda: head.phase == phone_center.WAITING_USER) and queued.phase == phone_center.QUEUED
    assert {t.id for t in task_steer.targets(on, "main")} == {head.run_id, queued.run_id}  # 主聊天的在途清单里看得到替它问话的那件
    out = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "reply", "text": "现在可以"})  # 不指明 run_id：交给正在等回答的那件，不是插话给排队的
    assert out["replied_to"] == head.run_id if "replied_to" in out else True
    assert await until(lambda: answers)
    assert answers == [{"text": "现在可以"}]
    assert queued.inbox.steers == [] and queued.inbox.said == []
    await drain()


async def test_background_black_screen_requeues_on_main_screen(on, monkeypatch):
    calls = []

    async def script(ph, params):
        calls.append(1)
        if len(calls) == 1:
            return {"ok": True, "result": {"ok": False, "outcome": "failed", "background_blocked": {"package": "com.MobileTicket", "app": "铁路12306"}, "steps": 0}}
        return done("查到了")

    _phone(on, monkeypatch, {"12306": script})
    monkeypatch.setattr(phone_use, "REQUEUE_GAP_S", 0)
    run = await _run(on, "main", "12306查票")
    await drain()
    assert len(calls) == 2 and run.requeues == 1 and run.main_only is True
    assert run.result["outcome"] == "done"
