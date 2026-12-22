# Core 主动连出到中继（relay/worker.js）：一条长连接上复用多条客户端虚拟连接，每条都交给 Gateway.noise_session 握手。
# 中继只转发 Noise 密文；这里收到 OPEN 就开一条虚拟链路，DATA 进它的队列，CLOSE 关掉。断了立刻重连，再不行 1→30 s 退避。
# 用法：serve() 里经 self_relay.attach 起 RelayLink(gw).start(app.job_manager, stop)（拍式循环，登记名 relay_link）；Config.relay_active 才启用（配了 relay_url + relay_token_file 且没有 https 公网入口）。
# 出口：[gateway] relay_proxy 空 = 跟 [llm] egress_proxy 走（ops/egress_tunnel.sh 的境外出口机），连不上就回退直连；"direct" = 直连；或代理 URL。
from __future__ import annotations

import asyncio
import json
import logging
import random
import socket
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

import aiohttp

from ..base import limits
from ..guard.egress import redact
from ..jobs import bg

if TYPE_CHECKING:
    from ..entry.gateway import Gateway

log = logging.getLogger("pam.relay")
OPEN, DATA, CLOSE = 1, 2, 3
_KIND_NAMES = {OPEN: "OPEN", DATA: "DATA", CLOSE: "CLOSE"}
_NO_CLOSE_NOTIFY = frozenset({"worker_close", "host_down"})
SLOW_SEND_S = 1.0  # 共用发送锁等待或 ws 写出超过这么久记一行分层诊断
# 保活：每 PING_S 秒发 "ping"，DEAD_S 秒什么都没收到判死。11-06 同时从 heyi / 本机 / edge1 各挂一条测试长连接 60 分钟（ops/probe_relay_keepalive.py）：
# edge1（境外）0 次掉线、pong p99 100 ms；heyi 3 次、本机 2 次「45 s 没回音」，pong p99 8.2 s / 2.9 s——中继和 DO 没问题，是国内到 CF 的线路整条卡住。
# 卡住的线大多不会自己恢复，早判死早换新连接（新连接 p50 3.7 s 连上）。
# 11-26 实测把 25 s 定得太紧：判死后 4 秒就能重连成功（线路没坏），两次误判相隔十几分钟，
# 属于「20 秒级卡顿被 25 秒阈值误杀」——那一轮里所有设备都连不上（中继回 503 host offline）。
# 45 s = 四次 ping 的观察窗 + pong 最慢 9 s 的余量；真卡死的线一样会在 45 s 收口，只多等一轮。
PING_S, DEAD_S = 10, 45
TICK_S = 0.25  # 保活的检查节拍
STALL_GRACE_S = 1.0  # 检查节拍自己晚了这么久 = Core 的事件循环刚被卡住过（磁盘 / 库 / 驱动层的一次写），这段时间收到的 pong 还躺在队列里没读：先让读循环跑一轮，别拿卡住前的 last_rx 判死
CLOSE_S = 2  # 判死后关旧连接最多等这么久：卡住的线收不到对方的关闭帧，aiohttp 默认等 10 s，再加 1 s 退避，11-06 每次掉线白等 12–20 s
# 连中继的单次上限（TCP+TLS+升级）：国内到 Cloudflare 免费版约一半连接要 3–17 s 或卡住（11-05 实测，ops/probe_ws_phases.py）；
# 不限时 aiohttp 默认等 300 s，一次卡住的 TLS 让中继掉线 13–46 s（11-05 heyi 日志）。超时就立刻换新连接重试，不进指数退避
CONNECT_S = 12
FALLBACK_AFTER = 2  # 同一条出口连续连不上几次换下一条（出口代理 → 直连）；换过去的那条断了再回到首选
# 「发出去的字节一直没被 ACK 就让内核报错断连」，比应用层 DEAD_S 先一步发现线卡死（ping 发不出去时 DEAD_S 才管用）。各系统的等价选项都不在 Python 的 socket 模块里，常量按系统头文件写死：
#   Linux   TCP_USER_TIMEOUT = 18，毫秒（glibc）
#   Windows TCP_MAXRT = 5（Vista+，ws2ipdef.h），秒，限制重传累计时长；注意 Windows 上 18 号选项不是 TCP_USER_TIMEOUT，设了也不生效，不能照搬
#   macOS   TCP_RXT_CONNDROPTIME = 0x80（<netinet/tcp.h>），秒，重传这么久仍无 ACK 就断
# Windows / macOS 的保活探测（SIO_KEEPALIVE_VALS / TCP_KEEPALIVE）只管空闲连接、与应用层 ping 重复，不设。设失败只记日志
TCP_USER_TIMEOUT, TCP_USER_TIMEOUT_MS = 18, 10_000
TCP_MAXRT, TCP_MAXRT_S = 5, 10
TCP_RXT_CONNDROPTIME, TCP_RXT_CONNDROPTIME_S = 0x80, 10


def jittered(delay: float, spread: float = 0.25, rnd=random.random) -> float:
    """重连等待在 [delay × (1 − spread), delay] 里随机取，不超过原定值。中继 / Cloudflare 出一次问题，所有 Core 和手机按同一个节拍（1、2、4 … 30 s）重连，
    恢复的那一刻一起冲上去；错开后摊开。0 不抖（第一次立即重连）。"""
    return delay if delay <= 0 else delay * (1.0 - spread * min(max(rnd(), 0.0), 1.0))


def ws_socket(ws) -> socket.socket | None:
    """aiohttp ClientWebSocketResponse 底层的 socket；版本差异（_response.connection / _conn / _writer.transport）逐个兜底，拿不到返回 None。"""
    for get in (
        lambda: ws._response.connection.transport,
        lambda: ws._conn.transport,
        lambda: ws._writer.transport,
    ):
        try:
            tr = get()
        except (AttributeError, TypeError):
            continue
        if tr is None:
            continue
        sock = tr.get_extra_info("socket")
        if sock is not None:
            return sock
    return None


def sock_opts(platform: str) -> list[tuple[int, int, int, str]]:
    """按平台列出要给中继长连接设的「无 ACK 就断」选项：(level, optname, value, 日志描述)。没有等价选项的平台返回空。"""
    if platform.startswith("linux"):
        return [(socket.IPPROTO_TCP, TCP_USER_TIMEOUT, TCP_USER_TIMEOUT_MS, "TCP_USER_TIMEOUT %d ms" % TCP_USER_TIMEOUT_MS)]
    if platform == "win32":
        return [(socket.IPPROTO_TCP, TCP_MAXRT, TCP_MAXRT_S, "TCP_MAXRT %d s" % TCP_MAXRT_S)]
    if platform == "darwin":
        return [(socket.IPPROTO_TCP, TCP_RXT_CONNDROPTIME, TCP_RXT_CONNDROPTIME_S, "TCP_RXT_CONNDROPTIME %d s" % TCP_RXT_CONNDROPTIME_S)]
    return []


def tune_socket(ws, platform: str = sys.platform) -> list[str]:
    """连上后给中继长连接设「无 ACK 就断」内核选项；返回实际设上的选项描述（空列表 = 没设上，可直接当布尔用）。任何异常只记日志不影响连接。"""
    opts = sock_opts(platform)
    if not opts:
        return []
    try:
        sock = ws_socket(ws)
        if sock is None:
            log.info("中继连接拿不到底层 socket，%s 未设", opts[0][3].split()[0])
            return []
        done = []
        for level, name, value, desc in opts:
            sock.setsockopt(level, name, value)
            done.append(desc)
        return done
    except Exception as e:  # noqa: BLE001  OSError / 假 transport 等，都不能让连接失败
        log.info("中继连接设 %s 失败：%r", opts[0][3].split()[0], e)
        return []



def relay_routes(cfg) -> list[str | None]:
    """Core 主动连出的长连接（这里的中继、compute_share 的共享算力中继）走哪些出口，按优先级：代理 URL（None = 直连）。
    [gateway] relay_proxy："direct" = 只直连；代理 URL = 先走它；空 = 先走 [llm] egress_proxy；配了代理都回退直连。"""
    text = lambda k: v.strip() if isinstance(v := getattr(cfg, k, ""), str) else ""  # noqa: E731
    mode = text("relay_proxy")
    if mode == "direct":
        return [None]
    proxy = mode or text("egress_proxy")
    return [proxy, None] if proxy else [None]


def relay_connector(proxy: str | None) -> aiohttp.TCPConnector:
    # Happy Eyeballs：优先 IPv4（heyi 等无 v6 出口机器快速成功），失败时快速回退 IPv6（4G 纯 v6 环境也能通）
    if proxy is None:
        return aiohttp.TCPConnector(family=0, happy_eyeballs_delay=0.25)
    from aiohttp_socks import ProxyConnector

    rdns = proxy.startswith("socks5h://")  # python-socks 不认 socks5h：换成 socks5 + 远端解析
    return ProxyConnector.from_url("socks5://" + proxy[len("socks5h://"):] if rdns else proxy, rdns=True if rdns else None)


def parse_close_payload(body: bytes) -> tuple[int | None, str | None]:
    """Worker CLOSE 负载：合法两字节按大端解析；缺失或畸形返回 (None, 诊断细节)，不伪造关闭码。"""
    if len(body) == 2:
        return int.from_bytes(body, "big"), None
    if not body:
        return None, "missing CLOSE payload"
    return None, "malformed CLOSE payload (%d bytes: %s)" % (len(body), body[:8].hex())


class _Virtual:
    """一条经中继的客户端连接，实现 noise.Transport。bulk = 传输连接（X41，中继 OPEN 负载里的 kind=bulk）：入站队列上限和聊天连接分开（policies/gateway.toml [relay]）。"""

    def __init__(self, link: "RelayLink", cid: bytes, bulk: bool = False):
        self.link, self.cid, self.bulk = link, cid, bulk
        self.q: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=limits.relay_queue(bulk))
        self.closed = False
        self.close_source: str | None = None  # 首个确定的关闭原因；后续清理不覆盖
        self.close_code: int | None = None  # 本地意图或 Worker CLOSE 观察到的码；无证据时 None
        self.close_detail: str | None = None
        self.closed_at: float | None = None
        self.opened_at = time.time()
        self._notify_close = False  # 首个原因是否需要向 Worker 发一次 CLOSE
        self._close_sent = False

    def _record_close(self, source: str, code: int | None, detail: str | None) -> bool:
        """只记首个原因；未终止前允许补全缺失的本地关闭码/细节（如先登记 noise_error，再 close(4400)）。"""
        if self.close_source is None:
            self.close_source = source
            self.close_code = code
            self.close_detail = detail
            self._notify_close = source not in _NO_CLOSE_NOTIFY
            return True
        if not self.closed:
            if self.close_code is None and code is not None:
                self.close_code = code
            if self.close_detail is None and detail is not None:
                self.close_detail = detail
        return False

    def note_close(self, source: str, *, code: int | None = None, detail: str | None = None) -> bool:
        """由上层在调用 close() 之前登记原因（如 Gateway 写失败、Noise 握手/解密错误）；不终止链路。"""
        if self.close_source is not None:
            return False
        return self._record_close(source, code, detail)

    def _drain_and_wake(self) -> None:
        """清空积压并放一个结束标记唤醒 recv()；队列满时 put_nowait(None) 不再抛 QueueFull。"""
        while True:
            try:
                self.q.get_nowait()
            except asyncio.QueueEmpty:
                break
        self.q.put_nowait(None)

    def terminate(self, source: str = "cleanup", code: int | None = None, detail: str | None = None, *,
                  notify: bool | None = None) -> bool:
        """统一本地终止入口（同步、幂等）：保存首个原因 → 出 conns（只删当前 cid 的这个对象）→ 清队列并唤醒 recv。
        远端 CLOSE 由 close() 在本地终止之后补发；返回本次是否首次终止。"""
        self._record_close(source, code, detail)
        if source in _NO_CLOSE_NOTIFY:
            self._notify_close = False
        if notify is not None:
            self._notify_close = notify
        if self.closed:
            return False
        self.closed = True
        self.closed_at = time.time()
        if self.link.conns.get(self.cid) is self:
            del self.link.conns[self.cid]
        self._drain_and_wake()
        log.info("中继虚连接结束 cid=%s kind=%s source=%s close_code=%s detail=%s age=%.1fs",
                 self.cid.hex(), "bulk" if self.bulk else "chat", self.close_source, self.close_code, self.close_detail,
                 max(0.0, time.time() - self.opened_at))
        return True

    def abort(self) -> None:
        """兼容旧调用：只做本地终止，不补发远端 CLOSE；新代码用 terminate/close 传明确来源。"""
        self.terminate("cleanup", detail="abort", notify=False)

    async def recv(self) -> bytes | None:
        if self.closed:
            return None
        item = await self.q.get()
        return None if self.closed else item

    async def send(self, b: bytes) -> None:
        if self.closed:
            raise ConnectionError("closed")
        await self.link.send(DATA, self.cid, b, alive=lambda: not self.closed)

    @property
    def close_reason(self) -> str | None:
        """给日志/上层 why 的分层诊断：来源 + 细节（没有原因时 None）。"""
        if self.close_source is None:
            return None
        return f"{self.close_source}: {self.close_detail}" if self.close_detail else self.close_source

    def why(self) -> tuple[int | None, str | None]:
        """Gateway.noise_session 的 why() 二元组：首个关闭码 + 分层诊断。"""
        return self.close_code, self.close_reason

    def _claim_close_notify(self, code: int) -> tuple[object | None, int] | None:
        """领取唯一一次 CLOSE 通知资格：首个原因需要且尚未领取时返回 (领取时的 host ws, 关闭码)，否则 None。"""
        if not self._notify_close or self._close_sent:
            return None
        self._close_sent = True
        notify_code = self.close_code if self.close_code is not None else code
        return self.link.ws, notify_code

    async def _send_close_notify(self, ws: object | None, code: int) -> None:
        """写出已领取的 CLOSE：绑定领取时的 host 和 cid 归属，最长等 CLOSE_S（锁等待 + 写出总时间）。"""
        link = self.link
        if ws is None or link.ws is not ws or getattr(ws, "closed", False) or self.cid in link.conns:
            return
        payload = int(code).to_bytes(2, "big")
        try:
            await asyncio.wait_for(
                link.send(CLOSE, self.cid, payload, alive=lambda: link.ws is ws and self.cid not in link.conns),
                CLOSE_S,
            )
        except (asyncio.TimeoutError, ConnectionError, RuntimeError):
            pass

    async def close(self, code: int = 1000, *, source: str | None = None, detail: str | None = None) -> None:  # default-ok: source=None 仅表示不额外登记关闭原因（沿用既有 core_close 诊断），不覆盖首因、不改关闭码/权限/幂等语义
        """统一终止入口（异步）：先完成本地终止，再在首个原因需要时向 Worker 发唯一一次 CLOSE；失败/阻塞不影响读协程退出。"""
        self.terminate(source or "core_close", code, detail)
        claim = self._claim_close_notify(code)
        if claim is not None:
            await self._send_close_notify(*claim)


class RelayLink:
    def __init__(self, gw: "Gateway"):
        self.gw = gw
        cfg = gw.app.cfg
        self.url = f"{cfg.relay_url.replace('https://', 'wss://').replace('http://', 'ws://')}/host/{gw.app.keys.host_id}"
        self.token = Path(cfg.relay_token_file).expanduser().read_text(encoding="utf-8").strip()
        self.conns: dict[bytes, _Virtual] = {}
        self.ws: aiohttp.ClientWebSocketResponse | None = None
        self._lock = asyncio.Lock()
        self.last_rx = 0.0
        self._closing = ""  # 这边主动关连接的原因（dead_timeout），断开日志里带上

    def _state_changed(self) -> None:
        """连上 / 断开时通知端上重读 relay.get：设备页「已打开，正在连接…」要在真连上之后变成已连上
        （以前只有 relay.enable 返回时发一次 network.updated，那时 WebSocket 还没连上，之后没人再通知，状态字停在「正在连接」）。"""
        try:
            app = self.gw.app
            app.bus.emit("network.updated", {"mode": app.access.mode()})
        except Exception:  # —— 通知不了不影响转发
            log.debug("network.updated 没发出去", exc_info=True)

    def close_reason(self, ws: aiohttp.ClientWebSocketResponse) -> str:
        """断开原因：dead_timeout（DEAD_S 没回音我们判死）、error（传输层异常）、peer_closed（对端发了关闭帧或断了 TCP）。"""
        if self._closing:
            return self._closing
        if ws.exception() is not None:
            return "error"
        return "peer_closed"

    async def send(self, kind: int, cid: bytes, payload: bytes, *, alive=None) -> None:
        ws = self.ws
        if ws is None or ws.closed:
            raise ConnectionError("relay down")
        t0 = time.monotonic()
        async with self._lock:
            waited = time.monotonic() - t0
            if alive is not None and not alive():
                raise ConnectionError("closed")
            if self.ws is not ws or ws.closed:
                raise ConnectionError("relay down")
            t1 = time.monotonic()
            await ws.send_bytes(bytes([kind]) + cid + payload)
            wrote = time.monotonic() - t1
        if waited >= SLOW_SEND_S or wrote >= SLOW_SEND_S:
            log.info("中继发送慢 kind=%s cid=%s 等锁 %.3fs 写出 %.3fs", _KIND_NAMES.get(kind, str(kind)), cid.hex(), waited, wrote)
        else:
            log.debug("中继发送 kind=%s cid=%s 等锁 %.3fs 写出 %.3fs", _KIND_NAMES.get(kind, str(kind)), cid.hex(), waited, wrote)

    def _host_down(self, detail: str) -> None:
        """host 长连接结束：所属虚连接全部以 host_down 有界退出，不伪造 Worker CLOSE，也不回发 CLOSE。"""
        for v in list(self.conns.values()):
            v.terminate("host_down", detail=detail)
        self.conns.clear()

    def routes(self) -> list[str | None]:
        """连中继的出口，按优先级：代理 URL（None = 直连）。"""
        return relay_routes(self.gw.app.cfg)

    def _connector(self, proxy: str | None) -> aiohttp.TCPConnector:
        return relay_connector(proxy)

    # ---------- 拍式循环（登记名 relay_link）：一拍 = 一次「连中继 → 转发到断开 → 退避」 ----------
    def start(self, jm, stop: asyncio.Event, routes: "list[str | None] | None" = None, sessions: dict | None = None):
        """登记到任务管理器；停时（或被取消）关掉出口的 HTTP 会话。routes / sessions 给测试换成假的。"""
        routes = self.routes() if routes is None else routes
        own = sessions is None
        sessions = {r: aiohttp.ClientSession(connector=self._connector(r)) for r in routes} if sessions is None else sessions
        st = {"delay": 1.0, "idx": 0, "fails": 0}

        async def close() -> None:
            if own:
                for s in sessions.values():
                    await s.close()

        return jm.loop("relay_link", lambda: self._beat(stop, routes, sessions, st), every_s=0, stop=stop, on_exit=close)

    async def _beat(self, stop: asyncio.Event, routes: list[str | None], sessions: dict, st: dict) -> float:
        """返回下一拍等多久（退避：连上过的断了第一次立刻重连，之后 1、2、4…30 s）。"""
        delay, idx, fails = st["delay"], st["idx"], st["fails"]
        route = routes[idx]
        via = redact(route) if route else "直连"
        connected = False
        host_detail = "host not_connected"
        ws = None
        try:
            # 保活走应用层：每 PING_S 秒发文本 "ping"，中继 DO 的自动应答直接回 "pong"（DO 休眠时 WS 协议层 ping 不保证有回应，
            # 2026-11-01 heyi 实测每 5–10 分钟一次 No PONG received 断开）；DEAD_S 秒什么都没收到才判死
            ws = await asyncio.wait_for(sessions[route].ws_connect(f"{self.url}?token={self.token}", autoping=False, max_msg_size=1024 * 1024,
                                                                   timeout=aiohttp.ClientWSTimeout(ws_receive=None, ws_close=CLOSE_S)), CONNECT_S)
            async with ws:
                connected, fails = True, 0
                host_detail = "host session_interrupted"
                self.ws, delay = ws, 0.0  # 连上过的断了：第一次立刻重连，之后才 1、2、4…30 s 退避
                self.last_rx = self._last_ping = time.monotonic()
                self._closing = ""
                tuned = tune_socket(ws)
                log.info("中继已连上 %s（经 %s%s）", self.url.split("?")[0], via, "，" + "、".join(tuned) if tuned else "")
                self._state_changed()
                ka = asyncio.create_task(self._keepalive(ws))
                try:
                    await self._loop(ws)
                finally:
                    ka.cancel()
                reason = self.close_reason(ws)
                host_detail = f"host {reason} close_code={ws.close_code}"
                log.info("中继断开 reason=%s close_code=%s exc=%r", reason, ws.close_code, ws.exception())
        except asyncio.TimeoutError:
            host_detail = "host connect_timeout"
            log.info("中继 %s s 没连上（经 %s），换新连接重试", CONNECT_S, via)
            delay = 0.5
        except Exception as e:  # noqa: BLE001  aiohttp / 代理（python_socks.ProxyError 等）的连接错误
            host_detail = f"host {'error' if connected else 'connect_error'}: {e!r} close_code={getattr(ws, 'close_code', None)}"
            log.info("中继连接失败（经 %s）：%r", via, e)
        finally:
            self.ws = None
            self._host_down(host_detail)
            if connected:
                self._state_changed()  # 连上过又断了：设备页的状态也要跟着变回「正在连接」
        if connected:
            idx = 0  # 用备用出口连上过、又断了：下次先试首选
        else:
            fails += 1
            if fails >= FALLBACK_AFTER and len(routes) > 1:
                idx, fails = (idx + 1) % len(routes), 0
                log.info("中继改走 %s", redact(routes[idx]) if routes[idx] else "直连")
        st.update(delay=min(max(delay * 2, 1.0), 30.0), idx=idx, fails=fails)
        return jittered(delay)

    async def _keepalive(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        # 照前端 net.ts：250 ms 定时器检查，保证准点检测（旧：15 s 周期导致实际超时 60 s）
        tick = time.monotonic()
        while not ws.closed:
            await asyncio.sleep(TICK_S)
            now = time.monotonic()
            late, tick = now - tick - TICK_S, now
            if late > STALL_GRACE_S:  # 事件循环刚卡过：线路上的 pong 多半已到，只是读循环还没轮到；让出一拍再判，真死的线下一拍照样判死
                log.info("中继保活节拍晚了 %.1f s（事件循环卡顿），先让读循环处理积压再判活", late)
                await asyncio.sleep(0.2)
                tick = time.monotonic()
                continue
            # 超时：立即重连
            if now - self.last_rx > DEAD_S:
                log.info("中继 %.0f s 没有任何回音，重连", now - self.last_rx)
                self._closing = "dead_timeout"
                try:
                    await asyncio.wait_for(ws.close(), CLOSE_S)
                except (asyncio.TimeoutError, aiohttp.ClientError, OSError):
                    pass
                return
            # 到 ping 周期：发 ping
            if now - getattr(self, '_last_ping', 0) >= PING_S:
                self._last_ping = now
                try:
                    async with self._lock:
                        await ws.send_str("ping")
                except ConnectionError:
                    return

    async def _loop(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        async for m in ws:
            self.last_rx = time.monotonic()
            if m.type != aiohttp.WSMsgType.BINARY or len(m.data) < 17:
                continue
            kind, cid, body = m.data[0], bytes(m.data[1:17]), bytes(m.data[17:])
            if kind == OPEN:
                try:
                    info = json.loads(body or b"{}")
                    ip = info.get("ip") or "relay"
                    bulk = info.get("kind") == "bulk"  # 中继按客户端地址上的 ?kind=bulk 声明转来的；老中继没有这个字段 = 聊天连接
                except (ValueError, AttributeError):
                    ip, bulk = "relay", False
                v = _Virtual(self, cid, bulk)
                self.conns[cid] = v
                bg.spawn(self._serve(v, ip), name="relay.serve")
            elif kind == DATA:
                v = self.conns.get(cid)
                if v is not None and not v.closed:
                    try:
                        v.q.put_nowait(body)
                    except asyncio.QueueFull:  # 这一条处理得太慢：只断掉这一条，别拖住整条中继；聊天连接和传输连接各按自己的队列上限（传输连接断了按续传会话重连）
                        maxsize = v.q.maxsize
                        limits.note("relay_bulk_queue_full" if v.bulk else "relay_chat_queue_full",
                                    f"中继{'传输' if v.bulk else '聊天'}连接入站队列已满（{maxsize} 帧）：断开这一条")
                        v.terminate("relay_queue_full", 1013, f"inbound queue full ({maxsize} frames)")
                        claim = v._claim_close_notify(1013)
                        if claim is not None:
                            host_ws, notify_code = claim
                            bg.spawn(v._send_close_notify(host_ws, notify_code), name="relay.close")
            elif kind == CLOSE:
                v = self.conns.pop(cid, None)
                if v is not None:
                    code, detail = parse_close_payload(body)
                    v.terminate("worker_close", code, detail)

    async def _serve(self, v: _Virtual, ip: str) -> None:
        try:
            await self.gw.noise_session(v, ip, True, "relay", v.why)  # 经中继一律算公网（只局域网模式下拒绝）；why 返回首个关闭码 + 分层诊断
        finally:
            await v.close(1000, source="cleanup")
