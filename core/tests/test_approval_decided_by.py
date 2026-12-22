# 审批记下是谁、从哪里定的（approvals.decided_by，0.3.9.29 真机：旁聊里小红书「+」那张卡 20:35:41 被批准，查不出是哪台设备、哪个入口批的）：
# 端上 approval.decide 记设备 node_id、设备名、客户端平台、卡上还是通知上、登录身份，不记令牌；Core 自动定的记 auto，按「不再问」定的记 rule + grant_id，
# 过期记 timeout。已决定的卡带 Core 拼好的一句 decided_where（「在 Mac 上批准」），端上照着显示。
# 跑：uv run pytest tests/test_approval_decided_by.py
from pam.base.tool_api import ALLOW_ALL

import asyncio
import json
import time

import pytest

from approval_helpers import click, row as row_of
from pam.identity import trust
from pam.entry.rpc import Rpc
from pam.tasking.sentinel import decided_where, decider
from pam.base.tool_api import Tool, ToolContext


class Conn:
    def __init__(self, who, origin=None):
        self.who, self.node_ids = who, {who.get("node_id")} if who.get("node_id") else set()
        self.origin = origin


def pending(app, aid="apr_t1"):
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,reason,created_at,card) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (aid, "phone.task.tap", json.dumps({"label": "发布"}), json.dumps({"channel": "app", "recipient": "com.example.app:outbound"}),
                   "chat", "main", "pending", "需要人工确认", time.time(), json.dumps({"kind": "send", "channel": "app", "intent": "发布"})))
    return aid


def by_of(app, aid):
    return json.loads(app.db.one("SELECT decided_by FROM approvals WHERE approval_id=?", (aid,))["decided_by"])


@pytest.mark.parametrize("who,via,want,where", [
    ({"node_id": "mac-1", "platform": "macos", "display_name": "某人的 MacBook"}, None,
     {"via": "card", "node_id": "mac-1", "platform": "macos", "device": "某人的 MacBook", "identity": "device"}, "在 Mac 上批准"),
    ({"node_id": "android-1", "platform": "android", "display_name": "android-1"}, "notification",
     {"via": "notification", "node_id": "android-1", "platform": "android", "device": "某某手机", "identity": "device"}, "在手机通知上批准"),
    ({"node_id": "web-1", "platform": "web", "display_name": "浏览器", "internal": True}, "card",
     {"via": "card", "node_id": "web-1", "platform": "web", "device": "浏览器", "identity": "internal"}, "在网页上批准"),
])
async def test_client_decision_records_device_entry_and_identity(app, fake_llm, who, via, want, where):
    if who["node_id"] == "android-1":
        with app.db.write() as c:
            c.execute("INSERT INTO devices(node_id,platform,display_name,last_seen_at,created_at) VALUES(?,?,?,?,?)",
                      ("android-1", "android", "某某手机", time.time(), time.time()))
    aid = pending(app)
    p = {"approval_id": aid, "decision": "allow_once", **({"via": via} if via else {})}
    await click(app, fake_llm, p, Conn({**who, "noise_pub": "pub-key", "access_token": "tok-secret"},
                                       trust.conn_origin("127.0.0.1", False, "lan")))  # 内部登录要从本机回环来才能批卡
    out = {"approval": app.sentinel.view(row_of(app, aid))}  # 点的这一下发一条消息，决定由主模型那一轮做（M65）：之后再看卡
    assert by_of(app, aid) == want
    raw = app.db.one("SELECT decided_by FROM approvals WHERE approval_id=?", (aid,))["decided_by"]
    assert "tok-secret" not in raw and "pub-key" not in raw  # 不记令牌、密钥
    assert out["approval"]["decided_by"] == want and out["approval"]["decided_where"] == where


async def test_deny_and_unknown_via(app, fake_llm):
    aid = pending(app)
    await click(app, fake_llm, {"approval_id": aid, "decision": "deny", "via": "瞎写"}, Conn({"node_id": "mac-1", "platform": "macos"}))
    out = {"approval": app.sentinel.view(row_of(app, aid))}
    assert by_of(app, aid)["via"] == "card" and out["approval"]["decided_where"] == "在 Mac 上拒绝"


def test_timeout_and_core_closing_have_no_line(app):
    aid = pending(app)
    row = app.sentinel.decide(aid, "timed_out")
    assert json.loads(row["decided_by"]) == {"via": "timeout"} and "decided_where" not in app.sentinel.view(row)
    aid2 = pending(app, "apr_t2")
    row = app.sentinel.decide(aid2, "deny")
    assert json.loads(row["decided_by"]) == {"via": "system"} and "decided_where" not in app.sentinel.view(row)


def test_audit_rows_say_auto_or_rule(app):
    tool = Tool("phone.task.tap", "", {"type": "object"}, None, location="node", approval="ask")
    ctx = ToolContext(session_id="main", origin="chat", turn_id="prun_1", allow=ALLOW_ALL)
    app.sentinel.audit(tool, {"label": "发布"}, {}, ctx, "auto_allow", "「发布」在底部标签栏上，点了只进发布入口，不会发出去")
    app.sentinel.audit(tool, {"label": "发送"}, {}, ctx, "auto_allow", "grant grt_abc")
    rows = app.db.all("SELECT * FROM approvals WHERE audit=1 AND turn_id='prun_1' ORDER BY rowid")
    assert [json.loads(r["decided_by"]) for r in rows] == [{"via": "auto"}, {"via": "rule", "grant_id": "grt_abc"}]
    assert [app.sentinel.view(r)["decided_where"] for r in rows] == ["自动批准，没有问你", "按你设的「不再问」批准"]


def test_old_rows_without_record_are_unchanged(app):
    aid = pending(app)
    with app.db.write() as c:
        c.execute("UPDATE approvals SET status='approved', decision='allow_once', decided_at=? WHERE approval_id=?", (time.time(), aid))
    v = app.sentinel.view(app.db.one("SELECT * FROM approvals WHERE approval_id=?", (aid,)))
    assert "decided_by" not in v and "decided_where" not in v


def test_english_lines_and_process_call():
    assert decided_where({"via": "card", "platform": "macos"}, True, "en") == "Approved on Mac"
    assert decided_where({"via": "notification", "platform": "android"}, False, "en") == "Declined from a phone notification"
    assert decided_where({"via": "card", "platform": "core"}, True) == "在另一台 Familiar 上批准"
    assert decided_where({"via": "timeout"}, False) is None
    assert decider(None) == {"via": "card", "identity": "local"}
