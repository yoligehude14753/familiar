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
