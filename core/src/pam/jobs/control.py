# 步 9 · 用户对排队的事能「取消」和「总暂停」（docs/design/task-system.md，调序现已常开，jobs/ui.py 里 reorder_on 恒为 True）。
# 取消：对排队中 / 等模型的事走各自 owner 的收尾（闸门票 → TaskGate.hooks[kind]；没有票的排队卡片 → 触发 / 工单自己的取消；排着的交办根 → 把那句排着的话撤掉），
#   父取消级联到子（登记在它名下、还排着的子项一起取消），终态再取消是空操作；取消的事不会因为重启被重新排上（owner 的表里已记成终态）。
# 总暂停（background.paused）：owner=familiar 的活不再开新的（owner 们自己已经认这个开关：触发判断、工单、目标），owner=user 的照常进；
#   这里只管「在运行中心怎么说」：排着的 familiar 活显示「已暂停」，不是「排队中」（display_state）。
from __future__ import annotations
from . import gate_of

import logging
from typing import TYPE_CHECKING, Any, Callable

from ..base import jsonx
from . import admission, card, pins
from . import registry as R

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.jobs")
CANCEL_REASON = "你取消了这件排队中的事"


def _gate_ticket_key(app: "App", j: R.Job) -> str | None:
    """这个 job 对应闸门里的哪张排队的票（没有返回 None）。"""
    gate = getattr(getattr(app, "job_manager", None), "gate", None)
    for key, t in list((getattr(gate, "tickets", None) or {}).items()):
        if admission.job_id_of(t.kind, key, app) == j.job_id and gate.queued(t.kind, key):
            return key
    return None


def _cancel_card(app: "App", j: R.Job) -> bool:
    """没有闸门票的排队卡片：一条触发（queued：work_id 空 = 等判断）。判断还没做的 → 记不出声；工单排着的 → 工单记取消，触发一起收。"""
    from ..base import locale as i18n

    tid = j.key.removeprefix("trg:")
    t = app.db.one("SELECT trigger_id, status, work_id FROM proactive_triggers WHERE trigger_id=? AND status='queued'", (tid,))
    if t is None:
        return False
    if t["work_id"] and t["status"] == "queued":
        pw = getattr(app, "proactive_work", None)
        if pw is not None:
            pw.cancel_queued(t["work_id"])  # 工单只有 proactive_work 一张表：排着的记 cancelled，触发跟着收
    why = i18n.t("gate.cancelled", i18n.effective(app))
    app.proactive.park(tid, why, queued_too=True)
    return True


_cancel_root_hook: Callable[["App", str], Any] | None = None


def on_cancel_root(fn: Callable[["App", str], Any] | None) -> None:
    """登记「删掉一条根消息」的函数，收 (app, mid)（会话模块在加载时登记；同名重复登记覆盖；没登记时取消只跳过删除并记一条 warning）。"""
    global _cancel_root_hook
    _cancel_root_hook = fn


def _cancel_root(app: "App", j: R.Job) -> bool:
    """排着的交办根（点了「好，去办」、主聊天正忙，那一句排在聊天队列里）：把排着的话撤掉，卡上写「被停下了」。"""
    iid = j.key.removeprefix("cf:")
    row = app.db.one("SELECT h.message_id FROM hybrid_inputs h JOIN messages m ON m.message_id=h.message_id "
                     f"WHERE h.status='queued' AND {jsonx.sql_meta('m.meta', '$.proactive_item')}=?", (iid,))
    if row and _cancel_root_hook is None:
        log.warning("取消排着的交办 %s：没有登记删消息的函数，跳过撤那句排着的话", j.job_id)
    elif row:
        try:
            _cancel_root_hook(app, row["message_id"])
        except Exception:
            log.warning("取消排着的交办 %s：撤那句排着的话出错", j.job_id, exc_info=True)
            return False
    ex = getattr(app, "proactive_exits", None)
    if ex is not None:
        ex._set_run(iid, "failed", ex._t("被停下了", "Stopped"), refs={})
    return True


def _children(app: "App", j: R.Job) -> list[R.Job]:
    reg = app.job_manager.registry
    return [c for c in reg.jobs.values() if c.parent == j.job_id and c.live and c.state in pins.QUEUEABLE]


def active_run_id(app: "App", job_id: str) -> str | None:
    """这个定时任务此刻在跑 / 排在队里的那次运行的 run_id：运行中心那一行的停止目标就是它（不是任务 id，也不是票的 key）。"""
    row = app.db.one("SELECT run_id FROM task_runs WHERE job_id=? AND status IN ('running','queued')"
                     " ORDER BY (status='running') DESC, started_at DESC LIMIT 1", (job_id,))
    return row["run_id"] if row else None


def cancel_queued(app: "App", kind: str = "", key: str = "", job_id: str = "") -> dict | None:
    """取消一件排队中 / 等模型的事。返回 {"status":"cancelled","queued":True,"job_id":…}；这件事不在排队（在做的、没登记的、已经结束的）返回 None——
    调用方（runs.stop）接着走各自的停止。父取消级联到子；终态再取消是空操作（None）。
    定时任务的一次运行不在这里定：它的业务终态只由 Tasks.cancel_run 写（撤一张票 / 改登记表不等于这次运行已经结束）。"""
    jm = app.job_manager
    card.rebook_all(app)
    j = pins.find(app, kind, key, job_id)
    if j is None or j.state not in pins.QUEUEABLE:
        return None
    if j.kind == "scheduled_run":  # 定时运行的取消回到属主；这里不宣布 cancelled
        return None
    done = False
    tk = _gate_ticket_key(app, j)
    if tk is not None:
        done = bool(gate_of(app).cancel(tk))
    elif j.kind == "card_gen":
        done = _cancel_card(app, j)
    elif j.kind == "delegated":
        done = _cancel_root(app, j)
    if not done:
        return None
    for c in _children(app, j):  # 级联：名下还排着的子项一起取消
        cancel_queued(app, job_id=c.job_id)
    reg = jm.registry
    live = reg.jobs.get(j.job_id)
    if live is not None and live.live:
        try:
            reg.finish(live, R.CANCELLED, CANCEL_REASON)
        except R.IllegalTransition:
            reg.jobs.pop(j.job_id, None)
    reg.save()
    return {"status": "cancelled", "queued": True, "job_id": j.job_id}


def display_state(app: "App", j: R.Job) -> str:
    """运行中心里这一件此刻该写成什么：总暂停时排着的 familiar 活是「已暂停」，别的照登记表的状态。"""
    if j.state == R.QUEUED and j.owner == "familiar":
        try:
            if app.background.paused():
                return R.PAUSED
        except Exception:  # noqa: BLE001
            pass
    return j.state
