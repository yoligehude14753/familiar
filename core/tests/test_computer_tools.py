# computer 工具（action 形态，computer_tool.py）：每个 action 下发对应的节点命令和参数；选设备；缺参数不下发；截图存工作区不进上下文。
# 跑：uv run pytest tests/test_computer_tools.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import base64
from types import SimpleNamespace

import pytest

from pam.tools.computer.tool import NAME
from pam.mesh.nodes import NodeError
from pam.base.tool_api import ToolContext
from conftest import modules_on

_mods = modules_on("computer_use")  # 默认关（MVP V0.1），这里测它开着时


@pytest.fixture(autouse=True)
def _computer_use_on(request):
    if "app" in request.fixturenames:  # computer_use 默认关（MVP V0.1）；这里测工具本身
        request.getfixturevalue("app").modules.set("computer_use", True)

OLD = ("computer.screenshot", "computer.click", "computer.move", "computer.drag", "computer.scroll", "computer.type",
       "computer.key", "computer.window.list", "computer.window.focus", "computer.read_screen")


class FakeNodes:
    def __init__(self, nodes, reply=None, raise_=None):
        self.nodes = nodes
        self.calls = []
        self.reply = reply or {"ok": True, "result": {}}
        self.raise_ = raise_

    def list(self):
        return self.nodes

    async def invoke(self, node_id, command, params):
        self.calls.append((node_id, command, params))
        if self.raise_:
            raise self.raise_
        return self.reply


class FakeApp:
    def __init__(self, nodes, ws=None, **kw):
        self.nodes = FakeNodes(nodes, **kw)
        if ws is not None:
            self.ws = ws


ALL_CMDS = [{"name": c} for c in (
    "computer.screenshot", "computer.click", "computer.move", "computer.drag", "computer.scroll", "computer.type",
    "computer.key", "computer.window.list", "computer.window.focus", "computer.read_screen", "computer.find_element",
)]
MAC = {"node_id": "mac-1", "platform": "macos", "online": True, "commands": ALL_CMDS}


async def call(app, fake, args):
    return await app.tools.get(NAME).handler(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), args)


CASES = [
    ({"action": "screenshot", "x": 1, "y": 2, "width": 3, "height": 4}, "computer.screenshot", {"x": 1, "y": 2, "width": 3, "height": 4}),
    ({"action": "screenshot"}, "computer.screenshot", {}),
    ({"action": "click", "x": 10, "y": 20, "button": "right"}, "computer.click", {"x": 10, "y": 20, "button": "right"}),
    ({"action": "double_click", "x": 10, "y": 20}, "computer.click", {"x": 10, "y": 20, "double": True}),
    ({"action": "move", "x": 5, "y": 6}, "computer.move", {"x": 5, "y": 6}),
    ({"action": "drag", "x": 1, "y": 2, "to_x": 3, "to_y": 4}, "computer.drag", {"x1": 1, "y1": 2, "x2": 3, "y2": 4}),
    ({"action": "scroll", "x": 1, "y": 2, "direction": "down", "amount": 5}, "computer.scroll", {"x": 1, "y": 2, "direction": "down", "amount": 5}),
    ({"action": "type", "text": "你好"}, "computer.type", {"text": "你好"}),
    ({"action": "key", "keys": "cmd+c"}, "computer.key", {"keys": "cmd+c"}),
    ({"action": "read_screen", "app": "Safari", "screenshot": False}, "computer.read_screen", {"app": "Safari", "screenshot": False}),
    ({"action": "find_element", "text": "发送", "role": "AXButton", "limit": 3}, "computer.find_element", {"text": "发送", "role": "AXButton", "limit": 3}),
    ({"action": "windows"}, "computer.window.list", {}),
    ({"action": "focus", "app": "Finder"}, "computer.window.focus", {"app": "Finder"}),
]


@pytest.mark.parametrize("args,cmd,params", CASES)
async def test_action_maps_to_node_command(app, args, cmd, params):
    fake = FakeApp([{"node_id": "fake-1", "platform": "fake", "online": True}, {**MAC, "node_id": "mac-off", "online": False}, MAC])
    out = await call(app, fake, args)
    assert out == {"ok": True, "result": {}}
    assert fake.nodes.calls == [("mac-1", cmd, {**params, "session": {"id": "main"}})]  # 带上哪段对话：Mac 提示条按它占窗口、停对话（T-133）


@pytest.mark.parametrize("args", [
    {"action": "click", "x": 1}, {"action": "double_click", "y": 1}, {"action": "move"}, {"action": "type"}, {"action": "key"},
    {"action": "find_element"}, {"action": "focus"}, {"action": "drag", "x": 1, "y": 2, "to_x": 3}, {"action": "scroll", "x": 1, "y": 2},
    {"action": "nope"},
])
async def test_missing_params_not_sent(app, args):
    fake = FakeApp([MAC])
    out = await call(app, fake, args)
    assert "error" in out
    assert fake.nodes.calls == []


async def test_device_id_selection(app):
    nodes = [MAC, {"node_id": "mac-2", "platform": "macos", "online": True, "commands": ALL_CMDS},
             {"node_id": "pix", "platform": "android", "online": True},
             {"node_id": "mac-off", "platform": "macos", "online": False, "commands": ALL_CMDS}]
    fake = FakeApp(nodes)
    await call(app, fake, {"action": "windows", "device_id": "mac-2"})
    assert fake.nodes.calls[-1][0] == "mac-2"
    for did, word in (("nope", "找不到设备"), ("pix", "只支持 Mac"), ("mac-off", "不在线")):
        out = await call(app, fake, {"action": "windows", "device_id": did})
        assert word in out["error"]
    assert len(fake.nodes.calls) == 1


async def test_no_online_macos_node(app):
    fake = FakeApp([{**MAC, "online": False}, {"node_id": "fake-1", "platform": "macos", "online": True} | {"platform": "fake"}])
    out = await call(app, fake, {"action": "click", "x": 1, "y": 2})
    assert "error" in out and "电脑都不在线" in out["error"]
    assert fake.nodes.calls == []


async def test_node_error_becomes_error(app):
    fake = FakeApp([MAC], raise_=NodeError("节点 mac-1 不在线"))
    out = await call(app, fake, {"action": "windows"})
    assert out == {"error": "节点 mac-1 不在线"}


async def test_screenshots_saved_to_workspace(app, tmp_path):
    png = b"\x89PNG\r\n\x1a\nfake"
    jpg = b"\xff\xd8\xfffake"
    reply = {"ok": True, "result": {"png_base64": base64.b64encode(png).decode(), "width": 10, "height": 8, "x": 1,
                                    "screenshot": {"jpeg_base64": base64.b64encode(jpg).decode(), "width": 300, "height": 200}}}
    fake = FakeApp([MAC], ws=SimpleNamespace(root=tmp_path), reply=reply)
    out = await call(app, fake, {"action": "screenshot"})
    r = out["result"]
    assert "png_base64" not in r and r["x"] == 1 and r["width"] == 10
    assert (tmp_path / r["path"]).read_bytes() == png and r["path"].startswith("computer/shots/") and r["path"].endswith(".png")
    shot = r["screenshot"]
    assert "jpeg_base64" not in shot and shot["width"] == 300 and shot["bytes"] == len(jpg)
    assert (tmp_path / shot["path"]).read_bytes() == jpg and shot["path"].endswith(".jpg")
    assert "widget.result" in r["note"] and "widget.image" not in r["note"]
    assert "base64" not in str(out)


async def test_screenshot_string_without_ws(app):
    reply = {"ok": True, "result": {"x": 1, "screenshot": base64.b64encode(b"abc").decode()}}
    fake = FakeApp([MAC], reply=reply)
    out = await call(app, fake, {"action": "click", "x": 1, "y": 2})
    assert out["result"] == {"x": 1, "screenshot": {"bytes": 3}}


async def test_old_tools_gone(app):
    names = app.tools.names()
    assert NAME in names
    assert not [n for n in OLD if n in names]
