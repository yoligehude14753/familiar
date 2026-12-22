# 维护准入：数据操作（导入 / 恢复 / 重置）整份替换某些资源时，和这些资源的「最终提交属主」之间的唯一一道短提交门。
# 为什么要有它：freeze 只管停新回合，_busy() 只看回合，db.exclusive() 只管库锁——都不等于「没有别的写者正在往这些文件里落最后一步」。
# 线上能出事的正是这些旁路：换库在 await 重建时，memory.files.put 从记忆操作线程里把工作区文件写了一版；或者一方刚进入最终提交段、另一方已经开始取备份。
# 这一道门只做三件事，别的都不做（不排队、不重试、不记账、不给全局文件系统加串行）：
#   1) 写属主：进入最终提交段之前 writer(资源) 登记一次在途提交；资源正在被替换就当场拒绝（MaintenanceBusy），不进入提交段。
#   2) 维护方：acquire(资源, op_id) 在同一个锁里先原子地关掉这些资源的新准入、再等已有的在途提交真正结束（不是「恰好没有并发请求」）。
#   3) 换代：release(bump=True) 把资源代 +1，之后再拿旧代 token 来提交的意图（排队时取的代）一律拒绝（StaleEpoch），不能把旧快照写进新数据。
# 用法：
#   with admission.writer("workspace"): ...最终落盘...
#   token = admission.token("memory")        # 进入本次工作前取代，排队 / 跨步骤意图带着它
#   with admission.writer("memory", token): ...
#   async with admission.GATE.acquire_async(["workspace", "memory"], op_id): ...备份、改写、重建...
# 在途提交里可以有 await（git 提交、慢盘）：维护方等的是计数清零，不是阻塞锁；所以取的资源顺序固定（按名字排序）不会死锁。
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import threading
import time
from typing import Iterator

log = logging.getLogger("pam.admission")

# 资源名：各自对应一个真实的写属主入口（不是 RPC 方法名）。新增资源必须同时接上一个属主，否则这道门对它没有意义。
DB = "db"  # 主库（DB.write）
DIARY = "diary"  # 日记库（store._lock）
WORKSPACE = "workspace"  # 工作区文件 + 版本库（Workspace.write / commit）
MEMORY = "memory"  # 记忆文件的最终提交（memory.files.put 那条写属主）
RAW = "raw"  # 原始摄取仓
USERDIRS = "userdirs"  # raw/ browser/ wf_runs/ ... 这些用户目录（重置时搬走）
EXPORTS = "exports"  # 导出包 / 备份下载副本
BACKUPS = "backups"  # 自动备份
ALL = (DB, DIARY, WORKSPACE, MEMORY, RAW, USERDIRS, EXPORTS, BACKUPS)

# 正在执行维护的操作自己也要写这些资源（换库、重建、重放遗忘记录）：它的写入不算「新来的提交」，
# 靠一个只在它自己的执行上下文里为真的标记认出来——不是给某条 RPC 名字开后门。
_OWNER: contextvars.ContextVar[str | None] = contextvars.ContextVar("pam_admission_owner", default=None)


@contextlib.contextmanager
def owned(op_id: str):
    """这个操作在自己的执行上下文里写它正在替换的资源：写属主侧门放行（换成别的上下文照旧拒绝）。"""
    tok = _OWNER.set(op_id)
    try:
        yield
    finally:
        _OWNER.reset(tok)


def current() -> str | None:
    return _OWNER.get()


class MaintenanceBusy(RuntimeError):
    """这项资源整份替换中：新来的提交不许进入最终提交段（拒绝，不排队——排队就是「等开门再写旧快照」）。"""

    def __init__(self, resource: str, op_id: str = ""):  # default-ok: 只用于错误文案
        self.resource, self.op_id = resource, op_id
        super().__init__(f"{resource} 正在被数据操作 {op_id or '?'} 整份替换，这次提交不能进")


class StaleEpoch(RuntimeError):
    """提交带着替换前取的代：这份意图是旧数据上算的，落到新数据上就是回写旧快照。"""

    def __init__(self, resource: str, token: int, epoch: int):
        self.resource, self.token, self.epoch = resource, token, epoch
        super().__init__(f"{resource} 已经换过一代（提交带第 {token} 代，现在是第 {epoch} 代）")


class DrainTimeout(RuntimeError):
    """等在途提交结束等过了头：不猜它们做完了，宁可让这次操作失败在动数据之前。"""

    def __init__(self, resource: str, n: int, timeout_s: float):
        self.resource, self.n, self.timeout_s = resource, n, timeout_s
        super().__init__(f"等 {resource} 上 {n} 个在途提交结束超过 {timeout_s:g} 秒")


class Gate:
    """一个进程一道门（本进程只有一个 Core 数据目录）。全部状态由同一个 Condition 保护：
    关准入、查在途、换代、登记在途提交必须彼此原子，否则「检查完再写」之间就能插进一个写者。"""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._maint: dict[str, str] = {}  # 资源 -> 持有它的 op_id
        self._active: dict[str, int] = {}  # 资源 -> 此刻在最终提交段里的写者数
        self._epoch: dict[str, int] = {r: 0 for r in ALL}
        self._waiting: dict[str, int] = {}  # 上次 acquire 在等谁（只用于日志与诊断）

    # ---------- 写属主侧 ----------
    def token(self, resource: str) -> int:
        """这份工作开始时资源在第几代；排队 / 跨步骤的意图带着它，最终提交段里核对。"""
        with self._cond:
            return self._epoch.get(resource, 0)

    def busy(self, resource: str) -> str | None:
        """资源正被哪个操作替换（没有就是 None）。只读，不给写路径用。"""
        with self._cond:
            return self._maint.get(resource)

    def held(self) -> dict[str, str]:
        with self._cond:
            return dict(self._maint)

    @contextlib.contextmanager
    def writer(self, resource: str, token: int | None) -> Iterator[int]:
        """进入最终提交段：登记在途提交。资源正被替换 / 代不对，当场抛错（调用方自己决定变成哪个 RPC 错误）。
        出了这段（含异常）就出账，维护方等的计数才会往前走。"""
        with self._cond:
            holder = self._maint.get(resource)
            own = holder is not None and holder == _OWNER.get()
            if holder is not None and not own:
                raise MaintenanceBusy(resource, holder)
            cur = self._epoch.get(resource, 0)
            if token is not None and token != cur and not own:
                raise StaleEpoch(resource, token, cur)
            self._active[resource] = self._active.get(resource, 0) + 1
            self._cond.notify_all()
        try:
            yield cur
        finally:
            with self._cond:
                left = self._active.get(resource, 1) - 1
                if left > 0:
                    self._active[resource] = left
                else:
                    self._active.pop(resource, None)
                self._cond.notify_all()

    # ---------- 维护方侧 ----------
    def acquire(self, resources: "tuple[str, ...] | list[str]", op_id: str, timeout_s: float = 120.0,
                *, take_over: str | None = None) -> dict[str, int]:
        """关掉这些资源的新准入，再等已有在途提交真正结束。返回取到时的代（操作据此判断自己换的是第几代）。
        take_over 给了属主名字 = 这批资源正被「待决恢复」的隔离关着，这次由这个操作接手：属主在同一个锁里换成 op_id，
        中间不存在「门开着、又没属主」的那一瞬（原来是先 reset 再重新关，缝里的写入会落到半改写的状态）。
        必须在工作线程里调（会阻塞）：事件循环里用 acquire_async。"""
        res = tuple(dict.fromkeys(resources))
        unknown = [r for r in res if r not in ALL]
        if unknown:
            raise ValueError(f"没有这种资源：{unknown}")
        order = sorted(res)  # 固定顺序：两个维护方也不会互相咬住
        deadline = time.monotonic() + timeout_s if timeout_s else None
        with self._cond:
            for r in order:
                holder = self._maint.get(r)
                if holder is not None and holder != op_id and holder != take_over:
                    raise MaintenanceBusy(r, holder)
            for r in order:
                self._maint[r] = op_id
            try:
                for r in order:
                    while self._active.get(r, 0) > 0:
                        left = None if deadline is None else deadline - time.monotonic()
                        if left is not None and left <= 0:
                            raise DrainTimeout(r, self._active.get(r, 0), timeout_s)
                        self._waiting[r] = self._waiting.get(r, 0) + 1
                        try:
                            self._cond.wait(left)
                        finally:
                            self._waiting[r] -= 1
            except BaseException:
                for r in res:  # 没拿到就整组放回去，不留半开的门
                    if self._maint.get(r) == op_id:
                        self._maint.pop(r, None)
                self._cond.notify_all()
                raise
            return {r: self._epoch.get(r, 0) for r in res}

    async def acquire_async(self, resources, op_id: str, timeout_s: float = 120.0, *,
                            take_over: str | None = None) -> dict[str, int]:
        """事件循环里的调用方：等待挪到工作线程，循环不跟着一起停。"""
        return await asyncio.to_thread(self.acquire, resources, op_id, timeout_s, take_over=take_over)

    def release(self, resources, op_id: str, *, bump: bool = True) -> None:
        """放开这些资源：bump=True 表示这次确实换出了新数据（代 +1，旧代意图此后一律拒绝）。"""
        res = tuple(dict.fromkeys(resources))
        with self._cond:
            for r in res:
                if self._maint.get(r) != op_id:
                    continue
                self._maint.pop(r, None)
                if bump:
                    self._epoch[r] = self._epoch.get(r, 0) + 1
            self._cond.notify_all()

    def keep(self, resources, op_id: str) -> None:
        """保持关闭（恢复失败、证据不全、旧格式待决）：写入口不放行，等操作者处理完再 release。"""
        with self._cond:
            for r in resources:
                self._maint[r] = op_id
            self._cond.notify_all()

    def release_owner(self, op_id: str) -> None:
        """放开某个属主名下还挂着的全部资源（待决残留被一次新操作接手之后，它名下剩下的这些没人再管了）。
        代照常 +1：这些资源上一代的数据不再可信，旧代意图不能落进来。"""
        with self._cond:
            for r in [r for r, h in self._maint.items() if h == op_id]:
                self._maint.pop(r, None)
                self._epoch[r] = self._epoch.get(r, 0) + 1
            self._cond.notify_all()

    def reset(self) -> None:
        """没有记录、也没有待决残留时清干净：正常启动路径不该继承上个进程的门。"""
        with self._cond:
            self._maint.clear()
            self._active.clear()
            self._waiting.clear()
            self._cond.notify_all()

GATE = Gate()


def gate() -> Gate:
    return GATE


def writer(resource: str, token: int | None):
    return GATE.writer(resource, token)


def token(resource: str) -> int:
    return GATE.token(resource)


