# 网关的连接层（从 gateway.py 拆出，X38b）：WS 取帧（ws_data）、Noise 传输（WsTransport / NoiseSender）、一条客户端连接（Conn：有界发送队列 + 单写者，M58）。
# 纯搬家，逻辑与原 gateway.py 逐字相同；协议版本常量 PROTO / MIN_CLIENT_PROTO 也放这里（gateway_edge 要读，gateway 再导出）。
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import deque
from typing import TYPE_CHECKING

from aiohttp import WSMsgType, web

from ..base import limits
from ..identity import trust
from ..jobs import bg
from ..base.rpc_base import conn_tag

if TYPE_CHECKING:
    from ..app import App  # noqa: F401
    from .gateway import Gateway
    from ..mesh.ws_liveness import Liveness

log = logging.getLogger("pam.entry.gateway")
# 客户端协议版本（proto/CONTRACT.md「协议版本」）：hello.proto / hello_ok.proto。破坏原帧或握手契约时 PROTO 加一；聊天读者还须在 hello.stream_modes 声明 v2（stream_v2.StreamRegistry.connect）。
# 不再支持的旧端把 MIN_CLIENT_PROTO 提上去，它们握手时收到 client_too_old、知道要升级 App。老端不带 proto 按 0 算
PROTO = 1
MIN_CLIENT_PROTO = 0  # 0 = 机制预留、当前不拒任何客户端（proto 不会小于 0）；抬高前要先确认线上老端占比


async def ws_data(ws: web.WebSocketResponse, live: "Liveness | None"):
    """只用数据和心跳帧记活，关闭和异常不能唤醒已摘下的连接。autoping=False 时自行回 PONG。"""
    while True:
        m = await ws.receive()
        if live is not None and m.type in (WSMsgType.TEXT, WSMsgType.BINARY, WSMsgType.PING, WSMsgType.PONG):
            live.rx()
        if m.type == WSMsgType.PING:
            try:
                await ws.pong(m.data)
            except (ConnectionError, RuntimeError):
                pass
        elif m.type != WSMsgType.PONG:
            return m


def _close_state_target(t):
    """能记录分层关闭原因的最内层传输（中继 _Virtual）；直连 WS / WsTransport 没有则 None。"""
    if hasattr(t, "note_close"):
        return t
    ch = getattr(t, "ch", None)
    if ch is not None and hasattr(ch, "note_close"):
        return ch
    inner = getattr(ch, "t", None) if ch is not None else getattr(t, "t", None)
    return inner if inner is not None and hasattr(inner, "note_close") else None


def note_close(t, source: str, *, code: int | None = None, detail: str | None = None) -> None:
    """登记首个关闭原因（NoiseSender → NoiseChannel → 中继 _Virtual；直连 WS 无操作）。不改远端关闭协议。"""
    target = _close_state_target(t)
    if target is not None:
        target.note_close(source, code=code, detail=detail)


class WsTransport:
    """aiohttp WS 当 Noise 链路：每条二进制消息一块密文；文本消息直接拒（Muse：Noise 连接上不收明文）。"""

    def __init__(self, ws: web.WebSocketResponse, live: "Liveness | None" = None):
        self.ws, self.live = ws, live

    @property
    def closed(self) -> bool:
        return self.ws.closed

    async def recv(self) -> bytes | None:
        m = await ws_data(self.ws, self.live)
        if m.type == WSMsgType.BINARY:
            return m.data
        return None

    async def send(self, b: bytes) -> None:
        await self.ws.send_bytes(b)

    async def close(self, code: int = 1000) -> None:
        await self.ws.close(code=code)


class NoiseSender:
    """会话循环看到的 ws：send_str / send_json / close / closed 都走 Noise 通道（和 aiohttp WebSocketResponse 同一组接口）。"""

    def __init__(self, ch):
        self.ch = ch

    @property
    def closed(self) -> bool:
        return self.ch.closed

    async def send_str(self, s: str) -> None:
        await self.ch.send_text(s)

    async def send_json(self, o: dict) -> None:
        await self.ch.send_text(json.dumps(o, ensure_ascii=False, default=str))

    async def close(self, code: int = 1000, *, source: str | None = None, detail: str | None = None) -> None:  # default-ok: source=None 仅表示不额外登记关闭原因（沿用既有 core_close 诊断），不覆盖首因、不改关闭码/幂等语义
        if source is not None:
            note_close(self, source, code=code, detail=detail)
        await self.ch.close(code)


class Conn:
    """一条客户端连接。发送走「有界队列 + 单写者」：send 只入队，一个专门的写协程按序写出（M58）。
    队列满：可丢的帧（send_lossy / offer(droppable=True)：临时事件、状态心跳，帧的可丢是调用方显式标的，不按内容猜）丢最旧的；
    不可丢的帧先挤掉队里最旧的可丢帧，没有可丢的就断开这条连接，端重连后按事件重放补上。一帧写出去超过 send_timeout_s 同样断开。
    满了：可丢的帧丢最旧的，不可丢的断开这条连接让端重连重放（limits.py）。"""

    def __init__(self, gw: "Gateway", ws: web.WebSocketResponse, who: dict):
        self.gw, self.ws, self.who = gw, ws, who
        self.platform = who.get("platform") or ""
        self.node_ids: set[str] = set()
        self.hello_pending = True
        self.stream_v2 = False  # hello 是否声明能读 v2；未声明的聊天读者握手即被拒
        self.public = False  # 从公网入口连进来的（只局域网模式下要断开）
        self.origin: "trust.Origin | None" = None  # 这条连接的来源（trust.conn_origin / origin_of）；接口处理函数问身份时一起带上
        self.last_seen = time.time()
        self.live: "Liveness | None" = None  # 存活判定（ws_liveness.py）；中继虚拟连接没有
        self.asleep = False  # 端没答心跳（被系统挂起，或机器太忙）、TCP 还在：不往上发命令，连接留着，醒了接着用
        self.noise = False  # 走的是 Noise 通道（/v1/noise、中继）还是明文 /v1/ws
        self.via = ""  # 进来的路：edge / cloudflare / lan（Noise 通道带 +noise）；只给日志用
        self.inflight: dict[int, tuple[str, float]] = {}  # 这条连接上已收到、还没回包的 req：序号 -> (方法名, 收到时刻)；它的条数就是在途数（conn_max_inflight 据此判），断线时拿它对账「收到了但没回」
        self._rpc_seq = 0
        self._q: deque[tuple[str, bool, float]] = deque()  # 文本、可丢、入队时刻
        self._wake = asyncio.Event()  # 队里有东西了
        self._room = asyncio.Event()  # 写出去了一帧（有空位了）
        self._idle = asyncio.Event()  # 队空且没有正在写的
        self._idle.set()
        self._writer: "asyncio.Task | None" = None
        self._dead = False  # 被我们断开（队列满 / 发送超时）
        self._closing = False  # close() 已开始：之后不再收新帧（先前入队的会写完），别的路径重复发错误帧

    def can_register_node(self, gw: "Gateway") -> bool:
        """已接收的注册请求可能晚于睡眠、关闭或会话清理才执行。"""
        return (self.gw is gw and self in gw.conns and not self.hello_pending and not self.asleep
                and not self._closing and not self._dead and not self.ws.closed
                and (self.live is None or self.live.reason is None))

    def cancel_rpc(self, rid: str | int) -> bool:
        """撤回本连接尚未交给写协程的响应。已开始写的帧不能截断。"""
        # Gateway._handle 的两种回包都有相同的 JSON 帧头。只比对完整 id，不解码大正文。
        prefix = '{"type": "res", "id": ' + json.dumps(rid, ensure_ascii=False) + ','
        for i, (text, _, _) in enumerate(self._q):
            if text.startswith(prefix):
                del self._q[i]
                self._room.set()
                return True
        return False

    # ---------- 发送 ----------
    async def send(self, frame: dict) -> None:
        self.offer(json.dumps(frame, ensure_ascii=False, default=str))

    async def send_text(self, text: str) -> None:
        """已经序列化好的帧（网关拼回包用）。"""
        self.offer(text)

    async def send_lossy(self, frame: dict) -> None:
        """不保证送达的帧（临时事件）：队满时先丢它；对端已断就丢，不当后台任务失败报。"""
        try:
            self.offer(json.dumps(frame, ensure_ascii=False, default=str), droppable=True)
        except (ConnectionError, RuntimeError):
            pass

    def offer(self, text: str, droppable: bool = False) -> None:
        """入队（同步，不等写出）。连接已关 / 已被断开：抛 ConnectionError。"""
        if self._dead or self._closing or self.ws.closed:
            raise ConnectionError("connection closed")
        lim = limits.limits()
        if len(self._q) >= lim.send_queue_max:
            tag = conn_tag(self)
            if droppable:
                limits.note("send_drop", f"ws 发送队列已满（{len(self._q)} 帧）：丢可丢帧 {tag}")
                if not self._evict_droppable():
                    return  # 队里没有更旧的可丢帧：丢这一帧自己
            elif not self._evict_droppable():
                limits.note("send_overflow", f"ws 发送队列已满（{len(self._q)} 帧）且全是不可丢的帧：断开这条连接，端重连后重放 {tag}")
                self._drop_conn("send queue full")
                raise ConnectionError("send queue full")
        self._q.append((text, droppable, time.monotonic()))
        self._idle.clear()
        self._wake.set()
        if self._writer is None or self._writer.done():
            self._writer = asyncio.ensure_future(self._write_loop())

    def _evict_droppable(self) -> bool:
        for i, (_, d, _) in enumerate(self._q):
            if d:
                del self._q[i]
                return True
        return False

    async def room(self, frac: float = 0.5) -> None:
        """给「一口气补推很多帧」的发送方（事件泵）用：队列超过 frac 满就等写出去一些再继续，别把队列灌满。连接已断开抛 ConnectionError。"""
        while len(self._q) >= max(1, int(limits.limits().send_queue_max * frac)) and not self._dead and not self.ws.closed:
            self._room.clear()
            try:
                await asyncio.wait_for(self._room.wait(), 1.0)
            except asyncio.TimeoutError:
                pass
        if self._dead:
            raise ConnectionError("connection dropped")

    async def flush(self, timeout: float = 2.0) -> None:
        """等队里已有的帧写出去（关连接前用）；到点没写完就算了。"""
        try:
            await asyncio.wait_for(self._idle.wait(), timeout)
        except asyncio.TimeoutError:
            pass

    async def close(self, code: int = 1000) -> None:
        self._closing = True
        await self.flush()
        await self.ws.close(code=code)

    async def stop(self) -> None:
        """会话结束：停写协程，队里没写完的帧作废。"""
        w, self._writer = self._writer, None
        self._q.clear()
        self._idle.set()
        self._room.set()
        if w is not None and not w.done():
            w.cancel()
            await asyncio.gather(w, return_exceptions=True)

    async def _write_loop(self) -> None:
        try:
            while not self._dead:
                if not self._q:
                    self._idle.set()
                    self._room.set()
                    self._wake.clear()
                    await self._wake.wait()
                    continue
                text, _, queued_at = self._q.popleft()
                self._room.set()
                await self._write(text, queued_at)
        except (ConnectionError, RuntimeError, OSError) as e:
            why = f"write failed: {e}" if str(e) else "write failed"
            self._drop_conn(why, kill=not self.ws.closed)  # 对端本来就关了的不再补一次「强行断开」
        except asyncio.CancelledError:
            raise
        except Exception:  # 写协程不能悄悄死掉：没人写了连接就成了黑洞
            log.exception("ws 写协程出错 %s", conn_tag(self))
            self._drop_conn("writer error")

    async def _write(self, text: str, queued_at: float) -> None:
        lim = limits.limits()
        if lim.send_timeout_s <= 0:
            return await self.ws.send_str(text)
        started = time.monotonic()
        try:
            async with asyncio.timeout(lim.send_timeout_s) as cm:
                await self.ws.send_str(text)
        except TimeoutError:
            if not cm.expired():
                raise
            elapsed = time.monotonic() - started
            rx_age = self.live.clock() - self.live.last_rx if self.live is not None else time.time() - self.last_seen
            # 网关帧以 type、事件名开头。只读帧头，避免超时路径反序列化大回包或记录正文。
            header = re.match(r'\s*\{\s*"type"\s*:\s*"([\w.-]+)"(?:\s*,\s*"event"\s*:\s*"([\w.-]+)")?', text[:256])
            kind = header[1] if header else "text"
            event = f" event={header[2]}" if header and header[2] else ""
            limits.note("send_timeout", f"ws 一帧 {lim.send_timeout_s:g} s 没写出去：断开这条连接 {conn_tag(self)} "
                        f"frame_kind={kind}{event} payload_bytes={len(text.encode('utf-8'))} "
                        f"queue_wait_ms={(started - queued_at) * 1000:.1f} write_elapsed_ms={elapsed * 1000:.1f} "
                        f"queue_depth={len(self._q)} last_rx_age_ms={max(0, rx_age) * 1000:.1f}")
            raise ConnectionError("send timeout") from None

    def _drop_conn(self, why: str, kill: bool = True) -> None:
        """断开这条连接（端会重连、按事件重放补上）：丢掉队里的帧，让收帧循环结束。"""
        if self._dead:
            return
        self._dead = True
        note_close(self.ws, "gateway_write_failure", code=1013, detail=why)
        self._q.clear()
        self._idle.set()
        self._room.set()
        self._wake.set()
        if not kill:
            return
        if self.live is not None:
            self.live.kill(asyncio.TimeoutError(why))  # 写不出去的连接不能指望优雅关闭
        else:
            bg.spawn(self._close_quiet(), name="gateway.close_quiet", quiet=True)

    async def _close_quiet(self) -> None:
        try:
            await asyncio.wait_for(self.ws.close(code=1013), 2.0)
        except Exception:  # noqa: BLE001
            pass
