# 运行中心「任务」行的用户可见文案（docs/design/task-system.md）：登记表里的 job → locale 键 → 一句人话。
# 文案和「状态 → 键」的对应（中英各一份，过 test_user_visible_glossary）；运行中心读登记表出行（jobs.ui.rows，jobs/ui.py）时用它写每一行的话。
# 用法：view.text(job, lang, n=前面还有几件) → 这一行的 why；view.kind_label(job, lang) → 这一类的名字。
from __future__ import annotations

from ..base import locale as i18n
from . import registry as R

KIND_KEY = {"card_gen": "job.kind.card_gen", "delegated": "job.kind.delegated"}
STAGE_KEY = {"judge": "job.stage.judge", "make": "job.stage.make"}


def state_key(j: R.Job) -> str:
    """这一件现在的状态对应哪条文案（没有对应的返回空串：不编一句话）。"""
    s, code = j.state, j.reason_code
    if s == R.QUEUED:
        return {"front": "job.state.queued.pinned_front", "back": "job.state.queued.pinned_back"}.get(j.user_pin, "job.state.queued")
    if s == R.PARKED:
        return {"phone": "job.state.parked.phone", "approval": "job.state.parked.approval"}.get(code, "")
    if s == R.WAITING_COMPUTE:
        return "job.state.waiting_compute"
    if s == R.PAUSED:
        return "job.state.paused.quota" if code == "quota" else "job.state.paused.snoozed"
    if s == R.EXPIRED:
        return "job.state.expired.compute"
    if s == R.MERGED:
        return "job.state.merged"
    if s == R.AWAITING_USER:
        return "job.state.awaiting_user"
    return ""


def kind_label(j: R.Job, lang: str) -> str:
    kind = "delegated" if j.delegated and j.kind in ("card_gen", "delegated") else j.kind
    key = KIND_KEY.get(kind) or f"job.kind.{kind}"
    return i18n.t(key, lang) if key in i18n.STRINGS else ""


def stage_label(j: R.Job, lang: str) -> str:
    if j.kind == "pipeline_step" and j.stage:  # 整理管线：stage 记的是流程名，人话在 locale 的 job.pipeline.<流程名>；没有对应的只显示「后台整理」
        key = f"job.pipeline.{j.stage}"
        return i18n.t(key, lang) if key in i18n.STRINGS else ""
    key = STAGE_KEY.get(j.stage, "")
    return i18n.t(key, lang) if key else ""


def text(j: R.Job, lang: str, n: int = 0) -> str:
    key = state_key(j)
    return i18n.t(key, lang, n=n) if key else ""
