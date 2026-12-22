# pam.jobs：两件事放在一个包里。
#   1. 长任务分阶段进度（JobProgress / PROGRESS_WORKFLOWS / DEFAULT_STEPS / LABELS / label）：原来的 pam/jobs.py，搬到 progress.py，名字照旧从这里导出。
#   2. LLM 任务管理器（docs/design/task-system.md）：registry 登记表、native 各 owner 原生登记、reconcile 对账、pools 池的账、admission 准入闸门。
#      M44 起没有分步开关（flags.py 已删）；App 上的入口是 app.job_manager（manager.Jobs），闸门是 app.job_manager.gate。
from __future__ import annotations

from .progress import DEFAULT_STEPS, LABELS, PROGRESS_WORKFLOWS, JobProgress, label

__all__ = ["DEFAULT_STEPS", "LABELS", "PROGRESS_WORKFLOWS", "JobProgress", "label", "Jobs"]


def __getattr__(name: str):  # Jobs 懒加载：pipeline / browser 只想要 JobProgress，不必因此把整个管理器 import 进来
    if name == "Jobs":
        from .manager import Jobs

        return Jobs
    raise AttributeError(name)


def gate_of(app):
    """任务准入闸门（pam.jobs.admission.Admission）：app.job_manager.gate；没有登记表门面（测试里的假 App）返回 None。"""
    return getattr(getattr(app, "job_manager", None), "gate", None)
