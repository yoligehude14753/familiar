# 发给模型前的上下文兜底（滚动 compaction 只在回合开头按 trigger_chars 触发；一轮里几十步工具输出、或单条极大的输出照样会超）。
# 只改请求副本，不动库里的历史：从最旧的原子组删起（带 tool_calls 的助手消息和它的结果是一组，不拆开）。
# 系统提示、本轮输入那条和最后一组不删；用户和助手的正文、工具参数不截。删了哪些交给调用方告诉模型；删光可删的还超就报给调用方，不硬发（T-163）。
# 单位：size / fit 的 limit、fixed 和返回的超出量都是 token（docs/design/context-budget.md）。按行用 tokens.estimate_budget 估算
# （宁高勿低：UTF-8 每 4 字节 1 token、中日韩字 1.5、图每张 4096）。工具正文一字不改；measure 可按最终请求体计量，tools_only 只移除工具往来。
# 小窗口（32K）额外提供按窗口比例缩放的工具结果裁剪与 fit 诊断；默认 fit 行为保持不变（旧调用方 / 回归逐项一致）。
from __future__ import annotations

import json
import logging
import math
from typing import Any, Callable

from .tokens import estimate_budget

log = logging.getLogger("pam.context_fit")

# 比例出处（num_audit1_context_budget.md，DSH compaction-basic / tool-result-pruner + pi-ai safety）：
# - keep_recent = (W - reserve) * 0.16（DSH retainRatio 0.16）
# - reserve = clamp(ceil(W * 0.125), 1024, 65536)（128K→16384 对齐 pi，1M→65536 对齐 DSH headroom）
# - trigger = min(floor(W * 0.8), hard - floor(W * 0.02))（DSH thresholdRatio 0.8）
# - summary_reserve = clamp(floor(W * 0.08), 1024, 65536)（DSH summary maxTokens = headroom）
# - 单条工具结果上限 = clamp(floor(W * 0.05), 256, 2048) token（DSH 8192 字符 ≈ 2048 token）
# - 头尾保留 = 上限的 50% / 12.5%（DSH 4096 : 1024 = 4 : 1）
KEEP_RECENT_RATIO = 0.16
KEEP_RECENT_FLOOR_RATIO = 0.02
RESERVE_WINDOW_RATIO = 0.125
RESERVE_MIN_TOKENS = 1024
RESERVE_MAX_TOKENS = 65536
TRIGGER_RATIO = 0.8
TRIGGER_HEADROOM_RATIO = 0.02
SUMMARY_RESERVE_RATIO = 0.08
SUMMARY_RESERVE_MIN_TOKENS = 1024
SUMMARY_RESERVE_MAX_TOKENS = 65536
MIN_OVERHEAD_FLOOR_TOKENS = 256
SYSTEM_FIXED_RATIO = 0.55
TOOL_RESULT_WINDOW_RATIO = 0.05
TOOL_RESULT_MAX_TOKENS = 2048
TOOL_RESULT_MIN_TOKENS = 256
TOOL_RESULT_HEAD_RATIO = 0.5
TOOL_RESULT_TAIL_RATIO = 0.125


def tool_result_limit(window: int) -> int:
    """单条工具结果的 token 上限：小窗口按 5% 收紧，大窗口封顶 2048（DSH 8192 字符 / 4）。"""
    w = max(0, int(window or 0))
    return max(TOOL_RESULT_MIN_TOKENS, min(TOOL_RESULT_MAX_TOKENS, int(w * TOOL_RESULT_WINDOW_RATIO)))


def small_window_profile(window: int, *, fixed: int = 0) -> dict[str, Any]:
    """按生效窗口推导小窗口固定开销 / 保留配额（诊断与 opt-in 降级用，不改默认 fit 语义）。
    fixed：这次请求不带在 rows 里的固定开销（系统提示 + 工具定义）token 数；按实际固定开销收紧
    keep_recent，并在 fixed >= trigger - summary_reserve 时标记 fixed_overflow（固定部分本身就放不下，
    必须缩短系统提示 / 工具定义，而不是继续假装删历史就能放下）。"""
    w = max(0, int(window or 0))
    fixed_tokens = max(0, int(fixed or 0))
    if w <= 0:
        return {"window": 0, "reserve": 0, "hard": 0, "trigger": 0, "keep_recent": 0,
                "summary_reserve": 0, "fixed": fixed_tokens, "fixed_cap": 0,
                "fixed_overflow": fixed_tokens > 0, "system_budget": 0, "tools_budget": 0,
                "tool_result_limit": tool_result_limit(0)}
    reserve = max(RESERVE_MIN_TOKENS, min(RESERVE_MAX_TOKENS, int(math.ceil(w * RESERVE_WINDOW_RATIO))))
    reserve = min(reserve, max(1, w // 4))  # 极小窗口兜底，和 context_budget.budget_for 同式
    hard = w - reserve
    trigger = max(1, min(int(w * TRIGGER_RATIO), hard - int(w * TRIGGER_HEADROOM_RATIO)))
    summary_reserve = max(SUMMARY_RESERVE_MIN_TOKENS,
                          min(SUMMARY_RESERVE_MAX_TOKENS, int(w * SUMMARY_RESERVE_RATIO)))
    summary_reserve = min(summary_reserve, max(1, trigger // 2))
    room = trigger - fixed_tokens - summary_reserve
    ratio_keep = int((w - reserve) * KEEP_RECENT_RATIO)
    keep_recent = max(min(MIN_OVERHEAD_FLOOR_TOKENS, max(0, room)), min(ratio_keep, room))
    fixed_cap = max(0, trigger - keep_recent - summary_reserve)
    fixed_overflow = bool(fixed_tokens >= trigger - summary_reserve)
    system_budget = int(fixed_cap * SYSTEM_FIXED_RATIO)
    return {"window": w, "reserve": reserve, "hard": hard, "trigger": trigger,
            "keep_recent": keep_recent, "summary_reserve": summary_reserve, "fixed": fixed_tokens,
            "fixed_cap": fixed_cap, "fixed_overflow": fixed_overflow,
            "system_budget": system_budget, "tools_budget": fixed_cap - system_budget,
            "tool_result_limit": tool_result_limit(w)}


def _decoded(value):
    """库行里 content（多段内容）和 tool_calls 存成 JSON 字符串：解开再算，免得转义的引号被重复计数。"""
    if isinstance(value, str) and value.startswith(("[{", "[]")):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _row_tokens(row: dict) -> int:
    """一行（库行或 OpenAI 消息）的 token 估算：正文、多段内容里的图片、工具调用都算。"""
    message = {"role": row.get("role"), "content": _decoded(row.get("content"))}
    tool_calls = _decoded(row.get("tool_calls"))
    if tool_calls:
        message["tool_calls"] = tool_calls
    return estimate_budget([message])


def size(rows: list[dict]) -> int:
    """这些行合起来约多少 token。"""
    return sum(_row_tokens(row) for row in rows)


def _groups(rows: list[dict]) -> list[list[int]]:
    """原子组（行下标）：tool 行并进前面最近一条还在收结果的带 tool_calls 的助手消息那组；其余每行一组。"""
    groups: list[list[int]] = []
    owner: dict[str, int] = {}  # tool_call_id -> 组下标
    for i, r in enumerate(rows):
        if r.get("role") == "tool" and r.get("tool_call_id") in owner:
            groups[owner[r["tool_call_id"]]].append(i)
            continue
        groups.append([i])
        tc = r.get("tool_calls")
        if tc:
            try:
                calls = json.loads(tc) if isinstance(tc, str) else tc
            except ValueError:
                calls = []
            for c in calls or []:
                owner[c.get("id")] = len(groups) - 1
    return groups


# 出处：nanoMuse nanomuse/agent/context.py fit_context（GPL-3.0-or-later，commit f86708a）；改为返回删掉的行和仍超出的 token 数、按 token 计量
def fit(rows: list[dict], limit: int, *, fixed: int = 0, pinned: set[str] | None = None,
        measure: Callable[[list[dict], list[dict]], int] | None = None, tools_only: bool = False) -> tuple[list[dict], list[dict], int]:
    """rows：发给模型前的消息行（库行格式：role / content / tool_calls / tool_call_id / message_id）。
    limit：token 上限（0 也按零预算处理）；fixed：系统提示、工具定义等不在 rows 里、但一起发的 token 数；pinned：不删的 message_id（本轮输入）。
    返回 (新列表, 删掉的行, 仍超出的 token 数)；放得下时第三项是 0，超不了就原样返回 rows。"""
    if measure is None:
        row_tokens: list[int] | None = [_row_tokens(row) for row in rows]
        total = sum(row_tokens) + fixed
    else:
        row_tokens = None
        total = measure(rows, [])
    if total <= limit:
        return rows, [], 0
    before, n0 = total, len(rows)
    pinned = pinned or set()
    groups = _groups(rows)
    drop: set[int] = set()
    for g in groups[:-1]:
        if total <= limit:
            break
        if tools_only and not any(rows[i].get("tool_calls") for i in g):
            continue
        if any(rows[i].get("message_id") in pinned for i in g):
            continue
        drop.update(g)
        if row_tokens is None:
            assert measure is not None
            total = measure([r for i, r in enumerate(rows) if i not in drop],
                            [r for i, r in enumerate(rows) if i in drop])
        else:
            total -= sum(row_tokens[i] for i in g)
    kept: list[dict] = []
    dropped: list[dict] = []
    for i, r in enumerate(rows):
        if i in drop:
            dropped.append(r)
        else:
            kept.append(r)
    if total > limit:
        log.warning("context fit: still %d tokens over %d after dropping %d of %d messages", total - limit, limit, len(drop), n0)
    else:
        log.info("context fit: dropped %d oldest of %d messages (%d -> %d tokens)", len(drop), n0, before, total - fixed)
    return kept, dropped, max(total - limit, 0)


def fit_context(rows: list[dict], limit: int, *, fixed: int = 0, pinned: set[str] | None = None) -> list[dict]:
    """只要裁剪后的行（删光可删的还超也照样返回）。"""
    return fit(rows, limit, fixed=fixed, pinned=pinned)[0]


def dropped_note(dropped: list[dict], lang: str = "zh") -> str:
    """告诉模型这次没带上的较早消息：几条、各是什么，工具结果写出是哪些工具。"""
    users = sum(1 for r in dropped if r.get("role") == "user")
    replies = sum(1 for r in dropped if r.get("role") == "assistant")
    call_names = {call.get("id"): (call.get("function") or {}).get("name", "")
                  for row in dropped for call in (_decoded(row.get("tool_calls")) or [])}
    tools = [str(r.get("name") or call_names.get(r.get("tool_call_id")) or "") for r in dropped if r.get("role") == "tool"]
    names = "、".join(dict.fromkeys(x for x in tools if x))[:200]
    if lang == "en":
        return (f"[Context] This turn got too long to fit, so the {len(dropped)} earliest messages were left out of what you see now "
                f"({users} from the user, {replies} of your replies, {len(tools)} tool results{': ' + names if names else ''}). "
                "They are still in the chat history; call the tool again if you need a result you no longer see, and don't assume what it said.")
    return (f"[上下文] 这一轮内容太长，为放进模型的上下文，这次发给你的没带上更早的 {len(dropped)} 条消息"
            f"（用户消息 {users} 条、你的回复 {replies} 条、工具结果 {len(tools)} 条{'：' + names if names else ''}）。"
            "它们还在聊天记录里；需要看不到的工具结果就重新调用，不要凭印象说它的内容。")


def _tool_omitted_marker(omitted: int, lang: str = "zh") -> str:
    if lang == "en":
        return f"\n...[tool result shortened: {omitted} chars omitted in the middle]...\n"
    return f"\n...[工具结果过长，中间省略 {omitted} 字]...\n"


def _clip_tool_text(text: str, max_tokens: int, *, lang: str = "zh") -> str:
    """把超长工具结果裁成「头 4 : 尾 1」+ 中间省略标记，并保证估算不超过 max_tokens。"""
    if not text or estimate_budget([{"role": "tool", "content": text}]) <= max_tokens:
        return text

    def candidate(head_len: int) -> str:
        tail_len = int(head_len * (TOOL_RESULT_TAIL_RATIO / TOOL_RESULT_HEAD_RATIO)) if head_len >= 4 else 0
        if head_len + tail_len >= len(text):
            return text
        omitted = len(text) - head_len - tail_len
        tail = text[-tail_len:] if tail_len else ""
        return text[:head_len] + _tool_omitted_marker(omitted, lang) + tail

    lo, hi = 0, len(text) // 2
    best = _tool_omitted_marker(len(text), lang)
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = candidate(mid)
        if estimate_budget([{"role": "tool", "content": cand}]) <= max_tokens:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _is_content_parts(value: Any) -> bool:
    """是不是 OpenAI 多段 content（[{type: text, text: ...}, {type: image_url, ...}]）。"""
    return isinstance(value, list) and bool(value) and all(
        isinstance(part, dict) and ("type" in part or "text" in part) for part in value)


def _prune_parts(parts: list[Any], limit: int, *, lang: str) -> list[Any] | None:
    """把多段 content 里超长的 text 段裁短；没有可裁的返回 None。"""
    text_idx = [i for i, part in enumerate(parts)
                if isinstance(part, dict) and isinstance(part.get("text"), str) and part["text"]]
    if not text_idx:
        return None
    if estimate_budget([{"role": "tool", "content": parts}]) <= limit:
        return None
    # 图片按 4096 单独计；若光文字段本身没超，不因为图片把文字裁没（图片不在这里裁）
    if estimate_budget([{"role": "tool", "content": [parts[i] for i in text_idx]}]) <= limit:
        return None

    def build(cap: int | None) -> list[Any]:
        out: list[Any] = []
        for i, part in enumerate(parts):
            if i in text_idx and isinstance(part, dict):
                text = part["text"]
                clipped = _clip_tool_text(text, limit, lang=lang) if cap is None else _clip_tool_text(text, cap, lang=lang)
                if clipped != text:
                    new_part = dict(part)
                    new_part["text"] = clipped
                    out.append(new_part)
                    continue
            out.append(part)
        return out

    clipped = build(None)
    if estimate_budget([{"role": "tool", "content": clipped}]) <= limit:
        return clipped
    lo, hi = 1, max(1, limit)
    best = build(1)
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = build(mid)
        if estimate_budget([{"role": "tool", "content": cand}]) <= limit:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _tool_call_tokens(call: dict) -> int:
    """一条 assistant.tool_calls 项的估算（含 id / type / function.name 与 arguments）。"""
    return estimate_budget([{"role": "assistant", "content": "", "tool_calls": [call]}])


def _bound_tool_call_arguments(call: dict, limit: int) -> tuple[dict, bool]:
    """把超长工具调用参数换成有界的合法 JSON 占位，保留 id / type / function.name 原值。"""
    fn = call.get("function")
    if not isinstance(fn, dict):
        return call, False
    arguments = fn.get("arguments")
    if _tool_call_tokens(call) <= limit:
        return call, False
    if isinstance(arguments, str):
        raw = arguments
    else:
        try:
            raw = json.dumps(arguments, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            raw = str(arguments)
    orig_chars = len(raw)

    def build(preview_len: int) -> dict:
        placeholder = json.dumps({"_truncated": True, "_orig_chars": orig_chars,
                                  "preview": raw[:preview_len]}, ensure_ascii=False)
        return {**call, "function": {**fn, "arguments": placeholder}}

    lo, hi = 0, min(200, orig_chars)
    best = build(0)
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = build(mid)
        if _tool_call_tokens(cand) <= limit:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best, True


def prune_tool_results(rows: list[dict], window: int, *, lang: str = "zh") -> tuple[list[dict], int]:
    """按窗口比例裁剪超长工具结果与工具调用参数（opt-in；只改副本，不删组、不动用户/助手正文）。
    超长 assistant.tool_calls[].function.arguments 换成有界合法 JSON 占位（保留 id / type / function.name），
    工具结果与调用仍一一配对。返回 (新行, 裁剪条数)。"""
    limit = tool_result_limit(window)
    out: list[dict] = []
    pruned = 0
    for row in rows:
        if row.get("role") == "assistant" and row.get("tool_calls"):
            raw_calls = row.get("tool_calls")
            decoded = _decoded(raw_calls)
            if isinstance(decoded, list):
                new_calls: list[Any] = []
                changed_calls = False
                for call in decoded:
                    if isinstance(call, dict):
                        new_call, changed = _bound_tool_call_arguments(call, limit)
                    else:
                        new_call, changed = call, False
                    changed_calls = changed_calls or changed
                    new_calls.append(new_call)
                if changed_calls:
                    new_row = dict(row)
                    new_row["tool_calls"] = json.dumps(new_calls, ensure_ascii=False) if isinstance(raw_calls, str) else new_calls
                    out.append(new_row)
                    pruned += 1
                    continue
            out.append(row)
            continue
        if row.get("role") != "tool":
            out.append(row)
            continue
        raw = row.get("content")
        new_content: Any = raw
        changed = False
        if isinstance(raw, str):
            decoded = _decoded(raw)
            if _is_content_parts(decoded):
                parts = _prune_parts(decoded, limit, lang=lang)
                if parts is not None:
                    new_content = json.dumps(parts, ensure_ascii=False)
                    changed = True
            else:
                # 不按 JSON 解析结果跳过：工具输出常是超大 JSON 文本，必须照原始字符串裁；
                # 只有真正的多段 content 列表才走上面的分段裁剪。
                clipped = _clip_tool_text(raw, limit, lang=lang)
                if clipped != raw:
                    new_content = clipped
                    changed = True
        elif _is_content_parts(raw):
            parts = _prune_parts(raw, limit, lang=lang)
            if parts is not None:
                new_content = parts
                changed = True
        if not changed:
            out.append(row)
            continue
        new_row = dict(row)
        new_row["content"] = new_content
        out.append(new_row)
        pruned += 1
    return out, pruned


class FitWindowResult(tuple):
    """fit_window 的结果：仍按旧接口解包成 (kept, dropped, over)，另带 fixed_overflow / profile / pruned / status 诊断。"""

    def __new__(cls, kept: list[dict], dropped: list[dict], over: int, *, profile: dict[str, Any], pruned: int):
        obj = super().__new__(cls, (kept, dropped, over))
        obj.kept = kept
        obj.dropped = dropped
        obj.over = over
        obj.profile = profile
        obj.pruned = int(pruned)
        obj.fixed_overflow = bool(profile.get("fixed_overflow"))
        obj.status = "fixed_overflow" if obj.fixed_overflow else ("rows_overflow" if over else "ok")
        return obj

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, str):
            return getattr(self, key)
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)


def fit_window(rows: list[dict], window: int, *, fixed: int = 0, pinned: set[str] | None = None,
               tools_only: bool = False, lang: str = "zh") -> FitWindowResult:
    """小窗口降级：先把超大工具结果按窗口比例裁短，再在硬上限（W - reserve）内按 fit 原有规则删最旧原子组。
    固定开销本身已超过 trigger - summary_reserve 时结果带 fixed_overflow=True / status="fixed_overflow"：
    调用方必须去缩系统提示 / 工具定义，而不是把 fit_window 返回当成已经放下。"""
    profile = small_window_profile(window, fixed=fixed)
    prepared, pruned = prune_tool_results(rows, window, lang=lang)
    kept, dropped, over = fit(prepared, profile["hard"], fixed=fixed, pinned=pinned, tools_only=tools_only)
    return FitWindowResult(kept, dropped, over, profile=profile, pruned=pruned)


def fit_window_diagnostics(rows: list[dict], window: int, *, fixed: int = 0, pinned: set[str] | None = None,
                           tools_only: bool = False, lang: str = "zh") -> dict[str, Any]:
    """一次 fit_window 的完整诊断：fixed_overflow 优先于 rows_overflow，调用方据此决定是否必须缩固定开销。"""
    result = fit_window(rows, window, fixed=fixed, pinned=pinned, tools_only=tools_only, lang=lang)
    profile = result.profile
    fixed_overflow = bool(profile.get("fixed_overflow"))
    over = int(result.over)
    status = "fixed_overflow" if fixed_overflow else ("ok" if over == 0 else "rows_overflow")
    return {"window": int(window), "profile": profile, "fixed": int(fixed), "fixed_overflow": fixed_overflow,
            "limit": int(profile["hard"]), "trigger": int(profile["trigger"]), "pruned": result.pruned,
            "rows_tokens": int(size(result.kept) + sum(_row_tokens(r) for r in result.dropped)),
            "over": over, "fits": over == 0 and not fixed_overflow, "status": status,
            "kept": len(result.kept), "dropped": len(result.dropped)}


def fit_diagnostics(rows: list[dict], limit: int, *, fixed: int = 0, pinned: set[str] | None = None,
                    tools_only: bool = False, window: int | None = None) -> dict:
    """诊断一次 fit：区分「固定开销本身放不下」与「删完历史仍放不下」，并附带窗口比例配额。"""
    row_tokens = size(rows)
    total = row_tokens + int(fixed)
    kept, dropped, over = fit(rows, limit, fixed=fixed, pinned=pinned, tools_only=tools_only)
    profile = small_window_profile(window, fixed=fixed) if window is not None else None
    fixed_overflow = bool(profile["fixed_overflow"]) if profile is not None else int(fixed) > int(limit)
    if over == 0 and not fixed_overflow:
        status = "ok"
    elif fixed_overflow or int(fixed) > int(limit):
        status = "fixed_overflow"
    else:
        status = "rows_overflow"
    out = {"limit": int(limit), "fixed": int(fixed), "rows_tokens": int(row_tokens),
           "total_tokens": int(total), "fits": over == 0 and not fixed_overflow, "over": int(over),
           "fixed_overflow": fixed_overflow,
           "fixed_over": max(int(fixed) - int(limit), 0), "kept": len(kept), "dropped": len(dropped),
           "status": status}
    if window is not None:
        out["window"] = int(window)
        out["profile"] = profile
    return out
