# 启动恢复表（M47）：散在 gateway.serve 两段、调度器启动处的恢复调用，收成一张按固定顺序登记的表。入口：app.job_manager.boot(phase=…)。
# 每个属主的恢复函数一个字不改，这里只统一「什么时候、按什么顺序、失败怎么办、结果怎么报」：
#   before_net   网络前：  报告旧键清理 → sentinel.expire_stale → phone_use.boot（App 登记）→ subagents.recover → procs.recover → 浏览器登记 → 进程对账（runtime_env.boot）
#   after_net    网络后：  comm.resume → proactive.resume → 回合恢复（agent.recovery.resume_after_restart）→ handoff_ready（用 procs.recover 返回的会话）→ workflows.after_restart
#   after_sched  调度器起来之后：任务对账（jobs.reconcile("boot")）→ 每小时对账的登记循环
# 网络后那一段要给端发事件，所以必须在网关起来之后；任务对账依赖调度器已经认领过到点的任务，所以单列一段（时机和以前完全一样）。
# 每一步出错：记日志、结果里标失败、后面的步骤照跑（恢复失败不挡启动）；boot(...) 返回逐步结果 [{phase, name, ok, ms, error}]，X39 据此决定必需服务没起来要不要退出。
# 同一个 phase 在一个进程里只跑一次（连续两次 boot 不重复处理）；force=True 才重跑（只给测试）。
# 别的单元要加启动步骤：register(name, fn, phase, after=(…), before=(…))，不用改 jobs/；同名再登记 = 换掉函数、位置不动。fn 收一个 BootCtx。
# 顺序 = 登记先后，再按 after / before 约束稳定地调整；约束成环时按登记先后并记一条警告。
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    import asyncio

    from ..app import App
    from .manager import Jobs

log = logging.getLogger("pam.jobs")
PHASES = ("before_net", "after_net", "after_sched")


@dataclass
class BootCtx:
    app: "App"
    phase: str
    stop: "asyncio.Event | None" = None
    data: dict = field(default_factory=dict)   # 步与步之间传东西（比如 procs.recover 返回的会话）；整个启动共用一份


@dataclass
class Step:
    name: str
    fn: Callable[[BootCtx], Any]
    phase: str
    after: tuple[str, ...] = ()
    before: tuple[str, ...] = ()
    seq: int = 0


class Boot:
    def __init__(self, jm: "Jobs"):
        self.jm = jm
        self._steps: list[Step] = []
        self._seq = 0
        self.results: dict[str, list[dict]] = {}
        self.data: dict = {}
        self._defaults()

    # ---------- 登记 ----------
    def register(self, name: str, fn: Callable[[BootCtx], Any], phase: str = "before_net", *, after: tuple[str, ...] | list[str] = (),
                 before: tuple[str, ...] | list[str] = ()) -> Step:
        if phase not in PHASES:
            raise ValueError(f"启动阶段只有 {PHASES}：{phase!r}")
        for s in self._steps:
            if s.name == name:
                s.fn = fn   # 同名 = 换掉函数，位置和约束不动
                return s
        self._seq += 1
        st = Step(name, fn, phase, tuple(after), tuple(before), self._seq)
        self._steps.append(st)
        return st

    def order(self, phase: str | None = None) -> list[str]:
        """某一阶段（不给 = 三个阶段依次）的步骤名，按实际执行顺序。"""
        if phase is None:
            return [n for p in PHASES for n in self.order(p)]
        return [s.name for s in self._sorted(phase)]

    def _sorted(self, phase: str) -> list[Step]:
        steps = sorted((s for s in self._steps if s.phase == phase), key=lambda s: s.seq)
        names = {s.name for s in steps}
        need: dict[str, set[str]] = {s.name: {a for a in s.after if a in names} for s in steps}
        for s in steps:
            for b in s.before:
                if b in need:
                    need[b].add(s.name)
        out: list[Step] = []
        done: set[str] = set()
        left = list(steps)
        while left:
            nxt = next((s for s in left if need[s.name] <= done), None)
            if nxt is None:
                log.warning("启动步骤的先后约束成环：%s，按登记先后", ", ".join(s.name for s in left))
                out += left
                break
            out.append(nxt)
            done.add(nxt.name)
            left.remove(nxt)
        return out

    # ---------- 执行 ----------
    def run(self, phase: str, *, stop: "asyncio.Event | None" = None, force: bool = False) -> list[dict]:
        if phase not in PHASES:
            raise ValueError(f"启动阶段只有 {PHASES}：{phase!r}")
        if phase in self.results and not force:
            return [{**r, "repeat": True} for r in self.results[phase]]
        ctx = BootCtx(self.jm.app, phase, stop, self.data)
        out: list[dict] = []
        for st in self._sorted(phase):
            t0 = time.monotonic()
            ok, err = True, ""
            try:
                st.fn(ctx)
            except Exception as e:  # 恢复失败不挡启动
                ok, err = False, f"{type(e).__name__}: {e}"[:300]
                log.exception("启动恢复「%s」失败", st.name)
            out.append({"phase": phase, "name": st.name, "ok": ok, "ms": round((time.monotonic() - t0) * 1000, 1), "error": err})
        self.results[phase] = out
        return out

    # ---------- 默认的表 ----------
    def _defaults(self) -> None:
        """默认的表：每一步排在同阶段上一步之后（phone_use.boot 由 App 登记进来，夹在 expire_stale 和 subagents.recover 之间——jobs/ 在低层，不能 import 它）。"""
        prev: dict[str, str] = {}

        def r(name: str, fn: Callable[[BootCtx], Any], phase: str, *after: str) -> None:
            self.register(name, fn, phase, after=(*after, *([prev[phase]] if phase in prev else [])))
            prev[phase] = name

        r("report.drop_old_key", _drop_old_key, "before_net")
        r("policy.old_keys", _policy_old_keys, "before_net")        # M44：用户覆盖文件里的旧键（等算力 24h / 72h）一次性搬到 [jobs.wait]
        r("sentinel.expire_stale", _expire_stale, "before_net")
        r("subagents.recover", _subagents, "before_net")
        r("procs.recover", _procs_recover, "before_net")
        r("browser.register", _browser_register, "before_net")      # X05 把浏览器直接依赖改成登记式时，换掉这一步的函数；必须先于进程对账
        r("runtime.reconcile", _runtime_boot, "before_net", "browser.register")
        r("forget.cards", _forget_cards, "before_net")              # 做到一半被杀的「忘掉」卡：放回失败、能重试
        r("backfill.stored", _backfill_stored, "before_net")        # 读接口不再顺手补的存量：目标主线程、产物指纹、共享密钥
        r("comm.resume", _comm_resume, "after_net")                 # 暂缓模块：只登记，comm.py 不动
        r("triggers.resume", _triggers_resume, "after_net")
        r("turn.resume_after_restart", _turn_resume, "after_net")
        r("turn.handoff_ready", _handoff_ready, "after_net")        # 用 procs.recover 返回的会话（BootCtx.data["procs_back"]）
        r("workflows.after_restart", _workflows_after, "after_net")
        r("jobs.reconcile", _jobs_reconcile, "after_sched")         # 时机与以前一样：调度器起来、各属主的恢复都跑过之后
        r("jobs.reconcile_hourly", _hourly_loop, "after_sched")
        r("read.beats", _read_beats, "after_sched")                 # 读接口拆出去的后台活：动态自动开写 / 备池、没有模型时找引擎


def _forget_cards(c: BootCtx) -> None:
    f = getattr(c.app, "forget", None)
    n = f.recover_cards() if f is not None else 0
    if n:
        log.info("遗忘卡：%s 张上次停在「正在忘」的放回失败，可重试", n)


def _backfill_stored(c: BootCtx) -> None:
    a = c.app
    a.goals.ensure_threads()
    a.artifacts.backfill_fingerprints()
    a.model_sources.ensure_share_identity()


def _read_beats(c: BootCtx) -> None:
    if c.stop is None:
        return
    from . import bg

    a, jm = c.app, c.app.job_manager
    on, ms = a.modules.enabled, a.model_sources
    jm.loop("feed_beat", lambda: a.feed.beat(lambda co: bg.spawn(co, name="feed.auto"), on, ms.has_model), every_s=60.0, first_delay_s=20.0, stop=c.stop)
    jm.loop("models_beat", lambda: ms.beat(on), every_s=30.0, first_delay_s=30.0, stop=c.stop)


def _drop_old_key(c: BootCtx) -> None:
    if c.app.job_manager.report.drop_old_key():
        log.info("对账报告：旧键 jobs.reconcile.report 已删")


def _policy_old_keys(c: BootCtx) -> None:
    from . import wait

    moved = wait.migrate_old_keys()
    if moved:
        log.warning("策略旧键已迁移：%s", "、".join(moved))


def _expire_stale(c: BootCtx) -> None:
    stale = c.app.sentinel.expire_stale()  # 上次进程留下的待批卡已没有等待者：记为过期（cards-approval CA-16）
    if stale:
        log.info("审批：%s 张上次留下的待批卡记为过期", stale)


def _subagents(c: BootCtx) -> None:
    c.app.subagents.recover()  # 上次进程留下的在途子 agent：原会话里续跑一次，续不了的记「被重启打断」并交回父会话


def _procs_recover(c: BootCtx) -> None:
    c.data["procs_back"] = []
    # procs.recover 里自己收孤儿的那段与下面的进程对账是两条路并存，各自照跑
    c.data["procs_back"] = c.app.procs.recover()  # 上次留下的后台命令：被硬杀时还标着在跑的记「被重启打断」，没交回的结果交回发起的对话（留下的孤儿进程由下面的运行环境对账收）


def _browser_register(c: BootCtx) -> None:
    """X05 的登记口：浏览器把自己登记进运行环境对账所需的表。现在 runtime.reconcile 还直接依赖浏览器，这一步先占位，保证先后。"""


def _runtime_boot(c: BootCtx) -> None:
    c.app.runtime_env.boot()  # 运行环境对账：登记表里上个进程留下的（登记过且对得上的收掉）+ 系统里没登记的残留（只报告）


def _comm_resume(c: BootCtx) -> None:
    c.app.comm.resume()  # 跨会话通信：上次进程留下的排队消息，接收方空闲的立刻投（模块关着不扫）


def _triggers_resume(c: BootCtx) -> None:
    c.app.proactive.resume()  # 上次进程留下、还没判的事件触发（别人发来的消息）：不等整点那次，这里补排一次


def _turn_resume(c: BootCtx) -> None:
    from . import task_steer

    task_steer.settle_orphans(c.app)  # 上个进程里转给手机 / 浏览器任务、没交出去的话：任务收件箱在内存里，重启后没人取了，记 cancelled
    c.app.agent.recovery.resume_after_restart()  # 上次被重启打断的回合：2 小时内的接着做，排着没回的话接上，交回回合重来


def _handoff_ready(c: BootCtx) -> None:
    for sid in c.data.get("procs_back") or []:
        c.app.agent.recovery.handoff_ready(sid)


def _workflows_after(c: BootCtx) -> None:
    c.app.workflows.after_restart()  # 被重启打断的工作流：能自动续的续，续不了的告诉发起的对话


def _jobs_reconcile(c: BootCtx) -> None:
    c.app.job_manager.reconcile("boot")  # 各 owner 的 recover 都跑过了：对一次上次启动留下的账（jobs.reconcile=report 才做，只报告）


RECONCILE_EVERY_S = 3600.0


def _hourly_loop(c: BootCtx) -> None:
    """每小时对账：原来是 Jobs.tick 里的限频，现在是登记循环（stop 事件由调度器传进来；没有 stop 的场合不起）。"""
    if c.stop is None:
        return
    jm = c.app.job_manager
    from . import policy

    def beat() -> None:
        if policy.reconcile_mode() != "off":
            jm.reconcile("hourly")

    jm.loop("jobs_reconcile_hourly", beat, every_s=RECONCILE_EVERY_S, first_delay_s=RECONCILE_EVERY_S, stop=c.stop)


def services() -> list:
    from ..base.lifecycle import Service

    def phase(name: str):
        return lambda app, ctx: ctx.jm.boot(phase=name)

    return [Service("boot.before_net", "U09-jobs", "recover", phase("before_net"), after=("shutdown.reset",), needs_gateway=True, required=False),
            Service("boot.after_net", "U09-jobs", "resume", phase("after_net"), needs_gateway=True, required=False),
            Service("jobs.heavy", "U09-jobs", "background", stop=lambda app, ctx: ctx.jm.stop_heavy(5.0), stop_timeout_s=6.0, needs_gateway=True)]
