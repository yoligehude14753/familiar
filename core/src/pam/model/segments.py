# 按 token 预算分段（docs/design/context-budget.md §7.3）：摘要 / 整理类调用的输入放不下所用模型的 input_max 时分段，不截断（用户 11-25 定）。
# split_by_budget：按顺序把条目装箱，不拆单条；单条本身超预算时按段落 / 行 / 句切开这一条，切到不能再切才截断并记日志。
# run_segments：逐段调用调用方的 run_one，多于一段时交给调用方的 merge 合并（结构化结果可直接拼列表，文字结果可再调一次模型合并）。
from __future__ import annotations

import logging
from typing import Awaitable, Callable, TypeVar

from .tokens import estimate_text_budget

log = logging.getLogger("pam.segments")

ResultT = TypeVar("ResultT")

_SEPARATORS = ("\n\n", "\n", "。", ". ", "！", "？", "; ", "；", " ")


def _split_oversized(text: str, budget_tokens: int) -> list[str]:
    """把超预算的一条按分隔符逐级切开，每片不超过预算；切不开的最后一片截断。"""
    if estimate_text_budget(text) <= budget_tokens:
        return [text]
    for separator in _SEPARATORS:
        if separator not in text:
            continue
        pieces = [piece + separator for piece in text.split(separator)]
        pieces[-1] = pieces[-1][: -len(separator)]
        chunks, current = [], ""
        for piece in pieces:
            if current and estimate_text_budget(current + piece) > budget_tokens:
                chunks.append(current)
                current = ""
            current += piece
        if current:
            chunks.append(current)
        if len(chunks) > 1:
            result: list[str] = []
            for chunk in chunks:
                result.extend(_split_oversized(chunk, budget_tokens))
            return result
    keep_chars = max(1, len(text) * budget_tokens // max(1, estimate_text_budget(text)))
    log.warning("单条内容 %d 字超过预算 %d token 且无法再切分，截断到 %d 字", len(text), budget_tokens, keep_chars)
    return [text[:keep_chars]]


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

