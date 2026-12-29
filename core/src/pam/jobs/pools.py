# 步 3：池的账（docs/design/task-system.md）——「已用」＝登记表里所有持有之和，不单独存。
# 三件事：
#   1. 池表 POOLS：每个池的「上限出处」（读现有配置的同一个读法，不另造）和「现有的计数」（各 owner 自己数的那一个数），一处列全；
#      KEY_MAP 把全仓所有「各管各的并发 / 名额」配置键对到池（或写明为什么不是池：运行环境的 / 不是并发上限），静态测试（J20）据此扫全仓，新增的读取点没登记就红。
#   M44：新旧对照（compare）与「以登记表为准」两条开关路径已删除；闸门的 in_flight 与 Background.used 都读 owner 自己的数。
from __future__ import annotations
from . import gate_of

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable


if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.jobs")
REPORT_KV = "jobs.pools.report"


def _limit(key: str, default: int | None) -> int | None:
    from . import run_center

    v = run_center.limit(key, default)
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return default


def _resource_usage(app: "App", resource_id: str) -> Any:
    """执行资源的那一份账（jobs/resources.py）：准入和这里的计数读的是同一条记录。"""
    return app.job_manager.resources.usage(resource_id)


# ---------- 上限读法（和 owner 自己读的是同一处） ----------
def lim_model(app: "App") -> int | None:
    from ..model import concurrency

    return concurrency.n_of(app)


def lim_jobs(app: "App") -> int | None:
    return gate_of(app).capacity().total_cap


def lim_bg(app: "App") -> int | None:
    return app.background.capacity()


def lim_scheduled(app: "App") -> int | None:
    return _resource_usage(app, "scheduled").capacity


def lim_scheduled_bg(app: "App") -> int | None:
    return _resource_usage(app, "scheduled_bg").capacity


def lim_subagent(app: "App") -> int | None:
    return _limit("runs.subagents", None)


def lim_subagent_session(app: "App") -> int | None:
    from ..base import design

    return _subagents(app)._per_session(design.policy("subagent"))


def lim_workflow(app: "App") -> int | None:
    return _limit("runs.workflow_agents", None)


def lim_summarize(app: "App") -> int | None:
    s = _summarizer(app)
    return s.concurrency() if s is not None else _limit("runs.summarize", None)


def lim_images(app: "App") -> int | None:
    n = _limit("runs.images", 1)
    return max(1, n) if n is not None else None


def lim_search(app: "App") -> int | None:
    return _limit("runs.background_search", 2)


def lim_share(app: "App") -> int | None:
    return app.compute_share.max_shared_concurrency()


def lim_heavy(app: "App") -> int | None:
    return _resource_usage(app, "heavy").capacity


# ---------- 现有计数（各 owner 自己数的那一个数） ----------
def _summarizer(app: "App") -> Any:
    fn = getattr(app.ingest, "summarizers", {}).get(None)
    return getattr(fn, "__self__", None)


def _subagents(app: "App") -> Any:
    return app.subagents


def used_model(app: "App") -> int | None:
    gate = getattr(getattr(app, "llm", None), "gate", None)
    if gate is None or not hasattr(gate, "own_active"):
        return None
    a = gate.own_active()
    return int(a["mine"]) + int(a["friends"])


def used_jobs(app: "App") -> int | None:
    g = gate_of(app)
    return g.counted() + len(g.observed())


def used_bg(app: "App") -> int | None:
    return len(app.background.active)


def used_scheduled(app: "App") -> int | None:
    return _resource_usage(app, "scheduled").occupied


def used_scheduled_bg(app: "App") -> int | None:
    return _resource_usage(app, "scheduled_bg").occupied


def used_heavy(app: "App") -> int | None:
    return _resource_usage(app, "heavy").occupied


def used_subagent(app: "App") -> int | None:
    live = {aid for aid, task in _subagents(app).tasks.items() if not task.done()}
    for row in app.db.all(
        "SELECT a.agent_id, json_type(s.context,'$.agent_worker_dispatch') AS dispatch "
        "FROM subagents a LEFT JOIN sessions s ON s.session_id=a.session_id "
        "WHERE a.status IN ('queued','starting','running','parked','waiting_compute','paused','awaiting_user','orphaned')"
    ):
        if row["dispatch"] == "object":
            live.discard(row["agent_id"])
        else:
            live.add(row["agent_id"])
    return len(live)


def used_subagent_session(app: "App") -> int | None:
    h = getattr(_subagents(app), "holding", {})
    return max((len(v) for v in h.values()), default=0)


def used_summarize(app: "App") -> int | None:
    s = _summarizer(app)
    return None if s is None else (s._sem.borrowed_tokens if s._sem is not None else 0)


def used_images(app: "App") -> int | None:
    s = _summarizer(app)
    return None if s is None else (s._img_sem.borrowed_tokens if s._img_sem is not None else 0)


def used_search(app: "App") -> int | None:
    return int((getattr(app.cfg, "__dict__", {}).get("_bg_search") or {}).get("n", 0))


def used_share(app: "App") -> int | None:
    gate = getattr(getattr(app, "llm", None), "gate", None)
    if gate is None or not hasattr(gate, "own_active"):
        return None
    return int(gate.own_active()["friends"])


@dataclass(frozen=True)
class Pool:
    name: str
    desc: str
    keys: tuple[str, ...]                                   # 它读的配置键（KEY_MAP 里这些键都指向它）
    limit: Callable[["App"], int | None]                    # 上限（owner 现有的读法）
    owner_used: Callable[["App"], int | None] | None = None  # owner 现有的计数；None = 没有可读的现占数（只有局部变量里的信号量）
    held: bool = False                                      # 登记表里有对应的占用（Job.claims 里声明这个池）→ 逐一对照
    note: str = ""


POOLS: dict[str, Pool] = {p.name: p for p in (
    Pool("model", "模型活跃并发（模型门里已发出未结束的上游请求）", ("model.own_default", "model.paid_default", "model.share_default", "model.max_factor", "model.total_max"),
         lim_model, used_model, False, "仍是模型门自己的账；登记表只读（§7.3）"),
    Pool("jobs", "在办总数（闸门：开了工的 + 等算力没到期的 + 交办在做的）", ("admission.total_factor", "admission.friends_reserved", "admission.compute_wait_reassess_hours"),
         lim_jobs, used_jobs, True, "步 3 以登记表为准的池之一"),
    Pool("bg_agent", "后台 agent 位（目标一圈 / 主动工单）", ("runs.background", "runs.background_share"), lim_bg, used_bg, True, "步 3 以登记表为准的池之一；闲时子数（idle）仍读 Background.active"),
    Pool("scheduled", "用户的定时运行（执行资源 scheduled）", ("runs.scheduled",), lim_scheduled, used_scheduled, False,
         "执行资源占用，与调度器准入同一份账（jobs/resources.py）：等审批时 Slot 还票，所以等审批的运行算在办、不算占用"),
    Pool("scheduled_bg", "Familiar 自己的定时作业（执行资源 scheduled_bg）", ("runs.scheduled_background",), lim_scheduled_bg, used_scheduled_bg, False, "同 scheduled"),
    Pool("subagent", "子任务在办总量（全部会话，含排队、等人、停止中）", ("runs.subagents",), lim_subagent, used_subagent, True,
         "未结束记录与实际尚未退出的执行任务取并集，不把取消请求当退出"),
    Pool("subagent_session", "子任务（每个会话）", ("runs.subagents_per_session", "subagent.max_children"), lim_subagent_session, used_subagent_session, False,
         "每会话的数：登记表里 job 带 session_id，派生得出，这一阶段只列上限与现占"),
    Pool("workflow_step", "一次工作流里同时在跑的 agent（每次运行一个信号量）", ("runs.workflow_agents",), lim_workflow, None, False,
         "信号量是 _execute 里的局部变量，读不到现占数：下一阶段在步骤开始 / 结束处登记"),
    Pool("ingest_summarize", "摘要同时调模型的组数", ("runs.summarize",), lim_summarize, used_summarize, False, "文字摘要实际持有的名额（含拿到名额后让路的等待）"),
    Pool("ingest_images", "读图同时几次", ("runs.images",), lim_images, used_images, False, "图片摘要实际持有的名额，与文字摘要分开统计"),
    Pool("ingest_search", "后台档同时几次网页搜索", ("runs.background_search",), lim_search, used_search, False, "owner 是 cfg 上的一个计数"),
    Pool("heavy", "重活（不调模型，放独立进程跑）同时几个；不占在办总数", ("work.resources.heavy",), lim_heavy, used_heavy, False,
         "执行资源 heavy，与 jobs/heavy.py 的准入同一份账（jobs/resources.py）"),
    Pool("share_in", "朋友请求合计并发（我这台）", ("runs.share_host",), lim_share, used_share, False, "仍是 compute_share / 模型门；登记表只读"),
)}

# 全仓「各管各的并发 / 名额」配置键 → 池。值：池名 / "env:<原因>"（运行环境管理的，不在这里）/ "n/a:<原因>"（不是并发上限）。
# J20 的静态扫描拿它对：src 里每个 run_center.limit("…") / runs("…") 的键、runs.toml 的 [runs] 与 [phone] 段每个键都要在这里，新读取点没登记就红。
KEY_MAP: dict[str, str] = {
    "runs.scheduled": "scheduled", "runs.scheduled_background": "scheduled_bg",
    "runs.background": "bg_agent", "runs.background_share": "bg_agent",
    "runs.share_host": "share_in",
    "runs.workflow_agents": "workflow_step",
    "runs.summarize": "ingest_summarize", "runs.images": "ingest_images", "runs.background_search": "ingest_search",
    "runs.subagents": "subagent", "runs.subagents_per_session": "subagent_session",
    "runs.share_reserve_tokens": "n/a:共享额度剩余量的阈值，不是并发上限",
    "runs.bg_commands": "env:转后台的命令（运行环境管理）",
    "phone.default_max": "env:手机并行（运行环境管理）", "phone.max": "env:手机并行（运行环境管理）", "phone.max_live": "env:手机后台屏（运行环境管理）",
    "phone.probe_timeout_s": "n/a:手机探测超时", "phone.a11y_down_s": "n/a:手机无障碍冷却", "phone.page_bounce_max": "n/a:手机操作圈数保险", "phone.auto_continue": "n/a:手机步数续做", "phone.consent_ttl_s": "n/a:占屏同意有效期",
    "phone.media_grace_s": "n/a:手机任务期间新画面不当新材料的秒数，不是并发上限",
    "phone.start_stall_s": "n/a:手机任务派出后多久还没开工就对账的秒数，不是并发上限", "phone.background_max_s": "n/a:后台手机任务自己的总时长秒数，不是并发上限", "phone.verify_steps": "n/a:付后只读核实最多走的步数，不是并发上限", "phone.same_tap_max": "n/a:同一按钮连点几次页面没变就停下交还用户，不是并发上限",
    "phone.purchase_quiet_origins": "n/a:买票期间静默主动卡的来源前缀，不是并发上限", "phone.purchase_quiet_goal_loops": "n/a:买票期间是否静默目标 loop 卡，不是并发上限",
    "phone.segment_steps": "n/a:单段最多走几步（分段步数账 U12：段上限与调用方预算对齐），不是同时跑几个的并发上限",
    "phone.segment_inherit": "n/a:续跑是否继承已走步数（分段步数账 U12），不是同时跑几个的并发上限",
    "phone.pay_latch": "n/a:段级付款闩（同一段停在付款确认前后不再重派，phone/pay_latch.py），是一次派单挡不挡的判断、不是并发上限",
    "phone.vision": "n/a:截图模式同屏去重的三个开关（phone.vision.dedupe_same_screen / dedupe_carry_over / dedupe_terminal_step，phone_vision.dedupe_switches），是一张子表、不是并发上限",
}


def pool_of_key(key: str) -> str | None:
    v = KEY_MAP.get(key)
    return v if v and not v.startswith(("env:", "n/a:")) else None
