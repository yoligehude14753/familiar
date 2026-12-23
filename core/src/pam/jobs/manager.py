# LLM 任务管理器的门面（docs/design/task-system.md）：App 上的 app.job_manager，把登记表、对账、池、闸门的接线放在一处。
# M44：分步开关（原 flags.py）已全部删除；M44-d：镜像（mirror.py）已删，各 owner 原生登记（jobs/native.py），运行中心和闸门的在办计数只读登记表。
# app.job_manager.gate 是任务准入闸门（原 app.task_gate）。
# 用法：app.job_manager.registry（登记表）；app.job_manager.tick()（调度器每一拍叫一下，自己限频）。
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any, Callable

from . import policy
from .registry import Registry, defer_saves, offload_saves

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.jobs")
TICK_GAP_S = 15.0      # 调度器每拍叫 tick，整体对一遍排着的触发（总暂停 / 恢复）最多这么久一次


class Jobs:
    def __init__(self, app: "App", clock: Callable[[], float] = time.time):
        self.app = app
        self.clock = clock
        self._registry: Registry | None = None
        self._last_tick = 0.0
        self._gate: Any = None
        self._reconciler: Any = None
        self._resources: Any = None
        self._heavy: Any = None
        self._bg: Any = None
        self._boot: Any = None
        self._drainer: Any = None
        self._report: Any = None
        app.db.set_thread_starter(lambda fn: self.bg.start_thread(fn, kind="fts_scrub", name="db.fts_scrub"))  # 全文索引旧词项的后台合并：db 在最底层，起线程的函数由这里传进去，线程进作业账（关库时 db.close 自己停它）
        self.bg  # 建账并成为模块级 bg.spawn 的落点：不等第一次有人读 jm.bg——否则 Jobs 建好之后、读 jm.bg 之前起的任务会落在上一个 App 留下的旧账（同进程多个 App 的测试）或暂存里，stop_all / loops.running 看不见

    # ---------- 任务准入闸门（原 app.task_gate） ----------
    @property
    def gate(self) -> Any:
        """任务准入闸门（pam.jobs.admission.Admission；第一次用到才建，读 kv 恢复排队名单）。"""
        if self._gate is None:
            from .admission import Admission

            self._gate = Admission(self.app)
        return self._gate

    # ---------- 登记表 ----------

    @property
    def registry(self) -> Registry:
        """登记表（第一次用到才建，读 kv 一次）。开关都关着时没有人调它。"""
        if self._registry is None:
            self._registry = Registry(self.app, self.clock)
        return self._registry

    def peek(self) -> Registry | None:
        """已经建好的登记表（没建返回 None）：只想看一眼、不想因此建出来时用。"""
        return self._registry

    # ---------- 执行资源配额（jobs/resources.py；唯一的并发额度入口） ----------
    @property
    def resources(self) -> Any:
        """执行资源配额（进程里只有一份，jobs/resources.shared）：acquire(resource_id, run_id) / release(ticket) / set_capacity / usage。池按资源建，容量出处是策略表。"""
        if self._resources is None:
            from . import resources

            self._resources = resources.shared()
        return self._resources

    # ---------- 重活（jobs/heavy.py；不受分步开关影响，始终登记） ----------
    @property
    def heavy_runner(self) -> Any:
        if self._heavy is None:
            from .heavy import Heavy

            self._heavy = Heavy(self)
        return self._heavy

    async def heavy(self, kind: str, key: str, fn: Callable[..., Any], *args: Any, label: str = "") -> Any:
        """重活入口：同 (kind, key) 不重复跑、忙时先等、放到独立进程里、能取消；每类的规矩在 runs.toml [work.kinds.<名字>]。fn 必须是模块顶层函数，只收小参数。"""
        return await self.heavy_runner.run(kind, key, fn, *args, label=label)

    async def stop_heavy(self, deadline_s: float = 5.0) -> dict:
        """关停：取消在跑的重活并等子进程退出（接线在 gateway.serve 的 finally）。"""
        if self._heavy is None:
            return {"cancelled": 0, "left": []}
        return await self._heavy.stop(deadline_s)

    def heavy_rows(self) -> list[dict]:
        """运行中心「重活」一栏：在办 / 排队的重活（类型、键、标签、状态、起止时间）。"""
        reg = self._registry
        if reg is None:
            return []
        out = []
        for j in reg.jobs.values():
            if j.via == "heavy" and j.live:
                out.append({"kind": j.kind, "key": j.key, "label": j.label, "state": j.state, "attempt": j.attempt,
                            "enq_at": int(j.enq_at * 1000) if j.enq_at else None,
                            "started_at": int(j.admitted_at * 1000) if j.admitted_at else None, "ended_at": None})
        out.sort(key=lambda r: (r["enq_at"] or 0, r["key"]))
        return out

    # ---------- 后台循环与散任务登记（jobs/bg.py；始终登记，不受分步开关影响） ----------
    @property
    def bg(self) -> Any:
        if self._bg is None:
            from .bg import Bg

            self._bg = Bg(self, self.clock)
            from . import bg as _bgmod

            _bgmod.adopt(self._bg)  # 模块级 bg.spawn(...) 落到这一本账上
        return self._bg

    def spawn(self, coro: Any, *, name: str, owner: str | None = None, **kw: Any) -> Any:
        """登记并起一个任务（函数体自己带 while 的循环、一次性后台任务）；kw：mode（wait / cancel / external）、stop、grace_s。没有总量上限。"""
        return self.bg.spawn(coro, name=name, owner=owner, **kw)

    def loop(self, name: str, tick: Callable[[], Any], *, every_s: Any, stop: Any, **kw: Any) -> Any:
        """拍式循环：没停就一直转，单拍出错不退出，记最近一拍的时间和耗时。kw：owner、mode、first_delay_s、grace_s、wake、on_exit、long_beat；tick 返回 bg.END 循环结束。"""
        return self.bg.loop(name, tick, every_s=every_s, stop=stop, **kw)

    async def thread(self, fn: Callable[..., Any], *args: Any, kind: str, **kw: Any) -> Any:
        """工作线程（名额池 + 超时 + 登记）。超时只是不再等，线程停不了。工作线程里调用用 thread_sync。"""
        return await self.bg.thread(fn, *args, kind=kind, **kw)

    def thread_sync(self, fn: Callable[..., Any], *args: Any, kind: str, **kw: Any) -> Any:
        """工作线程里的调用方用：在当前线程执行，只把这件事转回事件循环登记。"""
        return self.bg.thread_sync(fn, *args, kind=kind, **kw)

    async def stop_all(self, deadline_s: float = 5.0) -> list[str]:
        """关停所有登记的后台循环 / 散任务，返回到点没停下来的名字；顺手把已接收的登记表快照落完盘。"""
        left = await self.bg.stop_all(deadline_s)
        if self._registry is not None:
            await self._registry.flush()
        return left

    # ---------- 启动恢复表、重启前排空、对账报告（M47） ----------
    @property
    def boot_table(self) -> Any:
        if self._boot is None:
            from .boot import Boot

            self._boot = Boot(self)
        return self._boot

    def boot(self, phase: str = "before_net", *, stop: Any = None, force: bool = False) -> list[dict]:
        """启动恢复的唯一入口：按表里的顺序跑这一阶段（before_net / after_net / after_sched），返回逐步结果。步骤失败不挡启动。"""
        return self.boot_table.run(phase, stop=stop, force=force)

    @property
    def drainer(self) -> Any:
        if self._drainer is None:
            from .drain import Drainer

            self._drainer = Drainer(self)
        return self._drainer

    def drain(self, deadline_s: float | None = None, reason: str = "upgrade") -> dict | None:
        """计划内重启前排空四类：任务不再准入、重活按策略表收尾、对外动作等结果、后台循环停在拍间。要在事件循环里调。
        返回 app.drain.state()（drained 四类都停住才为真；到点未停的列在 left）。"""
        return self.app.drain.start(reason, limit_s=deadline_s)

    @property
    def report(self) -> Any:
        """对账报告的唯一读取口：.last() / .part("runtime" | "jobs") / .history()。"""
        if self._report is None:
            from .report import Report

            self._report = Report(self)
        return self._report

    # ---------- 调度器每一拍 ----------
    def _tick_body(self) -> None:
        from . import card, delegation

        delegation.reap_stale(self.app)  # 上一次启动留下的交办根：那一轮随进程没了，记被重启打断
        card.rebook_all(self.app)
        from . import expiry

        expiry.sweep(self.app, self)  # 停在等人的任务过了截止：统一收成过期（jobs/expiry.py）

    def tick(self) -> None:
        """调度器每拍叫一下（同步入口）：限频，把排着的触发整体对一遍（总开关关 / 静音中会让一批触发同时变成已暂停；每小时对账是 boot 表里登记的循环）。
        在事件循环线程里调用时，登记表快照走同一套延迟落盘，不在循环上同步等写锁。"""
        now = self.clock()
        try:
            if now - self._last_tick >= TICK_GAP_S:
                self._last_tick = now
                with defer_saves():
                    self._tick_body()
        except Exception:
            log.warning("登记表：tick 出错（不挡调度器）", exc_info=True)

    async def tick_async(self) -> None:
        """调度器每拍用：tick 外面套 offload_saves，退出前等登记表快照落盘（活账仍在事件循环线程维护）。"""
        async with offload_saves():
            self.tick()

    def reconcile(self, why: str = "boot") -> dict | None:
        from .reconcile import Reconciler

        if policy.reconcile_mode() == "off":
            return None
        if self._reconciler is None:
            self._reconciler = Reconciler(self)
        return self._reconciler.run(why)

    # ---------- 汇总 ----------
    def status(self) -> dict:
        reg = self._registry
        out: dict = {"reconcile": policy.reconcile_mode()}
        if reg is not None:
            out["registry"] = reg.status()
        if self._bg is not None:  # 后台循环 / 散任务两栏（jobs/bg.py）
            b = self._bg.status()
            out["bg_loops"], out["bg_tasks"], out["bg_threads"], out["bg_failures"] = b["loops"], b["tasks"], b["threads"], b["failures"]
        if self._report is not None:
            out["reconcile_report"] = self._report.last()
        if self._resources is not None:  # 执行资源占用：与准入同一份账（ResourceQuota.usage）
            out["resources"] = [self._usage_row(self._resources.usage(rid)) for rid in self._resources.resource_ids()]
        return out

    @staticmethod
    def _usage_row(current: Any) -> dict:
        return {"resource_id": current.resource_id, "capacity": current.capacity, "occupied": current.occupied,
                "waiting": current.waiting, "holders": list(current.holders)}
