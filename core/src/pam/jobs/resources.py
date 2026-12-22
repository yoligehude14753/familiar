# 执行资源配额（唯一入口，app.job_manager.resources）：并发额度按真实资源建池，任务类型只引用资源（策略表 runs.toml [work.kinds.*].resource）。
# 一句话：池的身份只有 resource_id；容量是池的属性，改容量就地改这个池（在跑的照常跑完，新来的按新容量准入），不会因为容量或任务类型不同多出第二个池。
# 两个概念分开：
#   · 在办数量（in-flight）：受理了的任务，含排队、执行中、等审批——由登记表 / 闸门数，不在这里；
#   · 执行资源占用（occupancy）：此刻真握着的模型 / 线程 / 图像处理等资源——只在这里数。等审批的任务仍算在办，但要先 release 手里的票、批完再 acquire。
# 每一次并行执行（一步、一次运行）各自 acquire 一张票（ResourceTicket，带自己的 run_id），不许整条流水线共用一张票。
# 准入与页面计数读同一份记录：usage(resource_id) 就是准入判断所看的那几个数。
# 入口：await acquire(resource_id, run_id) / acquire_blocking(...)（工作线程里，与 acquire 是同一个池）/ release(ticket) / set_capacity(resource_id, n) / usage(resource_id)。
# 线程安全：工作线程和事件循环会同时进出同一个池，账本由一把线程锁保护；排队先到先得，放出名额时直接把票交给队首。
from __future__ import annotations

import asyncio
import contextlib
import itertools
import threading
import weakref
from collections import deque
from dataclasses import dataclass, field
from typing import Callable


@dataclass(frozen=True)
class ResourceTicket:
    resource_id: str
    run_id: str
    ticket_id: int


@dataclass(frozen=True)
class Usage:
    resource_id: str
    capacity: int
    occupied: int                 # 执行资源占用：握着票的数量
    waiting: int                  # 排队等这个资源的数量
    holders: tuple[str, ...]      # 握着票的 run_id（按拿到的先后）

    @property
    def free(self) -> int:
        return max(0, self.capacity - self.occupied)


@dataclass
class _Waiter:
    run_id: str
    wake: Callable[[], None]
    ticket: ResourceTicket | None = None


@dataclass
class _Pool:
    resource_id: str
    capacity: int
    configured_capacity: int      # 最近一次从配置读到的容量：配置变了才把它同步成新容量，显式 set_capacity 的值不会被同一份配置反复盖回去
    holders: dict[int, ResourceTicket] = field(default_factory=dict)
    waiters: deque[_Waiter] = field(default_factory=deque)


class ResourceQuota:
    def __init__(self, capacity_source: Callable[[str], int]):
        self._capacity_source = capacity_source
        self._lock = threading.Lock()
        self._pools: dict[str, _Pool] = {}
        self._ticket_ids = itertools.count(1)
        self._listeners: list[weakref.WeakMethod] = []

    # ---------- 入口 ----------
    async def acquire(self, resource_id: str, run_id: str) -> ResourceTicket:
        """拿一张 resource_id 的票（满了先到先得地排队）。等待中被取消：没拿到就出队；已经交到手上的票当场还回去。"""
        loop = asyncio.get_running_loop()
        granted_signal = loop.create_future()

        def wake() -> None:
            loop.call_soon_threadsafe(lambda: granted_signal.done() or granted_signal.set_result(None))

        waiter = self._enqueue(resource_id, run_id, wake)
        if waiter.ticket is not None:
            return waiter.ticket
        try:
            await granted_signal
        except asyncio.CancelledError:
            self._abandon(resource_id, waiter)
            raise
        assert waiter.ticket is not None
        return waiter.ticket

    def acquire_blocking(self, resource_id: str, run_id: str) -> ResourceTicket:
        """工作线程里拿票（阻塞到拿到为止）；和 acquire 是同一个池、同一个队列。不要在事件循环线程里调。"""
        granted_event = threading.Event()
        waiter = self._enqueue(resource_id, run_id, granted_event.set)
        if waiter.ticket is None:
            granted_event.wait()
        assert waiter.ticket is not None
        return waiter.ticket

    def release(self, ticket: ResourceTicket) -> None:
        """还票（同一张票还两次只算一次）。还完把空出来的名额按队列顺序交给等着的。"""
        with self._lock:
            pool = self._pools.get(ticket.resource_id)
            if pool is None or pool.holders.pop(ticket.ticket_id, None) is None:
                return
            woken = self._grant_locked(pool)
        self._after_change(ticket.resource_id, woken, freed=True)

    def set_capacity(self, resource_id: str, capacity: int) -> None:
        """就地改这个池的容量：在跑的不受影响，照常跑完；调大立刻按新容量放行排队的，调小则新来的要等占用降到新容量以下。"""
        with self._lock:
            pool = self._pool_locked(resource_id)
            pool.capacity = max(1, int(capacity))
            woken = self._grant_locked(pool)
        self._after_change(resource_id, woken, freed=True)

    def usage(self, resource_id: str) -> Usage:
        """这个资源此刻的容量、占用、排队——准入判断看的就是这几个数，页面也只读这一份。"""
        with self._lock:
            pool = self._pool_locked(resource_id)
            woken = self._grant_locked(pool)
            snapshot = Usage(resource_id, pool.capacity, len(pool.holders), len(pool.waiters), tuple(t.run_id for t in pool.holders.values()))
        self._after_change(resource_id, woken)
        return snapshot

    def has_room(self, resource_id: str) -> bool:
        """现在来一张票能不能不排队直接拿到（调度器挑候选时用，和 acquire 用同一份账）。"""
        current = self.usage(resource_id)
        return current.waiting == 0 and current.free > 0

    def resource_ids(self) -> list[str]:
        with self._lock:
            return sorted(self._pools)

    def subscribe(self, listener: Callable[[str], None]) -> None:
        """名额有变（还票、改容量）时叫 listener(resource_id)；调度器用它叫醒排着的候选运行。
        只收绑定方法、按弱引用存：配额是整个进程一份，订阅者（某个 App 的调度器）没了就自动退订，不被配额拖着不放。"""
        self._listeners.append(weakref.WeakMethod(listener))  # type: ignore[arg-type]

    # ---------- 内部 ----------
    def _pool_locked(self, resource_id: str) -> _Pool:
        configured = max(1, int(self._capacity_source(resource_id)))
        pool = self._pools.get(resource_id)
        if pool is None:
            pool = self._pools[resource_id] = _Pool(resource_id, configured, configured)
        elif configured != pool.configured_capacity:
            pool.capacity = pool.configured_capacity = configured
        return pool

    def _enqueue(self, resource_id: str, run_id: str, wake: Callable[[], None]) -> _Waiter:
        waiter = _Waiter(run_id, wake)
        with self._lock:
            pool = self._pool_locked(resource_id)
            pool.waiters.append(waiter)
            woken = self._grant_locked(pool)
        self._after_change(resource_id, [w for w in woken if w is not waiter])
        return waiter

    def _abandon(self, resource_id: str, waiter: _Waiter) -> None:
        with self._lock:
            pool = self._pools[resource_id]
            if waiter.ticket is None:
                pool.waiters.remove(waiter)
                return
            pool.holders.pop(waiter.ticket.ticket_id, None)
            woken = self._grant_locked(pool)
        self._after_change(resource_id, woken, freed=True)

    def _grant_locked(self, pool: _Pool) -> list[_Waiter]:
        woken: list[_Waiter] = []
        while pool.waiters and len(pool.holders) < pool.capacity:
            waiter = pool.waiters.popleft()
            waiter.ticket = ResourceTicket(pool.resource_id, waiter.run_id, next(self._ticket_ids))
            pool.holders[waiter.ticket.ticket_id] = waiter.ticket
            woken.append(waiter)
        return woken

    def clear(self) -> None:
        """测试用：丢掉所有池（握着旧票的人还票时找不到池，按已还处理）。订阅者保留。"""
        with self._lock:
            self._pools.clear()

    def _after_change(self, resource_id: str, woken: list[_Waiter], *, freed: bool = False) -> None:
        """叫醒拿到票的；名额真有变动（还了票、改了容量、有人新拿到票）才通知订阅者——只读 usage 不惊动调度器。"""
        for waiter in woken:
            waiter.wake()
        if freed or woken:
            for reference in list(self._listeners):
                listener = reference()
                if listener is None:
                    with contextlib.suppress(ValueError):
                        self._listeners.remove(reference)
                    continue
                listener(resource_id)


# 线程、进程、模型连接这些执行资源是整个进程共有的：配额也只有一份（App 的 job_manager.resources 和没有 App 时的暂存登记都用它），
# 不按 App / 调用方各建一份——否则同一个资源会出现两个池。
_shared: ResourceQuota | None = None


def shared() -> ResourceQuota:
    global _shared
    if _shared is None:
        from . import policy

        _shared = ResourceQuota(policy.resource_capacity)
    return _shared
