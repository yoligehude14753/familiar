# 网关 WS 连接的存活判定（替掉 aiohttp 自带的 heartbeat）：空闲 interval 秒发协议级 PING，pong_timeout 秒内任何入站帧都算活着。
# 连着 misses 次没回音才算数（一次没回音马上再发一次）。没回音时分两种端：
# - 会被系统挂起的端（SLEEPY：手机、Mac）：进程被冻结 / 机器睡眠 / 机器太忙时回不了 PONG，但 TCP 还在。不关连接，记成「睡眠」（没响应）：
#   on_sleep 把它当不可用（节点命令不再发给它、设备页显示离线），PING 照发（保住 NAT 和反代的空闲计时）；
#   一收到帧就 on_wake 接着用同一条连接，端上不用重连。睡过 sleep_max 秒才关。要用这台设备时 probe() 立刻补发一次 PING、等它回音。
#   2026-11-11 线上：HyperOS 在 Familiar 退后台 3 秒后冻结进程，Core 10 秒收不到 PONG 就断，用户每次点开都先看到重连。
#   2026-11-12 线上：一台负载很高的 Mac 一天被判睡 45 次（一次没回音就判），机器其实一直开着：门槛改成按平台、可热改（policies/presence.toml）。
# - 其余端（web、测试脚本）：照旧关连接，reason 记 TimeoutError（网关日志 exc= 里看得到）。
# 用法：live = Liveness(ws.ping, 断开底层连接的函数, interval, pong_timeout, sleep_max)；每收到一帧 live.rx()；
#       会话认出平台后 live.bind(platform, on_sleep, on_wake, limits)；task = asyncio.create_task(live.run())，连接结束 task.cancel()。
#       limits() -> (每次等回音的秒数，0 = 用构造时的；连着几次没回音才算)，每次判定前现取，所以能热改；不给就是一次。
#       时钟可注入（单测用假时钟）。abort 直接断 TCP、不写关闭帧：对端多半已经不读了，写关闭帧会卡在发送缓冲上。
from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable

SLEEPY = frozenset({"android", "ios", "macos"})


class Liveness:
    def __init__(self, ping: Callable[[], Awaitable[None]], abort: Callable[[], None], interval: float, pong_timeout: float = 0,
                 sleep_max: float = 0, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        self._ping, self._abort = ping, abort
        self.interval = interval
        self.pong_timeout = pong_timeout if pong_timeout > 0 else interval
        self.sleep_max = sleep_max
        self.clock, self._sleep = clock, sleep
        self.last_rx = clock()
        self.asleep_since: float | None = None
        self.sleepy = False
        self.reason: BaseException | None = None  # 由存活判定关掉连接时的原因（日志用）
        self.missed = 0  # 连着几次 PING 没回音
        self._on_sleep: Callable[[], None] | None = None
        self._on_wake: Callable[[float], None] | None = None
        self._limits: Callable[[], tuple[float, int]] | None = None
        self._woke = asyncio.Event()

    def bind(self, platform: str, on_sleep: Callable[[], None], on_wake: Callable[[float], None],
             limits: Callable[[], tuple[float, int]] | None = None) -> None:
        self.sleepy = self.sleep_max > 0 and platform in SLEEPY
        self._on_sleep, self._on_wake, self._limits = on_sleep, on_wake, limits

    def limits(self) -> tuple[float, int]:
        """(每次等回音多久, 连着几次没回音才算)：现取，热改的值下一次判定就用上。"""
        timeout, misses = self._limits() if self._limits else (0, 1)
        return (timeout if timeout > 0 else self.pong_timeout), max(1, int(misses))

    @property
    def asleep(self) -> bool:
        return self.asleep_since is not None

    def rx(self) -> None:
        """收到任何帧（含 PING / PONG）。"""
        self.last_rx = self.clock()
        self.missed = 0
        if self.asleep_since is not None:
            slept, self.asleep_since = self.last_rx - self.asleep_since, None
            if self._on_wake:
                self._on_wake(slept)
            self._woke.set()

    async def probe(self, wait_s: float) -> bool:
        """要用这台设备、而它正记着「睡眠」：不等下一拍，立刻补发一次 PING，wait_s 秒内收到任何一帧就算醒了（返回 True）。"""
        if self.asleep_since is None:
            return True
        self._woke.clear()
        try:
            async with asyncio.timeout(wait_s):
                await self._ping()
                await self._woke.wait()
        except (TimeoutError, ConnectionError, RuntimeError):
            pass
        return self.asleep_since is None

    async def run(self) -> None:
        while True:
            idle = self.clock() - self.last_rx
            if idle < self.interval:
                await self._sleep(self.interval - idle)
                continue
            timeout, misses = self.limits()
            sent = self.clock()
            try:  # 对端不读、发送缓冲满了时 ping 会卡在 drain 上：限时，卡住等同没回音
                await asyncio.wait_for(self._ping(), timeout)
            except (ConnectionError, RuntimeError):  # 对端已断：收帧那边会看到 EOF，照常收尾
                return
            except asyncio.TimeoutError:
                pass
            else:
                await self._sleep(timeout)
            if self.last_rx >= sent:
                continue
            self.missed += 1
            if self.missed < misses and self.asleep_since is None:
                continue  # 还没到门槛：马上再发一次
            silent = self.clock() - self.last_rx
            if self.sleepy and silent < self.sleep_max:
                if self.asleep_since is None:
                    self.asleep_since = self.clock()
                    if self._on_sleep:
                        self._on_sleep()
                continue  # 睡着期间每 timeout 秒再发一次 PING
            what = (f"asleep for {silent:.0f} seconds" if self.sleepy
                    else f"No PONG received after {timeout:g} seconds" + (f" x{misses}" if misses > 1 else ""))
            self.kill(asyncio.TimeoutError(what))
            return

    def kill(self, reason: BaseException) -> None:
        """由存活判定断开连接：收帧循环随之结束。"""
        self.reason = reason
        self._abort()
