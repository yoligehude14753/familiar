# llm：SSE 增量、tool_calls 拼接与去重、usage-only 尾帧、重试与 fallback、chat_json 重试；events 跨进程续推
import asyncio
import json

import httpx
import pytest

from pam.conf.config import QWEN, Provider, load_config
from pam.store.db import DB
from pam.store.events import EventBus
from pam.model.llm import LLMClient, LLMError, StreamAccumulator


def sse(*chunks) -> bytes:
    body = ": ping\n\n"
    for c in chunks:
        body += "data: " + (c if isinstance(c, str) else json.dumps(c)) + "\n\n"
    return body.encode()


def ch(delta=None, finish=None, usage=None, choices=True):
    d = {"model": "m"}
    d["choices"] = [{"index": 0, "delta": delta or {}, "finish_reason": finish}] if choices else []
    if usage:
        d["usage"] = usage
    return d


@pytest.fixture
def cfg(tmp_path):
    c = load_config(tmp_path)
    tok = tmp_path / "tok"
    tok.write_text("secret")
    c.providers = [Provider("relay", "http://relay/v1", tok, ["*"])]
    c.max_retries = 1
    c.fallback = ["claude-opus-5.5"]  # 用户可选：强模型兜底（默认是 Qwen 自己，见 test_default_fallback_is_qwen_only）
    c.probe_ttl_s = 0  # 多路径探测另见 test_net.py；这里的假 handler 只认 POST
    return c


async def test_default_fallback_is_qwen_only(tmp_path, monkeypatch):
    """默认配置：fallback 只有 Qwen 自己，429 用尽重试也不碰 claude-opus-5.5。"""
    async def nosleep(_):
        return None

    monkeypatch.setattr("pam.model.llm.asyncio.sleep", nosleep)
    c = load_config(tmp_path)
    c.providers = [Provider("tunnel", "http://tunnel/v1", None, [QWEN])]
    calls = []

    def handler(req):
        calls.append(json.loads(req.content)["model"])
        return httpx.Response(429, json={"error": "rate"})

    with pytest.raises(LLMError):
        await LLMClient(c, transport=httpx.MockTransport(handler)).chat([{"role": "user", "content": "hi"}])
    assert c.fallback == [QWEN] and set(calls) == {QWEN}


async def test_strata_503_switches_to_backup_immediately_then_cools_down(tmp_path, monkeypatch):
    """heyi 本机 Strata 被外部队列停掉时回 503：有备用路就立刻切到 daheng，不在本机路退避重试；冷却期内直接走备用。"""
    slept = []

    async def nosleep(s):
        slept.append(s)

    monkeypatch.setattr("pam.model.llm.asyncio.sleep", nosleep)
    c = load_config(tmp_path)
    c.providers = [Provider("heyi-qwen-local", "http://local/v1", None, [QWEN]),
                   Provider("daheng-qwen-backup", "http://backup/v1", None, [QWEN])]
    c.max_retries = 2
    c.probe_ttl_s = 0
    hosts = []

    def handler(req):
        hosts.append(req.url.host)
        if req.url.host == "local":
            return httpx.Response(503, json={"error": {"type": "server_error", "message": "the engine stopped while this request waited"}})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "ok"}, "stop"), "[DONE]"))

    llm = LLMClient(c, transport=httpx.MockTransport(handler))
    r = await llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert r.text == "ok" and r.provider == "daheng-qwen-backup"
    assert hosts == ["local", "backup"] and slept == []
    await llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert hosts == ["local", "backup", "backup"]


async def test_strata_503_without_backup_still_retries(tmp_path, monkeypatch):
    """只有一条路时 503 照旧退避重试（引擎多半在重启，等一下就好）。"""
    async def nosleep(_):
        return None

    monkeypatch.setattr("pam.model.llm.asyncio.sleep", nosleep)
    c = load_config(tmp_path)
    c.providers = [Provider("heyi-qwen-local", "http://local/v1", None, [QWEN])]
    c.max_retries = 2
    c.probe_ttl_s = 0
    calls = []

    def handler(req):
        calls.append(req.url.host)
        if len(calls) < 3:
            return httpx.Response(503, json={"error": "restarting"})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "ok"}, "stop"), "[DONE]"))

    r = await LLMClient(c, transport=httpx.MockTransport(handler)).chat([{"role": "user", "content": "hi"}])
    assert r.text == "ok" and calls == ["local", "local", "local"]


def test_accumulator_tool_calls_dedup():
    acc = StreamAccumulator()
    acc.feed(ch({"tool_calls": [{"index": 0, "id": "a", "function": {"name": "web_search", "arguments": ""}}]}))
    acc.feed(ch({"tool_calls": [{"index": 0, "function": {"arguments": '{"query":'}}]}))
    acc.feed(ch({"tool_calls": [{"index": 0, "function": {"arguments": '"x"}'}}]}))
    # 同一 id 在 index 1 重复（retro R7）
    acc.feed(ch({"tool_calls": [{"index": 1, "id": "a", "function": {"name": "web_search", "arguments": '{"query":"x"}'}}]}))
    acc.feed(ch({"tool_calls": [{"index": 2, "id": "b", "function": {"name": "list_tasks", "arguments": "{}"}}]}))
    acc.feed(ch(choices=False, usage={"prompt_tokens": 3, "completion_tokens": 4}))
    r = acc.result()
    assert [(c.id, c.name, c.args()) for c in r.tool_calls] == [("a", "web_search", {"query": "x"}), ("b", "list_tasks", {})]
    assert r.usage["completion_tokens"] == 4


async def test_stream_text_and_usage_tail(cfg):
    seen = []

    def handler(req: httpx.Request):
        body = json.loads(req.content)
        assert body["stream"] is True and req.headers["authorization"] == "Bearer secret"
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=sse(ch({"role": "assistant"}), ch({"content": "你"}), ch({"content": "好"}, "stop"),
                                          ch(choices=False, usage={"prompt_tokens": 1, "completion_tokens": 2}), "[DONE]"))

    llm = LLMClient(cfg, transport=httpx.MockTransport(handler))
    r = await llm.chat([{"role": "user", "content": "hi"}], on_text=seen.append)
    assert r.text == "你好" and seen == ["你", "好"] and r.usage["completion_tokens"] == 2


async def test_retry_then_fallback(cfg, monkeypatch):
    calls = []

    async def nosleep(_):
        return None

    monkeypatch.setattr("pam.model.llm.asyncio.sleep", nosleep)

    def handler(req):
        m = json.loads(req.content)["model"]
        calls.append(m)
        if m == QWEN:
            return httpx.Response(429, json={"error": "rate"})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "ok"}, "stop"), "[DONE]"))

    llm = LLMClient(cfg, transport=httpx.MockTransport(handler))
    r = await llm.chat([{"role": "user", "content": "hi"}])
    # 有备用候选时，429 冷却被限流的路线并立即切换，不在原路线重试
    assert r.text == "ok" and calls == [QWEN, "claude-opus-5.5"]


async def test_400_switches_model_without_retry_and_all_fail(cfg):
    calls = []

    def handler(req):
        calls.append(json.loads(req.content)["model"])
        return httpx.Response(400, json={"error": "bad"})

    llm = LLMClient(cfg, transport=httpx.MockTransport(handler))
    with pytest.raises(LLMError):
        await llm.chat([{"role": "user", "content": "hi"}])
    assert calls == [QWEN, "claude-opus-5.5"]


async def test_qwen_provider_order_enable_thinking_and_auth(cfg, tmp_path):
    """默认 Qwen：先走无鉴权隧道（连不上就换），再走 relay（带 token）；不带 reasoning_effort。
    对话角色按「思考模式」开关（默认开）发 enable_thinking=true；管线角色照 model_options 关着思考。"""
    tok = tmp_path / "tok"
    cfg.providers = [Provider("tunnel", "http://tunnel/v1", None, [QWEN]), Provider("relay", "http://relay/v1", tok, ["*"])]
    seen = []

    def handler(req):
        body = json.loads(req.content)
        seen.append((req.url.host, body["model"], req.headers.get("authorization"), body.get("chat_template_kwargs"), body.get("reasoning_effort")))
        if req.url.host == "tunnel":
            raise httpx.ConnectError("refused")
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "ok"}, "stop"), "[DONE]"))

    llm = LLMClient(cfg, transport=httpx.MockTransport(handler))
    r = await llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert r.text == "ok" and r.provider == "relay"
    assert seen[0] == ("tunnel", QWEN, None, {"enable_thinking": True}, None)
    assert seen[1] == ("relay", QWEN, "Bearer secret", {"enable_thinking": True}, None)
    await llm.chat([{"role": "user", "content": "hi"}], role="memory")  # 隧道冷却中：直接走 relay；管线角色不归开关管
    assert [h for h, *_ in seen] == ["tunnel", "relay", "relay"]
    assert seen[2][3] == {"enable_thinking": False}
    seen.clear()
    await llm.chat([{"role": "user", "content": "hi"}], model="claude-opus-5.5")  # 非 Qwen：不加 kwargs，带 effort
    assert seen == [("relay", "claude-opus-5.5", "Bearer secret", None, "high")]


async def test_connect_error_on_last_provider_retries_with_backoff(cfg):
    """只剩一条路时连不上（隧道重连空档）：按 max_retries 退避重试，不让整轮失败。"""
    cfg.providers = [Provider("tunnel", "http://tunnel/v1", None, [QWEN])]
    cfg.max_retries = 1
    calls = []

    def handler(req):
        calls.append(req.url.host)
        if len(calls) == 1:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "ok"}, "stop"), "[DONE]"))

    llm = LLMClient(cfg, transport=httpx.MockTransport(handler))
    r = await llm.chat([{"role": "user", "content": "hi"}], model=QWEN)
    assert r.text == "ok" and calls == ["tunnel", "tunnel"]


async def test_relay_upstream_refused_cools_model_down(cfg):
    """relay 回 502 Connection refused（heyi 隧道没起）：不重试，直接 fallback；60 s 内不再先试这个模型。"""
    calls = []

    def handler(req):
        m = json.loads(req.content)["model"]
        calls.append(m)
        if m == QWEN:
            return httpx.Response(502, json={"error": {"message": "ConnectionRefusedError: [Errno 61] Connection refused"}})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "ok"}, "stop"), "[DONE]"))

    llm = LLMClient(cfg, transport=httpx.MockTransport(handler))
    await llm.chat([{"role": "user", "content": "hi"}])
    await llm.chat([{"role": "user", "content": "hi"}])
    assert calls == [QWEN, "claude-opus-5.5", "claude-opus-5.5"]


async def test_reasoning_content_fallback_when_content_null(cfg):
    def handler(req):
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=sse(ch({"role": "assistant", "content": None, "reasoning_content": '{"ok"'}),
                                          ch({"content": None, "reasoning_content": ": 2}"}, "stop"), "[DONE]"))

    llm = LLMClient(cfg, transport=httpx.MockTransport(handler))
    got = []
    r = await llm.chat([{"role": "user", "content": "hi"}], on_text=got.append)
    assert r.text == '{"ok": 2}' and "".join(got) == '{"ok": 2}'
    assert await llm.chat_json([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}], role="feed") == {"ok": 2}

    def nonstream(req):  # 非流式响应里 message.content 为 null
        return httpx.Response(200, json={"model": "m", "choices": [{"index": 0, "message": {"content": None, "reasoning_content": "答案 42"},
                                                                    "finish_reason": "stop"}]})

    r = await LLMClient(cfg, transport=httpx.MockTransport(nonstream)).chat([{"role": "user", "content": "hi"}])
    assert r.text == "答案 42"


async def test_reasoning_ignored_when_content_present(cfg):
    def handler(req):
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=sse(ch({"reasoning_content": "想一想"}), ch({"content": "正文"}, "stop"), "[DONE]"))

    r = await LLMClient(cfg, transport=httpx.MockTransport(handler)).chat([{"role": "user", "content": "hi"}])
    assert r.text == "正文"


async def test_chat_json_retry_once(cfg):
    replies = iter(["不是 JSON", '{"ok": 1}'])

    def handler(req):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": next(replies)}, "stop"), "[DONE]"))

    llm = LLMClient(cfg, transport=httpx.MockTransport(handler))
    assert await llm.chat_json([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}], role="feed") == {"ok": 1}


async def test_events_seq_and_cross_process_follow(tmp_path):
    db1, db2 = DB(tmp_path / "e.db"), DB(tmp_path / "e.db")
    b1, b2 = EventBus(db1), EventBus(db2)
    q = b1.subscribe()
    e1 = b1.emit("feed.updated", {"x": 1})
    assert (await q.get())["seq"] == e1["seq"]
    got = []

    async def follow():
        async for ev in b2.follow(after_seq=0, poll_s=0.02):
            got.append(ev)
            if len(got) == 2:
                return

    t = asyncio.create_task(follow())
    await asyncio.sleep(0.05)
    b1.emit("tasks.updated", {"y": 2})
    await asyncio.wait_for(t, 2)
    assert [g["event"] for g in got] == ["feed.updated", "tasks.updated"] and got[1]["seq"] > got[0]["seq"]


def test_write_scope_rollback(tmp_path):
    db = DB(tmp_path / "w.db")
    with pytest.raises(RuntimeError):
        with db.write() as c:
            c.execute("INSERT INTO kv(key,value) VALUES('a','1')")
            raise RuntimeError("boom")
    assert db.kv_get("a") is None
    db.kv_set("a", "2")
    assert db.kv_get("a") == "2"


def _heyi_daheng(tmp_path):
    c = load_config(tmp_path)
    c.providers = [Provider("heyi-qwen-local", "http://local/v1", None, [QWEN]),
                   Provider("daheng-qwen-backup", "http://backup/v1", None, [QWEN])]
    c.max_retries = 2
    return c


async def test_slow_backup_probe_still_tried_when_local_drops(tmp_path, monkeypatch):
    """11-05 实况：daheng 18098 探测超时（DERP 慢）、本机 Strata 被停时流中途 ReadError。
    探测不通的备用路只排最后、不剔除：本机断了照样换 daheng，不报「均失败」。"""
    async def nosleep(_):
        return None

    monkeypatch.setattr("pam.model.llm.asyncio.sleep", nosleep)
    c = _heyi_daheng(tmp_path)
    seen = []

    def h(req):
        seen.append((req.method, req.url.host))
        if req.method == "GET":
            if req.url.host == "backup":
                raise httpx.ReadTimeout("probe slow")
            return httpx.Response(200, json={"data": []})
        if req.url.host == "local":
            raise httpx.ReadError("")
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "ok"}, "stop"), "[DONE]"))

    llm = LLMClient(c, transport=httpx.MockTransport(h))
    r = await llm.chat([{"role": "user", "content": "hi"}], role="heartbeat")
    assert r.text == "ok" and r.provider == "daheng-qwen-backup"
    assert [x for x in seen if x[0] == "POST"] == [("POST", "local"), ("POST", "local"), ("POST", "backup")]


async def test_midstream_drop_without_on_text_switches_provider(tmp_path, monkeypatch):
    """管线 / 定时任务没有 on_text：流到一半断开（Strata 被停）换下一条路从头重来，而不是直接报错。"""
    async def nosleep(_):
        return None

    monkeypatch.setattr("pam.model.llm.asyncio.sleep", nosleep)
    c = _heyi_daheng(tmp_path)
    c.probe_ttl_s = 0

    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: ' + json.dumps(ch({"content": "half"})).encode() + b"\n\n"
            raise httpx.ReadError("")

    def h(req):
        if req.url.host == "local":
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Broken())
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "full"}, "stop"), "[DONE]"))

    llm = LLMClient(c, transport=httpx.MockTransport(h))
    r = await llm.chat([{"role": "user", "content": "hi"}], role="heartbeat")
    assert r.text == "full" and r.provider == "daheng-qwen-backup"
    # 有 on_text 且文字已推给调用方（heartbeat 角色不过元叙述，"half" 立刻推出）：不整轮报错，换下一条路接着出（T-165），
    # 推给调用方的就是最终正文，已推出的不重放
    llm2 = LLMClient(c, transport=httpx.MockTransport(h))
    got = []
    r = await llm2.chat([{"role": "user", "content": "hi"}], role="heartbeat", on_text=got.append)
    assert got[0] == "half" and "".join(got) == r.text and r.provider == "daheng-qwen-backup"
    # chat 角色开头文字还压在元叙述过滤里、用户没看到：照样换路
    got.clear()
    r = await LLMClient(c, transport=httpx.MockTransport(h)).chat([{"role": "user", "content": "hi"}], role="chat", on_text=got.append)
    assert r.text == "full" and "".join(got) == "full"


async def test_first_token_timeout_switches_to_backup(tmp_path, monkeypatch):
    """还有备用路时首块超时就换路；首块到了之后不再受这个时限（慢慢写长回答不被打断）。"""
    c = _heyi_daheng(tmp_path)
    c.probe_ttl_s = 0
    c.first_token_timeout_s = 0.2

    class Stall(httpx.AsyncByteStream):
        async def __aiter__(self):
            await asyncio.sleep(5)
            yield b""

    class SlowAfterFirst(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: ' + json.dumps(ch({"content": "a"})).encode() + b"\n\n"
            await asyncio.sleep(0.4)  # 超过首块时限，但首块已到
            yield b'data: ' + json.dumps(ch({"content": "b"}, "stop")).encode() + b"\n\ndata: [DONE]\n\n"

    hosts = []

    def h(req):
        hosts.append(req.url.host)
        if hosts == ["local"]:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Stall())
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=SlowAfterFirst())

    llm = LLMClient(c, transport=httpx.MockTransport(h))
    r = await asyncio.wait_for(llm.chat([{"role": "user", "content": "hi"}], role="chat"), 3)
    assert r.text == "ab" and r.provider == "daheng-qwen-backup"
    assert hosts == ["local", "backup"]
    # 普通首块超时只切本次请求，不能把慢预填判成网络断开（runtime_health.classify_failure）。
    assert llm.down_until("heyi-qwen-local") == 0
    again = await llm.chat([{"role": "user", "content": "next"}], role="chat")
    assert again.text == "ab" and again.provider == "heyi-qwen-local"
    assert hosts == ["local", "backup", "local"]
    await llm.aclose()


def test_first_token_timeout_default(tmp_path):
    assert load_config(tmp_path).first_token_timeout_s == 60


async def test_no_share_keeps_images_off_friends_machines(tmp_path, monkeypatch):
    """读图（no_share）：自己的模型出错时不回落到朋友分享的路或候选；首选是朋友的而链里有自己的，就用自己的。"""
    async def nosleep(_):
        return None

    monkeypatch.setattr("pam.model.llm.asyncio.sleep", nosleep)
    c = load_config(tmp_path)
    friend = lambda name, models: Provider(name, f"http://{name}/v1", None, models, sign=lambda *a: {})  # noqa: E731
    c.providers = [friend("relay-a", ["shared-m"]), Provider("mine", "http://mine/v1", None, [QWEN]), friend("relay-b", [QWEN])]
    c.fallback, c.role_fallback, c.max_retries, c.probe_ttl_s = [QWEN], {}, 0, 0
    c.models = {**c.models, "memory_writer": "shared-m"}
    hosts = []

    def handler(req):
        hosts.append(req.url.host)
        return httpx.Response(500, json={"error": {"message": "image encoder crashed"}})

    llm = LLMClient(c, transport=httpx.MockTransport(handler))
    assert llm.candidates("memory_writer", no_share=True) == [QWEN]
    with pytest.raises(LLMError):
        await llm.chat([{"role": "user", "content": [{"type": "text", "text": "看图"}]}], role="memory_writer", no_share=True)
    assert set(hosts) == {"mine"}
    c.providers = [friend("relay-a", ["shared-m"])]
    with pytest.raises(LLMError) as e:
        llm.candidates("memory_writer", no_share=True)
    assert e.value.kind == "no_source"


async def test_nonstream_html_body_is_llm_error_and_falls_back(tmp_path):
    """200 + 网关错误页（HTML）：分类为 upstream_bad_body，冷却坏后端后切到真正独立的后端继续答。"""
    c = load_config(tmp_path)
    tok = tmp_path / "tok"
    tok.write_text("secret")
    c.providers = [Provider("relay", "http://relay/v1", tok, ["*"]),
                   Provider("backup", "http://backup/v1", tok, ["claude-opus-5.5"])]
    c.max_retries = 1
    c.fallback = ["claude-opus-5.5"]
    c.probe_ttl_s = 0
    calls = []

    def handler(req):
        host = req.url.host
        m = json.loads(req.content)["model"]
        calls.append((host, m))
        if host == "relay":
            return httpx.Response(200, headers={"content-type": "text/html"}, content=b"<html>Just a moment... cf-chl</html>")
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "ok"}, "stop"), "[DONE]"))

    r = await LLMClient(c, transport=httpx.MockTransport(handler)).chat([{"role": "user", "content": "hi"}])
    assert r.text == "ok" and r.provider == "backup"
    assert calls == [("relay", QWEN), ("backup", "claude-opus-5.5")]


async def test_nonstream_html_body_only_source_reports_bad_body(tmp_path):
    c = load_config(tmp_path)
    c.providers = [Provider("only", "http://only/v1", None, [QWEN])]
    c.max_retries = 0
    c.probe_ttl_s = 0

    def handler(req):
        return httpx.Response(200, headers={"content-type": "text/html"}, content=b"<html>blocked</html>")

    with pytest.raises(LLMError) as ei:
        await LLMClient(c, transport=httpx.MockTransport(handler)).chat([{"role": "user", "content": "hi"}])
    assert ei.value.kind == "upstream_bad_body"


async def test_nonstream_html_body_same_backend_other_model_not_retried_immediately(tmp_path):
    """同一坏后端上的另一个模型不立即重试：HTML 错误按 backend 冷却，等后端恢复后再说。"""
    c = load_config(tmp_path)
    tok = tmp_path / "tok"
    tok.write_text("secret")
    c.providers = [Provider("relay", "http://relay/v1", tok, ["*"])]
    c.max_retries = 1
    c.fallback = ["claude-opus-5.5"]
    c.probe_ttl_s = 0
    calls = []

    def handler(req):
        calls.append(json.loads(req.content)["model"])
        return httpx.Response(200, headers={"content-type": "text/html"}, content=b"<html>Just a moment... cf-chl</html>")

    with pytest.raises(LLMError):
        await LLMClient(c, transport=httpx.MockTransport(handler)).chat([{"role": "user", "content": "hi"}])
    assert calls == [QWEN]
