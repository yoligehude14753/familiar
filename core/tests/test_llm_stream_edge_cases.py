# G5b：llm.py 全文精读后的修复——并行工具调用同 index、200 + error 整块、空流、非对象帧、chat_json 多段内容、续写用量
import json

import httpx
import pytest

from pam.conf.config import Provider, load_config
from pam.model import llm as llm_mod
from pam.model.llm import LLMClient, LLMError, LLMResult, StreamAccumulator

from test_llm_events import ch, sse


@pytest.fixture
def cfg(tmp_path):
    c = load_config(tmp_path)
    tok = tmp_path / "tok"
    tok.write_text("secret")
    c.providers = [Provider("relay", "http://relay/v1", tok, ["*"])]
    c.max_retries = 0
    c.fallback = []
    c.probe_ttl_s = 0
    return c


def _tc(index, id=None, name=None, args=""):
    d = {"index": index, "function": {"arguments": args}}
    if id:
        d["id"] = id
    if name:
        d["function"]["name"] = name
    return ch({"tool_calls": [d]})


def test_parallel_calls_all_on_index_zero_stay_separate():
    acc = StreamAccumulator()
    acc.feed(_tc(0, "a", "web_search", '{"q":"x"}'))
    acc.feed(_tc(0, "b", "list_tasks", "{}"))
    acc.feed(_tc(0, "c", "note", '{"t":'))
    acc.feed(_tc(0, None, None, '"y"}'))  # 没带 id 的后续增量归给最后一个
    r = acc.result()
    assert [(c.id, c.name, c.args()) for c in r.tool_calls] == [("a", "web_search", {"q": "x"}), ("b", "list_tasks", {}), ("c", "note", {"t": "y"})]


def test_normal_split_calls_unchanged():
    acc = StreamAccumulator()
    acc.feed(_tc(0, "a", "f", ""))
    acc.feed(_tc(0, None, None, '{"k":1}'))
    acc.feed(_tc(1, "b", "g", "{}"))
    assert [(c.id, c.args()) for c in acc.result().tool_calls] == [("a", {"k": 1}), ("b", {})]


async def _chat(cfg, handler):
    return await LLMClient(cfg, transport=httpx.MockTransport(handler)).chat([{"role": "user", "content": "hi"}])


@pytest.mark.parametrize("old_window,replace", [(32768, False), (4096, False), (4096, True)])
async def test_success_usage_only_updates_the_actual_backend(cfg, old_window, replace):
    from pam.model import model_profile

    a = Provider("a", "http://a/v1", engine_ctx=old_window)
    b = Provider("b", "http://b/v1", engine_ctx=8192)
    cfg.providers = [a, b]
    model = cfg.model_for("chat")

    def reply(req):
        assert req.url.host == "a"
        if replace:
            cfg.providers[0] = Provider("a", "http://replacement/v1", engine_ctx=4096)
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=sse(ch({"content": "好"}, "stop", {"prompt_tokens": 12000})))

    client = LLMClient(cfg, transport=httpx.MockTransport(reply))
    try:
        result = await client.chat([{"role": "user", "content": "hi"}], role="chat")
        assert result.provider == "a"
        assert b.engine_ctx == 8192
        assert cfg.providers[0].engine_ctx == (4096 if replace else max(old_window, 12000))
        assert model_profile.context_window(cfg, model, client.learned_ctx(model)) == (4096 if replace else 8192)
        if replace:
            assert client.learned_ctx(model) is None
    finally:
        await client.aclose()


async def test_200_json_error_is_a_failure_not_an_empty_reply(cfg):
    def handler(req):
        return httpx.Response(200, json={"error": {"message": "insufficient_quota"}})

    with pytest.raises(LLMError) as ei:
        await _chat(cfg, handler)
    assert "stream error" in str(ei.value) and ei.value.kind == "quota"


async def test_non_object_json_body_is_a_failure(cfg):
    with pytest.raises(LLMError) as ei:
        await _chat(cfg, lambda req: httpx.Response(200, json=[1, 2]))
    assert ei.value.kind == "upstream_bad_body"


async def test_empty_stream_without_finish_is_a_failure_then_retries(cfg):
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch(choices=False)))

    cfg.max_retries = 1
    with pytest.raises(LLMError) as ei:
        await _chat(cfg, handler)
    assert ei.value.kind == "upstream_bad_body" and len(calls) == 2


async def test_empty_reply_with_finish_stop_is_still_ok(cfg):
    r = await _chat(cfg, lambda req: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({}, "stop"), "[DONE]")))
    assert r.text == "" and r.finish_reason == "stop"


async def test_non_dict_frames_are_ignored(cfg):
    body = sse("123", '"ok"', "[]", ch({"content": "好"}, "stop"), "[DONE]")
    r = await _chat(cfg, lambda req: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body))
    assert r.text == "好"


async def test_chat_json_accepts_multipart_first_message(cfg):
    seen = {}

    def handler(req):
        seen["m"] = json.loads(req.content)["messages"]
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": '{"a": 1}'}, "stop"), "[DONE]"))

    msgs = [{"role": "user", "content": [{"type": "text", "text": "看图"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}]}]
    out = await LLMClient(cfg, transport=httpx.MockTransport(handler)).chat_json(msgs, role="pipeline")
    assert out == {"a": 1}
    assert seen["m"][0]["content"][0]["text"].startswith("看图") and "合法 JSON" in seen["m"][0]["content"][0]["text"]
    assert "合法 JSON" not in json.dumps(msgs, ensure_ascii=False)  # 不改调用方的消息


async def test_cut_continue_dropped_still_counts_tokens(cfg, monkeypatch):
    llm = LLMClient(cfg)
    res = LLMResult(text="第一行\n第二行半截而没有", finish_reason="stop", usage={"prompt_tokens": 10, "completion_tokens": 5})
    nxt = LLMResult(text="", usage={"prompt_tokens": 12, "completion_tokens": 3})

    async def fake_once(*a, **k):
        return nxt

    monkeypatch.setattr(llm, "_once", fake_once)
    monkeypatch.setattr("pam.base.cutoff.looks_cut", lambda t: "mid_line")
    prov = cfg.providers[0]
    out = await llm._continue_cut("chat", prov, False, "m", [{"role": "user", "content": "x"}], None, lambda t: None, None, None, None, None, None, res)
    assert out.text == res.text and out.usage == {"prompt_tokens": 22, "completion_tokens": 8}


def test_account_fills_missing_completion_tokens(cfg):
    got = []

    class U:
        def record(self, sid, kind, mdl, usage, bg, pre=False, **meta):
            got.append((usage, meta.get("estimated")))

        def bg_filter(self, m):
            return m, None, None

    llm = LLMClient(cfg, usage=U())
    llm._account(cfg.providers[0], "m", "chat", False, usage={"prompt_tokens": 50}, sent=[{"role": "user", "content": "x"}], out="这是一段已经收到的输出文字" * 5)
    assert got[0][0]["prompt_tokens"] == 50 and got[0][0]["completion_tokens"] > 0 and got[0][1] is True


async def test_chat_json_empty_messages_and_string_content_unchanged(cfg):
    seen = []

    def handler(req):
        seen.append(json.loads(req.content)["messages"])
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": '{"ok": true}'}, "stop"), "[DONE]"))

    llm = LLMClient(cfg, transport=httpx.MockTransport(handler))
    assert await llm.chat_json([], role="pipeline") == {"ok": True}
    assert await llm.chat_json([{"role": "user", "content": "问"}], role="pipeline") == {"ok": True}
    assert seen[0][0]["content"].startswith("只输出") and seen[1][0]["content"].startswith("问\n\n只输出")


def test_account_keeps_full_upstream_usage_untouched(cfg):
    got = []

    class U:
        def record(self, sid, kind, mdl, usage, bg, pre=False, **meta):
            got.append((dict(usage), meta.get("estimated")))

        def bg_filter(self, m):
            return m, None, None

    llm = LLMClient(cfg, usage=U())
    llm._account(cfg.providers[0], "m", "chat", False, usage={"prompt_tokens": 50, "completion_tokens": 7}, out="很长的输出" * 20)
    llm._account(cfg.providers[0], "m", "chat", False, usage={"prompt_tokens": 50}, out="")  # 没有收到字：不凭空估
    assert got[0] == ({"prompt_tokens": 50, "completion_tokens": 7}, False) and got[1][0] == {"prompt_tokens": 50} and got[1][1] is False


async def test_cut_continue_accepted_merges_usage(cfg, monkeypatch):
    llm = LLMClient(cfg)
    res = LLMResult(text="第一行\n第二行半截而没有", finish_reason="stop", usage={"prompt_tokens": 10, "completion_tokens": 5})

    async def fake_once(base, token, mdl, more, tools, jcb, *a, **k):
        await jcb("第二行半截而没有写完。")
        return LLMResult(text="第二行半截而没有写完。", finish_reason="stop", usage={"prompt_tokens": 12, "completion_tokens": 3})

    monkeypatch.setattr(llm, "_once", fake_once)
    monkeypatch.setattr("pam.base.cutoff.looks_cut", lambda t: "mid_line" if "写完" not in t else None)
    sent = []

    async def cb(t):
        sent.append(t)

    out = await llm._continue_cut("chat", cfg.providers[0], False, "m", [{"role": "user", "content": "x"}], None, cb, None, None, None, None, None, res)
    assert out.usage == {"prompt_tokens": 22, "completion_tokens": 8} and "写完" in out.text
