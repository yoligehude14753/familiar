# 重活执行器（P3 §4.2–§4.5，入口 await app.job_manager.heavy(kind, key, fn, *args, label="")）。
# 一句话：不调模型、占 CPU 的重活放到独立进程里跑——同一 (kind, key) 同时只跑一个、忙的时候先等一等、有名额上限、能取消、超时会杀、每次都记进登记表。
# 流程：登记（queued）→ app.loop_monitor.calm()（只对 where = process）→ 占名额池 → running → anyio.to_process / to_thread 执行（外面套超时）→ 终态。
#   · 同 (kind, key) 已经在跑：等同一个结果，不起第二个（所有等的人拿到同一个结果或同一个错；最后一个等的人取消时才真正取消）。
#   · 三种失败各有终态和原因：超时 failed(timeout)、取消 cancelled、子进程崩溃 failed(worker_crashed)；函数自己抛错 failed(error)。原因不为空（registry.NEEDS_REASON）。
#   · retries：按策略表重试，每次是一次新的登记（attempt + 1，retry_of 指上一次）；取消不重试。
#   · result = file：结果写 <数据目录>/work/<编号>.json（先写临时文件再改名），登记里只存路径和长度。
#   · 登记不受分步开关影响：这里直接 registry.begin / finish + save，不依赖镜像；source = native、via = heavy，镜像不碰；占执行资源（策略表 resource，缺省 heavy）、不占「在办总数」（counts = False，不声明 jobs 名额）。
#   · resource = "none" 的类型不占执行资源，直接起（只登记和计时）：给「只登记、不排队」的工作线程用。
# 子进程由 anyio.to_process 起：命令 [sys.executable, -u, -m, anyio.to_process]，不走 fork；fn 必须是模块顶层函数，只收路径 / 编号 / 小参数，自己开库连接，只回小结果。
# 名额：先向 app.job_manager.resources 拿一张票（run_id = 这一次的 job_id，先拿到才记 running），再把一个只给这一次用的单格限流器交给 to_process——这样「排在名额外」和「在跑」在登记表里分得开。
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import os
import pickle
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

import anyio
from anyio import to_process, to_thread
from anyio import BrokenWorkerProcess

from . import policy
from . import registry as R

if TYPE_CHECKING:
    from .manager import Jobs

log = logging.getLogger("pam.jobs")
ARGS_CAP_BYTES = 65536     # 交给子进程的参数序列化后最多这么大：只收路径 / 编号 / 小参数
_UNSET = object()
VIA = "heavy"
WORK_DIR = "work"


@dataclass
class _Entry:
    task: "asyncio.Task[Any]"
    spec: R.KindSpec
    waiters: int = 0
    label: str = ""


def check_call(sp: R.KindSpec, fn: Callable[..., Any], args: tuple) -> None:
    """入口校验：不合规直接抛明确的错（不登记）。process：fn 必须是能按名字在子进程里 import 到的模块顶层函数，参数要能序列化且不大。"""
    if sp.where == "exec":
        raise ValueError("where = exec 的类型不走 heavy（由进程登记负责）")
    if not callable(fn):
        raise TypeError("fn 必须可调用")
    if sp.where != "process":
        return
    if not inspect.isfunction(fn) or "<locals>" in fn.__qualname__ or fn.__name__ == "<lambda>":
        raise TypeError(f"process 重活的 fn 必须是模块顶层函数：{getattr(fn, '__qualname__', fn)!r}")
    mod = sys.modules.get(fn.__module__)
    if fn.__module__ == "__main__" or mod is None or getattr(mod, fn.__qualname__, None) is not fn:
        raise TypeError(f"process 重活的 fn 子进程里找不到：{fn.__module__}.{fn.__qualname__}")
    try:
        blob = pickle.dumps(args, protocol=pickle.HIGHEST_PROTOCOL)
    except Exception as e:
        raise TypeError(f"process 重活的参数不能序列化：{e}") from e
    if len(blob) > ARGS_CAP_BYTES:
        raise ValueError(f"process 重活的参数太大（{len(blob)} 字节，上限 {ARGS_CAP_BYTES}）：只传路径 / 编号 / 小参数")


def write_atomic(path: Path, data: bytes) -> None:
    """先写同目录的临时文件、落盘、再改名：中途崩溃只会留下临时文件（也会清掉），不会有半截的结果文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def result_file(data_dir: Path, job_id: str) -> Path:
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in job_id)[:80]
    return data_dir / WORK_DIR / f"{safe}-{hashlib.sha1(job_id.encode()).hexdigest()[:8]}.json"


class Heavy:
    def __init__(self, jm: "Jobs"):
        self.jm = jm
        self._inflight: dict[str, _Entry] = {}

    # ---------- 入口 ----------
    async def run(self, kind: str, key: str, fn: Callable[..., Any], *args: Any, label: str = "") -> Any:
        sp = policy.spec(kind)
        check_call(sp, fn, args)
        jid = f"{kind}:{key}"
        ent = self._inflight.get(jid)
        if ent is None:
            task = asyncio.ensure_future(self._drive(kind, key, fn, args, label, sp, jid))
            ent = self._inflight[jid] = _Entry(task, sp, label=label)
            task.add_done_callback(lambda t, j=jid: self._done(j, t))
        ent.waiters += 1
        try:
            return await asyncio.shield(ent.task)
        except asyncio.CancelledError:
            if ent.task.done():  # 这一次是活本身被取消（stop_heavy / cancel）：照样往上抛
                raise
            ent.waiters -= 1
            if ent.waiters <= 0:  # 最后一个等的人走了：真取消，并等它记完终态再走
                ent.task.cancel()
                await asyncio.wait({ent.task})
            raise

    def _done(self, jid: str, task: "asyncio.Task[Any]") -> None:
        ent = self._inflight.get(jid)
        if ent is not None and ent.task is task:
            self._inflight.pop(jid, None)
        if not task.cancelled():
            task.exception()  # 等的人都取消了也不留「没人取结果」的告警

    def running(self) -> list[str]:
        return sorted(self._inflight)

    async def cancel(self, kind: str, key: str) -> bool:
        ent = self._inflight.get(f"{kind}:{key}")
        if ent is None or ent.task.done():
            return False
        ent.task.cancel()
        await asyncio.wait({ent.task})
        return True

    def drain_begin(self) -> list[str]:
        """计划内重启前排空（M47）：策略表 drain = cancel 的立刻取消；wait 的留着等它做完；ignore 的不管。返回被取消的键。"""
        out = []
        for jid, e in list(self._inflight.items()):
            if e.spec.drain == "cancel" and not e.task.done():
                e.task.cancel()
                out.append(jid)
        return out

    def drain_pending(self) -> list[str]:
        """排空还在等的重活（drain 不是 ignore、还没结束的）。"""
        return sorted(jid for jid, e in self._inflight.items() if e.spec.drain != "ignore" and not e.task.done())

    async def stop(self, deadline_s: float) -> dict:
        """关停：drain = wait 的最多等 deadline_s，之后（以及 drain = cancel 的立刻）取消在跑的并等它们记完终态；drain = ignore 的不管。"""
        ents = [e for e in self._inflight.values() if not e.task.done()]
        waiters = [e for e in ents if e.spec.drain == "wait"]
        if waiters:
            await asyncio.wait({e.task for e in waiters}, timeout=max(0.0, deadline_s))
        cancelled = 0
        for e in ents:
            if e.spec.drain == "ignore" or e.task.done():
                continue
            e.task.cancel()
            cancelled += 1
        pend = {e.task for e in ents if e.spec.drain != "ignore" and not e.task.done()}
        grace = max([e.spec.grace_s for e in ents] or [1.0])
        if pend:
            await asyncio.wait(pend, timeout=max(grace, 0.1))
        left = [jid for jid, e in self._inflight.items() if not e.task.done() and e.spec.drain != "ignore"]
        return {"cancelled": cancelled, "left": left}

    # ---------- 一件活 ----------
    async def _drive(self, kind: str, key: str, fn: Callable[..., Any], args: tuple, label: str, sp: R.KindSpec, jid: str) -> Any:
        reg = self.jm.registry
        attempt, prev = 1, ""
        while True:
            job = reg.begin(kind, key, label=label, state=R.QUEUED, via=VIA, counts=False,
                            attempt=attempt, max_attempts=sp.retries + 1, retry_of=prev, owner=R.OWNER_FAMILIAR, origin=R.SYSTEM_ORIGIN,
                            parent=R.NO_PARENT, session_id=R.NO_SESSION, delegation_id=R.NO_DELEGATION)
            job.boot_id = reg.boot_id  # 上次启动留下的排队项被重新提交：从这一刻起归这次启动
            reg.save()
            try:
                out = await self._once(job, fn, args, sp)
            except asyncio.CancelledError:
                self._end(reg, job, R.CANCELLED, "cancelled", "cancelled")
                raise
            except BaseException as e:
                code, why = _classify(e)
                self._end(reg, job, R.FAILED, why, code)
                if attempt <= sp.retries and isinstance(e, Exception):
                    prev, attempt = jid, attempt + 1
                    log.info("重活 %s 第 %s 次没成（%s），重试", jid, attempt - 1, code)
                    continue
                raise
            else:
                self._end(reg, job, R.SUCCEEDED, "", "")
                return out

    async def _once(self, job: R.Job, fn: Callable[..., Any], args: tuple, sp: R.KindSpec) -> Any:
        reg = self.jm.registry
        if sp.where == "process" and job.kind != "forget_scan":
            # forget_scan 是用户在等的前台删除/遗忘 RPC 拆分出的子进程扫描，不再按后台重活每张表等 5s calm()
            await self.jm.app.loop_monitor.calm()  # 忙就先等一等（到点仍忙也照跑）
        quota = self.jm.resources
        ticket = await quota.acquire(sp.resource, job.job_id) if sp.resource else None
        try:
            reg.transition(job, R.RUNNING)
            reg.save()
            res: Any = _UNSET
            scope = anyio.move_on_after(sp.timeout_s)
            with scope:
                res = await self._call(fn, args, sp, job.kind)
            if res is _UNSET and scope.cancel_called:
                raise TimeoutError(f"超时 {sp.timeout_s:g} 秒")
            return await self._deliver(job, res, sp)
        finally:
            if ticket is not None:
                quota.release(ticket)

    async def _call(self, fn: Callable[..., Any], args: tuple, sp: R.KindSpec, kind: str) -> Any:
        if sp.where == "process":
            if kind == "forget_scan":
                from ..mem import heavy_workers as hw

                if fn is hw.scan_hits and len(args) == 6 and args[-1] > 1:
                    return await _parallel_scan([args[:4]], args[4], args[5], batch=False)
                if fn is hw.scan_hits_batch and len(args) == 3 and args[-1] > 1:
                    return await _parallel_scan(*args, batch=True)
            return await to_process.run_sync(fn, *args, cancellable=True, limiter=anyio.CapacityLimiter(1))
        if sp.where == "thread":
            return await to_thread.run_sync(fn, *args, abandon_on_cancel=True, limiter=anyio.CapacityLimiter(1))
        r = fn(*args)  # loop：就在事件循环里（只登记和计时）
        return await r if inspect.isawaitable(r) else r

    async def _deliver(self, job: R.Job, res: Any, sp: R.KindSpec) -> Any:
        """结果：inline 限大小直接回；file 写文件、登记里只留路径和长度。"""
        if sp.result == "inline":
            try:
                size = len(pickle.dumps(res, protocol=pickle.HIGHEST_PROTOCOL))
            except Exception as e:
                raise ValueError(f"结果不能序列化：{e}") from e
            if size > sp.output_cap:
                raise OutputTooLarge(f"结果 {size} 字节超过上限 {sp.output_cap}")
            return res
        try:
            data = json.dumps(res, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError) as e:
            raise ValueError(f"结果不是 JSON：{e}") from e
        cap = int(policy.work("output_file_max_mb", 16)) * 1024 * 1024
        if len(data) > cap:
            raise OutputTooLarge(f"结果文件 {len(data)} 字节超过上限 {cap}")
        path = result_file(self.jm.app.cfg.data_dir, job.job_id)
        await asyncio.to_thread(write_atomic, path, data)
        job.result_path, job.result_len = str(path), len(data)
        return str(path)

    def _end(self, reg: R.Registry, job: R.Job, outcome: str, reason: str, code: str) -> None:
        try:
            if job.live:
                reg.transition(job, outcome, reason or "", code)
            reg.save()
        except Exception:  # 登记出错不能改变活的结果
            log.warning("重活登记收尾出错：%s", job.job_id, exc_info=True)


async def _parallel_scan(items: list, spec: tuple, workers: int, *, batch: bool):
    """Core 直接持有所有扫描进程。取消、超时和关停都由同一任务组等到叶进程退出。"""
    from ..mem import heavy_workers as hw

    limiter = anyio.CapacityLimiter(workers)
    bundles = await to_process.run_sync(hw.scan_plan, items, workers, batch, cancellable=True, limiter=limiter)
    parts = []

    async def scan(bundle):
        parts.extend(await to_process.run_sync(hw.scan_bundle, bundle, spec, cancellable=True, limiter=limiter))

    try:
        async with anyio.create_task_group() as group:
            for bundle in bundles:
                group.start_soon(scan, bundle)
    except ExceptionGroup as exc:
        if len(exc.exceptions) == 1:  # 保留原有的 worker_crashed 等分类
            raise exc.exceptions[0] from exc
        raise
    hits = hw.merge_hits(items, parts)
    return hits if batch else next(iter(hits.values()))


class OutputTooLarge(ValueError):
    pass


def _classify(e: BaseException) -> tuple[str, str]:
    if isinstance(e, TimeoutError):
        return "timeout", str(e) or "timeout"
    if isinstance(e, BrokenWorkerProcess) or (isinstance(e, ExceptionGroup) and e.subgroup(BrokenWorkerProcess)):
        return "worker_crashed", "子进程崩溃"
    if isinstance(e, OutputTooLarge):
        return "output_too_large", str(e)
    return "error", f"{type(e).__name__}: {e}"[:200] or "error"
