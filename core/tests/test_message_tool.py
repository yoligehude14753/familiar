# message.use：email 经审批（改写正文）后交给 mail_tool.send_mail、拒绝不发；sms 走 Android 节点 message.send；channel 路由不弹 Core 卡；
# draft 只记 outbox；旧名 message.send 仍能调但不下发给模型。全部用假实现，不连真实邮箱 / 手机。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json
import sys
import types

import pytest

from conftest import tool_call
from pam.tools import message as message_tool
from pam.base.tool_api import ToolContext


@pytest.fixture
def mt(app):
    if app.tools.get(message_tool.NAME) is None:  # 旧名 message.send 只是别名，跟着 message.use 一起登记（04 TA-F3）
        message_tool.register(app.tools)
    app.modules.set("accounts", True)
    app.modules.set("mail_send", True)  # 邮件渠道的发送和草稿归「发邮件」（默认关）
    return app


@pytest.fixture
def fake_mail(monkeypatch):
    """假 send_mail：记下参数；pam.tools.mail 在不在都能用。"""
    calls = []

    async def send_mail(app, ctx, *, to, subject, body, cc=None, bcc=None, attachments=None, in_reply_to=None, references=None):
        calls.append({"to": to, "subject": subject, "body": body, "attachments": attachments})
        return {"status": "sent", "message_id": "<m1@x>", "outbox_id": "out_fake", "to": to, "subject": subject, "body": body}

    try:
        import pam.tools.mail as real  # noqa: F401
        monkeypatch.setattr("pam.tools.mail.send_mail", send_mail)
    except ImportError:
        mod = types.ModuleType("pam.tools.mail")
        mod.send_mail = send_mail
        monkeypatch.setitem(sys.modules, "pam.tools.mail", mod)
    return calls


async def wait_pending(app, n=1, timeout=5):
    for _ in range(int(timeout / 0.05)):
        rows = app.sentinel.list("pending")
        if len(rows) >= n:
            return rows
        await asyncio.sleep(0.05)
    raise AssertionError("no pending approval")


def email(body="你好"):
    return tool_call(message_tool.NAME, action="send", channel="email", to=["bob@example.com"], subject="hi", body=body)


async def test_email_send_after_edit(mt, fake_llm, fake_mail):
    app = mt
    fake_llm.push(email(), "已发送。")
    t = asyncio.create_task(app.agent.run_turn("给 bob 发邮件", session_id="main"))
    rows = await wait_pending(app)
    assert not t.done() and fake_mail == []
    app.sentinel.decide(rows[0]["approval_id"], "allow_once", edited_payload={**json.loads(rows[0]["payload"]), "body": "改写后的正文"})
    r = await asyncio.wait_for(t, 5)
    assert r["tool_calls"][0]["status"] == "ok"
    assert fake_mail == [{"to": ["bob@example.com"], "subject": "hi", "body": "改写后的正文", "attachments": None}]
    out = json.loads(r["tool_calls"][0]["content"])
    assert out["status"] == "sent" and out["outbox_id"] == "out_fake"


async def test_email_deny_not_sent(mt, fake_llm, fake_mail):
    app = mt
    fake_llm.push(email(), "被拒绝了。")
    t = asyncio.create_task(app.agent.run_turn("发邮件", session_id="main"))
    rows = await wait_pending(app)
    app.sentinel.decide(rows[0]["approval_id"], "deny")
    r = await asyncio.wait_for(t, 5)
    assert r["tool_calls"][0]["status"] == "denied" and fake_mail == []


def _phone(app, ok=True, result=None):
    sent = []
    app.nodes.register("phone", "手机", "android", [{"name": "message.send"}])

    async def send(frame):
        sent.append(frame)
        asyncio.get_running_loop().call_soon(app.nodes.resolve, frame["id"], ok, result, None if ok else "没有短信权限")

    app.nodes.attach("phone", send)
    return sent


async def test_sms_via_android(mt):
    app = mt
    sent = _phone(app, result={"message_id": "m1"})
    h = app.tools.get(message_tool.NAME).handler
    r = await h(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "send", "channel": "sms", "to": "+86 138 0000 0000", "body": "到了"})
    assert r["status"] == "sent" and r["message_id"] == "m1"
    assert sent[0]["command"] == "message.send" and sent[0]["params"] == {"to": "+86 138 0000 0000", "body": "到了"}
    ob = app.db.one("SELECT * FROM outbox WHERE outbox_id=?", (r["outbox_id"],))
    assert (ob["channel"], ob["via"], ob["status"], ob["external_id"]) == ("sms", "android", "sent", "m1")


async def test_sms_failures(mt):
    app = mt
    h = app.tools.get(message_tool.NAME).handler
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    r = await h(app, ctx, {"action": "send", "channel": "sms", "to": "bob", "body": "x"})
    assert "手机号" in r["error"]
    r = await h(app, ctx, {"action": "send", "channel": "sms", "to": "10086", "body": "x"})  # 没有手机
    assert r["status"] == "failed" and "不要自动重发" in r["note"]
    assert app.db.one("SELECT status FROM outbox WHERE outbox_id=?", (r["outbox_id"],))["status"] == "failed"
    _phone(app, ok=False)
    r = await h(app, ctx, {"action": "send", "channel": "sms", "to": "10086", "body": "x"})
    assert r["status"] == "failed" and "没有短信权限" in r["error"]
    app.nodes.register("phone", "手机", "android", [])  # 不是默认助理：没有 message.send
    r = await h(app, ctx, {"action": "send", "channel": "sms", "to": "10086", "body": "x"})
    assert "默认助理" in r["error"]


async def test_channel_value_channel_is_unknown_and_sends_nothing(mt):
    app = mt
    bad = {"action": "send", "channel": "channel", "to": "c1", "body": "hi"}
    assert message_tool.approval(app, bad) == "never"  # 参数不合法：不弹卡，handler 直接报错
    assert message_tool.approval(app, {"action": "send", "channel": "sms", "to": "10086", "body": "x"}) == "ask"
    assert message_tool.approval(app, {"action": "send", "to": "bob@example.com", "body": "x"}) == "ask"
    assert message_tool.approval(app, {"action": "draft", "channel": "email"}) == "never"
    r = await app.tools.get(message_tool.NAME).handler(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), bad)
    assert r["error"] == "channel 只能是 email / sms"
    assert not app.db.all("SELECT * FROM outbox")  # 没有发出任何东西，也没有记发送行
    assert app.tools.get(message_tool.NAME).parameters["properties"]["channel"]["enum"] == ["email", "sms"]


# ---------- 收件人是用户本人（bugs-0.3.7 A4：定时提醒到点被做成「给 self 发短信」） ----------
@pytest.mark.parametrize("to", ["self", "me", "用户", "我", ["self"], "User"])
def test_self_recipient_no_card(mt, to):
    """参数一看就不合法（self / 不是号码）就不弹审批卡，handler 直接把原因回给模型。"""
    app = mt
    for ch in ("sms", "email"):
        assert message_tool.approval(app, {"action": "send", "channel": ch, "to": to, "body": "提醒"}) == "never"
    assert message_tool.approval(app, {"action": "send", "channel": "sms", "to": "bob", "body": "x"}) == "never"  # 不是号码，handler 会拒
    assert message_tool.approval(app, {"action": "send", "channel": "sms", "to": "+8613800000000", "body": "x"}) == "ask"


async def test_self_recipient_rejected_in_turn(mt, fake_llm, fake_mail):
    app = mt
    sent = _phone(app, result={"message_id": "m1"})
    fake_llm.push(tool_call(message_tool.NAME, action="send", channel="sms", to="self", body="reminder-037"), "知道了。")
    r = await asyncio.wait_for(app.agent.run_turn("x", session_id="main"), 5)
    tc = r["tool_calls"][0]
    assert tc["status"] == "error" and app.sentinel.list(None) == [] and sent == [] and fake_mail == []
    out = json.loads(tc["content"])
    assert "用户本人" in out["error"] and "notify" in out["error"] and "最后那条回复" in out["error"]
    assert app.db.one("SELECT COUNT(*) AS n FROM outbox")["n"] == 0  # 没留下发送记录
    # draft 同样拒绝
    h = app.tools.get(message_tool.NAME).handler
    assert "用户本人" in (await h(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "draft", "channel": "sms", "to": "我", "body": "x"}))["error"]


async def test_draft_no_approval(mt, fake_llm, fake_mail):
    app = mt
    fake_llm.push(tool_call(message_tool.NAME, action="draft", channel="email", to="bob@example.com", subject="hi", body="草稿"), "起草好了。")
    r = await asyncio.wait_for(app.agent.run_turn("起草一封邮件", session_id="main"), 5)
    assert r["tool_calls"][0]["status"] == "ok" and app.sentinel.list(None) == [] and fake_mail == []
    out = json.loads(r["tool_calls"][0]["content"])
    assert out["status"] == "draft" and out["to"] == ["bob@example.com"]
    ob = app.db.one("SELECT * FROM outbox WHERE outbox_id=?", (out["outbox_id"],))
    assert (ob["status"], ob["via"], ob["body"]) == ("draft", "draft", "草稿")


async def test_legacy_alias(mt, fake_llm, fake_mail):
    app = mt
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    wires = [s["function"]["name"] for s in app.tools.openai_schemas(audience="chat", app=app, ctx=ctx)]
    assert "message__use" in wires and "message__send" not in wires
    fake_llm.push(tool_call("message.send", recipient="bob@example.com", subject="hi", body="旧接口"), "已发送。")
    t = asyncio.create_task(app.agent.run_turn("发", session_id="main"))
    rows = await wait_pending(app)
    app.sentinel.decide(rows[0]["approval_id"], "allow_once")
    r = await asyncio.wait_for(t, 5)
    assert r["tool_calls"][0]["status"] == "ok"
    assert fake_mail[0]["to"] == ["bob@example.com"] and fake_mail[0]["body"] == "旧接口"
