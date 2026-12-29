# 点卡和打字一条路（M65）：点按钮 = 一条来源是「点击」的固定用户消息，和打字一样交给主模型，主模型调 approval.decide 工具决定；
# 付款最后一步的二次确认：卡照出，只有卡出来之后用户的点或说才算，卡出来之前说过的不算，没人在场不出卡不付。
# 用例（假模型脚本）：1 主回合等卡时打字 2 点按钮 3 卡出来之前说的不算 4 没有二次确认走不到最后一步 5 没人在场 6 手机任务等付款卡 7 通知上批付款 / 危险命令
#   8 点的和说的 pay_consents.source 9 两端同时点 10 主模型失败可重试 11 手机 / 浏览器 / 工作流等卡被叫醒 12 会话正忙时点卡并入。
# 跑（只能在 daheng 上）：REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_approval_by_message.py" bash ops/release/tools/remote_test.sh core
from pam.base.tool_api import ALLOW_ALL

import asyncio
import json
import sys
import time

import pytest
from approval_helpers import idle, label_card, row as row_of
from conftest import tool_call
from pam.phone import phone_pay
from pam.turn import reply_tools
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.tool_api import Tool, ToolContext
from test_phone_pay import MODEL_PAGE, Driver, card_for, on  # noqa: F401  （on 是手机付款用例的夹具）
from test_workflows import ON as WF_ON, SCRIPT as WF_SCRIPT, answer as wf_answer, ctx as wf_ctx, settle as wf_settle

BOB = {"recipient": "bob@example.com", "subject": "周报", "body": "本周周报"}


@pytest.fixture(autouse=True)
def _mail_send_on(app):
    """message.use 的邮件渠道归「发邮件」模块（默认关）：先打开。"""
    app.modules.set("mail_send", True)


def send(**kw):
    args = {**BOB, **kw}
    return tool_call("message.use", action="send", to=args.pop("recipient"), **args)


def rpc_of(app) -> Rpc:
    return Rpc(app, background=lambda c: asyncio.ensure_future(c))


async def wait_pending(app, n=1, timeout=5):
    for _ in range(int(timeout / 0.02)):
        rows = app.sentinel.list("pending")
        if len(rows) >= n:
            return rows
        await asyncio.sleep(0.02)
    raise AssertionError("没有待批的卡")


def decide_call(app, decision="allow_once", aid=None):
    """脚本里的一步：调 approval.decide（approval_id 现取当前待批的那张，没有待批的就取最新那张）。"""
    def cur():
        rows = app.sentinel.list("pending") or app.db.all("SELECT approval_id FROM approvals WHERE audit=0 ORDER BY created_at DESC LIMIT 1")
        return rows[0]["approval_id"]

    return lambda messages, role, tools: {"text": "", "tool_calls": [("approval.decide", {"approval_id": aid or cur(), "decision": decision})]}


def script(fake_llm, *items):
    left = list(items)
    fake_llm.responder = lambda messages, role, tools: (left.pop(0) if left else "好的。") if role == "chat" else "好的。"


def chat_calls(fake_llm) -> int:
    return sum(1 for c in fake_llm.calls if c["role"] == "chat")


def tools_of(fake_llm):
    return fake_llm.calls[-1]["tools"]


def tool_results(app, key: str) -> list[dict]:
    out = []
    for m in app.session_store.history("main"):
        if m["role"] == "tool":
            try:
                d = json.loads(m["content"])
            except (TypeError, ValueError):
                continue
            if isinstance(d, dict) and key in d:
                out.append(d)
    return out


def outbox(app) -> int:
    return app.db.one("SELECT COUNT(*) AS n FROM outbox")["n"]


def by_of(app, aid) -> dict:
    return json.loads(row_of(app, aid)["decided_by"])


async def start_waiting_turn(app, fake_llm, *items):
    """主回合调 message.use 发送、停在审批卡上等：返回 (rpc, 那张卡的 id)。items 是之后各步模型的回复（第一步固定是 send）。"""
    script(fake_llm, send(), *items)
    r = rpc_of(app)
    await r.call("chat.stream", {"text": "给 bob 发周报"})
    (row,) = await wait_pending(app)
    label_card(app, row["approval_id"])
    return r, row["approval_id"]


# ---------- 1. 主回合等卡时用户打字 ----------
async def test_typed_while_main_turn_waits_then_tool_runs_once(app, fake_llm):
    r, aid = await start_waiting_turn(app, fake_llm, decide_call(app), "已发给 bob。")
    b = await r.call("chat.stream", {"text": "好，发吧"})
    assert b["delivery"] == "steer"  # 会话有待批的卡：他的话并入当前这一轮（reply.busy_send 默认是排队，这里不看它）
    assert b["steer"]["target"]["id"] == row_of(app, aid)["turn_id"] and "queued" not in b
    await idle(app)
    row = row_of(app, aid)
    assert row["status"] == "approved" and by_of(app, aid)["via"] == "message"
    assert outbox(app) == 1  # 模型重新调原来的工具，放行一次
    assert chat_calls(fake_llm) == 3
    second = [call["messages"] for call in fake_llm.calls if call["role"] == "chat"][1]
    users = [str(m["content"]) for m in second if m["role"] == "user"]
    assert any("好，发吧" in s for s in users)
    assert any("用户在你做事的过程中又发来了消息" in s for s in users)
    res = tool_results(app, "resumes")[0]
    assert res["status"] == "approved" and res["resumes"]["kind"] == "turn" and res["source"] == "message"


async def test_approval_reply_does_not_take_a_second_slot(app, fake_llm, monkeypatch):
    """答复还没被等卡回合认领时立即发另一件事，空槽应留给新请求。"""
    from pam.model import concurrency

    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 2)
    r, aid = await start_waiting_turn(app, fake_llm, decide_call(app), "已发给 bob。")
    owner = row_of(app, aid)["turn_id"]
    answer = await r.call("chat.stream", {"text": "好，发吧"})
    assert answer["delivery"] == "steer" and answer["steer"]["target"]["id"] == owner
    other = await r.call("chat.stream", {"text": "另一件事", "mode": "interrupt"})
    assert other["delivery"] == "start" and "preempted" not in other
    assert app.agent.turns.active_input_ids("main") == {row_of(app, aid)["source_message_id"], other["message_id"]}
    await idle(app)
    assert row_of(app, aid)["status"] == "approved" and outbox(app) == 1
    assert chat_calls(fake_llm) == 4


async def test_request_is_one_shot(app):
    pay = Tool("checkout.submit", "", {"type": "object"}, None, approval="payment")
    ctx = ToolContext(session_id="main", origin="chat", turn_id="turn_t", turn={"tool_call_id": "call_1"}, allow=ALLOW_ALL)
    args = {"merchant": "S", "amount_minor": 1650, "currency": "CNY"}
    aid = app.sentinel.prepare_request(pay, args, {}, ctx, "确认")
    app.sentinel.decide(aid, "allow_once")
    assert app.sentinel.execute_request(aid, ctx, pay.name, args).allowed
    assert not app.sentinel.execute_request(aid, ctx, pay.name, args).allowed
    ctx.turn["tool_call_id"] = "call_2"
    new = app.sentinel.prepare_request(pay, args, {}, ctx, "确认")
    assert new != aid and row_of(app, new)["status"] == "pending"


# ---------- 2. 点按钮：接口自己决定（ad.apply，2026-11-20：不再等模型那一轮才决定，见 test_card_answered_stale.py）；
#              有人等这张卡时不再补发点击消息（BUG-47b），空闲卡的点击消息见 test_b2_queue_atomic ----------
async def test_click_sends_a_click_message_and_the_model_decides(app, fake_llm, monkeypatch):
    r, aid = await start_waiting_turn(app, fake_llm, "已发给 bob。")
    callers: list[str] = []
    real = app.sentinel.decide

    def spy(*a, **kw):
        f = sys._getframe(1)
        while f.f_code.co_filename.endswith("faithful.py"):
            f = f.f_back
        callers.append(f.f_code.co_filename.rsplit("/", 1)[-1])
        return real(*a, **kw)

    monkeypatch.setattr(app.sentinel, "decide", spy)
    t0 = time.monotonic()
    out = await r.call("approval.decide", {"approval_id": aid, "decision": "allow_once"})
    assert out["approval"]["status"] == "approved"  # 接口返回时卡已决定
    # 这张卡有人等（主回合的工具调用正等它）：落库 + 叫醒等待者就够了，不再发一条点击消息（BUG-47b）——
    # 没有多出来的用户气泡、没有排队的活、也不多跑一轮模型。空闲卡的点击消息（正文取卡上 label）见 test_b2_queue_atomic。
    assert out["message_id"] is None and out["delivery"] == "decided" and out["queued"] is False
    assert [m for m in app.db.all("SELECT meta FROM messages WHERE role='user'")
            if (json.loads(m["meta"] or "{}").get("input") or {}).get("via") == "click"] == []
    for _ in range(300):
        if row_of(app, aid)["status"] == "approved":
            break
        await asyncio.sleep(0.01)
    took = time.monotonic() - t0
    assert row_of(app, aid)["status"] == "approved" and took < 5
    await idle(app)
    assert outbox(app) == 1 and by_of(app, aid)["via"] == "card"
    assert [c.removesuffix(".py") for c in callers] == ["approval_decide"]  # 接口里没有直接调 sentinel.decide
    with open("/tmp/m65_click_to_approved_s.txt", "w") as f:
        f.write(f"{took:.3f}\n")


async def test_click_option_not_on_card_is_refused(app, fake_llm):
    r, aid = await start_waiting_turn(app, fake_llm, "好的。")
    with pytest.raises(RpcError) as e:
        await r.call("approval.decide", {"approval_id": aid, "decision": "allow_always", "scope": "domain"})  # 发送卡没下发过「这个网站」的选项
    assert e.value.code == "bad_request" and row_of(app, aid)["status"] == "pending"
    app.sentinel.void(aid, "stopped")


# ---------- 3. 卡出来之前说的不算 ----------
async def test_said_before_the_card_does_not_count(app, fake_llm):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def hook(messages):
        if fake_llm.calls[-1]["role"] == "chat" and chat_calls(fake_llm) == 2:
            entered.set()
            await release.wait()

    fake_llm.hook = hook
    script(fake_llm, tool_call("cron.list"), tool_call("cron.list"), lambda m, r_, t: {"text": "", "tool_calls": [("approval.decide", {"approval_id": "apr_pay", "decision": "allow_once"})]},
           "没批准，等你在卡上点。")
    r = rpc_of(app)
    await r.call("chat.stream", {"text": "等下直接付"})  # 先说话，后出卡
    await asyncio.wait_for(entered.wait(), 10)
    await asyncio.sleep(0.02)
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,reason,created_at,card) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  ("apr_pay", "checkout.submit", json.dumps({"merchant": "S", "amount_minor": 1650, "currency": "CNY"}), "{}", "chat", "main", "pending", "付款类动作逐笔确认",
                   time.time(), json.dumps({"kind": "payment", "merchant": "S", "amount_minor": 1650, "currency": "CNY", "items": []})))
    label_card(app, "apr_pay")
    release.set()
    await idle(app)
    assert row_of(app, "apr_pay")["status"] == "pending"  # 同一轮（没有新的用户消息）调 approval.decide：被拒，卡仍待批，付款动作没执行
    err = tool_results(app, "error")
    assert any("这张卡出来之后" in e["error"] for e in err)
    # 卡出来之后他说一句：这时才算
    script(fake_llm, decide_call(app, aid="apr_pay"), "好的。")
    await r.call("chat.stream", {"text": "付吧"})
    await idle(app)
    assert row_of(app, "apr_pay")["status"] == "approved" and by_of(app, "apr_pay")["via"] == "message"


# ---------- 4. 没有二次确认走不到最后一步 ----------
async def test_payment_action_is_blocked_without_second_confirmation(app):
    app.sentinel.timeout_s = 0.3
    app.sentinel.timeout_for = lambda payment: 0.3  # 付款卡的等待上限不看 sentinel.timeout_s（不改这里会真等 600 秒）
    pay = Tool("checkout.submit", "", {"type": "object"}, None, approval="payment")
    ctx = ToolContext(session_id="main", origin="chat", turn_id="turn_p", allow=ALLOW_ALL)
    args = {"merchant": "S", "amount_minor": 1650, "currency": "CNY"}
    res = await app.sentinel.gate(pay, args, ctx, spoke_ok=True)
    assert res.allowed is False and res.decision == "timed_out"  # 卡出了，没人点也没人说：过期，不放行
    assert len(app.sentinel.list("pending")) == 0 and app.db.one("SELECT COUNT(*) AS n FROM approvals WHERE audit=0")["n"] == 1
    # 卡出来之前就有人说过「批准」的记录也放不过去：票据只认卡决定之后
    assert app.db.one("SELECT consumed_at FROM approvals")["consumed_at"] is None


# ---------- 5. 没人在场：不出付款卡、不付，模型调 approval.decide 被来源校验拒 ----------
async def test_unattended_turn_neither_cards_nor_pays(app):
    pay = Tool("checkout.submit", "", {"type": "object"}, None, approval="payment")
    ctx = ToolContext(session_id="main", origin="schedule", unattended=True, turn_id="turn_s", allow=ALLOW_ALL)
    res = await app.sentinel.gate(pay, {"merchant": "S", "amount_minor": 1650, "currency": "CNY"}, ctx, spoke_ok=True)
    assert res.allowed is False and res.decision == "held_unattended" and app.db.one("SELECT COUNT(*) AS n FROM approvals WHERE audit=0")["n"] == 0
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,reason,created_at,card) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  ("apr_u", "message.use", json.dumps(BOB), "{}", "chat", "main", "pending", "x", time.time() - 5, json.dumps({"kind": "send", "channel": "email"})))
    out = await reply_tools.approval_decide(app, ctx, {"approval_id": "apr_u", "decision": "allow_once"})
    assert "只能在用户的对话里做" in out["error"] and row_of(app, "apr_u")["status"] == "pending"


# ---------- 6. 手机任务等付款卡，主回合空闲：用户打字 → 起一轮 → 模型调工具 → 任务继续 ----------
def typed_then_decide(fake_llm, aid, marker, decision="allow_once", first=None):
    prev = fake_llm.responder
    seen = {"n": 0}

    def responder(messages, role, tools):
        if role == "chat" and marker in json.dumps(messages[-3:], ensure_ascii=False) and not seen["n"]:
            seen["n"] += 1
            return {"text": "", "tool_calls": [("approval.decide", {"approval_id": aid, "decision": decision})]}
        if role == "chat" and seen["n"]:
            return "好的。"
        if role == "chat" and first is not None and not seen.get("first"):
            seen["first"] = True
            return first
        return prev(messages, role, tools) if prev else "好的。"

    fake_llm.responder = responder


async def test_phone_task_waits_for_pay_card_user_types(on, fake_llm):
    on.sentinel.poll_s = 3600.0  # 只靠叫醒：不会等到下一次轮询
    d, task, aid = await card_for(on, MODEL_PAGE, extra=None, total="¥16.5")  # 一箱都要付：卡上没有「不要的商品」，批准后直接放行
    label_card(on, aid)
    typed_then_decide(fake_llm, aid, "付吧")
    await rpc_of(on).call("chat.stream", {"text": "付吧"})
    out = await asyncio.wait_for(task, 5)
    assert out["allowed"] is True
    await idle(on)
    res = tool_results(on, "resumes")[0]
    assert res["resumes"] == {"kind": "phone", "id": d.run_id} and "不要重新发起" in res["note"]
    assert on.db.one("SELECT source FROM pay_consents")["source"] == "message"


# ---------- 7. 通知上批付款 / 危险命令仍被拒 ----------
async def test_notification_cannot_approve_payment_or_danger(app):
    r = rpc_of(app)
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,reason,created_at,card) VALUES(?,?,?,?,?,?,?,?,?,?),(?,?,?,?,?,?,?,?,?,?)",
                  ("apr_pn", "checkout.submit", json.dumps({"merchant": "S", "amount_minor": 100, "currency": "CNY"}), "{}", "chat", "main", "pending", "x", time.time(),
                   json.dumps({"kind": "payment", "merchant": "S", "amount_minor": 100, "currency": "CNY", "items": []}),
                   "apr_dn", "exec.danger", json.dumps({"command": "rm -rf x"}), "{}", "chat", "main", "pending", "x", time.time(),
                   json.dumps({"kind": "danger", "command": "rm -rf x"})))
    for aid in ("apr_pn", "apr_dn"):
        label_card(app, aid)
        with pytest.raises(RpcError) as e:
            await r.call("approval.decide", {"approval_id": aid, "decision": "allow_once", "via": "notification"})
        assert e.value.code == "bad_request" and row_of(app, aid)["status"] == "pending"
    # 付款卡只收 allow_once / deny
    with pytest.raises(RpcError) as e:
        await r.call("approval.decide", {"approval_id": "apr_pn", "decision": "allow_always", "scope": "tool"})
    assert e.value.code == "bad_request"


# ---------- 8. 点的和说的各一笔 ----------
async def test_pay_consent_source_card_and_message(on, fake_llm):
    on.sentinel.poll_s = 3600.0
    d, task, aid = await card_for(on, MODEL_PAGE, extra=None, total="¥16.5")  # 一箱都要付：卡上没有「不要的商品」，批准后直接放行
    label_card(on, aid)
    typed_then_decide(fake_llm, aid, "付吧")
    await rpc_of(on).call("chat.stream", {"text": "付吧"})
    assert (await asyncio.wait_for(task, 5))["allowed"] is True
    await idle(on)
    await d.end({"ok": True, "outcome": "done", "answer": "付了"})
    d2, task2, aid2 = await card_for(on, {**MODEL_PAGE, "shop": "另一家店"}, extra=None, total="¥16.5")  # 换一家：上一笔的「已说过」不顶它
    label_card(on, aid2)
    from approval_helpers import decide_script

    decide_script(fake_llm, {"approval_id": aid2, "decision": "allow_once"})
    await rpc_of(on).call("approval.decide", {"approval_id": aid2, "decision": "allow_once"})
    assert (await asyncio.wait_for(task2, 5))["allowed"] is True
    await idle(on)
    rows = on.db.all("SELECT source FROM pay_consents ORDER BY created_at")
    assert [x["source"] for x in rows] == ["message", "card"]


# ---------- 9. 两端同时点同一张卡：只有一次生效 ----------
async def test_two_ends_click_same_card_one_wins(app, fake_llm):
    r, aid = await start_waiting_turn(app, fake_llm, "已发给 bob。")
    res = await asyncio.gather(r.call("approval.decide", {"approval_id": aid, "decision": "allow_once"}),
                               r.call("approval.decide", {"approval_id": aid, "decision": "deny"}), return_exceptions=True)
    ok = [x for x in res if isinstance(x, dict)]
    lost = [x for x in res if isinstance(x, RpcError)]
    assert len(ok) == 1 and len(lost) == 1 and lost[0].code == "not_pending"  # 先到的算数，后到的接口直接回「已不是待批」，不发第二条点击消息
    await idle(app)
    st = row_of(app, aid)
    assert st["status"] == ok[0]["approval"]["status"] and st["status"] in ("approved", "denied")
    assert outbox(app) == (1 if st["status"] == "approved" else 0)


# ---------- 10. 主模型失败：点的决定已落库，卡不停在待批（test_card_answered_stale.py::test_model_failure_does_not_leave_the_card_pending） ----------
async def test_model_failure_still_keeps_the_click_decision(app, fake_llm):
    def explode(messages, role, tools):
        raise RuntimeError("模型挂了")

    r, aid = await start_waiting_turn(app, fake_llm, explode)
    out = await r.call("approval.decide", {"approval_id": aid, "decision": "allow_once"})
    assert out["approval"]["status"] == "approved"
    await idle(app)
    assert row_of(app, aid)["status"] == "approved"  # 模型那一轮出错：决定照记，不回退成待批
    with pytest.raises(RpcError) as e:  # 再点：已不是待批
        await r.call("approval.decide", {"approval_id": aid, "decision": "allow_once"})
    assert e.value.code == "not_pending"


# ---------- 11. 手机 / 浏览器 / 工作流等卡：决定后马上醒，不等下一次轮询 ----------
async def test_browser_task_card_wakes_on_decision(app, fake_llm):
    from pam.browser import get_manager
    from pam.browser.lease import BrowserTask
    from pam.browser.manager import Entry

    app.sentinel.poll_s = 3600.0
    mgr = get_manager(app)
    e = Entry(task=BrowserTask(task_id="browser-task:w1", session_id="main", title="t"), parent_session_id="main")
    mgr.entries["browser-task:w1"] = e
    sub = {"domain": "forum.example.com", "url": "https://forum.example.com/new", "intent": "发帖", "fields": [], "submission": "hi"}
    t = asyncio.create_task(mgr.approve(e, "browser.submit", sub, "ask"))
    (row,) = await wait_pending(app)
    label_card(app, row["approval_id"])
    assert not app.agent.busy("main")
    typed_then_decide(fake_llm, row["approval_id"], "提交吧")
    t0 = time.monotonic()
    await rpc_of(app).call("chat.stream", {"text": "提交吧"})
    assert await asyncio.wait_for(t, 5) is True
    await idle(app)
    assert tool_results(app, "resumes")[0]["resumes"] == {"kind": "browser", "id": "browser-task:w1"} and time.monotonic() - t0 < 5


@WF_ON
async def test_workflow_card_wakes_on_decision(app, fake_llm):
    app.sentinel.poll_s = 3600.0
    fake_llm.responder = wf_answer(lambda t: f"结果<{t}>")
    r = await app.workflows.start("main", script=WF_SCRIPT, ctx=wf_ctx(app))
    assert r["status"] == "queued" and not app.agent.busy("main")
    label_card(app, r["approval_id"])
    typed_then_decide(fake_llm, r["approval_id"], "跑吧")
    await rpc_of(app).call("chat.stream", {"text": "跑吧"})
    row = await wf_settle(app, r["run_id"])
    assert row["status"] == "succeeded"
    assert tool_results(app, "resumes")[0]["resumes"] == {"kind": "workflow", "id": r["run_id"]}
    assert app.db.one("SELECT COUNT(*) AS n FROM wf_steps WHERE run_id=? AND status='succeeded'", (r["run_id"],))["n"] == 4  # 只执行一次


async def test_wait_returns_within_one_loop_step_after_decide(app):
    """假时钟：轮询间隔调成一小时，决定之后等卡的协程在几个事件循环步内醒来（不是等到下一次轮询）。"""
    app.sentinel.poll_s = 3600.0
    from dataclasses import replace

    tool = app.tools.get("message.use")  # 别名：审批由 approval_fn 按参数算，直接送审时照 exec_tool_body 做一遍（04 TA-F3）
    tool = replace(tool, approval=tool.approval_fn(app, {"action": "send", "to": BOB["recipient"], "body": BOB["body"]}))
    ctx = ToolContext(session_id="main", origin="chat", turn_id="turn_w", allow=ALLOW_ALL)
    t = asyncio.create_task(app.sentinel.gate(tool, BOB, ctx))
    (row,) = await wait_pending(app)
    app.sentinel.decide(row["approval_id"], "allow_once")
    for _ in range(5):
        await asyncio.sleep(0)
    assert t.done() and t.result().allowed is True


# ---------- 12. 会话正忙时点卡（卡是手机任务在等的）：消息并入当前这一轮，不排在后面 ----------
async def test_click_while_session_busy_is_steered(on, fake_llm):
    on.sentinel.poll_s = 3600.0
    d, task, aid = await card_for(on, MODEL_PAGE, extra=None, total="¥16.5")  # 一箱都要付：卡上没有「不要的商品」，批准后直接放行
    label_card(on, aid)
    entered, release = asyncio.Event(), asyncio.Event()
    base = len(fake_llm.calls)

    async def hook(messages):
        if fake_llm.calls[-1]["role"] == "chat" and "随便聊聊" in json.dumps(messages[-3:], ensure_ascii=False) and not entered.is_set():
            entered.set()
            await release.wait()

    fake_llm.hook = hook
    prev = fake_llm.responder
    state = {"decided": False, "n": 0}

    def responder(messages, role, tools):
        if role != "chat":
            return prev(messages, role, tools) if prev else "好的。"
        if f"审批卡 {aid}" in json.dumps(messages, ensure_ascii=False):
            if not state["decided"]:
                state["decided"] = True
                return {"text": "", "tool_calls": [("approval.decide", {"approval_id": aid, "decision": "allow_once"})]}
            return "好的。"
        state["n"] += 1
        return tool_call("cron.list") if state["n"] == 1 else "好的。"

    fake_llm.responder = responder
    r = rpc_of(on)
    await r.call("chat.stream", {"text": "随便聊聊"})
    await asyncio.wait_for(entered.wait(), 10)
    out = await r.call("approval.decide", {"approval_id": aid, "decision": "allow_once"})
    assert out["approval"]["status"] == "approved"  # 点的那一下马上决定，等卡的那一步被叫醒
    # 有人等这张卡：决定落库就够了，不再补一条点击消息（BUG-47b），所以回执里没有 message_id、也不是排队
    assert out["delivery"] == "decided" and out["queued"] is False and out["message_id"] is None
    release.set()
    assert (await asyncio.wait_for(task, 8))["allowed"] is True
    await idle(on)
    assert row_of(on, aid)["status"] == "approved" and not on.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE status IN ('pending','running')")  # 并进了正在跑的那一轮，没有另起、也没有留在队里
