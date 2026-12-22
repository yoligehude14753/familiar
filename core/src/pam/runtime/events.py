"""与 LLM 任务管理器的接口（docs/design/task-system.md / runtime-environment.md §3.3）：环境这一侧发三种事件，真的交给任务登记（M29 A3）。

任务管理器要的三种事件，owner 一律是 job_id（"self" 表示不属于任何 job，是 Core 自己起的）：
- lease.lost     环境被强停 / 对账发现已丢失：owner 收到通知，**不反向改 owner 的状态**（L6）
- lease.paused   磁盘只读档等原因环境被暂停（本阶段没有发射点，留给任务管理器接上后的池 / 磁盘联动）
- env.needs_user 环境缺东西要用户处理（磁盘不够、浏览器没装等）

emit() 记日志 + 追加审计，并调 jobs.registry.on_env_event 把原因标到 owner 的任务上（owner 的状态不由环境改，L6）；不推给总线。
任务到终态时反过来释放它名下的环境登记并停进程，在 RuntimeEnv.release_owner（jobs/registry.py 的状态迁移里调）。

调用面（任务管理器将来这样用，此处只做文档不做实现）：
    runtime.acquire(profile, owner=<job_id>, tier=<model_gate.TIERS 里的档>, spec=...) -> lease | queued
    lease.release()
档位沿用 model_gate.TIERS = ("user","delegated","scheduled","event","goal","background")，下标小的优先。
"""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.runtime.events")

LEASE_LOST = "lease.lost"
LEASE_PAUSED = "lease.paused"
ENV_NEEDS_USER = "env.needs_user"
KINDS = (LEASE_LOST, LEASE_PAUSED, ENV_NEEDS_USER)


def emit(app: "App | None", kind: str, owner: str = "self", rt_id: str | None = None, **info: Any) -> dict | None:
    """发一条事件。绝不抛。info 只放元数据（原因、profile），不放内容。
    owner 是 job_id 时交给任务登记（jobs.registry.on_env_event）；"self" 表示 Core 自己起的，没有任务可通知。"""
    if kind not in KINDS:
        raise ValueError(f"未知的运行环境事件：{kind}")
    try:
        meta = {k: v for k, v in info.items() if v is not None}
        ev = {"kind": kind, "owner": owner or "self", "rt_id": rt_id, "t": round(time.time(), 3), **meta}
        log.info("运行环境事件 %s owner=%s rt=%s %s", kind, ev["owner"], rt_id, meta)
        env = getattr(app, "runtime_env", None)
        if env is not None:
            env.registry.audit("event:" + kind, None, owner=ev["owner"], rt_id=rt_id, **{k: v for k, v in meta.items() if k != "owner"})
        _to_jobs(app, kind, ev["owner"], rt_id, meta)
        return ev
    except Exception:
        log.debug("运行环境事件发不出去", exc_info=True)
        return None


def _to_jobs(app: "App | None", kind: str, owner: str, rt_id: str | None, meta: dict) -> None:
    """把事件交给任务登记：只有 owner 是登记表里的任务才有人收。登记表还没建（任务管理器没开）就没有任务，直接略过。"""
    if owner == "self":
        return
    jobs = getattr(app, "job_manager", None)
    reg = jobs.peek() if jobs is not None and hasattr(jobs, "peek") else None
    if reg is not None:
        reg.on_env_event(kind, owner, rt_id=rt_id, **meta)
