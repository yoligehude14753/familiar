# 长任务分阶段进度（docs/archive/network-optimization.md §3.2；原 pam/jobs.py，LLM 任务管理器建了 pam/jobs/ 包后搬到这里，pam.jobs 仍照旧导出这些名字）：feed / ideas / 其他管线、浏览器 agent 每进一步发一条 job.progress，
# 端上显示「阶段名 · 完成数/总数 · 预计剩余」代替转圈。总步数与预计耗时取同一 workflow 最近 5 次成功运行的中位数（没有历史用 DEFAULT_STEPS）。
# 用法：p = JobProgress(app, job_id, "feed"); p.stage("plan"); p.step_done("plan"); p.finish("done"|"failed", error=...)
from __future__ import annotations

import statistics
import time
from typing import TYPE_CHECKING

from ..base import locale as i18n
from ..store.events import JOB_PROGRESS

if TYPE_CHECKING:
    from ..app import App

# 只给用户会等的任务发进度（每小时的记忆整理等后台管线不打扰端）
PROGRESS_WORKFLOWS = {"feed", "ideas"}
DEFAULT_STEPS = {"feed": 7, "ideas": 9, "browser": 12}
# 阶段 id -> 显示名；端上直接显示 label（Core 按当前语言给），认不出的阶段显示 id
LABELS: dict[str, dict[str, str]] = {
    "start": {"zh": "开始", "en": "Starting"},
    "window": {"zh": "准备上下文", "en": "Preparing context"},
    "allocate": {"zh": "准备上下文", "en": "Preparing context"},
    "taste_summary": {"zh": "整理口味", "en": "Summarizing your taste"},
    "plan": {"zh": "规划", "en": "Planning"},
    "collect": {"zh": "搜集素材", "en": "Gathering sources"},
    "write_edition": {"zh": "撰写", "en": "Writing"},
    "draft": {"zh": "撰写", "en": "Drafting"},
    "judge": {"zh": "核查", "en": "Reviewing"},
    "verify_ideas": {"zh": "核查", "en": "Reviewing"},
    "recheck": {"zh": "复核", "en": "Re-checking"},
    "repair": {"zh": "修改", "en": "Revising"},
    "check_briefs": {"zh": "对照已有点子", "en": "Checking existing ideas"},
    "persist": {"zh": "保存", "en": "Saving"},
    "browse": {"zh": "操作浏览器", "en": "Browsing"},
    "done": {"zh": "完成", "en": "Done"},
    "failed": {"zh": "失败", "en": "Failed"},
}


def label(app: "App", stage: str) -> str:
    base = stage.rstrip("0123456789").rstrip("_") or stage  # draft_2 -> draft
    lang = i18n.effective(app)
    d = LABELS.get(stage) or LABELS.get(base)
    return (d.get(lang) or d["zh"]) if d else stage


class JobProgress:
    def __init__(self, app: "App", job_id: str, workflow: str, total: int | None = None):
        self.app, self.job_id, self.workflow = app, job_id, workflow
        self.db, self.bus = app.db, app.bus
        self.t0 = time.time()
        self.done = 0
        self.closed = False  # finish() 之后为 True：终态之后不再发任何进度（不会出现 failed 之后的 running）
        hist = self._history()
        self.total = total or (round(statistics.median(h[0] for h in hist)) if hist else DEFAULT_STEPS.get(workflow, 6))
        self.expect_s = statistics.median(h[1] for h in hist) if hist else None

    def _history(self) -> list[tuple[int, float]]:
        try:
            rows = self.db.all(
                "SELECT r.run_id, r.started_at, r.finished_at, (SELECT COUNT(*) FROM workflow_steps s WHERE s.run_id=r.run_id) AS n"
                " FROM workflow_runs r WHERE r.workflow=? AND r.status='succeeded' AND r.finished_at IS NOT NULL ORDER BY r.started_at DESC LIMIT 5",
                (self.workflow,))
        except Exception:  # noqa: BLE001  浏览器任务等没有 workflow_runs 记录
            return []
        return [(int(r["n"]), float(r["finished_at"] - r["started_at"])) for r in rows if r["n"]]

    def _eta_ms(self) -> int | None:
        el = time.time() - self.t0
        if self.expect_s:
            return int(max(0.0, self.expect_s - el) * 1000)
        if self.done:  # 没有历史：按已完成步的平均耗时外推
            return int(el / self.done * max(0, self.total - self.done) * 1000)
        return None

    def emit(self, stage: str, status: str = "running", **extra) -> None:
        if self.closed:
            return
        self.total = max(self.total, self.done + (1 if status == "running" else 0))
        self.bus.emit(JOB_PROGRESS, {"job_id": self.job_id, "workflow": self.workflow, "stage": stage, "label": label(self.app, stage),
                                         "done": self.done, "total": self.total, "eta_ms": self._eta_ms() if status == "running" else 0,
                                         "elapsed_ms": int((time.time() - self.t0) * 1000), "status": status, **extra})

    def stage(self, stage: str) -> None:
        """进入一个阶段（模型步骤开始前发：用户在长步骤里也能看到“正在撰写”）。"""
        self.emit(stage)

    def step_done(self, stage: str) -> None:
        self.done += 1
        self.emit(stage)

    def finish(self, status: str = "done", **extra) -> None:
        if status == "done":
            self.total = self.done = max(self.done, 1)
        self.emit("done" if status == "done" else "failed", status=status, **extra)
        self.closed = True
