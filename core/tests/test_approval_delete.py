# 聊天里删审批卡（付款卡、发送卡、危险命令卡等，用户 11-16「已作废的付款卡删不掉」）：approvals.delete。
# 已结束（已批准 / 已拒绝 / 已作废 / 已过期）的能删，还在等批准的不能（先批准或拒绝）；删了不复活（列表、补推、迟到的结果都不再带它）；别的端收到 approval.deleted。
from __future__ import annotations

import asyncio
import json

import pytest

from pam.store.db import dumps, now
from pam.store.events import APPROVAL_DECIDED, APPROVAL_DELETED
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

PAY = {"kind": "payment", "merchant": "美团 · 示例水到家", "domain": "", "url": "", "amount_minor": 1650, "currency": "CNY", "items": ["景田饮用水18.9L"],
       "summary": "付款", "stage": "pay", "editable": False}


def rpc(app):
    return Rpc(app, lambda coro: asyncio.ensure_future(coro))


def card(app, aid="apr_pay", status="pending", card=None, sid="main", audit=0, **kw):
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,created_at,card,audit) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (aid, "phone.pay", "{}", "{}", "chat", sid, "pending", now(), dumps(card or PAY), audit))
    if status == "voided":
        app.sentinel.void(aid, "stopped")
    elif status == "approved":
        app.sentinel.decide(aid, "allow_once")
    elif status == "denied":
        app.sentinel.decide(aid, "deny")
    elif status == "expired":
        app.sentinel.decide(aid, "timed_out")
    return aid


async def listed(r, sid="main"):
    return [a["approval_id"] for a in (await r.call("approvals.list", {"session_id": sid}))["approvals"]]


async def test_delete_voided_payment_card(app):
    """截图里那张：停下后作废的付款卡，能删；删完列表里没有，别的端收到 approval.deleted，行本身留着。"""
    aid = card(app, status="voided")
    r = rpc(app)
    assert aid in await listed(r)
    v = app.sentinel.view(app.db.one("SELECT * FROM approvals WHERE approval_id=?", (aid,)))
    assert v["status"] == "timed_out" and v["outcome"]["state"] == "voided"
    s0 = app.bus.last_seq()
    assert await r.call("approvals.delete", {"approval_id": aid}) == {"ok": True}
    assert aid not in await listed(r)
    evs = [(e["event"], e["payload"]) for e in app.bus.since(s0) if e["event"] == APPROVAL_DELETED]
    assert evs == [(APPROVAL_DELETED, {"approval_id": aid, "session_id": "main"})]
    assert app.db.one("SELECT deleted_at FROM approvals WHERE approval_id=?", (aid,))["deleted_at"]  # 行留着：审批历史、授权来源按 id 读它
    assert await r.call("approvals.delete", {"approval_id": aid}) == {"ok": True}  # 再点一次（别的端已删）：幂等，不再重发事件
    assert len([e for e in app.bus.since(s0) if e["event"] == APPROVAL_DELETED]) == 1


@pytest.mark.parametrize("status", ["voided", "approved", "denied", "expired"])
async def test_every_ended_state_is_deletable(app, status):
    aid = card(app, status=status)
    r = rpc(app)
    assert await r.call("approvals.delete", {"approval_id": aid}) == {"ok": True}
    assert aid not in await listed(r)


async def test_pending_card_is_refused_with_reason(app):
    aid = card(app)
    r = rpc(app)
    with pytest.raises(RpcError) as e:
        await r.call("approvals.delete", {"approval_id": aid})
    assert e.value.code == "pending" and "等你批准" in str(e.value)
    assert aid in await listed(r)
    assert app.db.one("SELECT status, deleted_at FROM approvals WHERE approval_id=?", (aid,)) == {"status": "pending", "deleted_at": None}
    assert not [e for e in app.bus.since(0) if e["event"] == APPROVAL_DELETED]
    app.sentinel.decide(aid, "deny")  # 处理了就能删
    assert await r.call("approvals.delete", {"approval_id": aid}) == {"ok": True}


async def test_later_card_stays_pending_so_not_deletable(app):
    """定时任务留成「待你批准」的卡仍是待批：不能直接删，要点「不用了」作废后才能删。"""
    aid = card(app)
    with app.db.write() as c:
        c.execute("UPDATE approvals SET later=? WHERE approval_id=?", (json.dumps({"sid": "s1", "tk": "k", "parked_at": now()}), aid))
    r = rpc(app)
    with pytest.raises(RpcError) as e:
        await r.call("approvals.delete", {"approval_id": aid})
    assert e.value.code == "pending"
    await r.call("approval.decide", {"approval_id": aid, "decision": "dismiss"})
    assert await r.call("approvals.delete", {"approval_id": aid}) == {"ok": True}


async def test_unknown_and_audit_rows_are_not_found(app):
    r = rpc(app)
    with pytest.raises(RpcError) as e:
        await r.call("approvals.delete", {"approval_id": "apr_nope"})
    assert e.value.code == "not_found"
    aid = card(app, "apr_auto", status="approved", audit=1)  # 自动放行的审计记录本来就不出卡
    with pytest.raises(RpcError) as e:
        await r.call("approvals.delete", {"approval_id": aid})
    assert e.value.code == "not_found"
    with pytest.raises(RpcError) as e:
        await r.call("approvals.delete", {})
    assert e.value.code == "bad_request"


async def test_deleted_card_does_not_come_back(app):
    """删后不复活：重连补推、重新拉列表、迟到的结果、再决定、重启对账，都不再带它；更早的旧卡也不会因为少了一张被顶进来。"""
    r = rpc(app)
    aid = card(app, status="approved")
    other = card(app, "apr_keep", status="denied")
    assert any(e["event"] in ("approval.requested", APPROVAL_DECIDED) and e["payload"].get("approval_id") == aid for e in app.bus.since(0, 10000))
    assert await r.call("approvals.delete", {"approval_id": aid}) == {"ok": True}
    # 补推表里它的 approval.* 事件已删：断线重连的端补推时拿不到
    assert not [e for e in app.bus.since(0, 10000) if e["event"] in ("approval.requested", "approval.later", APPROVAL_DECIDED) and e["payload"].get("approval_id") == aid]
    assert await listed(r) == [other]
    s0 = app.bus.last_seq()
    app.sentinel.set_outcome(aid, "paid")  # 批准后那一步迟到的结果：照记，不再推（推了端上会把卡画回来）
    assert json.loads(app.db.one("SELECT outcome FROM approvals WHERE approval_id=?", (aid,))["outcome"])["state"] == "paid"
    assert not [e for e in app.bus.since(s0) if e["event"] == APPROVAL_DECIDED]
    app.sentinel.expire_stale()
    assert await listed(r) == [other]
    assert app.db.one("SELECT COUNT(*) AS n FROM approvals WHERE approval_id=?", (aid,))["n"] == 1  # 行还在：审批历史照旧


async def test_window_of_recent_decided_is_not_refilled(app):
    """approvals.list 只带最近 limit 条已决定的：删掉一张后窗口不后移，更早的旧卡不会冒出来。"""
    r = rpc(app)
    ids = [card(app, f"apr_{i}", status="denied") for i in range(4)]
    with app.db.write() as c:
        for i, a in enumerate(ids):
            c.execute("UPDATE approvals SET created_at=? WHERE approval_id=?", (1000 + i, a))
    got = [a["approval_id"] for a in (await r.call("approvals.list", {"session_id": "main", "limit": 2}))["approvals"]]
    assert got == ["apr_2", "apr_3"]
    await r.call("approvals.delete", {"approval_id": "apr_3"})
    got = [a["approval_id"] for a in (await r.call("approvals.list", {"session_id": "main", "limit": 2}))["approvals"]]
    assert got == ["apr_2"]


async def test_delete_does_not_touch_other_card_or_message(app):
    r = rpc(app)
    app.session_store.main_session_id()
    mid = app.session_store.add_message("main", "assistant", "我去买水", created_at=now() - 10)
    a, b = card(app, "apr_a", status="voided"), card(app, "apr_b", status="approved")
    await r.call("approvals.delete", {"approval_id": a})
    assert await listed(r) == [b]
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", (mid,))["content"] == "我去买水"
