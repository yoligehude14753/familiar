# 连接器代调：exec 沙箱（Linux bwrap / macOS sandbox-exec）里不放凭据——命令是模型写的整行 /bin/sh -c，凭据挂进沙箱，同一行拼 cat 就能读到。
# 沙箱里的连接器命令只当薄客户端（内置的 connectors/<id>/bin/<id> 自带；自建的用 PATH 上的 pam-connector <id>[/<程序名>] <子命令> …），
# 经 127.0.0.1 回环把 {token, connector, argv} 交给 Core；Core 在沙箱外以 argv 方式（不经 shell）跑 Connectors.program 给的那份程序：
# 内置 = 包内种子；自建 = 用户在设置里确认过哈希的那份（对不上拒绝）。只交回 stdout / stderr，按密码原值再遮一遍。
# 子命令分读写：connector.yaml 的 read_commands（自建的以确认时记下的为准）和 status 直接跑；其余是写，按连接器卡走 sentinel.gate（connector.<id>.<子命令>）。
# token：procs.run 每次 exec 发一个（PAM_CONNECTOR_TOKEN），带着这次 exec 的 ToolContext，进程结束即作废；没有 ctx 的（CLI 等）写类一律拒。
# 协议：一行 JSON 请求，一行 JSON 回复 {exit_code, stdout, stderr?} 或 {error}。日志只记连接器 id 和子命令。
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..app import App
    from ..base.tool_api import ToolContext

MAX_ARGS = 32
MAX_ARG_LEN = 1000
MAX_REQ = 64_000
CALL_TIMEOUT_S = 90
TOKEN_TTL_S = 1800 + 900  # 后台 exec 最长 BG_MAX_S，再加一张审批卡的等待
MAX_CALLS = 64  # 一次 exec 最多代调这么多次
log = logging.getLogger("pam.connector_proxy")


class ConnectorProxy:
    def __init__(self, app: "App"):
        self.app = app
        self.tokens: dict[str, dict] = {}
        self._server: asyncio.AbstractServer | None = None
        self._loop = None
        self.addr = ""

    async def ensure(self) -> str:
        loop = asyncio.get_running_loop()
        if self._server is None or self._loop is not loop:
            self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0, limit=MAX_REQ)
            self._loop = loop
            self.addr = "127.0.0.1:%d" % self._server.sockets[0].getsockname()[1]
        return self.addr

    def close(self) -> None:
        if self._server is not None:
            try:
                self._server.close()
            except (RuntimeError, AttributeError):  # 事件循环已经关了（App.close 在 asyncio.run 之后）；Windows 的 Proactor 循环这时抛 AttributeError
                pass
            self._server = None
        self.tokens.clear()

    def mint(self, ctx: "ToolContext | None" = None) -> str:
        from ..base.turn_context import REMOTE

        t = time.monotonic()
        for k in [k for k, v in self.tokens.items() if v["exp"] < t]:
            del self.tokens[k]
        tok = secrets.token_urlsafe(32)
        self.tokens[tok] = {"exp": t + TOKEN_TTL_S, "calls": 0, "ctx": ctx, "remote": REMOTE.get()}
        return tok

    def revoke(self, tok: str | None) -> None:
        if tok:
            self.tokens.pop(tok, None)

    def _take(self, tok) -> dict | None:
        v = self.tokens.get(tok) if isinstance(tok, str) else None
        if not v or v["exp"] < time.monotonic() or v["calls"] >= MAX_CALLS:
            return None
        v["calls"] += 1
        return v

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            try:
                req = json.loads(await asyncio.wait_for(reader.readline(), 10))
            except (ValueError, asyncio.TimeoutError, asyncio.LimitOverrunError, ConnectionError):
                req = None
            resp = await self.handle(req) if isinstance(req, dict) else {"error": "请求格式不对"}
            writer.write(json.dumps(resp, ensure_ascii=False).encode() + b"\n")
            await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()

    async def handle(self, req: dict) -> dict:
        tok = req.get("token")
        info = self._take(tok)
        if not info:
            return {"error": "连接器代调凭证无效或已过期（只能在 exec 里用连接器命令）"}
        target, argv = req.get("connector"), req.get("argv")
        if not isinstance(target, str) or not target or not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            return {"error": "参数格式不对：pam-connector <连接器 id> <子命令> [参数…]"}
        if len(argv) > MAX_ARGS or any(len(a) > MAX_ARG_LEN or "\x00" in a for a in argv):
            return {"error": "参数太多或太长"}
        cn = self.app.connectors
        cid, _, bname = target.partition("/")
        c = cn.get(cid) if cid and "/" not in bname and ".." not in target else None
        if not c or not c["bins"]:
            return {"error": f"没有这个连接器或它没有命令行：{target[:60]}"}
        if off := cn.module_off(c):
            return {"error": f"「{off}」功能已关闭，用不了「{c['name']}」；需要的话请用户在 设置 › 关于 › 开发者选项 里打开"}
        if c["id"] in cn.disconnected_ids():
            return {"error": f"用户在设置里断开了「{c['name']}」服务，不要使用"}
        b = f"{cn.DIR}/{c['dir']}/bin/{bname}" if bname else c["bins"][0]
        if b not in c["bins"]:
            return {"error": f"「{c['name']}」没有这个程序：{bname[:60]}"}
        p, reads, err = cn.program(c, b)
        if not p:
            return {"error": err}
        sub = argv[0]
        if sub != "status" and sub not in reads:
            why = await self._gate(info, tok, c, argv)
            if why:
                return {"error": why}
        log.info("connector proxy: %s %s", c["id"], sub[:40])
        r = await cn.run_program(c, p, argv, CALL_TIMEOUT_S)
        if r["exit_code"] is None:
            return {"exit_code": 4, "stdout": json.dumps({"status": "unreachable", "error": r.get("stderr", "")}, ensure_ascii=False) + "\n"}
        return r

    async def _gate(self, info: dict, tok: str, c: dict, argv: list[str]) -> str:
        """写类子命令：按连接器卡送审（可放权到这个连接器）。同意回空串，否则回原因。"""
        ctx = info["ctx"]
        if ctx is None:
            return f"「{argv[0][:40]}」不是只读命令，要用户在审批卡上确认；这里没有可以弹卡的会话"
        from ..base.turn_context import REMOTE
        from ..base.tool_api import Tool

        async def _noop(app, ctx, a):  # pragma: no cover
            return None

        name = f"connector.{c['id']}.{argv[0]}"
        tool = Tool(name, name, {"type": "object"}, _noop, approval="ask")
        from dataclasses import replace
        from ..store.db import new_id
        ctx = replace(ctx, turn={"approval_invocation_id": new_id("connector-action"),
                                 "approval_execution": {"tool": name, "args": {"args": argv[1:]}}})
        reset = REMOTE.set(info["remote"])
        try:
            g = await self.app.sentinel.gate_for_turn(tool, {"args": argv[1:]}, ctx, spoke_ok=False, card_extra={"recipient_display": c["name"]})
        finally:
            REMOTE.reset(reset)
        if not g.allowed:
            return f"没有运行「{c['name']}」的 {argv[0][:40]}：{g.refusal('它')}（{g.decision}）"
        if tok not in self.tokens:
            return "发起这次调用的 exec 已经结束，没有运行"
        return ""
