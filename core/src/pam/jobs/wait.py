# 统一等待规则的执行（docs/design/task-system.md）。「等算力过期」只有这一套：
#   · 等算力的触发超过 [jobs.wait] compute_expire_hours（runs.toml，24；0 = 不过期）作废并写明原因，
#     起点是这一段等待真正开始的时刻（wait_since：闸门票的 compute_since / 登记表里这一件的 wait_since），不是触发进来的时刻；两处都没有时才退回 created_at；
#   · queued 只清孤儿（闸门 sweep 的 orphan_s）；paused / awaiting_user 不过期；
#   · 原先的 R-05 旧函数体（proactive.toml triggers.compute_wait_expire_hours）、闸门 72 小时降级（admission.compute_wait_reassess_hours）和新旧对照都已删除（M44）：
#     旧键只在启动时由 migrate_old_keys 读一次、搬进 compute_expire_hours 并记一条告警。
# merge_waiting：等待中内容完全一样的触发并进最早那条（被并的 job 终态 merged、写明并进谁；最早那条 merged_n +1）。
from __future__ import annotations
from . import gate_of

import hashlib
import json
import logging
import time
from typing import TYPE_CHECKING, Any

from ..base import design
from . import card, pins
from . import registry as R
from .consts import WAIT_COMPUTE

if TYPE_CHECKING:
    from ..app import App
    from ..initiative.proactive_triggers import Triggers

log = logging.getLogger("pam.jobs")


OLD_KEYS = (("proactive", "triggers.compute_wait_expire_hours"), ("runs", "admission.compute_wait_reassess_hours"))


def hours() -> float:
    """等算力多久作废（[jobs.wait] compute_expire_hours；0 = 不过期）。"""
    return float(design.policy("runs").get("jobs.wait.compute_expire_hours", 24))


def orphan_s() -> float:
    """排队多久没人再来问就当孤儿清掉（[admission] orphan_s，闸门 sweep 用）。"""
    return float(design.policy("runs").get("admission.orphan_s", 21600))


def migrate_old_keys() -> list[str]:
    """用户覆盖文件里还写着旧键的：启动时读一次——proactive.toml [triggers] compute_wait_expire_hours 的值写进 runs.toml [jobs.wait] compute_expire_hours
    （新键用户已经自己写过的不覆盖），旧键从文件里去掉，每个旧键记一条告警；runs.toml [admission] compute_wait_reassess_hours（72 小时降级，规则已删）只去掉。返回处理过的旧键。"""
    import tomllib

    dd = design.design_dir()
    if dd is None:
        return []
    files: dict[str, dict] = {}
    for dom, _ in OLD_KEYS:
        p = dd / "policies" / f"{dom}.toml"
        if p.exists() and dom not in files:
            try:
                files[dom] = tomllib.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                log.warning("覆盖文件 %s 读不出来，旧键没迁", p, exc_info=True)
    done: list[str] = []
    new_val: Any = None
    for dom, dotted in OLD_KEYS:
        data = files.get(dom)
        if data is None:
            continue
        *path, leaf = dotted.split(".")
        cur = data
        for part in path:
            cur = cur.get(part) if isinstance(cur, dict) else None
        if not isinstance(cur, dict) or leaf not in cur:
            continue
        if dom == "proactive":
            new_val = cur[leaf]
        cur.pop(leaf)
        done.append(f"{dom}.{dotted}")
        log.warning("策略覆盖文件里的旧键 %s.%s 已不再使用：%s", dom, dotted, "值搬进 runs.toml jobs.wait.compute_expire_hours" if dom == "proactive" else "72 小时降级规则已删，只去掉")
    if not done:
        return []
    if new_val is not None and not isinstance(new_val, bool) and isinstance(new_val, (int, float)):
        runs = files.setdefault("runs", {})
        if "compute_expire_hours" not in ((runs.get("jobs") or {}).get("wait") or {}):
            runs.setdefault("jobs", {}).setdefault("wait", {})["compute_expire_hours"] = new_val
    for dom, data in files.items():
        p = dd / "policies" / f"{dom}.toml"
        for k in [k for k, v in data.items() if isinstance(v, dict) and not v]:
            data.pop(k)  # 去掉后留下的空表
        try:
            design.write_override(f"policies/{dom}.toml", design.dump_toml(data))
        except (OSError, ValueError, RuntimeError):
            log.warning("覆盖文件 %s 写不回去，旧键留着", p, exc_info=True)
    return done


def wait_start(app: "App", t: dict) -> float:
    """这条等算力的触发这一段等待从什么时候开始：闸门票的 compute_since 与登记表里这一件的 wait_since 取较早的；都没有（没在闸门里等过）退回触发进来的时刻。"""
    tid = t["trigger_id"]
    cands: list[float] = []
    tk = gate_of(app).tickets.get(f"trg:{tid}")
    if tk is not None and getattr(tk, "compute_since", 0):
        cands.append(float(tk.compute_since))
    jm = getattr(app, "job_manager", None)
    if jm is not None and getattr(jm, "_registry", None) is not None:
        j = jm.registry.get(card.KIND, card.key_of_trigger(tid))
        if j is not None and j.state == R.WAITING_COMPUTE and j.wait_since:
            cands.append(float(j.wait_since))
    return min(cands) if cands else float(t["created_at"])


def _release(app: "App", tid: str) -> None:
    try:
        gate_of(app).release(f"trg:{tid}")
    except Exception:  # 闸门的票由 sweep 兜底
        log.warning("统一等待规则：释放 %s 的票出错", tid, exc_info=True)


def _sync(app: "App") -> None:
    card.rebook_all(app)  # 触发那一侧（_quiet）改的时候已经各自登记 / 收工；这里把还排着的整体再对一遍


def expire(triggers: "Triggers") -> int:
    """执行：等算力超时的触发作废并写明原因。返回作废了几条。"""
    app, h = triggers.app, hours()
    if h <= 0:
        return 0
    jm = getattr(app, "job_manager", None)
    now = jm.clock() if jm is not None else time.time()
    rows = app.db.all("SELECT * FROM proactive_triggers WHERE status='queued' AND work_id IS NULL AND reason LIKE ? ORDER BY created_at", (WAIT_COMPUTE + "%",))
    n = 0
    for t in rows:
        if now < wait_start(app, t) + h * 3600:
            continue
        last = str(t.get("reason") or "")[len(WAIT_COMPUTE):].strip()
        triggers._quiet(t, f"等了 {int(h)} 小时模型还是用不了，已归档不再等（最后一次：{last[:160] or '没记下原因'}）", word="expired", code="wait_timeout")
        _release(app, t["trigger_id"])
        n += 1
    if n:
        log.info("主动触发等算力超过 %d 小时，已归档 %d 条（统一等待规则）", int(h), n)
        _sync(app)
    return n


def fingerprint(t: dict) -> str:
    """「完全重复」的口径：类型、来源、子类型、标题、详情、引用、负载全一样（key 不同才会有两条）。"""
    parts = [t.get(k) for k in ("kind", "origin", "subtype", "title", "detail", "refs", "payload")]
    return hashlib.sha1(json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def merge_waiting(triggers: "Triggers") -> int:
    """等待中（排着等判且最后一次写的是「等算力」）内容完全一样的触发并进最早那条。返回并掉了几条。"""
    app = triggers.app
    rows = app.db.all("SELECT * FROM proactive_triggers WHERE status='queued' AND work_id IS NULL AND reason LIKE ? ORDER BY created_at", (WAIT_COMPUTE + "%",))
    keep: dict[str, dict] = {}
    plan: list[tuple[dict, str]] = []
    for t in rows:
        fp = fingerprint(t)
        k = keep.setdefault(fp, t)
        if k is not t:
            plan.append((t, k["trigger_id"]))
    if not plan:
        return 0
    jm = getattr(app, "job_manager", None)
    if jm is not None and getattr(jm, "_registry", None) is not None:
        card.rebook_all(app)  # 先让登记表认得这几件；被并的 job 一收工就从表里没了，merged_into / merged_n 要在它们还活着时写上
        reg = jm.registry
        for t, kept in plan:
            kj, dj = reg.get(card.KIND, card.key_of_trigger(kept)), reg.get(card.KIND, card.key_of_trigger(t["trigger_id"]))
            if kj is not None:
                kj.merged_n += 1
            if dj is not None:
                dj.merged_into = kj.job_id if kj is not None else ""
                if kj is not None:
                    pins.merged_pin(kj, dj)  # 同一件被合并：保留最靠前的 user_pin（§3.9 / §3.10）
    for t, kept in plan:
        triggers._quiet(t, f"{card.MERGED_PREFIX}，已并进 {card.key_of_trigger(kept)}", word="merged", code="duplicate")
        _release(app, t["trigger_id"])
    _sync(app)
    log.info("主动触发：等待中完全重复的并掉了 %d 条", len(plan))
    return len(plan)
