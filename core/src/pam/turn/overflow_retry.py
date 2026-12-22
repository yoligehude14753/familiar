"""上下文超长兜底与助手消息用量（设计稿 docs/design/context-budget.md §5.2、§8.2）。

聊天类调用撞「上下文超长」时 llm 直接抛 LLMError(kind="context")：本回合强制压缩一次再重试一次，
仍超长就把原错误交给回合原有的失败处理。每个回合最多兜底一次，避免压缩→超长→压缩的循环。
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from ..model.llm import LLMError

# 回合 state 里记「本回合已兜底过」的键
OVERFLOW_RETRIED_KEY = "overflow_retried"


def is_context_overflow(error: BaseException) -> bool:
    return isinstance(error, LLMError) and error.kind == "context"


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
        if not is_context_overflow(error) or state.get(OVERFLOW_RETRIED_KEY):
            raise
        state[OVERFLOW_RETRIED_KEY] = True
        original_error = error
    try:
        await compact()
    except Exception as compaction_error:  # —— 压缩自身失败不改变「这轮超长」的结论
        raise original_error from compaction_error
    try:
        return await step_call()
    except LLMError as retry_error:
        if is_context_overflow(retry_error):
            raise original_error from retry_error
        raise


def usage_meta(result: Any) -> dict:
    """助手消息 meta["usage"]：本次调用的 prompt / completion token 数与实际答话的模型。"""
    usage = getattr(result, "usage", None) or {}
    model = getattr(result, "model", None) or usage.get("model")
    return {"prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"), "model": model or None}
