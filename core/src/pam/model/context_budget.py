# 上下文预算（docs/design/context-budget.md §6）：一个模型这一步的各条线全由生效窗口推出，调用方不再写死字数。
#   trigger：② 压缩阈值 = 窗口 × trigger_ratio（0.8）
#   hard：③ 请求前裁剪的硬上限 = 窗口 − reserve（pi reserveTokens 16384）
#   input_max：一次摘要 / 整理类调用的输入上限 = 窗口 × input_ratio（0.8）；放不下就分段，不截断（用户 11-25 定）
#   keep_recent：② 压缩后保留原文的 token 数（pi keepRecentTokens 20000）；窗口太小时自动下调
# 计量（measure）：上一次服务商回报的真实 token + 之后新增消息的估算（pi estimateContextTokens）；没有回报时整段估算。
from __future__ import annotations

import json
import logging
import math
import sqlite3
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
DEFAULT_RESERVE_RATIO = 0.125
DEFAULT_RESERVE_TOKENS = 16384
RESERVE_MIN_TOKENS = 1024
RESERVE_MAX_TOKENS = 65536
DEFAULT_KEEP_RECENT_RATIO = 0.16
DEFAULT_KEEP_RECENT_TOKENS = 20000
KEEP_RECENT_FLOOR_RATIO = 0.02
KEEP_RECENT_FLOOR_TOKENS = 256
DEFAULT_SUMMARY_RESERVE_RATIO = 0.08
SUMMARY_RESERVE_MIN_TOKENS = 1024
SUMMARY_RESERVE_MAX_TOKENS = 65536
DEFAULT_TRIGGER_HEADROOM_RATIO = 0.02


@dataclass(frozen=True)
class ContextBudget:
    window: int
    reserve: int
    trigger: int
    hard: int
    input_max: int
    keep_recent: int
    summary_reserve: int = 0
    fixed_cap: int = 0


@dataclass(frozen=True)
class ContextUsage:
    tokens: int
    usage_tokens: int
    trailing_tokens: int
    source: str  # "usage" | "estimate"


def _policy_number(key: str, default: float) -> float:
    value = design.policy("context").get(key, default)
    return value if isinstance(value, (int, float)) and value > 0 else default


def budget_limits(window: int, *, fixed_tokens: int = 0) -> dict[str, int]:
    """所有预算层（context_budget / context_fit / context_assembler）共用的一套推导。

    context.toml 里的 compaction.reserve_tokens / keep_recent_tokens 是收敛上限：
    小窗口仍按比例自动下调（不会把 32K 的一半窗口留成输出余量），大窗口时它们真正生效
    （例如 256K 档 reserve=16384、keep_recent=20000，而不是比例算出的 32768/36700）。
    fixed_tokens 给固定开销（系统提示 + 工具定义）时，keep_recent 会按 trigger 里剩下能放原文的空间收紧。"""
    w = max(0, int(window or 0))
    fixed = max(0, int(fixed_tokens or 0))
    if w <= 0:
        return {"window": 0, "reserve": 0, "hard": 0, "trigger": 0, "input_max": 0, "keep_recent": 0,
                "summary_reserve": 0, "fixed_cap": 0, "fixed": fixed}
    reserve_by_ratio = min(RESERVE_MAX_TOKENS, max(RESERVE_MIN_TOKENS, math.ceil(w * _policy_number("compaction.reserve_ratio", DEFAULT_RESERVE_RATIO))))
    reserve_tokens = int(_policy_number("compaction.reserve_tokens", DEFAULT_RESERVE_TOKENS))
    reserve = min(reserve_by_ratio, reserve_tokens)
    reserve = min(reserve, max(1, w // 4))  # 极小窗口兜底，保证 hard > 0
    hard = max(0, w - reserve)
    trigger_ratio = _policy_number("compaction.trigger_ratio", DEFAULT_TRIGGER_RATIO)
    headroom = math.floor(w * _policy_number("compaction.trigger_headroom_ratio", DEFAULT_TRIGGER_HEADROOM_RATIO))
    trigger = max(1, min(math.floor(w * trigger_ratio), hard - headroom))
    input_ratio = _policy_number("compaction.input_ratio", DEFAULT_INPUT_RATIO)
    input_max = max(1, min(math.floor(w * input_ratio), hard))
    summary_reserve = min(
        SUMMARY_RESERVE_MAX_TOKENS,
        max(SUMMARY_RESERVE_MIN_TOKENS, math.floor(w * _policy_number("compaction.summary_reserve_ratio", DEFAULT_SUMMARY_RESERVE_RATIO))),
    )
    summary_reserve = min(summary_reserve, max(1, trigger // 2))
    keep_ratio = _policy_number("compaction.keep_recent_ratio", DEFAULT_KEEP_RECENT_RATIO)
    keep_tokens = int(_policy_number("compaction.keep_recent_tokens", DEFAULT_KEEP_RECENT_TOKENS))
    keep_floor = max(KEEP_RECENT_FLOOR_TOKENS, math.floor(w * KEEP_RECENT_FLOOR_RATIO))
    keep_by_ratio = math.floor((w - reserve) * keep_ratio)
    keep_recent = min(max(keep_floor, keep_by_ratio), keep_tokens)
    keep_recent = max(KEEP_RECENT_FLOOR_TOKENS, keep_recent)
    room = trigger - fixed - summary_reserve
    floor = min(KEEP_RECENT_FLOOR_TOKENS, max(0, room))
    keep_recent = max(floor, min(keep_recent, room))
    fixed_cap = max(0, trigger - keep_recent - summary_reserve)
    return {"window": w, "reserve": reserve, "hard": hard, "trigger": trigger, "input_max": input_max,
            "keep_recent": keep_recent, "summary_reserve": summary_reserve, "fixed_cap": fixed_cap, "fixed": fixed}


def budget_for(cfg: "Config", model: str, learned_tokens: int | None = None) -> ContextBudget:
    window = model_profile.context_window(cfg, model, learned_tokens)
    limits = budget_limits(window)
    return ContextBudget(window=limits["window"], reserve=limits["reserve"], trigger=limits["trigger"], hard=limits["hard"],
                         input_max=limits["input_max"], keep_recent=limits["keep_recent"],
                         summary_reserve=limits["summary_reserve"], fixed_cap=limits["fixed_cap"])


def _meta(row: dict) -> dict:
    raw = row.get("meta")
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw or "{}") or {}
    except ValueError:
        return {}


def _context_reported_tokens(usage: dict) -> int:
    """一次模型请求实际占用的上下文 token：续写（cut_continue）把多次请求的累计计费用量记在
    prompt_tokens / completion_tokens，这里优先读单次请求的上下文占用字段，不再拿累计和当上下文。"""
    def _pair(p, c) -> int:
        # 只报输出量不能代表输入历史。单次用量残缺时也不能改用续写的累计账单。
        if not isinstance(p, (int, float)) or isinstance(p, bool) or p < 1:
            return 0
        return int(p) + (int(c) if isinstance(c, (int, float)) and not isinstance(c, bool) and c > 0 else 0)

    for pk, ck in (("context_prompt_tokens", "context_completion_tokens"),
                   ("single_prompt_tokens", "single_completion_tokens"),
                   ("last_prompt_tokens", "last_completion_tokens"),
                   ("request_prompt_tokens", "request_completion_tokens")):
        if pk in usage or ck in usage:
            return _pair(usage.get(pk), usage.get(ck))
    nested = usage.get("context")
    if isinstance(nested, dict) and ("prompt_tokens" in nested or "completion_tokens" in nested):
        return _pair(nested.get("prompt_tokens"), nested.get("completion_tokens"))
    scalar = usage.get("context_tokens")
    if isinstance(scalar, int) and not isinstance(scalar, bool) and scalar >= 0:
        return scalar
    return _pair(usage.get("prompt_tokens"), usage.get("completion_tokens"))


def _route_identities(cfg: "Config | None", model: str | None) -> set[str]:
    """当前配置模型标识对应的可接受身份集合：别名本身 + 服务它的 provider 的上游线缆模型名（wire model）。"""
    names = {str(model)} if model else set()
    if cfg is None or not model:
        return names
    try:
        providers = cfg.providers_for(model)
    except (AttributeError, TypeError, ValueError, KeyError):
        providers = ()
    for prov in providers:
        try:
            wire = prov.upstream_model(model)
        except (AttributeError, TypeError, ValueError, KeyError):
            wire = ""
        if wire:
            names.add(str(wire))
        upstream = getattr(prov, "upstream", None)
        if isinstance(upstream, dict) and upstream.get(model):
            names.add(str(upstream[model]))
    return names


def _model_variant(anchor: str, known: str) -> bool:
    """上游回报可能是已知模型的长名字（如 gpt-4o -> gpt-4o-2024-08-06 / provider/model 前缀），仍属同一条路线。"""
    if not anchor or not known:
        return False
    if anchor == known:
        return True
    if anchor.startswith(known + "-") or anchor.startswith(known + "@"):
        return True
    if "/" in anchor and anchor.rsplit("/", 1)[-1] == known:
        return True
    return False


def _anchor_model_matches(anchor: str | None, model: str | None, cfg: "Config | None") -> bool:
    """usage["model"]（通常来自上游回包名）与当前配置模型别名是否同一路：别名 / wire model / 上游长名字变体都算。
    读不到 cfg 时无法查别名映射，只对 src:<id> 这类用户来源别名接受非别名形态的上游名；明显不同模型仍拒绝沿用旧回报。"""
    if not anchor or not model:
        return True
    anchor_s, model_s = str(anchor), str(model)
    if anchor_s == model_s:
        return True
    known = _route_identities(cfg, model_s)
    if anchor_s in known:
        return True
    if any(_model_variant(anchor_s, name) for name in known):
        return True
    if cfg is None and model_s.startswith("src:") and not anchor_s.startswith("src:"):
        return True
    return False


def _fixed_cache(db) -> dict:
    cache = getattr(db, "_context_fixed_tokens", None)
    if not isinstance(cache, dict):
        cache = {}
        try:
            setattr(db, "_context_fixed_tokens", cache)
        except (AttributeError, TypeError):
            return {}
    return cache


def remember_fixed_tokens(db, session_id: str, tokens: int) -> None:
    """把最近一次拼好的固定开销（系统提示 + 工具定义）token 数记在库对象上，/status 的 session_context 直接复用。"""
    try:
        _fixed_cache(db)[session_id] = max(0, int(tokens))
    except (AttributeError, TypeError, ValueError):
        pass


def forget_fixed_tokens(db, session_id: str) -> None:
    _fixed_cache(db).pop(session_id, None)


def cached_fixed_tokens(db, session_id: str) -> int:
    cache = getattr(db, "_context_fixed_tokens", None)
    if not isinstance(cache, dict):
        return 0
    try:
        return max(0, int(cache.get(session_id, 0) or 0))
    except (TypeError, ValueError):
        return 0


def measure(rows: list[dict], *, system: str = "", tools: list | None = None, model: str | None = None,
            cfg: "Config | None" = None, fixed_tokens: int | None = None) -> ContextUsage:
    """rows：库行（按时间顺序）。最近一条带 meta.usage 的助手消息之后没有压缩、属于同一条模型路线时，用它的真实回报 + 之后行的估算；否则整段估算。
    cfg 用来把配置别名解析成上游 wire model（usage["model"] 常是上游回包名）；fixed_tokens 可传已知的固定开销缓存。"""
    fixed = max(0, int(fixed_tokens)) if fixed_tokens is not None else estimate_budget([{"role": "system", "content": system}] if system else [], tools)
    anchor_index, anchor_usage = None, None
    for index in range(len(rows) - 1, -1, -1):
        meta = _meta(rows[index])
        if meta.get("compaction"):
            break
        if rows[index].get("usage_before_compaction"):
            continue
        usage = meta.get("usage")
        if rows[index].get("role") == "assistant" and isinstance(usage, dict):
            reported = _context_reported_tokens(usage)
            if not reported:
                break
            if model and usage.get("model") and not _anchor_model_matches(usage.get("model"), model, cfg):
                break
            anchor_index, anchor_usage = index, usage
            break
    if anchor_index is None:
        # 空历史用于单独计量固定开销，不能再叠加一份空请求的结构开销。
        estimated = fixed + (estimate_rows_budget(rows) if rows else 0)
        return ContextUsage(tokens=estimated, usage_tokens=0, trailing_tokens=estimated, source="estimate")
    anchor_fixed = anchor_usage.get("fixed_tokens", anchor_usage.get("fixed"))
    if isinstance(anchor_fixed, (int, float)) and not isinstance(anchor_fixed, bool) and anchor_fixed >= 0:
        fixed_growth = max(0, fixed - int(anchor_fixed))
    else:
        fixed_growth = 0
    trailing = estimate_rows_budget(rows[anchor_index + 1:])
    return ContextUsage(tokens=reported + trailing + fixed_growth, usage_tokens=reported, trailing_tokens=trailing + fixed_growth, source="usage")


def session_context(cfg: "Config", db, session_id: str, llm=None) -> dict:
    """会话状态（/status、§10.3）里的上下文计量、主聊天模型的生效窗口、计量来源与已缓存的固定开销（系统提示 + 工具定义）。
    模型取 cfg.model_for("chat")；llm 有 learned_ctx 就把学到的上限算进窗口。
    历史按 session_seq 排序（T1 schema 已带该列时）；没有缓存过固定开销的新会话才退回只算历史的近似值。"""
    model = cfg.model_for("chat")
    order = "created_at, rowid"
    if callable(getattr(db, "one", None)):
        try:
            cols = {str(r.get("name")) for r in db.all("PRAGMA table_info(messages)")}
            if "session_seq" in cols:
                order = "session_seq, rowid"
        except (sqlite3.DatabaseError, AttributeError, TypeError, ValueError, KeyError):
            order = "created_at, rowid"
    # 和 Compactor.measure 同一时间边界。摘要排在保留消息之前，正文仍参与估算，旧用量不能再作锚点。
    rows = db.all(
        "SELECT *, created_at < (SELECT MAX(created_at) FROM compactions WHERE session_id=?1) AS usage_before_compaction "
        f"FROM messages WHERE session_id=?1 AND compacted=0 ORDER BY {order}", (session_id,))
    fixed = cached_fixed_tokens(db, session_id)
    usage = measure(rows, model=model, cfg=cfg, fixed_tokens=fixed)
    learned_lookup = getattr(llm, "learned_ctx", None)
    learned_tokens = learned_lookup(model) if callable(learned_lookup) else None
    return {"context_tokens": usage.tokens, "context_window": model_profile.context_window(cfg, model, learned_tokens),
            "context_source": usage.source, "context_fixed_tokens": fixed}
