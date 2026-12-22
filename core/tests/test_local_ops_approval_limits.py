# C03-01：本机回环的内部登录（local_ops）能批普通卡，但不能批付款、危险命令，也不能放「以后都」。本人设备不受影响。
import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc
from pam.identity import trust

LOOP = trust.conn_origin("127.0.0.1", False, "lan")
INTERNAL = SimpleNamespace(who={"node_id": "script-1", "platform": "web", "internal": True}, node_ids=set(), origin=LOOP)
OWNER = SimpleNamespace(who={"node_id": "mac-1", "platform": "macos"}, node_ids={"mac-1"}, origin=LOOP)


def pending(app, aid, kind):
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,reason,created_at,card) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (aid, "phone.task.tap", json.dumps({}), json.dumps({"channel": "app"}), "chat", "main", "pending", "x", time.time(), json.dumps({"kind": kind})))


async def call(app, p, conn):
    return await Rpc(app, asyncio.ensure_future).call("approval.decide", p, conn)


@pytest.mark.parametrize("kind", ["payment", "danger"])
async def test_local_ops_cannot_decide_payment_or_danger(app, kind):
    pending(app, "apr_k", kind)
    with pytest.raises(RpcError) as e:
        await call(app, {"approval_id": "apr_k", "decision": "allow_once"}, INTERNAL)
    assert e.value.code == "forbidden"
    assert app.db.one("SELECT status FROM approvals WHERE approval_id='apr_k'")["status"] == "pending"


@pytest.mark.parametrize("d", ["allow_always", "deny_always"])
async def test_local_ops_cannot_set_standing_rules(app, d):
    pending(app, "apr_s", "send")
    with pytest.raises(RpcError) as e:
        await call(app, {"approval_id": "apr_s", "decision": d}, INTERNAL)
    assert e.value.code == "forbidden"


async def test_owner_device_is_not_blocked_by_the_new_check(app):
    pending(app, "apr_o", "danger")
    try:
        await call(app, {"approval_id": "apr_o", "decision": "deny"}, OWNER)
    except RpcError as e:
        assert e.code != "forbidden"
