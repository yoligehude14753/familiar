# 发邮件这条路径的开关（modules: mail_send，默认关，依赖 accounts）：关着时工具说明和参数、放权、技能、审批都看不到邮件；读邮件仍归 accounts。
# 开着时下发给模型的说明和参数与注册时逐字相同。全部按结构检查（模块表、schema 字段、归属），不猜关键字。
# 跑：uv run pytest tests/test_mail_send_module.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import json

from pam.store.db import new_id
from pam.base.tool_api import AUDIENCES, ToolContext
from pam.tools import mail as mail_tool, message as message_tool, permissions as permissions_tool

CTX = ToolContext(session_id="main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)


def shown(app) -> dict:
    out = {}
    for a in AUDIENCES:
        for s in app.tools.openai_schemas(audience=a, app=app, ctx=ToolContext(session_id="main", audience=a, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)):
            out[(a, s["function"]["name"])] = s["function"]
    return out


def tool_view(app, name: str, audience: str = "chat"):
    return shown(app).get((audience, name.replace(".", "__")))


def test_registry_declares_mail_send_off_by_default(app):
    spec = app.modules.specs["mail_send"]
    assert spec.default is False and spec.requires == ("accounts",) and not spec.core
    assert app.modules.enabled("mail_send") is False
    app.modules.set("mail_send", True)
    assert app.modules.enabled("mail_send") and app.modules.enabled("accounts")  # 打开会一并打开依赖


def test_everything_off_shows_no_mail_use_and_message_is_sms_only(app):
    assert tool_view(app, mail_tool.NAME) is None
    f = tool_view(app, message_tool.NAME)
    props = f["parameters"]["properties"]
    assert props["channel"]["enum"] == ["sms"] and not {"subject", "attachments"} & set(props)
    assert f["description"].endswith(message_tool.DESC_SMS)


def test_accounts_on_mail_send_off_keeps_read_actions_only(app):
    app.modules.set("accounts", True)
    f = tool_view(app, mail_tool.NAME)
    props = f["parameters"]["properties"]
    assert props["action"]["enum"] == list(mail_tool.READS)
    assert not set(mail_tool.SEND_ONLY_PARAMS) & set(props)
    assert f["description"].endswith(mail_tool.DESC_READ)
    assert app.tools.get(mail_tool.NAME).parameters["properties"]["action"]["enum"] == list(mail_tool.ACTIONS)  # 注册的原样不动


def test_mail_send_on_gives_registered_text_and_schema(app):
    app.modules.set("mail_send", True)
    f = tool_view(app, mail_tool.NAME)
    assert f["description"].endswith(mail_tool.DESC) and f["parameters"] == mail_tool.PARAMS
    m = tool_view(app, message_tool.NAME)
    assert m["parameters"]["properties"]["channel"]["enum"] == list(message_tool.CHANNELS)
    assert m["description"].endswith(message_tool.DESC)


def test_grant_channel_enum_follows_switch(app):
    def enum(_):
        return tool_view(app, "permissions")["parameters"]["properties"]["channel"]["enum"]

    assert "email" not in enum("off") and enum("off") == [c for c in permissions_tool.GRANT_CHANNELS if c != "email"]
    app.modules.set("mail_send", True)
    assert enum("on") == list(permissions_tool.GRANT_CHANNELS)


def test_grant_for_email_belongs_to_mail_send(app):
    own = app.modules.call_owner
    for a in ({"channel": "email"}, {"channel": "mail"}, {"recipient": "a@example.com"}, {"recipient": "a@example.com", "channel": "email"}):
        assert own("permissions.grant", a) == "mail_send"
    plain = app.modules.owner_of_tool("permissions.grant")
    assert plain != "mail_send"
    for a in ({"channel": "sms"}, {"recipient": "+8613800000000"}, {"domain": "example.com"}, {"recipient": "x", "channel": "sms"}):
        assert own("permissions.grant", a) == plain
    assert own("permissions.revoke", {"channel": "email"}) == plain
    assert app.modules.call_off("permissions.grant", {"channel": "email"}) == app.modules.specs["mail_send"].name_zh
    app.modules.set("mail_send", True)
    assert app.modules.call_off("permissions.grant", {"channel": "email"}) is None


def test_mail_skill_listed_only_when_mail_send_on(app):
    names = lambda: {s["name"] for s in app.skills.list()}  # noqa: E731
    assert "email_management" not in names()
    app.modules.set("mail_send", True)
    assert "email_management" in names()


async def test_send_draft_and_email_channel_refused_while_off_read_still_routes(app):
    app.modules.set("accounts", True)
    own = app.modules.call_owner
    for act in ("draft", "send", "reply", "forward"):
        assert own(mail_tool.NAME, {"action": act}) == "mail_send"
        assert app.modules.call_off(mail_tool.NAME, {"action": act}) == app.modules.specs["mail_send"].name_zh
    for act in mail_tool.READS:
        assert own(mail_tool.NAME, {"action": act}) == "accounts" and app.modules.call_off(mail_tool.NAME, {"action": act}) is None
    out = await app.tool_executor.exec_tool(new_id("call"), "mail.use", {"action": "send", "to": "a@example.com", "subject": "s", "body": "b"}, CTX, "m1")
    assert app.modules.specs["mail_send"].name_zh in out["content"]
    assert app.modules.device_owner("email.send") == "mail_send"


async def test_turning_off_closes_pending_mail_approvals(app):
    app.modules.set("mail_send", True)
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    args = {"action": "send", "channel": "email", "to": ["a@example.com"], "subject": "s", "body": "b"}
    aid = new_id("apr")
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,session_id,status,created_at) VALUES(?,?,?,?,?,?)",
                  (aid, "message.use", json.dumps(args), ctx.session_id, "pending", 0))
    app.modules.set("mail_send", False)
    assert app.db.one("SELECT status FROM approvals WHERE approval_id=?", (aid,))["status"] != "pending"
