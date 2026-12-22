# 审批：阻塞与放行/拒绝/超时、always grant、改写正文、L4 验收规则自动放行、付款逐笔
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin
from task_run_helpers import run_task

import asyncio
import json

from approval_helpers import click
from conftest import tool_call
from pam.app import App
from pam.base.tool_api import Tool, ToolContext
from conftest import close_app
from _switches import mail_ok  # noqa: F401  失败的发送现在是工具失败，这里要一次成功的发送
import pytest


@pytest.fixture(autouse=True)
def _mail_send_on(app):
    """message.use 的邮件渠道归「发邮件」模块（默认关）：和其他发送用例一样先打开。"""
    app.modules.set("mail_send", True)


async def wait_pending(app, n=1, timeout=5):
    for _ in range(int(timeout / 0.05)):
        rows = app.sentinel.list("pending")
        if len(rows) >= n:
            return rows
        await asyncio.sleep(0.05)
    raise AssertionError("no pending approval")


def policy(**kw):
    """覆盖 policies/approvals.toml 的键（运行时覆盖目录，下一次读取生效）。"""
    from pam.base import design

    p = design.design_dir() / "policies/approvals.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(f"{k} = {json.dumps(v)}\n" for k, v in kw.items()))


def send(recipient="bob@example.com", body="你好"):
    return tool_call("message.use", action="send", to=recipient, subject="hi", body=body)


async def test_approval_blocks_then_allow_once_with_edit(app, fake_llm, mail_ok):
    fake_llm.push(send(), "已发送。")
    t = asyncio.create_task(app.agent.run_turn("给 bob 发个消息", session_id="main"))
    rows = await wait_pending(app)
    assert not t.done()  # 阻塞在审批
    assert app.db.one("SELECT COUNT(*) AS n FROM outbox")["n"] == 0
    # 另一个进程决策：同一数据目录再开一个 App
    other = App(app.cfg, llm=fake_llm)
    other.sentinel.decide(rows[0]["approval_id"], "allow_once", edited_payload={**json.loads(rows[0]["payload"]), "body": "改写后的正文"})
    await other.close()
    r = await asyncio.wait_for(t, 5)
    assert r["tool_calls"][0]["status"] == "ok"
    assert "改写后的正文" in r["tool_calls"][0]["content"]  # agent 看到的是改写后的内容（可能是发送结果或 outbox 记录）
    ob = app.db.one("SELECT * FROM outbox")
    assert ob["body"] == "改写后的正文"  # 测试环境没有邮箱配置，outbox 记录 status 可能是 failed；关键是改写后的正文写入了
    ev = [e["event"] for e in app.bus.since(0, 10000)]
    assert "approval.requested" in ev and "approval.decided" in ev


async def test_deny_and_timeout(app, fake_llm):
    fake_llm.push(send(), "被拒绝了。")
    t = asyncio.create_task(app.agent.run_turn("发消息", session_id="main"))
    rows = await wait_pending(app)
    app.sentinel.decide(rows[0]["approval_id"], "deny")
    r = await t
    assert r["tool_calls"][0]["status"] == "denied"
    assert app.db.one("SELECT COUNT(*) AS n FROM outbox")["n"] == 0
    # 超时
    app.sentinel.timeout_s = 0.2
    fake_llm.push(send(), "超时了。")
    r = await app.agent.run_turn("再发", session_id="main")
    assert r["tool_calls"][0]["status"] == "denied"
    assert app.sentinel.list(None)[0]["status"] == "timed_out"


async def test_allow_always_recipient_grant_and_deny_always(app, fake_llm, mail_ok):
    fake_llm.push(send(), "ok")
    t = asyncio.create_task(app.agent.run_turn("发", session_id="main"))
    rows = await wait_pending(app)
    app.sentinel.decide(rows[0]["approval_id"], "allow_always", scope_kind="recipient")
    await t
    g = app.db.one("SELECT * FROM grants")
    assert g["scope_kind"] == "recipient" and g["scope_value"] == "bob@example.com" and g["lifetime"] == "durable"
    # 同收件人：不再询问
    fake_llm.push(send(), "ok")
    r = await app.agent.run_turn("再发 bob", session_id="main")
    assert r["tool_calls"][0]["status"] == "ok"
    assert r["tool_calls"][0]["approval"]["decision"] == "grant_allow"
    # 不同收件人：仍要审批 → deny_always(domain)
    fake_llm.push(send("eve@evil.com"), "ok")
    t = asyncio.create_task(app.agent.run_turn("发 eve", session_id="main"))
    rows = await wait_pending(app)
    app.sentinel.decide(rows[0]["approval_id"], "deny_always", scope_kind="domain")
    await t
    fake_llm.push(send("mallory@evil.com"), "ok")
    r = await app.agent.run_turn("发 mallory", session_id="main")
    assert r["tool_calls"][0]["status"] == "denied" and r["tool_calls"][0]["approval"]["decision"] == "grant_deny"


async def test_allow_session_scoped(app, fake_llm):
    """只对这个任务允许（cards-approval CA-13）：同一轮回复里同一收件人不再问；下一轮、别的收件人、别的会话都要再问。"""
    fake_llm.push(send(), send(body="第二条"), "ok")
    t = asyncio.create_task(app.agent.run_turn("发两条", session_id="main"))
    rows = await wait_pending(app)
    app.sentinel.decide(rows[0]["approval_id"], "allow_session")
    r = await t
    assert [c["approval"]["decision"] for c in r["tool_calls"]] == ["allow_session", "grant_allow"]
    g = app.db.one("SELECT * FROM grants")
    assert g["scope_type"] == "turn" and g["scope_kind"] == "recipient" and g["scope_value"] == "bob@example.com"
    app.sentinel.timeout_s = 0.2
    fake_llm.push(send(), "ok")
    r = await app.agent.run_turn("再发 bob", session_id="main")
    assert r["tool_calls"][0]["approval"]["decision"] == "timed_out"


async def test_allow_for_scheduled_task_scope(app, fake_llm):
    """定时任务来源的“只对这个任务”= 这个定时任务以后都不再问（按收件人）。"""
    job = app.tasks.create("周报", "给 bob 发周报", "weekly@fri-17:00")
    from pam.base.tool_api import ToolContext as C

    tool = _msg_tool(app)
    ctx = C(session_id="s1", origin="schedule", job_id=job["job_id"], turn_id="turn_a", allow=ALLOW_ALL)
    args = {"recipient": "bob@example.com", "subject": "周报", "body": "本周…"}
    g = asyncio.create_task(app.sentinel.gate(tool, args, ctx))
    rows = await wait_pending(app)
    v = app.sentinel.view(rows[0])
    assert v["card"]["kind"] == "send" and v["card"]["channel"] == "email" and v["card"]["subject"] == "周报"
    assert v["source"] == {"kind": "schedule", "title": "周报"}
    app.sentinel.decide(rows[0]["approval_id"], "allow_session")
    assert (await g).allowed
    ctx2 = C(session_id="s2", origin="schedule", job_id=job["job_id"], turn_id="turn_b", allow=ALLOW_ALL)  # 下一次运行
    assert (await app.sentinel.gate(tool, args, ctx2)).decision == "timed_out"


async def test_approval_cards_rpc_history_not_pending_and_expire(app, fake_llm):
    """approvals.list{session_id} 带已决定的卡与 card；再决定返回 not_pending；启动时遗留待批记为过期。"""
    from pam.base.rpc_base import RpcError

    fake_llm.push(send())
    t = asyncio.create_task(app.agent.run_turn("发", session_id="main"))
    rows = await wait_pending(app)
    from pam.entry.rpc import Rpc

    rpc = Rpc(app, lambda c: asyncio.ensure_future(c))
    lst = (await rpc.call("approvals.list", {"session_id": "main"}, None))["approvals"]
    assert lst[0]["status"] == "pending" and lst[0]["card"]["recipient"] == "bob@example.com" and lst[0]["message_id"]
    await click(app, fake_llm, {"approval_id": rows[0]["approval_id"], "decision": "deny"}, rpc=rpc)
    assert app.db.one("SELECT status FROM approvals WHERE approval_id=?", (rows[0]["approval_id"],))["status"] == "denied"
    await t
    try:
        await rpc.call("approval.decide", {"approval_id": rows[0]["approval_id"], "decision": "allow_once"}, None)
        raise AssertionError("应返回 not_pending")
    except RpcError as e:
        assert e.code == "not_pending"
    lst = (await rpc.call("approvals.list", {"session_id": "main"}, None))["approvals"]
    assert [x["status"] for x in lst] == ["denied"]
    # 遗留的待批（上次进程）
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,origin,session_id,status,created_at) VALUES('apr_old','message.use','{}','chat','main','pending',0)")
    assert app.sentinel.expire_stale() == 1
    assert app.db.one("SELECT status FROM approvals WHERE approval_id='apr_old'")["status"] == "timed_out"


def test_card_of_device_and_payment():
    from pam.jobs.approval_card import card_of, with_body

    c = card_of("device.invoke", {"node_id": "p", "command": "sms.send", "params": {"to": "138", "name": "妈妈", "text": "到家了"}})
    assert c == {"kind": "send", "channel": "sms", "recipient": "138", "recipient_display": "妈妈", "subject": "", "body": "到家了",
                 "attachments": [], "editable": True}
    assert with_body("device.invoke", {"params": {"text": "a"}}, "b")["params"]["text"] == "b"
    p = card_of("checkout.submit", {"merchant": "Shop", "amount_minor": 8000, "currency": "USD", "items": ["鞋"], "url": "https://www.shop.com/c"}, "payment")
    assert p["kind"] == "payment" and p["domain"] == "shop.com" and p["amount_minor"] == 8000 and p["items"] == ["鞋"]
    assert p["url"] == "https://www.shop.com/c" and p["editable"] is False
    # 设备付款命令：商户、金额在 params 里
    d = card_of("device.invoke", {"node_id": "p", "command": "payment.pay",
                                  "params": {"merchant": "咖啡店", "amount_minor": 1000, "currency": "jpy", "url": "https://cafe.jp/o"}}, "payment")
    assert (d["kind"], d["merchant"], d["amount_minor"], d["currency"], d["domain"]) == ("payment", "咖啡店", 1000, "JPY", "cafe.jp")


def test_card_of_lan_guard_via_register_card():
    """局域网类工具调用经 card_of 生成的卡片，和 lan_guard.card 直接生成的逐字相同（登记口生效）；未登记的工具不受影响。"""
    from pam.jobs import approval_card
    from pam.tasking import lan_guard

    args = {"command": "curl http://10.0.0.2/a"}
    c = approval_card.card_of(lan_guard.TOOL, args)
    assert c == lan_guard.card(args)
    assert c == {"kind": "send", "channel": "local_net", "recipient": "10.0.0.2", "recipient_display": "10.0.0.2", "subject": "",
                 "body": "curl http://10.0.0.2/a", "attachments": [], "editable": False}
    assert approval_card._CARD_FNS[lan_guard.TOOL] is lan_guard.card
    assert approval_card.card_of("mail.send", {"to": "a@x.com"})["channel"] == "email"


async def test_decide_body_only_for_editable_send(app):
    """approval.decide 带 body：只有可改写的发送卡接受，付款 / 电话 / 网页卡回 bad_request。"""
    from pam.entry.rpc import Rpc
    from pam.base.rpc_base import RpcError

    rpc = Rpc(app, lambda c: asyncio.ensure_future(c))
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,origin,session_id,status,created_at) VALUES"
                  "('apr_pay','checkout.submit','{\"merchant\":\"S\"}','chat','main','pending',1),"
                  "('apr_call','device.invoke','{\"command\":\"call.place\",\"params\":{\"to\":\"1\"}}','chat','main','pending',1)")
    for aid in ("apr_pay", "apr_call"):
        try:
            await rpc.call("approval.decide", {"approval_id": aid, "decision": "allow_once", "body": "x"}, None)
            raise AssertionError("应返回 bad_request")
        except RpcError as e:
            assert e.code == "bad_request"
        assert app.db.one("SELECT status FROM approvals WHERE approval_id=?", (aid,))["status"] == "pending"


async def test_l4_acceptance_rules_never_approve_by_themselves(app, fake_llm):
    """模型写的验收规则只判断做完没有，满足也出卡（T-006、原则 25）；免批要用户在卡上点「只对这个任务允许」。"""
    rules = [{"tool": "message.use", "field": "to", "op": "in", "value": ["boss@corp.com"], "desc": "收件人在白名单"}]
    job = app.tasks.create("周报", "给老板发周报", "weekly@fri-17:00", acceptance_rules=rules)
    fake_llm.push(send("boss@corp.com", "本周进展"), "周报已发出。")
    run = asyncio.create_task(run_task(app, job['job_id']))
    rows = await wait_pending(app)
    assert rows[0]["origin"] == "schedule" and rows[0]["reason"] == "需要人工确认"
    assert app.db.one("SELECT COUNT(*) AS n FROM outbox WHERE status='sent'")["n"] == 0
    app.sentinel.decide(rows[0]["approval_id"], "allow_session")  # 只对这个任务允许
    assert (await run)["status"] == "succeeded"
    fake_llm.push(send("boss@corp.com", "下周进展"), "周报已发出。")
    await run_task(app, job["job_id"])
    assert app.sentinel.list(None)[0]["status"] == "pending"  # 下一次运行需要新批准
    # 不满足规则：照样出卡，卡上写明哪条没满足
    app.sentinel.timeout_s = 0.3
    fake_llm.push(send("other@corp.com", "x"), "需要你确认。")
    await run_task(app, job['job_id'])
    a = app.sentinel.list(None)[0]
    # 定时任务到点没人批：不再作废，留成「待你批准」（pending + later.parked_at，见 test_approval_later.py）；验收规则没放行、卡上写明哪条没满足这两点不变
    assert a["status"] == "pending" and "parked_at" in (a["later"] or "") and "不满足验收规则" in a["reason"]


async def test_goal_rules_do_not_approve_bound_task(app, fake_llm):
    g = app.goals.create("对外沟通", acceptance_rules=[{"field": "recipient", "op": "domain_in", "value": ["corp.com"]}])
    job = app.tasks.create("通知", "通知同事", "daily@10:00", goal_id=g["goal_id"])
    app.sentinel.timeout_s = 0.3
    fake_llm.push(send("alice@corp.com"), "done")
    await run_task(app, job['job_id'])
    a = app.sentinel.list(None)[0]
    assert a["decision"] != "auto_allow" and a["status"] == "pending" and "parked_at" in (a["later"] or "")  # 到点没人批留成待你批准（旧：timed_out），目标的规则仍不替用户放行


async def test_payment_always_per_transaction(app, fake_llm):
    async def pay(app_, ctx, a):
        return {"paid": a["amount"]}

    app.tools.register(Tool("wallet.make_payment", "付款", {"type": "object", "properties": {"amount": {"type": "number"}, "recipient": {"type": "string"}}},
                            pay, approval="payment", scope_fields=("recipient",)))
    tool = app.tools.get("wallet.make_payment")
    ctx = ToolContext(session_id="main", acceptance_rules=[{"field": "recipient", "op": "in", "value": ["shop@x.com"]}], origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    args = {"amount": 9.9, "recipient": "shop@x.com"}
    g = asyncio.create_task(app.sentinel.gate(tool, args, ctx))
    rows = await wait_pending(app)  # 有验收规则也不自动放行
    app.sentinel.decide(rows[0]["approval_id"], "allow_always", scope_kind="recipient")
    assert (await g).allowed
    assert app.db.one("SELECT COUNT(*) AS n FROM grants")["n"] == 0  # 付款不生成 always grant
    g = asyncio.create_task(app.sentinel.gate(tool, args, ctx))
    rows = await wait_pending(app)  # 第二笔仍要确认
    app.sentinel.decide(rows[0]["approval_id"], "deny")
    assert not (await g).allowed


async def test_node_commands_direct_outward_needs_approval(app, fake_llm):
    """节点命令直接执行；只有对外发送类（sms.send）要审批。"""
    fake_llm.push(tool_call("device.invoke", node_id="echo", command="notify", params={"title": "x"}), "ok")
    r = await app.agent.run_turn("弹个通知", session_id="main")
    assert r["tool_calls"][0]["status"] == "ok" and r["tool_calls"][0]["approval"]["decision"] == "not_required"
    app.nodes.register("phone", "手机", "android", [{"name": "sms.send", "description": "发短信"}])
    app.sentinel.timeout_s = 0.2
    fake_llm.push(tool_call("device.invoke", node_id="phone", command="sms.send", params={"to": "1", "text": "x"}), "ok")
    r = await app.agent.run_turn("发短信", session_id="main")
    assert r["tool_calls"][0]["approval"]["decision"] == "timed_out"
    # bugs-0.3.7 A4：收件人是用户本人的发短信不弹卡、不下发节点，直接告诉模型改用通知
    for params in ({"to": "self", "text": "x"}, {"recipients": ["我"], "body": "x"}):
        fake_llm.push(tool_call("device.invoke", node_id="phone", command="sms.send", params=params), "ok")
        r = await app.agent.run_turn("提醒我", session_id="main")
        tc = r["tool_calls"][0]
        assert tc["status"] == "error" and tc["approval"]["decision"] == "not_required" and "用户本人" in tc["content"]
    assert app.sentinel.list("pending") == []


async def test_browser_task_scope_schedule_and_message(app, fake_llm):
    """浏览器任务送审（cards-approval 审查 CA-13/CA-04/CA-12）：“只对这个任务允许”在同一浏览器任务里真的生效、换任务再问；
    定时任务发起的落到那个定时任务；卡挂在派任务的那条消息后；网页卡取不到站点时不生成授权、决定记为 allow_once。"""
    from pam.browser import get_manager
    from pam.browser.lease import BrowserTask
    from pam.browser.manager import Entry

    mgr = get_manager(app)
    app.sentinel.timeout_s = 0.3

    def entry(tid, **kw):
        e = Entry(task=BrowserTask(task_id=tid, session_id="main", title="t"), parent_session_id="main", **kw)
        mgr.entries[tid] = e
        return e

    sub = {"domain": "forum.example.com", "url": "https://forum.example.com/new", "intent": "发帖", "fields": [], "submission": "hi"}
    e1 = entry("browser-task:a", message_id="msg_x")
    t = asyncio.create_task(mgr.approve(e1, "browser.submit", sub, "ask"))
    rows = await wait_pending(app)
    assert rows[0]["message_id"] == "msg_x"
    app.sentinel.decide(rows[0]["approval_id"], "allow_session")
    assert await t
    g = app.db.one("SELECT * FROM grants")
    assert g["scope_type"] == "turn" and g["scope_id"] == "browser-task:a" and g["scope_kind"] == "domain"
    assert await mgr.approve(e1, "browser.submit", sub, "ask")  # 同一任务：不再问
    assert not await mgr.approve(entry("browser-task:b"), "browser.submit", sub, "ask")  # 别的任务：再问（这里超时）
    # 定时任务发起
    job = app.tasks.create("签到", "每天签到", "daily@09:00")
    e3 = entry("browser-task:c", origin="schedule", job_id=job["job_id"])
    t = asyncio.create_task(mgr.approve(e3, "browser.submit", sub, "ask"))
    rows = await wait_pending(app)
    assert app.sentinel.view(rows[0])["source"] == {"kind": "schedule", "title": "签到"}
    app.sentinel.decide(rows[0]["approval_id"], "allow_session")
    assert await t
    assert not await mgr.approve(entry("browser-task:d", origin="schedule", job_id=job["job_id"]), "browser.submit", sub, "ask")
    # 取不到站点：不生成授权
    n = app.db.one("SELECT COUNT(*) AS n FROM grants")["n"]
    t = asyncio.create_task(mgr.approve(entry("browser-task:e"), "browser.files", {"kind": "upload", "names": ["a.pdf"], "url": ""}, "ask"))
    rows = await wait_pending(app)
    out = app.sentinel.decide(rows[0]["approval_id"], "allow_always")
    assert await t and out["decision"] == "allow_once" and app.db.one("SELECT COUNT(*) AS n FROM grants")["n"] == n
    # 取不到站点时“只对这个任务允许”仍有效：按工具授权，但只在这一个浏览器任务里
    up = {"kind": "upload", "names": ["b.pdf"], "url": ""}
    e6 = entry("browser-task:f")
    t = asyncio.create_task(mgr.approve(e6, "browser.files", up, "ask"))
    rows = await wait_pending(app)
    out = app.sentinel.decide(rows[0]["approval_id"], "allow_session")
    assert await t and out["decision"] == "allow_session"
    g = app.db.one("SELECT * FROM grants WHERE source_approval=?", (rows[0]["approval_id"],))
    assert g["scope_type"] == "turn" and g["scope_id"] == "browser-task:f" and g["scope_kind"] == "tool"
    assert await mgr.approve(e6, "browser.files", up, "ask")  # 同一任务：不再问
    assert not await mgr.approve(entry("browser-task:g"), "browser.files", up, "ask")  # 别的任务：再问


async def test_payment_timeout_reads_approvals_policy(app):
    """付款等待上限只读 policies/approvals.toml，pam.toml approval_timeout_s 只管发送卡。"""
    app.sentinel.timeout_s = 0.2
    assert app.sentinel.timeout_for(False) == 0.2
    assert app.sentinel.timeout_for(True) == 600


async def test_stop_while_waiting_expires_the_card(app, fake_llm):
    # 停止等审批的回合：卡记 timed_out 并发 approval.decided，端上不再显示成还能批（没人等它了）
    fake_llm.push(send(), "已发送。")
    t = asyncio.create_task(app.agent.run_turn("给 bob 发个消息", session_id="main"))
    rows = await wait_pending(app)
    s0 = app.bus.last_seq()
    assert app.agent.cancel("main")
    await asyncio.gather(t, return_exceptions=True)
    row = app.db.one("SELECT status, decision FROM approvals WHERE approval_id=?", (rows[0]["approval_id"],))
    assert (row["status"], row["decision"]) == ("timed_out", "timed_out")
    assert any(e["event"] == "approval.decided" and e["payload"]["approval_id"] == rows[0]["approval_id"] for e in app.bus.since(s0))
    assert app.db.one("SELECT COUNT(*) AS n FROM outbox")["n"] == 0


# ---------- 收件人作用域规范化（bugs-0.3.8 C1） ----------
def _ctx(app, turn="t1"):
    return ToolContext(session_id="main", origin="chat", turn_id=turn, allow=ALLOW_ALL)


def _msg_tool(app, args=None):
    """直接送审用的发送工具。message.use 的审批由 approval_fn 按参数算（exec_tool_body 在送审前替换），
    直接调 sentinel.gate 时这里照做一遍（04 TA-F3）。"""
    from dataclasses import replace

    tool = app.tools.get("message.use")
    return replace(tool, approval=tool.approval_fn(app, {"action": "send", "to": "bob@example.com", "body": "x", **(args or {})}))


async def _decide_first(app, tool, args, decision, ctx=None, **kw):
    """发起一次需审批的调用，等卡出来后按 decision 决定，返回 GateResult。"""
    t = asyncio.create_task(app.sentinel.gate(tool, args, ctx or _ctx(app)))
    rows = await wait_pending(app)
    app.sentinel.decide(rows[0]["approval_id"], decision, **kw)
    return await asyncio.wait_for(t, 5)


def test_recipient_normalization_forms():
    from pam.jobs.approval_card import recipient_set
    from pam.tasking.sentinel import norm_recipient

    assert norm_recipient("  Bob@Example.com ") == "bob@example.com"
    assert norm_recipient(["Bob@Example.com"]) == "bob@example.com"  # 单元素列表 = 单个值
    assert norm_recipient("['bob@example.com']") == "bob@example.com"  # 旧记录：列表的 str()
    assert norm_recipient(["b@x.com", "A@x.com", "b@x.com", " "]) == "a@x.com, b@x.com"  # 去重、排序、去空
    assert norm_recipient("b@x.com; a@x.com") == norm_recipient(("a@x.com", "b@x.com")) == norm_recipient("['b@x.com', 'a@x.com']")
    assert recipient_set(None) == [] and recipient_set([]) == [] and norm_recipient("") == ""
    assert norm_recipient("[不是列表") == "[不是列表"  # 解析不了的照原文
    assert recipient_set([{"email": "A@x.com"}, {"weird": 1}]) == ['a@x.com', '{"weird": 1}']  # 认不出的元素不丢


def test_scope_of_recipient_list_and_domain(app):
    from pam.tasking.sentinel import scope_of

    t = _msg_tool(app)
    one = scope_of(t, {"recipient": "probe038@example.com"})
    assert one == {"recipient": "probe038@example.com", "domain": "example.com", "channel": "email"}
    assert scope_of(t, {"recipient": ["Probe038@Example.com"]}) == one
    # 多收件人：同域名才给 domain；混了别的域名 / 非邮箱就不给，域名授权匹配不到
    assert scope_of(t, {"recipient": ["b@example.com", "a@example.com"]}) == {"recipient": "a@example.com, b@example.com", "domain": "example.com", "channel": "email"}
    assert scope_of(t, {"recipient": ["a@example.com", "b@evil.com"]}) == {"recipient": "a@example.com, b@evil.com", "channel": "email"}
    assert scope_of(t, {"recipient": ["a@example.com", "13800000000"]}) == {"recipient": "13800000000, a@example.com", "channel": "email"}
    dev = Tool("device.invoke", "", {}, None, approval="ask")
    assert scope_of(dev, {"command": "sms.send", "params": {"to": ["+8613800000002", "+8613800000001"]}}) == \
        scope_of(dev, {"command": "sms.send", "params": {"to": "+8613800000001, +8613800000002"}}) == \
        {"recipient": "+8613800000001, +8613800000002", "channel": "sms"}


async def test_always_grant_from_list_recipient_stored_normalized_and_matches_both_forms(app):
    """C1 复现：模型把收件人传成列表，选「始终拒绝」——存下来的是收件人本身，之后传字符串或列表都命中。"""
    t = _msg_tool(app)
    r = await _decide_first(app, t, {"recipient": ["Probe038@example.com"], "subject": "probe", "body": "hi"}, "deny_always")
    assert not r.allowed
    g = app.db.one("SELECT * FROM grants")
    assert g["scope_kind"] == "recipient" and g["scope_value"] == "probe038@example.com" and g["effect"] == "deny"
    for rec in ("probe038@example.com", ["probe038@example.com"], " PROBE038@example.com ", ("probe038@example.com",)):
        r = await app.sentinel.gate(t, {"recipient": rec, "body": "hi"}, _ctx(app, "t2"))
        assert r.decision == "grant_deny", rec


async def test_always_grant_order_independent_and_no_superset_or_subset_match(app):
    t = _msg_tool(app)
    await _decide_first(app, t, {"recipient": ["b@example.com", "a@example.com"], "body": "hi"}, "allow_always")
    assert app.db.one("SELECT scope_value FROM grants")["scope_value"] == "a@example.com, b@example.com"
    for rec in (["a@example.com", "b@example.com"], ["B@example.com", "a@example.com", "a@example.com"], "a@example.com,b@example.com"):
        r = await app.sentinel.gate(t, {"recipient": rec, "body": "hi"}, _ctx(app, "t2"))
        assert r.decision == "grant_allow", rec
    # 安全边界：收件人集合必须完全相同。多一个人（超集）、少一个人（子集）都不命中，要重新问
    app.sentinel.timeout_s = 0.2
    # 每个写法各用一个回合：同一回合里过期过的对象再送审会直接 deny_repeat（MVP E13），走不到授权匹配
    for i, rec in enumerate((["a@example.com", "b@example.com", "c@example.com"], "a@example.com", ["b@example.com"], ["a@example.com", "eve@evil.com"])):
        r = await app.sentinel.gate(t, {"recipient": rec, "body": "hi"}, _ctx(app, f"t3-{i}"))
        assert r.decision == "timed_out" and not r.allowed, rec


async def test_single_recipient_grant_does_not_match_superset(app):
    """授权给 A，不能放行 A+B（无论 B 写在列表里还是拼在同一个字符串里）。"""
    t = _msg_tool(app)
    await _decide_first(app, t, {"recipient": "a@example.com", "body": "hi"}, "allow_always")
    assert (await app.sentinel.gate(t, {"recipient": ["a@example.com"], "body": "hi"}, _ctx(app, "t2"))).decision == "grant_allow"
    app.sentinel.timeout_s = 0.2
    for i, rec in enumerate((["a@example.com", "b@example.com"], "a@example.com, b@example.com", "a@example.com;eve@evil.com")):
        r = await app.sentinel.gate(t, {"recipient": rec, "body": "hi"}, _ctx(app, f"t3-{i}"))  # 各用一个回合，免得被 deny_repeat 挡在授权匹配之前
        assert r.decision == "timed_out" and not r.allowed, rec


async def test_domain_grant_not_widened_by_mixed_recipients(app):
    """「example.com 始终允许」不放行夹带别的域名收件人的发送。"""
    t = _msg_tool(app)
    await _decide_first(app, t, {"recipient": "a@example.com", "body": "hi"}, "allow_always", scope_kind="domain")
    assert app.db.one("SELECT scope_value FROM grants")["scope_value"] == "example.com"
    assert (await app.sentinel.gate(t, {"recipient": ["b@example.com", "c@example.com"], "body": "hi"}, _ctx(app, "t2"))).decision == "grant_allow"
    app.sentinel.timeout_s = 0.2
    r = await app.sentinel.gate(t, {"recipient": ["b@example.com", "eve@evil.com"], "body": "hi"}, _ctx(app, "t3"))
    assert r.decision == "timed_out" and not r.allowed


def _legacy_grant(app, gid, value, effect="allow", tool="message.send"):
    with app.db.write() as c:
        c.execute("INSERT INTO grants(grant_id,tool,effect,scope_kind,scope_value,lifetime,session_id,source_approval,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                  (gid, tool, effect, "recipient", value, "durable", "main", None, 1.0))


async def test_legacy_list_repr_grant_matches_and_is_shown_readable(app):
    """旧记录（scope_value 是列表的 str()）不改库也能匹配，权限页 / 工具里显示成收件人本身。"""
    from pam.tools.permissions import _perm_active
    from pam.entry.rpc import Rpc

    _legacy_grant(app, "grt_old1", "['Probe038@example.com']", effect="deny")
    _legacy_grant(app, "grt_old2", "['b@example.com', 'a@example.com']")
    t = _msg_tool(app)
    assert (await app.sentinel.gate(t, {"recipient": "probe038@example.com", "body": "hi"}, _ctx(app))).decision == "grant_deny"
    assert (await app.sentinel.gate(t, {"recipient": ["probe038@example.com"], "body": "hi"}, _ctx(app))).decision == "grant_deny"
    assert (await app.sentinel.gate(t, {"recipient": ["a@example.com", "b@example.com"], "body": "hi"}, _ctx(app))).decision == "grant_allow"
    app.sentinel.timeout_s = 0.2
    assert (await app.sentinel.gate(t, {"recipient": "a@example.com", "body": "hi"}, _ctx(app))).decision == "timed_out"  # 旧的两人授权不放行其中一人
    shown = {g["grant_id"]: g["scope_value"] for g in (await Rpc(app, background=lambda c: None).call("grants.list", {}, None))["grants"]}
    assert shown == {"grt_old1": "probe038@example.com", "grt_old2": "a@example.com, b@example.com"}
    views = {g["grant_id"]: g["scope"] for g in (await _perm_active(app, _ctx(app), {}))["grants"]}
    assert views == {"grt_old1": {"recipient": "probe038@example.com"}, "grt_old2": {"recipient": "a@example.com, b@example.com"}}


def test_legacy_grants_normalized_in_place_on_startup(app, fake_llm):
    _legacy_grant(app, "grt_old1", "['Probe038@example.com']")
    _legacy_grant(app, "grt_old2", "b@example.com, a@example.com")
    _legacy_grant(app, "grt_ok", "bob@example.com")
    with app.db.write() as c:  # 非收件人类的不动
        c.execute("INSERT INTO grants(grant_id,tool,effect,scope_kind,scope_value,lifetime,created_at) VALUES('grt_dom','message.send','allow','domain','Example.com','durable',1.0)")
    other = App(app.cfg, llm=fake_llm)  # 重启：启动时就地规范化
    try:
        got = {g["grant_id"]: g["scope_value"] for g in other.db.all("SELECT grant_id, scope_value FROM grants")}
    finally:
        close_app(other)
    assert got == {"grt_old1": "probe038@example.com", "grt_old2": "a@example.com, b@example.com", "grt_ok": "bob@example.com", "grt_dom": "Example.com"}


async def test_pending_approval_with_legacy_scope_writes_normalized_grant(app):
    """升级前就挂着的审批，scope 里还是列表的 str()：决定时写入的授权也是规范写法。"""
    t = _msg_tool(app)
    aid = app.sentinel.prepare_request(t, {"recipient": ["Probe038@example.com"], "body": "hi"},
                               {"recipient": "['probe038@example.com']", "domain": "example.com']"}, _ctx(app), "需要人工确认")
    app.sentinel.decide(aid, "allow_always")
    assert app.db.one("SELECT scope_value FROM grants")["scope_value"] == "probe038@example.com"
    assert (await app.sentinel.gate(t, {"recipient": "probe038@example.com", "body": "hi"}, _ctx(app, "t2"))).decision == "grant_allow"
