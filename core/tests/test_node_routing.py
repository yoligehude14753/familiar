# 节点命令的目标选择（bugs-0.3.7 A3）：用户名下两台手机，旧的离线、新的在线，模型把 device.invoke 发给离线的旧手机，Core 回「不在线」。
# 规则：优先在线节点；多台在线时用最近活跃的；指定的离线而同类在线不自己换，回一句让模型先问用户（DEC-33）；全部离线才报不在线，并把设备名说清。
# 覆盖 device.invoke / device.list、nodes.pick（手机工具 / 对外发送 / 电脑 / 浏览器的手机选择）、nodes.candidates 排序。
# 跑：uv run pytest tests/test_node_routing.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, Origin

import asyncio
import json

import pytest

from pam.mesh import nodes
from pam.store.db import new_id
from pam.tools.phone import send
from pam.base.tool_api import ToolContext

from conftest import unwrap_external

pytestmark = pytest.mark.asyncio

OLD, NEW = "android-old-k20", "android-new-note13"
CMDS = [{"name": "browser.open"}, {"name": "sms.send"}, {"name": "notify"}]


def _sender(app, seen: list):
    """假节点连接：记下 invoke 帧并立刻回 ok。"""
    async def send_(frame):
        seen.append(frame)
        app.nodes.resolve(frame["id"], True, {"done": True})
    return send_


def pick_phone(app, device_id=None, command=None):
    """手机类入口（手机工具 / 对外发送）用的选法：Android，加上报了 command 的 iPhone。"""
    return nodes.pick(app, platforms=nodes.PHONES if command else ("android",), need_cmds={"ios": (command,)} if command else None, device_id=device_id)


def two_phones(app, seen: list, *, new_online: bool = True):
    """旧手机 K20 登记过但离线；新手机 Note 13 Pro 在线。"""
    app.nodes.register(OLD, "K20", "android", CMDS)
    app.nodes.register(NEW, "Note 13 Pro", "android", CMDS)
    if new_online:
        app.nodes.attach(NEW, _sender(app, seen))


async def call(app, name, **args):
    out = await app.tool_executor.exec_tool(new_id("call"), name, args, ToolContext("main", turn_id="t-route", origin=Origin.CHAT, allow=ALLOW_ALL), "route-host")
    return json.loads(unwrap_external(out["content"]))


async def status(app, name, **args) -> tuple[str, dict]:
    """走 exec_tool 拿工具调用状态（delta.tool_completed / chat.history.tools[].status 用的那个）和返回体。"""
    out = await app.tool_executor.exec_tool(new_id("call"), name, args, ToolContext("main", turn_id="t-route", origin=Origin.CHAT, allow=ALLOW_ALL), "route-host")
    return out["status"], json.loads(unwrap_external(out["content"]))


# ---------- device.invoke ----------

async def test_invoke_offline_node_asks_before_switching(app):
    """DEC-33：点名的设备不在线、另一台在线，不自己换：结果里写清在线的是哪台，让模型先问用户一句。"""
    seen: list = []
    two_phones(app, seen)
    r = await call(app, "device.invoke", node_id=OLD, command="browser.open", params={"url": "https://example.com"})
    assert r["online"] is False and r["switch_to"] == NEW and seen == []
    assert "K20" in r["error"] and "Note 13 Pro" in r["error"] and "不要自己换" in r["error"]


async def test_invoke_without_node_id_picks_online_node_with_command(app):
    seen: list = []
    two_phones(app, seen)
    r = await call(app, "device.invoke", command="browser.open", params={"url": "https://a"})
    assert r["ok"] and "rerouted_from" not in r and len(seen) == 1


async def test_invoke_all_offline_names_every_device(app):
    seen: list = []
    two_phones(app, seen, new_online=False)
    r = await call(app, "device.invoke", node_id=OLD, command="browser.open", params={})
    assert "不在线" in r["error"] and "K20" in r["error"] and "Note 13 Pro" in r["error"] and r["online"] is False
    assert [d["node_id"] for d in r["devices"]] and all(d["online"] is False for d in r["devices"])
    assert seen == []
    r2 = await call(app, "device.invoke", command="browser.open", params={})
    assert "都不在线" in r2["error"] and "K20" in r2["error"] and "Note 13 Pro" in r2["error"]


@pytest.mark.parametrize("command", ["sms.send", "browser.open", "system.run"])
async def test_invoke_never_switches_by_itself(app, command):
    """发短信、只读、改动类命令一样：点名的那台不在线就不换（不会换号发短信、不会把命令发到另一台）。"""
    from pam.tools.device import resolve_invoke_node as _resolve_invoke_node

    app.nodes.register(OLD, "K20", "android", CMDS + [{"name": "system.run"}])
    app.nodes.register(NEW, "Note 13 Pro", "android", CMDS + [{"name": "system.run"}])
    app.nodes.attach(NEW, _sender(app, []))
    nid, err, note = _resolve_invoke_node(app, {"node_id": OLD, "command": command, "params": {}})
    assert nid is None and note is None and err["switch_to"] == NEW and "不要自己换" in err["error"]


async def test_invoke_offline_but_alternative_lacks_command(app):
    seen: list = []
    app.nodes.register(OLD, "K20", "android", CMDS)
    app.nodes.register(NEW, "Note 13 Pro", "android", [{"name": "notify"}])
    app.nodes.attach(NEW, _sender(app, seen))
    r = await call(app, "device.invoke", node_id=OLD, command="browser.open", params={})
    assert "K20" in r["error"] and "Note 13 Pro" in r["error"] and "browser.open" in r["error"] and seen == []


async def test_invoke_unknown_node_still_errors(app):
    r = await call(app, "device.invoke", node_id="nope", command="browser.open", params={})
    assert "没有设备 nope" in r["error"]


async def test_invoke_does_not_cross_platform(app):
    """旧手机离线、只有 Mac 在线：不能把手机命令发到 Mac。"""
    seen: list = []
    app.nodes.register(OLD, "K20", "android", CMDS)
    app.nodes.register("mac1", "MacBook", "macos", [{"name": "browser.open"}])
    app.nodes.attach("mac1", _sender(app, seen))
    r = await call(app, "device.invoke", node_id=OLD, command="browser.open", params={})
    assert "不在线" in r["error"] and seen == []


# ---------- device.list ----------

async def test_device_list_online_first_and_names_offline(app):
    seen: list = []
    two_phones(app, seen)
    r = await call(app, "device.list")
    assert [d["node_id"] for d in r["devices"]] == [NEW, OLD]
    assert r["devices"][0]["online"] and not r["devices"][1]["online"]
    assert "K20" in r["note"] and "Note 13 Pro" not in r["note"]


async def test_device_list_keeps_online_mac_when_phone_has_long_commands(app):
    """bugs-0.3.9.2 N3：Android 几十条长说明排在前面，整段被截在 10000 字，在线的 Mac 被截掉；只列命令名后 Mac 仍在、说明走 describe。"""
    phone_cmds = [{"name": f"phone.cmd{i}", "description": "很长的说明" * 60} for i in range(60)]
    app.nodes.register(NEW, "Note 13 Pro", "android", phone_cmds)
    app.nodes.register("mac-1", "MacBook", "macos", [{"name": "exec.run", "description": "跑命令"}])
    app.nodes.attach("mac-1", _sender(app, []))
    await asyncio.sleep(0.01)
    app.nodes.attach(NEW, _sender(app, []))  # 手机更近活跃，排在 Mac 前面
    out = await app.tool_executor.exec_tool(new_id("call"), "device.list", {}, ToolContext("main", turn_id="t-route", origin=Origin.CHAT, allow=ALLOW_ALL), "route-host")
    assert len(out["content"]) < 10000
    r = json.loads(unwrap_external(out["content"]))
    assert [d["node_id"] for d in r["devices"]] == [NEW, "mac-1"] and all(d["online"] for d in r["devices"])
    assert r["devices"][1]["commands"] == ["exec.run"] and "describe" in r["commands_note"]
    d = await call(app, "device.describe", node_id="mac-1")
    assert d["commands"][0]["description"] == "跑命令"


async def test_node_with_two_connections_stays_online_until_last_closes(app):
    """bugs-0.3.9.2 N3：同一 node_id 两条连接（换线路新旧并存 / 两个客户端共用），先断的那条不能把还连着的带成离线；invoke 发最新那条。"""
    first, second = [], []
    app.nodes.register("mac-1", "MacBook", "macos", [{"name": "notify"}])
    s1, s2 = _sender(app, first), _sender(app, second)
    app.nodes.attach("mac-1", s1)
    app.nodes.attach("mac-1", s2)
    app.nodes.attach("mac-1", s2)  # 同一连接重报 node.register 不重复记
    assert app.nodes._conns["mac-1"] == [s1, s2]
    await app.nodes.invoke("mac-1", "notify", {})
    assert len(second) == 1 and first == []
    app.nodes.detach("mac-1", s2)  # 新连接先断
    assert app.nodes.online("mac-1") and [n["node_id"] for n in app.nodes.candidates("macos")] == ["mac-1"]
    await app.nodes.invoke("mac-1", "notify", {})
    assert len(first) == 1
    app.nodes.detach("mac-1", s1)
    assert not app.nodes.online("mac-1")
    app.nodes.attach("mac-1", s1)
    app.nodes.attach("mac-1", s2)
    app.nodes.detach("mac-1")  # 移除配对：全部作废
    assert not app.nodes.online("mac-1")


# ---------- candidates 排序：最近活跃在前；回过结果的节点被 touch ----------

async def test_candidates_prefer_recently_active(app):
    seen: list = []
    two_phones(app, seen)
    app.nodes.attach(OLD, _sender(app, seen))  # 两台都在线；OLD 刚连上、更新
    assert [n["node_id"] for n in app.nodes.candidates("android", "browser.open")] == [OLD, NEW]
    await asyncio.sleep(0.01)
    await app.nodes.invoke(NEW, "notify", {})  # NEW 回了结果 → 最近活跃
    assert [n["node_id"] for n in app.nodes.candidates("android", "browser.open")] == [NEW, OLD]
    assert [n["node_id"] for n in app.nodes.candidates("android", "nonexistent.cmd")] == []
    assert [n["node_id"] for n in app.nodes.candidates("macos")] == []


# ---------- 手机工具选手机（nodes.pick）/ send ----------

async def test_mobile_pick_asks_before_switching(app):
    seen: list = []
    two_phones(app, seen)
    node, err = pick_phone(app, OLD)
    assert node is None and "K20" in err and "Note 13 Pro" in err and "不要自己换" in err and NEW in err
    node, err = pick_phone(app, None)
    assert err is None and node["node_id"] == NEW
    r = await send(app, {"device_id": OLD}, "message.send", {"body": "x", "recipients": ["10086"]})
    assert "不要自己换" in r["error"] and seen == []  # 发短信不会换一台手机（换了号码）发出去


async def test_mobile_pick_all_offline_names_devices(app):
    two_phones(app, [], new_online=False)
    node, err = pick_phone(app, OLD)
    assert node is None and "K20" in err and "Note 13 Pro" in err and "不在线" in err
    node, err = pick_phone(app, None)
    assert node is None and "K20" in err and "Note 13 Pro" in err


# ---------- 对外发送选手机：不自动改发，但默认选在线的、报错点名在线的 ----------

async def test_outward_pick_phone(app):
    two_phones(app, [])
    assert pick_phone(app, None).node_id == NEW
    nid, err = pick_phone(app, OLD)
    assert nid is None and "K20" in err and "Note 13 Pro" in err and "不在线" in err and "不要自己换" in err
    app.nodes.detach(NEW)
    nid, err = pick_phone(app, None)
    assert nid is None and "都不在线" in err and "K20" in err and "Note 13 Pro" in err


# ---------- browser manager：target=phone 的手机选择 ----------

async def test_browser_phone_pick_prefers_online(app):
    two_phones(app, [])

    def browser_pick(device_id):
        return nodes.pick(app, platforms=("android",), need_cmds={"android": ("browser.open",)}, device_id=device_id)

    assert browser_pick(None).node_id == NEW
    nid, err = browser_pick(OLD)  # 指定的离线 → 不自己换，先问
    assert nid is None and "不要自己换" in err and NEW in err
    nid, err = browser_pick("nope")
    assert nid is None and "nope" in err
    app.nodes.detach(NEW)
    nid, err = browser_pick(OLD)
    assert nid is None and "不在线" in err


# ---------- 工具调用状态（bugs-0.3.8 C5） ----------

async def test_node_tools_all_offline_report_error_status(app):
    """设备全部离线：返回体是错误，工具调用状态也必须是 error（端上工具卡 / step 显示失败），不是 ok。"""
    seen: list = []
    two_phones(app, seen, new_online=False)
    app.nodes.register("mac-1", "MacBook", "macos", [{"name": "computer.click"}, {"name": "computer.window.list"}])
    app.modules.set("phone", True)
    st, r = await status(app, "device.invoke", node_id=OLD, command="browser.open", params={})
    assert st == "error" and "不在线" in r["error"] and r["online"] is False and r["devices"]  # 说明字段照旧给模型
    st, r = await status(app, "device.invoke", command="browser.open", params={})
    assert st == "error" and "都不在线" in r["error"]
    st, r = await status(app, "phone.location", action="get")
    assert st == "error" and "不在线" in r["error"]
    st, r = await status(app, "phone.location", action="get", device_id=OLD)
    assert st == "error" and "不在线" in r["error"]
    st, r = await status(app, "computer", action="windows")
    assert st == "error" and "不在线" in r["error"]
    st, r = await status(app, "computer", action="windows", device_id="mac-1")
    assert st == "error" and "不在线" in r["error"]
    assert seen == []


async def test_node_tool_status_error_when_not_switched_or_node_fails(app):
    seen: list = []
    two_phones(app, seen)
    st, r = await status(app, "device.invoke", node_id=OLD, command="browser.open", params={"url": "https://a"})
    assert st == "error" and r["switch_to"] == NEW and seen == []  # 没换设备、没做：记失败，模型先问用户

    async def failing(frame):
        app.nodes.resolve(frame["id"], False, error={"code": "failed", "message": "打不开"})
    app.nodes.detach(NEW, app.nodes._conns[NEW][-1])
    app.nodes.attach(NEW, failing)
    st, r = await status(app, "device.invoke", node_id=NEW, command="browser.open", params={"url": "https://a"})
    assert st == "error" and r["ok"] is False  # 设备回执行失败：同样记失败


# ---------- Mac：点名的那台不在线，不把操作 / 改动发到另一台（DEC-33、G-D08-21）----------

async def test_named_mac_offline_asks_before_switching(app):
    from pam.tools._common import mac_node as _mac_node

    app.nodes.register("mac-old", "旧 MacBook", "macos", [{"name": "computer.click"}, {"name": "system.run"}])
    app.nodes.register("mac-new", "新 MacBook", "macos", [{"name": "computer.click"}, {"name": "system.run"}])
    app.nodes.attach("mac-new", _sender(app, []))
    nid, err = nodes.pick(app, platforms=("macos",), device_id="mac-old", what="电脑操作只支持 Mac")
    assert nid is None and "旧 MacBook" in err and "新 MacBook" in err and "不要自己换" in err
    nid, err = _mac_node(app, {"device_id": "mac-old"})
    assert nid is None and "不要自己换" in err and "mac-new" in err
    assert nodes.pick(app, platforms=("macos",)).node_id == "mac-new"
