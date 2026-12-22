# 启动与停止的登记表（X39）：每一步声明成一条 Service，顺序由 phase + after 算出来。
# 各域模块在自己文件里写 services()，下面 MODULES 是收集名单（登记先后 = 同层没有先后约束时的顺序）。
# 本模块只管「什么时候起、按什么顺序停」；起来之后谁看着后台循环是 jobs/bg.py。
# 起：阶段内按 after 分层、层内按登记先后一个个起；停：阶段倒过来，同一层并行，每个服务各有时限。
from __future__ import annotations

import asyncio
import graphlib
import importlib
import inspect
import json
import logging
import operator
import time
import weakref
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.lifecycle")

MIN_STEP_S = 1.0  # 总预算快用完时，每一步仍至少给这么久
_stopping_now: set[str] = set()  # 正在停的服务名：强制退出前把「卡在哪一步」写进日志（runtime/shutdown.fire）


def stopping_now() -> list[str]:
    return sorted(_stopping_now)


PHASES = ("recover", "listen", "background", "resume")
MODULES = (
    "datalife.base_services", "mem.history_loop", "initiative.proactive_triggers", "initiative.proactive_ledger", "chat.persona", "tools.skills.skills", "tools.connectors.connectors", "chat.session_store", "tasking.tasks", "mem.memory", "chat.search", "chat.intro", "feeds.ideas", "feeds.inspiration", "workflows",
    "turn.turn_recovery", "initiative.proactive_work", "runtime.shutdown", "jobs.boot", "entry.gateway", "browser", "hybrid", "runtime.freeze", "runtime.procs", "runtime.env", "datalife.deps_status", "chat.soul", "chat.avatar",
    "runtime.loop_monitor", "mesh.self_relay", "model.engines", "mcp_tools", "tools.mcp.mcp_catalog", "agent_ingest", "compute_share.link", "ingest.source_health", "feeds.inspiration_catalog", "voice.stream_asr",
)


@dataclass(frozen=True)
class Service:
    name: str
    owner: str
    phase: str
    start: "Callable[[App, Ctx], Awaitable | None] | str | None" = None  # 字符串 = app 上无参方法的点路径，如 "skills.init"
    after: tuple[str, ...] = ()
    kind: str = "once"                    # once 跑完即止 | loop 起来后由 jobs/bg.py 看着
    stop: "Callable[[App, Ctx], Awaitable | None] | str | None" = None
    stop_timeout_s: float = 5.0
    needs_gateway: bool = False           # 只在 serve 路径起
    required: bool = True                 # 失败：True 整体退出，False 标不可用
    recover_only: bool = False            # 只在收拾上个进程留下的半截时起（拿到数据目录锁的 Core）
    module: str | None = None             # 功能模块没开就不起


@dataclass
class Ctx:
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    serving: bool = False
    recover: bool = True
    hosts: tuple[str, ...] = ()
    port: int = 0
    web_dir: Any = None
    scheduler: bool = True
    ready: "Callable[[], None] | None" = None
    restart: "Callable[[], None] | None" = None
    gw: Any = None
    runner: Any = None
    jm: Any = None                        # app.job_manager，起停时由 lifecycle 填


class LifecycleError(Exception):
    """登记表本身有问题（有环、after 指向不存在的名字、阶段写错）。"""


class StartFailed(Exception):
    def __init__(self, info: dict):
        super().__init__(f"{info['service']}（{info['phase']}）启动失败：{info['error']}: {info['detail']}")
        self.info = info


def _invoke(fn: "Callable | str", app: "App", ctx: Ctx) -> Any:
    if isinstance(fn, str):
        return operator.attrgetter(fn)(app)()
    return fn(app, ctx)


def collect() -> list[Service]:
    out: list[Service] = []
    for m in MODULES:
        out += importlib.import_module(f"{__name__.split('.')[0]}.{m}").services()
    return out


def _check(services: list[Service]) -> dict[str, Service]:
    by: dict[str, Service] = {}
    for s in services:
        if s.phase not in PHASES:
            raise LifecycleError(f"{s.name}：阶段只有 {PHASES}，写的是 {s.phase!r}")
        if s.name in by:
            raise LifecycleError(f"服务名重复：{s.name}")
        by[s.name] = s
    for s in services:
        for a in s.after:
            if a not in by:
                raise LifecycleError(f"{s.name} 排在不存在的服务 {a} 后面")
            if PHASES.index(by[a].phase) > PHASES.index(s.phase):
                raise LifecycleError(f"{s.name}（{s.phase}）排在更晚阶段的 {a}（{by[a].phase}）后面")
    return by


def _graph(services: list[Service], phase: str):
    inside = [s for s in services if s.phase == phase]
    names = {s.name for s in inside}
    ts = graphlib.TopologicalSorter({s.name: [a for a in s.after if a in names] for s in inside})
    try:
        ts.prepare()
    except graphlib.CycleError as e:
        raise LifecycleError(f"启动顺序有环：{' → '.join(e.args[1])}") from e
    return ts, {s.name: s for s in inside}, {s.name: i for i, s in enumerate(inside)}


def layers(services: list[Service], phase: str) -> list[list[Service]]:
    """某阶段内按 after 分的层：同层之间没有先后约束（停止时并行），层内保持登记先后。"""
    ts, by, rank = _graph(services, phase)
    out: list[list[Service]] = []
    while ts.is_active():
        ready = sorted(ts.get_ready(), key=rank.__getitem__)
        out.append([by[n] for n in ready])
        ts.done(*ready)
    return out


def ordered(services: list[Service], phase: str) -> list[Service]:
    """某阶段内的启动顺序：满足 after 的前提下尽量保持登记先后。"""
    ts, by, rank = _graph(services, phase)
    pool: set[str] = set()
    out: list[Service] = []
    while ts.is_active():
        pool |= set(ts.get_ready())
        n = min(pool, key=rank.__getitem__)
        pool.remove(n)
        out.append(by[n])
        ts.done(n)
    return out


def plan(services: list[Service], *, serving: bool = True, recover: bool = True, phases: tuple[str, ...] = PHASES) -> list[Service]:
    _check(services)
    return [s for p in phases for s in ordered(services, p)
            if (serving or not s.needs_gateway) and (recover or not s.recover_only)]


class Lifecycle:
    def __init__(self, services: list[Service]):
        _check(services)
        self.services = services
        self.ctx = Ctx()
        self.state: dict[str, dict] = {s.name: {"state": "pending"} for s in services}
        self.stop_log: list[tuple[str, int, str]] = []  # 最近一次停止：(服务名, 毫秒, ok | timeout | error)
        self.stop_total_ms = 0

    def reset(self, phases: tuple[str, ...]) -> None:
        for s in self.services:
            if s.phase in phases:
                self.state[s.name] = {"state": "pending"}

    def eligible(self, s: Service) -> bool:
        return (self.ctx.serving or not s.needs_gateway) and (self.ctx.recover or not s.recover_only)

    def _on(self, app: "App", s: Service) -> bool:
        return s.module is None or app.modules.enabled(s.module)

    def _order(self, phases: tuple[str, ...]) -> list[Service]:
        return [s for p in phases for s in ordered(self.services, p) if self.eligible(s)]

    def _fail(self, s: Service, e: BaseException) -> dict:
        info = {"service": s.name, "owner": s.owner, "phase": s.phase, "error": type(e).__name__, "detail": str(e)[:300]}
        self.state[s.name] = {"state": "unavailable", "error": info["error"], "started_ms": int(time.time() * 1000)}
        log.error("lifecycle %s %s", "unavailable" if not s.required else "start_failed", json.dumps(info, ensure_ascii=False))
        return info

    def _begin(self, s: Service) -> None:
        self.state[s.name] = {"state": "running" if s.kind == "loop" else "done", "started_ms": int(time.time() * 1000)}

    async def start(self, app: "App", upto: str | None = None) -> None:
        self.ctx.jm = getattr(app, "job_manager", None)
        phases = PHASES[: PHASES.index(upto) + 1] if upto else PHASES
        todo = [s for s in self._order(phases) if self.state[s.name]["state"] == "pending"]
        log.info("lifecycle 启动顺序：%s", " → ".join(s.name for s in todo))
        for s in todo:
            try:
                if s.start is not None and self._on(app, s):
                    r = _invoke(s.start, app, self.ctx)
                    if inspect.iscoroutine(r):
                        await r
            except Exception as e:
                info = self._fail(s, e)
                if s.required:
                    await self.stop(app)
                    raise StartFailed(info) from e
                continue
            self._begin(s)

    def run_sync(self, app: "App", phases: tuple[str, ...]) -> None:
        self.ctx.jm = getattr(app, "job_manager", None)
        self.reset(phases)
        for s in self._order(phases):
            try:
                if s.start is not None and self._on(app, s):
                    r = _invoke(s.start, app, self.ctx)
                    if inspect.iscoroutine(r):
                        r.close()
                        raise LifecycleError(f"{s.name} 是 async 服务，run 只能起非 async 的")
            except Exception as e:
                info = self._fail(s, e)
                if s.required:
                    raise StartFailed(info) from e
                continue
            self._begin(s)

    async def stop(self, app: "App", budget_s: float | None = None) -> None:
        """budget_s：整个停止流程还剩多少秒（None = 不限，各服务只受自己的 stop_timeout_s 约束）。逐个服务按「自己的时限、剩余预算」较小者等，
        至少给 MIN_STEP_S（后面的步骤——库的 checkpoint / close——不能因为前面超时一个都轮不到）。每步结束记一行「关停步骤 名字 毫秒」，到点没停完的另记。"""
        t0 = time.monotonic()
        self.stop_log = []
        for phase in reversed(PHASES):
            for layer in reversed(layers(self.services, phase)):
                todo = [s for s in layer if s.stop is not None and self.state[s.name]["state"] in ("running", "done")]
                if todo:
                    await asyncio.gather(*(self._stop_one(app, s, None if budget_s is None else budget_s - (time.monotonic() - t0)) for s in todo))
        self.stop_total_ms = int((time.monotonic() - t0) * 1000)
        log.info("lifecycle 停止完成：共 %d ms（%d 步）", self.stop_total_ms, len(self.stop_log))

    async def _stop_one(self, app: "App", s: Service, remaining_s: float | None = None) -> None:
        async def call():
            r = _invoke(s.stop, app, self.ctx)
            if inspect.isawaitable(r):
                await r

        limit = s.stop_timeout_s if remaining_s is None else min(s.stop_timeout_s, max(MIN_STEP_S, remaining_s))
        t0 = time.monotonic()
        _stopping_now.add(s.name)
        outcome = "ok"
        try:
            await asyncio.wait_for(call(), limit)
        except asyncio.TimeoutError:
            outcome = "timeout"
            log.warning("lifecycle 停止超时：%s（%.1f s）", s.name, limit)
        except Exception:
            outcome = "error"
            log.exception("lifecycle 停止「%s」出错", s.name)
        finally:
            _stopping_now.discard(s.name)
        ms = int((time.monotonic() - t0) * 1000)
        self.stop_log.append((s.name, ms, outcome))
        log.info("关停步骤 %s %d ms%s", s.name, ms, "" if outcome == "ok" else f"（{outcome}）")
        self.state[s.name] = {**self.state[s.name], "state": "stopped"}

    def status(self) -> list[dict]:
        return [{"name": s.name, **self.state[s.name]} for s in self.services if self.eligible(s) or self.state[s.name]["state"] != "pending"]


_registry: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()  # app -> Lifecycle


def of(app: "App") -> Lifecycle:
    lc = _registry.get(app)
    if lc is None:
        lc = _registry[app] = Lifecycle(collect())
    return lc


async def start(app: "App", ctx: Ctx | None = None, upto: str | None = None) -> None:
    lc = of(app)
    if ctx is not None:
        lc.ctx = ctx
    await lc.start(app, upto)


async def stop(app: "App", budget_s: float | None = None) -> None:
    await of(app).stop(app, budget_s)


def run(app: "App", phases: tuple[str, ...] = ("recover",), recover: bool = True) -> None:
    lc = of(app)
    lc.ctx = Ctx(recover=recover)
    lc.run_sync(app, phases)


def status(app: "App") -> list[dict]:
    return of(app).status()
