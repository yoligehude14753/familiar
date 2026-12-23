# 登记表（docs/design/task-system.md）：此刻有哪些「要调用大模型的事」、各自排到第几、做到哪一步、等了多久、是哪次启动记下的。
# 一句话：job ＝ 一次正在或将要调模型的执行，由 (kind, key) 唯一确定（job_id = "<kind>:<key>"，同时就是以后挂到用量账本 run_ref 的那个值）。
#   活账（内存）上做准入、状态迁移；持久化块（kv `jobs.registry`，不升库版本）只存重启要接上的：排队 / 等算力的 job，和在办 job 的最小接续信息（boot_id、stage、key）。
#   池里「已用」＝登记表里所有持有之和（派生，不单独存）；持有按状态算（§3.5）：排队不占，starting / running / parked / paused 占，等算力只占在办总数，终态和 awaiting_user 当场全放。
#   不管资源类（命令沙箱 / 云电脑 / 浏览器窗口 / 手机后台屏）：那些归「运行环境管理」，两边只靠 job_id 和 lease.lost / lease.paused / env.needs_user 三个事件对接（见 on_env_event）。
# 重活（不调模型）也进这本账：jobs/heavy.py 直接 begin / finish，source = native、via = heavy，不依赖镜像和分步开关；占 heavy 池、不占「在办总数」。
# 用法：reg = app.jobs.registry；reg.begin("loop_round", gid, label=…, claims=[("jobs", 1)]) → Job；reg.transition(job, "running")；reg.finish(job, "failed", "原因")；reg.used("jobs")。
# 任何方法都不在数据通路上：调用方（镜像、闸门）自己兜住异常，登记表出错不能挡任何一件事。
from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable

from ..base.outcome import best_effort
from ..store.db import new_id, write_off_loop

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.jobs")
KV = "jobs.registry"
_SAVE_WARNING = "登记表快照落盘失败会影响重启接续，当前准入仍以活账为准"
_pending = ContextVar("registry_pending", default=None)


def _pending_writes():
    pending = _pending.get()
    if pending is not None:
        try:
            if pending[0] is asyncio.current_task():
                return pending[1]
        except RuntimeError:
            pass
    return None


async def _await_writes(writes):
    """等一批登记表落盘任务结束；取消了也等线程落完盘再把取消传出去。"""
    cancelled = None
    seen = set()
    for worker in writes:
        if id(worker) in seen:
            continue
        seen.add(id(worker))
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError as exc:
                cancelled = exc
        worker.result()
    if cancelled is not None:
        raise cancelled


@asynccontextmanager
async def offload_saves():
    """活账仍由当前协程维护，只把序列化好的快照交给线程；退出前等落盘。"""
    writes = []
    token = _pending.set((asyncio.current_task(), writes))
    try:
        yield
    finally:
        _pending.reset(token)
        await _await_writes(writes)


@contextmanager
def defer_saves():
    """同步入口在事件循环里调用时复用同一套延迟落盘：当前任务已有 offload_saves / defer_saves 批次就并进去；
    没有运行中的任务（纯同步调用）时照旧由 Registry.save() 同步写。批次里的任务由登记表记着，退出后继续跑、flush 等它们。"""
    try:
        owner = asyncio.current_task()
    except RuntimeError:
        owner = None
    if owner is None or _pending_writes() is not None:
        yield
        return
    writes = []
    token = _pending.set((owner, writes))
    try:
        yield
    finally:
        _pending.reset(token)


def after_save(callback):
    writes = _pending_writes()
    if writes:
        writes[-1].add_done_callback(lambda _: callback())
    else:
        callback()


SAVE_CAP = 500  # 持久化块最多存几条（kv 是整张取整张存，只适合几百条以内）

# ---------- 状态机（§3.4） ----------
QUEUED, STARTING, RUNNING, PARKED, WAITING_COMPUTE, PAUSED, AWAITING_USER, ORPHANED = (
    "queued", "starting", "running", "parked", "waiting_compute", "paused", "awaiting_user", "orphaned")
SUCCEEDED, FAILED, CANCELLED, EXPIRED, MERGED = "succeeded", "failed", "cancelled", "expired", "merged"
TERMINAL = frozenset({SUCCEEDED, FAILED, CANCELLED, EXPIRED, MERGED})
NEEDS_REASON = frozenset({FAILED, CANCELLED, EXPIRED})  # 「不允许空原因的失败」（task-system §3 第 4 条）
ACTIVE_STATES = frozenset({STARTING, RUNNING, PARKED, PAUSED})  # 占名额的在办状态（排队 / 等算力 / awaiting_user 另算）
# 图里画出来的迁移之外，补了几条现实里一定会走的（报告「状态机的扩展」一节）：
#   queued/starting 直接到终态（放行了没来得及调模型就收工、或排队时被主人撤）；镜像第一次看到时事情已经在做（登记时可以直接是 running）；
#   waiting_compute → queued / starting 不画（闸门里转回在办走 starting）；awaiting_user 可以被取消 / 记失败（没人批准就被用户撤掉）。
# 第二阶段补的（设计文档 §3.4「实现里补的迁移」）：queued ↔ paused（静音，paused 不占名额）、waiting_compute → queued / merged、判断 → 做的阶段交接走 Registry.handoff（running → queued，stage 前进，只给 card_gen）。
LEGAL: dict[str, frozenset[str]] = {
    QUEUED: frozenset({STARTING, RUNNING, CANCELLED, EXPIRED, MERGED, FAILED, SUCCEEDED, WAITING_COMPUTE, PAUSED}),
    STARTING: frozenset({RUNNING, PARKED, WAITING_COMPUTE, PAUSED, AWAITING_USER, ORPHANED, SUCCEEDED, FAILED, CANCELLED}),
    RUNNING: frozenset({PARKED, WAITING_COMPUTE, PAUSED, AWAITING_USER, ORPHANED, SUCCEEDED, FAILED, CANCELLED}),
    PARKED: frozenset({RUNNING, PAUSED, AWAITING_USER, ORPHANED, SUCCEEDED, FAILED, CANCELLED, EXPIRED}),
    WAITING_COMPUTE: frozenset({RUNNING, STARTING, EXPIRED, CANCELLED, ORPHANED, FAILED, SUCCEEDED, QUEUED, MERGED}),
    PAUSED: frozenset({RUNNING, CANCELLED, FAILED, ORPHANED, SUCCEEDED, QUEUED, EXPIRED}),
    AWAITING_USER: frozenset({CANCELLED, FAILED, SUCCEEDED, EXPIRED}),
    ORPHANED: frozenset({QUEUED, FAILED}),
}


class IllegalTransition(ValueError):
    pass


# ---------- kind 清单（§3.2）：今天算不算在办总数、目标态算不算、是不是 LLM 的事 ----------
@dataclass(frozen=True)
class KindSpec:
    counts_now: bool        # 今天闸门是否把它计入「在办总数」（步 1–4 逐项原样，不改）
    counts_target: bool     # 设计文档 §3.2 的目标态
    llm: bool = True        # 执行过程会不会走模型门
    env_owned: bool = False  # 生命周期归运行环境（命令沙箱、云电脑、浏览器窗口、手机屏）：这里只为「逐项原样」保留它在闸门总数里的那一份，下一阶段移交
    # 以下是策略表字段（jobs/policy.py 读 runs.toml 的 [work.kinds.<名字>]；P3 §4.3）。LLM 类各行保持默认，只有重活类型会改它们
    where: str = "loop"      # loop / thread / process / exec：在哪里执行
    resource: str = ""       # 占哪个执行资源（jobs/resources.py 的 resource_id，容量在 [work.resources]）；空 = 不占资源、只登记和计时
    timeout_s: float = 600.0
    grace_s: float = 1.0
    retries: int = 0
    replay: str = "never"    # safe / never / drop：上次启动没做完的怎么办（对账 enforce 用）
    result: str = "inline"   # inline / file
    output_cap: int = 262144
    drain: str = "cancel"    # wait / cancel / ignore：关停时


KINDS: dict[str, KindSpec] = {
    "turn": KindSpec(False, False),                      # 用户当面一轮：只读镜像行，不计数不排队
    "card_gen": KindSpec(True, True),                    # 主动判断 / 工单（现在是两张票，步 5 才合成一个 job）
    "delegated": KindSpec(True, True),                   # 一件交办的根 job（jobs.delegated.root：点「好，去办」登记，子项记在它名下，做完交回时收口）
    "option_completion": KindSpec(True, True),                 # 「选项补充」（用户 11-16：选项统一成「模型一并输出或单独的选项 agent」，优先级最高、走用户当面档；实现是 pam.option_agent，它每次单独补选项都在这里登记：闸门不排它的队，计在在办总数里）
    "loop_round": KindSpec(True, True),                  # 目标一圈
    "scheduled_run": KindSpec(True, True),               # 定时任务一次运行（提醒计数不排队）
    "ingest_batch": KindSpec(True, True),                # 摄入一批
    "pipeline_step": KindSpec(True, True),              # 管线里调模型的一步：向闸门要票、计入总数（jobs/steps.py）；纯脚本步骤不进
    "subagent": KindSpec(True, True),                    # 子任务（交办子项，delegated_rows 里计数）
    "workflow_run": KindSpec(True, True),                # 工作流（同上）
    "phone_task": KindSpec(True, True),                  # 手机任务的模型部分（屏幕归运行环境）
    "browser_task": KindSpec(True, True),                # 浏览器任务的模型部分（窗口归运行环境）
    "command": KindSpec(True, False, llm=False, env_owned=True),  # 转后台的命令：不是 LLM 的事，闸门今天却数它（逐项原样），目标态移出
    "heavy_selftest": KindSpec(False, False, llm=False, where="process", timeout_s=30.0),  # 重活执行器的自检类型（runs.toml [work.kinds.heavy_selftest]）；别的重活类型由 M41 在策略表里加，不在这里逐个列
}
# 这些活不调模型：不经镜像登记（J26；media_text = 录音转文字，用本机识别模型，设计 §15 Q6 推荐项 A）。
# 它们今天仍占名额（闸门给定时作业的每一次运行开票计入总数），池里作为「登记表外的占用」读（pools.external）。
# 重活（不调模型、占 CPU 的那几处）改走 app.job_manager.heavy 登记（jobs/heavy.py，单列名额池 heavy，不占在办总数），不经镜像；这个集合的去留归 M44
NOT_JOBS = frozenset({"trash_purge", "ingest-ttl", "self_update", "media_text"})

# 状态 → 各池持有。jobs 池见 holds()；这里是其余名额类池的规则
# 「停在等人」的状态：等你回话 / 已暂停 / 被你接管。进入时统一盖一个截止（Job.deadline_at），离开时清掉；到点由 jobs/expiry.py 一个入口收成「过期」。
WAITING_STATES = frozenset({PARKED, AWAITING_USER, PAUSED})
DEFAULT_WAIT_EXPIRE_S = 7 * 86400


_wait_expire_source: Callable[[], Any] | None = None


def set_wait_expire_source(fn: Callable[[], Any] | None) -> None:
    """登记「停在等人最多留多久（秒）」的读法（装配时登记配置表 PAM_JOB_WAIT_EXPIRE_S；本层不 import 配置模块）。没登记时按默认 7 天。"""
    global _wait_expire_source
    _wait_expire_source = fn


def wait_expire_s() -> float:
    """停在等人的状态最多留多久（配置表 PAM_JOB_WAIT_EXPIRE_S，默认 7 天；0 = 不过期）。读不出来按默认，不挡登记。"""
    try:
        return max(0.0, float(_wait_expire_source())) if _wait_expire_source is not None else float(DEFAULT_WAIT_EXPIRE_S)
    except Exception:  # noqa: BLE001
        return float(DEFAULT_WAIT_EXPIRE_S)


SLOT_HOLD_STATES = frozenset({STARTING, RUNNING, PARKED, PAUSED})


OWNER_FAMILIAR = "familiar"
OWNER_UNKNOWN = "unknown"  # v1 在办快照未保存 owner，不能猜成 familiar 或 user
NO_PARENT = ""
NO_SESSION = ""
NO_DELEGATION = ""
MIRRORED = ""
SYSTEM_ORIGIN = "system"


@dataclass
class Job:
    kind: str
    key: str
    label: str = ""
    owner: str = field(kw_only=True)                  # user / familiar / friend:<share>:<member>
    origin: str = field(kw_only=True)
    via: str = field(kw_only=True)                        # 这一件是谁投影进来的：gate = 闸门原生（闸门每次变化自己同步）；空 = 镜像来的
    tier: int | None = None              # 取 origins.TIER 的下标（model_gate.TIERS 的名字），管理器不另造档位表
    delegated: bool = False              # 是不是交办（§4.2）；步 8 之前沿用「闸门计数不排队」那一类（gate.DELEGATED_KINDS）
    delegation_id: str = field(kw_only=True)
    attended: bool = False
    claims: list[tuple[str, int]] = field(default_factory=list)   # 声明要占的名额 [(池, 数)]
    state: str = QUEUED
    state_since: float = 0.0
    reason: str = ""
    reason_code: str = ""
    stage: str = ""                      # card_gen：judge / make / deliver
    parent: str = field(kw_only=True)                     # 父 job 的 job_id
    session_id: str = field(kw_only=True)
    enq_at: float = 0.0                  # 第一次进队的墙钟时刻，先来后到按它，跨阶段 / 重启不重置
    user_pin: str = "none"               # front / none / back（步 9 才用）
    pinned_at: float = 0.0
    admitted_at: float = 0.0
    heartbeat_at: float = 0.0
    lease_until: float = 0.0
    deadline_at: float = 0.0
    wait_since: float = 0.0              # 当前等待状态的起点（等算力：真正开始等的时刻，不是 created_at 上界）
    wait_kind: str = ""                  # queued / compute / paused / awaiting_user
    expire_at: float = 0.0               # 统一等待规则算出的到期时刻
    attempt: int = 1
    max_attempts: int = 1
    retry_of: str = ""
    outcome: str = ""
    outcome_reason: str = ""
    boot_id: str = ""                    # 最后写这条记录的那次启动
    rank: int = 3                        # 闸门票的排队级别（admission.RANKS 的下标）；闸门票落在这里，不再另存 kv task_gate.queue
    gate_kind: str = ""                  # 闸门票的 kind（proactive_judge / proactive_work / loop / scheduled / ingest …）；空 = 不是闸门里的票
    gate_key: str = ""                   # 闸门票的 key（工单的票按所属触发合进 card_gen:trg:<触发>，job_key 与票的 key 不同，所以单存）
    gate_reason: str = ""                # 票为什么排着（busy / full）或等算力的原因
    resources: list = field(default_factory=list)   # 运行中心「占了什么」（会话、设备、浏览器窗口、接管）；owner 登记 / 更新时写
    counts: bool = True                  # 是否计入「在办总数」（jobs 池）；按 KINDS[kind].counts_now 定，镜像 / 闸门不另改
    delivered_at: float = 0.0            # 交办的「交回」是最后一步，不是新状态（§4.4；步 8 才用）
    merged_n: int = 0                    # 并进了这一件的重复触发有几条（步 7 merge_waiting；「计数 +1」）
    merged_into: str = ""                # 这一件如果是被并掉的：并进了谁（job_id）
    result_path: str = ""                # 重活 result = file：结果文件路径（<数据目录>/work/<编号>.json）
    result_len: int = 0                  # 同上：结果文件字节数
    llm_kind: str = ""                   # 可空：这一件是哪一类模型调用（kind_call 的 kind）；只加字段，暂无人填（C 组包要用）

    @property
    def job_id(self) -> str:
        return f"{self.kind}:{self.key}"

    @property
    def live(self) -> bool:
        return self.state not in TERMINAL

    def dump(self) -> dict:
        d = {k: getattr(self, k) for k in self.__dataclass_fields__}
        d["claims"] = [list(c) for c in self.claims]
        return d

    @classmethod
    def load(cls, d: dict) -> "Job":
        fields = cls.__dataclass_fields__
        kw = {k: v for k, v in d.items() if k in fields}
        kw["claims"] = [(str(p), int(n)) for p, n in kw.get("claims", [])]
        return cls(**kw)


class Registry:
    def __init__(self, app: "App | None", clock: Callable[[], float] = time.time, boot_id: str | None = None):
        self.app = app
        self.db = app.db if app is not None else None
        self.clock = clock
        bid = boot_id or getattr(app, "boot_id", None)
        self.boot_id = bid if isinstance(bid, str) and bid else new_id("boot")  # 与进程登记共用 App.boot_id（M29 A2）；boot_id 参数只给测试造「上次启动」用
        self.jobs: dict[str, Job] = {}          # 活账：job_id -> Job（终态的不留，历史在各 owner 自己的表里）
        self.prev: dict[str, Job] = {}          # 上一次（及更早）启动留下的在办 job：对账用，不占任何名额
        self.listeners: list[Callable[[Job, str, str], Any]] = []  # (job, 旧状态, 新状态)
        self._saved_json = (0, "")
        self._save_generation = 0
        self._written_generation = 0
        self._save_failures = 0
        self._pending_save: tuple[str, asyncio.Task] | None = None
        self._save_tasks: set[asyncio.Task] = set()
        self.env_events: list[dict] = []        # 运行环境来的 lease.lost / lease.paused / env.needs_user（最近 50 条，只记，不替环境改状态）
        self._load()

    # ---------- 登记 ----------
    def get(self, kind: str, key: str) -> Job | None:
        return self.jobs.get(f"{kind}:{key}")

    def find(self, key: str) -> Job | None:
        """只知道 key（闸门那一侧只认 key）时找：同一个 key 在不同 kind 下不会同时活着（owner 的 key 自带前缀或唯一 id）。"""
        for j in self.jobs.values():
            if j.key == key:
                return j
        return None

    def begin(self, kind: str, key: str, *, owner: str, origin: str, via: str, parent: str, session_id: str, delegation_id: str, label: str = "", state: str = QUEUED, claims: list[tuple[str, int]] | None = None,
              enq_at: float | None = None, **fields: Any) -> Job:
        """登记一件。同 (kind, key) 已经活着的是同一件：返回它，enq_at 不变（J1）。NOT_JOBS 里的活不登记（J26，抛 ValueError）。"""
        if kind in NOT_JOBS:
            raise ValueError(f"{kind} 不调模型，不登记 job")
        j = self.jobs.get(f"{kind}:{key}")
        if j is not None and j.live:
            if label and not j.label:
                j.label = label[:60]
            return j
        now = self.clock()
        spec = KINDS.get(kind)
        counts = fields.pop("counts", None)
        j = Job(kind, key, owner=owner, origin=origin, via=via, parent=parent, session_id=session_id, delegation_id=delegation_id, label=label[:60], state=state, claims=list(claims or []), enq_at=now if enq_at is None else enq_at,
                state_since=now, boot_id=self.boot_id, counts=counts if counts is not None else (spec.counts_now if spec else True),
                admitted_at=now if state in ACTIVE_STATES else 0.0, heartbeat_at=now, **fields)
        if state == WAITING_COMPUTE:
            j.wait_since, j.wait_kind = now, "compute"
        elif state == QUEUED:
            j.wait_since, j.wait_kind = now, "queued"
        j.deadline_at = self._deadline_for(state, now)
        self.jobs[j.job_id] = j
        self._changed()
        return j

    def _deadline_for(self, state: str, now: float) -> float:
        """停在等人的状态统一的截止时刻（别的状态没有截止，0）。所有进入这些状态的路（begin / transition / handoff）都经这里，不是每种状态各写一道。"""
        ttl = wait_expire_s() if state in WAITING_STATES else 0.0
        return now + ttl if ttl > 0 else 0.0

    def _resolve(self, job: "Job | str") -> Job:
        if isinstance(job, Job):
            return job
        j = self.jobs.get(job)
        if j is None:
            raise KeyError(job)
        return j

    def transition(self, job: "Job | str", to: str, reason: str = "", reason_code: str = "") -> Job:
        """状态迁移。非法的拒（IllegalTransition，J2）；终态不可再变；失败 / 过期 / 取消必须带非空原因。进入终态时同一次写入里全部释放（从活账里拿掉）。"""
        j = self._resolve(job)
        old = j.state
        if old in TERMINAL:
            raise IllegalTransition(f"{j.job_id} 已经是终态 {old}，不能再变成 {to}")
        if to not in LEGAL.get(old, frozenset()) and to != old:
            raise IllegalTransition(f"{j.job_id}：{old} → {to} 不合法")
        if to in NEEDS_REASON and not (reason or "").strip():
            raise IllegalTransition(f"{j.job_id}：{to} 必须写原因")
        if to == old:
            return j
        return self._set_state(j, old, to, reason, reason_code)

    def _set_state(self, j: Job, old: str, to: str, reason: str = "", reason_code: str = "") -> Job:
        now = self.clock()
        j.state, j.state_since, j.reason, j.reason_code = to, now, (reason or "")[:200], reason_code
        j.heartbeat_at = now
        j.deadline_at = self._deadline_for(to, now)
        if to in ACTIVE_STATES and not j.admitted_at:
            j.admitted_at = now
        if to == WAITING_COMPUTE:
            j.wait_since, j.wait_kind = j.wait_since if old == WAITING_COMPUTE else now, "compute"
        elif to == QUEUED:
            j.wait_since, j.wait_kind = now, "queued"
        elif to == PAUSED:
            j.wait_since, j.wait_kind = now, "paused"
        elif to == AWAITING_USER:
            j.wait_since, j.wait_kind = now, "awaiting_user"
        elif to in (RUNNING, STARTING, PARKED):
            j.wait_since, j.wait_kind = 0.0, ""
        if to in TERMINAL:
            j.outcome, j.outcome_reason = to, (reason or "")[:200]
            self.jobs.pop(j.job_id, None)
            self._release_env(j, to)
        for fn in list(self.listeners):
            try:
                fn(j, old, to)
            except Exception:  # 听的人出错不挡登记
                log.warning("登记表：状态监听出错", exc_info=True)
        self._changed()
        return j

    def _release_env(self, j: Job, outcome: str) -> None:
        """任务到终态：它名下的环境登记释放，取消 / 失败 / 过期的连进程一起停（用 oscompat.stop_tree，后台线程里做，不挡事件循环）。绝不抛。"""
        env = getattr(self.app, "runtime_env", None)
        if env is None or not hasattr(env, "release_owner"):
            return
        try:
            env.release_owner(j.job_id, outcome)
        except Exception:
            log.warning("任务终态释放环境登记失败", exc_info=True)

    def handoff(self, job: "Job | str", stage: str, to: str = QUEUED, reason_code: str = "") -> Job:
        """阶段交接（步 5，只给 card_gen）：判断做完要做一份东西，**同一个 job** 从 judge 进 make——stage 前进、名额全放掉（claims 清空，按新状态重新声明）、
        enq_at / job_id 不变（先后顺序不重置）。这是唯一允许「阶段前进」的路；阶段只能往前走（judge → make → deliver），不能倒着走。"""
        j = self._resolve(job)
        order = ("judge", "make", "deliver")
        if j.kind != "card_gen" or j.state in TERMINAL:
            raise IllegalTransition(f"{j.job_id}：只有活着的 card_gen 能做阶段交接")
        if stage not in order or (j.stage in order and order.index(stage) <= order.index(j.stage)):
            raise IllegalTransition(f"{j.job_id}：阶段只能往前走（{j.stage or '-'} → {stage}）")
        old, j.stage, j.claims = j.state, stage, []
        if to != old:
            if to not in (QUEUED, WAITING_COMPUTE, PAUSED, RUNNING, STARTING):
                raise IllegalTransition(f"{j.job_id}：交接后不能是 {to}")
            self._set_state(j, old, to, "", reason_code)
        else:
            self._changed()
        return j

    def finish(self, job: "Job | str", outcome: str, reason: str = "") -> Job:
        """收工：outcome 是 succeeded / failed / cancelled / expired / merged，reason 对 failed / cancelled / expired 必填（J2）。"""
        if outcome not in TERMINAL:
            raise IllegalTransition(f"{outcome} 不是终态")
        return self.transition(job, outcome, reason)

    def heartbeat(self, job: "Job | str") -> None:
        self._resolve(job).heartbeat_at = self.clock()

    # ---------- 持有与池 ----------
    def holds(self, j: Job, now: float | None = None) -> dict[str, int]:
        """这件事此刻占着哪些池、各几个（§3.5）。jobs 池另看 counts；等算力的照占 jobs（过期由统一等待规则作废，不降级）。
        model 池不在这里：模型活跃并发的唯一出处是模型门（pools.py 只读它）。"""
        out: dict[str, int] = {}
        claimed: dict[str, int] = {}
        for pool, n in j.claims:
            claimed[pool] = claimed.get(pool, 0) + int(n)
        in_total = j.counts and claimed.get("jobs", 0) > 0  # 计入在办总数：这一类算数（KINDS）并且这一件真的声明了 jobs（闸门票 / 交办计数那几种）
        if j.state == WAITING_COMPUTE:
            if in_total:
                out["jobs"] = claimed["jobs"]
            return out
        if j.state not in SLOT_HOLD_STATES:
            return out
        if in_total:
            out["jobs"] = claimed["jobs"]
        for pool, n in claimed.items():
            if pool != "jobs":
                out[pool] = n
        return out

    def live_jobs(self) -> list[Job]:
        return [j for j in self.jobs.values() if j.live]

    def used(self, pool: str, now: float | None = None, *, skip: str | None = None) -> int:
        """池里已用 ＝ 登记表里所有持有之和（派生，不单独存）。skip：不算这个 job_id（闸门问「除了我还有几个」）。"""
        t = self.clock() if now is None else now
        return sum(self.holds(j, t).get(pool, 0) for j in self.jobs.values() if j.job_id != skip)

    def usage(self, now: float | None = None) -> dict[str, int]:
        """每个池此刻的已用（页面 / 测试看这一份）。"""
        t = self.clock() if now is None else now
        out: dict[str, int] = {}
        for j in self.jobs.values():
            for p, n in self.holds(j, t).items():
                out[p] = out.get(p, 0) + n
        return out

    # ---------- 运行环境的事件（§1.3）：环境发来的只记、只标原因，不由环境改 job 状态；反方向是 job 到终态时释放它名下的环境（_set_state） ----------
    def on_env_event(self, name: str, job_id: str, **info: Any) -> Job | None:
        """lease.lost / lease.paused / env.needs_user（runtime.events.emit 调进来）。job 收到后把 reason_code 标成事件名、reason 标上环境给的原因；
        状态迁移由 job 的 owner 自己决定（L6：环境不反向改 owner 的状态）。"""
        if name not in ("lease.lost", "lease.paused", "env.needs_user"):
            raise ValueError(name)
        self.env_events = (self.env_events + [{"event": name, "job_id": job_id, "at": self.clock(), **info}])[-50:]
        j = self.jobs.get(job_id)
        if j is not None:
            j.reason_code = name
            if info.get("reason") and not j.reason:
                j.reason = str(info["reason"])[:200]
        return j

    # ---------- 持久化（kv，不升库版本） ----------
    def persisted(self) -> dict:
        """要落盘的那一块：排队 / 等算力的 job 全存（排着的不能丢，丢了重启后就没人记得它）；在办的只存最小接续信息，最多 SAVE_CAP 条（超出的记一条告警，不静默丢）。"""
        out: dict[str, dict] = {}
        cont = 0
        for jid, j in self.jobs.items():
            if j.state in (QUEUED, WAITING_COMPUTE):
                out[jid] = j.dump()
            elif j.state in ACTIVE_STATES or j.state == AWAITING_USER:
                if cont >= SAVE_CAP:
                    cont += 1
                    continue
                cont += 1
                out[jid] = {"kind": j.kind, "key": j.key, "label": j.label, "state": j.state, "stage": j.stage, "boot_id": j.boot_id, "session_id": j.session_id,
                            "enq_at": j.enq_at, "deadline_at": j.deadline_at, "owner": j.owner, "origin": j.origin, "via": j.via, "tier": j.tier, "delegated": j.delegated, "counts": j.counts,
                            "claims": [list(c) for c in j.claims], "admitted_at": j.admitted_at, "parent": j.parent, "delegation_id": j.delegation_id,
                            "rank": j.rank, "gate_kind": j.gate_kind, "gate_key": j.gate_key, "resources": j.resources}
        if cont > SAVE_CAP:
            log.warning("登记表：在办的有 %d 件，只存了前 %d 件的接续信息，其余重启后接不上", cont, SAVE_CAP)
        return out

    def save(self, force: bool = False) -> bool:
        """同步保存失败返回 False。offload_saves / defer_saves 内返回 True 只表示已接收，退出或 flush 时等落盘，失败记入状态。"""
        if self.app is None:
            return False
        with best_effort(_SAVE_WARNING, log):
            body = json.dumps({"v": 2, "boot_id": self.boot_id, "jobs": self.persisted()}, ensure_ascii=False, sort_keys=True)
            if not force and self._saved_json == (self._save_generation, body):
                return True
            writes = _pending_writes()
            if writes is not None and not self.db.in_write():
                pending = self._pending_save
                if not force and pending is not None and pending[0] == body and not pending[1].done():
                    if pending[1] not in writes:  # 同一份快照已有落盘任务：不重复排，等它就好
                        writes.append(pending[1])
                    return True
                self._save_generation += 1
                writes.append(self._start_save(self._save_generation, body))
                return True
            self._save_generation += 1
            return self._persist(self._save_generation, body)
        self._save_failures += 1
        return False

    def _start_save(self, generation: int, body: str) -> asyncio.Task:
        task = asyncio.create_task(self._save_async(generation, body))
        self._pending_save = (body, task)
        self._save_tasks.add(task)
        task.add_done_callback(self._save_done)
        return task

    def _save_done(self, task: asyncio.Task) -> None:
        self._save_tasks.discard(task)
        if task.cancelled():
            return
        task.exception()  # 失败已在 _save_async 里记日志 / 计入 save_failures

    async def _save_async(self, generation: int, body: str) -> bool:
        with best_effort(_SAVE_WARNING, log):
            return await write_off_loop(self._persist, generation, body)
        self._save_failures += 1
        return False

    async def flush(self) -> None:
        """等已接收的延迟落盘全部完成（关停用；取消时等线程落完盘再传播）。"""
        while True:
            tasks = [task for task in list(self._save_tasks) if not task.done()]
            if not tasks:
                return
            await _await_writes(tasks)

    def _persist(self, generation: int, body: str) -> bool:
        """同一写锁下比较代次，旧快照不能覆盖后来同步落盘的状态。"""
        def committed():
            # save() 也可能并入调用方的事务。外层回滚时，同一份快照下次仍须重写。
            if generation == self._written_generation:
                self._saved_json = (generation, body)

        with self.db.write():
            if generation <= self._written_generation:
                return True
            self.db.kv_set(KV, body)
            self._written_generation = generation
            self.db.after_commit(committed)
        return True

    def _changed(self) -> None:
        pass  # 落盘由调用方在合适的时机 save()（闸门每次变更后、镜像每次对完账后）；这里不逐条写库

    def _load(self) -> None:
        """读回上次落的块：排队 / 等算力的留在活账（先来后到保持）；上次启动在办的放进 prev（对账用，不占名额）。读不出来当空。"""
        if self.app is None:
            return
        try:
            raw = json.loads(self.db.kv_get(KV) or "{}")
        except (ValueError, TypeError):
            raw = {}
        if isinstance(raw, dict) and raw.get("v") == 1:
            # 只迁移旧版精简快照确实漏存的 owner；新快照漏字段仍由 Job.load 拒绝。
            for d in raw.get("jobs", {}).values():
                if d.get("state") in ACTIVE_STATES | {AWAITING_USER} and "owner" not in d:
                    d["owner"] = OWNER_UNKNOWN
            raw["v"] = 2
            self.db.kv_set(KV, json.dumps(raw, ensure_ascii=False, sort_keys=True))
        self._saved_json = (0, "")
        for jid, d in ((raw.get("jobs") if isinstance(raw, dict) else None) or {}).items():
            try:
                j = Job.load(d)
            except (TypeError, ValueError, KeyError):
                continue
            if j.state in (QUEUED, WAITING_COMPUTE):
                self.jobs[j.job_id] = j
            elif j.boot_id != self.boot_id:
                self.prev[j.job_id] = j

    def status(self) -> dict:
        """页面 / 日志用的汇总：每个池的已用、各状态各几件、上次启动留下几件在办的。"""
        by: dict[str, int] = {}
        for j in self.jobs.values():
            by[j.state] = by.get(j.state, 0) + 1
        return {"boot_id": self.boot_id, "jobs": len(self.jobs), "by_state": by, "pools": self.usage(), "prev_boot": len(self.prev),
                "save_failures": self._save_failures}
