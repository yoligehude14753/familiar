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
from ..model import context_budget
from ..model.tokens import _text_budget_stats, _text_budget_tokens, estimate_text_budget

Placement = Literal["system", "session", "turn", "tool"]
CacheClass = Literal["static", "config", "session", "turn"]


def _always_enabled(_ctx: "TurnContext") -> bool:
    return True


@dataclass(frozen=True)
class BlockSpec:
    """一个命名块怎么拼、放在哪、缓存级别、优先级和上限。source 是来源说明，或自定义装配时的 Callable / 文本。
    优先级：0=P0 必须完整（身份 / 底线 / 权限 / 用户输入）；1=P1 必须可执行（工具协议 / 能力清单 / 本轮指令）；
    2=P2 按相关性裁剪（记忆 / 运行态 / 快照 / 手头工作）；3=P3 可延迟（技能目录 / 常驻文件 / 附加说明）。"""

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
    priority: int = 2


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

    def refresh(self, *, tools: list[dict] | None = None, system_text: str | None = None,
                turn_text: str | None = None) -> "AssembledContext":  # default-ok: None = 沿用当前已渲染文本（按最终文本重算 manifest 时显式传）
        """按最终真正发出的文本 / 工具集重新派生 manifest（manifest 100% 由最终有序块与最终 tools 派生）。"""
        tool_list = [t for t in (self.tools if tools is None else tools) if isinstance(t, dict)]
        sys_text = self.system_text if system_text is None else system_text
        turn_text = self.turn_text if turn_text is None else turn_text
        old = self.manifest or {}
        manifest = manifest_for_blocks(
            layout=old.get("layout", ""), origin=old.get("origin", "chat"), lang=old.get("lang", "zh"),
            system_blocks=self.system_blocks, turn_blocks=self.turn_blocks, session_blocks=self.session_blocks,
            tools=tool_list, system_text=sys_text, turn_text=turn_text,
            specs=BLOCK_SPECS, compacted=bool(old.get("compacted")), window=old.get("window"),
        )
        return AssembledContext(self.system_blocks, self.turn_blocks, self.session_blocks, tool_list, manifest,
                                sys_text, turn_text)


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
    system_extras: str = ""  # 本轮附加系统说明（extra_system）：统一走 system-extras 块，不再从 sections 第二通道覆写
    tools: tuple[dict, ...] | list[dict] = field(default_factory=tuple)
    sections: Mapping[str, str] = field(default_factory=dict)
    system_text: str = ""
    turn_text: str = ""  # default-ok: 空 = 未渲染过本轮上下文（使用点按空串处理）
    rendered_system: tuple[tuple[str, str], ...] | None = None
    rendered_turn: tuple[tuple[str, str], ...] | None = None  # default-ok: None = 未提供渲染块时由 sections / 常规渲染路径现算
    extra: Mapping[str, Any] = field(default_factory=dict)
    plan: Mapping[str, Any] | None = None  # window_budget_plan()（小窗口裁剪）：None = 不裁剪，保持旧输出逐字节一致


# 命名块注册表（唯一一份）：
# - 系统提示：core-identity / core-rules / time-policy / capability-manifest / skill-catalog / standing-context / system-extras
# - 本轮上下文：time-context / memory-context / runtime-context / work-context / session-context / supervisor-snapshot / turn-directives
BLOCK_SPECS: tuple[BlockSpec, ...] = (
    BlockSpec("core-identity", "system", "config",
              ("user_chat/who_you_are", "user_chat/who_you_work_for", "*/who_you_are", "*/persona_files"), priority=0),
    BlockSpec("core-rules", "system", "static", "prompts.LAYOUTS minus identity / time-policy / skill / standing", priority=1),
    BlockSpec("time-policy", "system", "static", ("shared/date_time", "shared/date_time_detached"), priority=1),
    BlockSpec("capability-manifest", "system", "config", "capabilities.render_layout", priority=1),
    BlockSpec("skill-catalog", "system", "session", "shared/skills_connectors", priority=3),
    BlockSpec("standing-context", "system", "session",
              ("shared/local_device", "shared/runtime_files", "user_chat/alignment_pointer"), priority=3),
    BlockSpec("system-extras", "system", "config", "declared post-hoc system blocks", priority=3),
    BlockSpec("time-context", "turn", "turn", ("context/now", "context/time_context"), persist=True, priority=2),
    BlockSpec("memory-context", "turn", "turn", "context/memory_hits", persist=True, priority=2),
    BlockSpec("runtime-context", "turn", "turn", "venue.render", persist=True, priority=2),
    BlockSpec("work-context", "turn", "turn",
              ("context/new_events", "context/todo", "context/brief", "context/goals", "context/goal_thread",
               "user_chat/goal_leads", "context/tracking", "context/proactivity", "context/open_items",
               "runtime/tasks_in_flight", "runtime/approvals_pending"), persist=True, priority=2),
    BlockSpec("session-context", "session", "session", "context/extra", persist=True, priority=2),
    BlockSpec("supervisor-snapshot", "turn", "turn", "runtime/supervisor_snapshot", persist=True, priority=2),
    BlockSpec("turn-directives", "turn", "turn", "turn_directives", persist=True, priority=1),
)
SPECS = {spec.name: spec for spec in BLOCK_SPECS}

_IDENTITY = frozenset({"user_chat/who_you_are", "user_chat/who_you_work_for"})
_TIME_POLICY = frozenset({"shared/date_time", "shared/date_time_detached"})
_SKILL = frozenset({"shared/skills_connectors"})
_STANDING = frozenset({"shared/local_device", "shared/runtime_files", "user_chat/alignment_pointer"})
_TIME_CONTEXT = frozenset({"context/now", "context/time_context"})
_RUNTIME_CONTEXT = frozenset({"context/runtime_context"})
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
    if name in _RUNTIME_CONTEXT:
        return "runtime-context"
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


def _clip_supervisor_text(text: str, limit: int) -> tuple[str, bool]:
    """supervisor-snapshot（P2）：缩小时保住前面的说明行，并把末尾 JSON 收缩成仍然合法的 JSON。"""
    if not text or limit is None:
        return text, False
    if estimate_text_budget(text) <= limit:
        return text, False
    lines = text.rstrip().splitlines()
    if not lines:
        return "", True
    json_line = lines[-1].strip()
    if not (json_line.startswith("{") or json_line.startswith("[")):
        return _clip_tokens(text, limit)
    try:
        obj = json.loads(json_line)
    except ValueError:
        return _clip_tokens(text, limit)
    prefix = "\n".join(lines[:-1])
    head = prefix + "\n" if prefix else ""
    if estimate_text_budget(head + json.dumps({} if isinstance(obj, dict) else [])) > limit:
        return _clip_tokens(text, limit)

    def make(limit_chars: int) -> str:
        def trim(v: Any, depth: int = 0) -> Any:
            if isinstance(v, str):
                return v if len(v) <= limit_chars else v[:limit_chars] + "…"
            if isinstance(v, list):
                return [trim(x, depth + 1) for x in v[:max(1, limit_chars and 8 or 0)]]
            if isinstance(v, dict):
                return {k: trim(x, depth + 1) for k, x in v.items()}
            return v
        return head + json.dumps(trim(obj), ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    longest = 0

    def scan(v: Any) -> None:
        nonlocal longest
        if isinstance(v, str):
            longest = max(longest, len(v))
        elif isinstance(v, list):
            for x in v:
                scan(x)
        elif isinstance(v, dict):
            for x in v.values():
                scan(x)
    scan(obj)
    best = make(0)
    lo, hi = 0, longest
    for _ in range(16):
        mid = (lo + hi + 1) // 2
        cand = make(mid)
        if estimate_text_budget(cand) <= limit:
            best, lo = cand, mid
        else:
            hi = mid - 1
    return best, True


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
        # 拼接后续片段时，前一行末尾的换行不会被 rstrip 掉（后面还有内容），基数必须含它。
        base_nc, base_c = idx.prefix_nc[lo_lines], idx.prefix_c[lo_lines]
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
    """小窗口（<= 48K）的固定开销预算（与 context_budget / context_fit 共用 budget_limits）：
    context.toml 的 reserve_tokens / keep_recent_tokens 作为上限参与，小窗口仍按比例自动下调；
    系统提示 55%，工具 schema 其余；fixed_cap 很小时工具预算不越界。窗口够大时调用方不启用。"""
    w = max(4096, int(window))
    limits = context_budget.budget_limits(w)
    reserve, hard, trigger = limits["reserve"], limits["hard"], limits["trigger"]
    keep, summary, fixed_cap = limits["keep_recent"], limits["summary_reserve"], limits["fixed_cap"]
    system_budget = int(fixed_cap * 0.55)
    tools_budget = max(0, fixed_cap - system_budget)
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
    tier: int = 1
    protected: bool = False
    priority: int | None = None  # default-ok: None = 未指定时按 protected/group/tier 推导


_PROTECTED_GROUPS = frozenset({"core-identity", "capability-manifest", "time-policy", "hard-stops", "hard_stops", "formatting"})
_DYNAMIC_GROUPS = frozenset({"skill-catalog", "standing-context", "system-extras", "system_extras"})

# 来源块（prompts.rendered 的块名）的优先级；没登记的按所属命名块的默认优先级走。
# P0 必须完整：core-identity / hard-stops / permissions（安全、审批、动作分级）/ 用户输入（本轮输入由回合层保留）；
# P1 必须可执行：核心工具协议 / capability-manifest / 本轮指令；P2 按相关性裁剪：memory / runtime / supervisor；
# P3 可延迟：skill-catalog / standing-context / system-extras。
_SOURCE_PRIORITY = {
    "shared/hard_stops": 0, "shared/safety": 0, "shared/safety_detached": 0,
    "shared/approvals": 0, "shared/approvals_detached": 0, "shared/action_policy": 0,
    "shared/tools": 1, "shared/formatting": 1,
    "context/memory_hits": 2, "context/runtime_context": 2, "runtime/supervisor_snapshot": 2,
    "context/now": 2, "context/time_context": 2,
    "context/extra": 3, "shared/skills_connectors": 3, "user_chat/alignment_pointer": 3,
    "shared/local_device": 3, "shared/runtime_files": 3,
}


def _clamp_priority(value: int | None, default: int = 2) -> int:
    try:
        p = int(value) if value is not None else int(default)
    except (TypeError, ValueError):
        p = default
    return 0 if p < 0 else 3 if p > 3 else p


def _part_priority(part: _Part) -> int:
    if part.priority is not None:
        return _clamp_priority(part.priority)
    if part.protected or part.group in _PROTECTED_GROUPS:
        return 0
    if part.group in _DYNAMIC_GROUPS or int(part.tier or 1) >= 2:
        return 2
    return 1


def _source_priority(name: str, group: str, default: int = 2) -> int:
    if name in _SOURCE_PRIORITY:
        return _clamp_priority(_SOURCE_PRIORITY[name])
    return _clamp_priority(SPECS[group].priority if group in SPECS else default, default)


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


def _clip_flat_parts(parts: list[_Part], budget: int) -> list[_Part]:
    """把系统提示 part 缩到总预算内：统一走 P0-P3 优先级配额管线（保留旧入口给直接调用方/测试）。"""
    clipped, _cut = _clip_priority_parts(parts, budget)
    return clipped


def _clip_priority_parts(parts: list[_Part], budget: int | None, *,
                         group_caps: Mapping[str, int] | None = None) -> tuple[list[_Part], bool]:
    """单一优先级分层配额装配管线：P0 完整保底，P1 必须保留（放得下全给、放不下按剩余留），
    P2 按剩余预算比例裁剪，P3 只有整块放得下才带（否则整块延迟掉）；块级上限再统一收紧。
    返回 (最终 parts, 是否有截断/丢弃)；所有块内容与最终文本同源，manifest 由这些块派生。"""
    if not parts:
        return parts, False
    work = [_Part(p.group, p.text, p.pre, p.orig_tokens or _est(p.text), p.truncated, p.tier, p.protected, p.priority)
            for p in parts]
    truncated = any(p.truncated for p in work)
    # 1) 块级上限（例如小窗口本轮上下文的每块预算）先统一收紧；P0 块不被块级上限裁掉。
    if group_caps:
        for group, raw_cap in group_caps.items():
            cap = int(raw_cap)
            idxs = [i for i, p in enumerate(work) if p.group == group and p.text and _part_priority(p) != 0]
            if not idxs:
                continue
            sub = [work[i] for i in idxs]
            if _est(_join_parts(sub)) <= cap:
                continue
            clipped_sub, cut = _clip_priority_parts(sub, cap)
            for i, np in zip(idxs, clipped_sub):
                work[i] = np
            truncated = truncated or cut
    if budget is None:
        return work, truncated
    limit = max(0, int(budget))
    if limit <= 0:
        for p in work:
            if p.text:
                p.truncated = True
            p.text = ""
        return work, True
    if _est(_join_parts(work)) <= limit:
        return work, truncated

    n = len(work)
    origs = [p.orig_tokens or _est(p.text) for p in work]
    caps = [0] * n
    by_priority: dict[int, list[int]] = {0: [], 1: [], 2: [], 3: []}
    for i, p in enumerate(work):
        pr = _part_priority(p)
        by_priority[pr].append(i)
        if pr == 0:
            caps[i] = origs[i]
    cache: dict[tuple[int, int], tuple[str, bool]] = {}
    line_indices: list[_LineBudgetIndex | None] = [None] * n

    def render(cap_list: list[int]) -> list[_Part]:
        out: list[_Part] = []
        for i, p in enumerate(work):
            orig, cap = origs[i], cap_list[i]
            if cap >= orig:
                out.append(_Part(p.group, p.text, p.pre, orig, p.truncated, p.tier, p.protected, p.priority))
            elif cap <= 0:
                out.append(_Part(p.group, "", p.pre, orig, p.truncated or bool(p.text), p.tier, p.protected, p.priority))
            else:
                key = (i, int(cap))
                got = cache.get(key)
                if got is None:
                    if p.group == "supervisor-snapshot":
                        got = _clip_supervisor_text(p.text, int(cap))
                    else:
                        li = line_indices[i]
                        if li is None:
                            li = _LineBudgetIndex(p.text)
                            line_indices[i] = li
                        got = _clip_tokens(p.text, int(cap), index=li)
                    cache[key] = got
                txt, cut = got
                out.append(_Part(p.group, txt, p.pre, orig, p.truncated or cut, p.tier, p.protected, p.priority))
        return out

    def total(cap_list: list[int]) -> int:
        return _est(_join_parts(render(cap_list)))

    # 2) 按 P1 -> P2 -> P3 逐层分配：P0 已全额占用；高层放得下就整层放，放不下按比例收紧。
    for pr in (1, 2, 3):
        idxs = by_priority[pr]
        if not idxs:
            continue
        if total(caps) >= limit:
            continue
        trial = list(caps)
        for i in idxs:
            trial[i] = origs[i]
        if total(trial) <= limit:
            caps = trial
            continue
        if pr == 3:
            continue  # P3 可延迟：放不下整块就先不带，绝不截半块常驻内容
        lo, hi = 0.0, 1.0
        best = list(caps)
        for _ in range(18):
            mid = (lo + hi) / 2
            cand = list(caps)
            for i in idxs:
                cand[i] = int(origs[i] * mid)
            if total(cand) <= limit:
                best, lo = cand, mid
            else:
                hi = mid
        caps = best
    out = render(caps)
    return out, True


def _system_parts(rendered_system: list[tuple[str, str]], section_blocks: Mapping[str, str],
                  manifest_text: str, system_extras: str = "") -> list[_Part]:
    """系统提示的唯一收集入口：每个块只在自己的源里生成一次（rendered_system 权威；sections 旧输入只作
    没被渲染来源覆盖时的兜底，绝不再覆写已渲染块）。shared/tools 里的 manifest 单独拆出且只拆一次。"""
    parts: list[_Part] = []
    manifest_added = False
    for name, raw in rendered_system:
        text = str(raw or "")
        if not text:
            continue
        group = _system_group(name)
        if name == "shared/tools" and manifest_text and text.endswith(manifest_text):
            body = text[: -len(manifest_text)].rstrip()
            if body:
                parts.append(_Part("core-rules", body, "\n\n" if parts else "", _est(body), tier=1,
                                   priority=_source_priority(name, "core-rules")))
            sep = text[len(body): -len(manifest_text)] if body else ""
            if not sep:
                sep = "\n\n" if parts else ""
            parts.append(_Part("capability-manifest", manifest_text, sep if parts else "", _est(manifest_text), tier=0,
                               protected=True, priority=1))
            manifest_added = True
            continue
        priority = _source_priority(name, group)
        parts.append(_Part(group, text, "\n\n" if parts else "", _est(text), tier=priority, protected=priority == 0, priority=priority))
    represented = {p.group for p in parts}
    for spec in BLOCK_SPECS:
        if spec.placement != "system" or spec.name in represented:
            continue
        raw = section_blocks.get(spec.name)
        if raw is None and spec.name == "capability-manifest":
            raw = manifest_text
        text = str(raw or "").strip()
        if not text:
            continue
        priority = _clamp_priority(spec.priority)
        parts.append(_Part(spec.name, text, "\n\n" if parts else "", _est(text), tier=priority,
                           protected=priority == 0, priority=priority))
        represented.add(spec.name)
        if spec.name == "capability-manifest":
            manifest_added = True
    if manifest_text and not manifest_added and "capability-manifest" not in represented:
        parts.append(_Part("capability-manifest", manifest_text, "\n\n" if parts else "", _est(manifest_text), tier=0,
                           protected=True, priority=1))
    extras = str(system_extras or section_blocks.get("system-extras") or "").strip()
    if extras and "system-extras" not in represented:
        parts.append(_Part("system-extras", extras, "\n\n" if parts else "", _est(extras), tier=3, priority=3))
    return parts


def _supervisor_section(sec: str) -> str:
    sec = str(sec or "").strip()
    if not sec:
        return ""
    try:
        tpl = prompts.load("blocks/runtime/supervisor_snapshot").strip()
    except (FileNotFoundError, OSError, KeyError):
        tpl = ""
    if tpl:
        header = tpl.splitlines()[0].strip() if tpl.splitlines() else ""
        if header and sec.startswith(header):
            return sec
        if "{{supervisor_snapshot}}" in tpl:
            return prompts.fill(tpl, {"supervisor_snapshot": sec}).strip()
    return sec


def _turn_parts(rendered_turn: list[tuple[str, str]], section_blocks: Mapping[str, str],
                directives: str) -> list[_Part]:
    """本轮上下文的唯一收集入口：按 prompts.context 源块顺序生成 parts；rendered_turn 是权威来源，
    sections 里的同名块只在渲染来源没有产出内容时兜底，绝不再覆盖已渲染块。"""
    parts: list[_Part] = []
    for name, raw in rendered_turn:
        text = str(raw or "")
        if not text:
            continue
        group = _turn_group(name)
        if name == "runtime/supervisor_snapshot":
            text = _supervisor_section(text) or text
        priority = _source_priority(name, group)
        parts.append(_Part(group, text, "\n\n" if parts else "", _est(text), tier=priority,
                           protected=priority == 0, priority=priority))
    represented = {p.group for p in parts}
    # 旧调用方只传 sections 时的兜底：按 BLOCK_SPECS 顺序补没被 rendered_turn 覆盖的块（不再覆写已有块）。
    for spec in BLOCK_SPECS:
        if spec.placement not in ("turn", "session") or spec.name in represented:
            continue
        raw = section_blocks.get(spec.name)
        text = str(raw or "").strip()
        if not text:
            continue
        if spec.name == "supervisor-snapshot":
            text = _supervisor_section(text) or text
        priority = _clamp_priority(spec.priority)
        parts.append(_Part(spec.name, text, "\n\n" if parts else "", _est(text), tier=priority,
                           protected=priority == 0, priority=priority))
        represented.add(spec.name)
    if directives and not any(p.group == "turn-directives" for p in parts):
        text = str(directives).strip()
        if text:
            parts.append(_Part("turn-directives", text, "\n\n" if parts else "", _est(text), tier=1,
                               protected=False, priority=1))
    return parts


def manifest_for_blocks(*, layout: str, origin: str, lang: str,
                        system_blocks: list[RenderedBlock] | tuple[RenderedBlock, ...],
                        turn_blocks: list[RenderedBlock] | tuple[RenderedBlock, ...],
                        session_blocks: list[RenderedBlock] | tuple[RenderedBlock, ...],
                        tools: list[dict] | tuple[dict, ...] | None,
                        system_text: str, turn_text: str,
                        specs: tuple[BlockSpec, ...] | None = None,
                        compacted: bool = False, window: Any = None) -> dict:
    """唯一 manifest 派生入口：块清单 / 哈希 / tools_sha256 / 文本前缀哈希全部取自最终发出的同一批块与工具。"""
    spec_by_name = {spec.name: spec for spec in (specs or BLOCK_SPECS)}
    tool_list = [t for t in (tools or ()) if isinstance(t, dict)]
    blocks = []
    for b in (*system_blocks, *session_blocks, *turn_blocks):
        spec = spec_by_name.get(b.name)
        blocks.append({
            "name": b.name, "scope": b.scope, "source": b.source, "included": b.included,
            "skip_reason": b.skip_reason, "chars": b.chars, "tokens": b.tokens, "sha256": b.sha256,
            "truncated": b.truncated,
            "priority": _clamp_priority(spec.priority) if spec is not None else None,
            "persist": bool(spec.persist) if spec is not None else False,
            "cache_class": b.cache_class,
        })
    manifest = {
        "schema": "context-assembler/v1",
        "layout": layout,
        "origin": origin,
        "lang": lang,
        "blocks": blocks,
        "system_prefix_sha256": _sha(system_text),
        "tools_sha256": _sha(json.dumps(tool_list, ensure_ascii=False, sort_keys=True, separators=(",", ":"))),
        "tools_count": len(tool_list),
        "turn_context_sha256": _sha(turn_text),
    }
    if compacted:
        manifest["compacted"] = True
        manifest["window"] = window
    return manifest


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
        section_blocks = {str(k): str(v) for k, v in (ctx.sections or {}).items() if v is not None}
        groups: dict[str, list[str]] = {}
        plan = dict(ctx.plan) if isinstance(ctx.plan, Mapping) else {}
        sys_budget = int(plan.get("system_budget") or 0) if plan else 0
        turn_budget = int(plan.get("turn_budget") or 0) if plan else 0
        turn_caps = turn_block_budgets(plan) if plan else {}
        clipped_any = False
        group_truncated: dict[str, bool] = {}

        if ctx.rendered_system is not None:
            rendered_system = list(ctx.rendered_system)
        else:
            try:
                rendered_system = prompts.rendered(layout, sys_vars, skip, context=False)
            except KeyError:
                rendered_system = []
        if ctx.rendered_turn is not None:
            rendered_turn = list(ctx.rendered_turn)
        else:
            try:
                rendered_turn = prompts.rendered(layout, ctx_vars, skip, context=True)
            except KeyError:
                rendered_turn = []

        manifest_text = (sys_vars.get("capability_manifest") or ctx_vars.get("capability_manifest")
                         or section_blocks.get("capability-manifest") or "").strip()
        # 单一收集入口：每个命名块只从自己的权威源生成一次（rendered_* 优先，sections 仅兜底未覆盖块）。
        sys_parts = _system_parts(rendered_system, section_blocks, manifest_text, ctx.system_extras)
        turn_parts = _turn_parts(rendered_turn, section_blocks, ctx.directives)
        # 单一优先级分层配额装配管线：系统块与本轮块各按自己的预算走 P0-P3。
        if plan and sys_budget and sys_parts:
            sys_parts, cut = _clip_priority_parts(sys_parts, sys_budget)
            clipped_any = clipped_any or cut
        if plan and turn_budget and turn_parts:
            # 总预算含「# 本轮上下文」标题与 <turn-context> 标签包装：先把包装开销扣掉再分给块。
            wrapper = _est(_build_turn_text([_Part("_probe", "x", pre="", orig_tokens=1)])) - _est("x")
            inner_budget = max(0, turn_budget - max(0, wrapper))
            turned, cut = _clip_priority_parts(turn_parts, inner_budget, group_caps=turn_caps)
            turn_text_probe = _build_turn_text(turned)
            if cut and _est(turn_text_probe) > turn_budget:
                inner_budget = max(0, turn_budget - _est(turn_text_probe) - 1)
                turned, cut = _clip_priority_parts(turned, inner_budget, group_caps=turn_caps)
            turn_parts = turned
            clipped_any = clipped_any or cut
        seen_groups: set[str] = set()
        for part in (*sys_parts, *turn_parts):
            seen_groups.add(part.group)
            if part.truncated:
                group_truncated[part.group] = True
            if part.text:
                groups.setdefault(part.group, []).append(part.text)
        system_text = _join_parts(sys_parts) if sys_parts else ctx.system_text
        if turn_parts:
            turn_text = _build_turn_text(turn_parts)
        else:
            turn_text = ctx.turn_text

        system_blocks: list[RenderedBlock] = []
        turn_blocks: list[RenderedBlock] = []
        session_blocks: list[RenderedBlock] = []
        for spec in self.specs:
            unpreviewable = False
            truncated = bool(group_truncated.get(spec.name, False))
            text = "\n\n".join(part for part in groups.get(spec.name, []) if part)
            if not text and spec.name not in seen_groups and not text:
                section_text = str(section_blocks.get(spec.name) or "")
                if section_text.strip():
                    text = section_text
            if not text and callable(spec.source) and spec.name not in seen_groups:
                if preview and not spec.pure:
                    unpreviewable = True
                else:
                    try:
                        text = str(spec.source(ctx) or "")
                    except TypeError:
                        text = ""
            elif not text and spec.name not in seen_groups and self._custom and isinstance(spec.source, str):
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

        # 最终文本与 manifest 都从刚装配好的同一批最终块派生；只有完全没有源块（自定义规格）时才退回按块拼。
        if not system_text:
            if ctx.rendered_system is not None:
                system_text = "\n\n".join(b.content for b in system_blocks if b.included)
            elif self._custom:
                system_text = "\n\n".join(b.content for b in system_blocks if b.included)
            else:
                try:
                    system_text = prompts.assemble(layout, sys_vars, skip=skip or None)
                except KeyError:
                    system_text = "\n\n".join(b.content for b in system_blocks if b.included)
        if not turn_text:
            if self._custom or ctx.directives:
                joined = "\n\n".join(b.content for b in (*session_blocks, *turn_blocks) if b.included)
                turn_text = joined
            elif ctx.rendered_turn is None:
                try:
                    turn_text = prompts.context(layout, ctx_vars, skip=skip or None, directives=ctx.directives)
                except KeyError:
                    turn_text = "\n\n".join(b.content for b in (*session_blocks, *turn_blocks) if b.included)
        if turn_text and not turn_parts:
            turn_text = _tag_turn(turn_text)

        tools = [t for t in (ctx.tools or ()) if isinstance(t, dict)]
        manifest = manifest_for_blocks(
            layout=layout, origin=ctx.origin, lang=ctx.lang,
            system_blocks=system_blocks, turn_blocks=turn_blocks, session_blocks=session_blocks,
            tools=tools, system_text=system_text, turn_text=turn_text, specs=self.specs,
            compacted=clipped_any, window=plan.get("window") if clipped_any else None,
        )
        return AssembledContext(tuple(system_blocks), tuple(turn_blocks), tuple(session_blocks), tools, manifest,
                                system_text, turn_text)

    def preview(self, turn_ctx: TurnContext | Mapping[str, Any]) -> AssembledContext:
        """只读预览：与 assemble 同一份实现，不产生任何副作用。"""
        return self.assemble(turn_ctx, preview=True)

    peek = preview


def named_block_names() -> tuple[str, ...]:
    return tuple(spec.name for spec in BLOCK_SPECS)


__all__ = ["AssembledContext", "BLOCK_SPECS", "BlockSpec", "ContextAssembler", "RenderedBlock", "SPECS", "TurnContext",
           "canonical_manifest_sha256", "clip_text_to_tokens", "manifest_for_blocks", "named_block_names",
           "turn_block_budgets", "window_budget_plan"]
