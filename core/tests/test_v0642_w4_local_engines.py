# v0.6.4.2 W4 local engines regression: five local engine probes, external start_and_use handoff,
# stale recovery cleanup, share test structured failure, trusted-local evidence and marker cache.
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from types import SimpleNamespace

import httpx
import pytest
from aiohttp import web

from pam.model import compute_kind as ck, engine_probe, engines, model_gate
from pam.conf.config import Provider, load_config
from pam.model.llm import LLMClient, LLMError, _prefill_extra_s
from test_model_sources import KEY_A, FakeOpenAI, add, make_app
from test_engines import FakeEngine


@pytest.fixture(autouse=True)
def _rpc(monkeypatch):
    from pam.app import App

    async def rpc_call(self, method, params):
        from pam.entry.rpc import Rpc

        if not hasattr(self, "_test_rpc"):
            self._test_rpc = Rpc(self, background=lambda c: None)
        return await self._test_rpc.call(method, params)

    monkeypatch.setattr(App, "rpc_call", rpc_call, raising=False)


@pytest.fixture
async def server():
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


def _probe(payloads: dict, *, base: str = "http://127.0.0.1:11434/v1", wire_model: str = "m1",
           local: bool = True) -> engine_probe.Probe:
    def handler(req: httpx.Request) -> httpx.Response:
        key = (req.method, req.url.path)
        val = payloads.get(key, payloads.get(req.url.path))
        if val is None:
            return httpx.Response(404, json={"error": "not found"})
        if isinstance(val, str):
            return httpx.Response(200, text=val, headers={"content-type": "text/plain"})
        if callable(val):
            return val(req)
        return httpx.Response(200, json=val)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False)

    async def _unused(*a, **k):
        raise RuntimeError("unused")

    return engine_probe.Probe(
        run=_unused, http=http, base=base, headers={}, wire_model=wire_model, opts={}, level="quick",
        local=local, paid=False, first_ms=0, warm_ms=0, first_token_s=10.0, budget_tokens=1000,
    )


async def test_ollama_probe_reads_show_num_ctx_and_matches_full_tags():
    p = _probe({
        "/v1/models": {"data": [{"id": "llama3:8b", "owned_by": "library"},
                                {"id": "llama3:70b", "owned_by": "library"}]},
        "/api/ps": {"models": [{"name": "llama3:70b", "context_length": 4096, "expires_at": "2026-12-01T10:00:00Z"}]},
        ("POST", "/api/show"): {"parameters": "num_ctx 2048\n"},
    }, wire_model="llama3:8b")
    try:
        info = await engine_probe.engine_info(p)
        assert info["kind"] == "ollama" and info["loaded"] is False
        assert info["ollama"] == {"loaded": False, "expires_at": None}
        assert info["n_ctx"] == 2048
    finally:
        await p.http.aclose()

    p2 = _probe({
        "/v1/models": {"data": [{"id": "llama3:8b", "owned_by": "library"}]},
        "/api/ps": {"models": [{"name": "llama3:8b", "context_length": 4096}]},
        ("POST", "/api/show"): {"model_info": {"llama.context_length": 8192}, "parameters": "num_ctx 4096"},
    }, wire_model="llama3:8b")
    try:
        info = await engine_probe.engine_info(p2)
        assert info["kind"] == "ollama" and info["loaded"] is True and info["n_ctx"] == 4096
        facts = await engine_probe.engine_facts(p2.http, p2.base, {}, "llama3:8b")
        assert facts["ctx"] == 4096
    finally:
        await p2.http.aclose()


async def test_llama_cpp_props_and_lmstudio_v0_are_read_by_probe():
    p = _probe({
        "/v1/models": {"data": [{"id": "m1", "owned_by": "llamacpp"}]},
        "/props": {"default_generation_settings": {"n_ctx": 4096, "n_predict": -1},
                   "total_slots": 4, "is_sleeping": False},
    }, wire_model="m1")
    try:
        info = await engine_probe.engine_info(p)
        assert info["kind"] == "llama.cpp" and info["n_ctx"] == 4096 and info["slots"] == 4
        facts = await engine_probe.engine_facts(p.http, p.base, {}, "m1")
        assert facts["ctx"] == 4096 and facts["slots"] == 4
    finally:
        await p.http.aclose()

    p2 = _probe({
        "/v1/models": {"data": [{"id": "m1", "owned_by": "organization_owner"}]},
        "/api/v0/models": {"data": [{"id": "m1", "type": "llm", "state": "loaded", "max_context_length": 8192}]},
    }, base="http://127.0.0.1:1234/v1", wire_model="m1")
    try:
        info = await engine_probe.engine_info(p2)
        assert info["kind"] == "lmstudio" and info["loaded"] is True and info["n_ctx"] == 8192
        facts = await engine_probe.engine_facts(p2.http, p2.base, {}, "m1")
        assert facts["ctx"] == 8192
    finally:
        await p2.http.aclose()


async def test_engines_probe_reads_llama_props_and_ollama_tags():
    def handler(req: httpx.Request) -> httpx.Response:
        routes = {
            "/v1/models": {"data": [{"id": "m1", "owned_by": "llamacpp"}]},
            "/props": {"default_generation_settings": {"n_ctx": 4096}, "total_slots": 4},
        }
        val = routes.get(req.url.path)
        return httpx.Response(200, json=val) if val is not None else httpx.Response(404, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False) as http:
        got = await engines.probe(http, "http://127.0.0.1:8080")
    assert got is not None and got["kind"] == "llamacpp" and got["n_ctx"] == 4096 and got["total_slots"] == 4

    def handler2(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "q:7b", "owned_by": "library"}]})
        if req.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": "q:14b", "context_length": 2048}]})
        if req.url.path == "/api/show":
            return httpx.Response(200, json={"parameters": "num_ctx 1024"})
        return httpx.Response(404, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler2), trust_env=False) as http:
        got = await engines.probe(http, "http://127.0.0.1:11434")
    # 不同 tag（q:14b vs q:7b）不能碰撞；真实 num_ctx 由 /api/show 给出
    assert got is not None and got["kind"] == "ollama" and got["model"] == "q:7b" and got["n_ctx"] == 1024
    assert got["loaded"] == []


async def test_remote_private_proxy_owned_by_vllm_needs_metrics_endpoint():
    def owned_only(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "m1", "owned_by": "vllm", "max_model_len": 32768}]})
        return httpx.Response(404, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(owned_only), trust_env=False) as http:
        got = await engines.probe(http, "http://192.168.50.10:8000")
    assert got is not None and got["kind"] == "openai"  # 只有 /v1/models 自报 owned_by=vllm 不算

    def with_metrics(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "m1", "owned_by": "vllm"}]})
        if req.url.path == "/metrics":
            return httpx.Response(200, text='vllm:num_requests_running{model="m1"} 0.0\n',
                                  headers={"content-type": "text/plain"})
        return httpx.Response(404, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(with_metrics), trust_env=False) as http:
        got = await engines.probe(http, "http://192.168.50.10:8000")
    assert got is not None and got["kind"] == "vllm"


async def test_stopped_external_engine_start_and_use_maps_to_running_instance(tmp_path, monkeypatch):
    port, hold = _reserve_port()
    stopped = {"kind": "ollama", "base_url": "", "state": "stopped",
               "start_cmd": "systemctl --user start ollama.service", "auto_start": False,
               "auto_start_reason": "本机装了 Ollama，未在运行", "selected_model": None}

    async def fake_script():
        return {"engines": [stopped], "resources": {"gpus": [], "mem_available_gb": 32}}

    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "_script", fake_script)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    monkeypatch.setattr(engines, "PORTS", (("ollama", port),))
    monkeypatch.setattr(engines, "kick", lambda *a, **k: False)
    spawned = []
    watchers = []
    real_spawn = engines.bg.spawn

    async def fake_start(argv, **kw):
        spawned.append(list(argv))
        return SimpleNamespace(pid=4242, returncode=None)

    async def fake_run(*a, **kw):
        return 0, b"active\n", b"", b""

    def capture_spawn(coro, **kw):
        if kw.get("name") == "engines.watch_start":
            watchers.append(coro)
            return None
        return real_spawn(coro, **kw)

    monkeypatch.setattr(engines.subproc, "start", fake_start)
    monkeypatch.setattr(engines.subproc, "run", fake_run)
    monkeypatch.setattr(engines.bg, "spawn", capture_spawn)
    app = make_app(tmp_path / "pam")
    fake = None
    try:
        found = await engines.discover(app)
        row = next(e for e in found["engines"] if e.get("kind") == "ollama")
        assert row["state"] == "stopped" and "start_and_use" in row["actions"]
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": row["engine_id"], "rev": rev})
        assert r["ok"] and r["state"] == "running" and r["stage"] == "starting"
        assert spawned == [["systemctl", "--user", "start", "ollama.service"]]
        if hold is not None:
            hold.close()
        fake = await FakeEngine("ollama", ["qwen2.5:7b"]).start(port)
        orig_sleep = asyncio.sleep

        async def fast_sleep(delay, *a, **kw):
            return await orig_sleep(0 if delay == 2.0 else delay)

        monkeypatch.setattr(engines.asyncio, "sleep", fast_sleep)
        await asyncio.wait_for(watchers[0], 10)
        rec = app.model_sources.view(refresh=False)["recovery"]
        assert rec["operation_id"] == r["operation_id"] and rec["state"] == "ready", rec
        item = next(x for x in app.model_sources._load()["items"] if x.get("model") == "qwen2.5:7b")
        assert item["base_url"] == fake.url + "/v1"
    finally:
        if hold is not None:
            hold.close()
        if fake is not None:
            await fake.runner.cleanup()
        for w in watchers:
            w.close()
        engines._state(app).pop("starting", None)
        engines._state(app).pop("starting_op", None)
        await app.llm.aclose()
        await app.close()


def _reserve_port() -> tuple[int, object | None]:
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    return port, s


async def test_desktop_ollama_and_llama_server_discovery_and_start_argv(monkeypatch, tmp_path):
    monkeypatch.setattr(engines, "PORTS", ())
    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    binaries = {"ollama": "/opt/tools/ollama", "llama-server": "/opt/tools/llama-server"}
    monkeypatch.setattr(engines.shutil, "which", lambda name: binaries.get(name))
    monkeypatch.setattr(engines, "_managed_markers", lambda: [])
    monkeypatch.setattr(engines, "_desktop_llama_model", lambda: "/models/q.gguf")
    app = make_app(tmp_path / "pam")
    try:
        found = await engines.discover(app)
        row = next(e for e in found["engines"] if e.get("kind") == "ollama")
        assert row["state"] == "stopped" and "start_and_use" in row["actions"]
        assert "ollama serve" in row["start_cmd"]
        llama = next(e for e in found["engines"] if e.get("kind") == "llamacpp")
        assert llama["state"] == "stopped" and "start_and_use" in llama["actions"]
        assert llama["start_cmd"] == "/opt/tools/llama-server -m /models/q.gguf --port 8080"
        assert engines.start_argv({"kind": "ollama", "start_cmd": "ollama serve"}) == (["ollama", "serve"], "")
        argv, why = engines.start_argv({"kind": "llamacpp", "start_cmd": "llama-server -m /models/q.gguf --port 8080"})
        assert argv == ["llama-server", "-m", "/models/q.gguf", "--port", "8080"] and why == ""
        assert engines.start_argv({"kind": "llamacpp", "start_cmd": "llama-server"})[0] is None
        assert engines.start_argv({"kind": "ollama", "start_cmd": "bash -c 'rm -rf /'"})[0] is None
    finally:
        await app.llm.aclose()
        await app.close()


async def test_manual_source_changes_clear_stale_recovery_state(tmp_path, server):
    app = make_app(tmp_path / "pam")
    try:
        a = (await add(app, server, "a", KEY_A))["id"]
        b = (await add(app, server, "b", KEY_A))["id"]
        for action in ("order", "remove"):
            engines._state(app)["recovery"] = {"version": 1, "operation_id": "op-old", "state": "failed",
                                                "stage": "verifying", "reason_code": "upstream", "revision": 0}
            if action == "order":
                await app.rpc_call("models.order", {"order": [a, b, "platform"], "disabled": ["platform"]})
            else:
                await app.rpc_call("models.remove", {"id": b})
            assert engines._state(app).get("recovery") is None
            assert app.model_sources.view(refresh=False)["recovery"].get("operation_id") != "op-old"
        # models.set
        engines._state(app)["recovery"] = {"version": 1, "operation_id": "op-set-old", "state": "failed",
                                            "stage": "verifying", "reason_code": "upstream", "revision": 0}
        r = await app.rpc_call("models.set", {"preset": "custom", "base_url": server.url + "/c/v1", "model": "m-c"})
        assert r.get("saved")
        assert engines._state(app).get("recovery") is None
        assert app.model_sources.view(refresh=False)["recovery"].get("operation_id") != "op-set-old"
    finally:
        await app.llm.aclose()
        await app.close()


@pytest.mark.parametrize("exc", [sqlite3.OperationalError("database is locked"), OSError("disk full"), httpx.ConnectError("down")])
async def test_share_test_returns_structured_failure_for_non_llm_errors(tmp_path, monkeypatch, exc):
    app = make_app(tmp_path / "pam")
    try:
        ms = app.model_sources
        monkeypatch.setattr(ms, "sync", lambda *a, **k: None)
        from pam.model import kind_call

        async def boom(*a, **k):
            raise exc

        monkeypatch.setattr(kind_call, "chat", boom)
        res = await ms._share_test({"id": "s1", "type": "share"})
        assert res["ok"] is False and isinstance(res["checks"], list) and len(res["checks"]) == 1
        chk = res["checks"][0]
        assert chk["id"] == "reply" and chk["state"] == "fail" and chk["required"] is True
        assert res["source_id"] == "s1" and res["source_kind"] == "share"
        assert res["summary"]
    finally:
        await app.llm.aclose()
        await app.close()


def test_private_proxy_owned_by_is_not_trusted_local_without_engine_confirmation():
    proxy = Provider(name="user:lan#p1", base_url="http://192.168.50.10:8000/v1", token_file=None,
                     models=["src:p1"], upstream={"src:p1": "m"}, user=True)
    proxy.engine_kind = "vllm"
    assert ck.is_trusted_local_inference(proxy) is False
    assert ck.is_unlimited_eligible(proxy) is False
    proxy.engine_confirmed = True  # 引擎特征端点确认后才算
    assert ck.is_trusted_local_inference(proxy) is True
    local = Provider(name="user:local#p2", base_url="http://127.0.0.1:11434/v1", token_file=None,
                     models=["src:p2"], upstream={"src:p2": "m"}, user=True)
    local.engine_kind = "ollama"
    assert ck.is_trusted_local_inference(local) is True


def test_managed_markers_cache_refreshes_on_mtime(tmp_path, monkeypatch):
    d = tmp_path / "strata"
    d.mkdir()
    marker = d / "familiar-install.json"
    marker.write_text(json.dumps({"by": "familiar", "version": 1}), encoding="utf-8")
    monkeypatch.setenv("STRATA_DATA_DIR", str(d))
    calls = []
    real_realpath = os.path.realpath

    def counting_realpath(p):
        calls.append(str(p))
        return real_realpath(p)

    monkeypatch.setattr(engines.os.path, "realpath", counting_realpath)
    engines._MARKERS_CACHE["sig"] = None
    first = engines._managed_markers()
    assert first and first[0]["path"] == str(marker)
    n = len(calls)
    assert n > 0
    engines._managed_markers()
    assert len(calls) == n  # 文件没变：命中缓存，不再 realpath / 读盘
    st = marker.stat()
    os.utime(marker, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
    engines._managed_markers()
    assert len(calls) > n  # mtime 变了：刷新


def test_cold_prefill_budget_is_bounded_and_proportional():
    assert _prefill_extra_s(100, 60) == 0
    assert 60 + _prefill_extra_s(20460, 60) == 20460 / 32
    assert 60 + _prefill_extra_s(23959, 60) > 23959 * 60 / 2048
    assert 60 + _prefill_extra_s(100000, 60) == 900


@pytest.mark.parametrize("host,confirmed,role,extra", [
    ("127.0.0.1", True, "chat", True), ("[::1]", True, "chat", True),
    ("localhost", False, "chat", False), ("192.168.1.2", True, "chat", False),
    ("api.example.com", True, "chat", False), ("127.0.0.1", True, "diagnostic", False),
])
async def test_only_confirmed_loopback_chat_counts_tool_prefill(tmp_path, host, confirmed, role, extra):
    cfg = load_config(tmp_path)
    prov = Provider("local-model", f"http://{host}:8080/v1")
    prov.engine_confirmed = confirmed
    cfg.providers = [prov]
    cfg.probe_ttl_s = 0
    seen = []

    def handle(request):
        seen.append(dict(request.extensions["timeout"]))
        return httpx.Response(200, json={"choices": [{"message": {"content": "42"}, "finish_reason": "stop"}]})

    client = LLMClient(cfg, transport=httpx.MockTransport(handle))
    try:
        msgs = [{"role": "user", "content": "17+25"}]
        tools = [{"type": "function", "function": {"name": "query", "description": "x" * 80000}}]
        with model_gate.level(model_gate.USER):
            assert (await client.chat(msgs, tools=tools, role=role)).text == "42"
            assert (await client.chat(msgs, role=role)).text == "42"
            assert len(seen) == 2
            assert seen[0]["connect"] == seen[1]["connect"] == cfg.connect_timeout_s
            assert seen[1]["read"] == cfg.read_timeout_s == 120
            assert (600 < seen[0]["read"] < 900) if extra else seen[0]["read"] == 120
    finally:
        await client.aclose()


@pytest.mark.parametrize("solo", [0.1, 0])
async def test_cold_llama_prefill_survives_all_three_limits_and_honors_caller(tmp_path, solo):
    # 真 TCP：首块晚于通常的首字、读取及整次上限。收到首块后仍要按原时限判断断流。
    from test_llm_events import ch, sse

    calls = []

    async def chat(req):
        body = await req.json()
        calls.append(body)
        if len(calls) == 1:
            await asyncio.sleep(0.35)
            return web.Response(body=sse(ch({"content": "42"}, "stop"), "[DONE]"), content_type="text/event-stream")
        if len(calls) == 2:
            await asyncio.sleep(0.35)
            return web.Response(body=sse(ch({"content": "late"}, "stop"), "[DONE]"), content_type="text/event-stream")
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(req)
        await response.write(sse(ch({"content": "4"})))
        await asyncio.sleep(0.4)
        return response

    wa = web.Application()
    wa.router.add_post("/v1/chat/completions", chat)
    runner = web.AppRunner(wa)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    cfg = load_config(tmp_path)
    prov = Provider("llama.cpp", f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/v1")
    prov.engine_confirmed = True
    cfg.providers = [prov]
    cfg.max_retries = cfg.probe_ttl_s = 0
    cfg.first_token_timeout_s = 0.1
    cfg.solo_first_token_timeout_s = solo
    cfg.read_timeout_s = 0.15
    cfg.total_timeout_s = 0.25
    client = LLMClient(cfg)
    msgs = [{"role": "system", "content": "背景" * 3000}, {"role": "user", "content": "17+25"}]
    try:
        with model_gate.level(model_gate.USER):
            result = await asyncio.wait_for(client.chat(msgs), 3)
            assert result.text == "42" and len(calls) == 1
            assert calls[0]["messages"] == msgs
            for kw in ({"timeout_s": 0.12}, {}):
                with pytest.raises(LLMError) as caught:
                    await asyncio.wait_for(client.chat(msgs, **kw), 3)
                assert caught.value.kind == "timeout"
            assert len(calls) == 3
    finally:
        await client.aclose()
        await runner.cleanup()
