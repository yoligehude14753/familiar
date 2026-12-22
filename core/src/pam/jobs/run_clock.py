# 运行时钟（T-025，原则 15 / 直接定表 D21「子任务和工作流的时限」）：每次执行（回合、工具调用、工作流一步、模型调用）各有一只钟，只算真正在执行的时间。
# 状态：执行中 running / 等资源 waiting_resource / 等审批 waiting_approval / 等子任务 waiting_child / 已结束 finished。
# - 状态由对应入口上报：资源入口报「开始排队 / 拿到资源」，审批入口报「开始等 / 有了决定」，父级显式等子任务时报「等子任务」；业务代码不自己加减秒数。
# - 执行中的父级照常计时，子任务在等不会让父级停表；父级在等子任务时，只要有一个子任务在执行，父级就在执行——
#   并行的子任务按时间区间取并集，不相加（两个同时跑 1 分钟 = 1 分钟）。
# - 等资源、等审批都不算执行时间；等资源另记排队时长，超过 queue_limit 算「排队太久」。
# 用法：await run_child(lambda: coro, limit_s, queue_limit=...)（新开子钟、父级这段报等子任务、到时限取消并抛 Overdue）；
#       资源 / 审批 / 等派出的执行者处：with waiting_resource() | waiting_approval() | waiting_children(): ...（没有当前钟时什么都不做）
from __future__ import annotations

import asyncio
import collections
import contextlib
import contextvars
import time
from typing import Awaitable, Callable, Iterator, TypeVar

T = TypeVar("T")

RUNNING = "running"
WAITING_RESOURCE = "waiting_resource"
WAITING_APPROVAL = "waiting_approval"
WAITING_CHILD = "waiting_child"
FINISHED = "finished"
WAIT_STATES = (WAITING_APPROVAL, WAITING_RESOURCE, WAITING_CHILD)  # 同时报了几种时按这个先后显示


class RunClock:
    def __init__(self, parent: "RunClock | None" = None):
        self.t0 = time.monotonic()
        self.parent = parent
        self.children: set[RunClock] = set()
        self._waits: collections.Counter[str] = collections.Counter()
        self._idle_total = 0.0
        self._idle_since: float | None = None  # 从什么时候起没在执行
        self._queued_total = 0.0
        self._queue_since: float | None = None
        self._finished = False
        if parent is not None:
            parent.children.add(self)
            parent._refresh()

    # ---------- 读 ----------
    def state(self) -> str:
        if self._finished:
            return FINISHED
        return next((s for s in WAIT_STATES if self._waits[s] > 0), RUNNING)

    def executing(self) -> bool:
        if self._finished or self._waits[WAITING_APPROVAL] > 0 or self._waits[WAITING_RESOURCE] > 0:
            return False
        if self._waits[WAITING_CHILD] > 0:
            return any(child.executing() for child in self.children)
        return True

    def active(self) -> float:
        """真正在执行的秒数。"""
        now = time.monotonic()
        return now - self.t0 - self._idle_total - ((now - self._idle_since) if self._idle_since is not None else 0.0)

    def queued(self) -> float:
        """等资源（排队）的秒数，不含等审批、等子任务。"""
        return self._queued_total + ((time.monotonic() - self._queue_since) if self._queue_since is not None else 0.0)

    # ---------- 上报 ----------
    def enter(self, state: str) -> None:
        if state not in WAIT_STATES:
            raise ValueError(f"不是等待状态：{state}")
        if state == WAITING_RESOURCE and self._waits[WAITING_RESOURCE] == 0:
            self._queue_since = time.monotonic()
        self._waits[state] += 1
        self._refresh()

    def leave(self, state: str) -> None:
        if self._waits[state] <= 0:
            raise ValueError(f"没有在 {state}")
        self._waits[state] -= 1
        if state == WAITING_RESOURCE and self._waits[WAITING_RESOURCE] == 0 and self._queue_since is not None:
            self._queued_total += time.monotonic() - self._queue_since
            self._queue_since = None
        self._refresh()

    @contextlib.contextmanager
    def waiting(self, state: str) -> Iterator[None]:
        self.enter(state)
        try:
            yield
        finally:
            self.leave(state)

    def finish(self) -> None:
        if self._finished:
            return
        if self._queue_since is not None:
            self._queued_total += time.monotonic() - self._queue_since
            self._queue_since = None
        self._finished = True
        self._refresh()
        if self.parent is not None:
            self.parent.children.discard(self)
            self.parent._refresh()

    def _refresh(self) -> None:
        """执行与否变了就记一笔，并让父级跟着重算（父级在等子任务时靠它取并集）。"""
        executing = self.executing()
        if executing == (self._idle_since is None):
            return
        now = time.monotonic()
        if executing:
            self._idle_total += now - self._idle_since
            self._idle_since = None
        else:
            self._idle_since = now
        if self.parent is not None:
            self.parent._refresh()


CLOCK: contextvars.ContextVar[RunClock | None] = contextvars.ContextVar("pam_run_clock", default=None)


@contextlib.contextmanager
def _current_waiting(state: str) -> Iterator[None]:
    clock = CLOCK.get()
    if clock is None:
        yield
        return
    with clock.waiting(state):
        yield


def waiting_resource() -> contextlib.AbstractContextManager[None]:
    """资源入口（模型门名额、同时步骤名额、子任务名额、给前台让路）：进去 = 开始排队，出来 = 拿到资源。"""
    return _current_waiting(WAITING_RESOURCE)


def waiting_approval() -> contextlib.AbstractContextManager[None]:
    """审批入口：进去 = 开始等用户批卡，出来 = 有了决定。"""
    return _current_waiting(WAITING_APPROVAL)


def waiting_children() -> contextlib.AbstractContextManager[None]:
    """父级显式等它派出的子任务：有子任务在执行时父级算在执行，否则不算。"""
    return _current_waiting(WAITING_CHILD)


class Overdue(Exception):
    """时限到了：kind="run" 做太久（真正在执行的时间超了），"queue" 排队太久。"""

    def __init__(self, kind: str, clock: RunClock, limit: float):
        super().__init__(kind)
        self.kind, self.clock, self.limit = kind, clock, limit

    def message(self) -> str:
        active, queued = self.clock.active(), self.clock.queued()
        if self.kind == "queue":
            return f"排队太久：等算力名额等了 {queued:.0f} 秒还没轮上，已停止（真正在跑的只有 {active:.0f} 秒）"
        tail = f"（排队等名额的 {queued:.0f} 秒不算在内）" if queued >= 1 else ""
        return f"做太久：真正在跑的时间超过 {self.limit:g} 秒还没做完，已停止{tail}"


async def within(aw: Awaitable[T], clock: RunClock, limit: float, queue_limit: float = 0.0) -> T:
    """等 aw 做完；clock 真正在执行的时间超过 limit 秒或排队超过 queue_limit 秒（0 = 不限）就取消它、抛 Overdue。"""
    task = asyncio.ensure_future(aw)
    try:
        while True:
            lefts = []
            if limit > 0:
                if clock.active() >= limit:
                    raise Overdue("run", clock, limit)
                lefts.append(limit - clock.active())
            if queue_limit > 0:
                if clock.queued() >= queue_limit:
                    raise Overdue("queue", clock, queue_limit)
                lefts.append(queue_limit - clock.queued())
            done, _ = await asyncio.wait({task}, timeout=max(0.05, min(lefts)) if lefts else None)
            if done:
                return task.result()
    except BaseException:
        if not task.done():
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
        raise


_CURRENT = object()


async def run_child(start: Callable[[], Awaitable[T]], limit: float, *, queue_limit: float = 0.0, parent: "RunClock | None | object" = _CURRENT) -> T:
    """开一只子钟跑 start()（在子钟的上下文里建任务）；父级（默认当前钟）这段报等子任务；超时取消并抛 Overdue。"""
    owner = CLOCK.get() if parent is _CURRENT else parent
    clock = RunClock(parent=owner)  # type: ignore[arg-type]
    try:
        token = CLOCK.set(clock)
        try:
            task = asyncio.ensure_future(start())
        finally:
            CLOCK.reset(token)
        with owner.waiting(WAITING_CHILD) if owner is not None else contextlib.nullcontext():  # type: ignore[union-attr]
            return await within(task, clock, limit, queue_limit)
    finally:
        clock.finish()
