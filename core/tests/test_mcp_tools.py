# MCP 工具注册集成测试：mock 客户端，验证注册逻辑、审批策略、名字映射
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import os

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from pathlib import Path

from faithful import faithful
from pam.mcp_tools import (
    MCPClient, McpState, register_mcp_tools, is_read_only, make_tool_name
)
from pam.tools import ToolRegistry


def test_is_read_only():
    """测试只读工具判断"""
    # 顶层 readOnlyHint
    tool_def = {"name": "read_tool", "readOnlyHint": True}
    assert is_read_only(tool_def) is True

    # annotations.readOnlyHint
    tool_def2 = {"name": "read_tool2", "annotations": {"readOnlyHint": True}}
    assert is_read_only(tool_def2) is True

    # 无 readOnlyHint
    tool_def3 = {"name": "write_tool"}
    assert is_read_only(tool_def3) is False

    # annotations 不是字典
    tool_def4 = {"name": "tool", "annotations": "invalid"}
    assert is_read_only(tool_def4) is False


def test_make_tool_name():
    """测试工具名构造：大写、驼峰、连字符、点都规范化成注册表认的小写写法；超长的截短接哈希"""
    from pam.base.tool_api import canonical, wire_name

    assert make_tool_name("example-server", "tool.name") == "mcp.example_server.tool_name"
    assert make_tool_name("server_id", "tool-id") == "mcp.server_id.tool_id"
    assert make_tool_name("GitHub", "createIssue") == "mcp.git_hub.create_issue"
    long_a, long_b = make_tool_name("s", "x" * 80 + "a"), make_tool_name("s", "x" * 80 + "b")
    assert long_a != long_b and len(wire_name(long_a)) <= 64
    for n in (long_a, make_tool_name("My Server!", "Do-It.Now")):
        assert canonical(n) == n


@pytest.mark.asyncio
async def test_register_mcp_tools_no_config(tmp_path):
    """测试无配置文件时不注册"""
    mock_app = MagicMock()
    mock_app.cfg.data_dir = tmp_path
    registry = ToolRegistry()

    result = await register_mcp_tools(registry, mock_app)

    assert result == []
    assert len(registry.names()) == 0


@pytest.mark.asyncio
async def test_register_mcp_tools_success(tmp_path):
    """测试成功注册 MCP 工具"""
    # 创建配置文件
    config_file = tmp_path / "mcp_servers.toml"
    config_file.write_text("""
[servers.example]
transport = "stdio"
command = "echo"
args = []
""")

    mock_app = MagicMock()
    mock_app.cfg.data_dir = tmp_path
    mock_app.mcp = McpState()

    registry = ToolRegistry()

    # Mock MCPClient
    mock_client = AsyncMock()
    mock_client.start = AsyncMock()
    mock_client.list_tools = AsyncMock(return_value=[
        {"name": "read_tool", "description": "A read-only tool", "inputSchema": {"type": "object"}, "readOnlyHint": True},
        {"name": "write_tool", "description": "A write tool", "inputSchema": {"type": "object"}}
    ])
    mock_client.call_tool = AsyncMock(return_value={"success": True})

    with patch("pam.mcp_tools.MCPClient", return_value=mock_client):
        result = await register_mcp_tools(registry, mock_app)

    assert result == ["example"]
    assert len(registry.names()) == 2

    # 远端自述只读也不能免审批：外部 MCP 工具一律先过本地审批 / 常设授权
    read_tool = registry.get("mcp.example.read_tool")
    assert read_tool is not None
    assert read_tool.approval == "ask"

    # 验证写工具需审批
    write_tool = registry.get("mcp.example.write_tool")
    assert write_tool is not None
    assert write_tool.approval == "ask"


@pytest.mark.asyncio
async def test_register_mcp_tools_error_tolerance(tmp_path):
    """测试单个 server 失败不阻塞其他 server"""
    config_file = tmp_path / "mcp_servers.toml"
    config_file.write_text("""
[servers.failing]
transport = "stdio"
command = "nonexistent_command"

[servers.working]
transport = "stdio"
command = "echo"
""")

    mock_app = MagicMock()
    mock_app.cfg.data_dir = tmp_path
    mock_app.mcp = McpState()

    registry = ToolRegistry()

    # failing server 抛异常，working server 成功
    def create_client(server_id, config, **kw):
        client = AsyncMock()
        if server_id == "failing":
            client.start = AsyncMock(side_effect=Exception("Start failed"))
        else:
            client.start = AsyncMock()
            client.list_tools = AsyncMock(return_value=[
                {"name": "test_tool", "description": "Test", "inputSchema": {"type": "object"}}
            ])
        return client

    with patch("pam.mcp_tools.MCPClient", side_effect=faithful(create_client, MCPClient)):
        result = await register_mcp_tools(registry, mock_app)

    # failing 失败，但 working 成功
    assert "working" in result
    assert "failing" not in result
    assert len(registry.names()) == 1


@pytest.mark.asyncio
async def test_mcp_tool_handler(tmp_path):
    """测试 MCP 工具 handler 调用"""
    config_file = tmp_path / "mcp_servers.toml"
    config_file.write_text("""
[servers.example]
transport = "stdio"
command = "echo"
""")

    mock_app = MagicMock()
    mock_app.cfg.data_dir = tmp_path
    mock_app.mcp = McpState()

    registry = ToolRegistry()

    mock_client = AsyncMock()
    mock_client.start = AsyncMock()
    mock_client.list_tools = AsyncMock(return_value=[
        {"name": "echo_tool", "description": "Echo", "inputSchema": {"type": "object"}}
    ])
    mock_client.call_tool = AsyncMock(return_value="echoed_result")

    with patch("pam.mcp_tools.MCPClient", return_value=mock_client):
        await register_mcp_tools(registry, mock_app)

    tool = registry.get("mcp.example.echo_tool")
    assert tool is not None

    # 调用 handler
    from pam.base.tool_api import ToolContext
    ctx = ToolContext(session_id="test", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    result = await tool.handler(mock_app, ctx, {"message": "hello"})

    assert result == {"result": "echoed_result"}
    mock_client.call_tool.assert_called_once_with("echo_tool", {"message": "hello"})


@pytest.mark.asyncio
async def test_uppercase_tools_all_register_and_collisions_are_reported(tmp_path):
    """T-127：前面的工具名带大写 / 特殊字符不再让后面的工具丢掉；规范化后撞名的报在连接器上；服务名撞名的后一个不加载"""
    from types import SimpleNamespace
    from pam.tools.connectors.connectors import Connectors

    (tmp_path / "mcp_servers.toml").write_text('''
[servers.my-server]
transport = "stdio"
command = "echo"

[servers.my_server]
transport = "stdio"
command = "echo"
''')
    app = SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path), mcp=McpState())
    registry = ToolRegistry()
    client = AsyncMock()
    client.alive, client.error = True, None
    client.list_tools = AsyncMock(return_value=[
        {"name": "GetUser", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}},
        {"name": "get-user", "inputSchema": {"type": "object"}},
        {"name": "list.Items", "inputSchema": {"type": "object"}},
        {"name": "zzz_last", "inputSchema": {"type": "object"}},
    ])
    with patch("pam.mcp_tools.MCPClient", return_value=client):
        assert await register_mcp_tools(registry, app) == ["my-server"]
    assert {"mcp.my_server.get_user", "mcp.my_server.list_items", "mcp.my_server.zzz_last"} <= set(registry.names())
    assert app.mcp.name_map["my_server"]["get_user"] == "GetUser"
    row = {r["id"]: r for r in Connectors(app, db=None, cfg=app.cfg, ws=None).mcp_servers()}
    assert row["mcp:my-server"]["status"] == "connected"
    assert [(x["code"], x["tool"], x["other"]) for x in row["mcp:my-server"]["issues"]] == [("dup_tool", "get-user", "GetUser")]
    assert row["mcp:my_server"]["status"] == "disconnected"
    assert [(x["code"], x["other"]) for x in row["mcp:my_server"]["issues"]] == [("dup_server", "my-server")]


@pytest.mark.asyncio
@pytest.mark.parametrize("exc, code, reason", [
    (ModuleNotFoundError("No module named 'mcp'"), "sdk_missing", None),
    (FileNotFoundError("npx"), "start_failed", "command_not_found"),
    (None, "start_failed", "timeout"),
])
async def test_start_failures_are_classified_for_the_connector_page(tmp_path, exc, code, reason):
    """起不来的原因归类：缺 SDK 依赖（老环境没装上）、命令找不到、超时，连接器页按类别写一句人话"""
    from types import SimpleNamespace
    from pam.tools.connectors.connectors import Connectors
    from pam.tools.mcp.mcp_client import MCPError

    (tmp_path / "mcp_servers.toml").write_text('[servers.svc]\ntransport = "stdio"\ncommand = "npx"\n')
    app = SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path), mcp=McpState())
    client = AsyncMock()
    client.start = AsyncMock(side_effect=exc if exc is not None else MCPError("start / initialize timeout", "timeout"))
    with patch("pam.mcp_tools.MCPClient", return_value=client):
        assert await register_mcp_tools(ToolRegistry(), app) == []
    (issue,) = Connectors(app, db=None, cfg=app.cfg, ws=None).mcp_servers()[0]["issues"]
    assert issue["code"] == code and issue.get("reason") == reason and issue["text"]


async def test_dropped_connection_shows_up_as_an_issue(tmp_path):
    """连上过、后来对端断了：状态 disconnected，issues 带 disconnected 和原因类别"""
    from types import SimpleNamespace
    from pam.tools.connectors.connectors import Connectors

    (tmp_path / "mcp_servers.toml").write_text('[servers.svc]\ntransport = "stdio"\ncommand = "x"\n')
    dead = SimpleNamespace(alive=False, error="EndOfStream: ", error_kind="handshake")
    app = SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path), mcp=McpState(clients={"svc": dead}))
    row = Connectors(app, db=None, cfg=app.cfg, ws=None).mcp_servers()[0]
    assert row["status"] == "disconnected" and row["issues"][0]["code"] == "disconnected" and row["issues"][0]["reason"] == "handshake"


async def test_grant_for_hyphen_server_matches_approval_scope(app):
    """T-127：带连字符的服务，按连接器授权写的名字和审批时工具名里的那一段一致"""
    from pam.tools.permissions import _grant_target
    from pam.tasking.sentinel import scope_of
    from pam.base.tool_api import Tool

    app.mcp.name_map = {"my_server": {"do_it": "do-it"}}
    tool, kind, val, _ = _grant_target(app, {"connector": "My-Server"})
    assert (tool, kind, val) == ("connector:my_server", "connector_all_actions", "my_server")
    t = Tool(name=make_tool_name("my-server", "do-it"), description="", parameters={}, handler=None, location="mcp", approval="ask")
    assert scope_of(t, {}) == {"connector": val}


@pytest.mark.parametrize("transport,command,url,started,returncode,expected", [
    ("stdio", "python", None, False, None, "disconnected"),
    ("stdio", "python", None, True, None, "connected"),
    ("stdio", "python", None, True, 1, "disconnected"),
    ("stdio", None, "https://example.invalid", False, None, "not_configured"),
    ("http", None, "https://example.invalid", True, None, "connected"),
    ("http", "python", None, False, None, "not_configured"),
    ("sse", None, "https://example.invalid", False, None, "disconnected"),
])
def test_mcp_connector_runtime_status(tmp_path, monkeypatch, transport, command, url, started, returncode, expected):
    from types import SimpleNamespace
    from pam.tools.connectors.connectors import Connectors
    from pam.tools.mcp.mcp_client import MCPClient

    config = {"transport": transport, "command": command, "url": url}
    monkeypatch.setattr("pam.tools.mcp.mcp_client.load_mcp_config", lambda _: {"sample": config})
    client = MCPClient("sample", config)
    client._started, client._eof = started, returncode is not None
    client._runner = SimpleNamespace(done=lambda: False) if started else None
    app = SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path), mcp=McpState(clients={"sample": client}))
    assert Connectors(app, db=None, cfg=app.cfg, ws=None).mcp_servers()[0]["status"] == expected


async def test_stdio_server_gets_whitelisted_env_only(tmp_path, monkeypatch):
    """stdio 服务拿不到 Core 自己的密钥，只拿到白名单和配置里写的 env（原则 27）。"""
    import json
    import sys
    from pam.tools.mcp.mcp_client import MCPClient

    monkeypatch.setenv("TAVILY_API_KEY", "tvly-core-secret-123456")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-core-secret-abcdefghijkl")
    monkeypatch.setenv("SHELL_FUNC_X", "() { :; }")
    script = tmp_path / "envsrv.py"
    script.write_text("import json, os\nfrom mcp.server.mcpserver import MCPServer\ns = MCPServer('env')\n"
                      "@s.tool()\ndef env() -> str:\n    return json.dumps(dict(os.environ))\ns.run()\n")
    client = MCPClient("envcheck", {"transport": "stdio", "command": sys.executable, "args": [str(script)], "env": {"SERVICE_TOKEN": "given"}})
    await client.start()
    try:
        env = json.loads((await client.call_tool("env", {}))["content"][0]["text"])
    finally:
        await client.stop()
    assert "TAVILY_API_KEY" not in env and "OPENAI_API_KEY" not in env and "SHELL_FUNC_X" not in env
    assert env["SERVICE_TOKEN"] == "given"
    assert env["PATH"] == os.environ["PATH"]


async def test_mcp_connector_rpc_tracks_real_registration_and_exit(app):
    """用临时 stdio 服务验证注册、详情能力、拒绝手动操作和进程退出后的状态。"""
    import json
    import sys
    from types import SimpleNamespace
    from pam.mcp_tools import stop_all_mcp_clients
    from pam.entry.muse_rpc import routes as muse_routes
    from rpc_util import fns
    from pam.base.rpc_base import RpcError

    script = app.cfg.data_dir / "qa_srv.py"
    script.write_text("import os\nfrom mcp.server.mcpserver import MCPServer\ns = MCPServer('qa')\n"
                      "@s.tool()\ndef echo() -> str:\n    return 'ok'\n@s.tool()\ndef quit() -> str:\n    os._exit(0)\ns.run()\n")
    (app.cfg.data_dir / "mcp_servers.toml").write_text(
        '[servers.qa]\ntransport = "stdio"\ncommand = ' + json.dumps(sys.executable)
        + '\nargs = ' + json.dumps([str(script)]) + '\n')
    methods = fns(muse_routes(app, None))
    assert app.connectors.get_mcp("mcp:qa")["status"] == "disconnected"
    try:
        assert await register_mcp_tools(app.tools, app) == ["qa"]
        assert app.tools.get("mcp.qa.echo") is not None
        detail = (await methods["connectors.get"]({"id": "mcp:qa", "check": True}, None))["connector"]
        assert detail["status"] == "connected"
        assert detail["capabilities"] == {"connect": False, "disconnect": False, "check": False, "login": False, "logout": False}
        assert "check" not in detail  # 不伪造一次网络健康检查
        listed = (await methods["connectors.list"]({}, None))["connectors"]
        assert detail == next(row for row in listed if row["id"] == "mcp:qa")
        for action in ("connect", "disconnect"):
            with pytest.raises(RpcError) as exc:
                await methods[f"connectors.{action}"]({"id": "mcp:qa"}, None)
            assert exc.value.code == "not_supported"
        with pytest.raises(Exception):
            await app.mcp.clients["qa"].call_tool("quit", {})  # 服务进程自己退出
        for _ in range(50):
            if not app.mcp.clients["qa"].alive:
                break
            await asyncio.sleep(0.1)
        assert app.mcp.clients["qa"]._started  # _started 本身不能证明存活
        assert app.connectors.get_mcp("mcp:qa")["status"] == "disconnected"
        with pytest.raises(KeyError):
            await methods["connectors.get"]({"id": "mcp:missing"}, None)
    finally:
        await stop_all_mcp_clients(app)
