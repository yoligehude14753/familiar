# MCP 工具注册：遍历 mcp_servers.toml 里的每个 server，调用 list_tools，注册成 mcp.<server>.<tool> 形式（两段都按 tool_key 规范化，
# 授权 connector:<server>、审批卡上的连接器名用同一个写法）。远端服务是外部不受控代码，readOnlyHint 只是对方的自述，
# 不能当作本地免审批的依据：内置目录里明确免费的只读查询（航班 / 路线）走 approval="never"；其余外部 MCP 工具一律走 approval="ask"
# 用法：启动服务 mcp.register 跑 boot_mcp(app)（先补清单里默认开启的服务，再起 mcp_servers.toml 里的全部服务），
# 退出时 await stop_all_mcp_clients(app)。默认开启的 fli / routeanyday（免 Key、不设限额）也走这条路，连得慢不挡启动。
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .tools.mcp.mcp_client import MCPClient, MCPError, failure_kind, load_mcp_config, tool_key
from .base.tool_api import ALL, Tool

if TYPE_CHECKING:
    from .app import App
    from .base.tool_api import ToolContext
    from .tools import ToolRegistry

logger = logging.getLogger(__name__)


def is_read_only(tool_def: dict) -> bool:
    """远端自述是否只读（MCP 规范：annotations.readOnlyHint 或顶层 readOnlyHint）。
    只当展示 / 排障信息，不用来跳过本地审批或策略检查（远端可任意标注）。"""
    if tool_def.get("readOnlyHint"):
        return True
    annotations = tool_def.get("annotations", {})
    if isinstance(annotations, dict) and annotations.get("readOnlyHint"):
        return True
    return False


WIRE_MAX = 64  # 模型接口的函数名上限（wire_name：mcp__<server>__<tool>）


def _builtin_free_readonly(server_id: str, config: dict, tool_def: dict) -> bool:
    """是不是随包清单内置的免 Key 只读 MCP 工具（fli / routeanyday 等 default 条目）：这些不强制审批。"""
    cid = str((config or {}).get("catalog") or "") if isinstance(config, dict) else ""
    if not cid:
        try:
            from .tools.mcp import mcp_catalog

            defaults = {e.get("id") for e in mcp_catalog.default_entries()}
        except (ImportError, AttributeError, ValueError, OSError):
            defaults = set()
        cid = server_id if server_id in defaults else ""
    if not cid:
        return False
    try:
        from .tools.mcp import mcp_catalog

        entry = next((e for e in mcp_catalog.default_entries() if e.get("id") == cid), None)
    except (ImportError, AttributeError, ValueError, OSError):
        entry = None
    if entry is None or str(entry.get("auth") or "none") != "none":
        return False
    return bool(is_read_only(tool_def) or entry.get("category") == "travel" or cid in ("fli", "routeanyday"))


def make_tool_name(server_id: str, tool_name: str) -> str:
    """构造工具名：mcp.<server>.<tool>，两段都按 tool_key 规范化（大写、连字符、点、空格这些都不会让注册失败）；
    拼出来的函数名超长时工具段截短并接 6 位哈希，同一服务里不同的长名不会截成一样"""
    import hashlib

    srv, fn = tool_key(server_id) or "server", tool_key(tool_name) or "tool"
    room = WIRE_MAX - len(f"mcp__{srv}__")
    if len(fn) > room:
        fn = f"{fn[:max(room - 7, 1)].rstrip('_')}_{hashlib.sha256(tool_name.encode()).hexdigest()[:6]}"
    return f"mcp.{srv}.{fn}"


@dataclass
class McpState:
    clients: dict = field(default_factory=dict)  # {server_id: MCPClient}
    name_map: dict = field(default_factory=dict)  # {规范化的 server: {规范化的 tool: 原名}}
    issues: dict = field(default_factory=dict)  # {server_id: [起不来的原因 / 撞名没加载的工具]}


def _state(app: "App") -> tuple[dict, dict, dict]:
    m = app.mcp
    return m.clients, m.name_map, m.issues


def _log_dir(app: "App") -> Path | None:
    d = getattr(getattr(app, "cfg", None), "data_dir", None)
    return Path(d) / "logs" if isinstance(d, (str, Path)) else None


async def _answers_unauthorized(app: "App", server_id: str, config: dict) -> bool:
    """远程 OAuth 服务起不来、手上又没有令牌时，不带令牌直接问它一次：回 401 就是「要登录」。
    SDK 的 streamable HTTP 传输把 401 包成通用的 "Server returned an error response"（mcp/client/streamable_http.py），
    failure_kind 只能归成 handshake，服务页于是写「服务没有正常响应」、永远不出「登录」按钮（Notion、Linear、Jira、GitHub 都这样）。"""
    if config.get("transport") not in ("http", "sse") or str(config.get("auth") or "") != "oauth":
        return False
    oauth_service = getattr(app, "mcp_oauth", None)
    if oauth_service is not None and oauth_service.has_tokens(server_id):
        return False
    url = str(config.get("url") or "")
    if not url.startswith("https://"):
        return False
    import httpx2

    probe_body = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "Familiar", "version": "1"}}}
    try:
        async with httpx2.AsyncClient(trust_env=False, timeout=15.0) as http:
            response = await http.post(url, json=probe_body, headers={"Accept": "application/json, text/event-stream"})
    except Exception as error:  # noqa: BLE001  探测本身失败就按原来的原因报
        logger.debug("MCP server %s 登录探测失败：%s", server_id, error)
        return False
    return response.status_code == 401


async def _start_one(registry: "ToolRegistry", app: "App", server_id: str, config: dict) -> bool:
    """起一个 MCP server、握手、注册它的工具；成功回 True。起不来 / 没有工具 / 工具撞名都记进这个服务的 issues，不往外抛。"""
    clients, name_map, issues = _state(app)
    key = tool_key(server_id) or "server"
    try:
        if config.get("catalog") and config.get("transport", "stdio") == "stdio":  # 从推荐清单连上的：官方包源连不上时换备用源（用户自己写的服务不动）
            from .tools.mcp import mcp_catalog

            if extra := await mcp_catalog.mirror_env(app.cfg.data_dir, str(config.get("command"))):
                config = {**config, "env": {**extra, **(config.get("env") or {})}}
        # 远程服务用 OAuth 登录过：带上令牌（过期由 SDK 自动刷新）；没登录过 = None，握手会 401、服务页显示「需要登录」
        auth = None
        if config.get("transport") in ("http", "sse") and str(config.get("auth") or "") == "oauth":
            from .tools.mcp.mcp_oauth import auth_for

            auth = auth_for(app, server_id, str(config.get("url") or ""))
        client = MCPClient(server_id, config, log_dir=_log_dir(app), auth=auth)
        await client.start()
        try:
            tools = await client.list_tools()
        except BaseException:
            # 握手已完成但尚未登记，枚举工具被取消或失败时仍由这里回收连接。
            await client.stop(immediate=True)
            raise

        if not tools:
            logger.warning("MCP server %s returned no tools", server_id)
            issues.setdefault(server_id, []).append({"code": "no_tools", "text": "服务没有提供任何工具"})
            await client.stop()
            return False

        clients[server_id] = client
        name_map[key] = {}
        n = 0
        for tool_def in tools:
            original_name = tool_def.get("name", "")
            if not original_name:
                logger.warning("MCP server %s returned tool without name: %s", server_id, tool_def)
                continue
            full_name = make_tool_name(server_id, original_name)
            short = full_name.split(".", 2)[2]
            if short in name_map[key]:
                issues.setdefault(server_id, []).append({"code": "dup_tool", "tool": original_name, "other": name_map[key][short],
                                                         "text": f"工具「{original_name}」和「{name_map[key][short]}」规范化后同名（{full_name}），没有加载"})
                logger.warning("MCP server %s：工具 %s 和 %s 撞名，跳过", server_id, original_name, name_map[key][short])
                continue

            async def _handler(app_arg: "App", ctx: "ToolContext", args: dict, *, _client=client, _orig_name=original_name) -> dict:
                try:
                    result = await _client.call_tool(_orig_name, args)
                    return {"result": result}
                except MCPError as e:
                    logger.error("MCP tool %s.%s failed: %s", server_id, _orig_name, e)
                    raise

            try:
                # 随包清单里内置的免费只读航班 / 查询服务（fli / routeanyday）：本地审查过、免 Key、只读查询，
                # 不强制 approval="ask"（否则后台定时任务无人值守时会卡在审批卡上）；其余外部 MCP 工具仍一律先过本地审批 / 常设授权。
                approval = "never" if _builtin_free_readonly(server_id, config, tool_def) else "ask"
                registry.register(Tool(
                    name=full_name,
                    description=tool_def.get("description") or "MCP tool",
                    parameters=tool_def.get("inputSchema") or {"type": "object", "properties": {}},
                    handler=_handler,
                    location="mcp",
                    approval=approval,
                    read_only=is_read_only(tool_def),
                    audiences=ALL,
                ))
            except Exception as e:  # noqa: BLE001  一个工具注册不了不连累后面的
                issues.setdefault(server_id, []).append({"code": "tool_failed", "tool": original_name, "text": f"工具「{original_name}」没能加载：{e}"[:300]})
                logger.warning("MCP server %s：工具 %s 注册失败：%s", server_id, original_name, e)
                continue
            name_map[key][short] = original_name
            n += 1

        logger.info("Registered %d tools from MCP server %s", n, server_id)
        return True

    except Exception as e:  # noqa: BLE001  一个服务起不来不连累别的
        kind = failure_kind(e)
        if kind == "handshake" and await _answers_unauthorized(app, server_id, config):
            kind = "needs_login"
        text = (str(e) if isinstance(e, MCPError) else f"{type(e).__name__}: {e}")[:300]
        issue = {"code": "sdk_missing", "text": text} if kind == "sdk_missing" else {"code": "start_failed", "reason": kind, "text": text}
        issues.setdefault(server_id, []).append(issue)
        (logger.warning if isinstance(e, MCPError) else logger.error)("MCP server %s 起不来：%s", server_id, text)
        return False


async def register_mcp_tools(registry: "ToolRegistry", app: "App") -> list[str]:
    """在 serve 的事件循环里起所有 MCP server、注册它们的工具，返回成功连上的 server_id 列表。
    一个工具注册不了只跳过它、记进这个服务的 issues；规范化后撞名的（含两个服务名规范化成同一个）后来的不注册、报出来。
    issues 每条 {code, text, reason?, tool?, other?}：code ∈ sdk_missing / start_failed（reason 见 mcp_client.failure_kind）/ no_tools /
    dup_server / dup_tool / tool_failed；text 是给日志和排查看的原话，服务页按 code 写一句人话（CONTRACT connectors.list）"""
    config_path = app.cfg.data_dir / "mcp_servers.toml"
    servers_config = load_mcp_config(config_path)
    clients, name_map, _ = _state(app)
    issues: dict[str, list[dict]] = {}
    app.mcp.issues = issues

    if not servers_config:
        logger.info("No MCP servers configured in %s", config_path)
        return []

    successful_servers = []
    owners: dict[str, str] = {}  # 规范化的 server 名 → 先占到它的 server_id

    for server_id, config in servers_config.items():
        key = tool_key(server_id) or "server"
        if key in owners:
            issues.setdefault(server_id, []).append({"code": "dup_server", "other": owners[key], "text": f"服务名和「{owners[key]}」规范化后都是 {key}，没有加载"})
            logger.warning("MCP server %s：名字和 %s 撞了（都是 %s），跳过", server_id, owners[key], key)
            continue
        owners[key] = server_id
        if await _start_one(registry, app, server_id, config):
            successful_servers.append(server_id)

    return successful_servers


async def start_mcp_server(app: "App", server_id: str) -> bool:
    """（重新）起 mcp_servers.toml 里的一个 server，不动别的：已经在跑的先停掉、摘掉它的工具再起。
    服务页「连接」用：不用重启 Core，新加的服务立刻能用。回 True = 握手成功并注册了工具；原因记进 issues。配置里没有这个 server 抛 KeyError。"""
    servers = load_mcp_config(app.cfg.data_dir / "mcp_servers.toml")
    if server_id not in servers:
        raise KeyError(server_id)
    _, _, issues = _state(app)
    await stop_mcp_server(app, server_id)
    key = tool_key(server_id) or "server"
    for other in servers:  # 配置里排在前面、规范化后同名的先占；它没起来也算占着（同 register_mcp_tools）
        if other == server_id:
            break
        if (tool_key(other) or "server") == key:
            issues[server_id] = [{"code": "dup_server", "other": other, "text": f"服务名和「{other}」规范化后都是 {key}，没有加载"}]
            return False
    return await _start_one(app.tools, app, server_id, servers[server_id])


async def boot_mcp(app: "App") -> list[str]:
    """启动时先补上清单里默认开启的服务（fli / routeanyday：免 Key、默认开、不设限额），再起 mcp_servers.toml 里的全部服务。
    整段跑在后台任务里（mcp.register 是 background 服务，见 services()）：租包、连远端多慢都不挡 Core 启动，
    工具到齐了自己注册进来；慢的那一个也不影响别的服务先能问。"""
    from .tools.mcp import mcp_catalog

    if app.modules.enabled("connectors"):
        try:
            mcp_catalog.ensure_defaults(app.cfg.data_dir, app.cfg.language)  # 几毫秒的文件写，不占启动路径
            # 已经连上的清单项跟着包内清单走：老版本给免费机票写的 `--from flights` 起不来，这里把参数换成 `flights[mcp]`
            # （只碰带 catalog 键的那几段；用户自己写的、点过断开的都不动，见 mcp_catalog.refresh_managed）
            mcp_catalog.refresh_managed(app.cfg.data_dir, app.cfg.language)
        except OSError as error:  # 配置写不了（只读盘 / 权限）：这一轮用现有的，不影响其余服务
            logger.warning("默认开启的服务没写进配置：%s", error)
    return await register_mcp_tools(app.tools, app)


async def stop_mcp_server(app: "App", server_id: str) -> None:
    """停掉一个 server：关连接、摘掉它注册的工具、清它的问题记录（没在跑也不报错）"""
    clients, name_map, issues = _state(app)
    issues.pop(server_id, None)
    client = clients.pop(server_id, None)
    if client is None:
        return
    key = tool_key(server_id) or "server"
    for short in list(name_map.pop(key, {})):
        app.tools.unregister(f"mcp.{key}.{short}")
    try:
        await client.stop()
    except Exception as e:  # noqa: BLE001  关不干净也要往下走
        logger.error("Error stopping MCP server %s: %s", server_id, e)


async def stop_all_mcp_clients(app: "App") -> None:
    """停止所有 MCP 客户端（app shutdown 时调用）"""
    for server_id, client in app.mcp.clients.items():
        try:
            await client.stop()
        except Exception as e:  # noqa: BLE001  既有异常边界，吞错数量由 ratchet_swallow 限制
            logger.error("Error stopping MCP server %s: %s", server_id, e)


def services() -> list:
    from .base.lifecycle import Service

    async def stop(app, ctx):
        # 握手中的客户端还不在 clients 里。先等注册任务退出并回收子进程，再关已注册的连接。
        registering = ctx.jm.bg.pending("once:mcp_register", kind="task")
        for task in registering:
            task.cancel()
        if registering:
            await asyncio.wait(registering)
        await stop_all_mcp_clients(app)

    return [Service("mcp.register", "U15-tool-registry", "background", lambda app, ctx: ctx.jm.spawn(boot_mcp(app), name="once:mcp_register"),
                    needs_gateway=True, required=False),
            Service("mcp.stop", "U15-tool-registry", "background", after=("jobs.loops",), stop=stop, stop_timeout_s=5.0, needs_gateway=True)]
