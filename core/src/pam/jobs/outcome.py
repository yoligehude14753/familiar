# 各 owner 的「这件事最后怎么了」（M44-d：原 mirror.owner_outcome 搬到这里；mirror 已删，各 owner 原生登记）。
# of(app, job)：登记表里的一件事从 owner 那边消失了 / 要核对时，问 owner 自己的表它是怎么结束的；问不到记 succeeded 并写明「登记处已不再列出」（结果以各自的表为准）。
# alive(app, job)：owner 那边现在还认不认这一件（True 在办 / False 已没有 / None 这类没有可问的地方）；对账（启动后、每小时）据此把 owner 早已收尾、登记表还当它在办的收掉。
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from . import card, native
from . import registry as R

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.jobs")


def of(app: "App", j: R.Job) -> tuple[str, str]:
    """一件事从各处的表里消失了：它到底是怎么结束的，尽量问它自己的表；问不到就记 succeeded 并写明「登记处已不再列出」（结果以各自的表为准）。"""
    gone = (R.SUCCEEDED, "登记处已不再列出它（结果以各自的表为准）")
    try:
        q = app.db.one
        if j.kind == "card_gen" and j.key.startswith("trg:"):  # 一条触发一个 job：问触发自己的表（做完了 / 不出声 / 等太久 / 失败 / 并掉）
            return card.outcome(app, j.key.removeprefix("trg:"))
        if j.kind == "card_gen" and j.stage == "make":
            r = q("SELECT status, error FROM proactive_work WHERE work_id=?", (j.key,))
            if r and r["status"] == "failed":
                return R.FAILED, (r["error"] or "没做成")[:100]
            if r and r["status"] == "cancelled":
                return R.CANCELLED, (r["error"] or "已取消")[:100]
        elif j.kind == "card_gen":
            r = q("SELECT status, reason FROM proactive_triggers WHERE trigger_id=?", (j.key.removeprefix("trg:"),))
            if r and r["status"] == "failed":
                return R.FAILED, (r["reason"] or "没处理成")[:100]
        elif j.kind == "scheduled_run":
            r = q("SELECT status, error FROM task_runs WHERE job_id=? ORDER BY started_at DESC LIMIT 1", (j.key.removeprefix("sched:"),))
            if r and r["status"] == "failed":
                return R.FAILED, (r["error"] or r["status"])[:100]
            if r and r["status"] == "cancelled":
                return R.CANCELLED, (r["error"] or "已取消")[:100]
        elif j.kind == "subagent":
            r = q("SELECT status, error FROM subagents WHERE agent_id=?", (j.key,))
            if r and r["status"] in ("failed", "error"):
                return R.FAILED, (r["error"] or "没做成")[:100]
            if r and r["status"] == "cancelled":
                return R.CANCELLED, (r["error"] or "已停止")[:100]
        elif j.kind == "pipeline_step" and j.key.startswith("wf:"):  # 整理管线这一整次：问 workflow_runs（表保留）
            r = q("SELECT status, summary FROM workflow_runs WHERE run_id=?", (j.key.removeprefix("wf:"),))
            if r and r["status"] == "failed":
                return R.FAILED, (r["summary"] or "没做成")[:100]
        elif j.kind == "workflow_run":
            r = q("SELECT status, error FROM wf_runs WHERE run_id=?", (j.key,))
            if r and r["status"] == "failed":
                return R.FAILED, (r["error"] or "没做成")[:100]
            if r and r["status"] == "cancelled":
                return R.CANCELLED, (r["error"] or "已停止")[:100]
    except Exception:
        log.debug("登记表：问 %s 的结局出错", j.job_id, exc_info=True)
    return gone


def alive(app: "App", j: R.Job) -> bool | None:
    """owner 那边现在还认这一件吗。没有可问的（闸门票、重活、交办根、回合：它们的收尾都是登记表原生的）返回 None。"""
    try:
        q = app.db.one
        if j.kind == "subagent":
            r = q("SELECT status FROM subagents WHERE agent_id=?", (j.key,))
            return bool(r and r["status"] == "running")
        if j.kind == "workflow_run":
            r = q("SELECT status FROM wf_runs WHERE run_id=?", (j.key,))
            return bool(r and r["status"] in ("queued", "running", "paused"))
        if j.kind == "pipeline_step" and j.key.startswith("wf:"):  # 进程里还在跑的整理管线（pipeline.ACTIVE）；重启后没有了 = 已没有
            from .pipeline import ACTIVE

            wf = ACTIVE.get(j.key.removeprefix("wf:"))
            return wf is not None and wf.app is app
        if j.kind == "command":
            procs = getattr(app, "procs", None)
            return bool(procs is not None and j.key in {c["proc_id"] for c in procs.running()})
        if j.kind == "browser_task":
            mgr = getattr(app, "_browser_manager", None)
            e = mgr.entries.get(j.key) if mgr else None
            from .run_center import LIVE_BROWSER

            return bool(e is not None and e.task.status in LIVE_BROWSER)
        if j.kind == "phone_task":
            fn = native._alive.get("phone_task")  # 手机代操自己登记的探针（phone_use.register_callbacks）；没登记（模块关着）= 问不了
            return bool(fn(app, j.key)) if fn is not None else None
        if j.kind == "scheduled_run" and j.gate_kind == "":
            r = q("SELECT 1 AS x FROM task_runs r JOIN tasks t ON t.job_id=r.job_id WHERE r.status IN ('queued','running') AND t.job_id=?", (j.key.removeprefix("sched:"),))
            return bool(r)
        if j.kind == "card_gen" and j.key.startswith("trg:") and not j.gate_kind:
            r = q("SELECT 1 AS x FROM proactive_triggers WHERE trigger_id=? AND status='queued'", (j.key.removeprefix("trg:"),))
            return bool(r)
        if j.kind == "card_gen" and not j.key.startswith("trg:") and not j.gate_kind:  # 没有所属触发的工单：按工单自己的表
            r = q("SELECT status FROM proactive_work WHERE work_id=?", (j.key,))
            return bool(r["status"] in ("queued", "running")) if r else None
    except Exception:  # 问不出来：不当它没了
        log.debug("登记表：问 %s 还在不在出错", j.job_id, exc_info=True)
        return None
    return None
