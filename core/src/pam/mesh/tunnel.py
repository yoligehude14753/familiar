# Noise 通道里的 HTTP（照 Muse ServiceFrame 的意思，proto/CONTRACT.md「Noise 里的 HTTP」）：附件、产物、安装包、浏览器截图等
# 原来走 HTTPS 的请求，客户端改成在 Noise 通道里开一条流，Core 这边转给本机网关（127.0.0.1），回应按块送回。
# 流帧（明文，走 NoiseChannel.send_stream）：4 字节 stream_id（大端，客户端奇数递增）+ 1 字节类型 + 负载：
#   1 REQ  JSON {method, path, headers:[[k,v]], body: bool}   2 BODY 请求体一块   3 END 请求体结束
#   4 RES  JSON {status, headers:[[k,v]], length}             5 DATA 回应体一块   6 FIN 回应结束
#          length = 回应体字节数（本机网关回了 Content-Length 才有，否则 null；Range 回应是这一段的长度），端据此显示进度；头里不再转 content-length
#   7 RESET JSON {code, message}（任一方取消 / 出错）
#   8 ACK  4 字节大端：客户端已收下的回应体字节数。REQ 带 flow:true 时，Core 每条流最多领先 WINDOW 字节未确认就停下等 ACK——
#          慢链路上（晚高峰 edge1 100 KB/s 级）不让几 MB 数据堵在路上，Core 的 WS 心跳也不会被挤到 10 s 外而误判断线
# WS 流（REQ 带 ws:true、protocols:[…]，只限 WS_PATHS）：Core 去连本机网关的 WebSocket，成功回 RES status 101（握手被拒回对方的状态码再 FIN）；
#   之后 BODY（端→Core）/ DATA（Core→端）的负载 = 1 字节标志（0x01 文本 / 0x02 二进制，0x80 = 这条消息的最后一块）+ 消息的一块；
#   端发 END = 关闭，Core 发 FIN = 对面关了。给只连着中继的端看云电脑实时画面（中继只转 Noise WS）。
# 空闲超时（M58）：一条流 stream_idle_s（policies/gateway.toml，默认 5 分钟）没有任何数据（请求体、回应体、ACK 都算）就 RESET 这一条流，不动整条连接；
# 传输连接（X41）：hello.mode = "bulk" 的第二条加密连接上也是这套流帧，窗口 / 并发流数 / 请求体缓冲取 policies/gateway.toml 的 [bulk]（Tunnel(bulk=True)），其余一样。
# 用法：t = Tunnel(gw, ch, conn.public)；收到 ("stream", body) 就 await t.feed(body)；连接结束 t.close()
from __future__ import annotations

import asyncio
import json
import logging
import struct
import time
from typing import TYPE_CHECKING

import aiohttp

from ..base import limits
from ..identity.noise import CHUNK

if TYPE_CHECKING:
    from ..entry.gateway import Gateway
    from ..identity.noise import NoiseChannel

log = logging.getLogger("pam.tunnel")
REQ, BODY, END, RES, DATA, FIN, RESET, ACK = 1, 2, 3, 4, 5, 6, 7, 8
WINDOW = 1024 * 1024
MAX_STREAMS = 32
MAX_REQ_BUF = 32 * 1024 * 1024  # 端发得比 Core 转得快时最多攒 32 MB，再多就 RESET
DATA_MAX = CHUNK - 5
METHODS = {"GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS"}
# 隧道里只转这些（实时通道本身、登录）
DENY = ("/v1/ws", "/v1/noise", "/v1/auth/", "/v1/browser/websockify", "/v1/browser/screencast", "/v1/health", "/v1/local/")
# WS 流只转这些：云电脑画面（websockify；本机核 CDP 画面流 screencast）和查看页自己的 RPC 连接（/v1/ws，照样要 hello 带令牌）
WS_PATHS = ("/v1/browser/websockify", "/v1/browser/screencast", "/v1/ws")
WS_TEXT, WS_BINARY, WS_FIN = 0x01, 0x02, 0x80


def route_of(path: str) -> str:
    """请求路径在本机网关眼里的样子：去掉 query、百分号解码、折叠 . 和 ..（和后面 aiohttp 发请求时的规整一致）。
    排除名单（DENY / WS_PATHS）必须按它判：按原样字符串判的话，/v1/x/../auth/login、/v1/%61uth/login 能绕过去，
    登录请求就以本机回环身份进网关（限流并进同一个桶）。解析不了回空串 = 不转。"""
    from yarl import URL

    try:
        return URL("http://127.0.0.1" + path).path
    except ValueError:
        return ""


HOP = {"connection", "keep-alive", "transfer-encoding", "upgrade", "te", "trailer", "proxy-authorization", "proxy-authenticate", "host"}
SIZED = {"content-length"}  # 长度由 aiohttp 按请求体 / 回应帧的 length 字段重算，不原样转


class _Stream:
    def __init__(self):
        self.body: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.buffered = 0
        self.task: asyncio.Task | None = None
        self.flow = False
        self.sent = self.acked_n = 0  # 流控：已发 / 已确认的回应体字节（flow:true 时才用）
        self.acked = asyncio.Event()
        self.last = time.monotonic()  # 最近一次有数据的时刻（空闲超时据此判）


class Tunnel:
    def __init__(self, gw: "Gateway", ch: "NoiseChannel", public: bool, *, bulk: bool = False):
        self.gw, self.ch = gw, ch
        b = limits.bulk() if bulk else None
        self.window = b.window if b else WINDOW  # 每条流领先未确认的回应体字节
        self.max_streams = b.max_streams if b else MAX_STREAMS
        self.max_req_buf = b.req_buf if b else MAX_REQ_BUF
        self._idle_task: asyncio.Task | None = None
        cfg = gw.app.cfg
        # 按这条 Noise 连接进来的路选本机端口：公网来的转 internet_port（照样不免登录、只局域网时拒绝），局域网来的转网关端口
        port = cfg.internet_port if public and cfg.internet_url else cfg.gw_port
        self.base = f"http://127.0.0.1:{port}"
        self.streams: dict[int, _Stream] = {}
        self.http: aiohttp.ClientSession | None = None

    async def _send(self, sid: int, kind: int, payload: bytes = b"") -> None:
        await self.ch.send_stream(struct.pack(">IB", sid, kind) + payload)

    async def _idle_watch(self) -> None:
        """每隔一小会儿看一遍各条流：空闲超过 stream_idle_s 的 RESET 掉（只这一条）。stream_idle_s = 0 不查。"""
        while True:
            idle = limits.limits().stream_idle_s
            await asyncio.sleep(min(30.0, max(0.05, idle / 4)) if idle > 0 else 30.0)
            lim = limits.limits()
            if lim.stream_idle_s <= 0:
                continue
            now = time.monotonic()
            for sid, s in list(self.streams.items()):
                if now - s.last < lim.stream_idle_s:
                    continue
                limits.note("stream_idle", f"隧道流 {sid} 已 {now - s.last:.0f} s 没有数据：RESET 这一条")
                await self._reset(sid, "idle_timeout", "流空闲太久")

    async def _credit(self, s: _Stream, n: int) -> None:
        while s.flow and s.sent - s.acked_n + n > self.window:
            s.acked.clear()
            await asyncio.wait_for(s.acked.wait(), 120)  # 2 分钟没 ACK：端卡死了
        s.sent += n
        s.last = time.monotonic()

    async def _reset(self, sid: int, code: str, msg: str = "") -> None:
        s = self.streams.pop(sid, None)
        if s and s.task and not s.task.done():
            s.task.cancel()
        try:
            await self._send(sid, RESET, json.dumps({"code": code, "message": msg}).encode())
        except Exception:  # noqa: BLE001  连接已断
            pass

    async def feed(self, frame: bytes) -> None:
        if len(frame) < 5:
            return
        sid, kind = struct.unpack(">IB", frame[:5])
        body = frame[5:]
        if kind == REQ:
            if sid in self.streams or sid % 2 == 0:
                return await self._reset(sid, "protocol_error", "stream_id 重复或不是奇数")
            if len(self.streams) >= self.max_streams:
                return await self._reset(sid, "refused_stream", "同时太多请求")
            try:
                head = json.loads(body)
            except json.JSONDecodeError:
                return await self._reset(sid, "protocol_error", "REQ 不是 JSON")
            s = _Stream()
            self.streams[sid] = s
            if self._idle_task is None:
                self._idle_task = asyncio.ensure_future(self._idle_watch())
            if not head.get("body") and not head.get("ws"):  # WS 流的 BODY 是端发的消息，一直开着到 END
                s.body.put_nowait(None)
            s.task = asyncio.ensure_future(self._run(sid, s, head))
        elif kind in (BODY, END):
            s = self.streams.get(sid)
            if s is None:
                return
            s.last = time.monotonic()
            if kind == END:
                s.body.put_nowait(None)
                return
            s.buffered += len(body)
            if s.buffered > self.max_req_buf:
                return await self._reset(sid, "flow_control", "请求体积压太多")
            s.body.put_nowait(body)
        elif kind == ACK:
            s = self.streams.get(sid)
            if s is not None and len(body) >= 4:
                n = struct.unpack(">I", body[:4])[0]
                s.acked_n += n
                s.last = time.monotonic()
                s.acked.set()
        elif kind == RESET:
            s = self.streams.pop(sid, None)
            if s and s.task:
                s.task.cancel()

    async def _body(self, s: _Stream):
        while (b := await s.body.get()) is not None:
            s.buffered -= len(b)
            yield b

    async def _run(self, sid: int, s: _Stream, head: dict) -> None:
        method, path = str(head.get("method") or "GET").upper(), str(head.get("path") or "")
        if head.get("ws"):
            return await self._run_ws(sid, s, head, method, path)
        route = route_of(path)
        if method not in METHODS or not path.startswith("/v1/") or not route.startswith("/v1/") or route.startswith(DENY) or path.startswith(DENY) or "\r" in path or "\n" in path:
            return await self._reset(sid, "refused_stream", "这个地址不走隧道")
        hdrs = [(str(k), str(v)) for k, v in head.get("headers") or [] if str(k).lower() not in HOP | SIZED | {"x-pam-via"}]
        # 客户端自带的 X-Pam-* 头一律剥掉（只有 Core 自己能加）；X-Pam-Via 只供日志，不作鉴权依据
        hdrs = [(k, v) for k, v in hdrs if not k.lower().startswith("x-pam-")]
        hdrs.append(("X-Pam-Via", "noise"))  # 本机网关日志里看得出这条是经 Noise 隧道来的
        if self.http is None:
            self.http = aiohttp.ClientSession(auto_decompress=False, timeout=aiohttp.ClientTimeout(total=None, sock_read=600))
        try:
            async with self.http.request(method, self.base + path, headers=hdrs, allow_redirects=False,
                                         data=self._body(s) if head.get("body") else None) as r:
                out = [[k, v] for k, v in r.headers.items() if k.lower() not in HOP | SIZED]
                await self._send(sid, RES, json.dumps({"status": r.status, "headers": out, "length": r.content_length}).encode())
                n = 0
                s.flow = bool(head.get("flow"))
                async for chunk in r.content.iter_chunked(DATA_MAX):
                    await self._credit(s, len(chunk))  # 2 分钟没 ACK：端卡死了，RESET
                    await self._send(sid, DATA, chunk)
                    n += len(chunk)
                await self._send(sid, FIN)
                log.info("隧道 %s %s -> %s %d B", method, path.split("?")[0], r.status, n)  # 不记 query（可能带令牌）
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            log.info("隧道 %s %s：端 2 分钟没确认，取消", method, path.split("?")[0])
            return await self._reset(sid, "flow_control", "没有 ACK")
        except Exception as e:  # noqa: BLE001
            log.info("隧道 %s %s 失败：%r", method, path.split("?")[0], e)
            return await self._reset(sid, "internal_error", type(e).__name__)
        finally:
            self.streams.pop(sid, None)

    async def _run_ws(self, sid: int, s: _Stream, head: dict, method: str, path: str) -> None:
        if method != "GET" or route_of(path) not in WS_PATHS or "\r" in path or "\n" in path:
            return await self._reset(sid, "refused_stream", "这个地址不走隧道")
        protos = [str(p) for p in head.get("protocols") or []][:4]
        hdrs = [(str(k), str(v)) for k, v in head.get("headers") or []
                if str(k).lower() not in HOP | SIZED | {"x-pam-via"} and not str(k).lower().startswith("sec-websocket")]
        hdrs.append(("X-Pam-Via", "noise"))
        if self.http is None:
            self.http = aiohttp.ClientSession(auto_decompress=False, timeout=aiohttp.ClientTimeout(total=None, sock_read=600))
        s.flow = bool(head.get("flow"))
        up, closed = None, False
        try:
            try:
                up = await self.http.ws_connect(self.base.replace("http", "ws", 1) + path, protocols=protos, headers=hdrs,
                                                max_msg_size=16 * 1024 * 1024, timeout=aiohttp.ClientWSTimeout(ws_receive=None, ws_close=10))
            except aiohttp.WSServerHandshakeError as e:  # 网关拒了（401 / 404 / 409 没有画面）：原样告诉端
                await self._send(sid, RES, json.dumps({"status": e.status, "headers": []}).encode())
                await self._send(sid, FIN)
                closed = True
                return
            out = [["Sec-WebSocket-Protocol", up.protocol]] if up.protocol else []
            await self._send(sid, RES, json.dumps({"status": 101, "headers": out}).encode())
            n = DATA_MAX - 1

            async def down() -> None:  # 网关 → 端：一条消息拆成若干 DATA
                async for msg in up:
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        kind, data = WS_TEXT, msg.data.encode()
                    elif msg.type == aiohttp.WSMsgType.BINARY:
                        kind, data = WS_BINARY, msg.data
                    else:
                        return
                    for i in range(0, max(len(data), 1), n):
                        part = data[i:i + n]
                        await self._credit(s, len(part) + 1)
                        await self._send(sid, DATA, bytes([kind | (WS_FIN if i + n >= len(data) else 0)]) + part)

            async def upward() -> None:  # 端 → 网关：BODY 拼回整条消息再发；END 就结束
                buf = bytearray()
                async for b in self._body(s):
                    if not b:
                        continue
                    buf += b[1:]
                    if len(buf) > self.max_req_buf:
                        raise ValueError("WS 消息太大")
                    if b[0] & WS_FIN:
                        if b[0] & 0x0F == WS_TEXT:
                            await up.send_str(buf.decode("utf-8", "replace"))
                        else:
                            await up.send_bytes(bytes(buf))
                        buf = bytearray()

            tasks = [asyncio.ensure_future(down()), asyncio.ensure_future(upward())]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for t in tasks:
                    t.cancel()
            for t in done:
                if not t.cancelled() and t.exception():
                    raise t.exception()
            await self._send(sid, FIN)
            closed = True
            log.info("隧道 WS %s 结束", path.split("?")[0])
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            await self._reset(sid, "flow_control", "没有 ACK")
            closed = True
        except Exception as e:  # noqa: BLE001
            log.info("隧道 WS %s 失败：%r", path.split("?")[0], e)
            if not closed:
                await self._reset(sid, "internal_error", type(e).__name__)
        finally:
            self.streams.pop(sid, None)
            if up is not None:
                await up.close()

    async def close(self) -> None:
        if self._idle_task is not None:
            self._idle_task.cancel()
            self._idle_task = None
        for s in self.streams.values():
            if s.task:
                s.task.cancel()
        self.streams.clear()
        if self.http:
            await self.http.close()
