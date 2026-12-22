# contacts.use：经假 Android 节点走 contacts.* 命令；不连真手机。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio

from pam.tools import contacts as contacts_tool
from pam.tools.contacts import NAME
from pam.base.tool_api import ToolContext

CMDS = [{"name": "contacts.search"}, {"name": "contacts.create"}, {"name": "contacts.update"}, {"name": "contacts.delete"}]


def _tool(app):
    app.modules.set("accounts", True)  # contacts. 归 accounts 模块（默认关）
    if app.tools.get(NAME) is None:
        contacts_tool.register(app.tools)
    return app.tools.get(NAME)


async def call(app, **args):
    return await _tool(app).handler(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), args)


def phone(app, reply=None, node_id="phone", commands=CMDS, attach=True):
    """假手机：记下每个 invoke 帧，按 reply(frame) -> (ok, result, error) 回结果"""
    frames = []
    reply = reply or (lambda f: (True, {}, None))
    app.nodes.register(node_id, "手机", "android", commands)

    async def send(frame):
        frames.append(frame)
        ok, res, err = reply(frame)
        asyncio.get_running_loop().call_soon(lambda: app.nodes.resolve(frame["id"], ok, res, err))

    if attach:
        app.nodes.attach(node_id, send)
    return frames


ALICE = {"id": "c1", "name": "Alice", "phones": [{"number": "13800000000", "label": "手机"}], "emails": []}


def test_registered_shape(app):
    t = _tool(app)
    assert t.approval == "never" and t.approval_fn is None
    assert t.audiences == frozenset({"chat", "side", "worker"})
    p = t.parameters["properties"]
    assert p["action"]["enum"] == ["search", "get", "create", "update", "delete"]
    assert p["source"]["enum"] == ["android"]


async def test_search_dict_and_list(app):
    frames = phone(app, lambda f: (True, {"contacts": [ALICE]}, None))
    r = await call(app, action="search", query="Alice")
    assert r == {"source": "android", "device_id": "phone", "contacts": [ALICE], "count": 1}
    assert frames[-1]["command"] == "contacts.search"
    assert frames[-1]["params"] == {"query": "Alice", "limit": 20}

    app.nodes.detach("phone")
    phone(app, lambda f: (True, [ALICE, ALICE], None))
    r = await call(app, action="search", query="A", limit=500)
    assert r["count"] == 2 and r["contacts"] == [ALICE, ALICE]


async def test_search_limit_cap(app):
    frames = phone(app, lambda f: (True, {"contacts": []}, None))
    r = await call(app, action="search", query="x", limit=500)
    assert frames[-1]["params"]["limit"] == 100
    assert r["count"] == 0 and r["contacts"] == []
    await call(app, action="search", query="x", limit=0)
    assert frames[-1]["params"]["limit"] == 1


async def test_get_found_and_not_found(app):
    hits = {"c1": [ALICE]}
    frames = phone(app, lambda f: (True, {"contacts": hits.get(f["params"].get("id"), [])}, None))
    r = await call(app, action="get", id="c1")
    assert r == {"source": "android", "device_id": "phone", "contact": ALICE}
    assert frames[-1]["command"] == "contacts.search" and frames[-1]["params"] == {"id": "c1", "limit": 1}
    r = await call(app, action="get", id="nope")
    assert r["status"] == "not_found" and r["error"] == "没有这个联系人"
    r = await call(app, action="get")
    assert "id" in r["error"]


async def test_create_normalizes(app):
    frames = phone(app, lambda f: (True, {"id": "c9"}, None))
    r = await call(app, action="create", name=" Bob ", phones=["139 0000 0000", {"number": "010-1", "label": "工作"}, ""],
                   emails="bob@example.com", organization="Acme")
    assert r == {"source": "android", "device_id": "phone", "id": "c9"}
    f = frames[-1]
    assert f["command"] == "contacts.create"
    assert f["params"] == {"name": "Bob", "organization": "Acme",
                           "phones": [{"number": "139 0000 0000"}, {"number": "010-1", "label": "工作"}],
                           "emails": [{"address": "bob@example.com"}]}


async def test_create_validation(app):
    frames = phone(app)
    assert "name" in (await call(app, action="create", phones=["1"]))["error"]
    assert "电话或邮箱" in (await call(app, action="create", name="Bob"))["error"]
    assert "电话或邮箱" in (await call(app, action="create", name="Bob", phones=[""], emails=[]))["error"]
    assert frames == []


async def test_update_and_delete(app):
    frames = phone(app, lambda f: (True, {"updated": True} if f["command"] == "contacts.update" else {"deleted": True}, None))
    r = await call(app, action="update", id="c1", note="同事", emails=[{"address": "a@x.com", "label": "工作"}])
    assert r == {"source": "android", "device_id": "phone", "updated": True}
    assert frames[-1]["command"] == "contacts.update"
    assert frames[-1]["params"] == {"id": "c1", "note": "同事", "emails": [{"address": "a@x.com", "label": "工作"}]}
    r = await call(app, action="delete", id="c1")
    assert r["deleted"] is True and frames[-1]["command"] == "contacts.delete" and frames[-1]["params"] == {"id": "c1"}
    n = len(frames)
    assert "id" in (await call(app, action="update", note="x"))["error"]
    assert "没有要改" in (await call(app, action="update", id="c1"))["error"]
    assert "id" in (await call(app, action="delete"))["error"]
    assert len(frames) == n


async def test_bad_action_and_source(app):
    phone(app)
    assert "action" in (await call(app, action="merge"))["error"]
    assert "android" in (await call(app, action="search", source="mac"))["error"]


async def test_no_android_device(app):
    r = await call(app, action="search", query="a")
    assert "没有可用的手机" in r["error"] and "还没有配对" in r["error"]  # M11 选设备统一文案（nodes.pick）
    r = await call(app, action="search", query="a", device_id="ghost")
    assert "找不到设备 ghost" in r["error"]


async def test_phone_offline(app):
    phone(app, attach=False)
    r = await call(app, action="search", query="a")
    assert "不在线" in r["error"] or "打开手机" in r["error"]
    r = await call(app, action="search", query="a", device_id="phone")
    assert "不在线" in r["error"]


async def test_node_ok_false(app):
    phone(app, lambda f: (False, None, "没有通讯录权限"))
    r = await call(app, action="create", name="Bob", phones=["1"])
    assert r == {"source": "android", "device_id": "phone", "error": "没有通讯录权限"}


async def test_phone_app_too_old(app):
    phone(app, commands=[{"name": "contacts.search"}])
    r = await call(app, action="delete", id="c1")
    assert "contacts.delete" in r["error"] and "更新" in r["error"]


async def test_through_agent(app, fake_llm):
    from conftest import tool_call

    frames = phone(app, lambda f: (True, {"contacts": [ALICE]}, None))
    _tool(app)
    fake_llm.push(tool_call("contacts__use", action="search", query="Alice"), "找到了 Alice")
    await app.agent.run_turn("找一下 Alice 的电话", session_id="main")
    assert frames and frames[-1]["command"] == "contacts.search"
    tool_msgs = [m for m in fake_llm.calls[-1]["messages"] if m.get("role") == "tool"]
    assert any("13800000000" in str(m.get("content")) for m in tool_msgs)
