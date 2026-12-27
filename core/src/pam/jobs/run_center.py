# 运行中心（docs/design/run-center.md）：Core 里所有「运行」同时能跑几个，只从 policies/runs.toml 一份配置读；runs.status 的行（jobs_ui）读任务登记表。
from __future__ import annotations
from . import gate_of

import contextlib
import logging
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from ..base import design
from ..model import model_gate
from ..base.timeconv import ms
from ..runtime.capabilities import supervisor_snapshot

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.jobs")
_WARN_EVERY_S = 60.0
_warned: dict[str, float] = {}


def _warn(what: str) -> None:
    """runs.status 被端上反复拉：某一块读不出来时每种每分钟最多写一次日志（带栈），不刷屏也不静默。"""
    import time

    t = time.monotonic()
    if t - _warned.get(what, -_WARN_EVERY_S) >= _WARN_EVERY_S:
        _warned[what] = t
        log.warning("运行中心：读%s出错，这次不带", what, exc_info=True)


LIVE_BROWSER = frozenset({"queued", "starting", "running", "awaiting_user_input", "needs_user", "user_controlled"})


def limit(key: str, default: Any) -> Any:
    """policies/runs.toml 里的一个值（如 "runs.scheduled"、"phone.max"），用到时现取。
    运行时覆盖文件里写了的优先；没覆盖且模型相关键（runs.background / subagents / subagents_per_session /
    workflow_agents / summarize / share_host）能由当前模型容量派生时用派生值（pam.concurrency.derived_limits）；
    否则使用包内默认 / 覆盖值（没有自己的后端时照 runs.toml）。"""
    if design.overridden("runs", key):
        return design.policy("runs").get(key, default)
    if key.startswith("runs."):
        name = key.split(".", 1)[1]
        if name in ("background", "subagents", "subagents_per_session", "workflow_agents", "summarize", "share_host"):
            from ..model import concurrency

            derived = concurrency.derived_limits().get(name)
            if derived is not None:
                return derived
    if key == "runs.bg_commands":
        from ..runtime import vars as v

        n = v.get("PAM_BG_COMMANDS_MAX")  # 后台命令条数的家是配置表 PAM_BG_COMMANDS_MAX（familiar.env）；迁过之后不再读 runs.toml 里的旧值
        if n is not v.UNSET and n is not None:
            return n
        if v.migrated("PAM_BG_COMMANDS_MAX"):
            return v.default("PAM_BG_COMMANDS_MAX")
    return design.policy("runs").get(key, default)


class Slot:
    """一次定时运行占着的执行位：执行资源 scheduled / scheduled_bg 的一张票（app.job_manager.resources，run_id = 这一次运行）。
    等审批这种只等人的时候还票，等完再排队拿回（N-D09-02）：等审批的运行仍算在办，但不占执行资源，不让一张没人批的审批卡把别的定时任务全堵住。
    同一次运行里几处同时在等时只还一次、最后一处等完才拿回。占用只记在配额里（准入与页面同一份账），登记表不另记一份。"""

    def __init__(self, app: "App", resource_id: str, run_id: str):
        self.app, self.resource_id, self.run_id = app, resource_id, run_id
        self.ticket: Any = None
        self.out = 0

    @property
    def held(self) -> bool:
        return self.ticket is not None

    async def acquire(self) -> None:
        self.ticket = await self.app.job_manager.resources.acquire(self.resource_id, self.run_id)

    def release(self) -> None:
        ticket, self.ticket = self.ticket, None
        if ticket is not None:
            self.app.job_manager.resources.release(ticket)

    @contextlib.asynccontextmanager
    async def yielded(self):
        self.out += 1
        self.release()
        try:
            yield
        finally:
            self.out -= 1
            if self.out == 0 and not self.held:
                await self.acquire()  # 在这里被取消：held 仍是 False，外层收尾的 release 不会多还一次


SLOT: ContextVar[Slot | None] = ContextVar("pam_run_slot", default=None)


def yielded():
    """`async with run_center.yielded():` 包住只等人的那段；不在定时运行里时什么都不做。"""
    s = SLOT.get()
    return s.yielded() if s is not None else contextlib.nullcontext()


def _run(kind: str, key: str, title: str, tier: int, *, state: str = "running", started_at: float | None = None,
         session_id: str | None = None, position: int = 0, resources: list[dict] | None = None) -> dict:
    return {"kind": kind, "key": key, "title": title, "tier": model_gate.TIERS[tier], "state": state, "position": position,
            "started_at": ms(started_at), "session_id": session_id, "resources": resources or []}


def delegated_rows(app: "App") -> list[dict]:
    """交办的那几类在跑 / 排队的运行：手机任务、转后台的命令、子任务、工作流、浏览器任务，加登记表里的交办根（点了「好，去办」的那些）。
    只读登记表（各 owner 在起 / 状态变 / 收的地方原生登记，jobs/native.py），不再直接读各 owner 的表。任务准入闸门（pam.jobs.admission）数在办的也是读同一份登记表。
    交办只认「你这一次明确叫它去办的」；系统 / 主动链路派出的子项照列、但标 delegated=False 且档位跟着派它的那一轮、不当交办计数（修 K4）。"""
    from . import native

    out: list[dict] = []
    for j in sorted(native.delegated_jobs(app), key=lambda x: (x.kind != "delegated", x.enq_at or 0.0, x.key)):
        out.append(_job_row(app, j))
    return out


def _job_row(app: "App", j: Any) -> dict:
    from . import native

    ui = native.UI_KIND.get(j.kind, j.kind)
    tier = j.tier if j.tier is not None else model_gate.DELEGATED
    r = _run(ui, j.key, j.label, tier, state=native.state_word(j), started_at=j.enq_at or None, session_id=j.session_id or None, resources=list(j.resources))
    if ui == "delegated":
        if j.session_id and not r["resources"]:
            r["resources"] = [{"kind": "conversation", "name": j.session_id}]
        return r
    r["delegated"] = bool(j.delegated)
    if j.parent:
        r["parent"] = j.parent
    if ui == "command":  # 命令最后一行输出变得勤，不存进登记表：按 key 问进程那一本账
        procs = getattr(app, "procs", None)
        c = next((x for x in (procs.running() if procs else []) if x["proc_id"] == j.key), None)
        r["last_line"] = app.redactor.redact(c["last_line"]) if c else ""
    return r


def run_row(*args: Any, **kw: Any) -> dict:
    """登记来源造行用（同 _run）。"""
    return _run(*args, **kw)


def live(app: "App") -> list:
    """现在在办 / 排队 / 等算力的全部（登记表里的活账，重活除外：重活运行中心另有 heavy 一栏）。运行中心的行、「Core 闲不闲」都读这一份；各 owner 在起 / 状态变 / 收的地方原生登记，这里不再读任何 owner 自己的表。"""
    jm = getattr(app, "job_manager", None)
    return [j for j in jm.registry.jobs.values() if j.live and j.via != "heavy"] if jm is not None else []


def _capability_snapshot(app: "App") -> dict:
    """运行态只读快照（capability-manifest/v2）。真实运行的 App 装配了能力表要读的对象；
    单测里的最小假 App 缺这些属性时只回一份空快照，但装配齐全时算不出来照常抛错，不吞真实运行时的问题。"""
    missing = [name for name in ("tools", "llm", "db", "session_store") if not hasattr(app, name)]
    if missing:
        return {"schema": "capability-manifest/v2", "orchestration_unlimited": False,
                "devices": [], "agents": [], "delegated": [], "load": [], "quota": []}
    return supervisor_snapshot(app)


def status(app: "App") -> dict:
    """runs.status：正在跑 / 排队的运行、各自占了什么，模型门各后端的名额与各档排了多少，后台是否总暂停。"""
    out = {"model": app.llm.gate.status(), "paused": app.background.paused()}
    from ..runtime import ui as runtime_ui

    envs = runtime_ui.payload(app)  # 占着的环境栏（读不出来就不带这个字段）
    if envs is not None:
        out["envs"] = envs
    from . import ui as jobs_ui

    out["jobs_ui"] = jobs_ui.payload(app) or {"rows": [], "card_gen": None, "paused": bool(app.background.paused())}  # 运行中心的行：只有这一份，读登记表；读不出来时给空的（端上不再有别的地方可读）
    gate = gate_of(app)
    if gate is not None:  # 任务准入闸门：容量（最佳并发、给朋友的、最大并发、总数上限）、在办几个、排队几个；最近没处理成的触发
        try:
            out["gate"] = gate.status()
            out["failed"] = gate.failed_rows()
        except Exception:  # noqa: BLE001  运行中心照常出，闸门这块读不出来就不带
            _warn("闸门状态")
    jm = getattr(app, "job_manager", None)
    if jm is not None:  # 重活（jobs/heavy.py）：始终登记，不受分步开关影响，也不计入在办总数；没有在办的重活时也带空数组
        try:
            out["heavy"] = jm.heavy_rows()
        except Exception:  # noqa: BLE001
            _warn("重活状态")
    if jm is not None:  # LLM 任务管理器（pam.jobs）
        try:
            out["jobs"] = jm.status()
        except Exception:  # noqa: BLE001
            _warn("任务管理器状态")
    out["capability_snapshot"] = _capability_snapshot(app)
    return out
