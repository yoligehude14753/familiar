# T-165 模型已经流出半段后断流：能重试或切来源的带着已写的接着出，不整轮报错；接上的那次从头重抄的部分去掉。
# 用法：cd core && uv run pytest tests/test_stream_resume.py
from __future__ import annotations

import json

import httpx
import pytest

from pam.conf.config import Provider, load_config
from pam.model.llm import LLMClient, LLMError


def sse(*chunks) -> bytes:
    return "".join("data: " + (c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)) + "\n\n" for c in chunks).encode()


def ch(delta, finish=None):
    return {"model": "m", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


class Broken(httpx.AsyncByteStream):
    """先流出一段正文，然后连接断掉。"""

    def __init__(self, text: str):
        self.text = text

    async def __aiter__(self):
        yield sse(ch({"content": self.text}))
        raise httpx.ReadError("peer closed connection without sending complete message body")


def ok(text: str) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": text}), ch({}, "stop"), "[DONE]"))


class RecordingUsage:
    def __init__(self):
        self.rows = []

    def record(self, source, kind, model, usage, bg, preempted=False, **meta):
        self.rows.append({"source": source, "kind": kind, "model": model, "usage": dict(usage or {}), "bg": bg,
                          "preempted": preempted, **meta})
        return len(self.rows)

    def bg_filter(self, models):
        return models, None, None


@pytest.fixture
def cfg(tmp_path):
    c = load_config(tmp_path)
    c.providers = [Provider("local", "http://local/v1", None, ["*"])]
    c.max_retries = 1
    c.probe_ttl_s = 0
    c.strip_meta_preamble = False
    return c


@pytest.mark.parametrize("more", ["然后去灵隐寺。", "我们先去西湖，然后去灵隐寺。"])  # 直接接着写 / 从头重抄一遍
async def test_resumes_on_same_source_after_break(cfg, more):
    seen, got = [], []

    def h(req):
        seen.append(json.loads(req.content))
        if len(seen) == 1:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Broken("我们先去西湖，"))
        return ok(more)

    r = await LLMClient(cfg, transport=httpx.MockTransport(h)).chat([{"role": "user", "content": "排个行程"}], role="chat", on_text=got.append)
    assert r.text == "我们先去西湖，然后去灵隐寺。" and "".join(got) == r.text
    assert len(seen) == 2
    tail = seen[1]["messages"][-2:]
    assert tail[0] == {"role": "assistant", "content": "我们先去西湖，"} and tail[1]["role"] == "user" and "停了" in tail[1]["content"]


async def test_resumes_on_next_source(cfg):
    cfg.max_retries = 0
    cfg.providers = [Provider("a", "http://a/v1", None, ["*"]), Provider("b", "http://b/v1", None, ["*"])]
    hosts, got = [], []

    def h(req):
        hosts.append(req.url.host)
        if req.url.host == "a":
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Broken("第一段，" if len(hosts) == 1 else ""))
        return ok("第二段。")

    r = await LLMClient(cfg, transport=httpx.MockTransport(h)).chat([{"role": "user", "content": "x"}], role="chat", on_text=got.append)
    assert r.text == "第一段，第二段。" and "".join(got) == r.text and hosts[-1] == "b"


async def test_no_retry_left_still_errors(cfg):
    cfg.max_retries = 0

    def h(req):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Broken("半段"))

    with pytest.raises(LLMError):
        await LLMClient(cfg, transport=httpx.MockTransport(h)).chat([{"role": "user", "content": "x"}], role="chat", on_text=lambda t: None)


@pytest.mark.parametrize(
    ("chunk", "has_output"),
    [
        (ch({"content": "半截正文"}), True),
        (ch({"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "write_file", "arguments": '{"path": "a.txt", "content": '}}]}), False),
        (ch({"reasoning_content": "只想了半截"}), False),
    ],
    ids=["partial-text", "truncated-tool-json", "reasoning-only"],
)
async def test_normal_eof_without_done_or_finish_reason_is_a_failed_stream(cfg, chunk, has_output):
    cfg.max_retries = 0
    usage = RecordingUsage()
    calls = []

    def h(req):
        calls.append(1)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(chunk))

    llm = LLMClient(cfg, transport=httpx.MockTransport(h), usage=usage)
    got = []
    with pytest.raises(LLMError):
        await llm.chat([{"role": "user", "content": "x"}], role="chat", on_text=got.append)
    assert len(calls) == 1
    assert "chat" not in llm.served and llm.served_chat() is None
    assert [row["status"] for row in usage.rows] == ["failed"]
    row = usage.rows[0]
    assert row["estimated"] is True and row["usage"]["prompt_tokens"] > 0
    assert (row["usage"]["completion_tokens"] > 0) is has_output
    assert "".join(got) == ("半截正文" if has_output else "")


async def test_normal_eof_resumes_on_retry_and_keeps_prefix_once(cfg):
    cfg.max_retries = 1
    usage = RecordingUsage()
    seen, got = [], []

    def h(req):
        seen.append(json.loads(req.content))
        if len(seen) == 1:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "第一段，"})))
        return ok("第一段，第二段。")  # 重试从头重抄前缀，也只接后半段

    llm = LLMClient(cfg, transport=httpx.MockTransport(h), usage=usage)
    r = await llm.chat([{"role": "user", "content": "排个行程"}], role="chat", on_text=got.append)
    assert r.text == "第一段，第二段。" and "".join(got) == r.text
    assert len(seen) == 2
    assert sum(piece.count("第一段，") for piece in got) == 1
    assert r.text.count("第一段，") == 1
    tail = seen[1]["messages"][-2:]
    assert tail[0] == {"role": "assistant", "content": "第一段，"} and tail[1]["role"] == "user" and "停了" in tail[1]["content"]
    assert [row["status"] for row in usage.rows] == ["failed", "ok"]
    assert usage.rows[0]["estimated"] is True


@pytest.mark.parametrize(
    ("body", "finish_reason"),
    [
        (sse(ch({"content": "完整。"}), "[DONE]"), None),
        (sse(ch({"content": "完整。"}, "stop")), "stop"),
    ],
    ids=["done-only", "finish-only"],
)
async def test_single_end_marker_still_succeeds(cfg, body, finish_reason):
    seen = []

    def h(req):
        seen.append(1)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    llm = LLMClient(cfg, transport=httpx.MockTransport(h))
    r = await llm.chat([{"role": "user", "content": "x"}], role="chat")
    assert r.text == "完整。" and r.finish_reason == finish_reason
    assert len(seen) == 1 and llm.served["chat"][1] == "local"


async def test_empty_stream_and_whole_json_body_remain_compatible(cfg):
    cfg.max_retries = 0
    empty = httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse({"choices": []}))
    with pytest.raises(LLMError) as ei:
        await LLMClient(cfg, transport=httpx.MockTransport(lambda req: empty)).chat([{"role": "user", "content": "x"}], role="chat")
    assert ei.value.kind == "upstream_bad_body"

    whole = httpx.Response(200, json={"model": "m", "choices": [{"index": 0, "message": {"role": "assistant", "content": "整块。"}, "finish_reason": "stop"}]})
    r = await LLMClient(cfg, transport=httpx.MockTransport(lambda req: whole)).chat([{"role": "user", "content": "x"}], role="chat")
    assert r.text == "整块。" and r.finish_reason == "stop"
