# 大文件直连（传输连接，X41；从 gateway.py 拆出，X38b）：BulkConn 记一条传输连接，BulkMixin.bulk_session 是它的会话循环。
# 纯搬家，逻辑与原 gateway.py 逐字相同；BulkMixin 混进 Gateway，self 仍是网关（self.app / self.bulks）。
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import time
from typing import TYPE_CHECKING

from ..base import limits
from ..identity import trust
from ..identity.auth import AuthError
from .gateway_conn import NoiseSender, note_close

if TYPE_CHECKING:
    from ..mesh.ws_liveness import Liveness

log = logging.getLogger("pam.entry.gateway")


@dataclasses.dataclass(eq=False)
class BulkConn:
    """一条传输连接（Gateway.bulk_session）：只记关它所需要的几样。"""
    ws: "NoiseSender"
    public: bool
    node_id: str
    token_hash: str

    async def close(self, code: int, error: dict | None = None) -> None:
        try:
            if error:
                await self.ws.send_json({"type": "error", "error": error})
            await self.ws.close(code)
        except (ConnectionError, RuntimeError):
            pass


class BulkMixin:
    async def bulk_session(self, ws, hello: dict, frames, peer: str | None, public: bool, via: str, why=lambda: (None, None), *,
                           noise_pub: bytes | None = None, live: "Liveness | None" = None, origin: "trust.Origin | None" = None) -> None:
        """传输连接（hello.mode = "bulk"，X41）：没有 https 入口的端在聊天连接上取一张票（bulk.ticket），另开一条加密连接，只用来走大文件的隧道流。
        这条连接不进 self.conns（不影响在线状态、心跳判活、名册），不起 _pump（不推事件），收到 req 帧回错误并断开；没有流、没有帧满 bulk.idle_s 自动关。
        「只局域网」等准入照聊天连接一样查。断了只影响传输：端按续传会话重新取票、重连、从断点接着传。"""
        async def refuse(code: str, message: str, close: int) -> None:
            await ws.send_json({"type": "error", "error": {"code": code, "message": message}})
            note_close(ws, "core_close", code=close, detail=f"bulk refused: {code}")
            await ws.close(code=close)

        if not isinstance(ws, NoiseSender) or noise_pub is None:
            return await refuse("bad_request", "传输连接只能走加密通道", 4400)
        if origin is None:
            origin = trust.conn_origin(peer, public, via)
        else:
            origin = dataclasses.replace(origin, host=None, via=via, via_noise=origin.via_noise or via.endswith("+noise"))
        try:
            trust.admit(self.app, origin)
        except trust.Denied as e:  # 先准入后验票：不放行的连接不烧掉票据
            return await refuse(e.code, e.message, 4403)
        try:
            who, token_hash = trust.redeem_ticket(self.app, hello)
        except AuthError as e:
            log.info("bulk %s 票据被拒：%s", peer, e.code)
            return await refuse(e.code, str(e), 4401)
        cfg = limits.bulk()
        if len(self.bulks) >= cfg.conn_max:
            limits.note("bulk_conn_full", f"传输连接已有 {len(self.bulks)} 条，上限 {cfg.conn_max}")
            return await refuse("overloaded", "传输连接太多", 4429)
        from ..mesh.tunnel import Tunnel

        bulk = BulkConn(ws, public, who.get("node_id") or "", token_hash)
        self.bulks.add(bulk)
        tunnel = Tunnel(self, ws.ch, public, bulk=True)
        t_open = time.monotonic()
        last = time.monotonic()
        nid = who.get("node_id") or ""

        async def idle_watch() -> None:  # 开着流的不算空闲（流自己的空闲由 stream_idle_s 管）
            nonlocal last
            while True:
                await asyncio.sleep(min(1.0, max(0.05, limits.bulk().idle_s / 4)))
                if tunnel.streams:
                    last = time.monotonic()
                elif time.monotonic() - last >= limits.bulk().idle_s:
                    log.info("bulk 传输连接 %s node=%s 空闲 %.0fs，关闭", peer, nid, time.monotonic() - last)
                    note_close(ws, "core_close", code=4408, detail="bulk idle")
                    await ws.close(code=4408)
                    return

        watcher = asyncio.create_task(idle_watch())
        why_close = ""
        try:
            await ws.send_json({"type": "hello_ok", "mode": "bulk", "core_id": self.cfg.core_id, "idle_s": int(cfg.idle_s)})
            log.info("bulk 传输连接 %s node=%s via=%s", peer, nid, via)
            async for kind, data in frames:
                if kind == "stream":
                    last = time.monotonic()
                    await tunnel.feed(data)
                    continue
                if kind == "binary":
                    continue
                try:
                    frame = json.loads(data)
                except json.JSONDecodeError:
                    frame = None
                t = frame.get("type") if isinstance(frame, dict) else None
                if t == "ping":
                    await ws.send_json({"type": "pong"})
                    continue
                why_close = "传输连接不接受请求"
                await ws.send_json({"id": frame.get("id") if isinstance(frame, dict) else None, "type": "error" if t != "req" else "res", "ok": False,
                                    "error": {"code": "bad_request", "message": "传输连接只走大文件的隧道流，不接受请求"}})
                note_close(ws, "core_close", code=4400, detail="bulk request rejected")
                await ws.close(code=4400)
                return
        finally:
            watcher.cancel()
            self.bulks.discard(bulk)
            await tunnel.close()
            c, exc = why()
            log.info("bulk 传输连接断开 %s node=%s close_code=%s exc=%r 时长 %.0fs %s", peer, nid, c, exc, time.monotonic() - t_open, why_close)
