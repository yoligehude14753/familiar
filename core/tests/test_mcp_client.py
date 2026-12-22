# MCP 客户端测试：纯函数（名字规范化、密钥文件、配置）+ 用官方 SDK 写的假服务（stdio 子进程、Streamable HTTP）跑真实握手和调用，
# 覆盖：initialize 握手、超过 64 KB 的单条回包、错误输出写进日志不卡管道、并发调用各拿各的回包、超时、服务端报错、进程退出后不算连着（T-126）。
# 跑：uv run pytest tests/test_mcp_client.py
import asyncio
import socket
import sys
import time

import pytest

from pam.tools.mcp import mcp_client
from pam.tools.mcp.mcp_client import (
    MCPClient, MCPError, FIRST_START_TIMEOUT, launcher_for, find_uv, load_mcp_config, tool_key, load_password_file,
    resolve_env, failure_kind
)

FAKE = """
import sys, time
from mcp.server.mcpserver import MCPServer

s = MCPServer("fake")

@s.tool()
def echo(text: str) -> str:
    return text

@s.tool()
def big(n: int) -> str:
    return "x" * n

@s.tool()
def slow(seconds: float, tag: str) -> str:
    time.sleep(seconds)
    return tag

@s.tool()
def boom() -> str:
    raise ValueError("坏了")

@s.tool()
def quit() -> str:
    import os
    os._exit(0)

sys.stderr.write("noise " * 40000 + "\\n")  # 240 KB 错误输出：没人读走的话管道写满，服务卡住起不来
sys.stderr.flush()
if sys.argv[1:2] == ["http"]:
    s.run("streamable-http", host="127.0.0.1", port=int(sys.argv[2]))
else:
    s.run()
"""


@pytest.fixture
def fake(tmp_path):
    p = tmp_path / "fake_mcp.py"
    p.write_text(FAKE)
    return p


def test_tool_key():
    """server_id / tool_name 规范化：和工具注册表 canonical 同一规则，不带点"""
    assert tool_key("example-server") == "example_server"
    assert tool_key("tool.name") == "tool_name"
    assert tool_key("already_ok") == "already_ok"
    assert tool_key("mix-ed.chars_123") == "mix_ed_chars_123"
    assert tool_key("getUser") == "get_user" and tool_key("Get-User.Info") == "get_user_info"
    assert tool_key("a__b") == "a_b" and tool_key("中文") == ""


def test_load_password_file_success(tmp_path):
    """测试从文件读取密钥"""
    secret_file = tmp_path / "secret.key"
    secret_file.write_text("my_api_key_123\n")
    secret_file.chmod(0o600)

    result = load_password_file(str(secret_file))
    assert result == "my_api_key_123"


def test_load_password_file_insecure_permissions(tmp_path):
    """测试权限过宽时拒绝"""
    secret_file = tmp_path / "secret.key"
    secret_file.write_text("key")
    secret_file.chmod(0o644)

    with pytest.raises(PermissionError, match="insecure permissions"):
        load_password_file(str(secret_file))


def test_load_password_file_empty(tmp_path):
    """测试空文件拒绝"""
    secret_file = tmp_path / "empty.key"
    secret_file.write_text("")
    secret_file.chmod(0o600)

    with pytest.raises(ValueError, match="is empty"):
        load_password_file(str(secret_file))


def test_load_password_file_not_found(tmp_path):
    """测试文件不存在"""
    with pytest.raises(FileNotFoundError, match="not found"):
        load_password_file(str(tmp_path / "nonexistent.key"))


def test_resolve_env_with_password_file(tmp_path):
    """测试 env 中 password_file: 前缀处理"""
    secret_file = tmp_path / "token.txt"
    secret_file.write_text("bearer_token_xyz")
    secret_file.chmod(0o600)

    env = {
        "API_KEY": f"password_file:{secret_file}",
        "PLAIN_VAR": "plain_value"
    }
    result = resolve_env(env)

    assert result["API_KEY"] == "bearer_token_xyz"
    assert result["PLAIN_VAR"] == "plain_value"


def test_load_mcp_config(tmp_path):
    """测试加载 mcp_servers.toml"""
    config_file = tmp_path / "mcp_servers.toml"
    config_file.write_text("""
[servers.example]
transport = "stdio"
command = "npx"
args = ["-y", "test"]
timeout = 60
""")

    result = load_mcp_config(config_file)
    assert "example" in result
    assert result["example"]["transport"] == "stdio"
    assert result["example"]["command"] == "npx"
    assert result["example"]["timeout"] == 60


def test_load_mcp_config_missing_file(tmp_path):
    """测试配置文件不存在"""
    result = load_mcp_config(tmp_path / "nonexistent.toml")
    assert result == {}


async def test_stdio_handshake_big_reply_stderr_and_concurrency(fake, tmp_path):
    client = MCPClient("fake-srv", {"transport": "stdio", "command": sys.executable, "args": [str(fake)], "timeout": 20}, log_dir=tmp_path / "logs")
    await client.start()
    try:
        assert client.alive
        names = {t["name"] for t in await client.list_tools()}
        assert {"echo", "big", "slow", "boom", "quit"} <= names
        r = await client.call_tool("echo", {"text": "你好"})
        assert r["content"][0]["text"] == "你好" and not r.get("isError")
        r = await client.call_tool("big", {"n": 300_000})  # 单行回包远超 64 KB
        assert len(r["content"][0]["text"]) == 300_000
        a, b = await asyncio.gather(client.call_tool("slow", {"seconds": 0.3, "tag": "a"}), client.call_tool("echo", {"text": "b"}))
        assert a["content"][0]["text"] == "a" and b["content"][0]["text"] == "b"  # 各自拿到自己那条回包
        r = await client.call_tool("boom", {})
        assert r.get("isError")  # 工具自己出错：作为结果交回，不算连接出错
        assert "noise" in (tmp_path / "logs" / "mcp-fake_srv.log").read_text()
        with pytest.raises(MCPError):
            await client.call_tool("quit", {})
        for _ in range(50):
            if not client.alive:
                break
            await asyncio.sleep(0.1)
        assert not client.alive  # 进程退出：不再算连着
    finally:
        await client.stop()
    assert not client.alive


async def test_stdio_timeout(fake, tmp_path):
    client = MCPClient("fake", {"transport": "stdio", "command": sys.executable, "args": [str(fake)], "timeout": 1}, log_dir=tmp_path)
    await client.start()
    try:
        t = time.monotonic()
        with pytest.raises(MCPError):
            await client.call_tool("slow", {"seconds": 10, "tag": "x"})
        assert time.monotonic() - t < 9
    finally:
        await client.stop()


async def test_start_failure_is_reported():
    client = MCPClient("nope", {"transport": "stdio", "command": "/nonexistent/mcp-server"})
    with pytest.raises(MCPError) as ei:
        await client.start()
    assert not client.alive and client.error
    assert ei.value.kind == client.error_kind == "command_not_found"  # 连接器页写「找不到启动命令」
    bad = MCPClient("nocmd", {"transport": "stdio"})
    with pytest.raises(MCPError) as ei:
        await bad.start()
    assert ei.value.kind == "config"


# ---------- 起 stdio 服务从哪找 uvx（FIX-FLI）:App / launchd 拉起的 Core PATH 里没有用户的 uvx ----------

def _fake_exe(p):
    p.write_text("#!/bin/sh\nexit 0\n")
    p.chmod(0o755)
    return p


def test_launcher_prefers_uvx_on_path(tmp_path, monkeypatch):
    """PATH 里有 uvx 就用它，不加任何前缀参数。"""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uvx = _fake_exe(bin_dir / "uvx")
    monkeypatch.setenv("PATH", str(bin_dir))
    assert launcher_for("uvx") == (str(uvx), [])


def test_launcher_falls_back_to_uv_tool_run(tmp_path, monkeypatch):
    """PATH 里没有 uvx、只有 uv（App 包里带的就是 bin/uv，没有 uvx 这个名字）：用 `uv tool run` 顶上，
    等价于 uvx；PAM_UV 指向的那份排第一（run-core.sh 用的就是它）。"""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uv = _fake_exe(bin_dir / "uv")
    monkeypatch.setenv("PATH", "/nonexistent")  # 只有 uv，不在 PATH 里：走 PAM_UV
    monkeypatch.setenv("PAM_UV", str(uv))
    monkeypatch.setattr(mcp_client, "BIN_DIRS", ())
    assert launcher_for("uvx") == (str(uv), ["tool", "run"])
    monkeypatch.setenv("PATH", str(bin_dir))  # uv 在 PATH 里也一样
    monkeypatch.delenv("PAM_UV")
    assert launcher_for("uvx") == (str(uv), ["tool", "run"])


def test_launcher_finds_the_bundled_uv(tmp_path, monkeypatch):
    """App 包里的 <Core>/bin/uv：PATH 和 PAM_UV 都没有它时按 BIN_DIRS 里的 {core}/bin 找（run_core.sh 用的就是这份）。"""
    (tmp_path / "bin").mkdir()
    uv = _fake_exe(tmp_path / "bin" / "uv")
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.delenv("PAM_UV", raising=False)
    monkeypatch.setattr(mcp_client, "BIN_DIRS", ("{core}/bin",))
    monkeypatch.setattr(mcp_client.respath, "repo_root", lambda: tmp_path)
    assert find_uv() == str(uv) and launcher_for("uvx") == (str(uv), ["tool", "run"])


def test_launcher_without_any_uv_is_runtime_missing(tmp_path, monkeypatch):
    """这台电脑既没有 uvx 也没有 uv：不是「找不到启动命令」那种内部话，kind=runtime_missing，服务卡据此说人话。"""
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.delenv("PAM_UV", raising=False)
    monkeypatch.setattr(mcp_client, "BIN_DIRS", ())
    assert find_uv() is None
    with pytest.raises(MCPError) as ei:
        launcher_for("uvx")
    assert ei.value.kind == failure_kind(ei.value) == "runtime_missing"


def test_launcher_keeps_npx_and_explicit_paths_as_they_were(tmp_path, monkeypatch):
    """npx 不跟着乱找（免得跑到用户没打算用的 node 上）：PATH 里没有就是 command_not_found；
    配置里写的就是路径的（用户自己的服务）原样返回，由子进程报 FileNotFoundError（还是 command_not_found）。"""
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.setattr(mcp_client, "BIN_DIRS", ())  # 本机 /opt/homebrew/bin/npx 不许顶上来
    with pytest.raises(MCPError) as ei:
        launcher_for("npx")
    assert ei.value.kind == "command_not_found"
    assert launcher_for("/usr/local/bin/my-server") == ("/usr/local/bin/my-server", [])
    assert launcher_for("./run.sh") == ("./run.sh", [])


async def test_start_without_uv_reports_runtime_missing(tmp_path, monkeypatch):
    """免费机票起不来、本机又没装 uv：start() 抛 runtime_missing，issues 里给的就是这个 reason（服务卡写「还没装运行组件」）。"""
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.delenv("PAM_UV", raising=False)
    monkeypatch.setattr(mcp_client, "BIN_DIRS", ())
    client = MCPClient("fli", {"transport": "stdio", "command": "uvx", "args": ["--from", "flights[mcp]", "fli-mcp"]},
                       log_dir=tmp_path)
    with pytest.raises(MCPError) as ei:
        await client.start()
    assert ei.value.kind == client.error_kind == "runtime_missing"
    assert not client.alive


def test_first_start_timeout_is_long_enough_for_the_first_pull():
    """第一次起服务要现下包（本机实测 fli 冷启动 26 s）：首启时限写成常量，别退回到 60 s 让首启被判超时。"""
    assert FIRST_START_TIMEOUT >= 120


async def _start_http_server(fake):
    """起假服务并等它真能回 HTTP。端口是「先绑后放」取的，放掉到服务绑定之间可能被并行进程抢走（此时探测会连到别人的服务），
    所以用一个仍在运行的子进程 + 换端口重试来排除这个竞争。"""
    for _attempt in range(3):
        with socket.socket() as so:
            so.bind(("127.0.0.1", 0))
            port = so.getsockname()[1]
        proc = await asyncio.create_subprocess_exec(sys.executable, str(fake), "http", str(port), stderr=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL)
        for _ in range(300):  # 等 uvicorn 真能回 HTTP（只连得上 TCP 还不够）
            if proc.returncode is not None:
                break  # 子进程已退出（多半端口被抢）：换端口重试
            try:
                r, w = await asyncio.open_connection("127.0.0.1", port)
                w.write(b"GET /mcp HTTP/1.1\r\nHost: x\r\n\r\n")
                await w.drain()
                line = await asyncio.wait_for(r.readline(), 2)
                w.close()
                if line.startswith(b"HTTP/"):
                    await asyncio.sleep(0.3)  # 路由与会话管理器初始化略晚于首个 HTTP 回包
                    if proc.returncode is None:
                        return proc, port
                    break
            except (OSError, asyncio.TimeoutError):
                pass
            await asyncio.sleep(0.1)
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
    raise AssertionError("假 MCP http 服务三次都没起来")


async def test_streamable_http(fake, tmp_path):
    """http 走 Streamable HTTP：SDK 带 Accept、MCP-Protocol-Version、会话头，服务端认这些头才回"""
    proc, port = await _start_http_server(fake)
    try:
        client = MCPClient("web", {"transport": "http", "url": f"http://127.0.0.1:{port}/mcp", "timeout": 20, "headers": {"X-Test": "1"}})
        await client.start()
        try:
            assert "echo" in {t["name"] for t in await client.list_tools()}
            assert (await client.call_tool("echo", {"text": "hi"}))["content"][0]["text"] == "hi"
        finally:
            await client.stop()
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
