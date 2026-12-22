# 上下文超长兜底（docs/design/context-budget.md §5.2）与助手消息用量 meta（§8.2）。
from types import SimpleNamespace

import pytest

from pam.model.llm import LLMError, LLMResult
from pam.turn.overflow_retry import OVERFLOW_RETRIED_KEY, call_with_overflow_retry, usage_meta


class ScriptedStep:
    """按顺序吐出预设结果的假模型调用：元素是异常就抛，否则返回。"""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.call_count = 0

    async def __call__(self):
        self.call_count += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class CountingCompact:
    def __init__(self, error: BaseException | None = None):
        self.call_count = 0
        self.error = error

    async def __call__(self):
        self.call_count += 1
        if self.error:
            raise self.error


def context_error(message="context length exceeded"):
    return LLMError(message, 400, kind="context")


async def test_context_error_compacts_once_then_retry_succeeds():
    step_call, compact, turn_state = ScriptedStep(context_error(), "答复"), CountingCompact(), {}
    assert await call_with_overflow_retry(step_call, compact, state=turn_state) == "答复"
    assert step_call.call_count == 2
    assert compact.call_count == 1
    assert turn_state[OVERFLOW_RETRIED_KEY] is True


async def test_second_context_error_raises_original():
    first_error, second_error = context_error("第一次"), context_error("第二次")
    step_call, compact = ScriptedStep(first_error, second_error), CountingCompact()
    with pytest.raises(LLMError) as raised:
        await call_with_overflow_retry(step_call, compact, state={})
    assert raised.value is first_error
    assert raised.value.__cause__ is second_error
    assert compact.call_count == 1
    assert step_call.call_count == 2


async def test_same_turn_second_overflow_not_retried():
    turn_state = {}
    first_step = ScriptedStep(context_error(), "第一步答复")
    compact = CountingCompact()
    assert await call_with_overflow_retry(first_step, compact, state=turn_state) == "第一步答复"
    later_error = context_error("同回合后一步")
    later_step = ScriptedStep(later_error)
    with pytest.raises(LLMError) as raised:
        await call_with_overflow_retry(later_step, compact, state=turn_state)
    assert raised.value is later_error
    assert compact.call_count == 1
    assert later_step.call_count == 1


async def test_non_context_error_does_not_compact():
    auth_error = LLMError("unauthorized", 401, kind="auth")
    step_call, compact, turn_state = ScriptedStep(auth_error), CountingCompact(), {}
    with pytest.raises(LLMError) as raised:
        await call_with_overflow_retry(step_call, compact, state=turn_state)
    assert raised.value is auth_error
    assert compact.call_count == 0
    assert OVERFLOW_RETRIED_KEY not in turn_state

    plain_step = ScriptedStep(ValueError("不是模型错误"))
    with pytest.raises(ValueError):
        await call_with_overflow_retry(plain_step, compact, state=turn_state)
    assert compact.call_count == 0


async def test_retry_with_other_error_raises_that_error():
    auth_error = LLMError("unauthorized", 401, kind="auth")
    step_call, compact = ScriptedStep(context_error(), auth_error), CountingCompact()
    with pytest.raises(LLMError) as raised:
        await call_with_overflow_retry(step_call, compact, state={})
    assert raised.value is auth_error


async def test_compaction_failure_raises_original():
    original_error = context_error()
    step_call, compact = ScriptedStep(original_error), CountingCompact(error=RuntimeError("压缩失败"))
    with pytest.raises(LLMError) as raised:
        await call_with_overflow_retry(step_call, compact, state={})
    assert raised.value is original_error
    assert step_call.call_count == 1


def test_usage_meta_model_from_result_field():
    result = LLMResult(text="好", model="qwen-max", usage={"prompt_tokens": 1200, "completion_tokens": 80, "model": "ignored"})
    assert usage_meta(result) == {"prompt_tokens": 1200, "completion_tokens": 80, "model": "qwen-max"}


def test_usage_meta_model_from_usage_dict():
    result = LLMResult(text="好", usage={"prompt_tokens": 50, "completion_tokens": 7, "model": "deepseek-chat"})
    assert usage_meta(result) == {"prompt_tokens": 50, "completion_tokens": 7, "model": "deepseek-chat"}


def test_usage_meta_missing_fields():
    assert usage_meta(SimpleNamespace(usage=None)) == {"prompt_tokens": None, "completion_tokens": None, "model": None}
