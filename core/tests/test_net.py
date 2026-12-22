# 网络与互联（docs/archive/network-optimization.md）：delta 合并、模型连接池、多路径探测与秒切、job.progress 分阶段进度、WS 心跳 / 压缩配置
import asyncio
import json

import httpx
import pytest

from pam.conf.config import Provider, load_config
from pam.feeds.feed import FeedUnavailable
from pam.model.llm import LLMClient
from pam.base.stream import DeltaCoalescer
from test_llm_events import ch, sse
from test_pipelines import feed_responder


async def test_coalescer_first_chunk_immediate_then_batched():
    out = []
    co = DeltaCoalescer(out.append, window_ms=40)
    co.push("首")
    assert out == ["首"]  # 首块不等窗口（TTFT 不受影响）
    for c in "一二三四五":
        co.push(c)
    assert out == ["首"]  # 窗口内攒着
    await asyncio.sleep(0.07)
    assert out == ["首", "一二三四五"]  # 窗口到期自动推
    co.push("尾")
    co.flush()
    assert "".join(out) == "首一二三四五尾" and co.buf == ""


async def test_coalescer_byte_cap_and_disabled():
    out = []
    co = DeltaCoalescer(out.append, window_ms=1000, max_chars=4)
    co.push("a")
    co.push("bc")
    co.push("de")  # 攒到 4 字就推
    assert out == ["a", "bcde"]
    raw = []
    off = DeltaCoalescer(raw.append, window_ms=0)
    for c in "xyz":
        off.push(c)
    assert raw == ["x", "y", "z"]  # 0 = 旧行为


async def test_agent_turn_coalesces_deltas(app, fake_llm, stream_frames):
    """FakeLLM 每 8 字一个 chunk、同步连发：合并后 stream.frame 帧数远少于 chunk 数，拼起来的正文完全一致。"""
    text = "合并测试" * 40  # 160 字 = 20 个 chunk
    fake_llm.push(text)
    await app.agent.run_turn("hi", session_id="main")
    frames = [f for f in stream_frames if f["channel"] == "text"]
    assert "".join(f["text"] for f in frames) == text
    assert len(frames) <= 3 < 20


async def test_llm_pool_reused_across_calls(tmp_path):
    cfg = load_config(tmp_path)
    cfg.providers = [Provider("p", "http://p/v1", None, ["*"])]
    n = []

    def h(req):
        n.append(req.url.path)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "ok"}, "stop"), "[DONE]"))

    llm = LLMClient(cfg, transport=httpx.MockTransport(h))
    await llm.chat([{"role": "user", "content": "a"}])
    prov = cfg.providers[0]
    c1 = llm.http(prov)
    await llm.chat([{"role": "user", "content": "b"}])
    assert llm.http(prov) is c1 and not c1.is_closed and len(n) == 2
    await llm.aclose()
    assert c1.is_closed


def _two_paths(tmp_path):
    cfg = load_config(tmp_path)
    cfg.providers = [Provider("tunnel", "http://tunnel/v1", None, ["*"]), Provider("direct", "http://direct/v1", None, ["*"])]
    cfg.fallback = []
    return cfg


async def test_multipath_probe_skips_dead_path(tmp_path):
    """隧道探测不通（端口在、上游断）：第一次调用就直接走直连，不在隧道上发 chat 请求。"""
    cfg = _two_paths(tmp_path)
    seen = []

    def h(req):
        seen.append((req.method, req.url.host))
        if req.url.host == "tunnel":
            raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
        if req.method == "GET":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "ok"}, "stop"), "[DONE]"))

    llm = LLMClient(cfg, transport=httpx.MockTransport(h))
    r = await llm.chat([{"role": "user", "content": "hi"}])
    assert r.provider == "direct"
    assert ("POST", "tunnel") not in seen and sorted(x for x in seen if x[0] == "GET") == [("GET", "direct"), ("GET", "tunnel")]


async def test_multipath_fails_over_without_backoff(tmp_path, monkeypatch):
    """探测通过但 chat 时隧道断开：立即重试一次（连接池旧连接）后切直连，不走 1 s / 2 s 退避。"""
    cfg = _two_paths(tmp_path)
    cfg.probe_ttl_s = 0
    sleeps = []

    async def fake_sleep(d):
        sleeps.append(d)

    monkeypatch.setattr("pam.model.llm.asyncio.sleep", fake_sleep)
    posts = []

    def h(req):
        posts.append(req.url.host)
        if req.url.host == "tunnel":
            raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "ok"}, "stop"), "[DONE]"))

    llm = LLMClient(cfg, transport=httpx.MockTransport(h))
    r = await llm.chat([{"role": "user", "content": "hi"}])
    assert r.provider == "direct" and posts == ["tunnel", "tunnel", "direct"] and sleeps == []
    posts.clear()
    await llm.chat([{"role": "user", "content": "hi"}])  # 隧道冷却中
    assert posts == ["direct"]


async def test_single_path_still_retries(tmp_path, monkeypatch):
    """只有一条路：保留原来的退避重试（没有别的路可切）。"""
    cfg = load_config(tmp_path)
    cfg.providers = [Provider("only", "http://only/v1", None, ["*"])]
    cfg.fallback, cfg.max_retries = [], 2

    async def nosleep(_):
        return None

    monkeypatch.setattr("pam.model.llm.asyncio.sleep", nosleep)
    n = []

    def h(req):
        n.append(1)
        if len(n) < 3:
            raise httpx.RemoteProtocolError("closed")
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "ok"}, "stop"), "[DONE]"))

    r = await LLMClient(cfg, transport=httpx.MockTransport(h)).chat([{"role": "user", "content": "hi"}])
    assert r.text == "ok" and len(n) == 3


async def test_feed_job_progress_stages(app, fake_llm):
    fake_llm.responder = feed_responder("2099-01-01")
    app.feed.set_prompt("AI agent 进展")
    s0 = app.bus.last_seq()
    r = await app.feed.generate(kind="morning")
    evs = [e["payload"] for e in app.bus.since(s0, 5000) if e["event"] == "job.progress"]
    run_id = r["editions"][0]["run_id"]
    assert evs and all(e["job_id"] == run_id and e["workflow"] == "feed" for e in evs)
    stages = [e["stage"] for e in evs]
    assert stages[0] == "start" and "write_edition" in stages and stages[-1] == "done"
    assert evs[-1]["status"] == "done" and evs[-1]["done"] == evs[-1]["total"]
    dones = [e["done"] for e in evs]
    assert dones == sorted(dones) and all(e["done"] <= e["total"] for e in evs)
    assert next(e for e in evs if e["stage"] == "write_edition")["label"] == "撰写"
    # 第二次：有历史，eta_ms 按上次耗时给出。假模型两次写的是同一批标题，没有新内容这期就不出（不再硬留两条凑数），进度事件照发
    s1 = app.bus.last_seq()
    with pytest.raises(FeedUnavailable):
        await app.feed.generate(kind="evening")
    ev2 = [e["payload"] for e in app.bus.since(s1, 5000) if e["event"] == "job.progress"]
    assert ev2[0]["eta_ms"] is not None and ev2[0]["total"] >= 5


async def test_ideas_job_progress_failed(app, fake_llm):
    def boom(messages, role, tools):
        raise RuntimeError("模型挂了")

    fake_llm.responder = boom
    s0 = app.bus.last_seq()
    with pytest.raises(RuntimeError):
        await app.ideas.generate(force=True)
    evs = [e["payload"] for e in app.bus.since(s0, 5000) if e["event"] == "job.progress"]
    assert evs[-1]["status"] == "failed" and "模型挂了" in evs[-1]["error"]


async def test_background_workflows_do_not_push_progress(app, fake_llm):
    from pam.jobs.pipeline import Workflow

    s0 = app.bus.last_seq()
    wf = Workflow(app, "memory", "test")
    wf.code("x", {})
    wf.end("ok")
    assert not [e for e in app.bus.since(s0, 100) if e["event"] == "job.progress"]


def test_net_config_defaults(tmp_path):
    c = load_config(tmp_path)
    assert c.delta_coalesce_ms == 40 and c.ws_heartbeat_s == 20 and c.probe_ttl_s == 30
    (tmp_path / "config.toml").write_text((tmp_path / "config.toml").read_text().replace("delta_coalesce_ms = 40", "delta_coalesce_ms = 0"))
    assert load_config(tmp_path).delta_coalesce_ms == 0


async def test_ws_negotiates_deflate(app, tmp_path):
    from aiohttp.test_utils import TestClient, TestServer

    from pam.entry.gateway import Gateway

    gw = Gateway(app, None)
    c = TestClient(TestServer(gw.make_app()))
    await c.start_server()
    try:
        ws = await c.ws_connect("/v1/ws", compress=15)
        assert ws.compress == 15  # 服务端接受 permessage-deflate
        await ws.close()
    finally:
        await c.close()
