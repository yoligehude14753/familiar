# 步 8 · 交办（docs/design/task-system.md）。
# 「交办」只有一个意思：你这一次明确叫 Familiar 去办的一件事——办的过程不占你当面的对话，结果要交回给你（§4.2 三问）。这里是这句话在代码里的唯一出处：
#   · 起因（root）：点了「好，去办」/「就这么办」（来源 card_confirm / idea）→ 登记一个根 job（kind=delegated，delegation_id = 自己），排交办档；
#     做完 / 没做成都在同一个根 job 上收口，结果交回（delivered_at 有值，「交回」是最后一步、不是第二件交办，J22）；
#   · 子项：你让它去办的子任务 / 手机 / 浏览器 / 命令 / 工作流（派出时那一轮是你当面或交办的档）→ delegated=true；
#     系统 / 主动链路派出去的（派出时那一轮是主动链路及以下的档）→ 不是交办（delegated=false），记在父 job 名下，不再借「交办」的名义被计数（修 K4）；
#   · 提醒不是交办：它叫「提醒」（一种定时任务），排交办档、只计数不排队是已定的例外（R3-23），那是「排多前」的规则，不是叫法；
#   · 「交办档」是第二轴（排多前）的名字，装着所有交办外加提醒这一个例外；文档里一律用档位名，不用数字。
# 「好，去办」登记成交办根 job、排交办档（用户已定：从当面档降到交办档）；交办一律以登记表里的 delegated 属性为准（run_center.delegated_rows 读登记表）。
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Callable

from ..model import model_gate
from . import origins, registry as R

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.jobs")

KIND = "delegated"
# 点了就是「你这一次明确叫它去办」的来源：卡片上的「好，去办」、点子上的「就这么办」。交回（handoff / todo / workflow_done）是交办的后续那一轮，不是新的一件
ROOT_ORIGINS = frozenset({"card_confirm", "idea"})


# ---------- 三问：判定（J19） ----------
def is_root_origin(origin: str | None) -> bool:
    """起因：是你这一次的明确动作吗？点「好，去办」/「就这么办」→ 是；你当面一问一答、系统自起、你建的定时任务、目标一圈、朋友的请求 → 否。"""
    return (origin or "") in ROOT_ORIGINS


def is_delegated_tier(tier: int | None) -> bool:
    """子项是不是交办：派出时那一轮是你当面（用户档）或交办档派的；系统 / 主动链路派的（主动链路档及以下）不是。没记档位的旧事按交办（不降档，同 origins.handoff_tier）。"""
    return tier is None or tier <= model_gate.DELEGATED


def source_tier(origin: str | None) -> int:
    """「好，去办」这一类来源排哪一档：交办档（origins.TIER 里 card_confirm / idea）。"""
    return origins.tier(origin)


# ---------- 子项：派出时那一轮的档 ----------
_probes: dict[str, Callable[[str], int | None]] = {}


def register_probe(name: str, fn: Callable[[str], int | None]) -> None:
    """登记一类派出去的事怎么查派出档（name = delegated_rows 的 kind；fn(key) 返回档位，不认识返回 None；同名重复登记覆盖；没登记按 None）。"""
    _probes[name] = fn


def reset_probes() -> None:
    _probes.clear()


def dispatch_tier(app: "App", kind: str, key: str) -> int | None:
    """这一件派出去的事（delegated_rows 的一行）是哪一档的那一轮派的。查不到返回 None（按交办，不降档）。"""
    try:
        probe = _probes.get(kind)
        if probe is not None:
            return probe(key)
        if kind == "command":
            procs = getattr(app, "procs", None)
            t = ((procs.items.get(key) if procs else None) or {}).get("tier")
            return t if isinstance(t, int) and not isinstance(t, bool) else None
        if kind == "subagent":
            row = app.db.one("SELECT session_id FROM subagents WHERE agent_id=?", (key,))
            return app.agent.recovery.sub_tier({"session_id": row["session_id"]}) if row else None
        if kind == "workflow":
            wf = getattr(app, "workflows", None)
            return wf.dispatch_tier(key) if wf is not None else None
        if kind == "browser":
            mgr = getattr(app, "_browser_manager", None)
            e = (mgr.entries.get(key) if mgr else None)
            if e is None:
                return None
            return model_gate.DELEGATED if e.origin in origins.INHERIT else origins.tier(e.origin)
    except Exception:  # 查不出来按交办，不让登记 / 计数因此出错
        log.warning("交办：查 %s %s 派出时的档出错", kind, key, exc_info=True)
    return None


def live_roots(app: "App") -> list[R.Job]:
    jm = getattr(app, "job_manager", None)
    reg = jm.peek() if jm is not None else None
    return [j for j in (reg.jobs.values() if reg else ()) if j.kind == KIND and j.live]


def parent_of(app: "App", session_id: str | None, started_at: float | None) -> str:
    """这一件子项记在哪个交办根 job 名下：同一个对话里、比它早开始的、还没做完的根（最近的一个）。没有返回空串。"""
    if not session_id:
        return ""
    best: R.Job | None = None
    for j in live_roots(app):
        if j.session_id != session_id or (started_at and j.enq_at and j.enq_at > float(started_at) + 1.0):
            continue
        if best is None or j.enq_at > best.enq_at:
            best = j
    return best.job_id if best is not None else ""


# ---------- 根 job ----------
def _reg(app: "App"):
    jm = getattr(app, "job_manager", None)
    return (jm, jm.registry) if jm is not None else (None, None)


def root_key(item_id: str) -> str:
    return f"cf:{item_id}"


def begin_root(app: "App", key: str, label: str, session_id: str = "", *, origin: str = "card_confirm", queued: bool = False) -> R.Job | None:
    """登记一个交办根 job。主聊天正忙、这一件要排着时 queued=True，轮到时 start_root 改成在办。同一个 key 重复登记是同一件。"""
    try:
        jm, reg = _reg(app)
        if reg is None:
            return None
        j = reg.begin(KIND, key, label=label, state=R.QUEUED if queued else R.RUNNING, claims=[] if queued else [("jobs", 1)], owner="user", origin=origin,
                      tier=source_tier(origin), delegated=True, session_id=session_id or R.NO_SESSION, via=R.MIRRORED, parent=R.NO_PARENT, delegation_id=R.NO_DELEGATION)
        j.delegation_id = j.job_id
        reg.save()
        return j
    except Exception:  # 登记表出错不能挡「好，去办」
        log.warning("交办：登记根 job %s 出错（不挡这一件）", key, exc_info=True)
        return None


def start_root(app: "App", key: str, label: str, session_id: str = "", *, origin: str = "card_confirm") -> R.Job | None:
    """这一轮真的开始做了：排着的改成在办（同时占上交办几类的那一份计数）；没登记过的（比如他在聊天里直接回了「好」）补登记成在办。"""
    try:
        jm, reg = _reg(app)
        if reg is None:
            return None
        j = reg.get(KIND, key)
        if j is None or not j.live:
            return begin_root(app, key, label, session_id, origin=origin)
        if j.state in (R.QUEUED, R.PARKED):  # 排着的轮到了 / 停在等他回话的他回话了
            reg.transition(j, R.RUNNING)
        j.claims = [("jobs", 1)]
        reg.save()
        return j
    except Exception:
        log.warning("交办：根 job %s 开工出错（不挡这一件）", key, exc_info=True)
        return None


def end_root(app: "App", key: str, outcome: str = R.SUCCEEDED, reason: str = "") -> R.Job | None:
    """这一件做完（或没做成、被停）：根 job 收口，结果已经交回发起的对话——delivered_at 在这里记（「交回」是最后一步，不另算一件，J22）。"""
    try:
        jm, reg = _reg(app)
        j = reg.get(KIND, key) if reg is not None else None
        if j is None or not j.live:
            return None
        j.delivered_at = jm.clock()
        reg.finish(j, outcome, reason or ("" if outcome == R.SUCCEEDED else "没做成"))
        reg.save()
        return j
    except Exception:
        log.warning("交办：根 job %s 收口出错（不挡这一件）", key, exc_info=True)
        return None


def reap_stale(app: "App") -> int:
    """重启后上一次启动留下的根 job：那一轮随进程没了，记「被重启打断」收口（沿用 subagents 被重启打断照常交回的口径）。返回收了几个。"""
    jm, reg = _reg(app)
    n = 0
    for j in live_roots(app):
        if j.boot_id and j.boot_id != reg.boot_id:
            try:
                j.delivered_at = jm.clock()
                reg.finish(j, R.FAILED, "被重启打断")
                n += 1
            except R.IllegalTransition:
                reg.jobs.pop(j.job_id, None)
    if n:
        reg.save()
    return n


def card_label(app: "App", item_id: str) -> str:
    """「好，去办」那张卡上要办的事（根 job 的名字，运行中心看得见）。"""
    try:
        r = app.db.one("SELECT button_label, do FROM proactive_exits WHERE item_id=?", (item_id,))
        return str((r or {}).get("do") or (r or {}).get("button_label") or "")[:60]
    except Exception:  # noqa: BLE001
        return ""


def card_tier() -> int:
    """点了「好，去办」之后那一轮的模型门档位：交办档（来源 card_confirm）。"""
    return source_tier("card_confirm")


def on_card_queued(app: "App", item_id: str) -> None:
    """卡上写了「排队中」（点了「好，去办」/ 在聊天里回了「好」）：登记根 job。主聊天闲着时紧接着就开工（turn_started），正忙时先排着。"""
    sid = ""
    try:
        sid = app.session_store.main_session_id()
        queued = bool(app.agent.busy(sid))
    except Exception:  # noqa: BLE001
        queued = True
    begin_root(app, root_key(item_id), card_label(app, item_id), sid, queued=queued)


def on_card_turn_started(app: "App", item_id: str) -> None:
    """做这张卡的那一轮真的开始了：排着的改成在办。"""
    start_root(app, root_key(item_id), card_label(app, item_id), _main(app))


def on_card_settled(app: "App", item_id: str, state: str, note: str | None) -> None:
    """卡上的结果定了（办成了 / 没办成 / 已经办好了）：根 job 收口，结果交回就是这最后一步。前台回合和它派出去的事都收尾了才会走到这里（proactive_exits._settle）。"""
    if state not in ("done", "failed", "closed"):
        return
    if state == "failed":
        stopped = note in ("被停下了", "Stopped")
        end_root(app, root_key(item_id), R.CANCELLED if stopped else R.FAILED, note or "没办成")
    else:
        end_root(app, root_key(item_id), R.SUCCEEDED, "" if state == "done" else (note or "已经在别处办好了"))


def on_idea_started(app: "App", idea_id: str, title: str, session_id: str) -> None:
    """点了「就这么办」（点子执行）：登记根 job（来源 idea，同样排交办档）；重试 / 追问重新开工是同一件（key 不变）。"""
    start_root(app, f"idea:{idea_id}", title, session_id, origin="idea")


def on_idea_finished(app: "App", idea_id: str, outcome: str) -> None:
    """点子执行交了结果（ideas.OUTCOMES）：completed 办成了；partial / failed 没办成（可再试，再试是同一件重新开工）；needs_user 停在等他回话（不占在办的名额）。"""
    key = f"idea:{idea_id}"
    if outcome == "needs_user":
        try:
            _, reg = _reg(app)
            j = reg.get(KIND, key) if reg is not None else None
            if j is not None and j.live and j.state != R.PARKED:
                reg.transition(j, R.PARKED, "点子执行停在等你回话", "needs_user")
                j.claims = []
                reg.save()
        except Exception:
            log.warning("交办：点子 %s 转等你回话出错", idea_id, exc_info=True)
        return
    end_root(app, key, R.SUCCEEDED if outcome == "completed" else R.FAILED, "" if outcome == "completed" else ("只做了一部分" if outcome == "partial" else "没办成"))


def _main(app: "App") -> str:
    try:
        return app.session_store.main_session_id()
    except Exception:  # noqa: BLE001
        return ""
