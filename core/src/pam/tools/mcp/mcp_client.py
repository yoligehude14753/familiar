# MCP (Model Context Protocol) 客户端：stdio / http（Streamable HTTP）/ sse 三种传输，协议层用官方 Python SDK
# （https://github.com/modelcontextprotocol/python-sdk，mcp==2.3.0，MIT License，Copyright (c) 2024 Anthropic, PBC）：
# initialize 握手、http 的 Accept / MCP-Protocol-Version / 会话头、请求编号与回包配对、分页、stdio 按流读不受单行长度限制，都由 SDK 做。
# 用法：client = MCPClient(server_id, config, log_dir=…); await client.start(); tools = await client.list_tools(); result = await client.call_tool(name, args)
#   start() 必须在 serve 的事件循环里调（SDK 的连接挂在起它的那个循环上），连接由一个后台任务持有到 stop()。
# 配置来源：data_dir/mcp_servers.toml，env / headers 中 password_file:<path> 自动从文件读取密钥（不进日志）。
# stdio 服务的错误输出写进 <log_dir>/mcp-<server_id>.log（超过 1 MB 从头写），不读走的话服务写满管道会卡住。
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shutil
import tomllib
from pathlib import Path
from typing import Any

from mcp.client.auth.exceptions import OAuthFlowError, OAuthRegistrationError, OAuthTokenError

from ...base import respath

DEFAULT_TIMEOUT = 30  # 工具调用默认超时（秒）
# 首启（拉子进程 + 握手）最多等多久。第一次起 stdio 服务要现下包和 Python：本机实测 `uvx --from 'flights[mcp]' fli-mcp`
# 冷启动 26 s（热缓存 12 s），国内走镜像或要现装 CPython 时更久，60 s 会被当成「启动超时」误判成服务坏了（FIX-FLI）。
# 只有第一次握手按这个时长算；起好之后每次工具调用仍按 MCPClient.timeout（默认 30 s）。
FIRST_START_TIMEOUT = 180
ERRLOG_MAX = 1 << 20

log = logging.getLogger("pam.mcp_client")
_CONFIG_CACHE: dict[tuple[str, int, int], dict[str, dict]] = {}

# 起 stdio 服务要现找可执行文件：Core 由 .app / launchd 拉起时 PATH 常常只有 /usr/bin:/bin:/usr/sbin:/sbin
# （用户的 Homebrew、~/.local/bin 都不在里面），按名字直接找 `uvx` 就找不到 —— 服务卡于是写「没启动：找不到启动命令」，
# 而免费机票（fli，默认开着）就是这么起不来的（FIX-FLI）。所以按「随包的 uv → 常见安装位置」补找一次。
# 随包那份见 macos/scripts/run_core.sh：UV="${PAM_UV:-$RUNTIME/bin/uv}"，即 App 里的 <Core>/bin/uv（包里没有 uvx 这个名字）。
UVX_AS_UV = ["tool", "run"]  # uvx 等价于 `uv tool run`：有 uv 没 uvx（App 包里就是这样）时用它顶上
BIN_DIRS = ("{core}/bin", "~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "~/.cargo/bin")


def _executable(p: str | os.PathLike | None) -> str | None:
    """这个路径是不是一个能直接拉起的可执行文件；是就回绝对路径，否则 None"""
    if not p:
        return None
    try:
        q = Path(str(p)).expanduser()
    except (TypeError, ValueError):
        return None
    return str(q) if q.is_file() and os.access(q, os.X_OK) else None


def find_uv() -> str | None:
    """找一个能用的 uv：PAM_UV（run-core 用的就是这个）→ PATH → 随包的 <Core>/bin/uv → 常见安装位置（BIN_DIRS）。"""
    if p := _executable(os.environ.get("PAM_UV")):
        return p
    if p := shutil.which("uv"):
        return p
    core = respath.repo_root()
    for d in BIN_DIRS:
        if p := _executable(Path(d.format(core=core)) / "uv"):
            return p
    return None


def launcher_for(command: str) -> tuple[str, list[str]]:
    """stdio 服务实际拉起的命令和参数前缀：(可执行文件路径, 要插在配置 args 前面的参数)。
    uvx：PATH 里没有就找 uv 用 `tool run` 顶（见 UVX_AS_UV）；uv / uvx 都找不到 = 这台电脑没装运行组件，
    抛 kind=runtime_missing，服务卡据此说人话（不是「找不到启动命令」这种内部话）。
    其它命令（npx 等）：只按 PATH 找，找不到照旧是 command_not_found；配置里写的就是路径的（用户自己的服务）原样返回，
    由子进程自己报 FileNotFoundError（同一条路）。"""
    name = command.strip()
    if not name or os.sep in name or name.startswith("."):  # 写的就是路径：不猜，照原样拉
        return name, []
    if p := shutil.which(name):
        return p, []
    if name == "uvx":  # 只有 uvx 走「找 uv 顶上」这一条：npx 不在这里乱找，免得跑到用户没打算用的 node 上
        if uv := find_uv():
            return uv, list(UVX_AS_UV)
        raise MCPError("这台电脑上没有 uvx，也没有 uv：免费机票这类服务要它来拉；装法见 设置 › 关于 › 开发者选项",
                       "runtime_missing")
    raise MCPError(f"找不到启动命令：{name}", "command_not_found")


class MCPError(Exception):
    """MCP 调用错误（超时、进程崩溃、JSON-RPC 错误码）。kind 是起不来 / 断开的原因类别，见 failure_kind"""

    def __init__(self, msg: str = "", kind: str = "other"):
        super().__init__(msg)
        self.kind = kind


def failure_kind(e: BaseException) -> str:
    """起不来 / 断开的原因归成几类，服务页按类别写一句人话（connectors.list 的 issues[].reason）：
    sdk_missing 缺 MCP SDK 依赖（Core 装的环境没跟上，升级即可）/ needs_login 服务要登录而我们手上没有可用令牌 /
    config 配置缺 command 或 url / secret_file 密钥文件读不到 / command_not_found 启动命令找不到或不能执行 /
    runtime_missing 这台电脑没有拉这个服务要的运行组件（uvx / uv，见 launcher_for）/
    timeout 启动或握手超时 / unreachable 连不上服务地址 / handshake 握手被对方拒绝或连接中途关了 / other"""
    if isinstance(e, MCPError):
        return e.kind
    # OAuth：服务回 401 而手上没有能用的令牌（用户点了「连接」还没点「登录」，或令牌被吊销）——设置页据此给「登录」按钮
    if isinstance(e, (OAuthTokenError, OAuthFlowError, OAuthRegistrationError)):
        return "needs_login"
    # SDK 自己的 MCPError（mcp.shared.exceptions.MCPError，不是本文件这个）：服务要 OAuth 时 SDK 抛 code -32010 / "oauth required"。
    # 它和 anyio、httpx 的错误一样都是 mcp. 模块下的，不先认出来就会掉进最后的 handshake，界面写成「服务没有正常响应」，
    # 而「需要登录」的判定（connectors.list 的 needs_login）要求 reason 是 needs_login，于是登录按钮永远不出现。
    if type(e).__name__ == "MCPError" and (getattr(e, "code", None) == -32010 or "oauth" in str(e).lower()):
        return "needs_login"
    if isinstance(e, ImportError):
        return "sdk_missing"
    if isinstance(e, (FileNotFoundError, PermissionError)):
        return "command_not_found"
    if isinstance(e, (asyncio.TimeoutError, TimeoutError)):
        return "timeout"
    mod, name = type(e).__module__ or "", type(e).__name__
    if name in ("UnauthorizedError", "AuthorizationError") or (mod.startswith("httpx") and "Status" in name and "401" in str(e)):
        return "needs_login"
    if isinstance(e, (ConnectionError, OSError)) or (mod.startswith(("httpx", "httpcore")) and ("Connect" in name or "Status" in name)):
        return "unreachable"
    if mod.startswith(("mcp.", "anyio")):
        return "handshake"
    return "other"


def tool_key(raw: str) -> str:
    """server_id / tool_name 在 Core 里的写法：和工具注册表的 canonical 同一规则（小写、驼峰拆成下划线、别的字符都成下划线），
    不含点；工具名 mcp.<server>.<tool> 的两段、授权和审批卡上的连接器名都用它。全是符号的回空串"""
    from ...base.tool_api import canonical

    return canonical(re.sub(r"[^A-Za-z0-9]+", "_", raw))


def load_password_file(path: str) -> str:
    """从文件读取密钥（去除首尾空白），权限检查 & 空文件拒绝"""
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"MCP password file not found: {path}")
    mode = p.stat().st_mode & 0o777
    if mode & 0o077:
        raise PermissionError(f"MCP password file {path} has insecure permissions {oct(mode)}, must be 0600")
    content = p.read_text(encoding="utf-8").strip()
    if not content:
        raise ValueError(f"MCP password file {path} is empty")
    return content


# stdio 服务只继承这几个环境变量，Core 自己的密钥（模型 key、TAVILY_API_KEY 等）不传下去；服务要的 key 写在配置 env 里。
# 清单照抄 MCP Python SDK mcp/client/stdio/__init__.py DEFAULT_INHERITED_ENV_VARS / get_default_environment
# （https://github.com/modelcontextprotocol/python-sdk，MIT License，Copyright (c) 2024 Anthropic, PBC），另加语言、临时目录和代理三类。
INHERITED_ENV = (
    ["APPDATA", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "PATH", "PATHEXT", "PROCESSOR_ARCHITECTURE",
     "SYSTEMDRIVE", "SYSTEMROOT", "TEMP", "USERNAME", "USERPROFILE"]
    if os.name == "nt" else ["HOME", "LOGNAME", "PATH", "SHELL", "TERM", "USER"]
) + ["LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TMP", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
     # uvx 的缓存和 Python 跟着 Core 的运行目录走（run_core.sh 导出的这两个变量）：服务要的包和解释器就落在同一个
     # runtime 下，首启不用再下一套、也不会写进包内或被备份的数据目录。别的服务用不上，多传这两个变量没有副作用。
     "UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR"]


def default_env() -> dict[str, str]:
    out = {}
    for k in INHERITED_ENV:
        v = os.environ.get(k)
        if v is None or v.startswith("()"):  # 跳过 shell 函数，同 SDK
            continue
        out[k] = v
    return out


def resolve_env(env: dict[str, str]) -> dict[str, str]:
    """处理 env 中的 password_file: 前缀，读取实际密钥"""
    out = {}
    for k, v in env.items():
        if isinstance(v, str) and v.startswith("password_file:"):
            out[k] = load_password_file(v[len("password_file:"):])
        else:
            out[k] = v
    return out


class MCPClient:
    """MCP 服务器客户端（单个 server 实例）：一个后台任务持有 SDK 的传输和会话，调用经它发出"""

    def __init__(self, server_id: str, config: dict, log_dir: Path | None = None,
                 auth: Any = None):  # default-ok: 匿名连是常态，OAuth provider 只在登录过之后才由调用方传进来
        self.server_id = server_id
        self.config = config
        self.transport = config.get("transport", "stdio")
        self.timeout = float(config.get("timeout", DEFAULT_TIMEOUT))
        self.log_dir = log_dir
        # 远程服务的 OAuth（mcp_oauth.auth_for 给的 OAuthClientProvider）：带 Bearer、过期自动刷新；None = 匿名连
        self.auth = auth
        self._session: Any = None
        self._runner: asyncio.Task | None = None
        self._stop: asyncio.Event | None = None
        self._lock = asyncio.Lock()
        self._eof = False
        self._started = False
        self.error: str | None = None
        self.error_kind: str | None = None  # failure_kind：起不来 / 断开的原因类别

    @property
    def alive(self) -> bool:
        """连着：握手成功、对端没断（stdio 进程没退出 / http 流没关）、没 stop"""
        return self._started and not self._eof and self._runner is not None and not self._runner.done()

    async def start(self) -> None:
        if self._started:
            return
        if self.transport not in ("stdio", "http", "sse"):
            raise ValueError(f"Unknown MCP transport: {self.transport}")
        self._stop, self._eof = asyncio.Event(), False
        ready: asyncio.Future = asyncio.get_running_loop().create_future()
        ready.add_done_callback(self._consume_ready)
        self._runner = asyncio.create_task(self._run(ready), name=f"mcp:{self.server_id}")
        try:
            await asyncio.wait_for(asyncio.shield(ready), timeout=max(self.timeout, FIRST_START_TIMEOUT))
        except asyncio.TimeoutError:
            await self._abort_start(ready)
            raise MCPError(f"MCP server {self.server_id}: start / initialize timeout", "timeout") from None
        except BaseException:
            await self._abort_start(ready)
            raise
        self._started = True

    @staticmethod
    def _consume_ready(fut: asyncio.Future) -> None:
        """Mark a startup exception as retrieved even if start() already exited before awaiting it."""
        if not fut.cancelled():
            fut.exception()

    @staticmethod
    def _retire_ready(ready: asyncio.Future) -> None:
        """start() owns ready until it returns: on any exit before handshake it marks the future done
        so _run() cannot later set an exception on a future nobody will await."""
        if ready.done():
            if not ready.cancelled():
                ready.exception()
            return
        ready.cancel()

    async def _abort_start(self, ready: asyncio.Future) -> None:
        self._retire_ready(ready)
        await self.stop(immediate=True)

    async def stop(self, *, immediate: bool = False) -> None:
        if self._stop is not None:
            self._stop.set()
        if self._runner is not None and not self._runner.done():
            if immediate:
                self._runner.cancel()
            else:
                try:
                    await asyncio.wait_for(asyncio.shield(self._runner), timeout=10)
                except (asyncio.TimeoutError, Exception):  # noqa: BLE001  关不干净也要往下走
                    self._runner.cancel()
            if not self._runner.done():
                self._runner.cancel()
                with contextlib.suppress(BaseException):
                    await self._runner
        self._session, self._started = None, False

    def _errlog(self):
        if self.log_dir is None:
            return open(os.devnull, "w", encoding="utf-8")
        self.log_dir.mkdir(parents=True, exist_ok=True)
        p = self.log_dir / f"mcp-{tool_key(self.server_id) or 'server'}.log"
        big = p.exists() and p.stat().st_size > ERRLOG_MAX
        return open(p, "w" if big else "a", encoding="utf-8", errors="replace")

    def _headers(self) -> dict[str, str]:
        try:
            return {str(k): str(v) for k, v in resolve_env(self.config.get("headers") or {}).items()}
        except (FileNotFoundError, PermissionError, ValueError) as e:
            raise MCPError(f"MCP server {self.server_id} headers setup failed: {e}", "secret_file") from e

    async def _open(self, stack: contextlib.AsyncExitStack):
        """建传输，返回 (read, write) 流"""
        if self.transport == "stdio":
            from mcp import StdioServerParameters
            from mcp.client.stdio import stdio_client

            cmd = self.config.get("command")
            if not cmd:
                raise MCPError(f"MCP server {self.server_id}: missing 'command' for stdio transport", "config")
            try:
                env = {**default_env(), **resolve_env(self.config.get("env") or {})}
            except (FileNotFoundError, PermissionError, ValueError) as e:
                raise MCPError(f"MCP server {self.server_id} env setup failed: {e}", "secret_file") from e
            errlog = stack.enter_context(self._errlog())
            # 命令按 launcher_for 解析：PATH 里没有 uvx 时用随包的 uv / 常见安装位置的 uv，`uv tool run` 顶上；
            # 两个都没有就抛 runtime_missing（服务卡说「这台电脑还没装运行组件」），不再糊成「找不到启动命令」。
            command, prefix = launcher_for(str(cmd))
            params = StdioServerParameters(command=command, args=[*prefix, *[str(a) for a in self.config.get("args") or []]],
                                           env=env, cwd=self.config.get("cwd"), encoding_error_handler="replace")
            return await stack.enter_async_context(stdio_client(params, errlog=errlog))
        url = self.config.get("url")
        if not url:
            raise MCPError(f"MCP server {self.server_id}: missing 'url' for {self.transport} transport", "config")
        import httpx2

        def client(headers=None, timeout=None, auth=None) -> "httpx2.AsyncClient":
            """同 SDK 的 create_mcp_http_client，只多一条 trust_env=False：Core 的出站一律不走环境代理"""
            kw: dict[str, Any] = {"timeout": timeout or httpx2.Timeout(self.timeout, read=max(self.timeout, 300)), "trust_env": False}
            if headers is not None:
                kw["headers"] = headers
            if auth is not None:
                kw["auth"] = auth
            return httpx2.AsyncClient(**kw)

        if self.transport == "sse":
            from mcp.client.sse import sse_client

            return await stack.enter_async_context(sse_client(url, headers=self._headers(), timeout=self.timeout, httpx_client_factory=client,
                                                             auth=self.auth))
        from mcp.client.streamable_http import streamable_http_client

        hc = await stack.enter_async_context(client(headers=self._headers(), auth=self.auth))
        return await stack.enter_async_context(streamable_http_client(url, http_client=hc))

    async def _run(self, ready: asyncio.Future) -> None:
        import anyio
        from mcp import ClientSession

        try:
            async with contextlib.AsyncExitStack() as stack:
                read, write = await self._open(stack)
                # 中间接一段：对端断开（stdio 进程退出 / http 流关）时记下，连接器状态才能如实显示「已断开」
                fwd, rx = anyio.create_memory_object_stream(0)

                async def pump() -> None:
                    try:
                        async with fwd:
                            async for m in read:
                                await fwd.send(m)
                    except (anyio.ClosedResourceError, anyio.BrokenResourceError, anyio.EndOfStream):
                        pass
                    finally:
                        self._eof = True

                tg = await stack.enter_async_context(anyio.create_task_group())
                tg.start_soon(pump)
                session = await stack.enter_async_context(ClientSession(rx, write, read_timeout_seconds=max(self.timeout, FIRST_START_TIMEOUT)))  # 握手按首启的时限；每次调用另按 timeout
                await session.initialize()
                self._session = session
                if not ready.done():
                    ready.set_result(None)
                stop = self._stop
                await stop.wait()
                tg.cancel_scope.cancel()
        except BaseException as e:  # 起不来、握手失败、中途断开都记在 error 上
            leaf = e
            while isinstance(leaf, BaseExceptionGroup) and leaf.exceptions:  # anyio 任务组包了一层：报里面真正的那个
                leaf = leaf.exceptions[0]
            self.error = f"{type(leaf).__name__}: {leaf}"[:300]
            self.error_kind = failure_kind(leaf)
            if not ready.done():
                ready.set_exception(e if isinstance(e, MCPError) else MCPError(f"Failed to start MCP server {self.server_id}: {self.error}", self.error_kind))
            if isinstance(e, asyncio.CancelledError):
                raise
            log.warning("MCP server %s：连接结束：%s", self.server_id, self.error)
        finally:
            self._eof, self._session = True, None

    async def _request(self, fn):
        if not self.alive or self._session is None:
            raise MCPError(f"MCP server {self.server_id} not connected")
        from mcp.shared.exceptions import MCPError as SdkError

        async with self._lock:  # 一个服务同一时间只有一个请求在等：SDK 按编号配对回包，锁住是为了不让慢工具把别的调用一起拖超时
            try:
                return await asyncio.wait_for(fn(self._session), timeout=self.timeout + 5)
            except asyncio.TimeoutError:
                raise MCPError(f"MCP server {self.server_id} timeout after {self.timeout:g}s") from None
            except SdkError as e:
                raise MCPError(f"MCP server {self.server_id} error: {e.error.message}") from e
            except MCPError:
                raise
            except Exception as e:  # 连接断了、回包不合规
                raise MCPError(f"MCP server {self.server_id} call failed: {type(e).__name__}: {e}") from e

    async def list_tools(self) -> list[dict]:
        """tools/list（按 next_cursor 翻完），返回 [{name, description, inputSchema, annotations?}]"""
        from mcp import types

        out: list[dict] = []
        cursor = None
        for _ in range(100):
            res = await self._request(lambda s, c=cursor: s.list_tools(params=types.PaginatedRequestParams(cursor=c) if c else None))
            out += [t.model_dump(by_alias=True, mode="json", exclude_none=True) for t in res.tools]
            cursor = res.next_cursor
            if not cursor:
                break
        return out

    async def call_tool(self, name: str, arguments: dict) -> Any:
        """tools/call，返回结果对象（{content:[…], structuredContent?, isError?}）"""
        res = await self._request(lambda s: s.call_tool(name, arguments, read_timeout_seconds=self.timeout))
        return res.model_dump(by_alias=True, mode="json", exclude_none=True) if hasattr(res, "model_dump") else res


def load_mcp_config(config_path: Path) -> dict[str, dict]:
    """加载 mcp_servers.toml，返回 {server_id: config_dict}"""
    try:
        st = config_path.stat()
    except OSError:
        return {}
    key = (str(config_path), st.st_mtime_ns, st.st_size)
    if key in _CONFIG_CACHE:
        return _CONFIG_CACHE[key]
    try:
        data = tomllib.loads(config_path.read_text(encoding="utf-8"))
        servers = data.get("servers", {})
        out = servers if isinstance(servers, dict) else {}
    except (OSError, tomllib.TOMLDecodeError):
        out = {}
    if len(_CONFIG_CACHE) >= 32:
        _CONFIG_CACHE.pop(next(iter(_CONFIG_CACHE)))
    _CONFIG_CACHE[key] = out
    return out


def secret_files(data_dir: Path) -> list[Path]:
    """mcp_servers.toml 里各服务 env 写成 `password_file:<路径>` 的密钥文件（给 safety.Redactor.add_secret_source 登记，遮这些文件里的值）。"""
    out: list[Path] = []
    for srv in load_mcp_config(Path(data_dir) / "mcp_servers.toml").values():
        for v in ((srv or {}).get("env") or {}).values() if isinstance(srv, dict) else []:
            if isinstance(v, str) and v.startswith("password_file:"):
                out.append(Path(v[len("password_file:"):]).expanduser())
    return out
