# LLM 任务管理器契约测试的公用小工具（docs/design/task-system.md）：假钟、造一个能用的登记表。
from __future__ import annotations


class Clock:
    def __init__(self, t: float = 1_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def set_flags(monkeypatch, **kv):
    """（M44 之后只剩对账模式）分步开关已全部删除，功能一律在线；保留这个函数只是让契约用例不用逐个改调用。
    reconcile="report" | "enforce" 会把 jobs/policy.reconcile_mode 钉成这个值；别的键忽略。返回传进来的值。"""
    if "reconcile" in kv:
        from pam.jobs import policy

        monkeypatch.setattr(policy, "reconcile_mode", lambda: kv["reconcile"])
    return {k.replace("__", "."): v for k, v in kv.items()}


def resync(app):
    """（M44-d 删镜像后）把触发器那几张表的现状重新记进登记表：测试里直接改表之后叫一下，等于旧的 jm.sync。"""
    from pam.jobs import card

    card.rebook_all(app)
