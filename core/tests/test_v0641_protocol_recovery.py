"""v0.6.4.1 协议与恢复回归：流式 tool_calls 缺/空 index、<think> 大小写与重试、本地冷启动超时、
source.test 预算、恢复操作 error_detail。"""
from __future__ import annotations

import asyncio

import httpx
import pytest
from aiohttp import web

from pam.conf.config import PLATFORM, Provider, load_config
from pam.model import engines, llm_json, model_gate, recovery, thinking
from pam.model.llm import LLMClient, LLMError, StreamAccumulator
from pam.model.model_sources import _norm_endpoint, test_timeout_s

from test_llm_events import ch
from test_model_sources import KEY_A, FakeOpenAI, add, make_app


@pytest.fixture(name="server")
async def _fake_openai_server():
    fake = FakeOpenAI()
    wa = web.Application()
    wa.router.add_post("/{path}/v1/chat/completions", fake.handle)
    wa.router.add_get("/{path}/v1/models", fake.models)
    runner = web.AppRunner(wa)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    fake.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    yield fake
    await runner.cleanup()


@pytest.fixture(autouse=True)
def _rpc(monkeypatch):
    from pam.app import App

    async def rpc_call(self, method, params):
        from pam.entry.rpc import Rpc

        if not hasattr(self, "_test_rpc"):
            self._test_rpc = Rpc(self, background=lambda c: None)
        return await self._test_rpc.call(method, params)

    monkeypatch.setattr(App, "rpc_call", rpc_call, raising=False)


# ---------- 1. 流式 / 非流式 tool_calls 缺 index、index=null、并行同 index ----------
def test_stream_tool_calls_missing_index_chunked_arguments():
    acc = StreamAccumulator()
    acc.feed(ch({"tool_calls": [{"id": "call_1", "function": {"name": "get_weather", "arguments": '{"city":'}}]}))
    acc.feed(ch({"tool_calls": [{"function": {"arguments": '"上海"}'}}]}))
    assert [(c.id, c.name, c.args()) for c in acc.result().tool_calls] == [("call_1", "get_weather", {"city": "上海"})]


def test_stream_tool_calls_missing_index_and_id_reuses_last_slot_for_chunked_name():
    acc = StreamAccumulator()
    acc.feed(ch({"tool_calls": [{"id": "a", "function": {"name": "get_"}}]}))
    acc.feed(ch({"tool_calls": [{"function": {"name": "weather"}}]}))
    acc.feed(ch({"tool_calls": [{"function": {"arguments": '{"city":"上海"}'}}]}))
    assert [(c.id, c.name, c.args()) for c in acc.result().tool_calls] == [("a", "get_weather", {"city": "上海"})]


def test_stream_tool_calls_null_index_never_typeerrors():
    acc = StreamAccumulator()
    acc.feed(ch({"tool_calls": [{"index": None, "id": "a", "function": {"name": "search", "arguments": '{"q":'}}]}))
    acc.feed(ch({"tool_calls": [{"index": None, "function": {"arguments": '"x"}'}}]}))
    acc.feed(ch({"tool_calls": [{"index": None, "id": "b", "function": {"name": "note", "arguments": "{}"}}]}))
    assert [(c.id, c.name, c.args()) for c in acc.result().tool_calls] == [("a", "search", {"q": "x"}), ("b", "note", {})]


def test_non_streaming_multi_tool_calls_without_index():
    acc = StreamAccumulator()
    acc.feed({"model": "m", "choices": [{"index": 0, "message": {"tool_calls": [
        {"id": "a", "function": {"name": "f", "arguments": '{"k": 1}'}},
        {"id": "b", "function": {"name": "g", "arguments": '{"m": 2}'}},
    ]}, "finish_reason": "tool_calls"}]})
    assert [(c.id, c.name, c.args()) for c in acc.result().tool_calls] == [("a", "f", {"k": 1}), ("b", "g", {"m": 2})]


def test_parallel_tool_calls_same_zero_index_distinct_ids_stay_separate():
    acc = StreamAccumulator()
    acc.feed(ch({"tool_calls": [{"index": 0, "id": "a", "function": {"name": "f", "arguments": '{"q": "x"}'}}]}))
    acc.feed(ch({"tool_calls": [{"index": 0, "id": "b", "function": {"name": "g", "arguments": '{"t":'}}]}))
    acc.feed(ch({"tool_calls": [{"index": 0, "function": {"arguments": '"y"}'}}]}))
    assert [(c.id, c.name, c.args()) for c in acc.result().tool_calls] == [("a", "f", {"q": "x"}), ("b", "g", {"t": "y"})]


# ---------- 2. <think> 大小写 / 跨块；llm_json 不解析思考块里的 JSON ----------
def test_think_stream_filter_case_insensitive_across_chunks_preserves_text_case():
    f = thinking.ThinkStreamFilter()
    vis = th = ""
    for part in ("<THI", "NK>Reason</TH", "INK>Final Answer"):
        v, t = f.feed(part)
        vis, th = vis + v, th + t
    v, t = f.flush()
    assert vis + v == "Final Answer"
    assert th + t == "Reason"

    f2 = thinking.ThinkStreamFilter()
    vis = th = ""
    for part in ("Hello <Think>Mixed", "Case</tHiNk> World"):
        v, t = f2.feed(part)
        vis, th = vis + v, th + t
    v, t = f2.flush()
    assert vis + v == "Hello  World"
    assert th + t == "MixedCase"


def test_think_stream_filter_unicode_lower_expansion_does_not_corrupt_indices():
    f = thinking.ThinkStreamFilter()
    v, t = f.feed("İ<THINK>secret</THINK>ok")
    vf, tf = f.flush()
    assert v + vf == "İok"
    assert t + tf == "secret"

    f2 = thinking.ThinkStreamFilter()
    vis = th = ""
    for part in ("İ<TH", "INK>secret</THI", "NK>ok"):
        v, t = f2.feed(part)
        vis, th = vis + v, th + t
    v, t = f2.flush()
    assert vis + v == "İok"
    assert th + t == "secret"


def test_llm_json_extract_never_parses_json_inside_think_block():
    assert llm_json.extract('<think>{"hidden": 1}</think>') is None
    assert llm_json.extract('<THINK>{"hidden": 1}</THINK>') is None
    assert llm_json.extract('<Think>{"hidden": 1}</tHiNk>') is None
    assert llm_json.extract('<THINK>{"hidden": 1}</THINK>\n{"visible": 2}') == {"visible": 2}


# ---------- 3. <think>-only 触发 THINKING_OFF 重试，并在真实聊天里默认关思考 ----------
class _ThinkOnlyOpenAI:
    def __init__(self):
        self.calls: list[dict] = []
        self.url = ""

    @staticmethod
    def _is_reply(body: dict) -> bool:
        if body.get("tools") or body.get("response_format"):
            return False
        return not any(isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"])
                       for m in body.get("messages") or [])

    def reply_bodies(self) -> list[dict]:
        return [b for b in self.calls if self._is_reply(b)]

    async def models(self, req: web.Request) -> web.Response:
        return web.json_response({"data": [{"id": "think-model", "object": "model", "owned_by": "local"}]})

    async def handle(self, req: web.Request) -> web.Response:
        body = await req.json()
        self.calls.append(body)
        has_img = any(isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"])
                      for m in body.get("messages") or [])
        if has_img:
            msg = {"role": "assistant", "content": "红色"}
        elif body.get("tools"):
            msg = {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "get_weather", "arguments": '{"city": "上海"}'}}]}
        elif body.get("response_format"):
            msg = {"role": "assistant", "content": '{"answer": 42, "unit": "个"}'}
        else:
            off = (body.get("chat_template_kwargs") or {}).get("enable_thinking") is False or body.get("enable_thinking") is False
            msg = {"role": "assistant", "content": "42" if off else "<think>先想一想</think>"}
        return web.json_response({"model": body.get("model", "m"),
                                  "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
                                  "usage": {"prompt_tokens": 3, "completion_tokens": 1}})


@pytest.fixture
async def think_server():
    fake = _ThinkOnlyOpenAI()
    wa = web.Application()
    wa.router.add_post("/v1/chat/completions", fake.handle)
    wa.router.add_get("/v1/models", fake.models)
    runner = web.AppRunner(wa)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    fake.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    yield fake
    await runner.cleanup()


async def test_think_only_retries_thinking_off_and_saves_preference(tmp_path, think_server):
    app = make_app(tmp_path / "pam")
    try:
        r = await app.rpc_call("models.set", {"preset": "custom", "base_url": think_server.url + "/v1", "model": "think-model"})
        assert r["saved"] and r["ok"]
        assert r["model_options"] == {"chat_template_kwargs": {"enable_thinking": False}}
        replies = think_server.reply_bodies()
        assert len(replies) >= 2
        assert (replies[0].get("chat_template_kwargs") or {}).get("enable_thinking") is not False
        assert (replies[1].get("chat_template_kwargs") or {}).get("enable_thinking") is False
        sid = r["id"]
        assert app.model_sources._load()["prefs"][sid]["thinking"] is False
        row = next(s for s in app.model_sources.view(refresh=False)["sources"] if s["id"] == sid)
        assert row["thinking"] == {"on": False, "available": True}
        think_server.calls.clear()
        out = await app.llm.chat([{"role": "user", "content": "hi"}], role="chat")
        assert out.text == "42"
        assert (think_server.calls[-1].get("chat_template_kwargs") or {}).get("enable_thinking") is False
    finally:
        await app.llm.aclose()
        await app.close()


# ---------- 4. 本地回环 solo 冷启动用 first_token_timeout_s；非回环 solo 按 solo_s 快速失败 ----------
class _SlowStream(httpx.AsyncByteStream):
    def __init__(self, delay: float):
        self.delay = delay

    async def __aiter__(self):
        await asyncio.sleep(self.delay)
        yield b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'


def _solo_cfg(data_dir, base_url: str):
    c = load_config(data_dir)
    c.providers = [Provider("only", base_url, None, ["m"])]
    c.models = {"chat": "m"}
    c.fallback = ["m"]
    c.max_retries = 0
    c.probe_ttl_s = 0
    c.first_token_timeout_s = 1.0
    c.solo_first_token_timeout_s = 0.15
    c.total_timeout_s = 5.0
    return c


async def test_solo_local_loopback_uses_first_token_timeout_fast(tmp_path):
    calls: list[int] = []

    def handler(req: httpx.Request):
        calls.append(1)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_SlowStream(0.35))

    loop = asyncio.get_running_loop()
    local = LLMClient(_solo_cfg(tmp_path / "local", "http://127.0.0.1:9/v1"), transport=httpx.MockTransport(handler))
    remote = LLMClient(_solo_cfg(tmp_path / "remote", "http://192.0.2.10:9/v1"), transport=httpx.MockTransport(handler))
    try:
        t0 = loop.time()
        with model_gate.level(model_gate.USER):
            r = await asyncio.wait_for(local.chat([{"role": "user", "content": "hi"}], role="chat"), 2)
        local_s = loop.time() - t0
        assert r.text == "ok" and calls == [1]
        calls.clear()
        t1 = loop.time()
        with model_gate.level(model_gate.USER):
            with pytest.raises(LLMError) as ei:
                await asyncio.wait_for(remote.chat([{"role": "user", "content": "hi"}], role="chat"), 2)
        remote_s = loop.time() - t1
        assert ei.value.kind == "timeout" and calls == [1]
        assert remote_s < 0.6  # 非回环单路按 solo_first_token_timeout_s（0.15s）快速失败，不等 1.0s
        assert local_s + remote_s < 1.0
    finally:
        await local.aclose()
        await remote.aclose()


# ---------- 5. source.test 总预算与 clone_for_test 夹紧 ----------
def test_norm_endpoint_brackets_non_loopback_ipv6():
    assert _norm_endpoint("http://[fd00::1]:8000/v1") == "http://[fd00::1]:8000"
    assert _norm_endpoint("http://[::1]:8000/v1") == "http://127.0.0.1:8000"


def test_test_timeout_s_and_clone_for_test_invariant(tmp_path):
    cfg = load_config(tmp_path)
    cfg.total_timeout_s, cfg.read_timeout_s, cfg.first_token_timeout_s = 300.0, 120.0, 60.0
    assert test_timeout_s(cfg, full=False, base_url="http://127.0.0.1:11434/v1") == 120  # local basic = 120s
    assert test_timeout_s(cfg, full=False, base_url="http://localhost:11434/v1") == 120
    assert test_timeout_s(cfg, full=False, base_url="http://192.168.1.20:8000/v1") == 90
    assert test_timeout_s(cfg, full=True, base_url="https://api.example.com/v1") == 180
    cfg.read_timeout_s = 150.0
    assert test_timeout_s(cfg, full=False, base_url="http://127.0.0.1:9/v1") == 150
    cfg.total_timeout_s, cfg.read_timeout_s, cfg.first_token_timeout_s = 100.0, 120.0, 60.0
    assert test_timeout_s(cfg, full=True, base_url="http://127.0.0.1:9/v1") == 100
    base = LLMClient(cfg, transport=httpx.MockTransport(lambda req: httpx.Response(500)))
    clone = base.clone_for_test(cfg)
    assert clone.cfg.total_timeout_s == 100
    assert clone.cfg.read_timeout_s <= clone.cfg.total_timeout_s and clone.cfg.read_timeout_s == 100
    assert clone.cfg.first_token_timeout_s <= clone.cfg.total_timeout_s
    assert cfg.read_timeout_s == 120  # 不改原始配置


# ---------- 6. 恢复操作 error_detail 端到端（_public_op / _result_from_current_op / models.list.recovery） ----------
async def test_recovery_error_detail_end_to_end(server, tmp_path):
    app = make_app(tmp_path / "pam")
    try:
        a = (await add(app, server, "a", KEY_A))["id"]
        await app.rpc_call("models.order", {"order": [a, PLATFORM], "disabled": [PLATFORM]})
        rev = app.model_sources.view(refresh=False)["order_rev"]
        server.mode["a"] = "down"
        r = await app.rpc_call("models.recover", {"action": "verify_and_use", "source_id": a, "rev": rev})
        deadline = asyncio.get_running_loop().time() + 10
        while isinstance(r, dict) and r.get("state") == "running" and asyncio.get_running_loop().time() < deadline:
            op = recovery._current_op(app)
            if isinstance(op, dict) and op.get("operation_id") == r.get("operation_id") and op.get("state") != "running":
                break
            await asyncio.sleep(0.01)
        op = recovery._current_op(app)
        assert isinstance(op, dict) and op["state"] == "failed"
        view = app.model_sources.view(refresh=False)
        rec = view["recovery"]
        assert rec["state"] == "failed" and rec.get("error_detail") and "503" in rec["error_detail"]
        assert len(rec["error_detail"]) <= 240
        assert recovery._public_op(app, op)["error_detail"] == rec["error_detail"]
        res = recovery._result_from_current_op(app, op["operation_id"], ok=False)
        assert res["error_detail"] == rec["error_detail"] and res["recovery"]["error_detail"] == rec["error_detail"]

        long = "HTTP 503: " + ("x" * 400)
        pub_fail = recovery._public_op(app, {"state": "failed", "reason_code": "upstream", "test": {"error_detail": long}})
        assert pub_fail["error_detail"] == long[:240]
        for state in ("running", "ready", "cancelled"):
            pub_other = recovery._public_op(app, {"state": state, "error": "boom", "test": {"error_detail": long}})
            assert "error_detail" not in pub_other

        engines._state(app)["recovery"] = {"state": "running", "operation_id": "op-run", "stage": "verifying", "revision": rev}
        vrun = app.model_sources.view(refresh=False)["recovery"]
        assert vrun["state"] == "running" and "error_detail" not in vrun
        engines._state(app)["recovery"] = {"state": "ready", "operation_id": "op-ok", "stage": "verifying", "revision": rev}
        vok = app.model_sources.view(refresh=False)["recovery"]
        assert vok["state"] == "ready" and "error_detail" not in vok
    finally:
        await app.llm.aclose()
        await app.close()
