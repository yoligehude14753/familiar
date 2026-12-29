# 回复停在半截的续写兜底（bugs-0.3.9.2 K6）：pam.cutoff 的判据与拼接，LLMClient.chat 在 finish_reason=stop 但正文停在半行时带上已写的整行续写。
import copy
import json

import httpx
import pytest

from pam.base import cutoff, design
from pam.conf.config import Provider, load_config
from pam.model.llm import LLMClient

SQ = "\n".join(f"{i}² = {i * i}" for i in range(1, 13))


@pytest.mark.parametrize("text,why", [
    (SQ + "\n13² =", "open_end"),
    (SQ + "\n25² = 6", "partial_value"),
    (SQ + "\n20²", "open_end"),
    ("7×8 = 5", "partial_value"),
    ("12 + 30 = 4", "partial_value"),
    ("我先用 exec 算一下：", "open_end"),
    ("结果如下，", "open_end"),
    ("```python\nprint(1)\n", "code_fence"),
    ("要点：\n1. 先备份\n2.", "bare_item"),
    ("清单\n- 牛奶\n-", "bare_item"),
])
def test_looks_cut_flags_half_lines(text, why):
    assert cutoff.looks_cut(text) == why


@pytest.mark.parametrize("text", [
    SQ, SQ + "\n13² = 169", "好的", "今天先这样吧", "7×8 = 56", "100 - 1 = 99", "好的！\n[[soul:happy]]",
    "看看 <tool_call>{\"name\": \"x\"}", "```\ncode\n```", "", "a -- b", "**加粗**", "E = mc²",
])
def test_looks_cut_leaves_finished_replies(text):
    assert cutoff.looks_cut(text) is None


def _feed(done: str, pieces: list[str]) -> tuple[str, str, bool]:
    j = cutoff.Joiner(done)
    out = "".join(x for p in pieces if (x := j.feed(p)))
    tail, dropped = j.finish()
    return out + tail, j.out, dropped


def test_joiner_continues_after_operator_with_space():
    out, joined, dropped = _feed(SQ + "\n13² =", ["169", "\n14² = 196"])
    assert out == " 169\n14² = 196" and joined == out and not dropped


def test_joiner_strips_restart_from_the_top():
    done = SQ + "\n13² ="
    out, _, dropped = _feed(done, [done[:5], done[5:], " 169\n14² = 196"])
    assert out == " 169\n14² = 196" and not dropped


def test_joiner_drops_rewrite_in_other_words_and_pure_copy():
    done = SQ + "\n13² ="
    assert _feed(done, [SQ[:20] + "（重新写）"])[2] is True
    assert _feed(done, [done[:30]])[2] is True
    assert _feed(done, ["   "])[2] is True


def test_joiner_waits_for_short_pieces_before_overlap():
    out, _, _ = _feed(SQ + "\n13² =", ["1", "3", "² =", " 169\n14² = 196"])
    assert out == " 169\n14² = 196"


def test_joiner_removes_overlap_with_the_tail():
    out, _, _ = _feed("我们先去西湖，然后再去灵隐", ["然后再去灵隐寺，最后去河坊街。"])
    assert out == "寺，最后去河坊街。"


def sse(*chunks) -> bytes:
    return "".join("data: " + (c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)) + "\n\n" for c in chunks).encode()


def ch(delta, finish=None):
    return {"model": "m", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


@pytest.fixture
def cfg(tmp_path):
    c = load_config(tmp_path)
    c.providers = [Provider("local", "http://local/v1", None, ["*"])]
    c.max_retries = 0
    c.probe_ttl_s = 0
    c.strip_meta_preamble = False
    return c


def engine(replies: list[tuple[str, str]], seen: list[dict]):
    def h(req):
        body = json.loads(req.content)
        seen.append(body)
        text, fin = replies[min(len(seen) - 1, len(replies) - 1)]
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=sse(ch({"content": text}), ch({}, fin), "[DONE]"))
    return h


@pytest.mark.parametrize("more", ["13² = 169\n", "169\n"])  # 从半行开头重写 / 直接接着写
async def test_chat_continues_a_half_line_once_and_streams_the_rest(cfg, more):
    seen, got = [], []
    rest = "\n".join(f"{i}² = {i * i}" for i in range(14, 21))
    llm = LLMClient(cfg, transport=httpx.MockTransport(engine([(SQ + "\n13² =", "stop"), (more + rest, "stop")], seen)))
    r = await llm.chat([{"role": "user", "content": "列平方"}], role="chat", on_text=got.append)
    assert r.text == SQ + "\n13² = 169\n" + rest and "".join(got) == r.text and r.finish_reason == "stop"
    assert len(seen) == 2
    tail = seen[1]["messages"][-2:]
    assert tail[0] == {"role": "assistant", "content": SQ} and tail[1]["role"] == "user" and "停了" in tail[1]["content"]  # 半行不交回去


def cut_policy(monkeypatch, **kv):
    real = design.policy

    def fake(domain):
        p = real(domain)
        if domain == "reply":
            data = copy.deepcopy(p.data)
            data.setdefault("cut_continue", {}).update(kv)
            return design.Policy(domain, data, list(p.sources))
        return p

    monkeypatch.setattr(design, "policy", fake)


async def test_chat_continues_at_most_max_rounds(cfg, monkeypatch):
    seen = []
    llm = LLMClient(cfg, transport=httpx.MockTransport(engine([("1² = 1\n2² =", "stop"), (" 4\n3² =", "stop"), (" 9", "stop")], seen)))
    r = await llm.chat([{"role": "user", "content": "列平方"}], role="chat")
    assert len(seen) == 2 and r.text == "1² = 1\n2² = 4\n3² ="  # 默认只续一次，续完仍是半截也不再续
    cut_policy(monkeypatch, max_rounds=3)
    seen.clear()
    llm = LLMClient(cfg, transport=httpx.MockTransport(engine([("1² = 1\n2² =", "stop"), (" 4\n3² =", "stop"), (" 9", "stop")], seen)))
    r = await llm.chat([{"role": "user", "content": "列平方"}], role="chat")
    assert len(seen) == 3 and r.text == "1² = 1\n2² = 4\n3² = 9"


@pytest.mark.parametrize("role,finish,text", [
    ("memory_writer", "stop", "列表：13² ="),  # 管线角色不续
    ("chat", "length", "13² ="),  # 到上限截断是另一回事（Core 按 length 处理）
    ("chat", "stop", "13² = 169"),  # 写完了
])
async def test_chat_does_not_continue_otherwise(cfg, role, finish, text):
    seen = []
    llm = LLMClient(cfg, transport=httpx.MockTransport(engine([(text, finish), ("不该来", "stop")], seen)))
    r = await llm.chat([{"role": "user", "content": "x"}], role=role)
    assert len(seen) == 1 and r.text == text


async def test_continue_failure_keeps_the_half_reply(cfg):
    seen = []

    def h(req):
        seen.append(1)
        if len(seen) == 1:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "13² ="}), ch({}, "stop"), "[DONE]"))
        return httpx.Response(500, text="boom")

    r = await LLMClient(cfg, transport=httpx.MockTransport(h)).chat([{"role": "user", "content": "x"}], role="chat")
    assert r.text == "13² =" and len(seen) == 2


async def test_continue_can_turn_into_a_tool_call(cfg):
    """「我先用 exec 算一下：」后停下（该调工具却出了 EOS，llama.cpp #19513 同类）：续写那次调了工具，就按工具调用交回。"""
    seen = []

    def h(req):
        seen.append(json.loads(req.content))
        if len(seen) == 1:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "我先用 exec 算一下："}), ch({}, "stop"), "[DONE]"))
        tc = {"tool_calls": [{"index": 0, "id": "c1", "type": "function", "function": {"name": "exec", "arguments": "{\"cmd\": \"seq 3\"}"}}]}
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch(tc), ch({}, "tool_calls"), "[DONE]"))

    tools = [{"type": "function", "function": {"name": "exec", "parameters": {"type": "object"}}}]
    r = await LLMClient(cfg, transport=httpx.MockTransport(h)).chat([{"role": "user", "content": "x"}], role="chat", tools=tools)
    assert r.text == "我先用 exec 算一下：" and [t.name for t in r.tool_calls] == ["exec"] and seen[1]["tools"] == tools


async def test_log_has_no_reply_text(cfg, caplog):
    """core.log 会随问题报告发出：续写的两条警告只记原因和字数，不记回复正文（T-199）。"""
    done = "我家门牌是斑马巷四十二号\n13² ="
    llm = LLMClient(cfg, transport=httpx.MockTransport(engine([(done, "stop"), (done[:12], "stop")], [])))
    with caplog.at_level("WARNING", logger="pam.llm"):
        r = await llm.chat([{"role": "user", "content": "x"}], role="chat")
    assert r.text == done
    logged = "\n".join(x.getMessage() for x in caplog.records)
    assert "停在半截" in logged and "不接" in logged
    assert "斑马" not in logged and "13²" not in logged


async def test_disabled_by_policy(cfg, monkeypatch):
    seen = []
    cut_policy(monkeypatch, enabled=False)
    llm = LLMClient(cfg, transport=httpx.MockTransport(engine([("13² =", "stop"), (" 169", "stop")], seen)))
    r = await llm.chat([{"role": "user", "content": "x"}], role="chat")
    assert len(seen) == 1 and r.text == "13² ="
