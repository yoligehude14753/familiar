# 按 token 预算分段（docs/design/context-budget.md §7.3）：摘要 / 整理类调用的输入放不下所用模型的 input_max 时分段，不截断（用户 11-25 定）。
# split_by_budget：按顺序把条目装箱，不拆单条；单条本身超预算时按段落 / 行 / 句切开这一条，没有分隔符时逐字切分。
# run_segments：逐段调用调用方的 run_one，多于一段时交给调用方的 merge 合并（结构化结果可直接拼列表，文字结果可再调一次模型合并）。
from __future__ import annotations

from typing import Awaitable, Callable, TypeVar

from .tokens import BUDGET_BYTES_PER_TOKEN, BUDGET_CJK_TOKENS_PER_CHAR, _is_cjk, estimate_text_budget

ResultT = TypeVar("ResultT")

_SEPARATORS = ("\n\n", "\n", "。", ". ", "！", "？", "; ", "；", " ")


def _split_oversized(text: str, budget_tokens: int, level: int = 0) -> list[str]:
    """逐级细分超预算片段。每级只扫描一次各片，最后按字符切分，保留全部原文。"""
    while level < len(_SEPARATORS) and _SEPARATORS[level] not in text:
        level += 1
    if level < len(_SEPARATORS):
        separator = _SEPARATORS[level]
        parts = text.split(separator)
        pieces = (part + separator if i < len(parts) - 1 else part for i, part in enumerate(parts))
    else:
        pieces = iter(text)

    # 与 estimate_text_budget 一致，拼段后再分别取整，避免逐片取整改变切点。
    def cost(size: int, cjk: int) -> int:
        return ((size - 3 * cjk + BUDGET_BYTES_PER_TOKEN - 1) // BUDGET_BYTES_PER_TOKEN
                + int(cjk * BUDGET_CJK_TOKENS_PER_CHAR + 0.5))

    result: list[str] = []
    start = end = size = cjk = 0
    for piece in pieces:
        piece_size = len(piece.encode("utf-8"))
        piece_cjk = sum(1 for char in piece if _is_cjk(char))
        if cost(size + piece_size, cjk + piece_cjk) > budget_tokens:
            if end > start:
                result.append(text[start:end])
                start = end
                size = cjk = 0
            if cost(piece_size, piece_cjk) > budget_tokens:
                if level == len(_SEPARATORS):
                    raise ValueError("单个字符超过 token 预算，无法无损切分")
                result.extend(_split_oversized(piece, budget_tokens, level + 1))
                end += len(piece)
                start = end
                continue
        size += piece_size
        cjk += piece_cjk
        end += len(piece)
    if end > start:
        result.append(text[start:end])
    return result


def split_by_budget(items: list[str], budget_tokens: int) -> list[list[str]]:
    """按顺序装箱：每段估算 token 之和不超过 budget_tokens；放得下时只有一段，原文一个字不动。"""
    if budget_tokens <= 0:
        return [list(items)] if items else []
    segments: list[list[str]] = []
    current: list[str] = []
    current_tokens = 0
    for item in items:
        item_tokens = estimate_text_budget(item)
        if item_tokens > budget_tokens:
            if current:
                segments.append(current)
                current, current_tokens = [], 0
            segments.extend([piece] for piece in _split_oversized(item, budget_tokens))
            continue
        if current and current_tokens + item_tokens > budget_tokens:
            segments.append(current)
            current, current_tokens = [], 0
        current.append(item)
        current_tokens += item_tokens
    if current:
        segments.append(current)
    return segments


async def run_segments(segments: list[list[str]], run_one: Callable[[list[str], int], Awaitable[ResultT]],
                       merge: Callable[[list[ResultT]], Awaitable[ResultT]] | None = None) -> ResultT | None:
    """逐段跑 run_one(段, 段号)；只有一段直接返回它的结果；多段且给了 merge 就合并，没给 merge 返回最后一段的结果。"""
    results: list[ResultT] = []
    for index, segment in enumerate(segments):
        results.append(await run_one(segment, index))
    if not results:
        return None
    if len(results) == 1 or merge is None:
        return results[-1]
    return await merge(results)

