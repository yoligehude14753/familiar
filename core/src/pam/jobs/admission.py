# 任务准入的逻辑（原 pam/task_gate.py 的外壳已在 M44 删除：入口是 gate_of(app)；docs/design/task-system.md）。
# 任务准入闸门（docs/design/task-system.md）：在办的后台任务总数不超过「最大并发的两倍」，超出的新任务不丢、排队等位。
# 口径一句话：
#   容量   best_own = max(1, 最佳并发 N − 给朋友的名额)；最大并发 = best_own × model.max_factor；总任务数上限 = 最大并发 × admission.total_factor。
#          例：N=4、朋友 2 → best_own 2 → 最大并发 4 → 上限 8。N 和朋友名额都从模型门 / 分享那一处取（pam.concurrency、compute_share），这里不另算。
#   在办   闸门登记的（主动工作单、主动判断、目标一圈、定时任务一次、摄入一批）+ 用户交办的（手机 / 浏览器 / 子任务 / 工作流 / 后台命令，
#          按 run_center.delegated_rows 同一份口径数，只计数不排队）+ 「等算力」没满 N 小时的。用户当面说话的回合不进闸门、不计数。
#   排队   超出上限的新任务进队（票就是登记表里的 job，重启不丢），按 (优先级, 先来后到) 出队：交办 > 主动 > 目标 / 定时 > 摄入 / 闲时。
#          一个任务做完 / 取消 / 失败终态（release / cancel）时叫各类的主人再来问一次，下一个顺位的补上。
#   用户优先（admission.user_priority = 1，默认）用户当面的回合还在跑时，后台默认排队（原因 user）。自有多席引擎有余位时，久等的普通定时任务可先走一件。
#          这一轮说完（Agent 收尾叫 user_turn_done）立刻放。同一份口径也装给模型门（background_limits）：已经放行的后台任务要到门口排队，
#          门上才是真拦得住的地方。后台同时在调的上限 admission.max_background_concurrent（默认 1）在准入和门上都按它拦（原因记 bg）。
#          多个显式物理资源时，这两项只在实际模型调用入口按资源判断，仍受总任务容量限制。
#   预算   排队等位的时间不算进这件事的预算（admission.queue_counts_as_run = 0）：等名额按 run_clock 的「等资源」报，run_timeout_s 只看真在跑的时间；写 1 回到旧行为。
#   不杀   容量变小（8 → 6）时已经在办的不动，只拦新进来的。
#   故障   闸门自己的任何异常一律放行并记警告：不能因为闸门坏了让所有任务卡死。放行的同时置「降级中」状态（_fail_open / degraded()，runs.status 的 gate.degraded 与 jobs_ui.notice 带出，运行中心显示一行），行为不变。
# 主人（proactive_work.pump、Triggers.process、loops.tick、Scheduler._run、摄入摘要）开工前问 request()/admit()，收工时 release()；
# 闸门不起任务、不抢占在途调用——只回答「现在能不能开」，并把「在等」的登记下来给运行中心看。
# 用法：gate_of(app).request(kind, key, label, rank=..., session_id=...) -> True 可以开 / False 排队；
#       await gate_of(app).admit(...)（原地等位）；release(key)；cancel(key)；mark_compute(key, why)（判断时算力暂时用不了）；rows()（运行中心）；status()。
from __future__ import annotations
from . import gate_of

import asyncio
import json
import logging
import sqlite3
import time
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Callable

from ..base import design, locale as i18n
from ..model import model_gate
from . import card, origins, pins
from .run_clock import waiting_resource

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.task_gate")  # 日志名不变（运维 grep / 测试 caplog 认它）
PRE_REGISTRY_KV = "task_gate.queue"   # M44-d 之前闸门票落在这里（kv 双写）；现在票是登记表里的 job（Job.rank / gate_kind / gate_key），旧库里只有这个键的启动时读一次进登记表、删键
# 闸门票的 kind → 登记表的 kind、阶段
GATE_KIND = {"proactive_judge": ("card_gen", "judge"), "proactive_work": ("card_gen", "make"), "loop": ("loop_round", ""),
             "scheduled": ("scheduled_run", ""), "ingest": ("ingest_batch", ""), "option_completion": ("option_completion", "")}
# 不调模型的定时作业（tasks.kind, tasks.prompt）→ 名字：闸门照开票计数，但不登记 job（J26：登记表只记调模型的）
SCRIPT_TASKS = {("trash_purge", ""): "trash_purge", ("self_update", ""): "self_update", ("ingest", "ttl"): "ingest-ttl", ("ingest", "media_text"): "media_text"}


def script_name(kind: str | None, prompt: str | None) -> str | None:
    if kind in ("trash_purge", "self_update"):
        return SCRIPT_TASKS[(kind, "")]
    return SCRIPT_TASKS.get((kind or "", prompt or ""))


def job_id_of(kind: str, key: str, app: "App | None" = None) -> str:
    """闸门票（kind, key）在登记表里的 job_id（工单的票按所属触发合进 card_gen:trg:<触发>，要给 app 才查得到）。"""
    if app is not None:
        key = card.job_key(app, kind, key)
    return f"{GATE_KIND.get(kind, (kind, ''))[0]}:{key}"
RANKS = ("delegated", "proactive", "routine", "idle")  # 数字越小越先出队；下面 LOWEST 是等算力太久降下来的那一级
DELEGATED, PROACTIVE, ROUTINE, IDLE, LOWEST = 0, 1, 2, 3, 4
HELD, WAITING, COMPUTE = "held", "waiting", "compute"
RANK_TIER: dict[str, int] = {"delegated": origins.DELEGATED, "proactive": origins.SCHEDULED,
                             "routine": origins.SCHEDULED, "idle": origins.IDLE}
TIER_OF_RANK = tuple(RANK_TIER[r] for r in RANKS)  # 排队级别 → 模型门档位下标（到点 / 例行不再误映成目标档）
# 用户当面的（选项补充等）：优先级最高、走用户当面档，永远不被闸门排队拦住（和 delegated_bypass 无关：那一个只管交办）；仍计在在办总数里。
USER_FACING_KINDS = frozenset({"option_completion"})
NO_REASON_FAILED = "没处理成：旧版本没有记下原因"


def pol(key: str, default: Any) -> Any:
    """policies/runs.toml [admission] 的当前值（用到时现取）。这份逻辑里所有读 [admission] 参数的地方都走这里（测试 monkeypatch 这一处就对整套逻辑生效）。"""
    return design.policy("runs").get(f"admission.{key}", default)


@dataclass
class Capacity:
    """闸门的容量与它的出处（设置页 / 日志 / 测试看这一份）。"""
    best: int            # 最佳并发 N：这台机器的模型设定的名额
    friends: int         # 给朋友分享的名额
    best_own: int        # 自己能用的最佳并发 = max(1, best − friends)
    max_concurrency: int  # 自己的最大并发 = best_own × model.max_factor
    total_cap: int       # 在办的任务总数上限 = max_concurrency × admission.total_factor
    basis: str           # N 从哪来：own（自己的后端）/ chain（聊天链里第一个后端）/ default

    def as_dict(self) -> dict:
        return {"best": self.best, "friends": self.friends, "best_own": self.best_own, "max_concurrency": self.max_concurrency,
                "total_cap": self.total_cap, "basis": self.basis}


@dataclass
class Ticket:
    kind: str
    key: str
    label: str
    rank: int
    state: str
    enq: float                       # 第一次进队的时刻（墙钟，重启后还在，先来后到按它）
    since: float = 0.0               # 开工（占上名额）的时刻
    touched: float = 0.0             # 主人上一次来问的时刻（内存里的，不落盘）
    reason: str = ""
    session_id: str = ""
    compute_since: float = 0.0       # 开始「等算力」的时刻
    called: bool = field(default=False, repr=False)  # 放行后调过模型了（模型门进门时登记）：没调过又没过 start_grace_s 的算「刚开始」，调过的看此刻有没有开着的请求
    logged: bool = field(default=False, repr=False)  # 等算力超时降级的日志只写一次

    def dump(self) -> dict:
        return {"kind": self.kind, "label": self.label, "rank": self.rank, "state": self.state, "enq": self.enq, "reason": self.reason,
                "session_id": self.session_id, "compute_since": self.compute_since}


def rank_name(name: Any, default: int = IDLE) -> int:
    return RANKS.index(name) if name in RANKS else default


class Admission:
    def __init__(self, app: "App", clock: Callable[[], float] = time.time):
        self.app, self.db = app, app.db
        self.clock = clock
        self.tickets: dict[str, Ticket] = {}
        self.listeners: list[tuple[Callable[[], Any], frozenset[str] | None]] = []   # 位子空出来时叫一下的（主人们登记自己的 pump / kick；kinds 限定只在有这类排队时才叫）
        self.hooks: dict[str, Callable[[str], Any]] = {}  # 取消排队中的：kind -> fn(key)，由主人把那件事记成终态
        self._wake = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._turn_retry: asyncio.TimerHandle | None = None
        self._saved: set[str] = set()
        self._boot = clock()
        self._swept = 0.0
        self._carried = False
        self._degraded: dict | None = None  # 闸门自己出过错、已放行的状态（{since, at, count, kind}）：运行中心显示「闸门降级中」；下一次问询正常通过或 degraded_hold_s 内没再出错就清掉
        self._ended: dict[str, tuple[str, str]] = {}  # 这一拍里撤掉的票：job_id → (怎么结束的, 原因)，投影进登记表时用
        self._load()

    # ---------- 容量 ----------
    def capacity(self) -> Capacity:
        """从模型门 / 分享那一处派生（不另造一套）。见文件头公式。"""
        from ..model import concurrency, model_gate

        app = self.app
        n, basis = concurrency.n_of(app), "own"
        if n is None:
            p = _first_backend(app)
            if p is not None:
                n, basis = model_gate.capacity_of(p), "chain"
            else:
                n, basis = max(1, int(model_gate.pol("own_default", 2))), "default"
        best = max(1, int(n))
        friends = self._friends(best)
        best_own = max(1, best - friends)
        mx = max(best_own, int(round(best_own * float(model_gate.pol("max_factor", 2)))))
        total = max(1, mx * max(1, int(pol("total_factor", 2))))
        return Capacity(best, friends, best_own, mx, total, basis)

    # ---------- 活跃并发（docs/design/task-system.md） ----------
    def _bind_loop(self) -> None:
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass

    def attach(self) -> None:
        """接上模型门：任务的调用进门时告诉闸门（区分「刚放行还没开始」和「在等工具 / 审批 / 手机」）；
        并把「后台同时在调几件 / 用户当面在等时退到 0」这一份口径装给门（门自己不知道闸门的账，问它一处）。"""
        self._bind_loop()
        gate = getattr(getattr(self.app, "llm", None), "gate", None)
        if gate is not None and hasattr(gate, "on_call"):
            gate.on_call = self.called
        if gate is not None and hasattr(gate, "background_limits"):
            gate.background_limits = self.background_limits
        if gate is not None and hasattr(gate, "scheduled_waiting"):
            gate.scheduled_waiting = self.scheduled_waiting
        if gate is not None and hasattr(gate, "on_release"):
            gate.on_release = self._notify

    def called(self, key: str) -> None:
        t = self.tickets.get(key)
        if t is not None:
            t.called = True

    def engine(self) -> dict | None:
        """推理端此刻的活跃并发（模型门里已发出、未结束的调用，我的 / 朋友的）；没有模型门（或出错）返回 None，准入退回只看总数。"""
        gate = getattr(getattr(self.app, "llm", None), "gate", None)
        if gate is None or not hasattr(gate, "own_active"):
            return None
        try:
            return gate.own_active()
        except Exception:
            log.warning("任务闸门：读活跃并发出错，这次只按总数", exc_info=True)
            return None

    def split(self, eng: dict | None = None, skip: str | None = None) -> dict:
        """在办的（HELD）任务按在不在占推理分三类：computing（有开着的上游请求）、starting（刚放行、还没调过模型、没过 start_grace_s）、
        parked（其余：在等工具 / 审批 / 手机 / 浏览器，或不调模型的活）。parked 计入总任务数（防堆积），不计入活跃并发。"""
        eng = eng if eng is not None else (self.engine() or {})
        owners, now, grace = eng.get("owners") or set(), self.clock(), float(model_gate.act_pol("start_grace_s", 30))
        out = {"computing": 0, "starting": 0, "parked": 0}
        for k, t in self.tickets.items():
            if k == skip or t.state != HELD:
                continue
            if k in owners:
                out["computing"] += 1
            elif not t.called and now - (t.since or now) < grace:
                out["starting"] += 1
            else:
                out["parked"] += 1
        return out

    def load(self, eng: dict, skip: str | None = None) -> int:
        """准入看的需要算力的请求数：此刻我的活跃请求 + 在模型门里排着等名额的我的请求 + 刚放行还没来得及调模型的任务（按各占 1 个先占着）。
        朋友的不算在自己的上；在等工具 / 审批 / 手机的任务不算（那时没有请求在算、也没有排着）。"""
        return int(eng.get("mine", 0)) + int(eng.get("waiting", 0)) + self.split(eng, skip)["starting"]

    def active_cap(self, cap: "Capacity", eng: dict | None) -> int:
        """自己这边「活跃模型请求」的上限（随借用变）：静态下限是 best_own（模型门的名额 N 扣掉给朋友的保留）；
        朋友一个都没在用（也没人在排）自己可以借走他们的名额，按全部 best 算；朋友在用时只借他们没用上的那部分。
        这里数的是同时打模型的请求，不再乘 model.max_factor（max_factor 只用于 Capacity.max_concurrency 的任务总量口径）；
        activity.borrow = false 时回到静态 best_own。"""
        own = cap.best_own
        if eng is not None and model_gate.act_pol("borrow", True):
            demand = int(eng.get("friends", 0)) + int(eng.get("waiting_friends", 0))
            own = cap.best if demand == 0 else max(cap.best_own, cap.best - min(cap.friends, demand))
        return max(1, own)

    def friends_cap(self, host_cap: int | None) -> int | None:
        """朋友请求能同时用几个：静态的分享名额 host_cap 是下限；自己没有排着的活（模型门里等名额的、闸门里排队的）时，
        自己没用上的名额朋友可以借（best − 自己活跃的 − 刚放行的）。自己一有活排队就退回 host_cap，在途的朋友请求不为它被撤，做完自然还回来。"""
        if host_cap is None or host_cap <= 0 or not model_gate.act_pol("borrow", True):
            return host_cap
        try:
            eng = self.engine()
            if eng is None or eng["waiting"] > 0 or self.waiting():
                return host_cap
            return max(host_cap, self.capacity().best - self.load(eng))
        except Exception:
            log.warning("任务闸门：算朋友能借几个出错，按分享名额", exc_info=True)
            return host_cap

    def _friends(self, best: int) -> int:
        """给朋友分享的名额：分享方合计（compute_share.max_shared_concurrency，config / 覆盖 / N // 2 同一个算法）。
        分享不限（None）按最保守：除了自己留的 1 个都算分出去的。分享没开且 admission.friends_reserved = when_sharing 时不扣。"""
        from ..model import concurrency

        cs = getattr(self.app, "compute_share", None)
        if cs is None:
            f = concurrency.friends(self.app, best)
            return max(0, f if f is not None else 0)
        if pol("friends_reserved", "always") == "when_sharing" and not _call(cs, "on", True):
            return 0
        f = cs.max_shared_concurrency()
        return max(0, best - 1) if f is None else max(0, int(f))

    # ---------- 计数 ----------
    def observed(self) -> list:
        """用户交办的那几类（手机 / 浏览器 / 命令 / 子任务 / 工作流）里真在做的：只读登记表（各 owner 原生登记）；排着没开始的不算在办；
        系统派出的子项（delegated=False）和记在交办根名下的子项不另计。"""
        from . import native

        return native.in_flight(self.app)

    def counted(self, skip: str | None = None) -> int:
        """闸门登记里占着名额的：开了工的、等算力没到期的。"""
        return sum(1 for k, t in self.tickets.items() if k != skip and (t.state == HELD or t.state == COMPUTE))

    def in_flight(self, skip: str | None = None) -> int:
        return self.counted(skip) + len(self.observed())

    def waiting(self, fresh_only: bool = False) -> list[Ticket]:
        """排队的，按出队顺序（优先级，先来后到）。等算力的不在里面（它们占着名额，只是等模型）。"""
        now = self.clock()
        out = [t for t in self.tickets.values() if t.state == WAITING]
        if fresh_only:  # 主人太久没再来问的（被别的原因挡住了）不算「排在前面」，不拦住后面能开工的
            stale = float(pol("stale_s", 120))
            out = [t for t in out if now - (t.touched or self._boot) <= stale]
        return sorted(out, key=self._order)

    def _rank(self, t: Ticket) -> int:
        return LOWEST if t.state == COMPUTE else t.rank

    def _order(self, t: Ticket) -> tuple:
        """出队顺序的排序键：(优先级, 先来后到, key)；在优先级前面加「是不是交办档、用户调序的带」（pins.sort_key，步 9）。"""
        return pins.sort_key(self.app, job_id_of(t.kind, t.key, self.app), self._rank(t), t.enq, t.key, DELEGATED)

    # ---------- 进 / 出 ----------
    def request(self, kind: str, key: str, label: str = "", *, rank: Any = None, session_id: str = "", **_: Any) -> bool:
        """这件任务现在能不能开：True = 占上名额（调用方开工，收工时 release）；False = 排队（已登记，不丢，位子空了主人会再来问）。
        同一个 key 重复问是同一件事（不会重复占名额，先来后到也不变）。闸门出任何错都放行。"""
        try:
            ok = self._request(kind, key, label, rank, session_id)
            self._degraded = None  # 这一次问询完整走通了：闸门是好的
            return ok
        except Exception:  # noqa: BLE001  闸门坏了不能让任务卡死
            self._fail_open(kind, key)
            t = self.tickets.get(key)
            if t is not None and t.state != HELD:  # 出错前可能已登记了排队：放行了就不能留个幽灵登记在队里
                self.tickets.pop(key, None)
            return True

    def _fail_open(self, kind: str, key: str) -> None:
        """闸门自己出错、按设计放行时的唯一记账处：置「降级中」状态、累计次数、写日志（全栈只在第一次和每 degraded_log_s 一次，其余只记一行计数，防刷屏）。放行行为不变。"""
        now = self.clock()
        d = self._degraded
        first = d is None or now - d["at"] > float(pol("degraded_hold_s", 600))
        n = 1 if first else d["count"] + 1
        quiet = (not first) and now - d.get("logged", 0.0) < float(pol("degraded_log_s", 60))
        self._degraded = {"since": now if first else d["since"], "at": now, "count": n, "kind": kind, "logged": d.get("logged", 0.0) if quiet else now}
        total = self._fail_total = getattr(self, "_fail_total", 0) + 1
        if quiet:
            log.warning("任务闸门出错，放行 %s（%s）；降级中第 %d 次（累计 %d）", key, kind, n, total)
        else:
            log.warning("任务闸门出错，放行 %s（%s）；降级中第 %d 次（累计 %d）", key, kind, n, total, exc_info=True)

    def degraded(self) -> dict | None:
        """闸门现在是不是降级中（出过错、放行了、距今不到 degraded_hold_s、之后没有走通过的问询）。给运行中心用；None = 正常。"""
        d = self._degraded
        if d is None:
            return None
        if self.clock() - d["at"] > float(pol("degraded_hold_s", 600)):
            self._degraded = None
            return None
        return {"since": int(d["since"] * 1000), "at": int(d["at"] * 1000), "count": d["count"], "text": i18n.t("gate.degraded", i18n.effective(self.app))}

    def _request(self, kind: str, key: str, label: str, rank: Any, session_id: str) -> bool:
        self._bind_loop()
        if not pol("enabled", True):
            return True
        now = self.clock()
        if now - self._swept > 300:  # 顺手清孤儿（不另起定时器）
            self._swept = now
            self.sweep()
        r = rank if isinstance(rank, int) and not isinstance(rank, bool) else rank_name(rank, self.rank_of(kind))
        t = self.tickets.get(key)
        if t is not None and t.state == HELD:
            t.touched = now
            return True
        if t is not None and t.state == WAITING and t.kind == kind == "ingest":
            # 保留原顺位；即使两次请求的时钟读数相同，先前在查库的摘要也不能撤掉这次请求。
            t = self.tickets[key] = replace(t)
        if kind in USER_FACING_KINDS:  # 用户当面的：计数、永不排队（模型门里的档位由调用方按「用户当面」给）
            self._admit(key, kind, label, DELEGATED, session_id, now, t)
            return True
        if r == DELEGATED and pol("delegated_bypass", True):  # 用户交办的：计数、不排队；总在办上限是硬上限，满了照样排队不越界
            if self.in_flight(skip=key) < self.capacity().total_cap:
                self._admit(key, kind, label, r, session_id, now, t)
                return True
            if t is None:
                t = self.tickets[key] = Ticket(kind, key, label, r, WAITING, self._enq(kind, key, now))
            t.label, t.session_id, t.touched, t.rank = label or t.label, session_id or t.session_id, now, r
            was = t.state
            t.state, t.reason = WAITING, "full"
            if was != WAITING or key not in self._saved:
                self._save()
            return False
        if t is None and kind == "proactive_work" and (handed := self._handoff_from_judge(key)) is not None:  # 步 5：判断的票还没放就轮到做了：同一条触发，票交过来（在办总数里仍是 1 份），不另占一个
            self.tickets.pop(handed.key, None)
            self._admit(key, kind, label, r, session_id, now, None)
            self.tickets[key].enq = min(handed.enq, self.tickets[key].enq)
            return True
        if t is None:
            t = self.tickets[key] = Ticket(kind, key, label, r, WAITING, self._enq(kind, key, now))
        t.label, t.session_id, t.touched, t.rank = label or t.label, session_id or t.session_id, now, r
        was_counted = t.state == COMPUTE  # 等算力的本来就占着名额，转回在办不多占
        kmax = int(pol(f"kind_max.{kind}", 0) or 0)  # 同类同时在办的上限（摄入一批批都是写库的活，一次放出一串会抢同一把写锁）
        if kmax > 0 and not was_counted and sum(1 for k, x in self.tickets.items() if k != key and x.kind == kind and x.state == HELD) >= kmax:
            was = t.state
            t.state, t.reason = WAITING, "kind"
            if was != WAITING or key not in self._saved:
                self._save()
            return False
        cap = self.capacity()
        used = self.in_flight(skip=key)
        free, why = cap.total_cap - used, "full"  # 总任务数上限：防堆积，等工具 / 审批 / 手机的任务也算在里面
        eng = self.engine()
        if eng is not None:  # 活跃并发：真在占推理的请求 + 刚放行的；在等工具 / 审批 / 手机的任务不占，不挤新的算力型任务
            room = self.active_cap(cap, eng) - self.load(eng, skip=key)
            if room < free:
                free, why = room, "busy"
        me = self._order(t)
        ahead = sum(1 for w in self.waiting(fresh_only=True) if w.key != key and w.reason != "kind" and self._order(w) < me)  # 卡在「同类上限」的不算排在前面：容量够时不拦别的类
        # 用户优先 / 后台同时在调的上限（比容量更硬的一条）先判定，原因直接记 user / bg：
        # 用户在等就让到 0，其余时候后台同时在调不超过 background_max；只有这两条都过才看容量与排队位次。
        hold = None if (was_counted or r == DELEGATED) else self.background_hold()
        if hold is not None and not (hold == "user" and self._scheduled_fair_admit(t, now)):
            why = hold
        elif was_counted or free > ahead:
            self._admit(key, kind, label, r, session_id, now, t)
            return True
        was = t.state
        t.state, t.reason = WAITING, why
        if was != WAITING or key not in self._saved:
            self._save()
        return False

    def _admit(self, key: str, kind: str, label: str, rank: int, session_id: str, now: float, t: Ticket | None) -> None:
        waited = now - t.enq if t is not None else 0.0
        if t is None:
            t = self.tickets[key] = Ticket(kind, key, label, rank, HELD, self._enq(kind, key, now))
        t.state, t.since, t.reason, t.touched = HELD, now, "", now
        if waited >= float(pol("log_wait_s", 5.0)):
            cap = self.capacity()
            eng = self.engine() or {}
            sp = self.split(eng)
            active_req = int(eng.get("mine", 0)) + int(eng.get("friends", 0))
            log.info("任务闸门：%s（%s）排了 %.0f 秒后开工；在办任务总量 %d / 总上限 %d 件（活跃模型请求 %d / 活跃上限 %d 个；parked %d 件）",
                     key, kind, waited, self.in_flight(), cap.total_cap, active_req, self.active_cap(cap, eng or None), sp["parked"])
        self._save()

    def _handoff_from_judge(self, work_key: str) -> Ticket | None:
        """这张工单所属触发的判断票（trg:<触发>）还在办着，就是它：一条触发只有一份在办（§5.3 第 1 点）。查不到 / 判断票不在办返回 None。"""
        try:
            tid = card.trigger_of_work(self.app, work_key)
        except Exception:  # noqa: BLE001
            return None
        jt = self.tickets.get(f"trg:{tid}") if tid else None
        return jt if jt is not None and jt.kind == "proactive_judge" and jt.state == HELD else None

    def _enq(self, kind: str, key: str, now: float) -> float:
        """新票的 enq（先来后到）：一般是建票的此刻；判断 / 工单的票取「触发进来的时刻」（判断做完进工单队，先后顺序不重置，补 G1）。取小的那个：不会比建票的此刻还晚。"""
        try:
            v = card.enq_of(self.app, kind, key)
        except Exception:
            log.warning("任务闸门：查 %s 的触发时刻出错，按建票时刻", key, exc_info=True)
            v = None
        return min(now, v) if v else now

    async def admit(self, kind: str, key: str, label: str = "", *, rank: Any = None, session_id: str = "") -> None:
        """原地等位（定时任务这种已经是协程的主人）：排上了才返回；被取消（cancel）抛 asyncio.CancelledError。
        排队的时间不算在这件事的预算里（admission.queue_counts_as_run = 0，默认）：等名额按 run_clock 的「等资源」报，
        run_timeout_s 走的是 clock.active()，排队另记 queued()——不然用户在等的时候后台排一会儿就算它“做太久”。
        写 1 = 旧行为（不报等资源，排队时间照旧算进预算）。"""
        counts = pol("queue_counts_as_run", 0)
        try:
            if not counts:
                with waiting_resource():  # 等名额 = 等资源
                    await self._wait_seat(kind, key, label, rank=rank, session_id=session_id)
                return
            await self._wait_seat(kind, key, label, rank=rank, session_id=session_id)
        except asyncio.CancelledError:
            # 等位的任务被取消（超时回收、关停、用户停掉）：它的排队票不能留着——留着就成了没人再来问的幽灵，在运行中心挂到 orphan_s（6 小时）才被清
            t = self.tickets.get(key)
            if t is not None and t.state != HELD:
                from .registry import after_save, defer_saves

                with defer_saves():
                    self.tickets.pop(key, None)
                    self._ended_as(t.kind, key, "cancelled", "等位时被取消了")
                    self._save()
                    after_save(self._notify)
            raise

    async def _wait_seat(self, kind: str, key: str, label: str, rank: Any, session_id: str) -> None:
        """排到才返回：每一拍问一次 request()，被放出名额时主人叫醒（_wake）比 poll_s 更早。
        session_id 必填：这张票算在哪个会话头上由调它的 admit 从自己的上下文交来（票上的会话是「这件活是哪位在等」的
        唯一来源，运行中心、取消、前后台让路都按它认）；这一层不替调用方补一个空会话——补了就等于「不知道也照跑」。"""
        self._bind_loop()
        while not self.request(kind, key, label, rank=rank, session_id=session_id):
            ev = self._event()
            ev.clear()
            try:
                await asyncio.wait_for(ev.wait(), timeout=float(pol("poll_s", 2.0)))
            except asyncio.TimeoutError:
                pass
            if key not in self.tickets:
                raise asyncio.CancelledError()

    def release(self, key: str) -> None:
        """收工（做完、失败、被取消都叫）：让出名额，叫各类的主人再来问一次，下一个顺位的补上。没登记的忽略。"""
        try:
            from .registry import after_save, defer_saves

            with defer_saves():
                if self.tickets.pop(key, None) is not None:
                    self._save()
                after_save(self._notify)
        except Exception:  # 让出名额出错不挡收尾
            log.warning("任务闸门：释放 %s 出错", key, exc_info=True)

    def mark_compute(self, key: str, why: str = "") -> None:
        """判断时算力暂时用不了（COMPUTE_WAIT）：这件事仍算在办（没占模型），状态改成「等算力」让运行中心看得见、用户能取消；
        不自动作废，等了 admission.compute_wait_reassess_hours 小时降到最低一级排队。重复调用保留最早开始等的时刻。"""
        try:
            t = self.tickets.get(key)
            if t is None:
                return
            t.state, t.reason, t.touched = COMPUTE, (why or "")[:200], self.clock()
            t.compute_since = t.compute_since or self.clock()
            self._save()
        except Exception:
            log.warning("任务闸门：登记等算力 %s 出错", key, exc_info=True)

    def cancel(self, key: str) -> bool:
        """用户取消排队中 / 等算力的：撤掉登记，主人记成终态（hooks[kind]）。已经在跑的返回 False（那由各自的停止管）。"""
        t = self.tickets.get(key)
        if t is None or t.state == HELD:
            return False
        self.tickets.pop(key, None)
        self._ended_as(t.kind, key, "cancelled", "你取消了这件排队中的事")
        self._save()
        fn = self.hooks.get(t.kind)
        if fn is not None:
            try:
                fn(key)
            except Exception:
                log.warning("任务闸门：取消 %s 时主人收尾出错", key, exc_info=True)
        self._notify()
        return True

    def drop_waiting(self, key: str) -> None:
        """主人发现这件事不用做了（没东西可读、触发已不在了）：撤掉排队 / 等算力的登记，不叫醒别人、不走取消的收尾。开了工的不动。"""
        t = self.tickets.get(key)
        if t is not None and t.state != HELD:
            self.tickets.pop(key, None)
            self._ended_as(t.kind, key, "cancelled", "发现这件事不用做了")
            self._save()

    def queued(self, kind: str, key: str) -> bool:
        t = self.tickets.get(key)
        return t is not None and t.kind == kind and t.state in (WAITING, COMPUTE)

    def rank_of(self, kind: str, weak: bool = False) -> int:
        """这类任务排哪一级（runs.toml admission.rank）。weak：弱信号 / 材料引出的那一种。"""
        name = (pol(f"rank.{kind}_weak", None) if weak else None) or pol(f"rank.{kind}", None) or pol("rank.default", "idle")
        return rank_name(name, IDLE)

    # ---------- 用户优先：后台让路（runs.toml [admission] user_priority / max_background_concurrent） ----------
    def user_turn_hold(self) -> bool:
        """用户当面的回合还在跑（主聊天 / 旁聊亮着工作状态）：后台先排队。定时任务的有限例外由 _scheduled_fair_admit 判断。
        读 Agent.user_turn_active 那一处（runs.status、retention 同一个口径），闸门自己不另记状态：没有「开始 / 结束」两条消息要对账，
        进程中途重启也不会留下一个永远为真的开关。admission.user_priority = 0 退回旧行为（不看用户在不在等）。"""
        if not pol("user_priority", 1):
            return False
        agent = getattr(self.app, "agent", None)
        try:
            fn = getattr(agent, "user_turn_active", None)
            return bool(fn()) if callable(fn) else False
        except (AttributeError, RuntimeError, LookupError, TypeError):
            log.warning("任务闸门：读「用户在等」出错，按没人在等", exc_info=True)
            return False

    def background_max(self) -> int | None:
        """后台同时在调模型的上限（件）：admission.max_background_concurrent > 0 时显式生效；
        0 / 未写时按实时有效容量动态派生（concurrency.model_capacity，含模型门当前降档与物理资源上限，
        再按 best_own × model.max_factor 派生最大并发，不再用静态配置值）。None = 不设额外后台上限。
        用户交办 / 用户当面的不算「后台」：它们本来就在等你。"""
        try:
            explicit = int(pol("max_background_concurrent", 0) or 0)
        except (TypeError, ValueError):
            explicit = 0
        if explicit > 0:
            return explicit
        try:
            cap = self.capacity()
            try:
                from ..model import concurrency

                live = concurrency.model_capacity(self.app)
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
                live = None
            best = max(1, int(live)) if isinstance(live, int) and not isinstance(live, bool) and live > 0 else cap.best
            friends = self._friends(best)
            best_own = max(1, best - friends)
            return max(best_own, int(round(best_own * float(model_gate.pol("max_factor", 2)))))
        except Exception:  # 容量读不出来时不给额外上限（门按名额排）
            log.warning("任务闸门：派生后台上限出错，按不设额外上限", exc_info=True)
            return None

    def background_load(self) -> int:
        """此刻有几件后台任务真的在打模型：模型门里第 3 档及更低（到点、事件、目标、闲时）在途的件数，所有后端合计。
        用户交办 / 当面的不算（它们本来就在等你）；排队等名额的、等工具 / 审批 / 手机的不算（那时没有请求在算）。
        没有模型门（测试里的半个 App、门没接上）时返回 0 = 不拦，和准入「读不到活跃并发就只看总数」同一个原则。"""
        gate = getattr(getattr(self.app, "llm", None), "gate", None)
        if gate is None or not hasattr(gate, "bg_inflight"):
            return 0
        try:
            return sum(gate.bg_inflight(ln) for ln in gate.lanes.values())
        except (AttributeError, RuntimeError, LookupError, TypeError):
            log.warning("任务闸门：读后台在调的件数出错，这次不拦", exc_info=True)
            return 0

    def _multi_resource(self) -> bool:
        """仅在模型门已接管后台限制、且明确配了多个引擎时，推迟到实际调用点按资源判断。"""
        gate = getattr(getattr(self.app, "llm", None), "gate", None)
        if getattr(gate, "background_limits", None) != self.background_limits:
            return False
        providers = getattr(getattr(self.app, "cfg", None), "providers", None) or ()
        return len({r.resource_id for p in providers if (r := model_gate.explicit_resource(p))}) > 1

    def background_hold(self) -> str | None:
        """后台新活为什么现在不能开：'user' = 用户当面在等（让到 0，这一轮说完就放）；'bg' = 后台已经顶到
        max_background_concurrent。None = 可以开。用户交办 / 当面的不算后台，不受这两条管。
        显式多物理资源模式下两条都由 ModelGate 逐资源兑现，这里直接放行。"""
        if self._multi_resource():
            return None
        if self.user_turn_hold():
            return "user"
        mx = self.background_max()
        if mx is None or mx <= 0:
            return None
        return "bg" if self.background_load() >= mx else None

    def background_limits(self) -> tuple[int | None, bool]:
        """装给模型门的那一份口径（ModelGate.background_limits）：(后台同时在调几件或 None = 不设额外上限, 用户当面在等时是否退到 0)。
        准入只决定「放不放这件活开工」，已经放行的后台任务照样会调模型——所以同一份口径要给门一份，门上才是真拦得住的。
        不再使用 1 << 30 哨兵。"""
        mx = self.background_max()
        return (mx if mx and mx > 0 else None), bool(pol("user_priority", 1))

    @staticmethod
    def _old_schedule(t: Ticket, queued_s: float) -> bool:
        if t.kind != "scheduled" or t.rank == DELEGATED:
            return False
        threshold = pol("scheduled_fair_wait_s", 30)
        return 0 < threshold <= queued_s

    def scheduled_waiting(self, key: str, model_queue_s: float) -> bool:
        """只累计准入排队和当前模型排队，已执行、等审批或等工具的时间不能用来插队。"""
        t = self.tickets.get(key)
        return (t is not None and t.state == HELD
                and self._old_schedule(t, max(0.0, t.since - t.enq) + max(0.0, model_queue_s)))

    def _scheduled_fair_admit(self, t: Ticket, now: float) -> bool:
        """只让排在最前面的到点任务借余位。实际路由可能改变，模型调用前还要再查。"""
        if t.state != WAITING or t.reason != "user" or not self._old_schedule(t, now - t.enq):
            return False
        if any(x.state == HELD and x.kind == "scheduled" and x.rank != DELEGATED for x in self.tickets.values()):
            return False
        first = next((w for w in self.waiting(fresh_only=True)
                      if w.kind == "scheduled" and w.rank != DELEGATED and w.reason != "kind"), None)
        if first is not t or self.background_load():
            return False
        gate = getattr(getattr(self.app, "llm", None), "gate", None)
        if getattr(gate, "scheduled_waiting", None) != self.scheduled_waiting:
            return False
        p = _first_backend(self.app)
        if p is None or model_gate.kind_of(p) != "own":
            return False
        try:
            return gate.spare_for_schedule(gate.lane(p))
        except (AttributeError, RuntimeError, LookupError, TypeError, ValueError):
            log.warning("任务闸门：无法确认定时任务的余位，继续排队", exc_info=True)
            return False

    def user_turn_done(self) -> None:
        """用户当面的回合结束了：后台让路到此为止。叫一遍还在排队的主人，再让模型门里等着的后台调用立刻再看一眼
        （不等 poll_s 兜底，也不等整例跑完）。最近 yield_recent_s 内还有用户消息时，挂一个 t+冷却 的延迟重试唤醒目标 loop，
        避免用户刚说完话后目标 tick 一直撞 recent_user 冷却、要等下一拍调度器才被看见（156s+ 饥饿）。"""
        try:
            if self.tickets:
                self._notify()
        except Exception:
            log.warning("任务闸门：回合结束叫醒排队的主人出错", exc_info=True)
        gate = getattr(getattr(self.app, "llm", None), "gate", None)
        if gate is not None and hasattr(gate, "wake_all"):
            try:
                gate.wake_all()
            except Exception:
                log.warning("任务闸门：回合结束叫醒模型门里的后台出错", exc_info=True)
        self._schedule_cooldown_tick()

    def _schedule_cooldown_tick(self) -> None:
        """recent_user 冷却期内挂一个一次性的延迟 tick；没有事件循环 / 不需要冷却就什么也不做。"""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._loop = loop
        bg = getattr(self.app, "background", None)
        if bg is None or not callable(getattr(bg, "recent_user", None)):
            return
        try:
            window = float(design.policy("goals").get("background.yield_recent_s", 60))
        except (AttributeError, TypeError, ValueError):
            window = 60.0
        if window <= 0:
            return
        try:
            if not bg.recent_user(window):
                return
        except (sqlite3.DatabaseError, AttributeError, ImportError, OSError, RuntimeError, TypeError, ValueError):
            log.warning("任务闸门：读最近用户消息出错，不挂延迟 tick", exc_info=True)
            return
        if self._turn_retry is not None and not self._turn_retry.cancelled():
            self._turn_retry.cancel()

        def fire() -> None:
            self._turn_retry = None
            loops = getattr(self.app, "loops", None)
            drain = getattr(self.app, "drain", None)
            tick = getattr(loops, "tick", None)
            if tick is None or (drain is not None and drain.active()):
                return
            try:
                from . import bg as bgmod

                bgmod.spawn(tick(), name="loops.tick")
            except RuntimeError:
                return

        self._turn_retry = loop.call_later(window, fire)

    # ---------- 叫主人 ----------
    def on_free(self, fn: Callable[[], Any], kinds: tuple[str, ...] | None = None) -> None:
        self.listeners.append((fn, frozenset(kinds) if kinds else None))

    def _event(self) -> asyncio.Event:
        return self._wake

    def _notify(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            self._loop = loop
            self._notify_now()
        elif self._loop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._notify_now)
        else:
            self._notify_now()

    def _notify_now(self) -> None:
        self._wake.set()
        waiting = {t.kind for t in self.waiting()}
        for fn, kinds in list(self.listeners):
            if kinds is not None and not (kinds & waiting):
                continue
            try:
                fn()
            except Exception:  # 一个主人出错不挡别的
                log.warning("任务闸门：叫醒排队的主人出错", exc_info=True)

    # ---------- 持久化 ----------
    def _load(self) -> None:
        """重启恢复：排队的和等算力的从登记表读回来（票就是登记表里的 job：Job.rank / gate_kind / gate_key / gate_reason，先来后到 enq_at 保持）；开了工的是上个进程的，不恢复。
        旧库迁移：升级前票落在 kv task_gate.queue，登记表里还没有对应的 job 的，读一次进来（migrate() 把它们写进登记表后删键）。孤儿（主人再没来问过）按 orphan_s 清掉。"""
        from . import native
        from . import registry as R

        reg = native._reg(self.app)
        for j in list(reg.jobs.values()):
            if j.gate_kind and j.gate_key and j.state in (R.QUEUED, R.WAITING_COMPUTE) and j.live:
                comp = j.state == R.WAITING_COMPUTE
                self.tickets[j.gate_key] = Ticket(j.gate_kind, j.gate_key, j.label, int(j.rank), COMPUTE if comp else WAITING, float(j.enq_at or self.clock()),
                                                  reason=j.gate_reason, session_id=j.session_id, compute_since=float(j.wait_since or 0) if comp else 0.0)
        try:
            raw = json.loads(self.db.kv_get(PRE_REGISTRY_KV) or "{}")
        except (ValueError, TypeError):
            raw = {}
        for key, d in (raw if isinstance(raw, dict) else {}).items():
            if key in self.tickets:
                continue
            try:
                self.tickets[key] = Ticket(d["kind"], key, d.get("label", ""), int(d.get("rank", IDLE)), d.get("state", WAITING), float(d["enq"]),
                                           reason=d.get("reason", ""), session_id=d.get("session_id", ""), compute_since=float(d.get("compute_since") or 0))
                self._carried = True
            except (KeyError, TypeError, ValueError):
                continue
        self._saved = set(self.tickets)

    def _save(self) -> None:
        """票变了：同步进登记表并落盘（登记表是票的唯一存处）。在事件循环里走延迟落盘，不在循环上同步等写锁。"""
        self._saved = {k for k, t in self.tickets.items() if t.state != HELD}
        from .registry import defer_saves

        with defer_saves():
            self._project()

    def _ended_as(self, kind: str, key: str, outcome: str, reason: str) -> None:
        """撤掉一张票时记一笔「怎么结束的」：同步进登记表时用它收那一件（没记的按 owner 自己的表问）。"""
        self._ended[job_id_of(kind, key, self.app)] = (outcome, reason)

    def _is_script(self, t: Ticket, key: str) -> bool:
        if t.kind == "scheduled":
            tr = self.db.one("SELECT kind, prompt FROM tasks WHERE job_id=?", (key.removeprefix("sched:"),))
            return bool(tr and script_name(tr["kind"], tr["prompt"]))
        return t.kind == "ingest" and key == "ingest:media_text"

    def _project(self) -> None:
        """把票的当前状态写进登记表（票是登记表里的 job；准入规则、票的结构一字不变）。纯脚本的票不登记。登记表出任何错都不挡闸门。"""
        ended, self._ended = self._ended, {}
        try:
            if self is not gate_of(self.app):
                return
            self._write(ended)
        except Exception:
            log.warning("任务闸门：同步进登记表出错（不挡准入）", exc_info=True)

    def _write(self, ended: dict[str, tuple[str, str]]) -> None:
        from . import native, outcome
        from . import registry as R

        reg = native._reg(self.app)
        seen: set[str] = set()
        for key, t in list(self.tickets.items()):
            if self._is_script(t, key):
                continue
            kind, stage = GATE_KIND.get(t.kind, (t.kind, ""))
            jkey = card.job_key(self.app, t.kind, key)
            seen.add(f"{kind}:{jkey}")
            state = {HELD: R.RUNNING, WAITING: R.QUEUED, COMPUTE: R.WAITING_COMPUTE}.get(t.state, R.RUNNING)
            user_facing = t.kind in USER_FACING_KINDS
            tier = 0 if user_facing else TIER_OF_RANK[min(int(t.rank), IDLE)]
            owner = "user" if t.rank in (DELEGATED, ROUTINE) or user_facing else "familiar"
            wait = t.compute_since if state == R.WAITING_COMPUTE else 0.0
            j = reg.jobs.get(f"{kind}:{jkey}")
            if j is None or not j.live:
                j = reg.begin(kind, jkey, label=t.label, state=state, claims=[("jobs", 1)], enq_at=t.enq, tier=tier, session_id=t.session_id, owner=owner,
                              stage=stage, via="gate", origin=R.SYSTEM_ORIGIN, parent=R.NO_PARENT, delegation_id=R.NO_DELEGATION)
                if wait:
                    j.wait_since = wait
            else:
                extra = [c for c in j.claims if c[0] != "jobs"]
                j = native.follow(reg, j, app=self.app, label=t.label, state=state, claims=[("jobs", 1)] + extra, session_id=t.session_id, stage=stage, wait_since=wait)
            j.via, j.tier, j.owner = "gate", tier, owner
            j.rank, j.gate_kind, j.gate_key, j.gate_reason = int(t.rank), t.kind, key, t.reason
        for jid, j in list(reg.jobs.items()):
            if not j.live or not j.gate_kind or jid in seen:
                continue
            if j.kind == "card_gen" and card.hand_over(self.app, j):  # 判断的票没了，但这条触发还没走到头（进了工单队 / 在等算力 / 静音）：同一个 job 交给触发那一路接着管，不收工
                continue
            out, why = ended.get(jid) or outcome.of(self.app, j)
            if j.kind == "scheduled_run":  # 定时运行结束与否只由 Tasks 的运行表说：撤票 / 撤登记都不宣布业务终态
                out, why = outcome.of(self.app, j)
            try:
                reg.finish(j, out, why)
            except R.IllegalTransition:
                reg.jobs.pop(jid, None)
        reg.save()

    def sweep(self) -> int:
        """清孤儿：排队的 / 等算力的登记很久没人再来问（主人没了：判断的触发已不在 new、工单已取消…），撤掉不让它占着位置。返回清了几个。"""
        now, orphan, n = self.clock(), float(pol("orphan_s", 21600)), 0
        for key, t in list(self.tickets.items()):
            if t.state == HELD:
                continue
            if t.kind == "proactive_judge":  # 主人是库里的触发：不在 new 了（判完、静音、被取消）立刻撤；还在 new 就还有人要，不当孤儿
                tid = key.removeprefix("trg:")
                if self.db.one("SELECT 1 AS x FROM proactive_triggers WHERE trigger_id=? AND status='queued' AND work_id IS NULL", (tid,)):
                    continue
            elif (t.touched or self._boot) + orphan > now:
                continue
            self.tickets.pop(key, None)
            self._ended_as(t.kind, key, "cancelled" if t.kind == "proactive_judge" else "expired",
                           "触发已不在待判断里（判完、静音或被取消）" if t.kind == "proactive_judge" else "排队后太久没有人再来问，按孤儿清掉")
            n += 1
        if n:
            self._save()
            self._notify()
        return n

    # ---------- 运行中心 ----------
    def why_of(self, t: Ticket, lang: str) -> str:
        """一张排队的票为什么在等（运行中心统一行 jobs/ui.py 写进那一行的 why）：用户在等 / 后台已在调 / 模型正忙 / 在办的已到总数上限。"""
        cap = self.capacity()
        if t.reason == "user":
            return i18n.t("gate.why.user", lang)
        if t.reason == "bg":
            return i18n.t("gate.why.bg", lang, n=self.background_load(), cap=self.background_max())
        if t.reason == "kind":
            return i18n.t("gate.why.kind", lang, kind=t.kind)
        if t.reason == "busy":
            eng = self.engine() or {}
            return i18n.t("gate.why.busy", lang, n=self.load(eng), cap=self.active_cap(cap, eng or None))
        return i18n.t("gate.why.full", lang, n=self.in_flight(), cap=cap.total_cap)

    def status(self) -> dict:
        cap = self.capacity()
        waits = self.waiting()
        out = {**cap.as_dict(), "degraded": self.degraded(), "in_flight": self.in_flight(), "queued": len(waits),
               "waiting_compute": sum(1 for t in self.tickets.values() if t.state == COMPUTE), "enabled": bool(pol("enabled", True)),
               "priority": {"user_waiting": self.user_turn_hold(), "background_max": self.background_max(),
                            "background_active": self.background_load()}}
        out["in_flight_total"] = out["in_flight"]  # 在办任务总量（闸门登记的 + 交办在做的 + 等算力的），与活跃模型请求数分开
        eng = self.engine()
        if eng is not None:
            sp = self.split(eng)
            out["active"] = {"mine": eng["mine"], "friends": eng["friends"], "prefill": eng["prefill"], "streaming": eng["streaming"],
                             "requests": eng["mine"] + eng["friends"],
                             "cap": self.active_cap(cap, eng), "slots": cap.best, "starting": sp["starting"], "computing": sp["computing"],
                             "parked": sp["parked"], "waiting_mine": eng["waiting"], "waiting_friends": eng["waiting_friends"]}
            out["active_model_requests"] = eng["mine"] + eng["friends"]
            out["parked_total"] = sp["parked"]
            gate = getattr(self.app.llm, "gate", None)
            out["sources"] = [{"backend": ln["backend"], "kind": ln["kind"], "slots": ln["capacity"], "active": ln["active"]} for ln in gate.status()["backends"]]
        return out

    def failed_rows(self) -> list[dict]:
        """最近几天「没处理成」的主动触发（终态，不占容量）：运行中心单独列出，让用户知道有事没办成、原因是什么。"""
        days = float(pol("failed_show_days", 7))
        out = []
        for r in self.db.all("SELECT trigger_id, kind, title, reason, handled_at, created_at FROM proactive_triggers WHERE status='failed' AND COALESCE(handled_at, created_at)>?"
                                 " ORDER BY COALESCE(handled_at, created_at) DESC LIMIT 20", (self.clock() - days * 86400,)):
            out.append({"kind": "proactive_judge", "key": r["trigger_id"], "title": r["title"] or "", "state": "failed",
                        "reason": r["reason"] or NO_REASON_FAILED, "at": int((r["handled_at"] or r["created_at"]) * 1000)})
        return out

    # ---------- 迁移 ----------
    def migrate(self) -> int:
        """启动时一次：① 旧库里闸门票只在 kv task_gate.queue 的，已在 _load 读进来——这里把它们写进登记表并落盘，然后删旧键（先落盘后删键，中途断了下次还能迁）；
        ② 旧版本留下的 failed 触发没带原因的标成终态「没处理成」写上原因，出现在运行中心、不再被当成在等（幂等：补完就没有可补的了）。返回补了几条原因。"""
        if getattr(self, "_carried", False) or self.db.kv_get(PRE_REGISTRY_KV):
            self._project_now()
            self.db.kv_set(PRE_REGISTRY_KV, None)
            self._carried = False
        self.db.kv_set("task_gate.migrated_failed", None)  # 旧的一次性标记：不再需要
        n = self.app.proactive.fill_failed_reasons(NO_REASON_FAILED)
        if n:
            log.info("任务闸门迁移：%d 条没带原因的失败触发标成「没处理成」", n)
        return n

    def _project_now(self) -> None:
        """立刻把票写进登记表（_load 时闸门还没挂到 job_manager 上，_project 的「是不是那一个闸门」判断过不去）。"""
        ended, self._ended = self._ended, {}
        try:
            self._write(ended)
        except Exception:
            log.warning("任务闸门：旧队列迁进登记表出错", exc_info=True)


def _first_backend(app: Any) -> Any:
    """聊天链里第一个后端（没有自己的后端时用它的名额：只用朋友分享 / 付费云端的人）。"""
    cfg = getattr(app, "cfg", None)
    if cfg is None:
        return None
    try:
        chain = cfg.chain_for("chat") if cfg.sources else [cfg.model_for("chat")]
        for m in chain:
            for p in cfg.providers_for(m):
                return p
    except Exception:  # noqa: BLE001  配置还没齐：按默认
        return None
    return None


def _call(obj: Any, name: str, default: Any) -> Any:
    fn = getattr(obj, name, None)
    try:
        return fn() if callable(fn) else default
    except Exception:  # noqa: BLE001
        return default
