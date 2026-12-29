# 各 owner 原生登记（M44-d；原来的镜像 mirror.py 已删）：手机 / 浏览器 / 子任务 / 工作流 / 后台命令 / 定时与后台位 / 主动触发 / 回合，
# 各自在「起、状态变、收」的地方直接写登记表；登记表是运行的唯一账，运行中心和闸门的在办计数只读它。
# 用法：native.put(app, kind, key, state=…, label=…, …) 登记或让已有的一件跟上现实（幂等：同一件重复叫只更新）；native.end(app, kind, key, outcome, reason) 收工；
#       native.put_delegated(app, "phone"|"browser"|"command"|"subagent"|"workflow", key, …) 交办那几类（交办 / 系统派出 / 记在交办根名下 由 delegation 判）；
#       native.bump(app, kind, key, pool, ±n) 给已登记的一件加 / 减一个池的名额（后台位、定时位）。
# 任何函数都不抛：登记表出错不能挡 owner 干活（只记警告；收尾对账 jobs/reconcile.py 每小时按 owner 自己的表兜底，见 outcome.alive）。
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from ..model import model_gate
from . import origins, delegation, registry as R

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.jobs")
# 运行中心 / runs.stop 的叫法 ↔ 登记表的 kind
DELEGATED_KIND = {"phone": "phone_task", "browser": "browser_task", "command": "command", "subagent": "subagent", "workflow": "workflow_run"}
UI_KIND = {v: k for k, v in DELEGATED_KIND.items()}
PARKED_WORDS = frozenset({"needs_user", "awaiting_user_input", "user_controlled"})


def state_of(word: str | None) -> str:
    """owner 自己的状态词 → 登记表的词。排着 queued，等你 / 被你接管 parked，已暂停 paused，其余在做。"""
    return R.QUEUED if word == "queued" else R.PARKED if word in PARKED_WORDS else R.PAUSED if word == "paused" else R.RUNNING


def state_word(j: R.Job) -> str:
    """登记表的词 → 运行中心行里的状态词（和 state_of 互逆到「排着 / 等你 / 暂停 / 在做」四种）。"""
    if j.reason_code == "stopping":
        return "stopping"
    return {R.QUEUED: "queued", R.PARKED: "needs_user", R.AWAITING_USER: "needs_user", R.PAUSED: "paused", R.WAITING_COMPUTE: "waiting_compute"}.get(j.state, "running")


_alive: dict[str, Any] = {}  # 登记表的 kind → fn(app, key) -> bool：高层 owner（手机代操）自己登记「这一件还在不在」，低层不 import 它


def register_alive(kind: str, fn: Any) -> None:
    """owner 登记「这一件还在不在」的探针（同名重复登记覆盖）；对账（jobs/outcome.alive）据此收掉 owner 早已收尾、登记表还当它在办的。"""
    _alive[kind] = fn


def reset_alive() -> None:
    _alive.clear()


def _reg(app: "App") -> R.Registry | None:
    jm = getattr(app, "job_manager", None)
    return jm.registry if jm is not None else None


def follow(reg: R.Registry, j: R.Job, *, app: "App | None" = None, label: str = "", state: str | None = None, claims: list[tuple[str, int]] | None = None, session_id: str = "",
           parent: str = "", delegation_id: str = "", resources: list | None = None, reason_code: str = "", stage: str = "", wait_since: float = 0.0) -> R.Job:
    """让登记表里已有的 j 跟上 owner 现在的样子。状态走了图里没有的路（例如在做的又回到排队）：旧的那一件收掉、按新的一件重新登记，不硬改。
    收旧的时候用它自己表里的真实结局（outcome.of，失败 / 被取消照实记），不无条件记成功。返回现在活着的那一件。"""
    if stage and j.kind == "card_gen" and j.stage and stage != j.stage:  # 判断 → 做：同一个 job 的阶段交接（enq_at / job_id 不变，名额放掉重新声明）
        try:
            reg.handoff(j, stage, state or j.state, reason_code)
            state = None
        except R.IllegalTransition:
            log.debug("登记表：%s 阶段交接被拒", j.job_id, exc_info=True)
    if label and label[:60] != j.label:
        j.label = label[:60]
    if session_id and session_id != j.session_id:
        j.session_id = session_id
    if parent and parent != j.parent:
        j.parent, j.delegation_id = parent, delegation_id or parent
    if resources is not None and resources != j.resources:
        j.resources = list(resources)
    if claims is not None and sorted(claims) != sorted(j.claims):
        j.claims = list(claims)
    if state is not None and state != j.state:
        try:
            reg.transition(j, state, "状态变了" if state in R.NEEDS_REASON else "", reason_code)
        except R.IllegalTransition:
            from . import outcome  # 只在换一件的时候才问 owner 自己的表（outcome 反过来 import 本模块，取用时再导）

            ended, why = outcome.of(app, j) if app is not None else (None, "")
            if ended in (R.FAILED, R.CANCELLED):
                reg.finish(j, ended, why)  # 旧尝试在自己的表里是失败 / 被取消的：照实收，不冒充成功
            else:  # 投影自己的生命周期：旧的一件结束、新的一件开始（不写业务成功，也不写业务原因）
                reg.finish(j, R.SUCCEEDED, "状态被重置，按新的一件登记")
            nj = reg.begin(j.kind, j.key, label=j.label, state=state, claims=list(j.claims), enq_at=None, tier=j.tier, session_id=j.session_id, owner=j.owner,
                           delegated=j.delegated, stage=stage or j.stage, parent=j.parent, delegation_id=j.delegation_id, resources=list(j.resources),
                           origin=j.origin, via=j.via, rank=j.rank, gate_kind=j.gate_kind, gate_key=j.gate_key)
            j = nj
    if wait_since and j.state == R.WAITING_COMPUTE and j.wait_since != wait_since:
        j.wait_since = wait_since
    if reason_code and reason_code != j.reason_code and j.state == (state or j.state):
        j.reason_code = reason_code
    reg.heartbeat(j)
    return j


def put(app: "App", kind: str, key: str, *, state: str = R.RUNNING, label: str = "", claims: list[tuple[str, int]] | None = None, tier: int | None = None,
        session_id: str = "", owner: str = "familiar", delegated: bool = False, enq_at: float | None = None, stage: str = "", parent: str = "", delegation_id: str = "",
        reason_code: str = "", resources: list | None = None, wait_since: float = 0.0, save: bool = True) -> R.Job | None:
    """登记一件；已经活着的是同一件：让它跟上现在的样子（名额、状态、标签、会话）。登记表出错返回 None，不抛。"""
    try:
        reg = _reg(app)
        if reg is None:
            return None
        j = reg.jobs.get(f"{kind}:{key}")
        if j is None or not j.live:
            j = reg.begin(kind, key, label=label, state=state, claims=claims, enq_at=enq_at or None, tier=tier, session_id=session_id, owner=owner,
                          delegated=delegated, stage=stage, parent=parent, delegation_id=delegation_id, resources=list(resources or []),
                          origin=R.SYSTEM_ORIGIN, via=R.MIRRORED)
            if reason_code:
                j.reason_code = reason_code
            if wait_since and state == R.WAITING_COMPUTE:
                j.wait_since = wait_since
        else:
            j = follow(reg, j, app=app, label=label, state=state, claims=claims, session_id=session_id, parent=parent, delegation_id=delegation_id, resources=resources,
                       reason_code=reason_code, stage=stage, wait_since=wait_since)
        if save:
            reg.save()
        return j
    except Exception:  # 登记表出错不能挡 owner
        log.warning("登记表：登记 %s:%s 出错（不挡这一件）", kind, key, exc_info=True)
        return None


def end(app: "App", kind: str, key: str, outcome: str = R.SUCCEEDED, reason: str = "") -> R.Job | None:
    """收工。没登记过 / 已经收了是空操作；failed / cancelled / expired 没写原因时补一句，不让终态因缺原因进不去。"""
    try:
        reg = _reg(app)
        j = reg.jobs.get(f"{kind}:{key}") if reg is not None else None
        if j is None or not j.live:
            return None
        if outcome in R.NEEDS_REASON and not (reason or "").strip():
            reason = {R.FAILED: "没做成", R.CANCELLED: "已取消", R.EXPIRED: "等太久，过期了"}[outcome]
        try:
            reg.finish(j, outcome, reason)
        except R.IllegalTransition:
            reg.jobs.pop(j.job_id, None)
        reg.save()
        return j
    except Exception:
        log.warning("登记表：收工 %s:%s 出错（不挡这一件）", kind, key, exc_info=True)
        return None


def settle(app: "App", kind: str, key: str) -> None:
    """owner 的表里这一件已经到头了，但手边没有现成的结局：问 owner 自己的表怎么结束的，照记。"""
    try:
        reg = _reg(app)
        j = reg.jobs.get(f"{kind}:{key}") if reg is not None else None
        if j is None or not j.live:
            return
        from . import outcome

        out, why = outcome.of(app, j)
        end(app, kind, key, out, why)
    except Exception:
        log.warning("登记表：问 %s:%s 的结局出错", kind, key, exc_info=True)


def bump(app: "App", kind: str, key: str, pool: str, delta: int) -> int:
    """已登记的一件在 pool 里的名额加 / 减 delta（后台位、定时位：同一件同时占两个位就是 2）；减到 0 去掉这一项。返回现在占几个，没登记返回 0。"""
    try:
        reg = _reg(app)
        j = reg.jobs.get(f"{kind}:{key}") if reg is not None else None
        if j is None or not j.live:
            return 0
        have = sum(n for p, n in j.claims if p == pool)
        n = max(0, have + delta)
        if n != have:
            j.claims = [c for c in j.claims if c[0] != pool] + ([(pool, n)] if n else [])
            reg.save()
        return n
    except Exception:
        log.warning("登记表：改 %s:%s 的名额出错", kind, key, exc_info=True)
        return 0


def put_delegated(app: "App", ui_kind: str, key: str, *, title: str = "", state: str = "running", session_id: str = "", started_at: float | None = None,
                  resources: list | None = None, tier: int | None = None, agent_slot: bool | None = None) -> R.Job | None:
    """交办的那几类（手机 / 浏览器 / 命令 / 子任务 / 工作流）登记一件。state 用 owner 自己的词（queued / running / paused / needs_user …）。
    交办与否看派出时那一轮的档（delegation.dispatch_tier）：交办的子项记在同一对话里的交办根名下、不单独计在办总数；系统派出的不算交办。
    agent_slot：内置子任务默认占一个模型名额，浏览器按实际使用声明，外部 CLI 不占。"""
    kind = DELEGATED_KIND[ui_kind]
    try:
        t = delegation.dispatch_tier(app, ui_kind, str(key))
        is_mine = delegation.is_delegated_tier(t)
        parent = delegation.parent_of(app, session_id, started_at) if is_mine else ""
        counted = is_mine and not parent
        if agent_slot is None:
            agent_slot = ui_kind == "subagent"
        claims = ([("jobs", 1)] if counted else []) + ([("subagent", 1)] if agent_slot else [])
        use_tier = (tier if tier is not None else model_gate.DELEGATED) if is_mine else origins.PROACTIVE
        return put(app, kind, str(key), state=state_of(state), label=(title or "")[:60], claims=claims, tier=use_tier, session_id=session_id or "",
                   owner="user" if is_mine else "familiar", delegated=is_mine, enq_at=started_at, parent=parent, delegation_id=parent, resources=resources)
    except Exception:
        log.warning("登记表：登记交办 %s:%s 出错（不挡这一件）", kind, key, exc_info=True)
        return None


def delegated_jobs(app: "App") -> list[R.Job]:
    """登记表里在办 / 排着的交办几类（含交办根）。"""
    reg = _reg(app)
    if reg is None:
        return []
    return [j for j in reg.jobs.values() if j.live and (j.kind in UI_KIND or j.kind == delegation.KIND)]


def in_flight(app: "App") -> list[R.Job]:
    """闸门的在办总数里「交办在做的」那一份：交办的、没记在根名下的、不是排着的。"""
    return [j for j in delegated_jobs(app) if j.kind != delegation.KIND and j.state != R.QUEUED and j.delegated and not j.parent]



def book_turn(agent: Any, sid: str) -> None:
    """用户当面的回合在登记表里的那一件：回合开始 / 收尾 / runs 登记变了就记一笔（TurnRegistry.on_change 经 Agent 叫到这里）。
    子任务、工作流自己的会话已由它们那一路登记，这里不重复。"""
    app = getattr(agent, "app", None)
    if app is None or _reg(app) is None:
        return
    r = agent.turns.runs().get(sid)
    if r is None or not agent.busy(sid):
        end(app, "turn", sid)
        return
    row = app.db.one("SELECT title, kind FROM sessions WHERE session_id=?", (sid,))
    if row and row["kind"] in ("subagent", "workflow"):
        return
    put(app, "turn", sid, label=(row["title"] if row else "") or r["origin"], claims=[], tier=r["tier"], session_id=sid, owner="user", enq_at=r["started_at"] or None)
