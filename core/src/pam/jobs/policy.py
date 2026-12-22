# 重活的策略表：每一类重活的规矩写在 policies/runs.toml 的 [work.kinds.<名字>]，缺的字段给默认（P3 §4.3）。
# 一句话：heavy.run / bg.thread 问 spec(kind) 要「在哪跑、占哪个执行资源、超时、重试、重启后怎么办、结果放哪」；这里不执行任何东西。
# 任务类型只引用资源（resource），资源的容量单列在 [work.resources]：哪几类共用一个资源在这张表里写明，不在调用处各自起信号量。
# 用法：policy.spec("某类") → KindSpec；policy.resource_capacity("heavy") → 容量；测试里 policy.override(kind, timeout_s=1) / policy.override_resource(rid, 1) 临时改（policy.reset() 清掉）。
from __future__ import annotations

from dataclasses import replace
from typing import Any

from ..base import design
from . import registry as R

WHERES = ("loop", "thread", "process", "exec")
REPLAYS = ("safe", "never", "drop")
RESULTS = ("inline", "file")
DRAINS = ("wait", "cancel", "ignore")
NO_RESOURCE = "none"
DEFAULT_RESOURCE = {"process": "heavy", "thread": "thread"}
RUNS_CAPACITY_KEYS = {"scheduled": "runs.scheduled", "scheduled_bg": "runs.scheduled_background"}  # 定时运行的执行位：容量沿用 [runs] 的两个键

_overrides: dict[str, dict[str, Any]] = {}
_resource_overrides: dict[str, int] = {}


def reconcile_mode() -> str:
    """对账模式（policies/runs.toml jobs.reconcile）：off | report | enforce（enforce 只对重活类型和 replay = never 的类型动手，见 jobs/reconcile.py）。
    M44 起开关都收在这里，不再有分步开关。"""
    v = str(design.policy("runs").get("jobs.reconcile", "off")).lower()
    return v if v in ("report", "enforce") else "off"


def work(key: str, default: Any) -> Any:
    """[work] 段的全局值（用到时现取）。"""
    return design.policy("runs").get(f"work.{key}", default)


def override(kind: str, **fields: Any) -> None:
    """测试用：临时改某一类的字段（优先于 runs.toml）。"""
    _overrides.setdefault(kind, {}).update(fields)


def override_resource(resource_id: str, capacity: int) -> None:
    """测试用：临时给一个执行资源定容量（优先于 runs.toml；已建好的池在下一次读容量时就地同步成这个值）。"""
    _resource_overrides[resource_id] = max(1, int(capacity))


def reset() -> None:
    _overrides.clear()
    _resource_overrides.clear()


def _pick(v: Any, allowed: tuple[str, ...], default: str) -> str:
    return v if isinstance(v, str) and v in allowed else default


def _num(v: Any, default: float, *, lo: float = 0.0) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= lo else float(default)


def _int(v: Any, default: int | None, *, lo: int = 0) -> int | None:
    return int(v) if isinstance(v, int) and not isinstance(v, bool) and v >= lo else default


def known(kind: str) -> bool:
    """这一类在策略表里有条目（或是代码里声明为重活的类型）。"""
    if kind in _overrides:
        return True
    tbl = design.policy("runs").get("work.kinds", {})
    return isinstance(tbl, dict) and kind in tbl


def spec(kind: str) -> R.KindSpec:
    """这一类的完整规矩：代码侧 KINDS 里的那行打底，runs.toml 的 [work.kinds.<名字>] 和测试覆盖逐字段盖上去；字段缺或不合法就用默认。
    resource：这一类占哪个执行资源——表里写明的就用；没写按 where（process → heavy，thread → thread）；写 "none" = 不占资源、只登记和计时。"""
    base = R.KINDS.get(kind) or R.KindSpec(False, False, llm=False, where="process")
    raw: dict[str, Any] = {}
    tbl = design.policy("runs").get("work.kinds", {})
    if isinstance(tbl, dict) and isinstance(tbl.get(kind), dict):
        raw.update(tbl[kind])
    raw.update(_overrides.get(kind, {}))
    where = _pick(raw.get("where"), WHERES, base.where if kind in R.KINDS else "process")
    counts = raw.get("counts")
    counts = counts if isinstance(counts, bool) else base.counts_now
    named = raw.get("resource") if isinstance(raw.get("resource"), str) and raw.get("resource") else base.resource
    resource = "" if named == NO_RESOURCE else (named or DEFAULT_RESOURCE.get(where, ""))
    return replace(
        base,
        where=where,
        resource=resource,
        timeout_s=_num(raw.get("timeout_s"), base.timeout_s, lo=0.001),
        grace_s=_num(raw.get("grace_s"), work("grace_s", 1.0), lo=0.0),
        retries=_int(raw.get("retries"), base.retries) or 0,
        replay=_pick(raw.get("replay"), REPLAYS, base.replay),
        result=_pick(raw.get("result"), RESULTS, base.result),
        output_cap=_int(raw.get("output_cap"), int(work("output_cap_bytes", 262144)), lo=1) or 262144,
        drain=_pick(raw.get("drain"), DRAINS, base.drain),
        counts_now=counts,
        counts_target=counts,
    )


def resource_capacity(resource_id: str) -> int:
    """执行资源的容量（ResourceQuota 的容量出处，用到时现取）：定时运行两组读 [runs]；其余读 [work.resources]。
    策略表里引用了却没给容量的资源直接报错——资源要在表里显式建出来，不在调用处临时造。"""
    if resource_id in _resource_overrides:
        return _resource_overrides[resource_id]
    if resource_id in RUNS_CAPACITY_KEYS:
        from . import run_center

        return max(1, int(run_center.limit(RUNS_CAPACITY_KEYS[resource_id], 2)))
    table = work("resources", {})
    capacity = table.get(resource_id) if isinstance(table, dict) else None
    if not isinstance(capacity, int) or isinstance(capacity, bool) or capacity < 1:
        raise KeyError(f"执行资源 {resource_id!r} 没有在 runs.toml [work.resources] 里给容量")
    return capacity

