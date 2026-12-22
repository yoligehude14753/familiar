# 超出上下文的识别（docs/design/context-budget.md §8.1）：各家真实报错文字认成 context，鉴权 / 额度 / 限流 / 普通参数错不误判。
# 样例文字照搬 pi（@earendil-works/pi-ai 1.6.0 dist/utils/overflow.js 注释里的各家报错，MIT 许可）。
from __future__ import annotations

import pytest

from pam.model.llm import LLMError
from pam.model.model_errors import classify, explain, is_context_overflow

OVERFLOW_SAMPLES = [
    ("Anthropic", 400, '{"type":"error","error":{"type":"invalid_request_error","message":"prompt is too long: 213462 tokens > 200000 maximum"}}'),
    ("Anthropic 413", 413, '413 {"error":{"type":"request_too_large","message":"Request exceeds the maximum size"}}'),
    ("OpenAI", 400, '{"error":{"message":"Your input exceeds the context window of this model. Please adjust your input and try again."}}'),
    ("OpenAI/LiteLLM", 400, "Requested token count exceeds the model's maximum context length of 131072 tokens"),
    ("LiteLLM 预检", 400, "litellm.ContextWindowExceededError: litellm.BadRequestError: Context Window exceeded for given call."),
    ("OpenAI 兼容", 400, "Input length (265330) exceeds model's maximum context length (262144)."),
    ("Gemini", 400, '{"error":{"code":400,"message":"The input token count (1196265) exceeds the maximum number of tokens allowed (1048575).",'
                    '"status":"INVALID_ARGUMENT"}}'),
    ("Bedrock", 400, "ValidationException: Input is too long for requested model."),
    ("xAI", 400, "This model's maximum prompt length is 131072 but the request contains 537812 tokens."),
    ("Groq", 400, "Please reduce the length of the messages or completion."),
    ("OpenRouter", 400, "This endpoint's maximum context length is 131072 tokens. However, you requested about 200000 tokens."),
    ("OpenRouter/Poolside", 400, "Input length 300000 exceeds the maximum allowed input length of 262144 tokens."),
    ("Together AI", 400, "The input (300000 tokens) is longer than the model's context length (131072 tokens)."),
    ("llama.cpp", 400, '{"error":{"code":400,"message":"the request exceeds the available context size, try increasing it","type":"exceed_context_size_error"}}'),
    ("LM Studio", 400, "The number of tokens to keep from the initial prompt is greater than the context length."),
    ("GitHub Copilot", 400, "prompt token count of 140000 exceeds the limit of 128000"),
    ("MiniMax", 400, "invalid params, context window exceeds limit (2013)"),
    ("Kimi For Coding", 400, "Your request exceeded model token limit: 262144 (requested: 300000)"),
    ("DS4", 400, "Prompt has 70000 tokens, but the configured context size is 65536 tokens"),
    ("Mistral", 400, "Prompt contains 140000 tokens and 0 draft tokens, too large for model with 131072 maximum context length"),
    ("z.ai", 400, '{"error":{"code":"1261","message":"Prompt too long"}}'),
    ("z.ai 国内", 400, '{"error":{"code":"1261","message":"Prompt exceeds max length"}}'),
    ("Ollama", 400, '{"error":"prompt too long; exceeded max context length by 1234 tokens"}'),
    ("DashScope/Qwen", 400, '{"code":"InvalidParameter","message":"<400> InternalError.Algo.InvalidParameter: Range of input length should be [1, 30720]",'
                            '"type":"invalid_parameter_error"}'),
    ("vLLM", 400, "This model's maximum context length is 4096 tokens. However, you requested 5000 tokens."),
    ("通用 context_length_exceeded", 400, '{"error":{"code":"context_length_exceeded","message":"too long"}}'),
    ("llama.cpp n_ctx", 400, "requested tokens (9000) exceed context window of n_ctx 8192"),
    ("中文", 400, "输入内容上下文长度超出模型限制"),
    ("422", 422, "input is too long"),
]


@pytest.mark.parametrize("vendor,status,text", OVERFLOW_SAMPLES, ids=[s[0] for s in OVERFLOW_SAMPLES])
def test_overflow_samples_are_context(vendor, status, text):
    assert classify(status, text) == "context", vendor
    assert is_context_overflow(status, text)


NOT_OVERFLOW_SAMPLES = [
    ("鉴权 401", 401, '{"error":{"message":"Incorrect API key provided","code":"invalid_api_key"}}', "auth"),
    ("Gemini 鉴权 400", 400, "API key not valid. Please pass a valid API key.", "auth"),
    ("Anthropic 鉴权", 401, '{"type":"error","error":{"type":"authentication_error","message":"invalid x-api-key"}}', "auth"),
    ("额度 429", 429, '{"error":{"message":"You exceeded your current quota","code":"insufficient_quota"}}', "quota"),
    ("百炼欠费 400", 400, '{"code":"Arrearage","message":"Access denied, please make sure your account is in good standing."}', "quota"),
    ("限流 429", 429, '{"error":{"message":"Rate limit reached for requests"}}', "rate"),
    ("400 带限流字样", 400, "Rate limit exceeded: too many tokens per minute", "rate"),
    ("Bedrock 限流", 400, "ThrottlingException: Too many tokens, please wait before trying again.", "bad_request"),
    ("普通参数错", 400, "Invalid value for 'temperature': must be between 0 and 2", "bad_request"),
    ("参数名含 context_length", 400, "context_length must be an integer", "bad_request"),
    ("请求数上限", 400, "Request exceeds the maximum number of requests per minute", "bad_request"),
    ("Copilot 宽式收窄", 400, "You have exceeded the limit of 50 requests", "bad_request"),
    ("光秃秃的 413", 413, "Request Entity Too Large", "bad_request"),
    ("图片 413", 413, "image too large", "image"),
    ("500 不算", 500, "context_length_exceeded", "upstream"),
]


@pytest.mark.parametrize("name,status,text,kind", NOT_OVERFLOW_SAMPLES, ids=[s[0] for s in NOT_OVERFLOW_SAMPLES])
def test_non_overflow_not_context(name, status, text, kind):
    assert not is_context_overflow(status, text), name
    assert classify(status, text) == kind, name


def test_no_status_never_context():
    assert classify(None, "prompt is too long: 213462 tokens > 200000 maximum") != "context"


def test_llm_error_kind_and_message():
    e = LLMError('HTTP 400: {"error":"prompt too long; exceeded max context length by 1234 tokens"}', 400)
    assert e.kind == "context" and "长度" in explain(e)["message"]
