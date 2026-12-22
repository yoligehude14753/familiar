# 后台也用付费 key（T-066，docs/design/bg-paid.md）：用户填的按量计费云端 key 默认只给他当面说话用；开了「后台也用付费 key」，
# 主动判断、工作单、目标推进、记忆整理这些后台的活才走它，并且共用一个每日上限（按 token 计，到了停到第二天）。
# 只有付费 key 的人第一次配好时问一次（models.set 回 ask_bg_paid），之后在 设置 › 模型 里改；没问过 = 关。
# 上限只存一份：沿用目标持续推进那份 loop.cloud_daily_tokens（「后台在做什么」里那一行显示同一个值）。
# 用量按来源记，前台 / 后台分开，统一记在 usage 表（ledger.py，唯一权威记录）：取消、失败、被当面说话撤下的那几次按实际消耗（上游没给就估算）也记上。
# 老版本的 kv usage.sources:<本地日期> 已不再读写（库打开时一次性清掉）。
# 金额只是「约」：policies/pricing.toml 认得的服务商 + 模型按公开价估，认不出的只给 token 数。
# 用法：bp = app.bg_paid；bp.held() -> None | "off" | "cap"；bp.record(source, kind, model, usage, bg=True)；bp.view()；bp.set(on=True)
from __future__ import annotations

import contextvars
import re
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..base import design
from ..store import ledger

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB
    from ..store.events import EventBus

# 用户亲手点的「立即跑一圈」：不受每日上限管（开关照样管）。目标 loop 的手动一圈在自己的 task 里置位
CAP_EXEMPT: contextvars.ContextVar[bool] = contextvars.ContextVar("pam_bg_cap_exempt", default=False)
KV_ON = "models.bg_paid"  # "on" / "off"；没有 = 还没问过（按关处理）
PAID = "paid"


class AppUsage:
    """App 装配用的用量端口（UsageSink）：用量记进 bg_paid、后台候选过 background.filter_chain；调用时才去取（LLMClient 先于它们建出来），还没有时不记、不过滤。"""

    def __init__(self, app: "App"):
        self.app = app

    def record(self, source: str, kind: str, model: str, usage: dict | None, bg: bool, preempted: bool = False, **meta: Any) -> int | None:
        bp = getattr(self.app, "bg_paid", None)
        return bp.record(source, kind, model, usage, bg, preempted, **meta) if bp is not None else None

    def bg_filter(self, models: list[str]) -> tuple[list[str], str | None, str | None]:
        bg = getattr(self.app, "background", None)
        return bg.filter_chain(models) if bg is not None else (models, None, None)


def price_of(preset: str, model: str) -> dict | None:
    """这个服务商 + 模型的公开价（每百万 token，{in, out, currency}）；认不出 None。"""
    for row in design.policy("pricing").get("models", []) or []:
        if not isinstance(row, dict) or row.get("preset") != preset:
            continue
        try:
            if re.match(str(row.get("match") or ""), model or "", re.I):
                return {"in": float(row.get("in") or 0), "out": float(row.get("out") or 0), "currency": str(row.get("currency") or "")}
        except re.error:
            continue
    return None


class BgPaid:
    def __init__(self, app: "App", db: "DB", bus: "EventBus"):
        self.app = app
        self.db, self.bus = db, bus

    # ---------- 开关 ----------
    def state(self) -> str | None:
        v = self.db.kv_get(KV_ON)
        return v if v in ("on", "off") else None

    def on(self) -> bool:
        return self.state() == "on"

    def set(self, on: bool | None = None, cap: Any = "keep") -> dict:
        """用户在 设置 › 模型（或第一次配好时的弹框）里选：on 开关；cap 每日上限（token，0 = 不限，None = 回到默认，不给 = 不改）。"""
        if on is not None:
            self.db.kv_set(KV_ON, "on" if on else "off")
        if cap != "keep":
            self.app.loops.set_cloud_cap(cap)
        self.bus.emit("background.updated", {"change": "bg_paid"})
        self.bus.emit("models.updated", {"bg_paid": self.state()})
        return self.view()

    def cap(self) -> int:
        return self.app.loops.cloud_cap()

    def need_ask(self) -> bool:
        """只有付费 key、还没问过：第一次配好付费 key 时问一次「后台也用这把 key 吗？」。"""
        if self.state() is not None:
            return False
        ms = getattr(self.app, "model_sources", None)
        if ms is None:
            return False
        rows = [r for r in ms.view(refresh=False).get("sources") or [] if r.get("enabled", True)]
        paid = [r for r in rows if r.get("kind") == "user" and r.get("paid")]
        free = [r for r in rows if r not in paid and (r.get("kind") != "platform" or r.get("providers"))]
        return bool(paid) and not free

    # ---------- 用量 ----------
    def _tz(self):
        tasks = getattr(self.app, "tasks", None)
        return getattr(tasks, "tz", None)

    def day(self, at: float | None = None) -> str:
        return datetime.fromtimestamp(at or time.time(), tz=self._tz()).strftime("%Y-%m-%d")

    def usage(self, at: float | None = None) -> dict:
        """当天按来源的用量（形状同老的 kv usage.sources）：从 usage 表算（ledger.day_usage）。"""
        return self.app.ledger.day_usage(at)

    def record(self, source: str, kind: str, model: str, usage: dict | None, bg: bool, preempted: bool = False, at: float | None = None, **meta: Any) -> int:
        """记一次调用的用量（按来源、前台 / 后台分开）：LLMClient 每次上游尝试都经这里写进 usage 表（唯一权威记录，ledger.record）。
        preempted：被当面说话撤下的那次，usage 是估算的输入；meta 带 status / estimated / redo_of / role / tier / session_id / origin（llm.py `_account`）。
        缓存字段由捕获出口规范化后随 meta 透传：cached_input_tokens / cache_write_tokens 可为 NULL，usage_details_json 只存口径与来源，不存回包正文。
        返回 usage 行号。老版本的 kv usage.sources 不再写。"""
        u = usage or {}
        status = meta.pop("status", None) or ("preempted" if preempted else "ok")
        estimated = bool(meta.pop("estimated", preempted))
        role = meta.pop("role", None)
        cached_input_tokens = meta.pop("cached_input_tokens", None)
        cache_write_tokens = meta.pop("cache_write_tokens", None)
        usage_details_json = meta.pop("usage_details_json", None)
        return self.app.ledger.record(role=role, model=model, prompt=u.get("prompt_tokens"), completion=u.get("completion_tokens"),
                                      source=ledger.source_of(source, kind), source_id=source, status=status, estimated=estimated,
                                      bg=bg, at=at, cached_input_tokens=cached_input_tokens, cache_write_tokens=cache_write_tokens,
                                      usage_details_json=usage_details_json, **meta)

    def bg_tokens(self, at: float | None = None) -> int:
        """今天后台在付费 key 上一共用了多少 token（上限按它算；含取消 / 失败 / 被撤下的那几次，按实际消耗）。"""
        return self.app.ledger.paid_bg_tokens(at)

    def held(self, at: float | None = None) -> str | None:
        """后台现在能不能用付费 key：None 能用；"off" 开关关着（或还没问过）；"cap" 今天到了上限（明天 0 点再接着）。"""
        if not self.on():
            return "off"
        cap = self.cap()
        if cap and not CAP_EXEMPT.get() and self.bg_tokens(at) >= cap:
            return "cap"
        return None

    # ---------- 金额 ----------
    def _source(self, sid: str) -> dict:
        ms = getattr(self.app, "model_sources", None)
        if ms is None:
            return {}
        return next((x for x in ms._load()["items"] if x.get("id") == sid), None) or {}

    def cost(self, at: float | None = None) -> dict | None:
        """今天后台付费用量约多少钱：{amount, currency}；有一部分认不出价、或混了两种币，就不给（只写 token 数）。"""
        total, cur = 0.0, None
        for k, r in self.usage(at).items():
            if not k.endswith("|bg") or r.get("kind") != PAID:
                continue
            it = self._source(k.rsplit("|", 1)[0])
            p = price_of(it.get("preset") or "", it.get("model") or "")
            if p is None or (cur and p["currency"] != cur):
                return None
            cur = p["currency"]
            total += (int(r.get("prompt") or 0) * p["in"] + int(r.get("completion") or 0) * p["out"]) / 1e6
        return {"amount": round(total, 2), "currency": cur} if cur else None

    def cap_cost(self) -> dict | None:
        """每日上限约多少钱：按后台会用的第一个付费来源的价，输入 / 输出按 8:2 估；认不出 None。"""
        cap = self.cap()
        ms = getattr(self.app, "model_sources", None)
        if not cap or ms is None:
            return None
        for r in ms.view(refresh=False).get("sources") or []:
            if r.get("kind") == "user" and r.get("paid") and r.get("enabled", True):
                p = price_of(r.get("preset") or "", r.get("model") or "")
                return {"amount": round(cap * (0.8 * p["in"] + 0.2 * p["out"]) / 1e6, 2), "currency": p["currency"]} if p else None
        return None

    def view(self, at: float | None = None) -> dict:
        tokens = self.bg_tokens(at)
        return {"on": self.on(), "asked": self.state() is not None, "cap": self.cap(), "cap_default": self.app.loops.cloud_default(),
                "today": tokens, "cost": self.cost(at), "cap_cost": self.cap_cost(), "held": self.held(at)}
