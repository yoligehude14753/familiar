# 付款只在卡上核对后批（R3-08、DEC-17）：系统通知上来的付款批准（含旧通知残留的按钮）Core 不收，拒绝照收；发送类照旧能在通知上批。
# 跑：uv run pytest tests/test_pay_notification.py
import asyncio
import json
import time

import pytest

from approval_helpers import click, label_card
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


class Conn:
    def __init__(self):
        self.who, self.node_ids = {"node_id": "android-1", "platform": "android"}, {"android-1"}


def pending(app, aid, card, tool="phone.task.approve"):
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,reason,created_at,card) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (aid, tool, json.dumps({}), json.dumps({}), "chat", "main", "pending", "付款类动作逐笔确认", time.time(), json.dumps(card)))
    return aid


PAY = {"kind": "payment", "merchant": "某 App · 某店", "amount_minor": 1650, "currency": "CNY", "items": ["桶装水 ×1"]}
SEND = {"kind": "send", "channel": "email", "recipient": "a@example.com", "body": "你好"}


def status(app, aid):
    return app.db.one("SELECT status FROM approvals WHERE approval_id=?", (aid,))["status"]


@pytest.mark.parametrize("decision", ["allow_once", "allow_session", "allow_always"])
async def test_payment_approve_from_notification_refused(app, decision):
    aid = pending(app, "apr_pay1", PAY)
    label_card(app, aid)
    with pytest.raises(RpcError) as e:
        await Rpc(app, asyncio.create_task).call("approval.decide", {"approval_id": aid, "decision": decision, "via": "notification"}, Conn())
    assert e.value.code == "bad_request" and "点开卡核对" in str(e.value)
    assert status(app, aid) == "pending"


async def test_payment_deny_from_notification_and_approve_on_card_ok(app, fake_llm):
    rpc = Rpc(app, asyncio.create_task)
    a = pending(app, "apr_pay2", PAY)
    await click(app, fake_llm, {"approval_id": a, "decision": "deny", "via": "notification"}, Conn())
    assert status(app, a) == "denied"
    b = pending(app, "apr_pay3", PAY)
    await click(app, fake_llm, {"approval_id": b, "decision": "allow_once", "via": "card"}, Conn())
    assert status(app, b) == "approved"


async def test_send_still_approvable_from_notification(app, fake_llm):
    aid = pending(app, "apr_send1", SEND, tool="mail.send")
    await click(app, fake_llm, {"approval_id": aid, "decision": "allow_once", "via": "notification"}, Conn())
    assert status(app, aid) == "approved"
