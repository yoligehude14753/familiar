# 「生成卡片」是一种 job（docs/design/task-system.md，迁移步 5：一条触发一个 job）。
# 现状是一条触发拿两张闸门票：判断一张（key = trg:<触发>），做一份东西再另起一张（key = work_id），两张票各有各的 enq，判断到做之间先后顺序被重置（G1）；
# 等算力的起点只在闸门票上（G4）；静音时触发留在 new，却没有任何地方说它是「已暂停」而不是「在等算力」（G8）。
# 开关开着时这里做四件事（全是读和登记，不改准入规则）：
#   1. 一条触发 = 一个 job：job_id 一律 card_gen:trg:<trigger_id>，工单的闸门票（key = work_id）按它所属的触发合进同一个 job（job_key）；
#   2. 先后顺序不重置：job 的 enq_at 取触发进来的时刻；闸门里两张票的 enq 也取它（enq_of，闸门建票时问一次），所以判断做完、工单上队时排在它本该在的位置；
#   3. 触发在队里、在等算力、在静音时也是一个 job（book：触发这一套在入队 / 改状态处原生登记）：排着的 = queued、等算力 = waiting_compute（wait_since 自己存）、静音 = paused(snoozed)，
#      这三种都不占任何名额；判断做完进工单是同一个 job 的阶段交接（Registry.handoff：judge → make，名额放掉、enq_at 不变）；
#   4. 触发走到头时问它自己的表怎么结束的（outcome）：出了卡 / 不出声 = succeeded、等了太久 = expired、连续失败 = failed、被并掉 = merged。
from __future__ import annotations
from . import gate_of

import logging
from typing import TYPE_CHECKING, Any, Callable

from . import consts
from . import registry as R

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.jobs")
KIND = "card_gen"
SNOOZED = "snoozed"
MAX_ROWS = 400   # 一次最多读这么多条排着的触发（登记表落盘本来就有 500 条上限）


def key_of_trigger(tid: str) -> str:
    return f"trg:{tid}"


def trigger_of_work(app: "App", wid: str) -> str | None:
    """这张工单属于哪条触发（proactive_work 表；每张工单入队时都有触发）。"""
    r = app.db.one("SELECT trigger_id FROM proactive_work WHERE work_id=?", (wid,))
    return r["trigger_id"] if r and r["trigger_id"] else None


def job_key(app: "App", kind: str, key: str) -> str:
    """闸门票（kind, key）在登记表里的 key：工单的票按它所属的触发合进同一个 job（trg:<触发>）；查不到所属触发的照旧用自己的 key。"""
    if kind == "proactive_work":
        try:
            tid = trigger_of_work(app, key)
        except Exception:
            log.warning("登记表：查工单 %s 属于哪条触发出错", key, exc_info=True)
            tid = None
        if tid:
            return key_of_trigger(tid)
    return key


def enq_of(app: "App", kind: str, key: str) -> float | None:
    """闸门给判断 / 工单建票时的 enq：触发进来的时刻（一条触发的先后只有一个，判断和做共用）。查不到返回 None（照旧用建票的此刻）。"""
    if kind not in ("proactive_judge", "proactive_work"):
        return None
    tid = key.removeprefix("trg:") if kind == "proactive_judge" else trigger_of_work(app, key)
    if not tid:
        return None
    r = app.db.one("SELECT created_at FROM proactive_triggers WHERE trigger_id=?", (tid,))
    return float(r["created_at"]) if r and r["created_at"] else None


_paused_probe: Callable[["App"], bool] | None = None


def set_paused_probe(fn: Callable[["App"], bool] | None) -> None:
    """登记「主动总开关关着或静音中」的探针（主动设置模块在加载时登记；同名重复登记覆盖；没登记按「没暂停」算）。"""
    global _paused_probe
    _paused_probe = fn


def paused_now(app: "App") -> bool:
    """主动链路这会儿整体不判（总开关关 / 静音中）：排着的触发是「已暂停」，不是在等算力、也不是在排队。"""
    tr = getattr(app, "proactive", None)
    if tr is not None and not tr.enabled():
        return True
    return bool(_paused_probe(app)) if _paused_probe is not None else False


def _state_of(app: "App", t: dict, prev: R.Job | None, now: float, paused: bool) -> tuple[str, str, str, float]:
    """一条还在 queued 的触发此刻该是的样子：(状态, 阶段, reason_code, 等算力的起点)。
    queued 且有 work_id = 判断完了、工单排着；没有 work_id：等算力（reason 以 WAIT_COMPUTE 开头）/ 静音（总开关关 / 暂停中）/ 排着等判断。"""
    if t["status"] == "queued" and t["work_id"]:
        return R.QUEUED, "make", "", 0.0
    if str(t["reason"] or "").startswith(consts.WAIT_COMPUTE):
        since = prev.wait_since if (prev is not None and prev.state == R.WAITING_COMPUTE and prev.wait_since) else now  # 起点自己存：看见它的第一刻起，之后从登记表读回
        return R.WAITING_COMPUTE, "judge", "", since
    if paused:
        return R.PAUSED, "judge", SNOOZED, 0.0
    return R.QUEUED, "judge", "", 0.0


def book(app: "App", tid: str, *, save: bool = True) -> None:
    """主动触发的登记（owner = 主动触发那一套，在触发入队、判断完、改状态的每个地方叫一下）：一条触发一个 job（card_gen:trg:<触发>）。
    还在 queued 的：排着 / 等算力 / 静音 / 工单排着，名额一概不占；走到头了：问它自己的表怎么结束的（出卡 / 不出声 = succeeded、等太久 = expired、连续失败 = failed、并掉 = merged）收工。
    闸门里还有票的（判断 / 工单正在办或排着）状态以票为准，这里不碰——票放掉时闸门自己收工或交回这里。"""
    try:
        with R.defer_saves():
            from . import native

            jm = app.job_manager
            reg = jm.registry
            key = key_of_trigger(tid)
            j = reg.get(KIND, key)
            if j is not None and j.live and j.gate_kind:
                return
            t = app.db.one("SELECT trigger_id, kind, title, created_at, reason, status, work_id FROM proactive_triggers WHERE trigger_id=?", (tid,))
            if t is None or t["status"] != "queued":
                if j is not None and j.live:
                    out, why = outcome(app, tid)
                    native.end(app, KIND, key, out, why)
                return
            state, stage, code, since = _state_of(app, t, j, jm.clock(), paused_now(app))
            native.put(app, KIND, key, state=state, label=(t["title"] or "")[:60], tier=_tier_of(app, t), owner="familiar", enq_at=float(t["created_at"]), stage=stage,
                       reason_code=code, wait_since=since, save=save)
    except Exception:  # 登记表出错不挡触发
        log.warning("登记表：登记触发 %s 出错（不挡这一条）", tid, exc_info=True)


def _tier_of(app: "App", t: dict) -> int:
    from . import admission as tgm

    gate = gate_of(app)
    rank = gate.rank_of("proactive_judge", weak=t["kind"] not in consts.STRONG_KINDS) if gate is not None else tgm.IDLE
    return tgm.TIER_OF_RANK[min(int(rank), tgm.IDLE)]


def rebook_all(app: "App") -> None:
    """排着的触发整体再对一遍：只为「总开关关 / 静音中」这种不是某一条触发自己的事件、会让一批触发同时变成已暂停（或恢复）。每 15 秒的 tick 和读运行中心时叫。"""
    try:
        with R.defer_saves():
            ids = [r["trigger_id"] for r in app.db.all("SELECT trigger_id FROM proactive_triggers WHERE status='queued' ORDER BY created_at LIMIT ?", (MAX_ROWS,))]
            for tid in ids:
                book(app, tid, save=False)
            reg = app.job_manager.peek()
            if reg is not None:
                reg.save()
    except Exception:
        log.warning("登记表：整体对一遍排着的触发出错", exc_info=True)


def hand_over(app: "App", j: R.Job) -> bool:
    """闸门里这个 card_gen 的票没了：触发还没走到头就把 job 交回触发这一路接着管（True）；走到头了返回 False（由闸门收工）。"""
    if not j.key.startswith("trg:"):
        return False
    tid = j.key.removeprefix("trg:")
    if app.db.one("SELECT 1 AS x FROM proactive_triggers WHERE trigger_id=? AND status='queued'", (tid,)) is None:
        return False
    j.gate_kind, j.gate_key, j.gate_reason, j.via = "", "", "", ""
    book(app, tid, save=False)
    return True


def outcome(app: "App", tid: str) -> tuple[str, str]:
    """一条触发走到头了：怎么结束的，问它自己的表（proactive_triggers / proactive_work）。"""
    r = app.db.one("SELECT status, reason, reason_code, work_id FROM proactive_triggers WHERE trigger_id=?", (tid,))
    if r is None:
        return R.SUCCEEDED, "登记处已不再列出它（结果以各自的表为准）"
    reason = str(r["reason"] or "")
    st, code = r["status"], str(r["reason_code"] or "")
    if st == "failed":
        return R.FAILED, (reason or "没处理成")[:100]
    if st == "expired":
        return R.EXPIRED, reason.removeprefix("[quiet] ")[:100]
    if st == "merged":
        return R.MERGED, reason.removeprefix("[quiet] ")[:100]
    if st == "cancelled" and code == "quiet":  # 判了不出声：判断本身是办成的
        return R.SUCCEEDED, reason.removeprefix("[quiet] ")[:100] or "不出声"
    if st == "cancelled":
        return R.CANCELLED, (reason or "已取消")[:100]
    return R.SUCCEEDED, (reason or "做完了")[:100]


MERGED_PREFIX = "和更早等着的一条内容完全一样"
