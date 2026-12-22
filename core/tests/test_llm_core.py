# llm.py 单元测试：ToolCall.args() 解析、LLMError 字段、LLMResult 字段、
# model_errors.classify() 分类逻辑、llm_json.extract/parse_pseudo_calls。
# 跑：uv run pytest tests/test_llm_core.py
from __future__ import annotations

import json

import pytest

from pam.model.inline_calls import parse_pseudo_calls
from pam.model.llm import LLMError, LLMResult, ToolCall
from pam.model.llm_json import extract
from pam.model.model_errors import KINDS, classify, explain


# ---------- ToolCall ----------

def test_tool_call_fields():
    tc = ToolCall(id="c1", name="memory.note", arguments='{"text": "hello"}')
    assert tc.id == "c1" and tc.name == "memory.note"


def test_tool_call_args_valid_json():
    tc = ToolCall(id="x", name="foo", arguments='{"key": 1}')
    assert tc.args() == {"key": 1}


def test_tool_call_args_bad_json_returns_raw():
    tc = ToolCall(id="x", name="foo", arguments="not json")
    d = tc.args()
    assert "_raw" in d and d["_raw"] == "not json"


def test_tool_call_args_empty_returns_empty_dict():
    tc = ToolCall(id="x", name="foo", arguments="")
    assert tc.args() == {}


def test_tool_call_args_json_array_wraps():
    tc = ToolCall(id="x", name="foo", arguments='["a","b"]')
    d = tc.args()
    assert "_value" in d and d["_value"] == ["a", "b"]


def test_tool_call_args_nested():
    tc = ToolCall(id="x", name="foo", arguments='{"nested": {"a": 1}}')
    assert tc.args()["nested"] == {"a": 1}


# ---------- LLMResult ----------

def test_llm_result_defaults():
    r = LLMResult()
    assert r.text == "" and r.tool_calls == [] and r.model == ""
    assert r.usage == {} and r.finish_reason is None and r.provider == ""
    assert r.from_reasoning is False


def test_llm_result_with_values():
    r = LLMResult(text="hi", model="gpt-4", usage={"prompt_tokens": 10}, finish_reason="stop")
    assert r.text == "hi" and r.model == "gpt-4" and r.finish_reason == "stop"


# ---------- LLMError ----------

def test_llm_error_basic():
    e = LLMError("连不上", status=503)
    assert str(e) == "连不上" and e.status == 503
    assert e.kind in KINDS


def test_llm_error_kind_inferred_from_status():
    e = LLMError("quota exceeded", status=402)
    assert e.kind == "quota"


def test_llm_error_kind_inferred_from_text():
    e = LLMError("invalid_api_key", status=401)
    assert e.kind == "auth"


def test_llm_error_cool_default_none():
    e = LLMError("err")
    assert e.cool is None


def test_llm_error_foreign_false_for_empty_host():
    e = LLMError("err", host="")
    assert e.foreign is False


# ---------- model_errors.classify ----------

def test_classify_region():
    assert classify(None, "unsupported_country_region") == "region"


def test_classify_quota():
    assert classify(402, "") == "quota"
    assert classify(None, "insufficient_quota exceeded") == "quota"


def test_classify_auth_by_status():
    assert classify(401, "") == "auth"


def test_classify_auth_by_text():
    assert classify(None, "invalid_api_key please check") == "auth"


def test_classify_forbidden():
    assert classify(403, "some other error") == "forbidden"


def test_classify_rate_limit():
    assert classify(429, "") == "rate"
    assert classify(None, "rate_limited too many requests") == "rate"


def test_classify_model_not_found():
    assert classify(404, "") == "address"
    assert classify(None, "model not found please check") == "model"


def test_classify_timeout():
    assert classify(408, "") == "timeout"
    assert classify(504, "") == "timeout"


def test_classify_upstream():
    assert classify(500, "") == "upstream"
    assert classify(503, "") == "upstream"


def test_classify_bad_request():
    assert classify(400, "") == "bad_request"


def test_classify_unknown():
    assert classify(None, "") == "unknown"


def test_classify_connect_by_text():
    assert classify(None, "connecterror connection refused") == "connect"


def test_classify_timeout_by_text():
    assert classify(None, "readtimeout timed out") == "timeout"


def test_classify_config():
    assert classify(None, "没有 provider 配置") == "config"


def test_all_kinds_covered():
    # KINDS 里的每个 kind 都在 MESSAGES 里
    from pam.model.model_errors import MESSAGES
    for k in KINDS:
        if k in ("connect",):
            continue  # connect 有 connect_foreign/connect_proxied 变体
        assert k in MESSAGES, f"kind={k!r} 缺 message"


# ---------- explain ----------

def test_explain_none_error():
    r = explain(None)
    assert r["kind"] == "unknown" and r["detail"] == ""


def test_explain_string_error():
    r = explain("invalid_api_key test error")
    assert r["kind"] == "auth" and "invalid_api_key" in r["detail"]


def test_explain_llm_error():
    e = LLMError("quota exceeded", status=402)
    r = explain(e)
    assert r["kind"] == "quota"


def test_explain_has_message_and_detail():
    r = explain("rate_limited error 429")
    assert r.get("message") and r.get("detail")


# ---------- llm_json.extract（旧 extract_json 的样例搬到这里） ----------

def test_extract_json_plain():
    r = extract('{"key": "value"}')
    assert r == {"key": "value"}


def test_extract_json_code_block():
    r = extract("```json\n{\"a\": 1}\n```")
    assert r == {"a": 1}


def test_extract_json_text_before():
    r = extract('Sure! {"x": 99}')
    assert r == {"x": 99}


def test_extract_json_empty_is_none():
    assert extract("") is None


def test_extract_json_invalid_is_none():
    assert extract("not json at all") is None


# ---------- parse_pseudo_calls ----------

def test_parse_pseudo_calls_basic():
    text = '<tool_call>{"name":"file.read","arguments":{"path":"a.txt"}}</tool_call>'
    calls = parse_pseudo_calls(text)
    assert len(calls) == 1
    name, args = calls[0]
    assert name == "file.read" and args.get("path") == "a.txt"


def test_parse_pseudo_calls_empty():
    calls = parse_pseudo_calls("plain text no calls")
    assert calls == []


def test_parse_pseudo_calls_function_xml():
    text = '<function=memory.note><parameter=text>hello</parameter></function>'
    calls = parse_pseudo_calls(text)
    assert len(calls) == 1 and calls[0][0] == "memory.note"
