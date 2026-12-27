# W3-T5：DeepSeek / Qwen 角色与折叠兼容（标准角色、单 system、不出现 developer、标签保留、连续 user 回退、
# 系统提示并入、DS reasoning_content 交回、Qwen <think> / 内嵌工具调用解析）。
from __future__ import annotations

import json
import types

import httpx
import pytest

from pam.conf.config import PLATFORM, Provider, load_config
from pam.model import llm_kinds, system_fold, thinking
from pam.model.llm import LLMClient, LLMResult
from pam.model.model_sources import chat_provider_caps
from pam.turn.turn_prompt import with_turn_context
from pam.turn.turn_tools import convert_pseudo_calls
from pam.model.inline_calls import InlineCalls


def sse(*chunks) -> bytes:
    body = ""
    for c in chunks:
        body += "data: " + (c if isinstance(c, str) else json.dumps(c)) + "\n\n"
    return body.encode()


def ch(delta=None, finish=None):
    return {"model": "m", "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}]}


@pytest.fixture
def cfg(tmp_path):
    c = load_config(tmp_path)
    c.providers = [Provider("p", "https://api.deepseek.com/v1", None, ["*"])]
    c.max_retries = 0
    c.fallback = []
    c.probe_ttl_s = 0
    return c


def capture(cfg, base_url: str, body_chunks=None):
    bodies = []
    chunks = body_chunks or (ch({"content": "好的"}, "stop"), "[DONE]")

    def handler(req):
        bodies.append(json.loads(req.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(*chunks))

    cfg.providers = [Provider("p", base_url, None, ["*"])]
    llm = LLMClient(cfg, transport=httpx.MockTransport(handler))
    return llm, bodies


def roles(messages):
    return [m.get("role") for m in messages]


def assert_standard_wire_roles(messages):
    assert set(roles(messages)) <= set(llm_kinds.WIRE_ROLES)
    assert "developer" not in roles(messages)


@pytest.mark.parametrize("base_url, model", [
    ("https://api.deepseek.com/v1", "deepseek-chat"),
    ("http://10.0.0.5:8000/v1", "Qwen3-32B"),
])
async def test_deepseek_qwen_wire_roles_single_system_no_developer(cfg, base_url, model):
    llm, bodies = capture(cfg, base_url)
    turn = with_turn_context([{"message_id": "u1", "role": "user", "content": "用户原话", "meta": "{}"}],
                             "u1", "# 本轮上下文\n现在：2026-12-09 09:00")
    msgs = [{"role": "system", "content": "规则"}, *turn]
    await llm.chat(msgs, role="chat", model=model)
    sent = bodies[-1]["messages"]
    assert_standard_wire_roles(sent)
    assert roles(sent).count("system") == 1 and sent[0]["role"] == "system"
    assert any("<turn-context>" in str(m.get("content")) for m in sent[1:])
    assert any("用户原话" in str(m.get("content")) for m in sent[1:])


async def test_system_fold_is_the_only_role_fallback_and_preserves_tags(cfg):
    llm, bodies = capture(cfg, "https://api.deepseek.com/v1")
    cfg.system_fold_pref = {PLATFORM: True}
    turn = with_turn_context([{"message_id": "u1", "role": "user", "content": "用户原话", "meta": "{}"}],
                             "u1", "# 本轮上下文\n现在：09:00", fold=True)
    await llm.chat([{"role": "system", "content": "人设规则"}, *turn], role="chat", model="deepseek-chat")
    sent = bodies[-1]["messages"]
    assert_standard_wire_roles(sent)
    assert roles(sent) == ["user"]
    content = sent[0]["content"]
    assert content.startswith(system_fold.HEAD + "人设规则")
    assert "<turn-context>" in content and content.endswith("用户原话")


async def test_deepseek_reasoning_echo_and_qwen_think_split(cfg):
    msgs = [{"role": "user", "content": "hi"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "x", "arguments": "{}"}}], "_reasoning": "想过"},
            {"role": "tool", "tool_call_id": "c1", "content": "ok"}]
    llm, bodies = capture(cfg, "https://api.deepseek.com/v1")
    await llm.chat(msgs, role="chat", model="deepseek-chat")
    a = next(m for m in bodies[-1]["messages"] if m["role"] == "assistant")
    assert a.get("reasoning_content") == "想过" and "_reasoning" not in a

    qllm, qbodies = capture(cfg, "http://10.0.0.5:8000/v1")
    await qllm.chat(msgs, role="chat", model="Qwen3-32B")
    qa = next(m for m in qbodies[-1]["messages"] if m["role"] == "assistant")
    assert "reasoning_content" not in qa and "_reasoning" not in qa

    # Qwen 正文里的 <think>…</think> 分到思考，回复正文保持干净
    tllm, _ = capture(cfg, "http://10.0.0.5:8000/v1",
                      (ch({"content": "<thi"}), ch({"content": "nk>先想</think>答案"}, "stop"), "[DONE]"))
    r = await tllm.chat([{"role": "user", "content": "hi"}], role="chat", model="Qwen3-32B")
    assert r.text == "答案" and "先想" in (r.reasoning or "")


async def test_fold_turn_context_has_no_consecutive_user_and_user_text_unchanged(app, fake_llm, monkeypatch):
    seen_models = []

    def caps(model="", **kw):
        seen_models.append(model)
        return {"supports_system": True, "supports_consecutive_user": False}

    monkeypatch.setattr(app.model_sources, "chat_provider_caps", caps)
    fake_llm.push("好的。")
    await app.agent.run_turn("用户问好", session_id="main")
    assert seen_models and seen_models[0] == app.cfg.model_for("chat")
    sent = fake_llm.calls[0]["messages"]
    assert_standard_wire_roles(sent)
    assert roles(sent).count("system") == 1
    assert "developer" not in roles(sent)
    assert not any(a["role"] == "user" and b["role"] == "user" for a, b in zip(sent, sent[1:]))
    user_rows = [m for m in sent if m["role"] == "user"]
    assert len(user_rows) == 1
    text = user_rows[0]["content"]
    assert text.startswith("<turn-context>") and text.endswith("用户问好")
    assert "</turn-context>\n\n" in text and "[u" in text


async def test_tool_call_and_result_pairing_stays_intact_for_both_models(app, fake_llm):
    from conftest import tool_call

    fake_llm.push(tool_call("date", action="now"), "好了。")
    await app.agent.run_turn("现在几点", session_id="main")
    for call in fake_llm.calls:
        msgs = call["messages"]
        assert_standard_wire_roles(msgs)
        for i, m in enumerate(msgs):
            if m.get("role") == "tool":
                assert i > 0 and msgs[i - 1]["role"] == "assistant" and msgs[i - 1].get("tool_calls")
                assert m.get("tool_call_id")


def test_qwen_inline_tool_call_parsing_and_text_preserved():
    xml = ("先查一下。\n<tool_call>\n<function=web_search>\n<parameter=query>\n上海天气\n</parameter>\n"
           "</function>\n</tool_call>")
    parsed = InlineCalls.parse(xml)
    assert parsed.calls == [("web_search", {"query": "上海天气"})]
    res = types.SimpleNamespace(text=xml, tool_calls=[])
    convert_pseudo_calls(res, {"web_search"})
    assert [tc.name for tc in res.tool_calls] == ["web_search"]
    assert json.loads(res.tool_calls[0].arguments) == {"query": "上海天气"}
    assert res.text == "先查一下。"


def test_chat_provider_caps_defaults_true_and_reflects_system_fold(cfg):
    assert chat_provider_caps("deepseek-chat", cfg=cfg) == {"supports_system": True, "supports_consecutive_user": True}
    cfg.system_fold_pref = {PLATFORM: True}  # 生产口径：system_fold_pref 按 thinking.pref_key 记
    caps = chat_provider_caps("deepseek-chat", cfg=cfg)
    assert caps["supports_system"] is False and caps["supports_consecutive_user"] is True
    cfg.system_fold_pref = {"deepseek-chat": True}  # 兼容裸模型名
    assert chat_provider_caps("deepseek-chat", cfg=cfg)["supports_system"] is False
    cfg.system_fold_pref = {}
    cfg.model_options = {"deepseek-chat": {"supports_consecutive_user": False, "provider_caps": {"supports_system": False}}}
    assert chat_provider_caps("deepseek-chat", cfg=cfg) == {"supports_system": True, "supports_consecutive_user": True}
    src = {"provider_caps": {"supports_consecutive_user": False}}
    assert chat_provider_caps("src:x", cfg=cfg, source=src)["supports_consecutive_user"] is False
    src = {"capability_checks": [{"id": "system_roles", "state": "fail"},
                                 {"id": "consecutive_user", "state": "fail"}]}
    caps = chat_provider_caps("src:x", cfg=cfg, source=src)
    assert caps == {"supports_system": False, "supports_consecutive_user": False}


def test_standard_wire_roles_and_no_developer():
    assert "developer" not in llm_kinds.WIRE_ROLES
    assert set(llm_kinds.WIRE_ROLES) == {"system", "user", "assistant", "tool"}
    assert llm_kinds.REQUIRES == ("json_schema", "vision", "tools")
    assert llm_kinds.PROVIDER_CAPABILITIES == ("system_roles", "consecutive_user")
    assert not ({"system", "consecutive_user", "system_roles"} & set(llm_kinds.REQUIRES))


@pytest.mark.parametrize("base_url, model", [
    ("https://gateway.example/v1", "deepseek-v4.1-flash-1017"),
    ("http://10.0.0.5:8000/v1", "deepseek-chat"),
])
async def test_deepseek_reasoning_echo_on_non_official_hosts(cfg, base_url, model):
    """非 deepseek.com 官方站 / 自建网关上的 deepseek* 规则也要把同轮工具往来的 reasoning_content 交回。"""
    msgs = [{"role": "user", "content": "hi"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "x", "arguments": "{}"}}],
             "_reasoning": "想过"},
            {"role": "tool", "tool_call_id": "c1", "content": "ok"}]
    llm, bodies = capture(cfg, base_url)
    await llm.chat(msgs, role="chat", model=model)
    a = next(m for m in bodies[-1]["messages"] if m["role"] == "assistant")
    assert a.get("reasoning_content") == "想过" and "_reasoning" not in a


async def test_system_fold_production_pref_folds_turn_context_into_current_user(app, fake_llm):
    """设置 › 模型 打开 system_fold（pref_key 口径）时，Agent 把本轮上下文并进当前 user，不留下连续 user。"""
    app.cfg.system_fold_pref = {PLATFORM: True}
    fake_llm.push("好的。")
    await app.agent.run_turn("用户问好", session_id="main")
    sent = fake_llm.calls[0]["messages"]
    assert roles(sent) == ["system", "user"]
    assert "<turn-context>" in sent[1]["content"] and sent[1]["content"].endswith("用户问好")
