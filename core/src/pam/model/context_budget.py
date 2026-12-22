# 上下文预算（docs/design/context-budget.md §6）：一个模型这一步的各条线全由生效窗口推出，调用方不再写死字数。
#   trigger：② 压缩阈值 = 窗口 × trigger_ratio（0.8）
#   hard：③ 请求前裁剪的硬上限 = 窗口 − reserve（pi reserveTokens 16384）
#   input_max：一次摘要 / 整理类调用的输入上限 = 窗口 × input_ratio（0.8）；放不下就分段，不截断（用户 11-25 定）
#   keep_recent：② 压缩后保留原文的 token 数（pi keepRecentTokens 20000）；窗口太小时自动下调
# 计量（measure）：上一次服务商回报的真实 token + 之后新增消息的估算（pi estimateContextTokens）；没有回报时整段估算。
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..base import design
from . import model_profile
from .tokens import estimate_budget, estimate_rows_budget

if TYPE_CHECKING:
    from ..conf.config import Config

log = logging.getLogger("pam.context_budget")

DEFAULT_TRIGGER_RATIO = 0.8
DEFAULT_INPUT_RATIO = 0.8
DEFAULT_RESERVE_TOKENS = 16384
DEFAULT_KEEP_RECENT_TOKENS = 20000
FIXED_OVERHEAD_GUESS = 40000  # 系统提示 + 工具定义的估计（线上主聊天约 2–4 万 token），只用于下面的一致性约束
MIN_KEEP_RECENT_TOKENS = 2000


@dataclass(frozen=True)
class ContextBudget:
    window: int
    reserve: int
    trigger: int
    hard: int
    input_max: int
    keep_recent: int


@dataclass(frozen=True)
class ContextUsage:
    tokens: int
    usage_tokens: int
    trailing_tokens: int
    source: str  # "usage" | "estimate"


def _policy_number(key: str, default: float) -> float:
    value = design.policy("context").get(key, default)
    return value if isinstance(value, (int, float)) and value > 0 else default


def budget_for(cfg: "Config", model: str, learned_tokens: int | None = None) -> ContextBudget:
    window = model_profile.context_window(cfg, model, learned_tokens)
    reserve = int(_policy_number("compaction.reserve_tokens", DEFAULT_RESERVE_TOKENS))
    reserve = min(reserve, window // 4)
    trigger = int(window * _policy_number("compaction.trigger_ratio", DEFAULT_TRIGGER_RATIO))
    input_max = int(window * _policy_number("compaction.input_ratio", DEFAULT_INPUT_RATIO))
    keep_recent = int(_policy_number("compaction.keep_recent_tokens", DEFAULT_KEEP_RECENT_TOKENS))
    # 压完剩下的（固定开销 + 保留原文）要明显小于压缩阈值，否则刚压完下一步又要压
    keep_ceiling = trigger // 2 - min(FIXED_OVERHEAD_GUESS, trigger // 4)
    if keep_recent > keep_ceiling:
        adjusted = max(MIN_KEEP_RECENT_TOKENS, keep_ceiling)
        log.warning("窗口 %d 太小：压缩后保留原文从 %d 调到 %d token", window, keep_recent, adjusted)
        keep_recent = adjusted
    return ContextBudget(window=window, reserve=reserve, trigger=trigger, hard=window - reserve, input_max=input_max, keep_recent=keep_recent)


def _meta(row: dict) -> dict:
    raw = row.get("meta")
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw or "{}") or {}
    except ValueError:
        return {}


def measure(rows: list[dict], *, system: str = "", tools: list | None = None, model: str | None = None) -> ContextUsage:
    """rows：库行（按时间顺序）。最近一条带 meta.usage 的助手消息之后没有压缩、模型也相同时，用它的真实回报 + 之后行的估算；否则整段估算。"""
    fixed = estimate_budget([{"role": "system", "content": system}] if system else [], tools)
    anchor_index, anchor_usage = None, None
    for index in range(len(rows) - 1, -1, -1):
        meta = _meta(rows[index])
        if meta.get("compaction"):
            break
        usage = meta.get("usage")
        if rows[index].get("role") == "assistant" and isinstance(usage, dict) and usage.get("prompt_tokens"):
            if model and usage.get("model") and usage["model"] != model:
                break
            anchor_index, anchor_usage = index, usage
            break
    if anchor_index is None:
        estimated = fixed + estimate_rows_budget(rows)
        return ContextUsage(tokens=estimated, usage_tokens=0, trailing_tokens=estimated, source="estimate")
    reported = int(anchor_usage.get("prompt_tokens") or 0) + int(anchor_usage.get("completion_tokens") or 0)
    trailing = estimate_rows_budget(rows[anchor_index + 1:])
    return ContextUsage(tokens=reported + trailing, usage_tokens=reported, trailing_tokens=trailing, source="usage")


def session_context(cfg: "Config", db, session_id: str, llm=None) -> dict:
    """会话状态（/status、§10.3）里的上下文三项：这个会话当前未压缩历史的计量、主聊天模型的生效窗口、计量来源。
    模型取 cfg.model_for("chat")（混合执行时就是执行这一步的那台 Core 的配置）；llm 有 learned_ctx 就把学到的上限算进窗口。
    不含系统提示和工具定义（/status 不拼提示词），所以是「约」。"""
    model = cfg.model_for("chat")
    rows = db.all("SELECT * FROM messages WHERE session_id=? AND compacted=0 ORDER BY created_at, rowid", (session_id,))
    usage = measure(rows, model=model)
    learned_lookup = getattr(llm, "learned_ctx", None)
    learned_tokens = learned_lookup(model) if callable(learned_lookup) else None
    return {"context_tokens": usage.tokens, "context_window": model_profile.context_window(cfg, model, learned_tokens),
            "context_source": usage.source}
