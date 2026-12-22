# nodes.pick：「选哪台设备」只有这一份（手机任务 / 手机工具 / 对外发送 / 电脑与剪贴板 / 浏览器都调它）。
# 覆盖：0 台、1 台、多台、指定 device_id、指定的设备不在线、need_ready 但没就绪；多台时五个入口拿到的询问说明完全相同。
# 跑：uv run pytest tests/test_node_pick.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import pytest

from pam.tools.computer import clipboard as clipboard_tool
from pam.mesh import nodes
from pam.tools import outward
from pam.phone import phone_use
from pam.browser import get_manager
from pam.tools.phone import send
from pam.mesh.nodes import cmd_names, label
from pam.base.tool_api import ToolContext

pytestmark = pytest.mark.asyncio

OLD, NEW = "android-old-k20", "android-new-note13"
CMDS = [{"name": "browser.open"}, {"name": "sms.send"}, {"name": "notify"}, {"name": "phone.task"}, {"name": "clipboard.get"}]
PHONES = ("android", "ios")


async def _noop(frame):
    return None


def phones(app, *, old_online: bool = False, new_online: bool = True):
    app.nodes.register(OLD, "K20", "android", CMDS)
    app.nodes.register(NEW, "Note 13 Pro", "android", CMDS)
    if old_online:
        app.nodes.attach(OLD, _noop)
    if new_online:
        app.nodes.attach(NEW, _noop)


def pick(app, device_id=None, **kw):
    return nodes.pick(app, platforms=PHONES, device_id=device_id, **kw)


# ---------- label / cmd_names ----------

async def test_label_and_cmd_names():
    assert label({"node_id": "n1", "display_name": "K20"}) == "「K20」(n1)"
    assert label({"node_id": "n1", "display_name": "n1"}) == "n1" and label({"node_id": "n1"}) == "n1"
    assert cmd_names({"commands": [{"name": "a"}, "b"]}) == {"a", "b"} and cmd_names({"commands": None}) == set()


# ---------- 0 台 / 1 台 / 多台 ----------

async def test_zero_devices(app):
    p = pick(app)
    assert p.node is None and p.node_id is None and p.code == nodes.NONE_USABLE and "没有可用的手机" in p.error


async def test_one_device(app):
    app.nodes.register(NEW, "Note 13 Pro", "android", CMDS)
    app.nodes.attach(NEW, _noop)
    p = pick(app)
    assert p.error is None and p.node_id == NEW and p.node["node_id"] == NEW and p.code == nodes.OK
    node, err = p  # 两种用法都行：node, err = pick(...)
    assert node["node_id"] == NEW and err is None


async def test_one_device_offline_says_so(app):
    app.nodes.register(OLD, "K20", "android", CMDS)
    p = pick(app)
    assert p.node is None and p.code == nodes.NONE_USABLE and "不在线" in p.error and "K20" in p.error


async def test_many_devices_most_recent_online_first(app):
    phones(app, old_online=True)
    # 登记过的设备 last_seen 不同才有先后：直接改库里的时间
    with app.db.write() as c:
        c.execute("UPDATE nodes SET last_seen_at=? WHERE node_id=?", (100, OLD))
        c.execute("UPDATE nodes SET last_seen_at=? WHERE node_id=?", (200, NEW))
    assert pick(app).node_id == NEW
    with app.db.write() as c:
        c.execute("UPDATE nodes SET last_seen_at=? WHERE node_id=?", (300, OLD))
    assert pick(app).node_id == OLD


async def test_platform_order(app):
    app.nodes.register("mac-1", "MacBook", "macos", [{"name": "clipboard.get"}])
    app.nodes.register(NEW, "Note 13 Pro", "android", CMDS)
    app.nodes.attach("mac-1", _noop)
    app.nodes.attach(NEW, _noop)
    assert nodes.pick(app, platforms=("android", "macos"), ordered=True).node_id == NEW
    assert nodes.pick(app, platforms=("macos", "android"), ordered=True).node_id == "mac-1"


# ---------- 指定 device_id ----------

async def test_named_device_online_is_used(app):
    phones(app, old_online=True)
    assert pick(app, OLD).node_id == OLD
    assert pick(app, "Note 13 Pro").node_id == NEW  # 写设备名也认


async def test_named_device_unknown_or_wrong_platform(app):
    phones(app)
    app.nodes.register("mac-1", "MacBook", "macos", [{"name": "clipboard.get"}])
    p = pick(app, "nope")
    assert p.node is None and p.code == nodes.NOT_FOUND and "nope" in p.error
    p = pick(app, "mac-1", what="手机任务只能派给手机")
    assert p.node is None and p.code == nodes.WRONG_PLATFORM and "手机任务只能派给手机" in p.error


async def test_named_device_missing_command(app):
    app.nodes.register("ph", "无浏览器", "android", [{"name": "notify"}])
    app.nodes.attach("ph", _noop)
    p = nodes.pick(app, platforms=("android",), need_cmds={"android": ("browser.open",)}, device_id="ph")
    assert p.code == nodes.NO_COMMAND and "browser.open" in p.error and p.node["node_id"] == "ph"
    assert nodes.pick(app, platforms=("android",), need_cmds={"android": ("browser.open",)}).code == nodes.NONE_USABLE  # 不点名：不算候选


# ---------- 指定的设备不在线 ----------

async def test_named_offline_with_alternative_asks_first(app):
    phones(app)
    p = pick(app, OLD)
    assert p.node is None and p.code == nodes.ASK
    assert "K20" in p.error and "Note 13 Pro" in p.error and NEW in p.error and "不要自己换" in p.error
    assert "可以吗" not in p.error  # 问用户的话由模型写，这里只交代事实


async def test_named_offline_without_alternative(app):
    phones(app, new_online=False)
    p = pick(app, OLD)
    assert p.node is None and p.code == nodes.OFFLINE_PICK and "不在线" in p.error and "Note 13 Pro" in p.error


async def test_named_offline_silent_says_no_response(app):
    phones(app)
    app.nodes.attach(OLD, _noop)
    app.nodes.silence(OLD, _noop)
    p = pick(app, OLD)
    assert p.code == nodes.ASK and "没响应" in p.error


# ---------- need_ready ----------

async def test_need_ready_prefers_ready_device(app, monkeypatch):
    phones(app, old_online=True)
    ready = next(n for n in app.nodes.list() if n["node_id"] == OLD)
    monkeypatch.setattr(nodes, "_ready_check", lambda a: ready)  # 最近活跃的是 NEW，但就绪的是 OLD
    p = pick(app, need_ready=True)
    assert p.node_id == OLD and p.ready is True


async def test_need_ready_without_ready_device_falls_back_to_online(app, monkeypatch):
    phones(app)
    monkeypatch.setattr(nodes, "_ready_check", lambda a: None)
    p = pick(app, need_ready=True)
    assert p.node_id == NEW and p.ready is False and p.error is None  # 没就绪：仍选最近的在线那台，调用方照它的状态报差哪一步
    monkeypatch.setattr(nodes, "_ready_check", None)
    assert pick(app, need_ready=True).ready is False


async def test_need_ready_does_not_override_named_device(app, monkeypatch):
    phones(app, old_online=True)
    monkeypatch.setattr(nodes, "_ready_check", lambda a: next(n for n in app.nodes.list() if n["node_id"] == NEW))
    assert pick(app, OLD, need_ready=True).node_id == OLD


async def test_phone_use_registers_its_ready_check():
    assert nodes._ready_check is phone_use.phone_ready


# ---------- 五个入口：多台时拿到的询问说明完全相同 ----------

async def test_five_entries_get_same_ask_text(app):
    app.modules.set("phone", True)
    phones(app)
    want = pick(app, OLD).error
    assert want and "不要自己换" in want
    # 手机工具
    assert (await send(app, {"device_id": OLD}, "sms.send", {}))["error"] == want
    # 对外发送
    assert (await outward.android(app, OLD, "sms.send", {}))["error"] == want
    # 手机任务
    out = await phone_use._start(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "发条消息", "device_id": OLD})
    assert out["error"] == want
    # 浏览器（手机窗口）
    out = await get_manager(app).browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "看看", "target": "phone", "device_id": OLD})
    assert out["error"] == want


async def test_computer_and_clipboard_get_same_ask_text(app):
    from pam.tools.computer import tool as computer_tool

    app.nodes.register("mac-old", "旧 MacBook", "macos", [{"name": "computer.windows"}, {"name": "clipboard.get"}, {"name": "computer.window.list"}])
    app.nodes.register("mac-new", "新 MacBook", "macos", [{"name": "computer.windows"}, {"name": "clipboard.get"}, {"name": "computer.window.list"}])
    app.nodes.attach("mac-new", _noop)
    want = nodes.pick(app, platforms=("macos",), device_id="mac-old").error
    assert want and "旧 MacBook" in want and "新 MacBook" in want and "不要自己换" in want
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    assert (await computer_tool._computer(app, ctx, {"action": "windows", "device_id": "mac-old"}))["error"] == want
    assert (await clipboard_tool._clipboard(app, ctx, {"action": "read", "device_id": "mac-old"}))["error"] == want
