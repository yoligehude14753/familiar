# 入口层上限（M58）：数值来自 prompts/policies/gateway.toml（按文件修改时间热读），这里只做三件事：
#   ① limits()：把策略读成一个不可变的小对象；route_limits()：一个方法的 (超时秒, 回包字节上限)，Route 上没写的用 kind 的默认值，0 = 不设；
#   ② note()：某条上限被碰到时记一次计数（STATS，进 /v1/health 带令牌可见的 limits 段）并记日志；
#   ③ 日志节流用 aiolimiter（每类超限每 10 秒最多 log_burst 条）；「同时多少个」类的上限（每条连接在途、方法 max_inflight、后台任务总数）是并发数，
#      由调用处用计数判断，不走限流器。
# 传输连接（X41，第二条加密连接，只走大文件的隧道流）的预算单独一段 [bulk]（bulk()）和 [relay]（relay_queue()）：聊天连接的上限不受它影响。
# 上限一律真拦（M60 删了过渡开关 enforce）：超时、回包过大、方法并发、连接在途、发送队列、后台任务总数、隧道流空闲。
# 底座层：只依赖 design / rpc_base，不 import 网关与各域。
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from . import design
from .rpc_base import Route

try:
    from aiolimiter import AsyncLimiter
except ImportError:  # pragma: no cover  依赖没装时日志不节流，其它照常
    AsyncLimiter = None  # type: ignore[assignment,misc]

log = logging.getLogger("pam.limits")
POLICY = "gateway"
LOG_WINDOW_S = 10.0
CODES = ("timeout", "too_large", "overloaded")  # 三个新的错误码：端上按「可以稍后重试」处理（proto/CONTRACT.md 通用错误）


@dataclass(frozen=True)
class Limits:
    conn_max_inflight: int
    background_max: int
    send_queue_max: int
    send_timeout_s: float
    stream_idle_s: float
    shrink_default_limit: int
    log_burst: int


def limits() -> Limits:
    p = design.policy(POLICY)
    return Limits(
        conn_max_inflight=max(1, int(p.get("limits.conn_max_inflight", 100))),
        background_max=max(1, int(p.get("limits.background_max", 512))),
        send_queue_max=max(1, int(p.get("limits.send_queue_max", 2000))),
        send_timeout_s=max(0.0, float(p.get("limits.send_timeout_s", 30))),
        stream_idle_s=max(0.0, float(p.get("limits.stream_idle_s", 300))),
        shrink_default_limit=max(2, int(p.get("limits.shrink_default_limit", 50))),
        log_burst=max(1, int(p.get("limits.log_burst", 5))))


@dataclass(frozen=True)
class Bulk:
    ticket_ttl_s: float     # 票据有效期
    idle_s: float           # 传输连接空闲（没有流、没有帧）多久自动关
    window: int             # 隧道每条流领先未确认的字节上限（聊天连接是 tunnel.WINDOW）
    max_streams: int        # 一条传输连接上同时开几条流
    req_buf: int            # 一条流上请求体最多攒多少字节
    conn_max: int           # 同时开着几条传输连接（和聊天连接分开数）
    tickets_max: int        # 一台设备手里最多几张没用的票据


def bulk() -> Bulk:
    p = design.policy(POLICY)
    mb = 1024 * 1024
    return Bulk(
        ticket_ttl_s=max(1.0, float(p.get("bulk.ticket_ttl_s", 60))),
        idle_s=max(1.0, float(p.get("bulk.idle_s", 60))),
        window=max(64 * 1024, int(float(p.get("bulk.window_mb", 4)) * mb)),
        max_streams=max(1, int(p.get("bulk.max_streams", 8))),
        req_buf=max(mb, int(float(p.get("bulk.req_buf_mb", 64)) * mb)),
        conn_max=max(1, int(p.get("bulk.conn_max", 16))),
        tickets_max=max(1, int(p.get("bulk.tickets_max", 8))))


def relay_queue(bulk_conn: bool) -> int:
    """中继虚拟连接的入站队列上限（帧数）：聊天连接和传输连接各一个数，满了断开那一条（端重连 / 续传）。"""
    p = design.policy(POLICY)
    return max(1, int(p.get("relay.bulk_queue_max" if bulk_conn else "relay.chat_queue_max", 1024 if bulk_conn else 256)))


def kind_limits(kind: str) -> tuple[float, int]:
    p = design.policy(POLICY)
    return float(p.get(f"kind.{kind}.timeout_s", 0.0)), int(p.get(f"kind.{kind}.max_resp_bytes", 0))


def route_limits(route: "Route | None") -> tuple[float, int]:
    """(timeout_s, max_resp_bytes)；0 = 不设。顺序：Route 上写的 > gateway.toml [method."方法名"] > [kind.<kind>] 默认。"""
    if route is None:
        return 0.0, 0
    kt, kb = kind_limits(route.kind)
    mt = design.policy(POLICY).data.get("method", {}).get(route.name, {})
    if "timeout_s" in mt:
        kt = float(mt["timeout_s"])
    if "max_resp_bytes" in mt:
        kb = int(mt["max_resp_bytes"])
    return (kt if route.timeout_s is None else float(route.timeout_s),
            kb if route.max_resp_bytes is None else int(route.max_resp_bytes))


class Stats:
    """进程内计数：每类上限真拦了几次（seen）。"""

    def __init__(self) -> None:
        self.seen: dict[str, int] = {}

    def hit(self, name: str) -> None:
        self.seen[name] = self.seen.get(name, 0) + 1

    def snapshot(self) -> dict:
        return {"seen": dict(self.seen)}

    def reset(self) -> None:
        self.seen.clear()


STATS = Stats()
_throttles: dict[str, tuple[asyncio.AbstractEventLoop, "AsyncLimiter"]] = {}
_pending: set["asyncio.Task"] = set()


async def _log_throttled(name: str, burst: int, msg: str) -> None:
    lim = None
    if AsyncLimiter is not None:
        loop = asyncio.get_running_loop()
        hit = _throttles.get(name)
        if hit is None or hit[0] is not loop or hit[1].max_rate != burst:  # 限流器按事件循环各建一个
            hit = _throttles[name] = (loop, AsyncLimiter(burst, LOG_WINDOW_S))
        lim = hit[1]
    if lim is not None:
        if not lim.has_capacity(1):
            return
        await lim.acquire(1)  # 有余量时不会挂起：检查和扣减之间没有让出
    log.warning("%s", msg)


def note(name: str, msg: str) -> None:
    """记一次：计数立刻加，日志按类节流（有事件循环时走 aiolimiter，没有就直接记）。"""
    STATS.hit(name)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        log.warning("%s", msg)
        return
    t = loop.create_task(_log_throttled(name, limits().log_burst, msg))
    _pending.add(t)
    t.add_done_callback(_pending.discard)
