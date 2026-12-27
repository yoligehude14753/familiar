# clipboard 工具（clipboard_tool.py）：read / write 映射到 clipboard.get / clipboard.set；先 Mac 后 Android；device_id 指定。
# 跑：uv run pytest tests/test_clipboard_tool.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import pytest

from pam.tools.computer.clipboard import NAME
from pam.base.tool_api import ToolContext
from conftest import modules_on

_mods = modules_on("computer_use")  # 默认关（MVP V0.1），这里测它开着时


@pytest.fixture(autouse=True)
def _computer_use_on(request):
    if "app" in request.fixturenames:  # computer_use 默认关（MVP V0.1）；这里测工具本身
        request.getfixturevalue("app").modules.set("computer_use", True)


class FakeNodes:
    def __init__(self, nodes, reply=None):
        self.nodes = nodes
        self.calls = []
        self.reply = reply or {"ok": True, "result": {"text": "hi"}}

    def list(self):
        return self.nodes

    async def invoke(self, node_id, command, params):
        self.calls.append((node_id, command, params))
        return self.reply


class FakeApp:
    def __init__(self, nodes, **kw):
        self.nodes = FakeNodes(nodes, **kw)


CMDS = [{"name": "clipboard.get"}, {"name": "clipboard.set"}]
MAC = {"node_id": "mac-1", "platform": "macos", "online": True, "commands": CMDS}
PIX = {"node_id": "pix", "platform": "android", "online": True, "commands": CMDS}


async def call(app, fake, args):
    return await app.tools.get(NAME).handler(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), args)


async def test_read_write_mapping(app):
    fake = FakeApp([PIX, MAC])
    assert await call(app, fake, {"action": "read"}) == {"ok": True, "result": {"text": "hi"}}
    await call(app, fake, {"action": "write", "text": "复制我"})
    assert fake.nodes.calls == [("mac-1", "clipboard.get", {}), ("mac-1", "clipboard.set", {"text": "复制我"})]


async def test_android_fallback_and_device_id(app):
    fake = FakeApp([{**MAC, "online": False}, PIX])
    await call(app, fake, {"action": "read"})
    assert fake.nodes.calls[-1][:2] == ("pix", "clipboard.get")
    fake = FakeApp([MAC, PIX])
    await call(app, fake, {"action": "read", "device_id": "pix"})
    assert fake.nodes.calls[-1][:2] == ("pix", "clipboard.get")
    out = await call(app, FakeApp([{"node_id": "w", "platform": "web", "online": True}]), {"action": "read", "device_id": "w"})
    assert "只支持" in out["error"]


async def test_write_needs_text_and_no_device(app):
    fake = FakeApp([MAC])
    assert "error" in await call(app, fake, {"action": "write"})
    assert fake.nodes.calls == []
    assert "error" in await call(app, FakeApp([]), {"action": "read"})


async def test_error_passthrough(app):
    reply = {"ok": False, "error": {"code": "foreground_required", "message": "App 要在前台"}}
    fake = FakeApp([PIX], reply=reply)
    assert await call(app, fake, {"action": "read"}) == reply
