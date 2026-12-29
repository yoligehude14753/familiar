# 数据操作（导入 / 恢复 / 重置）的生命周期：操作自己拥有执行资源，请求只是等待方。
# 为什么要把生命周期从 RPC 里搬出来（repair-data-operations · unit 2）：
#   原来 asyncio 的超时 / 断开会取消处理协程，于是 freeze、_op_lock 和导入输入暂存的 finally 都跟着请求上下文退出：
#   换库改到一半（正 await 重建工作区）就被解冻、放锁、删掉输入，之后新数据照常进来，事后又按旧备份回退一次 → 丢掉取消之后说的话。
#   这里定下的规矩：
#   1) 一个 DataOperation 对象被服务强引用；它拥有 _op_lock、freeze、输入暂存和全部中间件。请求的取消只撤销「等待关系」（detach）。
#   2) 真实工作用能拿到最终结果的完成句柄（ThreadJob），不把 job_manager.thread 的 abandoned / 超时当成「线程已经结束」。
#   3) 跨对象改写（import / restore / reset）写一条带格式版本的持久记录：prepared → applying → committed / rolled_back，
#      首次破坏性改写之前落盘；committed 先落盘、再开放新代。启动时只按记录里的结论处理，不按「文件在不在」猜方向。
#   4) 旧版本留下的 data-op.json 没有格式版本、证明不了方向：不自动回退、不清理，呈待决状态并继续挡着这些资源的写入口。
# 不建覆盖全仓文件系统调用的通用 journal：只有真正跨资源改写的这三个流程写记录；导出只复用执行归属（journalised=False）。
from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import json
import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from ..base import oscompat
from ..mem.forget_run import DATA_LIFECYCLE
from ..store import admission
from ..store.db import new_id, now

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.data_ops")

RECORD = "data-op.json"  # 换库操作的持久记录（和旧版本的 MARK 同名同位置：有 format 的是新记录，没有的就是旧残留）
FORMAT, VERSION = "familiar-data-op", 1
# 导出 / 下载备份 / 导入 / 恢复 / 重置同一时间只跑一个；由操作持有，活到真实执行结束。
# 块4 起它和遗忘是同一把锁（DataLifecycleLock）：遗忘了就不能同时备份 / 恢复 / 换库，反过来也一样——
# 以前遗忘和备份恢复各拿各的锁，恢复旧备份与遗忘并发时能把刚删掉的内容写回来。
LOCK = DATA_LIFECYCLE
PHASE_PREPARED, PHASE_APPLYING, PHASE_COMMITTED = "prepared", "applying", "committed"
PHASE_ROLLING_BACK, PHASE_ROLLED_BACK, PHASE_FAILED = "rolling_back", "rolled_back", "rollback_failed"
OP_NAME = {"import": "恢复", "reset": "重置", "restore": "恢复"}
PARAM_KEYS = ("shares", "sources", "delete_backups", "file_id", "backup_id")
REASON = {"CancelledError": "请求被取消", "TimeoutError": "超时"}


class JournalFailed(RuntimeError):
    """阶段记录写不下去（盘满 / 目录不可写）：没有恢复依据，破坏性动作一步都不做。"""


class ThreadJob:
    """一次真线程执行 + 能拿到最终结果的完成句柄。超时 / 取消只影响等待方：这个 future 只在线程真的结束（或抛出）时才有结果，
    所以调用方不会把「等不下去」误当成「已经做完」。"""

    __slots__ = ("_fut", "fn")

    def __init__(self, fn: Callable[..., Any], *args: Any, name: str = "pam-data-op"):
        self.fn = fn
        self._fut: concurrent.futures.Future = concurrent.futures.Future()
        ctx = contextvars.copy_context()  # 维护属主标记跟着进线程：操作自己的重活写受控资源也算它自己
        threading.Thread(target=self._body, args=(ctx, fn, args), name=name, daemon=True).start()

    def _body(self, ctx: contextvars.Context, fn: Callable[..., Any], args: tuple) -> None:
        try:
            self._fut.set_result(ctx.run(fn, *args))
        except BaseException as e:  # noqa: BLE001 线程里的异常交回等待方，不外抛到线程顶层
            self._fut.set_exception(e)

    @property
    def done(self) -> bool:
        return self._fut.done()

    @property
    def error(self) -> BaseException | None:
        """线程结束时的异常（没结束 / 正常结束 = None）。读取不抛，收尾时用。"""
        if not self._fut.done() or self._fut.cancelled():
            return None
        return self._fut.exception()

    async def result(self) -> Any:
        """等真实结果（不设超时）。等待方被取消也不取消线程本身。"""
        return await asyncio.shield(asyncio.wrap_future(self._fut))


class DataOperation:
    """一次数据操作的执行归属。请求拿到它之后只做一件事：await wait()；取消 / 超时只把自己从等待方里摘掉。"""

    def __init__(self, app: "App", kind: str, *, body: Callable[["DataOperation"], Any], resources: "tuple[str, ...]" = (),  # default-ok: 空资源集=只做并发去重，不关任何写入口
                 params: dict | None = None,  # default-ok: 操作参数（非权限）
                 stage: Path | None = None, journalised: bool = False, freeze: bool = False,
                 rollback: Callable[[], Any] | None = None, cleanup: Callable[[], Any] | None = None,
                 on_finish: Callable[[], Any] | None = None,
                 before: Callable[["DataOperation"], Any] | None = None,
                 take_over: str | None = None, handover: Callable[[], None] | None = None):
        self.app = app
        self.kind = kind
        self.op_id = new_id("dop")
        self.body_fn = body
        self.resources = tuple(resources)
        self.params = {k: v for k, v in (params or {}).items() if k in PARAM_KEYS}
        self.stage = stage
        self.journalised = journalised
        self.freeze_enabled = freeze
        self.rollback_fn = rollback
        self.cleanup_fn = cleanup
        self.on_finish = on_finish
        self.before = before  # 冻结 / 锁 / 准入都到手之后、备份之前做的准备（关浏览器窗口这类）：放进操作里才不会和请求一起退出
        self.take_over = take_over  # 待决恢复关着的资源：在同一个锁里换成这个操作的名字
        self.handover = handover  # 接手完成（资源已在这个操作名下）后的移交回执：待决残留在这里收下
        self.phase = "new"
        self.backup_id: str | None = None
        self.backup_info: dict | None = None
        self.result: Any = None
        self.error: BaseException | None = None
        self.fail_reason = ""
        self.detached = 0  # 有几个等待方超时 / 断开（诊断用：操作不受影响）
        self.epochs: dict[str, int] = {}
        self.started_at = int(now() * 1000)
        self._hold: Any = None
        self._lock_ctx: Any = None
        self._locked = False
        self._keep_open = False
        self._mutated = False  # applying 记录已落盘 = 接下来动数据有恢复依据；之前一律不许回退
        self._jobs: list[ThreadJob] = []
        self._ready = asyncio.Event()
        self._task: asyncio.Task | None = None

    # ---------- 请求侧 ----------
    def start(self) -> "DataOperation":
        self._task = asyncio.get_running_loop().create_task(self._execute(), name=f"data-op:{self.kind}:{self.op_id}")
        return self

    async def wait(self) -> Any:
        """等这次操作的真实结论。取消 / 超时只 detach：操作、锁、冻结、暂存目录都不跟着请求走。"""
        try:
            await asyncio.shield(self._ready.wait())
        except asyncio.CancelledError:
            self.detached += 1
            log.warning("数据操作 %s（%s）的等待方被取消：操作继续跑，直到真实结束", self.op_id, self.kind)
            raise
        if self.error is not None:
            raise self.error
        return self.result

    def running(self) -> bool:
        return not self._ready.is_set()

    # ---------- 执行侧 ----------
    async def run_sync(self, fn: Callable[..., Any], *args: Any) -> Any:
        """同步重活交给真线程，并等它的最终结果（不是等一个超时）。"""
        job = ThreadJob(fn, *args, name=f"data-op:{self.kind}")
        self._jobs.append(job)
        try:
            return await job.result()
        finally:
            if job.done and job in self._jobs:
                self._jobs.remove(job)

    async def _execute(self) -> None:
        app = self.app
        try:
            if self.freeze_enabled:  # 产品行为：停新回合（不是全资源写屏障）
                self._hold = app.freeze.hold(self.kind)
                await self._hold.__aenter__()
            await self._acquire_lock()
            self.phase = "locked"
            if self.resources:  # 先关这些资源的提交准入、等在途提交结束，再取备份 / 改数据
                # 待决恢复关着这批资源：在同一个锁里换成这个操作的名字，中间没有「门开着、又没属主」的缝
                self.epochs = await app.admission.acquire_async(self.resources, self.op_id, take_over=self.take_over)
                self._take_handover()
            if self.before is not None:  # 冻结 / 锁 / 准入都到位之后才做的准备（关浏览器窗口这类破坏性动作）
                r = self.before(self)
                if asyncio.iscoroutine(r):
                    await r
            if self.journalised:  # 只有真正跨资源改写的流程才取备份、写记录；导出 / 下载只复用执行归属
                await self._prepare()
                self.phase = PHASE_APPLYING
                self._write_record()  # 记录先落盘，才允许动数据：写不下去这里就抛
                self._mutated = True
            with admission.owned(self.op_id):  # 换库本体：这个操作写它正在替换的资源不算「新来的提交」
                self.result = await self.body_fn(self)
                if self.journalised:
                    try:
                        self.phase = PHASE_COMMITTED
                        self._write_record()  # 先落结论，再开放新代
                    except JournalFailed:
                        self.phase = PHASE_APPLYING  # 没能留下「已经换完」：按「可能只换了一半」回退，不报成功
                        raise
                await self._forward()
            await self._finish()
        except BaseException as e:  # noqa: BLE001 取消也算：都要落到明确结论，或者留下可恢复的记录
            await self._abort(e)

    def _take_handover(self) -> None:
        """这批资源已经在这次操作名下：待决残留到此交接完成（其余还挂着的资源由回执一并放掉）。"""
        if self.handover is None:
            return
        h, self.handover = self.handover, None
        h()

    async def _acquire_lock(self) -> None:
        """拿数据面生命周期锁（遗忘与数据操作共用同一把）：拿到后才算这个操作开始执行。
        遗忘不再有「后台重写备份队列」要先请它收工：被忘掉的内容靠墓碑（forget_tombstones）和禁用表挡，备份包本身不重写，
        恢复 / 导入换完库再由 forget_block.reapply 按墓碑 + 禁用表把包里还带着的删一遍——没有第二个后台写手，锁就是唯一的前置条件。
        等待放在线程池里：遗忘正在跑的时候，事件循环不被这件锁按住。"""
        self._lock_ctx = LOCK.hold(f"data-op:{self.kind}")
        await self._lock_ctx.__aenter__()
        self._locked = True

    async def _prepare(self) -> None:
        """取备份（真实线程做完才往下），然后才落 prepared 记录：记录一旦落盘就表示「可能已经动过数据」。"""
        bak = await self.run_sync(self.backup)
        self.backup_id = bak["backup_id"]
        self.backup_info = bak
        if self._hold is not None:
            self._hold.swapped = True  # 换过了：解冻时 freeze.epoch +1，半路的后台活据此让路
        self.phase = PHASE_PREPARED
        self._write_record()

    def backup(self) -> dict:
        from . import data_controls

        return data_controls.make_backup(self.app, self.kind if self.kind in OP_NAME else self.kind)

    def audit(self, outcome: str) -> None:
        """记一条只追加的审计（块4 的 data_audit_log）：操作、类别、结论、摘要哈希，不含数据内容。
        写不进去不挡操作本身的结论（换库已经换完了）：只记日志。"""
        from ..mem import forget_run

        try:
            forget_run.audit(self.app.db, f"{self.kind}:{outcome}", "data_operations", 0,
                             digest=forget_run._digest(self.op_id, outcome, self.backup_id or ""),
                             detail={"op": self.kind, "phase": self.phase, "backup": self.backup_id or ""})
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 审计写不进去不改写数据操作的结论
            log.exception("数据操作 %s 的审计没写下去（%s）", self.op_id, outcome)

    async def _forward(self) -> None:
        """committed 之后只做前向收尾（备份保留策略、暂存 / TRASH 清理）：绝不再从备份回退。
        收尾失败不影响「数据已经换成目标态」这个结论：记录留到下次启动再收一次，等待方照常拿到成功。"""
        self.audit("committed")
        try:
            if self.cleanup_fn is not None:
                r = self.cleanup_fn()
                if asyncio.iscoroutine(r):
                    await r
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 原 best-effort 捕获，收窄后保持静默
            log.exception("数据操作 %s 已提交，收尾没做完：记录留着，下次启动再收一次", self.op_id)
            return
        self._clear_record()  # 终态与收尾都落地了，记录才删

    async def _abort(self, err: BaseException) -> None:
        app = self.app
        try:
            await self._settle_threads()  # 还在跑的线程先跑完：不能一边回滚、一边有写者继续动文件
            self.fail_reason = REASON.get(type(err).__name__, "中途失败")
            if self._mutated and self.backup_id:  # applying 已落盘 = 数据可能已经不是原来的：只能按备份回退
                log.warning("数据操作 %s（%s）没做完（%s），用备份 %s 回到之前", self.op_id, self.kind, type(err).__name__, self.backup_id)
                self.phase = PHASE_ROLLING_BACK
                # 盘上的 applying 记录已经说明了方向（按备份回退），这条结论记录写不下去也不能放弃回退
                self._write_record(best_effort=True)
                try:
                    if self.rollback_fn is None:
                        raise RuntimeError("这次操作没有定义回退材料")
                    with admission.owned(self.op_id):  # 回退也是这个操作在写它正在替换的资源
                        r = self.rollback_fn()
                        if asyncio.iscoroutine(r):
                            await r  # 回退自己决定哪几步放线程（改库要在事件循环线程，重建版本库在线程）
                        # 同步回退在上面那次调用里已经执行完（返回的是值不是协程），不再另起线程空等
                except BaseException:  # 回退失败：保留记录与材料、写入口不放行——不删标记假装正常
                    log.exception("数据操作 %s 回退失败：保留记录与材料，相关写入口保持关闭", self.op_id)
                    self.phase = PHASE_FAILED
                    self._write_record(best_effort=True)
                    self._keep_open = True
                    # 回退失败就是一份待决残留：和启动时读到的同一条路（recovery.status / decide 要能处理，不能只有重启才知道）
                    of(app).pending = pending_record(kind=self.kind, backup_id=self.backup_id, op_id=self.op_id,
                                                     phase=self.phase)
                    self.error = self._rpc_error(
                        "internal", "The operation failed and the previous data could not be restored. Find the backup in Settings › Backup & reset › Automatic backups."
                        if app.cfg.language == "en" else f"{OP_NAME.get(self.kind, '操作')}失败，未能恢复原数据。请到设置 › 备份与重置 › 自动备份查看操作前的备份。")
                else:
                    self.phase = PHASE_ROLLED_BACK
                    self.audit("rolled_back")
                    self._write_record(best_effort=True)
                    self._clear_record()
                    self.error = self._rpc_error("rolled_back", self._rollback_note())
            else:
                # 还没到 applying = 还没动数据（校验 / 空间 / 备份 / 阶段记录写不下去）：原错误照旧往上，数据一点没动。
                # 记录一并清掉：盘上那份 prepared 记录不能留给下次启动当回退依据（它证明不了已经动过什么）
                if self.journalised:
                    self._clear_record()
                self.error = err if isinstance(err, Exception) else RuntimeError(f"{self.kind}: {type(err).__name__}")
        finally:
            await self._finish()

    async def _settle_threads(self) -> None:
        """等这次操作派出去的线程真的结束；线程自己的错误只记日志（主路径的 try 已经处理过）。"""
        pending = [j for j in self._jobs if not j.done]
        if pending:
            await asyncio.wait([asyncio.wrap_future(j._fut) for j in pending])
        for job in list(self._jobs):
            err = job.error
            if err is not None:
                log.info("数据操作 %s 收尾时线程报错：%r", self.op_id, err)
        self._jobs.clear()

    def _rpc_error(self, code: str, message: str) -> BaseException:
        from ..base.rpc_base import RpcError

        return RpcError(code, message)

    def _rollback_note(self) -> str:
        from . import data_controls

        return data_controls._rollback_note(self.app, self.kind, self.backup_id or "", self.fail_reason or "中途失败")

    async def _finish(self) -> None:
        app = self.app
        if self.resources:
            if self._keep_open:
                app.admission.keep(self.resources, self.op_id)
            else:
                app.admission.release(self.resources, self.op_id, bump=self.phase == PHASE_COMMITTED)
        if not self._keep_open:  # 回退失败时暂存目录可能就是恢复材料，不能删
            self._drop_stage()
        if self._hold is not None:
            h, self._hold = self._hold, None
            try:
                await h.__aexit__(None, None, None)  # 解冻：排着的消息送进聊天（用的是换完的新库）
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 原 best-effort 捕获，收窄后保持静默
                log.exception("数据操作 %s 解冻失败", self.op_id)
        if self.on_finish is not None:
            try:
                r = self.on_finish()
                if asyncio.iscoroutine(r):
                    await r
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 原 best-effort 捕获，收窄后保持静默
                log.exception("数据操作 %s 的收尾回调失败", self.op_id)
        if self._locked:
            self._locked = False
            ctx, self._lock_ctx = self._lock_ctx, None
            if ctx is not None:
                await ctx.__aexit__(None, None, None)
        if self.error is not None and not isinstance(self.error, Exception):
            self.error = RuntimeError(f"{self.kind}: {type(self.error).__name__}")
        self._ready.set()

    def _drop_stage(self) -> None:
        if self.stage is None:
            return
        try:
            oscompat.rmtree(self.stage, ignore_errors=True)
        except OSError:
            log.warning("数据操作 %s 的暂存目录没删掉：%s", self.op_id, self.stage)
        self.stage = None

    # ---------- 持久记录 ----------
    def _record(self) -> dict:
        app = self.app
        return {"format": FORMAT, "version": VERSION, "op_id": self.op_id, "op": self.kind, "kind": self.kind,
                "phase": self.phase, "backup_id": self.backup_id, "resources": list(self.resources),
                "params": dict(self.params), "stage": str(self.stage) if self.stage else None,
                "epochs": dict(self.epochs), "epoch": app.epoch, "started_at": self.started_at, "updated_at": int(now() * 1000)}

    def _write_record(self, *, best_effort: bool = False) -> None:
        """阶段记录落盘。记录是继续的前提：写不下去（盘满 / 目录不可写）就抛 JournalFailed，
        调用方在动数据之前收尾；只有 abort 里「已经在回退 / 已到失败终态」这两条路用 best_effort ——
        盘上那份 applying 记录已经说明了方向，结论写不下去也不能放弃回退。"""
        if not self.journalised:
            return
        try:
            oscompat.write_atomic(record_path(self.app), json.dumps(self._record(), ensure_ascii=False, indent=1))
        except OSError as e:
            if best_effort:
                log.exception("数据操作 %s 的结论记录没写下去（%s）：盘上的记录已说明方向，回退照做", self.op_id, self.phase)
                return
            log.exception("数据操作 %s 的阶段记录没写下去（%s）：没有恢复依据，破坏性动作一步都不做", self.op_id, self.phase)
            raise JournalFailed(f"{OP_NAME.get(self.kind, self.kind)}没开始：目录写不进去（{type(e).__name__}）") from e

    def _clear_record(self) -> None:
        if not self.journalised:
            return
        rec = read_record(self.app)
        if rec is not None and rec.get("op_id") not in (None, self.op_id):
            log.warning("记录 %s 已被另一次操作接手，不清", rec.get("op_id"))  # 不该发生（同一时间只有一个操作）
            return
        record_path(self.app).unlink(missing_ok=True)


class Manager:
    """进程内的操作登记：强引用正在跑的操作（请求走了它也得活着），同一时间只有一个。"""

    def __init__(self, app: "App"):
        self.app = app
        self.ops: dict[str, DataOperation] = {}
        self.current: DataOperation | None = None
        self.pending: dict | None = None  # 启动时读到的旧格式残留 / 回退失败：待操作者决定，写入口关着

    def start(self, kind: str, **kw: Any) -> DataOperation:
        self.ops = {oid: o for oid, o in self.ops.items() if o.running()}  # 只留还在跑的：强引用不能变成长期泄漏
        op = DataOperation(self.app, kind, **kw)
        self.ops[op.op_id] = op
        self.current = op
        op.start()
        log.info("数据操作 %s（%s）开始：资源 %s", op.op_id, kind, ",".join(op.resources) or "-")
        return op

    def changing(self) -> bool:
        """有没有正在整份替换数据的操作（导出这类只跑线程的不算）。"""
        op = self.current
        return op is not None and op.running() and bool(op.resources)


def of(app: "App") -> Manager:
    m = getattr(app, "_data_ops", None)
    if m is None:
        m = app._data_ops = Manager(app)
    return m


# ---------- 记录读写（启动恢复也走这里） ----------

def record_path(app: "App") -> Path:
    return app.cfg.data_dir / RECORD


def read_state(app: "App") -> "tuple[str, dict | None]":
    """'none' 没有记录；'record' 带格式版本的新记录；'legacy' 旧版本留下的 MARK（含读不出来的）。
    legacy 一律不自动回退——证明不了方向的历史不能靠猜。"""
    p = record_path(app)
    try:
        raw = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "none", None
    except OSError:
        return "legacy", None
    try:
        v = json.loads(raw)
    except ValueError:
        return "legacy", None
    if isinstance(v, dict) and v.get("format") == FORMAT:
        return "record", v
    return "legacy", (v if isinstance(v, dict) else None)


def read_record(app: "App") -> dict | None:
    state, rec = read_state(app)
    return rec if state == "record" else None


def pending_record(*, kind: str | None, backup_id: str | None, op_id: Any, phase: str) -> dict:
    """一份待决残留（回退失败 / 旧格式）：当前数据不动、备份与写入口都留着，交给操作者在 recovery.decide 里明确选一条。
    不管是启动时回退失败还是本进程里回退失败，都走同一条路——recovery.status 看得见、decide 能处理。
    关着这些资源的属主不记在这里：它此刻就在 admission 的门上（接手方按门上的属主换过去才是真的「交接」）。"""
    return {"legacy": False, "op": kind, "backup_id": backup_id, "phase": phase, "op_id": op_id,
            "why": "rollback_failed"}


def recover(app: "App", *, backend: Any) -> "tuple[str, str] | None":
    """Core 启动、App.init 之前（App.open(recover=True)）：按记录里的明确结论收尾，不按文件在不在猜方向。
    backend 提供 roll_back(kind, backup_id, stage) / forward(rec) / clean_partials() / prune()。
    返回 (kind, backup_id) 表示这次真的回退过（调用方 init 完再在主聊天说明），否则 None。"""
    state, rec = read_state(app)
    if state == "none":
        app.admission.reset()  # 正常启动：不继承上个进程的门
        backend.clean_partials()
        backend.prune()
        return None
    if state == "legacy":
        _old_mark_pending(app, rec)
        return None
    phase = str(rec.get("phase") or "")
    kind, backup_id = str(rec.get("op") or rec.get("kind") or ""), str(rec.get("backup_id") or "")
    stage = Path(str(rec["stage"])) if rec.get("stage") else None
    if phase == PHASE_COMMITTED:
        log.warning("上次%s已经提交（%s）：只做前向收尾，绝不从备份回退", OP_NAME.get(kind, kind), rec.get("op_id"))
        app.admission.reset()
        try:
            backend.forward(rec)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 原 best-effort 捕获，收窄后保持静默
            log.exception("已提交数据的收尾没做完：保留记录，下次启动再收；写入口照常")
            return None
        record_path(app).unlink(missing_ok=True)
        backend.clean_partials()
        backend.prune()
        return None
    log.warning("上次%s换库到一半就被停掉了（阶段 %s，记录 %s）：按记录回退到开始前的状态", OP_NAME.get(kind, kind), phase or "?", rec.get("op_id"))
    try:
        backend.roll_back(kind, backup_id, stage)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # # 恢复材料不可读 / 回退失败：当前数据与原备份都不动，记录留着，相关写入口不放行
        log.exception("中断的%s回退失败：保留记录与材料，等操作者处理", OP_NAME.get(kind, kind))
        resources = tuple(rec.get("resources") or admission.ALL)
        owner = f"recover:{rec.get('op_id') or '?'}"
        app.admission.keep(resources, owner)
        of(app).pending = pending_record(kind=kind, backup_id=backup_id, op_id=rec.get("op_id"), phase=phase)
        return None
    record_path(app).unlink(missing_ok=True)
    of(app).pending = None
    app.admission.reset()
    backend.clean_partials()
    backend.prune()
    return kind, backup_id


def resolve_keep(app: "App") -> None:
    """操作者选择「保留当前数据、只做一致性收尾」：旧线索与可能属于旧操作的 TRASH 一起清掉，
    收回旧读连接与工作区缓存，换代并放开写入口。不碰数据库里的任何一行、也不动原备份。"""
    record_path(app).unlink(missing_ok=True)
    oscompat.rmtree(app.cfg.data_dir / "reset-trash", ignore_errors=True)
    try:
        app.db.reopen_readers()
        app.ws.invalidate()
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 收尾尽力：读池 / 缓存收拾不了不该让这一步失败
        log.exception("保留当前数据时收拾旧句柄失败")
    of(app).pending = None
    app.admission.reset()


def _old_mark_pending(app: "App", rec: dict | None) -> None:
    """旧版本留下的 data-op.json 没有格式版本：分不清「跨对象操作真的中断」和「已经改过数据、请求被取消后又收下了新消息」。
    两条路都会丢东西（回退 = 丢掉备份之后的变化；当成成功 = 放行半改写状态），所以两样都不做：
    当前数据不动、原备份与 TRASH 不清，相关写入口继续关着，把这份残留交给操作者决定。"""
    log.warning("发现旧版本残留的换库标记（没有格式版本）：不自动回退、不清理，等操作者选择")
    of(app).pending = {"legacy": True, "op": (rec or {}).get("op"), "backup_id": (rec or {}).get("backup_id"),
                       "started_at": (rec or {}).get("started_at"), "why": "legacy_ambiguous"}
    app.admission.keep(admission.ALL, "recover:legacy")
    log.warning("旧残留没解决之前，工作区与记忆的写入保持关闭（导出、下载备份不受影响）")
