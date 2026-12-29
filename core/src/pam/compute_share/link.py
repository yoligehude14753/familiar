# 分享方主动连出到共享算力 relay（proto/CONTRACT.md「共享算力 v1」分享方链路），不需要公网 IP。
# 身份：<data_dir>/keys/share_ed25519.key（0600；导入时搬来了旧电脑的分享就用 keys/share_host_ed25519.key）；share_host_id = base32(sha256(公钥)[:10]) 小写 16 位，自证明，relay 不用预登记。
# 连接：WS <relay>/share/host/<share_host_id>?pub=&ts=&sig=，sig = Ed25519("familiar-share-host\n<id>\n<ts>")；每条文本消息一个 JSON 帧（字段 t）。
# 连上先发 sync（全部有效分享），之后 share.put / share.revoke / member.kick 随改随发；收 redeem / req / cancel，以及 redeem.cancel（中继等回话超时，撤掉刚建的成员）、member.leave（朋友删掉了共享来源）。
# 双方每 5 s 发 ping；稳定后 20 s 没收到任何帧判死重连（1→5 s 退避），刚连上的头 30 s 放宽。中继也发 ping，分享方回 pong。模块关着、没配中继地址（share_relay）或一份进行中 / 已过期的分享都没有时不连（已连的断开）；地址改了断开按新地址重连。
# 出口和 Core 连中继同一套（relay_link.relay_routes）：[gateway] relay_proxy 空 = 先走 [llm] egress_proxy，同一出口连续 FALLBACK_AFTER 次连不上换直连；"direct" = 直连。
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import time
from pathlib import Path
from urllib.parse import urlencode

import aiohttp
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ..guard.egress import redact
from ..jobs import bg
from ..mesh.relay_link import FALLBACK_AFTER, relay_connector, relay_routes, tune_socket
from ..modules import _apply_modules_prefetch, _modules_prefetch
from ..store.db import ControlReadBusy

log = logging.getLogger("pam.compute_share")
PING_S = 5             # 心跳间隔
DEAD_S = 20            # 稳定状态下判死：20s 没收到任何帧
GRACE_S = 30           # 刚连上的头 30 秒用这个判死（TLS 慢 + sync 大帧）
CONNECT_TIMEOUT = 12   # TLS 握手 + WS 升级不超过 12 秒（同 relay_link.CONNECT_S；11-06 heyi 实测成功的握手经出口约 1 s、直连最长 3.4 s）
BACKOFF_START = 1.0    # 第一次退避
MAX_BACKOFF = 5.0      # 最长退避：网差时快速重试
IDLE_S = 1.0
USAGE_PUSH_S = 30      # 额度用量有变化时，最多每 30 秒发一次 usage 帧给中继（中继据此校正自己的计数）
USAGE_FORCE_S = 600    # 没变化也每 10 分钟发一次：中继可能因为在跑的请求跳过了上一次校正


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


HOST_KEY = "share_host_ed25519.key"  # 导入时从旧电脑搬来的分享身份；有它就用它连中继，接收方（share_receive）仍用本机的 share_ed25519.key


def host_key_file(data_dir: Path) -> Path:
    """分享方连中继用的密钥文件：搬来的那把优先，没有就是本机这把。"""
    moved = data_dir / "keys" / HOST_KEY
    return moved if moved.is_file() else data_dir / "keys" / "share_ed25519.key"


def host_id_of(priv: bytes) -> str:
    pub = Ed25519PrivateKey.from_private_bytes(priv).public_key().public_bytes_raw()
    return base64.b32encode(hashlib.sha256(pub).digest()[:10]).decode().lower()


def _fail_kind(e: BaseException) -> str:
    """连接失败给现场看的那一段：错误类型 + 有意义的码（HTTP 状态 / errno / 里层代理错误名）。
    不打消息正文：aiohttp 的 ClientResponseError 正文里带整个 request URL，而我们的 URL 查询串就是带签名的连接凭证。"""
    kind = type(e).__name__
    status = getattr(e, "status", None)
    if isinstance(status, int):
        return f"{kind}(HTTP {status})"
    os_e = getattr(e, "os_error", None)
    if isinstance(os_e, OSError) and os_e.errno:
        return f"{kind}(errno {os_e.errno}: {os_e.strerror})"
    for a in e.args:
        if isinstance(a, BaseException) and a is not e:
            return f"{kind}({type(a).__name__})"
    return kind


class Identity:
    @staticmethod
    def peek(data_dir: Path) -> str | None:
        """已有密钥时的 host_id；读接口用，不建密钥。"""
        f = host_key_file(data_dir)
        return host_id_of(f.read_bytes()) if f.is_file() else None

    def __init__(self, data_dir: Path):
        f = host_key_file(data_dir)
        if not f.is_file():
            f.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp = f.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as w:
                w.write(Ed25519PrivateKey.generate().private_bytes_raw())
            tmp.replace(f)
        self.priv = Ed25519PrivateKey.from_private_bytes(f.read_bytes())
        self.pub = self.priv.public_key().public_bytes_raw()
        self.host_id = base64.b32encode(hashlib.sha256(self.pub).digest()[:10]).decode().lower()

    def connect_query(self, ts: int | None = None) -> str:
        ts = int(ts if ts is not None else time.time())
        sig = self.priv.sign(f"familiar-share-host\n{self.host_id}\n{ts}".encode())
        return urlencode({"pub": _b64u(self.pub), "ts": ts, "sig": _b64u(sig)})


class ShareLink:
    def __init__(self, svc):
        self.svc = svc
        self.ws: aiohttp.ClientWebSocketResponse | None = None
        self._lock = asyncio.Lock()
        self.last_rx = 0.0
        self._pending: list[dict] = []  # 重连窗口期未能发出的帧（ping/pong 不入列）；重连后 sync_frame 覆盖
        self._wake = asyncio.Event()  # 没连着时有帧要发（刚建了第一份分享）：不等空转的那一拍，立即去连
        self._usage_sig: str | None = None  # 上一次发给中继的用量快照（变了才再发）
        self._usage_at = 0.0
        self._usage_sent = 0.0  # 上一次真的发出 usage 帧的时刻
        self._reported_connected = False  # 上一次发给前端（share.updated）的连接态：只在真翻转时发

    @property
    def connected(self) -> bool:
        return self.ws is not None and not self.ws.closed

    async def send(self, frame: dict) -> None:
        """发失败（断线 / 还没连上）：非心跳帧存入 _pending，重连后 sync_frame 覆盖整张表。"""
        ws = self.ws
        if ws is None or ws.closed:
            if frame.get("t") not in ("ping", "pong"):
                self._pending.append(frame)
            return
        try:
            async with self._lock:
                await ws.send_str(json.dumps(frame, ensure_ascii=False))
        except (ConnectionError, RuntimeError):
            if frame.get("t") not in ("ping", "pong"):
                self._pending.append(frame)

    def push(self, frame: dict) -> None:
        if self.connected:
            bg.spawn(self.send(frame), name="compute_share.send")
        elif frame.get("t") not in ("ping", "pong"):
            self._pending.append(frame)  # 重连窗口：暂存，sync 补上
            self._wake.set()

    async def _tell_state(self) -> None:
        """连接态（self.connected）和上次发出去的不一样时发一次 share.updated：前端不用轮询也能在 1–5 s 退避期里翻「已连接 / 没连上」。
        只在真翻转那一拍发（每拍都发会在断网重连时刷屏、前端跟着高频重拉 share.list）；ping / pong 那条路根本不走这里；发事件本身失败不影响重连。"""
        from . import EVENT  # 函数内导入：__init__ 的 EVENT 定义在 from .link import 之后，顶层导入会撞上只建了一半的包

        state = self.connected
        if state == self._reported_connected:
            return
        self._reported_connected = state
        try:
            await self.svc.bus.emit_async(EVENT, {"relay_connected": state})
        except Exception:  # 库写不进 / 停机后总线已收：只是不推事件，重连照旧
            log.warning("共享算力：发 %s 失败（relay_connected=%s）", EVENT, state, exc_info=True)

    async def _read_gate(self, *, with_sharing: bool = False) -> tuple[bool, bool | None]:
        """连接 / 保活判定：modules 缓存（需要时连同分享表）走 control_read 的受控线程读，缓存回主线程提交，
        edition 切换的写库 / 事件 / 作业副作用仍留在主线程。读忙或超时上抛 ControlReadBusy，由调用方按「授权未确认」处理。"""
        app = self.svc.app

        def read():
            prefetch = _modules_prefetch(app)
            return prefetch, (self.svc.sharing() if with_sharing else None)

        prefetch, sharing = await app.db.control_read(read)
        _apply_modules_prefetch(app, prefetch)
        return self.svc.on(), sharing

    # ---------- 拍式循环（登记名 share_link）：一拍 = 一次「连中继 → 服务到断开 → 退避」，没事做的一拍 = 等 IDLE_S ----------
    def start(self, jm, stop: asyncio.Event):
        """登记到任务管理器；停时关掉出口的 HTTP 会话。"""
        self._stop = stop
        self._sessions: dict | None = None
        self._routes: list[str | None] = []
        self._st = {"delay": BACKOFF_START, "idx": 0, "fails": 0}
        log.info("共享算力 link task 已启动 relay=%r", self.svc.relay_url())
        return jm.loop("share_link", self.beat, every_s=0, stop=stop, on_exit=self._close_sessions)

    async def run(self, stop: asyncio.Event) -> None:
        """起这条拍式循环并等它结束（网关里直接 start；这个给测试和单独运行用，登记在 app 的任务管理器上）。"""
        await self.start(self.svc.app.job_manager, stop)

    async def _close_sessions(self) -> None:
        for s in (self._sessions or {}).values():
            await s.close()
        self._sessions = None

    async def beat(self):
        if self._sessions is None:
            try:
                self._routes = relay_routes(self.svc.app.cfg)
                self._sessions = {r: aiohttp.ClientSession(connector=relay_connector(r)) for r in self._routes}
            except Exception:
                log.exception("共享算力 link task 初始化失败（relay_connector / relay_routes），task 退出")
                return bg.END
        return await self._beat(self._stop, self._routes, self._sessions)

    async def _beat(self, stop: asyncio.Event, routes: list[str | None], sessions: dict) -> float:
        """返回下一拍等多久（连不上 / 连上又断了：退避；没事做：IDLE_S）。"""
        st = self._st
        delay, idx, fails = st["delay"], st["idx"], st["fails"]
        url = self.svc.relay_url()
        try:
            on, sharing = await self._read_gate(with_sharing=True)
        except ControlReadBusy as exc:  # 读槽满 / 超时：先不连，也不丢待发队列；按原空闲间隔再试，不能落进 every_s=0 热重试
            log.debug("共享算力：连接判定读取被占用，%ss 后重试：%s", IDLE_S, exc)
            return IDLE_S
        if not (on and url and (self._pending or sharing)):
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), IDLE_S)  # 没连着时有帧要发（刚建了第一份分享）：不等满，立即去连
            except asyncio.TimeoutError:
                pass
            return 0.0
        ident = self.svc.identity
        target = f"{url.replace('https://', 'wss://').replace('http://', 'ws://')}/share/host/{ident.host_id}"
        route = routes[idx]
        via = redact(route) if route else "直连"
        connected = False
        try:
            # 单次连接限时 CONNECT_TIMEOUT：卡住的 TLS 不限时 aiohttp 默认等 300 s，出口回退也会被拖住
            ws = await asyncio.wait_for(sessions[route].ws_connect(f"{target}?{ident.connect_query()}", autoping=False,
                                                                   max_msg_size=4 * 1024 * 1024), CONNECT_TIMEOUT)
            async with ws:
                self.ws, delay, connected, fails = ws, BACKOFF_START, True, 0
                self.last_rx = time.monotonic()
                tuned = tune_socket(ws)  # 同一条国内到 Cloudflare 的长线，和中继共用「无 ACK 就断」内核选项
                log.info("共享算力 relay 已连上 %s（经 %s%s）", target, via, "，" + "、".join(tuned) if tuned else "")
                frame, sig = await self.svc.app.db.control_read(
                    lambda: (self.svc.sync_frame(), self._usage_signature())
                )
                await self.send(frame)  # sync 里已带各分享的用量
                self._usage_sig, self._usage_at = sig, time.monotonic()
                self._usage_sent = self._usage_at
                self._pending.clear()  # sync_frame 已覆盖全部活跃分享，丢掉重连窗口期的待发帧
                await self._tell_state()  # 连上了（真翻转才发）：前端重拉 share.list，状态从 offline 翻 active
                ka = asyncio.create_task(self._keepalive(ws, url))
                rd, halt = asyncio.create_task(self._loop(ws)), asyncio.create_task(stop.wait())
                try:
                    await asyncio.wait({rd, halt}, return_when=asyncio.FIRST_COMPLETED)  # 停机不等对端回 close 帧
                finally:
                    for t in (ka, rd, halt):
                        t.cancel()
                log.info("共享算力 relay 断开 close_code=%s（经 %s）", ws.close_code, via)
        except Exception as e:  # noqa: BLE001  aiohttp / 代理（python_socks.ProxyError 等）的连接错误
            # 现场定位要的是「连的哪个中继、走的哪条出口、哪一类错」；完整 URL 的查询串带签名，只打地址和错误类型（P1-3 附带）
            log.warning("共享算力 relay 连接失败 relay=%s 经 %s 错误=%s", redact(url), via, _fail_kind(e))
            self.svc.next_relay()
        finally:
            self.ws = None
            self.svc.forward.cancel_share_all()
            await self._tell_state()  # 断了（真翻转才发）：重连退避期间前端不能还显示「已连接」
        if connected:
            idx = 0  # 用备用出口连上过、又断了：下次先试首选
        else:
            fails += 1
            if fails >= FALLBACK_AFTER and len(routes) > 1:
                idx, fails = (idx + 1) % len(routes), 0
                log.info("共享算力 relay 改走 %s", redact(routes[idx]) if routes[idx] else "直连")
        st.update(delay=min(delay * 2, MAX_BACKOFF), idx=idx, fails=fails)
        return delay

    async def _keepalive(self, ws, url: str) -> None:
        last_ping = time.monotonic()
        connected_at = time.monotonic()
        while not ws.closed:
            await asyncio.sleep(0.25)
            t = time.monotonic()
            dead = GRACE_S if t - connected_at < GRACE_S else DEAD_S  # 头 30 秒放宽
            if t - self.last_rx > dead:
                await ws.close()  # 没回音：断开
                return
            due_ping = t - last_ping >= PING_S
            try:
                on, sharing = await self._read_gate(with_sharing=due_ping)
            except ControlReadBusy as exc:  # 授权读不确认（读槽满 / 超时）：已连着的不能继续共享，断开等下一轮
                log.debug("共享算力：保活判定读取被占用，断开中继连接：%s", exc)
                await ws.close()
                return
            if not on:
                await ws.close()  # 模块被关掉：断开（模块关着时 relay 看到分享方离线）
                return
            if due_ping:
                if self.svc.relay_url() != url:
                    await ws.close()  # 中继地址被清掉或改了：断开，下一轮按新地址连
                    return
                if not (sharing or self.svc.forward.tasks or self._pending):
                    await ws.close()  # 最后一份分享停了（share.revoke 上一拍已发出）、也没有在跑的请求：不再挂在中继上
                    return
                last_ping = t
                await self.send({"t": "ping"})
            if t - self._usage_at >= USAGE_PUSH_S:
                await self._push_usage(t)

    def _usage_signature(self) -> str:
        return json.dumps(self.svc.usage_frame()["shares"], sort_keys=True)

    async def _push_usage(self, t: float) -> None:
        """额度用量有变化（或隔了 USAGE_FORCE_S）就发一帧 usage 给中继：分享方这边的账是权威，中继的计数在取消 / 出错 / 重装之后会偏，靠这个拉回来。"""
        try:
            sig = await self.svc.app.db.control_read(self._usage_signature)
        except ControlReadBusy:
            return  # 读槽忙：这一拍先不推用量，心跳里下一拍再取
        except Exception:  # 读库出错不影响心跳
            log.warning("共享算力：读取用量快照失败", exc_info=True)
            return
        self._usage_at = t
        if sig != self._usage_sig or t - self._usage_sent >= USAGE_FORCE_S:
            self._usage_sig, self._usage_sent = sig, t
            await self.send({"t": "usage", "shares": json.loads(sig)})

    async def _loop(self, ws) -> None:
        async for m in ws:
            self.last_rx = time.monotonic()
            if m.type != aiohttp.WSMsgType.TEXT:
                continue
            try:
                f = json.loads(m.data)
            except ValueError:
                continue
            t = f.get("t") if isinstance(f, dict) else None
            if t == "redeem":
                await self.send(await self.svc.on_redeem(f))
            elif t == "ping":
                await self.send({"t": "pong"})  # 中继的应用层心跳：回 pong
            elif t == "req":
                self.svc.forward.start(f, self.send)
            elif t == "cancel":
                self.svc.forward.cancel(str(f.get("id") or ""))
            elif t == "redeem.cancel":
                self.svc.on_redeem_cancel(f)
            elif t == "member.leave":
                self.svc.on_leave(f)
            elif t == "usage.diff":
                self.svc.on_usage_diff(f)


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("compute_share.link", "U23-compute-share", "background", lambda app, ctx: app.compute_share.link.start(ctx.jm, ctx.stop), kind="loop", needs_gateway=True)]
