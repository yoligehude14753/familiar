# 网关（proto/CONTRACT.md）：aiohttp 提供 HTTP（登录/刷新/健康/静态 web/产物原文/云端浏览器 browser/http.py）与 WebSocket /v1/ws。
# WS：hello(access_token, last_seq) → hello_ok → 补推 last_seq 之后的事件 → 实时推送；req/res 走 rpc.Rpc；节点调用发 invoke 帧。
# 事件唯一来源是 events 表（按 seq 拉取），进程内 bus 只用来唤醒；所以 CLI 等其他进程写的事件也会推给客户端。
# 用法：await serve(app, hosts, port, web_dir)（pam serve），进程内同时跑 daemon 调度器。
# 版本门控（WP-01）：HTTP 路由表的装配在 gateway_edge.make_app，企业版 /v1/admin/* 由它里面的 enterprise_http() 登记；
# standard 下那一处第一行就返回，不 import 也不注册，所以 /v1/admin/* 落到静态兜底回 404（不是 403）。
from __future__ import annotations

import asyncio
import dataclasses
import errno
import ipaddress
import json
import logging
import socket
import time
import weakref
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from aiohttp import WSMsgType, web

from ..base import respath, diskspace, location, presence, lifecycle
from ..base.outcome import best_effort
from ..datalife import deps_status
from ..runtime import procs, shutdown
from ..identity import trust
from ..identity.noise import RELAY_ANDROID_TEXT_CHUNK
from ..identity.auth import AuthError, _h
from ..conf.config import KINDS
from ..store.db import ControlReadBusy, now, now as db_now, write_off_loop
from .entry_parts import HELLO, Who, _hello_safe_reads, hello_prefetch, prefetch_scope
from ..chat.presentations import lazy_widget_card
from ..store.events import DELTA_PRESENTATION, DEVICES_UPDATED, SOUL_STATE
from .gateway_bulk import BulkConn, BulkMixin
from .gateway_conn import MIN_CLIENT_PROTO, PROTO, Conn, NoiseSender, WsTransport, note_close, ws_data
from .gateway_edge import REVALIDATE_S, RUNNER_SHUTDOWN_S, EdgeMixin, ErrorAccessLogger, apply_cors, cors_origin, cors_rule, farewell
from . import test_sandbox
from .http_common import auth_error, err
from . import lan_listener
from ..ingest.inbox import EVENT_IN
from ..jobs import bg
from .rpc import Rpc, internal_failure
from ..base.rpc_base import RpcError, caller_tag, conn_tag
from ..voice.rpc import on_binary as voice_binary, on_close as voice_close
from ..mesh.ws_liveness import Liveness

if TYPE_CHECKING:
    from ..app import App
    from ..base.lifecycle import Service

log = logging.getLogger("pam.entry.gateway")
HELLO_TIMEOUT_S = 10
HELLO_SLOW_MS = 200  # hello 帧到手 → hello_ok 出门超过这个数就打一行拆开的账（本机回环正常 < 30ms、tailnet 正常 < 120ms）
# 监听队列长度（listen(2) 的 backlog）：aiohttp 默认 128。设备数一多、又赶上进程被别的活占住几百毫秒，
# 128 的队列会在 accept 之前就满，新连接只能等 SYN 重传（客户端的表现是「连不上」，不是「握手慢」）。
# 这里显式给大一点；实际值受系统上限约束（macOS kern.ipc.somaxconn 默认 128，Linux somaxconn 默认 4096）。
LISTEN_BACKLOG = 1024


def hello_meta(hello: dict) -> tuple[str, str]:
    """hello 里的 build / route：老客户端不带为空；build 截到 64 字，route 不在 KINDS 里当没带。"""
    build = hello.get("build")
    build = str(build).strip()[:64] if isinstance(build, (str, int)) and not isinstance(build, bool) else ""
    route = hello.get("route")
    return build, route if route in KINDS else ""


BATCH = 500


def check_host(h: str) -> None:
    """只允许 127.0.0.1 / 具体地址（tailnet、局域网）；0.0.0.0、:: 这类通配地址拒绝。"""
    try:
        ip = ipaddress.ip_address(h)
    except ValueError as e:
        raise ValueError(f"--host 只接受 IP 地址：{h}") from e
    if ip.is_unspecified:
        raise ValueError(f"不允许监听通配地址 {h}；只监听 127.0.0.1 和 tailnet 地址")


def _rpc_task(coro: Awaitable) -> "asyncio.Task":
    """给 Rpc 起「回复之后接着做」的后台任务（rpc.bg）；登记在 jobs/bg.py，关停时 stop_all 统一取消。"""
    return bg.spawn(coro, name="rpc.task")


class _RpcConn(Conn):
    """本连接的请求号只在本连接内生效，序号用于区分重复使用的请求号。"""

    def __init__(self, gw, ws, who):
        super().__init__(gw, ws, who)
        self.requests: dict[str | int, tuple[int, asyncio.Task]] = {}

    def track(self, rid: Any, seq: int, task: asyncio.Task) -> None:
        if type(rid) not in (str, int) or rid == "":
            return
        self.requests[rid] = (seq, task)

        def release(done: asyncio.Task) -> None:
            # 尚未执行第一行就被取消的任务不会进入 _handle 的 finally。
            self.inflight.pop(seq, None)
            if self.requests.get(rid) == (seq, done):
                del self.requests[rid]

        task.add_done_callback(release)

    def cancel_rpc(self, rid: str | int) -> bool:
        pending = self.requests.pop(rid, None)
        cancelled = False
        if pending:
            seq, task = pending
            if self.inflight.pop(seq, None) is not None:
                cancelled = task.cancel()
        # 同一请求号的回包可能已经排队，写协程正在发送的帧则保持完整。
        return super().cancel_rpc(rid) or cancelled


class LanSites:
    """局域网私网地址的动态监听（`[gateway] lan_auto = true`，独立本机核由 deploy_config 写 true）。
    每 LAN_CHECK_S 看一眼本机私网地址（entry/lan_listener.py：只认 RFC1918，排除回环 / 公网 / 169.254 / docker0 / veth / utun），
    为新出现的地址在同一个端口上开一个 TCPSite、消失的关掉，当前这批写进 `app.lan_hosts`（auth.roster 据此多出 kind:"lan" 的入口）。
    0.0.0.0 / :: 进不到这里：探测函数根本不产出通配地址，check_host 另外再拒一次。"""

    def __init__(self, app: "App"):
        self.app, self.cfg = app, app.cfg
        self.sites: dict[str, web.TCPSite] = {}
        self._lock = asyncio.Lock()  # sync / close 串行：关停期间不能把新 site 写回来
        self._closed = False
        self.app.lan_hosts = list(getattr(app, "lan_hosts", None) or [])  # 名册（auth.roster）读它

    async def sync(self, runner: web.AppRunner, port: int, fixed=(), detect: "Callable[[], list[str]] | None" = None) -> list[str]:
        """一拍：返回现在真正在监听的地址（默认路由那条排第一）。fixed 是配置里写死的监听地址（已经绑过，不再重复开）。"""
        if not self.cfg.lan_auto:
            return list(self.app.lan_hosts)
        async with self._lock:
            if self._closed:
                return []
            return await self._sync_locked(runner, port, fixed, detect)

    async def _sync_locked(self, runner: web.AppRunner, port: int, fixed, detect) -> list[str]:
        taken = {str(h) for h in fixed}
        want: list[str] = []
        probe = detect or lan_listener.detect
        # 探测要读网卡列表 / 可能解析主机名，放登记线程里跑（jobs/bg 的「会跑一会儿」档），不占事件循环；
        # 单测里的假 app 没有 job_manager，直接同步调（探测本身只读本机）
        jm = getattr(self.app, "job_manager", None)
        found = await jm.thread(probe, kind="lan_probe") if jm is not None else probe()
        for host in found:
            host = str(host or "")
            if not host or host in taken or host in want:
                continue
            if not lan_listener.is_lan_address(host):  # 兜底：通配 / 公网 / 回环一律不进监听
                log.warning("局域网监听候选不合法，跳过：%r", host)
                continue
            want.append(host)
        for host in [h for h in self.sites if h not in want]:  # 地址没了（换 Wi-Fi、拔网线、VPN 全域接管）：关掉那个监听点
            site = self.sites.pop(host)
            with best_effort("某个局域网监听点关不掉时不影响 127.0.0.1 那条与其它地址", log):
                await site.stop()
        for host in want:
            if host in self.sites:
                continue
            try:
                site = await _start_site(runner, host, port)
            except OSError as e:  # 端口被别的进程占了 / 地址刚好消失：跳过这个地址，别连累其它地址
                log.warning("局域网监听 %s:%s 起不来（跳过这个地址）：%s", host, port, e)
                continue
            if site is not None:
                self.sites[host] = site
        live = [h for h in want if h in self.sites]
        if live != list(self.app.lan_hosts):
            self.app.lan_hosts = live
            log.info("局域网监听更新：%s（端口 %s）", live, port)
            self.app.bus.emit("network.updated", {"mode": self.app.access.mode(), "lan": list(live)})
        return live

    async def close(self) -> None:
        """关停时把这些动态 listener 收掉（127.0.0.1 那条由 runner.cleanup 收）。"""
        async with self._lock:
            self._closed = True
            await self._close_locked()

    async def _close_locked(self) -> None:
        for host, site in list(self.sites.items()):
            self.sites.pop(host, None)
            with best_effort("关停时某个局域网监听点来不及收掉，进程退出会连它的 socket 一起关", log):
                await site.stop()
        self.app.lan_hosts = []


def _queue_presence(gw, node_id: str, work: Callable) -> asyncio.Task:
    # 同一设备的下线、唤醒和重新登记按入队顺序提交，不能让慢下线覆盖后来的上线。
    if not hasattr(gw, "_presence_locks"):
        gw._presence_locks = weakref.WeakValueDictionary()
    lock = gw._presence_locks.setdefault(node_id, asyncio.Lock())

    async def run():
        async with lock:
            return await write_off_loop(work)

    return gw.app.job_manager.spawn(run(), name="gateway.presence", owner="gateway")


class Gateway(EdgeMixin, BulkMixin):
    def __init__(self, app: "App", web_dir: Path | None = None):
        self.app, self.db, self.cfg, self.bus = app, app.db, app.cfg, app.bus  # 入口层不走 _mk：构造时取一次，方法里不再经 self.app 取
        self.web_dir = web_dir
        self.lan = LanSites(app)  # 局域网动态监听（gateway.lan 循环驱动）
        self.streams = app.agent.streams  # 助手正文的内存流登记处：回合单元持有，网关只读
        self.started_at = int(time.time() * 1000)  # health / hello_ok.started_at：端据此认出「Core 重启过」，重启那次断开不记成入口坏了
        self.conns: set[Conn] = set()
        self._auth_pending: set[Conn] = set()  # 已验令牌、正等设备查询的连接也必须响应吊销
        self.bulks: set[BulkConn] = set()  # 开着的传输连接（X41，不进 conns：不算在线设备、不推事件）；只用来数上限、令牌吊销 / 设备移除 / 只局域网时关掉
        from ..voice.asr_dist import Stager

        self.asr_stager = Stager(app, self.cfg, self.bus)  # Core 自己那份识别模型用到时才下（听写要用 / 有录音待转），不在启动和设备连上时下
        self.rpc = Rpc(app, _rpc_task, gateway=self)

    def online_nodes(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for c in self.conns:
            if c.asleep:
                continue
            for nid in {c.who["node_id"], *c.node_ids}:
                out[nid] = max(out.get(nid, 0), c.last_seen)
        return out

    def _node_conns(self, node_id: str, awake: bool = False) -> list["Conn"]:
        """awake=True：不算睡着的连接（在线状态用）。"""
        return [c for c in self.conns if (c.who.get("node_id") == node_id or node_id in c.node_ids) and not (awake and c.asleep)]

    def _liveness(self, req: web.Request, ws: web.WebSocketResponse) -> "Liveness | None":
        cfg = self.cfg
        if cfg.ws_heartbeat_s <= 0:
            return None

        def abort() -> None:
            if req.transport is not None:
                req.transport.abort()

        return Liveness(ws.ping, abort, cfg.ws_heartbeat_s, cfg.ws_pong_timeout_s, cfg.ws_sleep_max_s)

    def _conn_sleep(self, conn: Conn) -> None:
        """端没答心跳（ws_liveness.py）：节点命令不再发给这条连接，设备按离线显示；连接本身不关，节点记成「没响应」（nodes.silence）。
        在等结果的命令：按平台规则（policies/presence.toml keep_running）接着等到自己的时限，或像断线一样立即收掉。"""
        conn.asleep = True
        keep = bool(presence.rule(conn.platform)["keep_running"])
        log.info("ws 睡眠 node=%s platform=%s：收不到 PONG，连接留着等它醒%s", conn.who.get("node_id"), conn.platform, "，在跑的命令接着等" if keep else "")
        for nid in conn.node_ids:
            self.app.nodes.silence(nid, conn.send, keep_running=keep)
        self._device_presence(conn.who.get("node_id") or "", "disconnected")

    def _conn_wake(self, conn: Conn, slept: float) -> None:
        conn.asleep = False
        log.info("ws 醒来 node=%s 睡了 %.0fs，接着用原连接", conn.who.get("node_id"), slept)
        for nid in conn.node_ids:
            self.app.nodes.attach(nid, conn.send)
        self._device_presence(conn.who.get("node_id") or "", "connected")

    async def probe_node(self, node_id: str) -> bool:
        """要用一台没响应的设备（连接还留着）：立刻在它的连接上补发一次心跳，等这个平台规则里的 probe_wait_s 秒；有回音返回 True（已恢复在线）。
        试的是心跳、不是命令本身：命令发到一条不读的连接上会留在发送缓冲里，设备过几分钟醒来会照做一条过期的命令。"""
        conns = [c for c in self._node_conns(node_id) if c.asleep and c.live is not None and node_id in c.node_ids]
        waits = [(c, float(presence.rule(c.platform)["probe_wait_s"])) for c in conns]
        waits = [(c, w) for c, w in waits if w > 0]
        if not waits:
            return False
        t0 = time.monotonic()
        woke = any(await asyncio.gather(*(c.live.probe(w) for c, w in waits)))
        log.info("ws 试一次 node=%s：%s（%.1fs）", node_id, "有回音" if woke else "没回音", time.monotonic() - t0)
        return woke

    async def close_node(self, node_id: str, except_conn: "Conn | None" = None) -> None:
        """设备被移除（devices.remove）：发 device_removed 错误帧后以 4401 关掉它的连接（与令牌失效同一路径）。"""
        pending = [c for c in self._auth_pending if c.who.get("node_id") == node_id]
        for c in [*self._node_conns(node_id), *pending]:
            if c is not except_conn:
                await self.close_removed(c)
        for b in [b for b in self.bulks if b.node_id == node_id]:
            await b.close(4401, {"code": "device_removed", "message": "这台设备已被移除"})

    def _on_revoked(self) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:  # CLI 进程里改口令：没有事件循环，由跑着的网关定时复查
            return
        bg.spawn(self.revalidate(), name="gateway.revalidate")

    async def _revalidate_beat(self) -> None:
        """令牌复查的一拍（token_revalidate，每 REVALIDATE_S）：别的进程吊销的设备令牌、令牌自然到期的，定时复查后立刻断开。"""
        await self.revalidate()

    async def revalidate(self) -> int:
        """用已吊销 / 已过期令牌连着的连接立刻断开：先发 unauthorized 错误帧再 4401（端上照令牌失效处理：刷新或重新登录）。"""
        n = 0
        for c in [*self.conns, *self._auth_pending]:
            try:  # 一条出错只跳过这一条：整轮放弃的话后面连着的吊销 / 过期令牌都不会被断开
                n += await self._revalidate_one(c)
            except Exception:
                log.warning("复查连接令牌失败（跳过这一条）node=%s", c.who.get("node_id"), exc_info=True)
        for b in list(self.bulks):  # 传输连接：签发它的令牌吊销 / 过期、设备被移除，同样断开（端重新取票时会被拒）
            row = self.db.one("SELECT revoked FROM auth_tokens WHERE token_hash=? AND kind='access'", (b.token_hash,))
            if row and not row["revoked"]:  # 到期不算：一条正在传的大文件不因令牌自然到期而断（刷新令牌是聊天连接的事）
                continue
            await b.close(4401, {"code": "unauthorized", "message": "登录已失效，请重新登录"})
            n += 1
        return n

    async def _revalidate_one(self, c: "Conn") -> int:
        th = getattr(c, "token_hash", "")
        if not th or c.ws.closed:
            return 0
        t = db_now()
        row = self.db.one("SELECT node_id, revoked, expires_at FROM auth_tokens WHERE token_hash=? AND kind='access'", (th,))
        if row and not row["revoked"] and (row["expires_at"] >= t or self.db.one(  # 到期了但端已刷新过（同一台有更新的有效令牌）：连接照用
                "SELECT 1 FROM auth_tokens WHERE node_id=? AND kind='access' AND revoked=0 AND expires_at>=? LIMIT 1", (row["node_id"], t))):
            return 0
        d = self.app.auth.device(c.who.get("node_id") or "")
        if d and d["removed_at"]:  # 被移除的：照 devices.remove 的说法（端上进「已移除」全屏）
            await self.close_removed(c)
            return 1
        self.streams.disconnect(c)
        try:
            await c.send({"type": "error", "error": {"code": "unauthorized", "message": "登录已失效，请重新登录"}})
        except (ConnectionError, RuntimeError):
            pass
        await c.close(4401)
        return 1

    async def close_removed(self, c: "Conn") -> None:
        """只关这一条连接：发 device_removed 错误帧后 4401（devices.remove 删的是自己时延后调用，不按 node_id 找，免得误关同 node_id 刚重新登录的连接）。"""
        self.streams.disconnect(c)
        try:
            await c.send({"type": "error", "error": {"code": "device_removed", "message": "这台设备已被移除"}})
        except (ConnectionError, RuntimeError):
            pass
        await c.close(4401)


    def _device_presence(self, node_id: str, change: str, *, first: bool | None = None, known: bool | None = None) -> asyncio.Task | None:
        """在循环上判定首条上线或末条下线，写入和发事件放在同一事务。握手登记已有写事务。"""
        if not node_id or known is False:
            return None
        if first is None:
            awake = self._node_conns(node_id, awake=True)
            first = len(awake) == 1 if change == "connected" else not awake

        def work() -> None:
            with self.app.db.write():
                if known is None and not self.app.auth.device(node_id):
                    return
                self.app.auth.touch_device(node_id)
                if first:
                    location.presence(self.app, node_id)  # 手机上下线会换「以谁为准」
                    self.bus.emit(DEVICES_UPDATED, {"change": change, "node_id": node_id})

        if self.app.db.in_write():
            work()
            return None
        return _queue_presence(self, node_id, work)

    async def _hello_register(self, nid: str, build: str, route: str, seen: str, tz, first: bool, *, redeemed: bool = False) -> dict | None:
        """hello 的设备登记（设备行 / 所在地 / 上线事件）放进工作线程的一笔事务里做完。

        为什么不在循环线程上做：这条路一共 4 次库写（note_hello、location.report 的 kv_set、touch_device、
        location.presence 的 kv_set）+ 一次 devices.updated 事件插入，以前各开各的事务——每笔 BEGIN IMMEDIATE
        + COMMIT 是一次 fsync。hello 跑在事件循环线程上，所以 N 台设备同时上线 = N × 5 次 fsync 把整台 Core
        的收发都钉住；wave12 实测 hello P50 随 N 线性涨（8 台 235 ms / 24 台 378 ms / 48 台 1.12 s / 96 台 1.99 s），
        而服务端单条的 CPU 只花 4–27 ms。

        合成一笔事务、搬到线程里之后：循环线程只在等这一个 await，别的连接的帧照常读、照常握。"""
        app = self.app

        def work() -> dict | None:
            with app.db.write():  # 一笔事务：下面几处 db.write() 会并进这一笔，只提交一次
                if nid:
                    app.auth.note_hello(nid, build, route, seen)
                    location.report(app, nid, tz)
                    self._device_presence(nid, "connected", first=first)
                # 一次性凭据已经兑换成功。用同一事务读出上线事件之后的回包，避免因读池繁忙丢掉新令牌。
                if redeemed:
                    return _hello_safe_reads(app, True)
            return None

        # 登记失败不代表鉴权失败，仍须走下方独立快照，不能复用未提交的序号。
        with best_effort(f"设备 {nid} 的握手元数据登记失败仍可重新读取已提交的状态", log):
            return await _queue_presence(self, nid, work)
        return None

    @staticmethod
    def err(status: int, code: str, message: str) -> web.Response:
        return err(status, code, message)

    def _auth_error(self, e: AuthError) -> web.Response:
        return auth_error(e)

    @web.middleware
    async def _cors(self, req: web.Request, handler):
        """跨入口读卡片时沿用产物下载的来源、方法和请求头规则。"""
        if not req.path.startswith("/v1/presentations/"):
            return await super()._cors(req, handler)
        rule = cors_rule("/v1/artifacts")
        origin = cors_origin(self.app, req, rule)
        if req.method == "OPTIONS":
            resp = web.Response(status=204 if origin else 403)
        else:
            resp = await handler(req)
        return apply_cors(resp, origin, rule) if origin else resp

    def _local_event(self, ev: dict) -> None:
        if not ev.get("ephemeral"):
            return
        frame = {k: v for k, v in ev.items() if k != "ephemeral"}
        for conn in list(self.conns):
            if conn.platform != "core" and not conn.asleep and not conn.hello_pending:  # 握手完成前不能抢在 hello_ok 前面发临时事件
                try:
                    conn.offer(json.dumps(frame, ensure_ascii=False, default=str), droppable=True)  # 临时事件：队满先丢，不起后台任务
                except (ConnectionError, RuntimeError):
                    pass

    async def close_public(self) -> None:
        """改成「只局域网」后：断开所有从公网入口进来的连接（客户端重连会被 trust.admit 拒绝）。"""
        for c in [*self.conns, *self._auth_pending]:
            if c.public:
                await c.send({"type": "error", "error": {"code": trust.LAN_ONLY_CODE, "message": trust.LAN_ONLY_MESSAGE}})
                await c.close(4403)
        for b in [b for b in self.bulks if b.public]:
            await b.close(4403, {"code": trust.LAN_ONLY_CODE, "message": trust.LAN_ONLY_MESSAGE})


    # ---------- WebSocket ----------
    async def h_ws(self, req: web.Request) -> web.WebSocketResponse:
        from ..runtime import shutdown

        if shutdown.stopping():
            return self.err(503, "restarting", "Familiar 正在重启，请稍后重试")
        # compress：permessage-deflate（浏览器 / OkHttp 自动协商，实测 JSON 帧压到约 1/10）；存活判定自己做（ws_liveness.py，
        # 不用 aiohttp 的 heartbeat）：Core 侧 WS ping，半开连接约 2×ws_heartbeat_s 内被关掉、节点通道随之释放；手机 / Mac 被系统挂起时
        # 不关，记成睡眠（docs/archive/network-optimization.md §2.3）
        ws = web.WebSocketResponse(max_msg_size=16 * 1024 * 1024, compress=True, heartbeat=None, autoping=False)
        await ws.prepare(req)
        live = self._liveness(req, ws)
        beat = asyncio.create_task(live.run()) if live else None
        try:
            msg = await asyncio.wait_for(ws_data(ws, live), HELLO_TIMEOUT_S)
            hello = json.loads(msg.data) if msg.type == WSMsgType.TEXT else {}
        except (asyncio.TimeoutError, json.JSONDecodeError):
            hello = {}

        async def frames():
            while True:
                m = await ws_data(ws, live)
                if m.type == WSMsgType.TEXT:
                    yield "text", m.data
                elif m.type == WSMsgType.BINARY:
                    yield "binary", m.data
                else:  # CLOSE / CLOSING / CLOSED / ERROR
                    if m.type == WSMsgType.ERROR:
                        log.warning("ws 错误: %r", ws.exception())
                    return

        origin = trust.origin_of(req, self.app)
        try:
            await self.session(ws, hello, frames(), req.remote, origin.public(), origin.via, self._why(ws, live), live=live, origin=origin)
        except ConnectionError as e:  # 回错误帧 / pong 时对端已断（0.3.8 C2）：会话内的清理已做完，这里只记一行，不让 aiohttp 打堆栈
            log.info("ws %s 对端已断开，放弃回写：%r", req.remote, e)
        finally:
            if beat:
                beat.cancel()
        return ws

    @staticmethod
    def _why(ws: web.WebSocketResponse, live: "Liveness | None"):
        """断开原因（日志用）：存活判定关的写它的原因，否则是 aiohttp 记的关闭码和异常。"""
        return lambda: (1006, live.reason) if live is not None and live.reason is not None else (ws.close_code, ws.exception())

    async def h_noise(self, req: web.Request) -> web.WebSocketResponse:
        """/v1/noise：Noise_XX 握手（proto/CONTRACT.md「Noise 通道」），之后帧同 /v1/ws，全部是密文二进制消息。"""
        from ..runtime import shutdown

        if shutdown.stopping():
            return self.err(503, "restarting", "Familiar 正在重启，请稍后重试")
        ws = web.WebSocketResponse(max_msg_size=1024 * 1024, compress=False, heartbeat=None, autoping=False)
        await ws.prepare(req)
        live = self._liveness(req, ws)
        beat = asyncio.create_task(live.run()) if live else None
        origin = trust.origin_of(req, self.app)
        try:
            await self.noise_session(WsTransport(ws, live), req.remote, origin.public(), origin.via, self._why(ws, live), live=live, origin=origin)
        finally:
            if beat:
                beat.cancel()
        return ws

    def noise_info(self) -> dict:
        return {"v": 1, "core_id": self.cfg.core_id, "host_id": self.app.keys.host_id}

    async def noise_session(self, t, peer: str | None, public: bool, via: str, why=lambda: (None, None), *, live: "Liveness | None" = None,
                            origin: "trust.Origin | None" = None) -> None:
        """一条 Noise 链路（直连 WS 或中继虚拟连接）：握手 → 用 msg3 里的 hello 进入同一个会话循环。"""
        from ..identity.noise import NoiseError, server_accept

        try:
            ch, hello = await server_accept(t, self.app.keys.noise_priv, self.noise_info(), lambda c: asyncio.wait_for(c, HELLO_TIMEOUT_S))
        except (NoiseError, asyncio.TimeoutError, ConnectionError) as e:
            note_close(t, "noise_error", code=4400, detail=f"handshake: {e!r}")
            log.info("noise %s 握手失败：%r", peer, e)
            try:
                await t.close(4400)
            finally:
                code, why_close = why()
                log.info("noise %s 握手关闭 close_code=%s reason=%r", peer, code, why_close)
            return

        guest = self._guest_protocol(hello) if isinstance(hello, dict) else None
        if guest is not None:
            # Visitor reads are Noise-only and bypass the authenticated chat
            # session entirely. Relay virtual connections have no HTTP origin,
            # so derive the same trust origin session() would use.
            if origin is None:
                origin = trust.conn_origin(peer, public, via + "+noise")
            else:
                origin = dataclasses.replace(origin, host=None, via=via + "+noise", via_noise=True)
            await self._guest_view(NoiseSender(ch), hello, origin, guest)
            return

        async def frames():
            while True:
                try:
                    f = await ch.recv()
                except NoiseError as e:
                    note_close(ch.t, "noise_error", detail=f"decrypt: {e!r}")
                    code, why_close = why()
                    log.info("noise %s 解密失败：%r close_code=%s reason=%r", peer, e, code, why_close)
                    return
                if f is None:
                    return
                yield f

        try:
            await self.session(NoiseSender(ch), hello, frames(), peer, public, via + "+noise", why, noise_pub=ch.remote_static, live=live, origin=origin)
        except ConnectionError as e:  # 同 h_ws：回写时对端已断
            log.info("noise %s 对端已断开，放弃回写：%r", peer, e)

    def _guest_protocol(self, hello: dict | None) -> dict | None:
        if not isinstance(hello, dict):
            return None
        artifacts = getattr(self.app, "artifacts", None)
        fn = getattr(artifacts, "guest_view_for_mode", None)
        return fn(hello.get("mode")) if callable(fn) else None

    async def _guest_view(self, ws, hello: dict, origin: trust.Origin, guest: dict) -> None:
        """只在已完成 Noise 握手的通道上读取一份获授权的访客产物，返回后立即断开。"""
        token = hello.get("token")
        mode = hello.get("mode")
        body = None
        if (set(hello) == {"type", "mode", "token"} and hello.get("type") == "hello"
                and isinstance(token, str) and guest["token_re"].fullmatch(token)):
            try:
                trust.admit(self.app, origin)
                # 与 artifact 原文读取同一条登记线程路径（jobs/bg 三档第 2 档）：
                # 不占 asyncio 默认线程池，也不增加 to_thread 棘轮计数。
                body = await self.app.job_manager.thread(self.app.artifacts.shared_guest_html, token,
                                                         kind="data_controls", name="artifact.read")
                if body and len(body) <= guest["max_bytes"]:
                    # A share may be revoked, deleted, or expire during the
                    # file read. Recheck the link and network policy before send.
                    trust.admit(self.app, origin)
                    html = body.decode("utf-8")
                else:
                    html = ""
            except (trust.Denied, OSError, UnicodeDecodeError, ValueError, KeyError):
                html = ""
        else:
            html = ""
        if html:
            await ws.send_json({"type": mode, "html": html})
            await ws.close(code=1000)
        else:
            await ws.send_json({"type": "error", "error": {"code": "not_found"}})
            await ws.close(code=4404)

    async def session(self, ws, hello: dict, frames, peer: str | None, public: bool, via: str, why=lambda: (None, None), *, noise_pub: bytes | None = None,
                      live: "Liveness | None" = None, origin: "trust.Origin | None" = None) -> None:
        """一条已收到 hello 的连接：鉴权 → hello_ok → 补推 + 实时推送 → 处理 req。ws 只用 send_json / send_str / close。"""
        t_hello_start = time.monotonic()  # hello 帧到手 → hello_ok 出门，这段是客户端看到的「连接建立」；超过阈值拆开记账（见下）
        t_hello_marks: dict[str, float] = {}
        if not isinstance(hello, dict):  # 合法 JSON 但不是对象（[1] / "hello" / 42）
            hello = {}
        if self._guest_protocol(hello) is not None:
            # The share visitor protocol is Noise-only. A plaintext WS hello
            # must never become an alternate way to read the report.
            await ws.send_json({"type": "error", "error": {"code": "not_found"}})
            await ws.close(code=4404)
            return
        if hello.get("type") != "hello":
            log.info("ws %s 拒绝：第一帧不是 hello", peer)
            await ws.send_json({"type": "error", "error": {"code": "bad_request", "message": "第一帧必须是 hello"}})
            await ws.close(code=4400)
            return
        from ..runtime import shutdown

        if shutdown.stopping():
            await ws.close(code=1001)
            return
        if hello.get("mode") == "bulk":  # 传输连接（X41）：只开隧道，不进下面的会话（不推事件、不收请求、不进在线设备）
            return await self.bulk_session(ws, hello, frames, peer, public, via, why, noise_pub=noise_pub, live=live, origin=origin)
        try:
            last = int(hello.get("last_seq") or 0)
        except (TypeError, ValueError):
            await ws.send_json({"type": "error", "error": {"code": "bad_request", "message": "last_seq 必须是整数"}})
            await ws.close(code=4400)
            return
        if origin is None:  # 中继虚拟连接没有 HTTP 请求，来源现建；h_ws / h_noise 带的是请求上读出来的
            origin = trust.conn_origin(peer, public, via)
        else:  # HTTP 的 Host / Origin 已在准入那一步查过；Noise 通道在 via 后面加了 +noise
            origin = dataclasses.replace(origin, host=None, via=via, via_noise=origin.via_noise or via.endswith("+noise"))
        try:  # 先准入再碰凭据：admit 只看来源、不依赖鉴权结果，而 claim、加入码是一次性的——「只局域网」拒掉的连接
            # （经中继 / 公网入口来的）不能先兑换加入码、建出设备、发「新设备加入」
            trust.admit(self.app, origin)
        except ControlReadBusy:
            await ws.send_json({"type": "error", "error": {"code": "busy", "message": "服务器忙，请稍后重试"}})
            await ws.close(1013)
            return
        except trust.Denied as e:
            await ws.send_json({"type": "error", "error": {"code": e.code, "message": e.message}})
            await ws.close(code=4403)
            return
        try:  # hello 里的凭据只在这里分派一次：形状不对（空 claim、null、整数）或两种凭据同时出现都直接拒，没有兜底登录
            credential = trust.parse_hello_credential(hello)
        except AuthError as e:
            log.info("ws %s 握手凭据不合法：%s", peer, e.code)
            await ws.send_json({"type": "error", "error": {"code": e.code, "message": str(e), **getattr(e, "extra", {})}})
            await ws.close(code=4401)
            return
        proto = hello.get("proto")
        proto = proto if isinstance(proto, int) and not isinstance(proto, bool) else 0
        if credential in ("claim", "pairing", "refresh", "device_secret") and noise_pub is not None:
            # 已能确定会消费凭据（claim / 加入码 / 刷新令牌 / 设备凭据）：通道 / 版本限制要在兑换前查完，老端不该先烧掉码、先旋转令牌再收到 client_too_old
            try:
                self.streams.check_hello(hello, str(hello.get("platform") or ""))
            except RpcError as exc:
                await ws.send_json({"type": "error", "error": exc.body()})
                await ws.close(code=4426 if exc.code == "client_too_old" else 4403)
                return
            if proto < MIN_CLIENT_PROTO:
                log.info("ws %s 拒绝：客户端协议 %s 低于最低 %s（凭据未消费）", peer, proto, MIN_CLIENT_PROTO)
                await ws.send_json({"type": "error", "error": {"code": "client_too_old", "message": "这个 App 版本太旧，连不上现在的 Familiar 服务器，请先把 App 升级到最新版",
                                                               "proto": PROTO, "min_proto": MIN_CLIENT_PROTO}})
                await ws.close(code=4426)
                return
        try:
            who, core_hello, claim_auth = trust.authenticate(self.app, hello, origin, noise_pub, credential)
        except ControlReadBusy:
            await ws.send_json({"type": "error", "error": {"code": "busy", "message": "服务器忙，请稍后重试"}})
            await ws.close(1013)
            return
        except AuthError as e:
            log.info("ws %s 鉴权失败：%s", peer, e.code)
            await ws.send_json({"type": "error", "error": {"code": e.code, "message": str(e), **getattr(e, "extra", {})}})
            await ws.close(code=4412 if e.code == "wrong_core" else 4401)
            return
        t_hello_marks["authenticate"] = (time.monotonic() - t_hello_start) * 1000
        if who.get("platform") != "core" and proto < MIN_CLIENT_PROTO:
            log.info("ws %s 拒绝：客户端协议 %s 低于最低 %s", peer, proto, MIN_CLIENT_PROTO)
            await ws.send_json({"type": "error", "error": {"code": "client_too_old", "message": "这个 App 版本太旧，连不上现在的 Familiar 服务器，请先把 App 升级到最新版",
                                                           "proto": PROTO, "min_proto": MIN_CLIENT_PROTO}})
            await ws.close(code=4426)
            return
        nid = who.get("node_id") or ""
        # 成功兑换后身份取自新签发的令牌，内部身份不进设备表。其余连接按原设备记录判断。
        device_exists = bool(nid and claim_auth and not who.get("internal"))
        conn = _RpcConn(self, ws, who)
        conn.lazy_widget_html = hello.get("lazy_widget_html") is True
        if isinstance(ws, NoiseSender) and via == "relay+noise" and conn.platform == "android":
            ws.ch.text_chunk_size = RELAY_ANDROID_TEXT_CHUNK
        conn.public = public
        tok = claim_auth.get("access_token") or (str(hello.get("access_token") or "") if credential == "token" else "")
        conn.token_hash = _h(tok) if tok.startswith("pat_") else ""  # 复查用（revalidate）；Core 互联的 pct_ 令牌另有身份校验
        build, route = hello_meta(hello)
        conn.origin = origin
        seen = origin.route
        conn.noise = noise_pub is not None
        conn.via = via
        if nid and not claim_auth:
            # 从鉴权通过到正式上线之间也要跟随令牌吊销；查询未完成的连接不算设备上线。
            self._auth_pending.add(conn)
            try:
                device = await self.db.control_read(self.app.auth.device, nid)
                if conn._closing or ws.closed:
                    return
                if device and device.get("removed_at"):
                    await self.close_removed(conn)
                    return
                device_exists = bool(device)
            except ControlReadBusy:
                if not conn._closing and not ws.closed:
                    await ws.send_json({"type": "error", "error": {"code": "busy", "message": "服务器忙，请稍后重试"}})
                    await ws.close(1013)
                return
            finally:
                self._auth_pending.discard(conn)
                if conn._closing or ws.closed:
                    await conn.stop()
        try:
            self.streams.check_hello(hello, conn.platform)
        except RpcError as exc:
            await ws.send_json({"type": "error", "error": exc.body()})
            await ws.close(code=4426 if exc.code == "client_too_old" else 4403)
            return
        # 同一台设备、同一种通道又连上来一条：它睡着的旧连接不会再醒（端已经换了连接），直接断掉，不等睡眠上限。
        # 按通道分：Mac 上原生层（Noise）和页面（明文 /v1/ws）各有一条连接、同一个 node_id，一条重连不该把另一条睡着的也断掉
        for old in self._node_conns(nid) if nid else []:
            if old.asleep and old.live is not None and old.noise == conn.noise:
                old.live.kill(asyncio.TimeoutError("replaced while asleep"))
        conn.hello_pending = True
        self.conns.add(conn)
        t_open = time.monotonic()
        bus = self.bus
        wake = bus.subscribe(wake=True)
        pump = tunnel = None
        reads: set[asyncio.Task] = set()
        try:
            if live is not None:
                conn.live = live
                def limits() -> tuple[float, int]:  # 每次判定前现取：policies/presence.toml 热改后下一拍就用上
                    r = presence.rule(conn.platform)
                    return float(r["pong_timeout_s"]), int(r["misses"])

                live.bind(conn.platform, lambda: self._conn_sleep(conn), lambda slept: self._conn_wake(conn, slept), limits)
            hello_data = None
            if conn.platform != "core" and (device_exists or claim_auth):
                # 「0 → 1 条醒着的连接」在循环线程上先判好：登记写要去工作线程做（见 _hello_register）
                first_awake = len(self._node_conns(nid, awake=True)) == 1
                # 端握手报设备时区：所在地跟着最近在用的设备，手机在线以手机为准（R3-29）
                # 必须等它做完再发 hello_ok：上线事件要带 seq 落在 hello_ok 之前（hello_ok.seq = 这条连接的起点，
                # 端从它之后补推）。等的是工作线程里的一笔提交，循环照常收发别的连接。
                hello_data = await self._hello_register(nid if device_exists else "", build, route, seen, hello.get("tz"), first_awake,
                                                        redeemed=bool(claim_auth))
            elif device_exists:
                await self._device_presence(nid, "connected", known=True)
            t_hello_marks["register"] = (time.monotonic() - t_hello_start) * 1000 - sum(t_hello_marks.values())
            log.info("ws 连接 %s node=%s platform=%s build=%s route=%s seen=%s via=%s", peer, nid, conn.platform, build or "-", route or "-", seen or "-", via)
            if route and seen and route != seen:
                log.warning("ws 路线不一致 node=%s 端报 %s，Core 看到 %s（via=%s）", nid, route, seen, via)
            try:
                if hello_data is None:
                    hello_data = await hello_prefetch(self.app, include_parts=conn.platform != "core")
            except ControlReadBusy:
                try:
                    await conn.send({"type": "error", "error": {"code": "busy", "message": "服务器忙，请稍后重试"}})
                    await conn.close(1013)
                except (ConnectionError, RuntimeError):
                    pass
                return
            if conn._closing or ws.closed:
                return
            # 活跃流与补推起点一起交给端，登记写和读快照期间新开始的流也要列出。
            stream_hello = self.streams.connect(conn, hello)
            epoch, cur = hello_data["cursor"]
            # 不补推、让客户端全量重拉（hello_ok.reset + reset_reason）：数据重建（端带的 epoch 不是现在的）、客户端 seq 比 Core 还大（seq 回退），
            # 或者落后超过补推上限（replay_max）——只补最后一段等于悄悄缺了中间，契约是不丢
            # 「新客户端，从现在开始」只认没带 epoch 且 last_seq ≤ 0：带了当前 epoch 的 0 是「连上过、还没收到过事件」，要从 0 之后补推（契约「续推」）
            fresh = not hello.get("epoch") and last <= 0
            why_reset = ("epoch" if hello.get("epoch") and hello["epoch"] != epoch else "seq" if last > cur
                         else "gap" if not fresh and cur - last > self.cfg.replay_max else "")
            reset = bool(why_reset)
            if conn.platform == "core":  # Familiar 互联的对端：只要身份握手那几个字段
                hello_ok = {"type": "hello_ok", "core_id": self.cfg.core_id, "role": self.cfg.core_role, "epoch": epoch, "seq": cur, **core_hello}
                soul_seq = 0
            else:  # 连接本身的字段在这里，其余各段由 entry_parts.HELLO 登记的域各自交
                base = {"type": "hello_ok", "core_id": self.cfg.core_id, "role": self.cfg.core_role, "epoch": epoch, "seq": cur,
                        "proto": PROTO, "min_proto": MIN_CLIENT_PROTO, "started_at": self.started_at,
                        **stream_hello, **({"reset": True, "reset_reason": why_reset} if reset else {}),
                        "now_ms": int(now() * 1000)}  # Core 的钟：端上记下和本机钟的差，「10 分钟内的事件才弹」按 Core 钟算（G-C8-07）
                parts: dict[str, float] = {}
                with prefetch_scope(hello_data):
                    hello_ok = HELLO.merge(self.app, Who(origin=origin, authed=True, platform=conn.platform, claim_auth=claim_auth), base, timer=parts)
                t_hello_marks["merge"] = sum(parts.values())
                for name, ms in sorted(parts.items(), key=lambda kv: -kv[1])[:4]:  # 只留最慢的几段：日志一眼能指到账
                    t_hello_marks["merge." + name] = ms
                soul_seq = hello_ok["soul"]["seq"]
            t_send = time.monotonic()
            try:
                await conn.send(hello_ok)
            except ConnectionError:
                return  # 握手期间已断开，无需再启动补推或接收请求。
            conn.hello_pending = False
            t_hello_marks["send"] = (time.monotonic() - t_send) * 1000
            total_hello_ms = (time.monotonic() - t_hello_start) * 1000
            if total_hello_ms >= HELLO_SLOW_MS:  # 握手慢到端上会察觉：把这段拆开记一行，运维不必再靠猜
                log.info("ws 握手慢 node=%s 共 %.0fms：%s", nid, total_hello_ms,
                         ", ".join(f"{k}={v:.0f}ms" for k, v in sorted(t_hello_marks.items(), key=lambda kv: -kv[1])))
            else:
                log.debug("ws 握手 node=%s %.0fms：%s", nid, total_hello_ms, t_hello_marks)
            start = cur if (fresh or reset) else max(last, 0)
            if reset:
                log.info("ws %s node=%s 全量重拉（%s）：端 last_seq=%s Core seq=%s", peer, nid, why_reset, last, cur)
            pump = asyncio.create_task(self._pump_core(conn) if conn.platform == "core" else self._pump(conn, wake, start, soul_seq=soul_seq))
            if isinstance(ws, NoiseSender):  # Noise 连接：通道里的 HTTP 流（tunnel.py）
                from ..mesh.tunnel import Tunnel

                tunnel = Tunnel(self, ws.ch, public)
            async for kind, data in frames:
                if kind == "stream":
                    conn.last_seen = time.time()
                    if tunnel is not None:
                        await tunnel.feed(data)
                    continue
                if kind == "binary":  # 语音上行 PCM（pam.voice.rpc.on_binary）
                    conn.last_seen = time.time()
                    if voice_binary(conn, data):
                        await conn.send({"type": "voice.error", "error": {"code": "bad_frame"}})
                    continue
                conn.last_seen = time.time()
                try:
                    frame = json.loads(data)
                except json.JSONDecodeError:
                    await conn.send({"type": "error", "error": {"code": "bad_request", "message": "帧不是 JSON"}})
                    continue
                if not isinstance(frame, dict):
                    await conn.send({"type": "error", "error": {"code": "bad_request", "message": "帧必须是 JSON 对象"}})
                    continue
                t = frame.get("type")
                if t == "ping":
                    pong = {"type": "pong"}
                    probe_id = frame.get("probe_id")
                    if type(probe_id) is int and 0 < probe_id <= 9_007_199_254_740_991:
                        pong["probe_id"] = probe_id
                    await conn.send(pong)
                elif t == "req":
                    if frame.get("method") == "client.cancel":
                        # 连接控制不排在业务请求后面，沿用 call_text 的身份及参数检查。
                        await self._handle(conn, frame)
                        continue
                    seq = self._admit_req(conn, frame)
                    task = self.background(self._handle(conn, frame, seq)) if seq is not None else None
                    if task is None:
                        if seq is not None:
                            conn.inflight.pop(seq, None)
                        await conn.send({"type": "res", "id": frame.get("id"), "ok": False, "error": {"code": "overloaded", "message": "请求过多"}})
                    else:
                        conn.track(frame.get("id"), seq, task)
                        if (route := self.rpc.route(str(frame.get("method", "")))) and route.kind == "read":
                            # 客户端离开时只撤销它自己的读取。已接收的写入和流由各自的属主继续执行。
                            reads.add(task)
                            task.add_done_callback(reads.discard)
                else:
                    await conn.send({"type": "error", "error": {"code": "bad_request", "message": f"未知帧类型 {t}"}})
        finally:
            # close_code：1000 正常 / 1001 端离开 / 1006 异常断开（无关闭帧，多为网络中断或心跳超时）
            code, exc = why()
            log.info("ws 断开 %s node=%s close_code=%s exc=%r 时长 %.0fs", peer, who.get("node_id"), code, exc, time.monotonic() - t_open)
            if conn.inflight:  # 没回包就断线：事后能证明 Core 收到过这些请求、等了多久（端上看到的是「超时」）
                t_gone = time.monotonic()
                pending = sorted(conn.inflight.values(), key=lambda v: v[1])
                log.warning("ws 断开时还有 %d 个请求没回包 %s close_code=%s：%s", len(pending), conn_tag(conn), code,
                            ", ".join(f"{m}（已等 {t_gone - t0:.1f}s）" for m, t0 in pending[:8]) + (" …" if len(pending) > 8 else ""))
            conn._closing = True  # 晚到的写请求回包不能在 stop 后重新拉起写协程。
            conn.inflight.clear()
            if pump is not None:
                reads.add(pump)
            for task in reads:
                task.cancel()
            if conn in self.streams.connections:
                self.streams.disconnect(conn)
            self.conns.discard(conn)  # 先出名册再收尾：收尾里的 await 不能让已断开的连接还算在线
            bus.unsubscribe(wake)
            for nid in conn.node_ids:  # 睡着的连接已经不在在线名单里：这里把「没响应」的记号和还留在它上面等结果的命令收掉（先于下面的 await：连接出名册后马上就得是离线）
                self.app.nodes.detach(nid, conn.send)
            presence_task = None
            if not conn.asleep and device_exists:  # 睡着时已经按离线报过（_conn_sleep）
                presence_task = self._device_presence(who["node_id"], "disconnected", known=True)
            try:
                await voice_close(conn)  # 先释放这条连接上的听写 / TTS / 通话，不被后续可能取消的 await 打断
                if tunnel is not None:
                    await tunnel.close()
                if presence_task is not None:
                    await asyncio.shield(presence_task)  # 连接关闭取消 handler 时不打断已入队的离线落库
                if reads:
                    await asyncio.gather(*reads, return_exceptions=True)
                if not conn.ws.closed:
                    await conn.flush(1.0)  # 对端还在：队里已有的帧（握手回包、最后的错误帧）让写协程写完再收尾
            finally:
                await conn.stop()

    async def _handle(self, conn: Conn, frame: dict, seq: int | None = None) -> None:
        rid = frame.get("id")
        method = str(frame.get("method", ""))
        t0 = time.monotonic()
        if seq is None:  # 没经过 _admit（直接调用）：这里补记
            conn._rpc_seq += 1
            seq = conn._rpc_seq
            conn.inflight[seq] = (method, t0)
        else:
            t0 = conn.inflight.get(seq, (method, t0))[1]
        log.debug("rpc 到达 %s %s id=%s 在途 %d", method, conn_tag(conn), rid, len(conn.inflight))  # debug：高频方法不刷 info；要查「Core 收没收到」时开 debug
        params = frame.get("params")
        text: str | None = None
        try:
            if params is not None and not isinstance(params, dict):
                raise RpcError("bad_request", "params 必须是 JSON 对象")
            try:  # \ud800 这类孤立代理字符能过 json.loads，但写 SQLite / 文件时才炸（回合已在后台开跑）
                json.dumps(params, ensure_ascii=False).encode("utf-8")
            except UnicodeEncodeError:
                raise RpcError("bad_request", "params 含非法 Unicode（孤立代理字符）") from None
            result, text = await self.rpc.call_text(method, params or {}, conn)
            # 原生壳的 hello 先于 Web 阅读器启动。只接受本连接通过身份校验的显式渲染声明。
            if method == "client.register_capabilities" and params:
                rendering = (params.get("capabilities") or {}).get("rendering")
                if isinstance(rendering, dict) and rendering.get("lazy_widget_html") is True:
                    conn.lazy_widget_html = True
            res: dict[str, Any] = {"type": "res", "id": rid, "ok": True, "result": result}
        except RpcError as e:
            log.info("rpc %s -> %s %s [%s]", method, e.code, e.body(), caller_tag(conn, params))  # 线上 not_found 归类：带上谁、哪个会话
            res = {"type": "res", "id": rid, "ok": False, "error": e.body()}
        except Exception:  # noqa: BLE001  RPC 内部错误回给端的唯一出口：rpc.internal_failure 只回统一人话 + 编号，异常原文只进日志
            res = {"type": "res", "id": rid, "ok": False, "error": internal_failure(self.app, method, conn, params)}
        finally:
            pending = conn.inflight.pop(seq, None)
        if pending is None:  # 已撤销或断线，业务即使捕获取消并返回也不再发包。
            return
        try:
            if text is not None:  # 量体积时已经序列化过的结果：直接拼进回包帧，不序列化第二遍
                await conn.send_text('{"type": "res", "id": %s, "ok": true, "result": %s}' % (json.dumps(rid, ensure_ascii=False, default=str), text))
            else:
                await conn.send(res)
        except ConnectionError:
            log.warning("rpc 回包没送出（对端已断）：%s 用了 %d ms %s", method, (time.monotonic() - t0) * 1000, conn_tag(conn))

    async def _pump_core(self, conn: Conn) -> None:
        sent = {}
        node_id = conn.who["node_id"]
        try:
            while self.app.hybrid.enabled:
                try:
                    rows = await self.db.control_read(
                        self.db.all, "SELECT * FROM remote_outbox WHERE origin_core=? ORDER BY rc_id,seq", (node_id,))
                except ControlReadBusy:
                    await asyncio.sleep(0.2)
                    continue
                for row in rows:
                    if row["seq"] > sent.get(row["rc_id"], 0):
                        await conn.room()
                        await conn.send(json.loads(row["payload"]))
                        sent[row["rc_id"]] = row["seq"]
                await asyncio.sleep(0.2)
        except (ConnectionError, RuntimeError):
            return

    async def _pump(self, conn: Conn, wake: asyncio.Queue, seq: int, soul_seq: int = 0) -> None:
        """按 seq 从 events 表推送；bus 事件只当唤醒信号，1 s 兜底轮询其他进程写的事件。seq <= soul_seq 的 soul.state 不补推（hello_ok.soul 已带当前状态）。"""
        bus = self.bus
        db = getattr(self, "db", None) or bus.db
        try:
            while True:
                # 补推查询一律走受控线程：首轮也不存在「先同步、慢了再迁移」的窗口，慢查询不会把事件循环拖住。
                # 每轮只排一个读取（await 完再进下一批），一个连接不会堆积多个受控读取；忙时保留 seq 重试，不漏序。
                try:
                    batch = await db.control_read(bus.since, seq, BATCH)
                except ControlReadBusy:
                    await asyncio.sleep(0.05)
                    continue
                for ev in batch:
                    seq = ev["seq"]
                    if ev["event"].startswith(("tool.", "session.")):
                        continue  # 专用Core帧从不进入普通客户端事件流。
                    if ev["event"] == EVENT_IN:
                        continue  # 观察入库事件只给 Core 内部订阅者用，端上没人收；历史回读时一天十几万条，不往每台设备推
                    if ev["event"] == SOUL_STATE and seq <= soul_seq:
                        continue
                    await conn.room()  # 补推很多帧时跟着写协程的节奏：队列过半就等，别一口气灌满
                    if ev["event"] == DELTA_PRESENTATION and getattr(conn, "lazy_widget_html", False):
                        ev = {**ev, "payload": lazy_widget_card(ev["payload"])}
                    await conn.send(ev)
                    await self.streams.flush(conn, seq)
                await self.streams.flush(conn, seq)
                if len(batch) == BATCH:
                    await asyncio.sleep(0)  # send_str 缓冲没满时不让出循环：大量补推时每批让一次，别的连接不被饿住
                    continue
                try:
                    await self.streams.wait(conn, wake)
                except asyncio.TimeoutError:
                    pass
                while not wake.empty():
                    wake.get_nowait()
        except (ConnectionError, RuntimeError):
            return  # 连接已关


def resolve_web_dir(app: "App", web_dir: str | None) -> Path:
    raw = web_dir or app.cfg.web_dir
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = respath.repo_root() / p  # 仓库根（core/src/pam -> 仓库）
    # 配置写 web 根（仓库里这样：源码 web/、构建产物 web/dist）还是直接写产物目录都能用：有 dist/index.html 就用 dist。
    # 打包后布局是 Core/web（产物直接落在那里，没有 dist），落到 else 照旧
    dist = p / "dist"
    return dist if (dist / "index.html").is_file() else p


def log_sandbox_off() -> None:
    if off := procs.sandbox_off():
        log.warning("沙箱已关：%s（环境变量关掉的，命令和浏览器少了这层保护）", "、".join(off))


async def serve(app: "App", hosts: list[str], port: int, web_dir: Path, stop: asyncio.Event | None = None, scheduler: bool = True,
                ready: "Callable[[], None] | None" = None, restart: "Callable[[], None] | None" = None) -> None:
    """ready：端口都开好后调一次（cli.cmd_serve 用它把本机回环口令写进 core.json）。
    restart：Core 自己要计划内重启时调（cli.cmd_serve 给它收到 SIGTERM 时的同一个处理）；不给就只 set stop。"""
    for h in hosts:
        check_host(h)
    stop = stop or asyncio.Event()
    await lifecycle.start(app, lifecycle.Ctx(stop=stop, serving=True, hosts=tuple(hosts), port=port, web_dir=web_dir, scheduler=scheduler, ready=ready, restart=restart))
    try:
        await stop.wait()
    finally:
        shutdown.begin()  # 不经信号关停（测试、restart 回调）也从这里起算预算
        await lifecycle.stop(app, shutdown.remaining())


def wire_gateway(gw: Gateway) -> None:
    app = gw.app
    app.hybrid.gateway = gw
    app.bus.observe(gw._local_event)
    app.nodes.prober = gw.probe_node  # 要用一台没响应的设备时先试一次（nodes.rouse）
    app.auth.revoked_hooks.append(gw._on_revoked)


def _build(app: "App", ctx: lifecycle.Ctx) -> None:
    ctx.gw = Gateway(app, ctx.web_dir)


async def _open_runner(app: "App", ctx: lifecycle.Ctx) -> None:
    # shutdown_timeout：cleanup 等在途请求 / 连接收尾的上限（aiohttp 默认 60 s）。WS 已在 farewell 里先关掉，这里只等普通 HTTP 请求，兜底 3 s 后取消
    ctx.runner = web.AppRunner(ctx.gw.make_app(), access_log=logging.getLogger("pam.http"), access_log_class=ErrorAccessLogger, shutdown_timeout=RUNNER_SHUTDOWN_S)
    await ctx.runner.setup()


async def _start_site(runner: web.AppRunner, host: str, port: int) -> "web.TCPSite | None":
    """回环地址绑不上照常抛错（Core 自己都连不上，起来也没用）；其它地址（tailnet / 局域网）
    不在本机网卡上（Tailscale 掉登录、网卡没起来）只告警跳过，返回 None，不连累 127.0.0.1 和其它地址。端口被占仍抛错。
    返回 site 本身：动态局域网监听（LanSites）要在地址消失时能停掉它。"""
    is_loopback_literal = host == "::1" or host.startswith("127.")
    if not is_loopback_literal and not _address_on_interface(host):
        log.warning("pam serve：%s 不在本机网卡上，跳过这个地址；其它地址照常监听。"
                    "tailnet 地址请检查 tailscale status，恢复后重启 pam-core 才会补上", host)
        return None
    site = web.TCPSite(runner, host, port, backlog=LISTEN_BACKLOG)
    await site.start()
    return site


def _address_on_interface(host: str) -> bool:
    """用端口 0 试绑一次：只有 EADDRNOTAVAIL 算「地址不在网卡上」。asyncio 的 create_server 会把这个 errno 包成无 errno 的 OSError，所以要先单独探。"""
    family = socket.AF_INET6 if ipaddress.ip_address(host).version == 6 else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as probe_socket:
        try:
            probe_socket.bind((host, 0))
        except OSError as error:
            if error.errno == errno.EADDRNOTAVAIL:
                return False
            raise
    return True


async def _open_sites(app: "App", ctx: lifecycle.Ctx) -> None:
    started = {h: await _start_site(ctx.runner, h, ctx.port) for h in ctx.hosts}
    ctx.hosts = tuple(h for h in ctx.hosts if started.get(h) is not None)
    live = list(ctx.hosts)
    if "127.0.0.1" not in ctx.hosts:  # Noise 通道里的 HTTP（tunnel.py）转给本机 127.0.0.1:<port>
        await web.TCPSite(ctx.runner, "127.0.0.1", ctx.port, backlog=LISTEN_BACKLOG).start()
        live.append("127.0.0.1")
    # 实际在监听的集合：名册（auth.roster）优先读它。配置里写着、但这台机器上绑不上的地址（tailnet 掉登录、换网后网卡没了）
    # 已经从监听集合里剔掉——名册要是照 cfg.gw_hosts 念，换网后就会永久留一条连不上的入口，手机挨个试到它必失败。
    app.gw_live_hosts = tuple(live)
    if app.cfg.internet_url:  # 公网入口：隧道只接 127.0.0.1:internet_port，这个端口上的请求按公网处理
        await web.TCPSite(ctx.runner, "127.0.0.1", app.cfg.internet_port, backlog=LISTEN_BACKLOG).start()
        log.info("pam serve：公网入口 %s → 127.0.0.1:%s（不免登录）", app.cfg.internet_url, app.cfg.internet_port)
    log.info("pam serve：%s 端口 %s，web=%s", list(ctx.hosts), ctx.port, ctx.web_dir)
    if test_sandbox.no_web():
        # 评测沙箱：静态站点不挂（GET / 回 503 + 原因，不重试）。非测试模式这一行不进（no_web() 恒 False）。
        log.warning("pam serve：web 静态站点没挂（%s=1，评测沙箱不需要 UI）；GET / 回 %s：%s",
                    test_sandbox.NO_WEB_ENV, test_sandbox.WEB_UNAVAILABLE_STATUS, test_sandbox.tool_reason("web UI"))


def _ready(app: "App", ctx: lifecycle.Ctx) -> None:
    log_sandbox_off()
    if ctx.ready:
        ctx.ready()


def services() -> "list[Service]":
    from ..base.lifecycle import Service

    def revalidate(app: "App", ctx: lifecycle.Ctx) -> None:
        app.job_manager.loop("token_revalidate", ctx.gw._revalidate_beat, every_s=REVALIDATE_S, first_delay_s=REVALIDATE_S, stop=ctx.stop)

    async def lan_watch(app: "App", ctx: lifecycle.Ctx) -> None:
        """局域网动态监听（[gateway] lan_auto）：先同步打第一拍，再交给 15 秒一次的拍式循环。
        首拍必须落在 gateway.ready 之前**做完**：冷启的头一秒里 devices.pairing.create 读的就是 app.lan_hosts，
        晚一拍（原来的 first_delay_s=1.0）那一秒内名册里还没有局域网入口，端上会短暂看到 no_reachable_entry。
        只在这里做首拍、循环的 first_delay_s 用 LAN_CHECK_S，所以不会连打两拍；sync 本身幂等（地址已在
        self.sites 里就跳过、`fixed` 里的地址不重复绑），两处都调也不会多开一个 TCPSite。
        首拍失败只记一行：这一拍按没有私网地址处理，15 秒后的下一拍照常补上，不影响 127.0.0.1 那条监听、
        也不该让 Core 起不来。"""

        async def beat() -> list[str]:
            """一拍：探测现在的私网地址、启停对应的 TCPSite、更新 app.lan_hosts。"""
            return await ctx.gw.lan.sync(ctx.runner, ctx.port, fixed=ctx.hosts)

        with best_effort("首拍局域网探测失败时这一拍按没有私网地址处理，下一拍照常补；127.0.0.1 那条监听早就绑好了", log):
            await beat()
        app.job_manager.loop("lan_listener", beat,
                             every_s=lan_listener.LAN_CHECK_S, first_delay_s=lan_listener.LAN_CHECK_S, stop=ctx.stop)

    async def _close_runner(app: "App", ctx: lifecycle.Ctx) -> None:
        try:
            if getattr(ctx, "gw", None) is not None:
                await ctx.gw.close_all(timeout_s=1.0)
        finally:
            await ctx.runner.cleanup()

    o = "U25-entry-shell"
    return [Service("gateway.build", o, "listen", _build, needs_gateway=True),
            Service("gateway.wire", o, "listen", lambda app, ctx: wire_gateway(ctx.gw), after=("gateway.build",), needs_gateway=True),
            Service("gateway.runner", o, "listen", _open_runner, after=("gateway.wire", "browser.attach"), stop=_close_runner, stop_timeout_s=RUNNER_SHUTDOWN_S + 3.0, needs_gateway=True),
            Service("gateway.token_revalidate", o, "listen", revalidate, after=("gateway.runner",), kind="loop", needs_gateway=True),
            Service("gateway.sites", o, "listen", _open_sites, after=("gateway.runner", "hybrid.start", "gateway.token_revalidate", "freeze.resume"), needs_gateway=True),
            Service("gateway.lan", o, "listen", lan_watch, after=("gateway.sites",), kind="loop",   # oss-scan: allow internal-host
                    stop=lambda app, ctx: ctx.gw.lan.close(), stop_timeout_s=3.0, needs_gateway=True),
            Service("gateway.ready", o, "listen", _ready, after=("gateway.sites", "gateway.lan"), needs_gateway=True),  # lan 首拍必须先落定，ready 之后的名册才有局域网入口   # oss-scan: allow internal-host
            Service("gateway.farewell", o, "resume", stop=farewell, after=("procs.stop",), stop_timeout_s=5.0, needs_gateway=True)]
