# 权限页用到的 Core 接口（settings-permissions 4.14）：node.register 带 permissions、devices.list 带出、
# 旧客户端不报时保留上次的值；grants.list 只列跨会话仍有效的选择，grants.revoke 撤销。
# 跑：uv run pytest tests/test_settings_permissions.py
import asyncio

from _switches import mail_send_on  # noqa: F401  message.use 发邮件归「发邮件」模块（默认关）
import time

import pytest

from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）


async def test_node_permissions_and_grants(client, app):  # noqa: F811
    tok = (await login(client, app))["access_token"]
    w, _ = await connect(client, tok)

    perms = {"screen_recording": "denied", "notifications": "granted"}
    assert (await w.req("node.register", {"node_id": "mac1", "platform": "macos", "commands": [], "permissions": perms}))["result"] == {}
    dev = {d["node_id"]: d for d in (await w.req("devices.list"))["result"]["devices"]}
    assert dev["mac1"]["permissions"] == perms
    # 旧客户端重报不带 permissions：保留上次的值
    await w.req("node.register", {"node_id": "mac1", "platform": "macos", "commands": []})
    dev = {d["node_id"]: d for d in (await w.req("devices.list"))["result"]["devices"]}
    assert dev["mac1"]["permissions"] == perms
    bad = await w.req("node.register", {"node_id": "mac1", "commands": [], "permissions": {"x": "yes"}})
    assert bad["error"]["code"] == "bad_request"
    # Muse 格式 enabled_permissions[]：这条连接是 mac1，不能代表另一台设备 ph1（报文不建立节点写权）
    bad_alias = await w.req("client.register_capabilities", {"client_id": "ph1", "platform": "android", "capabilities": {}, "enabled_permissions": ["location"]})
    assert bad_alias["error"]["code"] == "forbidden"
    assert "ph1" not in {d["node_id"] for d in (await w.req("devices.list"))["result"]["devices"]}
    # 手机自己的连接上报自己的能力
    phone = await login(client, app, "ph1", "android")
    pw, ok = await connect(client, phone["access_token"], node_id="ph1")
    assert ok["type"] == "hello_ok"
    await pw.req("client.register_capabilities", {"client_id": "ph1", "platform": "android", "capabilities": {}, "enabled_permissions": ["location"]})
    dev = {d["node_id"]: d for d in (await w.req("devices.list"))["result"]["devices"]}
    assert dev["ph1"]["permissions"] == {"location": "granted"}
    await pw.ws.close()

    t = time.time()
    with app.db.write() as c:
        for gid, life, at, sid in (("g_d", "durable", t, None), ("g_t", "today", t, None), ("g_old", "today", t - 3 * 86400, None), ("g_s", "session", t, "s1")):
            c.execute("INSERT INTO grants(grant_id,tool,effect,scope_kind,scope_value,lifetime,session_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                      (gid, "message.use", "allow", "recipient", "a@b.c", life, sid, at))
    # 「今天有效」已取消（只剩永久授权和「只对这个任务」）：旧的 today 行不再列出，只列永久的
    grants = (await w.req("grants.list"))["result"]["grants"]
    assert [g["grant_id"] for g in grants] == ["g_d"]
    assert grants[0]["source_approval"] is None  # 手写的没有来源卡
    assert (await w.req("grants.revoke", {"grant_id": "g_d"}))["result"] == {}
    assert (await w.req("grants.list"))["result"]["grants"] == []
    e = (await w.req("grants.revoke", {"grant_id": "g_d"}))["error"]
    assert e["code"] == "not_found" and "g_d" not in e["message"]


async def test_always_allow_listed_with_source_then_revoke_asks_again(app, fake_llm):
    """审批卡「始终允许」→ 权限页能看到（对象、动作、授予时间、来源卡）→ 下次不问 → 撤销后下次重新弹卡。"""
    from approval_helpers import click
    from pam.entry.rpc import Rpc
    from test_sentinel import send, wait_pending

    rpc = Rpc(app, asyncio.create_task)
    fake_llm.push(send())
    t = asyncio.create_task(app.agent.run_turn("给 bob 发", session_id="main"))
    aid = (await wait_pending(app))[0]["approval_id"]
    await click(app, fake_llm, {"approval_id": aid, "decision": "allow_always", "scope": "recipient"}, after=[send(), "已发出。"])  # 点卡 = 一条消息，主模型调 approval.decide
    await t
    [g] = (await rpc.call("grants.list", {}))["grants"]
    assert (g["tool"], g["effect"], g["scope_kind"], g["scope_value"], g["lifetime"]) == ("channel:email", "allow", "recipient", "bob@example.com", "durable")
    assert g["channel"] == "email"
    assert g["created_at"] and g["source_approval"]["approval_id"] == aid and g["source_approval"]["session_id"] == "main"
    assert g["source_approval"]["recipient_display"] and g["source_approval"]["decided_at"]

    fake_llm.push(send(), "ok")
    r = await app.agent.run_turn("再发 bob", session_id="main")
    assert r["tool_calls"][0]["approval"]["decision"] == "grant_allow"

    await rpc.call("grants.revoke", {"grant_id": g["grant_id"]})
    assert (await rpc.call("grants.list", {}))["grants"] == []
    fake_llm.push(send(), "ok")
    t = asyncio.create_task(app.agent.run_turn("又发 bob", session_id="main"))
    again = await wait_pending(app)
    assert again[0]["approval_id"] != aid and again[0]["status"] == "pending"
    app.sentinel.decide(again[0]["approval_id"], "deny")
    await t


# ---------- permissions.index（M67）：权限页底部「其他权限」 ----------
def _wheres() -> set[str]:
    import json
    from pathlib import Path

    return set(json.loads((Path(__file__).resolve().parents[2] / "proto" / "permission_wheres.json").read_text(encoding="utf-8"))["wheres"])


async def test_permissions_index_wheres_known_and_registry_backed(app):
    """每个 where 都在端上认识的名单里；每组对应的登记项都在权限登记表里、且都有用户能改的入口（不是 none:）。"""
    import tomllib
    from pathlib import Path

    from pam.entry.rpc import Rpc

    reg = {p["id"]: p for p in tomllib.loads((Path(__file__).resolve().parents[1] / "src/pam/data/permission_registry.toml").read_text(encoding="utf-8"))["permission"]}
    groups = (await Rpc(app, asyncio.create_task).call("permissions.index", {}))["groups"]
    assert {g["id"] for g in groups} == {"bg_paid", "features", "proactive", "devices", "share"}  # 密码页已删（D7）：vault 组跟着下线
    for g in groups:
        assert g["where"] in _wheres() and g["title_key"] == f"perm_index.{g['id']}"
        assert set(g) <= {"id", "title_key", "where", "count"}
    from pam.base import permission_index

    for d in permission_index.groups_def():
        assert d["registry"] and d["where"] in _wheres()
        for rid in d["registry"]:
            assert rid in reg and not reg[rid]["user_where"].startswith("none:"), rid


async def test_permissions_index_counts_match_direct_queries(app):
    """count 只有设备和共享算力两组给，和直接查出来的条数一致；其余组没有 count 字段。"""
    from pam.entry.rpc import Rpc

    rpc = Rpc(app, asyncio.create_task)
    for n in ("idx_a", "idx_b", "idx_gone"):
        app.auth.upsert_device(n, "android", n)
    with app.db.write() as c:
        c.execute("UPDATE devices SET removed_at=? WHERE node_id='idx_gone'", (time.time(),))
    app.compute_share.store.create("朋友甲", {"limits": {}, "mode": "quota", "scope": "public", "allow": None})
    groups = {g["id"]: g for g in (await rpc.call("permissions.index", {}))["groups"]}
    assert groups["devices"]["count"] == app.db.one("SELECT COUNT(*) AS n FROM devices WHERE removed_at IS NULL")["n"]
    assert groups["share"]["count"] == app.db.one("SELECT COUNT(*) AS n FROM share_shares")["n"] >= 1
    assert all("count" not in groups[i] for i in ("bg_paid", "features", "proactive"))


async def test_permissions_index_hides_group_of_disabled_module(app):
    from pam.entry.rpc import Rpc

    app.modules.set("compute_share", False)
    app.modules.set("proactive", False)
    ids = {g["id"] for g in (await Rpc(app, asyncio.create_task).call("permissions.index", {}))["groups"]}
    assert "share" not in ids and "proactive" not in ids and {"bg_paid", "features", "devices"} <= ids


async def test_permissions_index_needs_owner_device(client, app):  # noqa: F811
    from types import SimpleNamespace

    from pam.entry.rpc import Rpc
    from pam.base.rpc_base import RpcError

    tok = (await login(client, app))["access_token"]
    # 未认证（令牌不对）：连接建不起来
    _, ok = await connect(client, "pat_not-a-token")
    assert ok["type"] == "error" and ok["error"]["code"] == "unauthorized"
    # 登录过的设备能调；内部登录（不是用户自己的设备）调不了
    w, _ = await connect(client, tok)
    assert "groups" in (await w.req("permissions.index"))["result"]
    internal = SimpleNamespace(who={"platform": "macos", "internal": True, "node_id": "ops"}, origin=None)
    with pytest.raises(RpcError) as e:
        await Rpc(app, asyncio.create_task).call("permissions.index", {}, internal)
    assert e.value.code == "forbidden"


async def test_permissions_tool_carries_same_elsewhere(app):
    """聊天里的 permissions 工具（list_active）返回 elsewhere，内容就是接口的 groups。"""
    from pam.tools.permissions import _perm_active
    from pam.entry.rpc import Rpc

    got = await _perm_active(app, type("Ctx", (), {"session_id": "main", "turn_id": "t1"})(), {})
    assert got["elsewhere"] == (await Rpc(app, asyncio.create_task).call("permissions.index", {}))["groups"] and got["elsewhere"]
