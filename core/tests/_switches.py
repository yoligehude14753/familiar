# 测试用的两个小开关（不进 conftest，免得和别的分支抢同一个文件）。
from __future__ import annotations

import pytest


def tracking_on(monkeypatch) -> None:
    """goals.tracking.enabled 打开：tracking 工具才会下发。"""
    from pam.base import design

    real = design.policy

    class On:
        def __init__(self, p):
            self.p = p

        def get(self, key, default=None):
            return True if key == "tracking.enabled" else self.p.get(key, default)

        def __getattr__(self, name):
            return getattr(self.p, name)

    monkeypatch.setattr(design, "policy", lambda d: On(real(d)) if d == "goals" else real(d))


@pytest.fixture(autouse=True)
def mail_send_on(app):
    """message.use 的邮件渠道归「发邮件」模块（默认关）：用例先打开。
    autouse：import 进哪个测试文件，就只在那个文件里生效。"""
    app.modules.set("mail_send", True)


def send_tool(app, args: dict | None = None):
    """直接调 sentinel.gate 用的发送工具。别名的审批由 approval_fn 按参数算（exec_tool_body 在送审前替换成算出来的值），
    直接送审时照做一遍；否则拿到的是 approval="never"，不出卡（04 TA-F3）。"""
    from dataclasses import replace

    app.modules.set("mail_send", True)
    tool = app.tools.get("message.use")
    return replace(tool, approval=tool.approval_fn(app, {"action": "send", "to": "bob@example.com", "body": "x", **(args or {})}))


@pytest.fixture
def mail_ok(monkeypatch):
    """email 发送成功（outbox 记一行 sent）：测试环境没有邮箱配置，真实发送会失败，而失败的发送现在记成工具失败。"""
    from pam.tools import message as msg
    from pam.tools import outward

    async def _email(app, ctx, a):
        to = ", ".join(msg.names(a.get("to")))
        body = str(a.get("body") or "")
        oid = outward.record(app, ctx, channel="email", via="smtp", recipient=to, subject=str(a.get("subject") or ""), body=body, status="sent")
        return {"status": "sent", "outbox_id": oid, "channel": "email", "to": to, "body": body, "note": "已发出"}

    monkeypatch.setattr(msg, "_email", _email)
