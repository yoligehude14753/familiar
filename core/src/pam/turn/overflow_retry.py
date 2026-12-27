"""上下文超长兜底与助手消息用量（设计稿 docs/design/context-budget.md §5.2、§8.2）。

服务商拒绝上下文或本地完整请求放不下时，共用每回合一次的压缩机会。
本地拒发的请求只有在历史确实压缩后才能重新组装。
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from ..model.llm import LLMError

# 回合 state 里记「本回合已兜底过」的键
OVERFLOW_RETRIED_KEY = "overflow_retried"


def _overflow_kind(error: BaseException) -> str | None:
    if not isinstance(error, LLMError):
        return None
    if error.kind in ("context", "too_long"):
        return error.kind
    inner = getattr(error, "inner", None)
    if error.kind == "paid_fallback_needs_ok" and isinstance(inner, LLMError) and inner.kind in ("context", "too_long"):
        return inner.kind
    return None


def is_context_overflow(error: BaseException) -> bool:
    return _overflow_kind(error) is not None


async def call_with_overflow_retry(step_call: Callable[[], Awaitable[Any]], compact: Callable[[], Awaitable[Any]], *,
                                   state: MutableMapping[str, Any]) -> Any:
    """调 step_call()；超长且本回合还没兜底过时，先 compact()（调用方传强制压缩、trigger="overflow"）再调一次。

    压缩失败或第二次仍超长都抛第一次的原错（链上挂着后来的错）；第二次是别的错（如鉴权）就抛那个新错。
    非超长错误原样抛、不压缩。
    重试前 step_call 必须重新组装消息：压缩改的是库里的历史，沿用旧消息列表等于原样再超一次。
    """
    try:
        return await step_call()
    except LLMError as error:
        if not is_context_overflow(error) or state.get(OVERFLOW_RETRIED_KEY) or (state.get("_cur") or {}).get("text"):
            raise
        state[OVERFLOW_RETRIED_KEY] = True
        original_error = error
    try:
        changed = await compact()
    except Exception as compaction_error:  # —— 压缩自身失败不改变「这轮超长」的结论
        raise original_error from compaction_error
    if changed is False or (_overflow_kind(original_error) == "too_long" and changed is not True):
        raise original_error
    try:
        return await step_call()
    except LLMError as retry_error:
        if _overflow_kind(retry_error) == _overflow_kind(original_error):
            raise original_error from retry_error
        raise


def usage_meta(result: Any) -> dict:
    """助手消息 meta["usage"]：本次调用的 prompt / completion token 数与实际答话的模型。"""
    usage = getattr(result, "usage", None) or {}
    model = getattr(result, "model", None) or usage.get("model")
    return {"prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"), "model": model or None}
