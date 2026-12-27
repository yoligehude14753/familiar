# 上下文块装配器（W1-F / W2-T5）：把系统提示与本轮上下文按命名块归类、计量、打指纹，并保证
# 静态 / 易变内容隔离：系统提示只放 static / config 块，时间、运行态、记忆、手头工作等每轮变的部分
# 一律放在本轮上下文的 turn / session 块里（文档见 docs/design/prompt-prefix.md）。
#
# 用法：
#   ctx = ContextAssembler().assemble(TurnContext(layout="user_chat", origin="chat", lang="zh", vars=kw,
#                                                  system_vars=sys_kw, directives=td, sections={...}))
#   ctx.system_blocks / ctx.turn_blocks / ctx.manifest / ctx.system_text / ctx.turn_text
#
# 只读、纯函数：不写库、不改 KV、不发事件；peek / preview 与正式拼装走同一条路。
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Mapping

from .. import prompts
from ..model.tokens import _text_budget_stats, _text_budget_tokens, estimate_text_budget

Placement = Literal["system", "session", "turn", "tool"]
CacheClass = Literal["static", "config", "session", "turn"]


def _always_enabled(_ctx: "TurnContext") -> bool:
    return True


@dataclass(frozen=True)
class BlockSpec:
    """一个命名块怎么拼、放在哪、缓存级别和上限。source 是来源说明，或自定义装配时的 Callable / 文本。"""

    name: str
    placement: Placement
    cache_class: CacheClass
    source: Any
    max_chars: int | None = None
    max_tokens: int | None = None
    persist: bool = False
    enabled: Callable[["TurnContext"], bool] = _always_enabled
    owner_module: str | None = None  # default-ok: None = 不是某个模块独占的块（元信息，不参与权限判定）
    pure: bool = True


@dataclass(frozen=True)
class RenderedBlock:
    name: str
    scope: str
    source: str
    content: str
    chars: int
    tokens: int
    sha256: str
    included: bool
    skip_reason: str | None
    truncated: bool
    cache_class: str


@dataclass(frozen=True)
class AssembledContext:
    system_blocks: tuple[RenderedBlock, ...]
    turn_blocks: tuple[RenderedBlock, ...]
    session_blocks: tuple[RenderedBlock, ...]
    tools: list[dict]
    manifest: dict
    system_text: str = ""
    turn_text: str = ""  # default-ok: 空 = 未渲染过本轮上下文（使用点按空串处理）

    def render(self) -> tuple[str, str]:
        """(系统提示, 本轮上下文)：正式拼装时是 PromptBuilder 的完整文本，自定义装配时是命名块按序拼起来。"""
        return self.system_text, self.turn_text


@dataclass(frozen=True)
class TurnContext:
    """装配一轮上下文需要的事实；vars 是拼提示词用的变量表（与 PromptBuilder 的 kw 同形）。"""

    layout: str = "user_chat"
    origin: str = "chat"  # default-ok: chat = 普通对话回合的默认来源（仅用于分流，不是权限判定）
    lang: str = "zh"
    vars: Mapping[str, Any] = field(default_factory=dict)
    system_vars: Mapping[str, Any] | None = None
    skip: frozenset[str] = frozenset()
    directives: str = ""
    tools: tuple[dict, ...] | list[dict] = field(default_factory=tuple)
    sections: Mapping[str, str] = field(default_factory=dict)
    system_text: str = ""
    turn_text: str = ""  # default-ok: 空 = 未渲染过本轮上下文（使用点按空串处理）
    extra: Mapping[str, Any] = field(default_factory=dict)
    plan: Mapping[str, Any] | None = None  # window_budget_plan()（小窗口裁剪）：None = 不裁剪，保持旧输出逐字节一致


# 命名块注册表（唯一一份）：
# - 系统提示：core-identity / core-rules / time-policy / capability-manifest / skill-catalog / standing-context / system-extras
# - 本轮上下文：time-context / memory-context / runtime-context / work-context / session-context / supervisor-snapshot / turn-directives
BLOCK_SPECS: tuple[BlockSpec, ...] = (
    BlockSpec("core-identity", "system", "config",
              ("user_chat/who_you_are", "user_chat/who_you_work_for", "*/who_you_are", "*/persona_files")),
    BlockSpec("core-rules", "system", "static", "prompts.LAYOUTS minus identity / time-policy / skill / standing"),
    BlockSpec("time-policy", "system", "static", ("shared/date_time", "shared/date_time_detached")),
    BlockSpec("capability-manifest", "system", "config", "capabilities.render_layout"),
    BlockSpec("skill-catalog", "system", "session", "shared/skills_connectors"),
    BlockSpec("standing-context", "system", "session",
              ("shared/local_device", "shared/runtime_files", "user_chat/alignment_pointer")),
    BlockSpec("system-extras", "system", "config", "declared post-hoc system blocks"),
    BlockSpec("time-context", "turn", "turn", ("context/now", "context/time_context"), persist=True),
    BlockSpec("memory-context", "turn", "turn", "context/memory_hits", persist=True),
    BlockSpec("runtime-context", "turn", "turn", "venue.render", persist=True),
    BlockSpec("work-context", "turn", "turn",
              ("context/new_events", "context/todo", "context/brief", "context/goals", "context/goal_thread",
               "user_chat/goal_leads", "context/tracking", "context/proactivity", "context/open_items",
               "runtime/tasks_in_flight", "runtime/approvals_pending"), persist=True),
    BlockSpec("session-context", "session", "session", "context/extra", persist=True),
    BlockSpec("supervisor-snapshot", "turn", "turn", "runtime/supervisor_snapshot", persist=True),
    BlockSpec("turn-directives", "turn", "turn", "turn_directives", persist=True),
)
SPECS = {spec.name: spec for spec in BLOCK_SPECS}

_IDENTITY = frozenset({"user_chat/who_you_are", "user_chat/who_you_work_for"})
_TIME_POLICY = frozenset({"shared/date_time", "shared/date_time_detached"})
_SKILL = frozenset({"shared/skills_connectors"})
_STANDING = frozenset({"shared/local_device", "shared/runtime_files", "user_chat/alignment_pointer"})
_TIME_CONTEXT = frozenset({"context/now", "context/time_context"})
_MEMORY_CONTEXT = frozenset({"context/memory_hits"})
_SESSION_CONTEXT = frozenset({"context/extra"})
_WORK_CONTEXT = frozenset({
    "context/new_events", "context/todo", "context/brief", "context/goals", "context/goal_thread",
    "user_chat/goal_leads", "context/tracking", "context/proactivity", "context/open_items",
    "runtime/tasks_in_flight", "runtime/approvals_pending",
})
_SUPERVISOR = frozenset({"runtime/supervisor_snapshot"})


def _system_group(name: str) -> str:
    if name in _IDENTITY or name.endswith("/who_you_are") or name.endswith("/persona_files"):
        return "core-identity"
    if name in _TIME_POLICY:
        return "time-policy"
    if name in _SKILL:
        return "skill-catalog"
    if name in _STANDING:
        return "standing-context"
    return "core-rules"


def _turn_group(name: str) -> str:
    if name in _TIME_CONTEXT:
        return "time-context"
    if name in _MEMORY_CONTEXT:
        return "memory-context"
    if name in _SESSION_CONTEXT:
        return "session-context"
    if name in _SUPERVISOR:
        return "supervisor-snapshot"
    if name in _WORK_CONTEXT:
        return "work-context"
    return "work-context"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_manifest_sha256(manifest: Mapping[str, Any]) -> str:
    """manifest 的稳定哈希（与 event payload / messages.meta.context_manifest 同一口径）。"""
    return _sha(json.dumps(dict(manifest), ensure_ascii=False, sort_keys=True, separators=(",", ":")))


TRUNC_MARKER = "\n...（按当前模型窗口截断）"


def _clip(text: str, limit: int | None) -> tuple[str, bool]:
    if limit is None or len(text) <= limit:
        return text, False
    return text[: max(0, int(limit))], True


def _fit_prefix_tokens(text: str, limit: int) -> str:
    """最长前缀，使 estimate_text_budget(prefix) <= limit（严格不超）。"""
    if limit is None or limit <= 0 or not text:
        return ""
    if estimate_text_budget(text) <= limit:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if estimate_text_budget(text[:mid]) <= limit:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo]


_TRUNC_MARKER_NC, _TRUNC_MARKER_C = _text_budget_stats(TRUNC_MARKER)
_TRUNC_MARKER_TOKENS = _text_budget_tokens(_TRUNC_MARKER_NC, _TRUNC_MARKER_C)


class _LineBudgetIndex:
    """单次 O(N) 预建行级 token 统计前缀，使 _clip_tokens 的行级二分每步 O(1) 且无需反复拼接整段文本。"""

    __slots__ = ("text", "total_tokens", "lines", "prefix_nc", "prefix_c", "rstripped_nc", "rstripped_c", "last_non_ws")

    def __init__(self, text: str) -> None:
        self.text = text
        lines = text.splitlines(keepends=True)
        n = len(lines)
        prefix_nc = [0] * (n + 1)
        prefix_c = [0] * (n + 1)
        rstripped_nc = [0] * n
        rstripped_c = [0] * n
        last_non_ws = [-1] * (n + 1)
        p_nc = 0
        p_c = 0
        last = -1
        for i, line in enumerate(lines):
            nc, c = _text_budget_stats(line)
            p_nc += nc
            p_c += c
            prefix_nc[i + 1] = p_nc
            prefix_c[i + 1] = p_c
            stripped = line.rstrip()
            if stripped:
                s_nc, s_c = _text_budget_stats(stripped)
                rstripped_nc[i] = s_nc
                rstripped_c[i] = s_c
                last = i
            last_non_ws[i + 1] = last
        self.total_tokens = _text_budget_tokens(p_nc, p_c)
        self.lines = lines
        self.prefix_nc = prefix_nc
        self.prefix_c = prefix_c
        self.rstripped_nc = rstripped_nc
        self.rstripped_c = rstripped_c
        self.last_non_ws = last_non_ws

    def prefix_rstripped_stats(self, k: int) -> tuple[int, int]:
        j = self.last_non_ws[k]
        if j < 0:
            return 0, 0
        return self.prefix_nc[j] + self.rstripped_nc[j], self.prefix_c[j] + self.rstripped_c[j]


def _clip_tokens(text: str, limit: int | None, *, index: _LineBudgetIndex | None = None) -> tuple[str, bool]:
    """按 token 预算严格裁剪（小窗口用）：保留完整行；截断标记也计入预算，首行本身超限时在行内裁。"""
    if not text or limit is None:
        return text, False
    if limit <= 0:
        return "", True
    total_tokens = index.total_tokens if index is not None else estimate_text_budget(text)
    if total_tokens <= limit:
        return text, False
    if limit <= _TRUNC_MARKER_TOKENS:
        return _fit_prefix_tokens(text, limit).rstrip(), True
    idx = index if index is not None else _LineBudgetIndex(text)
    lines = idx.lines
    lo_lines, hi_lines = 0, len(lines)
    while lo_lines < hi_lines:
        mid = (lo_lines + hi_lines + 1) // 2
        b_nc, b_c = idx.prefix_rstripped_stats(mid)
        if _text_budget_tokens(b_nc + _TRUNC_MARKER_NC, b_c + _TRUNC_MARKER_C) <= limit:
            lo_lines = mid
        else:
            hi_lines = mid - 1
    kept = lines[:lo_lines]
    if 0 < lo_lines < len(lines):
        # 保留完整行之后还有余量：在下一行（可能是一整段没有换行的长文本）里按剩余预算裁一段，别整段丢。
        line = lines[lo_lines]
        base_nc, base_c = idx.prefix_rstripped_stats(lo_lines)
        lo, hi = 0, len(line)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            p_nc, p_c = _text_budget_stats(line[:mid].rstrip())
            if _text_budget_tokens(base_nc + p_nc + _TRUNC_MARKER_NC, base_c + p_c + _TRUNC_MARKER_C) <= limit:
                lo = mid
            else:
                hi = mid - 1
        if lo > 0:
            kept.append(line[:lo].rstrip())
    out = "".join(kept).rstrip()
    if out:
        return out + TRUNC_MARKER, True
    # 第一行自己就超预算：在行内裁，并给截断标记留位置。
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        p_nc, p_c = _text_budget_stats(text[:mid].rstrip())
        if _text_budget_tokens(p_nc + _TRUNC_MARKER_NC, p_c + _TRUNC_MARKER_C) <= limit:
            lo = mid
        else:
            hi = mid - 1
    out = text[:lo].rstrip()
    if out:
        return out + TRUNC_MARKER, True
    return _fit_prefix_tokens(text, limit).rstrip(), True


def clip_text_to_tokens(text: str, limit: int | None) -> tuple[str, bool]:
    """按 token 预算裁剪文本（保留完整行）；context_assembler 与 turn_prompt 共用。"""
    return _clip_tokens(text, limit)


def window_budget_plan(window: int) -> dict[str, int]:
    """小窗口（<= 48K）的固定开销预算（比例公式，对齐 num_audit1_context_budget.md / DSH 0.8 / 0.16 / 8% 摘要预留）：
    reserve = 12.5% 窗口（1024..65536），trigger = 0.8W 且留 2%，keep_recent = 0.16*(W-reserve)，S_summary = 8%W；
    fixed_cap = trigger - keep_recent - summary；系统提示 50%，工具 schema 其余。窗口够大时调用方不启用。"""
    w = max(4096, int(window))
    reserve = min(65536, max(1024, (w * 125 + 999) // 1000))
    hard = w - reserve
    trigger = min(int(w * 0.80), hard - int(w * 0.02))
    keep = max(256, int((w - reserve) * 0.16))
    summary = min(65536, max(1024, int(w * 0.08)))
    fixed_cap = max(0, trigger - keep - summary)
    system_budget = int(fixed_cap * 0.55)
    tools_budget = max(1024, fixed_cap - system_budget)
    # 本轮上下文的独立预算：不超过窗口的 10%，且不能挤占固定开销 + 响应/压缩预留后的剩余空间。
    turn_budget = max(128, min(int(w * 0.10), max(128, hard - system_budget - tools_budget)))
    return {"window": w, "reserve": reserve, "hard": hard, "trigger": trigger,
            "keep_recent": keep, "summary_reserve": summary, "fixed_cap": fixed_cap,
            "system_budget": system_budget, "tools_budget": tools_budget, "turn_budget": turn_budget}


def turn_block_budgets(plan: Mapping[str, Any] | None) -> dict[str, int]:
    """小窗口时每个本轮上下文命名块的 token 上限（总预算由 ContextAssembler 再统一收紧）。"""
    total = int((plan or {}).get("turn_budget") or 0)
    if total <= 0:
        return {}
    return {
        "time-context": max(64, int(total * 0.10)),
        "memory-context": max(128, int(total * 0.35)),
        "runtime-context": max(96, int(total * 0.15)),
        "work-context": max(128, int(total * 0.35)),
        "session-context": max(64, int(total * 0.10)),
        "supervisor-snapshot": max(96, int(total * 0.15)),
        "turn-directives": max(96, int(total * 0.15)),
    }


def _est(text: str | None) -> int:
    return estimate_text_budget(text or "")


@dataclass
class _Part:
    group: str
    text: str
    pre: str = "\n\n"
    orig_tokens: int = 0
    truncated: bool = False


def _join_parts(parts: list[_Part]) -> str:
    out: list[str] = []
    for part in parts:
        if not part.text:
            continue
        if out:
            out.append(part.pre or "\n\n")
        out.append(part.text)
    return "".join(out)


def _tag_turn(text: str) -> str:
    if text and "<turn-context>" not in text:
        first, sep, rest = text.partition("\n")
        if first.strip() == "# 本轮上下文" and sep:
            return f"{first}\n<turn-context>\n{rest}\n</turn-context>"
        return f"<turn-context>\n{text}\n</turn-context>"
    return text


def _build_turn_text(parts: list[_Part]) -> str:
    body = _join_parts(parts)
    if not body:
        return ""
    head = prompts.load("blocks/context/head").strip()
    return _tag_turn(f"{head}\n\n{body}" if head else body)


def _clip_scaled_parts(parts: list[_Part], budget: int) -> list[_Part]:
    """按统一比例把多个 part 缩到 budget 内：每块只扫一次行级索引，并按 (part_idx, cap) 缓存，整数收敛即停。"""
    origs = [p.orig_tokens or _est(p.text) for p in parts]
    indices: list[_LineBudgetIndex | None] = [None] * len(parts)
    cache: dict[tuple[int, int], tuple[str, bool]] = {}

    def render(scale: float) -> list[_Part]:
        new: list[_Part] = []
        for idx, (p, orig) in enumerate(zip(parts, origs)):
            cap = max(0, int(orig * scale))
            if cap <= 0:
                txt, cut = "", bool(p.text)
            elif cap < orig:
                key = (idx, cap)
                cached = cache.get(key)
                if cached is None:
                    line_idx = indices[idx]
                    if line_idx is None:
                        line_idx = _LineBudgetIndex(p.text)
                        indices[idx] = line_idx
                    cached = _clip_tokens(p.text, cap, index=line_idx)
                    cache[key] = cached
                txt, cut = cached
            else:
                txt, cut = p.text, False
            new.append(_Part(p.group, txt, p.pre, orig, p.truncated or cut))
        return new

    lo, hi = 0.0, 1.0
    best = render(0.0)
    for _ in range(24):
        if all(int(o * hi) == int(o * lo) for o in origs):
            break
        mid = (lo + hi) / 2
        cand = render(mid)
        if _est(_join_parts(cand)) <= budget:
            best, lo = cand, mid
        else:
            hi = mid
    return best


def _clip_flat_parts(parts: list[_Part], budget: int) -> list[_Part]:
    """把所有 part 按 token 比例一起缩到总预算内（system 提示用）。"""
    if budget <= 0:
        return [_Part(p.group, "", p.pre, p.orig_tokens, bool(p.text)) for p in parts]
    if _est(_join_parts(parts)) <= budget:
        return parts
    return _clip_scaled_parts(parts, budget)


def _clip_group_parts(parts: list[_Part], cap: int | None) -> tuple[list[_Part], bool]:
    if cap is None:
        return parts, False
    if cap <= 0:
        return [_Part(p.group, "", p.pre, p.orig_tokens, bool(p.text)) for p in parts], True
    if _est(_join_parts(parts)) <= cap:
        return parts, False
    if len(parts) == 1:
        p = parts[0]
        orig = p.orig_tokens or _est(p.text)
        txt, cut = _clip_tokens(p.text, cap)
        return [_Part(p.group, txt, p.pre, orig, p.truncated or cut)], True
    return _clip_scaled_parts(parts, cap), True


def _clip_turn_parts(parts: list[_Part], caps: Mapping[str, int],
                     total_budget: int) -> tuple[list[_Part], str, bool]:
    """先把每个命名块裁到自身上限，再把整段本轮上下文裁到总预算；块内容 / manifest 与最终文本同源。"""
    if not parts:
        return parts, "", False
    grouped: dict[str, list[tuple[int, _Part]]] = {}
    for idx, p in enumerate(parts):
        grouped.setdefault(p.group, []).append((idx, p))

    def render(scale: float) -> tuple[list[_Part], str, bool]:
        out: list[_Part] = []
        clipped: list[_Part | None] = [None] * len(parts)
        cut_any = False
        for group, items in grouped.items():
            base = caps.get(group)
            cap = max(0, int(base * scale)) if base is not None else max(0, int(total_budget * 0.15 * scale))
            newp, cut = _clip_group_parts([p for _, p in items], cap)
            cut_any = cut_any or cut
            for (idx, _), np in zip(items, newp):
                clipped[idx] = np
        out = [p for p in clipped if p is not None]
        return out, _build_turn_text(out), cut_any

    out, text, cut = render(1.0)
    if total_budget <= 0 or _est(text) <= total_budget:
        return out, text, cut
    lo, hi = 0.0, 1.0
    best_out, best_text = render(0.0)[:2]
    for _ in range(20):
        mid = (lo + hi) / 2
        cand_out, cand_text, _ = render(mid)
        if _est(cand_text) <= total_budget:
            best_out, best_text, lo = cand_out, cand_text, mid
        else:
            hi = mid
    if _est(best_text) > total_budget:
        best_text, _ = _clip_tokens(best_text, total_budget)
    return best_out, best_text, True


def _system_parts(rendered_system: list[tuple[str, str]], sections: Mapping[str, str],
                  manifest_text: str, system_text: str) -> list[_Part]:
    """系统提示拆成带分组标记的 part 列表；shared/tools 里的 manifest 单独拆出（与分组口径一致）。"""
    parts: list[_Part] = []
    manifest_added = False
    for name, text in rendered_system:
        if name == "shared/tools" and manifest_text and text.endswith(manifest_text):
            body = text[: -len(manifest_text)].rstrip()
            if body:
                parts.append(_Part("core-rules", body, "\n\n" if parts else "", _est(body)))
            sep = text[len(body): -len(manifest_text)] if body else ""
            parts.append(_Part("capability-manifest", manifest_text, sep if parts else "", _est(manifest_text)))
            manifest_added = True
            continue
        parts.append(_Part(_system_group(name), text, "\n\n" if parts else "", _est(text)))
    if manifest_text and not manifest_added and manifest_text in (system_text or ""):
        parts.append(_Part("capability-manifest", manifest_text, "\n\n" if parts else "", _est(manifest_text)))
    extras = (sections.get("system-extras") or "").strip()
    if extras:
        parts.append(_Part("system-extras", extras, "\n\n" if parts else "", _est(extras)))
    return parts


def _turn_parts(rendered_turn: list[tuple[str, str]], sections: Mapping[str, str],
                directives: str) -> list[_Part]:
    """本轮上下文拆成带分组标记的 part 列表（保持 prompts.context 的源块顺序）。"""
    parts: list[_Part] = []
    for name, text in rendered_turn:
        parts.append(_Part(_turn_group(name), text, "\n\n" if parts else "", _est(text)))
    for extra_name in ("runtime-context", "supervisor-snapshot"):
        raw = sections.get(extra_name)
        if raw is None:
            continue
        sec = str(raw).strip()
        if not sec:
            continue
        idxs = [i for i, p in enumerate(parts) if p.group == extra_name]
        if idxs:
            first = idxs[0]
            pre = parts[first].pre if first else ""
            kept = [p for i, p in enumerate(parts) if i not in idxs]
            kept.insert(min(first, len(kept)), _Part(extra_name, sec, pre, _est(sec)))
            if kept:
                kept[0].pre = ""
            parts = kept
        else:
            parts.append(_Part(extra_name, sec, "\n\n" if parts else "", _est(sec)))
    if directives and not any(p.group == "turn-directives" for p in parts):
        text = str(directives).strip()
        if text:
            parts.append(_Part("turn-directives", text, "\n\n" if parts else "", _est(text)))
    return parts


class ContextAssembler:
    """按 BlockSpec 把一轮的命名块渲染出来，产出带尺寸 / token 估算 / 哈希的 RenderedBlock 与 manifest。"""

    def __init__(self, specs: tuple[BlockSpec, ...] | None = None) -> None:
        self.specs = tuple(specs) if specs is not None else BLOCK_SPECS
        self._custom = tuple(s.name for s in self.specs) != tuple(s.name for s in BLOCK_SPECS)

    def assemble(self, turn_ctx: TurnContext | Mapping[str, Any], *, preview: bool = False) -> AssembledContext:
        ctx = turn_ctx if isinstance(turn_ctx, TurnContext) else TurnContext(**dict(turn_ctx))
        layout, skip = ctx.layout, set(ctx.skip or ())
        sys_vars = dict(ctx.system_vars if ctx.system_vars is not None else ctx.vars)
        ctx_vars = dict(ctx.vars)
        sections = dict(ctx.sections or {})
        groups: dict[str, list[str]] = {}
        plan = dict(ctx.plan) if isinstance(ctx.plan, Mapping) else {}
        sys_budget = int(plan.get("system_budget") or 0) if plan else 0
        turn_budget = int(plan.get("turn_budget") or 0) if plan else 0
        turn_caps = turn_block_budgets(plan) if plan else {}
        clipped_any = False
        group_truncated: dict[str, bool] = {}
        system_text = ctx.system_text
        turn_text = ctx.turn_text
        system_built = bool(system_text)
        turn_built = bool(turn_text)

        try:
            rendered_system = prompts.rendered(layout, sys_vars, skip, context=False)
        except KeyError:
            rendered_system = []
        try:
            rendered_turn = prompts.rendered(layout, ctx_vars, skip, context=True)
        except KeyError:
            rendered_turn = []

        manifest_text = (sections.get("capability-manifest") or sys_vars.get("capability_manifest") or "").strip()
        system_from_parts = False
        if plan and sys_budget:
            sys_parts = _system_parts(rendered_system, sections, manifest_text, system_text)
            cand_sys = system_text or _join_parts(sys_parts)
            if _est(cand_sys) > sys_budget:
                sys_parts = _clip_flat_parts(sys_parts, sys_budget)
                system_text = _join_parts(sys_parts)
                system_built = True
                system_from_parts = True
                clipped_any = True
                for part in sys_parts:
                    if part.truncated:
                        group_truncated[part.group] = True
                    if part.text:
                        groups.setdefault(part.group, []).append(part.text)
        if not system_from_parts:
            for name, text in rendered_system:
                if name == "shared/tools" and manifest_text and text.endswith(manifest_text):
                    body = text[: -len(manifest_text)].rstrip()
                    if body:
                        groups.setdefault("core-rules", []).append(body)
                    continue
                groups.setdefault(_system_group(name), []).append(text)
            if manifest_text:
                groups.setdefault("capability-manifest", []).append(manifest_text)
            if sections.get("system-extras"):
                groups.setdefault("system-extras", []).append(str(sections["system-extras"]).strip())

        turn_from_parts = False
        if plan and turn_budget:
            tparts = _turn_parts(rendered_turn, sections, ctx.directives)
            built_turn = _build_turn_text(tparts)
            by_group: dict[str, list[_Part]] = {}
            for part in tparts:
                by_group.setdefault(part.group, []).append(part)
            over_group = any(
                turn_caps.get(g) is not None and _est(_join_parts(ps)) > int(turn_caps[g])
                for g, ps in by_group.items()
            )
            if over_group or _est(built_turn) > turn_budget:
                clipped_tparts, clipped_text, _cut = _clip_turn_parts(tparts, turn_caps, turn_budget)
                turn_text = clipped_text
                turn_built = True
                turn_from_parts = True
                clipped_any = True
                for part in clipped_tparts:
                    if part.truncated:
                        group_truncated[part.group] = True
                    if part.text:
                        groups.setdefault(part.group, []).append(part.text)
        if not turn_from_parts:
            for name, text in rendered_turn:
                groups.setdefault(_turn_group(name), []).append(text)
            for extra_name in ("runtime-context", "supervisor-snapshot"):
                if sections.get(extra_name):
                    if extra_name in groups:
                        groups[extra_name] = [str(sections[extra_name]).strip()]
                    else:
                        groups.setdefault(extra_name, []).append(str(sections[extra_name]).strip())
            if ctx.directives and not groups.get("turn-directives"):
                groups.setdefault("turn-directives", []).append(str(ctx.directives).strip())

        system_blocks: list[RenderedBlock] = []
        turn_blocks: list[RenderedBlock] = []
        session_blocks: list[RenderedBlock] = []
        for spec in self.specs:
            unpreviewable = False
            if spec.name in sections and spec.placement != "system":
                text = str(sections[spec.name])
            elif spec.name in sections and spec.name not in groups:
                text = str(sections[spec.name])
            else:
                text = "\n\n".join(part for part in groups.get(spec.name, []) if part)
            if not text and callable(spec.source) and spec.name not in groups:
                if preview and not spec.pure:
                    unpreviewable = True
                else:
                    try:
                        text = str(spec.source(ctx) or "")
                    except TypeError:
                        text = ""
            elif not text and spec.name not in groups and self._custom and isinstance(spec.source, str):
                text = spec.source
            text = text.strip()
            if callable(spec.enabled):
                if preview and not spec.pure:
                    allow = True
                    unpreviewable = True
                else:
                    allow = bool(spec.enabled(ctx))
            else:
                allow = bool(spec.enabled)
            truncated = False
            if not allow:
                included, skip_reason = False, "disabled"
                content = ""
            elif unpreviewable:
                included, skip_reason = False, "unpreviewable"
                content = ""
            elif not text:
                included, skip_reason = False, "empty"
                content = ""
            else:
                truncated = bool(group_truncated.get(spec.name, False))
                spec_max_tokens = spec.max_tokens
                if turn_caps and spec.placement in ("turn", "session") and spec.name in turn_caps:
                    cap = int(turn_caps[spec.name])
                    spec_max_tokens = cap if spec_max_tokens is None else min(spec_max_tokens, cap)
                if spec_max_tokens is not None and spec.max_chars is not None:
                    content, cut_tokens = _clip_tokens(text, spec_max_tokens)
                    content, cut_chars = _clip(content, spec.max_chars)
                    truncated = truncated or cut_tokens or cut_chars
                elif spec_max_tokens is not None:
                    content, cut_tokens = _clip_tokens(text, spec_max_tokens)
                    truncated = truncated or cut_tokens
                else:
                    content, cut_chars = _clip(text, spec.max_chars)
                    truncated = truncated or cut_chars
                included, skip_reason = True, None
            block = RenderedBlock(
                name=spec.name,
                scope=spec.placement,
                source=spec.source if isinstance(spec.source, str) else spec.name,
                content=content,
                chars=len(content),
                tokens=estimate_text_budget(content),
                sha256=_sha(content),
                included=included,
                skip_reason=skip_reason,
                truncated=truncated,
                cache_class=spec.cache_class,
            )
            if spec.placement == "system":
                system_blocks.append(block)
            elif spec.placement == "session":
                session_blocks.append(block)
            elif spec.placement == "turn":
                turn_blocks.append(block)

        # 最终文本：正式拼装沿用 PromptBuilder 算好的完整文本（逐字与旧行为一致）；裁剪过的用刚拼好的同源文本；
        # 自定义 / 无文本时按块序拼。
        if not system_text and not system_built:
            if self._custom:
                system_text = "\n\n".join(b.content for b in system_blocks if b.included)
            else:
                try:
                    system_text = prompts.assemble(layout, sys_vars, skip=skip or None)
                except KeyError:
                    system_text = "\n\n".join(b.content for b in system_blocks if b.included)
        if not turn_text and not turn_built:
            if self._custom or ctx.directives:
                joined = "\n\n".join(b.content for b in (*session_blocks, *turn_blocks) if b.included)
                turn_text = joined
            else:
                try:
                    turn_text = prompts.context(layout, ctx_vars, skip=skip or None, directives=ctx.directives)
                except KeyError:
                    turn_text = "\n\n".join(b.content for b in (*session_blocks, *turn_blocks) if b.included)
        if turn_text and "<turn-context>" not in turn_text:
            first, sep, rest = turn_text.partition("\n")
            if first.strip() == "# 本轮上下文" and sep:
                turn_text = f"{first}\n<turn-context>\n{rest}\n</turn-context>"
            else:
                turn_text = f"<turn-context>\n{turn_text}\n</turn-context>"

        tools = [t for t in (ctx.tools or ()) if isinstance(t, dict)]
        spec_by_name = {spec.name: spec for spec in self.specs}
        manifest = {
            "schema": "context-assembler/v1",
            "layout": layout,
            "origin": ctx.origin,
            "lang": ctx.lang,
            "blocks": [
                {"name": b.name, "scope": b.scope, "source": b.source, "included": b.included,
                 "skip_reason": b.skip_reason, "chars": b.chars, "tokens": b.tokens, "sha256": b.sha256,
                 "truncated": b.truncated, "persist": bool(spec_by_name[b.name].persist) if b.name in spec_by_name else False,
                 "cache_class": b.cache_class}
                for b in (*system_blocks, *session_blocks, *turn_blocks)
            ],
            "system_prefix_sha256": _sha(system_text),
            "tools_sha256": _sha(json.dumps(tools, ensure_ascii=False, sort_keys=True, separators=(",", ":"))),
            "turn_context_sha256": _sha(turn_text),
        }
        if clipped_any:
            manifest["compacted"] = True
            manifest["window"] = plan.get("window")
        return AssembledContext(tuple(system_blocks), tuple(turn_blocks), tuple(session_blocks), tools, manifest,
                                system_text, turn_text)

    def preview(self, turn_ctx: TurnContext | Mapping[str, Any]) -> AssembledContext:
        """只读预览：与 assemble 同一份实现，不产生任何副作用。"""
        return self.assemble(turn_ctx, preview=True)

    peek = preview


def named_block_names() -> tuple[str, ...]:
    return tuple(spec.name for spec in BLOCK_SPECS)


__all__ = ["AssembledContext", "BLOCK_SPECS", "BlockSpec", "ContextAssembler", "RenderedBlock", "SPECS", "TurnContext",
           "canonical_manifest_sha256", "clip_text_to_tokens", "named_block_names", "turn_block_budgets",
           "window_budget_plan"]
