# 采集管线的入账排队层（Review §2.1(4) / AR-07）：叠在 IngestionPipeline 外面，不改它的 7 个阶段。
#
# 为什么要有这一层：`turn/agent.py` 的 `_ingest_turn` 是 fire-and-forget（`asyncio.create_task` 不 await），
# 关停时事件循环一收，在途的入账任务就地被取消 —— 这一轮的账本行、会话归档、渲染就没了，而且没人知道丢了。
# 现在任务登记在 IngestingPipeline 自己的表里，`app.shutdown()` 先 `await ingestion.drain()` 等它落盘，再走常规关停。
#
# 口径：
#   submit(sid, root)       —— 排一笔入账，返回 asyncio.Task（没有运行中的事件循环返回 None，调用方按「这一轮不记」处理）；
#                              任务登记在本实例的 task 表里，外部不用再自留引用（防 GC 由这里负责）。
#   drain(timeout_s=10)     —— 等全部落盘，返回这一趟排空了几笔。超时抛 IngestDrainTimeout：
#                              消息里带「等了多久 / 还剩几个 / 任务名」，不静默吞、不假装等过。
#   pending / tasks         —— 还没落盘的任务数与任务对象（日志、观测、测试用）。
#
# 用法：
#   pipe = IngestingPipeline(IngestionPipeline(app))     # app.py 的装配处
#   app.ingestion = pipe
#   pipe.submit(sid, root)                               # 回合收尾（turn/agent.py:_ingest_turn）
#   await pipe.drain(timeout_s=10.0)                     # 关停（app.py:App.shutdown）
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any, Iterable

log = logging.getLogger("pam.iteration.ingestion")

DRAIN_TIMEOUT_S = 10.0
"""关停时等入账落盘的上限。和 app.shutdown 的默认值同一个数（这里给默认参数用）。"""


class IngestDrainTimeout(RuntimeError):
    """drain 到点还没排空。带三个事实：等了几秒、还剩几个任务、剩下的是哪些（任务名）。"""

    def __init__(self, timeout_s: float, elapsed_s: float, pending: int, names: Iterable[str] = ()) -> None:
        self.timeout_s = float(timeout_s)
        self.elapsed_s = float(elapsed_s)
        self.pending = int(pending)
        self.names = tuple(names)
        where = "、".join(self.names) if self.names else "无"
        super().__init__(
            f"采集入账没在 {self.timeout_s:.2f}s 内排空：等了 {self.elapsed_s:.2f}s，"
            f"还剩 {self.pending} 个任务没落盘（{where}）"
        )


class IngestingPipeline:
    """IngestionPipeline 的入账排队层：`submit` 排一笔、`drain` 等它们全部落盘。

    inner 只要有一个 `on_turn_completed(session_id, project_root=None)` 协程方法（真的 IngestionPipeline 就是），
    其余属性一律透传（`__getattr__`），所以装了这一层之后调用方看到的还是原来那根管线。
    """

    def __init__(self, inner: Any, *, name: str = "") -> None:
        self.inner = inner
        self.name = name or "ingest"
        self._tasks: dict[asyncio.Task, str] = {}  # 在途任务 → 名字（任务名也带 sid，超时消息里直接能看出是哪一轮）
        self._drained_total = 0  # 累计落盘的笔数（drain 用它算「这一趟排空了几笔」）

    # ---------- 排队 ----------
    def submit(self, sid: str, root: Any = None, **turn_files: Any) -> asyncio.Task | None:
        """排一笔入账。同步返回：不挡调用方（回合收尾在事件循环里，不能等摘要那 20 s）。
        没有运行中的事件循环（命令行路径、已经开始的关停）→ 返回 None，这一轮不记，调用方照常往下走。"""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return None
        label = f"{self.name}:{sid}"
        task = asyncio.create_task(self.inner.on_turn_completed(sid, project_root=root, **turn_files), name=label)
        self._tasks[task] = label
        task.add_done_callback(self._release)
        return task

    def _release(self, task: asyncio.Task) -> None:
        """任务收尾：从表里摘掉、把异常取出来记日志（不 await 的 task 没人取异常会变成「Task exception was never retrieved」）。"""
        if self._tasks.pop(task, None) is None:
            return
        self._drained_total += 1
        if task.cancelled():
            log.warning("采集入账被取消（%s）：这一轮没记账本", task.get_name())
            return
        with contextlib.suppress(asyncio.CancelledError):
            exc = task.exception()
            if exc is not None:  # 管线内部自己兜异常，走到这里说明是装配 / 依赖出的真错
                log.error("采集入账出错（%s）：%r", task.get_name(), exc, exc_info=exc)

    # ---------- 观测 ----------
    @property
    def pending(self) -> int:
        """还没落盘的笔数。"""
        return sum(1 for t in self._tasks if not t.done())

    @property
    def tasks(self) -> tuple[asyncio.Task, ...]:
        return tuple(self._tasks)

    # ---------- 排空 ----------
    async def drain(self, timeout_s: float = DRAIN_TIMEOUT_S) -> int:
        """等全部在途入账落盘，返回这一趟排空了几笔；到点还没完就抛 IngestDrainTimeout（带等了几秒 / 剩几个 / 任务名）。
        边等边收：等待期间又有 submit 进来的也照样等（关停时不该再有，但别让新任务从缝里漏掉）。"""
        start = self._drained_total
        t0 = time.monotonic()
        while True:
            live = [t for t in self._tasks if not t.done()]
            for done in [t for t in self._tasks if t.done()]:
                self._release(done)  # 已经落盘的先摘掉（顺带取异常），别在下一轮当成「还在跑」
            if not live:
                return self._drained_total - start
            remaining = float(timeout_s) - (time.monotonic() - t0)
            if remaining <= 0:
                raise IngestDrainTimeout(timeout_s, time.monotonic() - t0, len(live), [t.get_name() for t in live])
            _finished, still = await asyncio.wait(live, timeout=remaining, return_when=asyncio.ALL_COMPLETED)
            if still:  # 到点了还没收工：如实报，不吞
                raise IngestDrainTimeout(timeout_s, time.monotonic() - t0, len(still), [t.get_name() for t in still])

    # ---------- 透传 ----------
    async def on_turn_completed(self, session_id: str, project_root: Any = None) -> dict:
        """直接 await 的调用方（回填、CLI）：照旧交给内层，不登记（调用方自己等）。"""
        return await self.inner.on_turn_completed(session_id, project_root=project_root)

    def __getattr__(self, name: str) -> Any:
        if name == "inner":  # __init__ 之前的查找：别递归
            raise AttributeError(name)
        return getattr(self.inner, name)

    def __repr__(self) -> str:
        return f"IngestingPipeline({self.inner!r}, pending={self.pending})"


__all__ = ["DRAIN_TIMEOUT_S", "IngestDrainTimeout", "IngestingPipeline"]
