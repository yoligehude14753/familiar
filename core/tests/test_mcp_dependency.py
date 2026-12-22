# MCP SDK 在 uv 同步后的 Core 环境中可用；安装链路另由 test_core_env 覆盖。
from importlib.metadata import distribution, version

from packaging.requirements import Requirement


def test_mcp_is_a_required_dependency_and_importable():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    requirements = [Requirement(item) for item in distribution("pam").requires or []]
    required = [item for item in requirements if item.name == "mcp" and item.marker is None]
    assert required and all(version("mcp") in item.specifier for item in required)
    assert callable(ClientSession) and callable(stdio_client)
    assert StdioServerParameters(command="test-mcp", args=["--stdio"]).args == ["--stdio"]
