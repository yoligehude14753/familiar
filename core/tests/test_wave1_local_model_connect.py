"""Wave 1-B：本地模型接入根治回归。

覆盖：
- 异步 recovery 统一接入（models.recover verify_and_use）与旧 models.adopt/autosetup 共用同一操作；
- autosetup 与手动 adopt 并发无锁竞争、adopt 只做一次 discover；
- autosetup 连续失败 3 次封顶（CONTRACT.md:565），显式调用才重置；
- commit_source 立刻发 models.updated；
- 无 tools 模型秒级失败（tools_unsupported），不跑 json_schema / vision，不登记为主力；
- DS reasoning_content 与 Qwen <think>…</think> 模型 reply -> tools 快速通过，json_schema / vision 后台补测；
- SGLang / vLLM 探测识别，非 LLM 的 HTML WebUI 端口被干净拒绝；
- models.engine_start 支持 engine_id 精确启动。
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from aiohttp import web

from pam.app import App
from pam.base.rpc_base import RpcError
from pam.base import route_params
from pam.conf.config import load_config
from pam.model import engine_probe, engines, model_sources, recovery
from pam.model.llm import LLMClient
from conftest import bg_tasks

TOOL_CALL = {"id": "c1", "type": "function", "function": {"name": "get_weather", "arguments": '{"city": "上海"}'}}


async def wait_until(fn, timeout: float = 10.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        v = fn()
        if v:
            return v
        await asyncio.sleep(0.01)
    raise AssertionError("wait_until 超时")


async def wait_recovery(app: App, op_id: str, timeout: float = 10.0) -> dict:
    def check():
        op = recovery._current_op(app)
        if isinstance(op, dict) and op.get("operation_id") == op_id and op.get("state") != "running":
            return op
        return None
    return await wait_until(check, timeout)


class FakeModelServer:
    """OpenAI 兼容假引擎：可配置实现风格（ok / muse_text / muse_400 / ds / qwen），记录请求顺序与聊天载荷。"""

    def __init__(self, kind: str = "vllm", model: str = "chat-model", style: str = "ok", *,
                 extra_models: list[str] | None = None, max_model_len: int | None = 32768,
                 owner: str | None = None, server_info: dict | None = None, server_ctx: int = 32768):
        self.kind, self.model, self.style = kind, model, style
        self.extra_models = list(extra_models or [])
        self.max_model_len = max_model_len
        self.owner = owner
        self.server_info = server_info
        self.server_ctx = server_ctx
        self.requests: list[tuple[str, str]] = []
        self.chat_calls: list[dict] = []
        self.started: dict[str, asyncio.Event] = {}
        self.releases: dict[str, asyncio.Event] = {}
        self.url = ""
        self.port = 0
        self.runner: web.AppRunner | None = None

    def _record(self, req: web.Request, body: dict | None = None) -> None:
        self.requests.append((req.method, req.path))

    async def h_models(self, req: web.Request):
        self._record(req)
        owner = self.owner if self.owner is not None else {"vllm": "vllm", "sglang": "sglang",
                                                           "llamacpp": "llamacpp"}.get(self.kind, "someone")
        rows = []
        for mid in [self.model, *self.extra_models]:
            row = {"id": mid, "object": "model", "owned_by": owner}
            if self.max_model_len is not None:
                row["max_model_len"] = self.max_model_len
            rows.append(row)
        return web.json_response({"object": "list", "data": rows})

    async def h_health(self, req: web.Request):
        self._record(req)
        if self.kind == "strata":
            return web.json_response({"status": "ok", "service": "strata", "loaded": True})
        return web.json_response({"error": "not found"}, status=404)

    async def h_server_info(self, req: web.Request):
        self._record(req)
        if self.server_info is not None:
            return web.json_response(self.server_info)
        if self.kind != "sglang":
            return web.json_response({"error": "not found"}, status=404)
        return web.json_response({"model_path": self.model,
                                  "context_length": self.server_ctx,
                                  "max_running_requests": 4})

    async def h_ps(self, req: web.Request):
        self._record(req)
        if self.kind == "ollama":
            return web.json_response({"models": [{"name": self.model, "context_length": self.server_ctx}]})
        return web.Response(status=404)

    async def h_props(self, req: web.Request):
        self._record(req)
        if self.kind == "llamacpp":
            return web.json_response({"default_generation_settings": {"n_ctx": self.server_ctx, "n_predict": -1,
                                                                      "params": {"n_predict": -1}},
                                      "total_slots": 4, "is_sleeping": False})
        return web.Response(status=404)

    async def h_metrics(self, req: web.Request):
        self._record(req)
        if self.kind == "vllm":
            return web.Response(text='vllm:num_requests_running{model="x"} 0.0\n', content_type="text/plain")
        return web.Response(status=404)

    async def h_any(self, req: web.Request):
        self._record(req)
        return web.json_response({"error": "not found"}, status=404)

    async def h_chat(self, req: web.Request):
        self._record(req)
        body = await req.json()
        has_img = any(isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"])
                      for m in body.get("messages") or [])
        label = "schema" if body.get("response_format") else "vision" if has_img else "tools" if body.get("tools") else "reply"
        self.chat_calls.append({"label": label, "body": body, "path": req.path})
        if label in self.started:
            self.started[label].set()
        if label in self.releases:
            await self.releases[label].wait()
        if label == "tools" and self.style == "muse_400":
            return web.json_response({"error": {"message": "tools are not supported by this model"}}, status=400)
        if label == "tools" and self.style == "tools_500":
            return web.json_response({"error": {"message": "engine crashed"}}, status=503)
        if label == "tools" and self.style == "tools_400_other":
            return web.json_response({"error": {"message": "messages is invalid"}}, status=400)
        if label == "reply" and self.style == "ds_only":
            return web.json_response({"model": body["model"], "choices": [{"index": 0, "message": {
                "role": "assistant", "content": "", "reasoning_content": "先想一想"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1}})
        if label == "reply" and self.style == "qwen_only":
            return web.json_response({"model": body["model"], "choices": [{"index": 0, "message": {
                "role": "assistant", "content": "<think>先想一想</think>"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1}})
        msg: dict = {"role": "assistant", "content": "42"}
        finish = "stop"
        if label == "schema":
            msg["content"] = '{"answer": 42, "unit": "个"}'
            if self.style == "qwen":
                msg["content"] = "<think>组织 JSON</think>" + msg["content"]
        elif label == "vision":
            msg["content"] = "红色"
            if self.style == "qwen":
                msg["content"] = "<think>看颜色</think>红色"
        elif label == "tools":
            if self.style in ("muse_text", "muse_400"):
                msg["content"] = "我不能调用工具"
                if self.style == "muse_400":
                    return web.json_response({"error": {"message": "tools are not supported by this model"}}, status=400)
            else:
                msg = {"role": "assistant", "content": None, "tool_calls": [TOOL_CALL]}
                if self.style == "ds":
                    msg["reasoning_content"] = "需要查上海天气"
                elif self.style == "qwen":
                    msg["content"] = "<think>需要查天气</think>"
                finish = "tool_calls"
        else:
            if self.style == "ds":
                msg = {"role": "assistant", "content": "这是最终答案", "reasoning_content": "先想一想"}
            elif self.style == "qwen":
                msg["content"] = "<think>先想一想</think>这是最终答案"
            elif self.style == "muse_text":
                msg["content"] = "我是 muse-glimmer"
        return web.json_response({"model": body["model"], "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
                                  "usage": {"prompt_tokens": 3, "completion_tokens": 1}})

    async def start(self, port: int = 0):
        wa = web.Application()
        wa.router.add_get("/v1/models", self.h_models)
        wa.router.add_get("/health", self.h_health)
        wa.router.add_get("/get_server_info", self.h_server_info)
        wa.router.add_get("/api/ps", self.h_ps)
        wa.router.add_get("/props", self.h_props)
        wa.router.add_get("/metrics", self.h_metrics)
        wa.router.add_post("/v1/chat/completions", self.h_chat)
        wa.router.add_route("*", "/{tail:.*}", self.h_any)
        self.runner = web.AppRunner(wa)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", port)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        return self

    async def stop(self):
        if self.runner is not None:
            await self.runner.cleanup()
            self.runner = None


class HtmlWebUI:
    def __init__(self):
        self.runner: web.AppRunner | None = None
        self.url = ""
        self.port = 0

    async def h(self, req: web.Request):
        return web.Response(text="<!doctype html><html><body>WebUI</body></html>", status=200, content_type="text/html")

    async def start(self):
        wa = web.Application()
        wa.router.add_route("*", "/{tail:.*}", self.h)
        self.runner = web.AppRunner(wa)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        return self

    async def stop(self):
        if self.runner is not None:
            await self.runner.cleanup()
            self.runner = None


@pytest.fixture(autouse=True)
def _rpc(monkeypatch):
    async def rpc_call(self, method, params):
        from pam.entry.rpc import Rpc

        if not hasattr(self, "_test_rpc"):
            self._test_rpc = Rpc(self, background=lambda c: None)
        return await self._test_rpc.call(method, params)

    monkeypatch.setattr(App, "rpc_call", rpc_call, raising=False)


@pytest.fixture
async def app(tmp_path, monkeypatch):
    monkeypatch.delenv("PAM_DEV_PROVIDERS", raising=False)  # 干净机器：没有平台 provider
    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    monkeypatch.setattr(engines, "PORTS", ())
    cfg = load_config(tmp_path / "pam")
    cfg.probe_ttl_s, cfg.max_retries, cfg.engine_autosetup = 0, 0, True
    a = App(cfg, llm_factory=LLMClient)
    yield a
    tasks = [t for t in bg_tasks("engines.", "model_sources.") if not t.done()]
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    await a.llm.aclose()
    await a.close()


def set_ports(monkeypatch, *servers):
    monkeypatch.setattr(engines, "PORTS", tuple((s.kind, s.port) for s in servers))


async def test_concurrent_autosetup_and_manual_adopt_share_operation_without_lock_contention(app, monkeypatch):
    srv = FakeModelServer("vllm", "chat-model", style="ok")
    await srv.start()
    try:
        set_ports(monkeypatch, srv)
        srv.releases["reply"] = asyncio.Event()
        srv.started["reply"] = asyncio.Event()
        orig_discover = engines.discover
        discovered: list[int] = []

        async def counting_discover(*a, **kw):
            discovered.append(1)
            return await orig_discover(*a, **kw)

        monkeypatch.setattr(engines, "discover", counting_discover)
        found = await orig_discover(app)
        eid = next(e["engine_id"] for e in found["engines"] if e["port"] == srv.port)
        discovered.clear()

        auto_task = asyncio.create_task(engines.autosetup(app, auto=False))
        await wait_until(lambda: (recovery._current_op(app) or {}).get("state") == "running", 5)
        await asyncio.wait_for(srv.started["reply"].wait(), 5)
        op_id = recovery._current_op(app)["operation_id"]
        disc_before_adopt = len(discovered)

        adopt_task = asyncio.create_task(app.rpc_call("models.adopt", {"base_url": srv.url, "engine_id": eid, "model": "chat-model"}))
        await asyncio.sleep(0.05)
        assert not adopt_task.done()  # 没有卡在锁上：在等同一次验证的终态
        assert not auto_task.done()
        srv.releases["reply"].set()
        auto_res, adopt_res = await asyncio.wait_for(asyncio.gather(auto_task, adopt_task), 10)

        assert auto_res["status"] == "ok" and auto_res["adopted"]["model"] == "chat-model"
        assert adopt_res["saved"] is True and adopt_res["id"] == auto_res["adopted"]["id"]
        assert len([s for s in app.model_sources.view()["sources"] if s["kind"] == "user"]) == 1
        assert recovery._current_op(app)["operation_id"] == op_id
        # 手动 adopt 只做一次 discover（_adopt_impl 不再重复发现）
        assert len(discovered) - disc_before_adopt == 1
    finally:
        await srv.stop()


async def test_autosetup_stops_after_three_failed_auto_attempts(app, monkeypatch):
    srv = FakeModelServer("vllm", "muse-glimmer", style="muse_text")
    await srv.start()
    try:
        set_ports(monkeypatch, srv)
        orig_discover = engines.discover
        count = 0

        async def counting_discover(*a, **kw):
            nonlocal count
            count += 1
            return await orig_discover(*a, **kw)

        monkeypatch.setattr(engines, "discover", counting_discover)
        for i in range(3):
            r = await engines.autosetup(app, auto=True)
            assert r["status"] == "failed" and "没有按要求调用工具" in r["reason"]
            assert count == i + 1
        assert engines._state(app)["fail_streak"] == 3
        # 第 4 次自动触发不再 discover / 不再请求模型
        calls = len(srv.chat_calls)
        r4 = await engines.autosetup(app, auto=True)
        assert r4["status"] == "none" and count == 3 and len(srv.chat_calls) == calls
        engines._state(app)["auto"] = True
        spawned = []
        monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: (spawned.append(1), coro.close()))
        assert engines.kick(app, force=True) is True and spawned == [1]  # 强制触发代表新的引擎生命周期：先重置三振
        assert engines._state(app)["fail_streak"] == 0
        # 用户显式调用 models.autosetup 才重置计数并重新探测
        r5 = await engines.autosetup(app, auto=False)
        assert r5["status"] == "failed" and count == 4 and engines._state(app)["fail_streak"] == 0
    finally:
        await srv.stop()


async def test_commit_source_emits_models_updated_immediately(app, monkeypatch):
    srv = FakeModelServer("vllm", "chat-model", style="ok")
    await srv.start()
    try:
        set_ports(monkeypatch, srv)
        ms = app.model_sources
        prepared = await ms.prepare_source({"name": "本机", "base_url": srv.url + "/v1", "model": "chat-model"},
                                           only_checks=("reply", "tools"))
        assert prepared["saved"] is True
        q = app.bus.subscribe(lambda ev: ev.get("event") == "models.updated")
        res = ms.commit_source(prepared)
        assert res["saved"] is True and res["id"] == prepared["id"]
        ev = await asyncio.wait_for(q.get(), 2)
        assert ev["event"] == "models.updated"
        assert prepared["id"] in (ev["payload"].get("order") or [])
    finally:
        await srv.stop()


async def test_muse_glimmer_fails_fast_on_tools_via_recover_and_never_activates(app, monkeypatch):
    srv = FakeModelServer("vllm", "muse-glimmer", style="muse_400")
    await srv.start()
    try:
        set_ports(monkeypatch, srv)
        found = await app.rpc_call("models.discover", {})
        e = next(x for x in found["engines"] if x["port"] == srv.port)
        assert "verify_and_use" in e["actions"] and "adopt" not in e["actions"]
        rev = app.model_sources.view(refresh=False)["order_rev"]
        srv.requests.clear()
        srv.chat_calls.clear()
        r = await app.rpc_call("models.recover", {"action": "verify_and_use", "engine_id": e["engine_id"],
                                                  "model": "muse-glimmer", "rev": rev})
        assert r["ok"] and r["state"] == "running" and r["operation_id"]
        op = await wait_recovery(app, r["operation_id"], 10)
        assert op["state"] == "failed" and op["reason_code"] == "tools_unsupported"
        assert "没有按要求调用工具" in (op.get("error") or "")
        labels = [c["label"] for c in srv.chat_calls]
        assert labels == ["reply", "tools"]  # 工具失败立刻停：没有 json_schema / vision 请求
        assert not any(c["body"].get("response_format") or any(
            isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"])
            for m in c["body"].get("messages") or []) for c in srv.chat_calls)
        assert srv.requests and srv.requests[0][1] == "/v1/models"  # 先探元数据 /v1/models
        v = app.model_sources.view(refresh=False)
        assert v["usable"] is False and not [s for s in v["sources"] if s["kind"] == "user"]
        assert v["chat_state"] == "blocked"
    finally:
        await srv.stop()


async def test_muse_glimmer_text_only_tools_failure_fast_fail_via_adopt(app, monkeypatch):
    srv = FakeModelServer("vllm", "muse-glimmer", style="muse_text")
    await srv.start()
    try:
        set_ports(monkeypatch, srv)
        r = await app.rpc_call("models.adopt", {"base_url": srv.url, "model": "muse-glimmer"})
        assert r["saved"] is False and r.get("reason_code") == "tools_unsupported"
        assert "没有按要求调用工具" in r["error"] and r["tried"] == ["muse-glimmer"]
        assert [c["label"] for c in srv.chat_calls if not c["label"] == "schema"] == ["reply", "tools"]
        assert not any(c["label"] in ("json_schema", "vision") for c in srv.chat_calls)
        assert not [s for s in app.model_sources.view(refresh=False)["sources"] if s["kind"] == "user"]
    finally:
        await srv.stop()


@pytest.mark.parametrize("style", ["ds", "qwen"])
async def test_reasoning_model_passes_reply_tools_and_probes_capabilities_in_background(app, monkeypatch, style):
    srv = FakeModelServer("vllm", "reasoner", style=style)
    await srv.start()
    try:
        set_ports(monkeypatch, srv)
        srv.releases["schema"] = asyncio.Event()
        srv.started["schema"] = asyncio.Event()
        found = await app.rpc_call("models.discover", {})
        e = next(x for x in found["engines"] if x["port"] == srv.port)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r = await app.rpc_call("models.recover", {"action": "verify_and_use", "engine_id": e["engine_id"],
                                                  "model": "reasoner", "rev": rev})
        assert r["ok"] and r["state"] == "running" and r["operation_id"]
        op = await wait_recovery(app, r["operation_id"], 10)
        assert op["state"] == "ready" and op["source_id"]
        sid = op["source_id"]
        # reply -> tools 快速通过并已激活；Schema 还卡在后台时来源已可用
        v = app.model_sources.view(refresh=False)
        assert v["usable"] is True and v["in_use"] == sid and v["chat_state"] == "ready"
        src = next(s for s in v["sources"] if s["id"] == sid)
        assert src["model"] == "reasoner" and src["enabled"] is True and src["availability"] == "ready"
        await asyncio.wait_for(srv.started["schema"].wait(), 5)
        assert [c["label"] for c in srv.chat_calls][:2] == ["reply", "tools"]
        # 放行后台 Schema/Vision 补测：能力事实干净合并，不覆盖 reply/tools
        srv.releases["schema"].set()

        def capability_done():
            item = next((x for x in app.model_sources._load()["items"] if x["id"] == sid), None)
            if not item:
                return None
            caps = {c["id"]: c for c in model_sources.capability_checks_of(item)}
            if caps.get("json_schema", {}).get("state") == "pass" and caps.get("vision", {}).get("state") == "pass":
                return item
            return None

        item = await wait_until(capability_done, 10)
        assert item["structured"] == "json_schema"
        checks = {c["id"]: c for c in item["checks"]}
        assert checks["reply"]["ok"] and checks["tools"]["ok"] and checks["json_schema"]["ok"] and checks["vision"]["ok"]
        assert [c["label"] for c in srv.chat_calls][:4] == ["reply", "tools", "schema", "vision"]
    finally:
        await srv.stop()


async def test_sglang_vllm_detected_and_html_webui_port_rejected(app, monkeypatch):
    sgl = FakeModelServer("sglang", "qwen3-8b", style="ok")
    vll = FakeModelServer("vllm", "llama-3.1-8b", style="ok")
    html = HtmlWebUI()
    await sgl.start()
    await vll.start()
    await html.start()
    try:
        monkeypatch.setattr(engines, "PORTS", (("sglang", sgl.port), ("vllm", vll.port), ("llamacpp", html.port)))
        d = await engines.discover(app)
        by_port = {e["port"]: e for e in d["engines"]}
        assert sgl.port in by_port and vll.port in by_port and html.port not in by_port
        assert by_port[sgl.port]["kind"] == "sglang" and by_port[sgl.port]["models"] == ["qwen3-8b"]
        assert by_port[vll.port]["kind"] == "vllm" and by_port[vll.port]["models"] == ["llama-3.1-8b"]
        assert by_port[sgl.port]["engine_id"].startswith("e:sglang:")
        async with httpx.AsyncClient(trust_env=False) as http:
            assert await engines.probe(http, html.url) is None
            got = await engines.probe(http, sgl.url, "sglang")
            assert got is not None and got["kind"] == "sglang"
            facts = await engine_probe.engine_facts(http, sgl.url + "/v1", {})
            assert facts["slots"] == 4 and facts["ctx"] == 32768
        probe = engine_probe.Probe(
            run=lambda *a, **k: asyncio.sleep(0), http=httpx.AsyncClient(trust_env=False), base=sgl.url + "/v1",
            headers={}, wire_model="qwen3-8b", opts={}, level="quick", local=True, paid=False,
            first_ms=0, warm_ms=0, first_token_s=10.0, budget_tokens=1000)
        try:
            info = await engine_probe.engine_info(probe)
            assert info["kind"] == "sglang" and info["n_ctx"] == 32768
        finally:
            await probe.http.aclose()
        # SGLang 也能走统一接入（回复 + 工具通过）
        r = await engines.adopt(app, sgl.url, "qwen3-8b", engine_id=by_port[sgl.port]["engine_id"])
        assert r["saved"] is True and r["model"] == "qwen3-8b"
        assert [c["label"] for c in sgl.chat_calls][:2] == ["reply", "tools"]
    finally:
        await sgl.stop()
        await vll.stop()
        await html.stop()


async def test_engine_start_accepts_engine_id_for_exact_instance(app, monkeypatch):
    rows = [
        {"engine_id": "e:vllm:127.0.0.1:18001", "kind": "vllm", "name": "vLLM", "base_url": "http://127.0.0.1:18001/v1",
         "where": "local", "state": "stopped", "port": 18001, "models": [], "loaded": [], "model": None, "note": "",
         "start_cmd": "systemctl --user start a.service", "auto_start": False, "auto_start_reason": ""},
        {"engine_id": "e:vllm:127.0.0.1:18002", "kind": "vllm", "name": "vLLM", "base_url": "http://127.0.0.1:18002/v1",
         "where": "local", "state": "stopped", "port": 18002, "models": [], "loaded": [], "model": None, "note": "",
         "start_cmd": "systemctl --user start b.service", "auto_start": False, "auto_start_reason": ""},
    ]

    async def fake_discover(app_, lan=False):
        return {"engines": [dict(x) for x in rows], "machine": {}}

    spawned: list[list[str]] = []

    async def fake_spawn(argv, **kw):
        spawned.append(list(argv))
        return SimpleNamespace(pid=4242, returncode=0)

    monkeypatch.setattr(engines, "discover", fake_discover)
    monkeypatch.setattr(engines.subproc, "start", fake_spawn)
    monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: coro.close())
    r = await app.rpc_call("models.engine_start", {"engine_id": "e:vllm:127.0.0.1:18002"})
    assert r["ok"] and r["started"] is True and r["engine_id"] == "e:vllm:127.0.0.1:18002"
    assert spawned == [["systemctl", "--user", "start", "b.service"]]
    # 不带 engine_id 时多个同类型引擎仍明确拒绝（不替用户猜）
    r2 = await app.rpc_call("models.engine_start", {"kind": "vllm"})
    assert r2["started"] is False and "多个" in r2["auto_start_reason"]


async def test_models_list_recovery_carries_tools_unsupported_error(app, monkeypatch):
    """真实 UI 读 models.list().recovery.error：工具失败必须带可执行原因，不能只剩通用「恢复没有成功」。"""
    srv = FakeModelServer("vllm", "muse-glimmer", style="muse_400")
    await srv.start()
    try:
        set_ports(monkeypatch, srv)
        found = await app.rpc_call("models.discover", {})
        e = next(x for x in found["engines"] if x["port"] == srv.port)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r = await app.rpc_call("models.recover", {"action": "verify_and_use", "engine_id": e["engine_id"],
                                                  "model": "muse-glimmer", "rev": rev})
        op = await wait_recovery(app, r["operation_id"], 10)
        assert op["state"] == "failed" and op["reason_code"] == "tools_unsupported"
        listed = await app.rpc_call("models.list", {})
        rec = listed["recovery"]
        assert rec["state"] == "failed"
        assert rec["reason_code"] == "tools_unsupported"
        assert "没有按要求调用工具" in rec["error"]
        assert "支持工具调用的模型" in rec["error"] and "tools" not in rec["error"]
    finally:
        await srv.stop()


async def test_engine_start_contract_accepts_kind_and_engine_id_strictly(app, monkeypatch):
    """proto / route_params / 严格参数校验：{kind}、{engine_id}、{kind, engine_id} 都能进处理函数，未知键仍在参数层被拒。"""
    assert set(route_params.PARAMS["models.engine_start"]) == {"engine_id", "kind"}
    proto = json.loads((Path(__file__).resolve().parents[2] / "proto" / "methods.json").read_text(encoding="utf-8"))
    entry = next(m for m in proto["methods"] if m["name"] == "models.engine_start")
    assert entry["params"] == ["engine_id", "kind"]
    rows = [
        {"engine_id": "e:vllm:127.0.0.1:18001", "kind": "vllm", "name": "vLLM", "base_url": "http://127.0.0.1:18001/v1",
         "where": "local", "state": "stopped", "port": 18001, "models": [], "loaded": [], "model": None, "note": "",
         "start_cmd": "systemctl --user start a.service", "auto_start": False, "auto_start_reason": ""},
        {"engine_id": "e:vllm:127.0.0.1:18002", "kind": "vllm", "name": "vLLM", "base_url": "http://127.0.0.1:18002/v1",
         "where": "local", "state": "stopped", "port": 18002, "models": [], "loaded": [], "model": None, "note": "",
         "start_cmd": "systemctl --user start b.service", "auto_start": False, "auto_start_reason": ""},
    ]

    async def fake_discover(app_, lan=False):
        return {"engines": [dict(x) for x in rows], "machine": {}}

    spawned: list[list[str]] = []

    async def fake_spawn(argv, **kw):
        spawned.append(list(argv))
        return SimpleNamespace(pid=4242, returncode=0)

    monkeypatch.setattr(engines, "discover", fake_discover)
    monkeypatch.setattr(engines.subproc, "start", fake_spawn)
    monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: coro.close())
    r1 = await app.rpc_call("models.engine_start", {"kind": "vllm", "engine_id": "e:vllm:127.0.0.1:18002"})
    assert r1["started"] is True and r1["engine_id"] == "e:vllm:127.0.0.1:18002"
    engines._state(app).pop("starting", None)
    engines._state(app).pop("starting_op", None)
    r2 = await app.rpc_call("models.engine_start", {"engine_id": "e:vllm:127.0.0.1:18001"})
    assert r2["started"] is True and r2["engine_id"] == "e:vllm:127.0.0.1:18001"
    assert spawned == [["systemctl", "--user", "start", "b.service"], ["systemctl", "--user", "start", "a.service"]]
    with pytest.raises(RpcError) as exc:
        await app.rpc_call("models.engine_start", {"kind": "vllm", "cmd": "rm -rf /"})
    assert exc.value.code == "bad_request" and exc.value.extra["param"] == "cmd"


def _hf_snapshot(hub: Path, repo: str, cfg: dict, gib: float = 1.0) -> Path:
    snap = hub / ("models--" + repo.replace("/", "--")) / "snapshots" / "snap1"
    snap.mkdir(parents=True, exist_ok=True)
    (snap / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    with (snap / "model-00001-of-00001.safetensors").open("wb") as f:
        f.truncate(int(gib * 1024 ** 3))
    return snap


def test_detect_engines_filters_non_chat_weights_but_keeps_configured(tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts" / "detect_engines.sh"
    home = tmp_path / "home"
    hub = home / ".cache" / "huggingface" / "hub"
    _hf_snapshot(hub, "Systran/faster-whisper-base", {"model_type": "whisper", "architectures": ["WhisperForConditionalGeneration"]})
    _hf_snapshot(hub, "Systran/faster-whisper-small", {"model_type": "whisper", "architectures": ["WhisperForConditionalGeneration"]})
    _hf_snapshot(hub, "MyOrg/neutral-asr", {"model_type": "whisper", "architectures": ["WhisperForConditionalGeneration"]})
    _hf_snapshot(hub, "Qwen/Qwen3-8B", {"model_type": "qwen3", "architectures": ["Qwen3ForCausalLM"]})
    configured = tmp_path / "models" / "custom-asr"
    configured.mkdir(parents=True)
    (configured / "config.json").write_text(json.dumps({"model_type": "whisper"}), encoding="utf-8")
    with (configured / "model.safetensors").open("wb") as f:
        f.truncate(1024 ** 3)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    systemctl = bin_dir / "systemctl"
    systemctl.write_text(
        '#!/bin/bash\n'
        'case "$*" in\n'
        '  *list-unit-files*) echo "vllm.service enabled"; exit 0 ;;\n'
        '  *list-units*) exit 0 ;;\n'
        '  *is-active*) echo inactive; exit 0 ;;\n'
        '  *show*ExecStart*) printf \'ExecStart={ path=/usr/bin/vllm ; argv[]=vllm serve --model %s ; }\\n\' "$FAKE_MODEL_HINT"; exit 0 ;;\n'
        'esac\n'
        'exit 0\n', encoding="utf-8")
    systemctl.chmod(0o755)
    for name in ("ss", "docker", "nvidia-smi"):
        p = bin_dir / name
        p.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
        p.chmod(0o755)
    os_release = tmp_path / "os-release"
    os_release.write_text('NAME="Ubuntu"\n', encoding="utf-8")
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       131072000 kB\nMemAvailable:   65536000 kB\n", encoding="utf-8")
    nodrm = tmp_path / "nodrm"
    nodrm.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DETECT_", "HF_", "OLLAMA_", "XDG_"))}
    env.update({
        "HOME": str(home),
        "PATH": f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
        "DETECT_PORTS": "",
        "DETECT_OS_RELEASE": str(os_release),
        "DETECT_MEMINFO": str(meminfo),
        "DETECT_UNAME_S": "Linux",
        "DETECT_DRM_DIR": str(nodrm),
        "FAKE_MODEL_HINT": str(configured),
    })
    r = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    vllm = next(e for e in out["engines"] if e["kind"] == "vllm")
    names = [m["name"] for m in vllm["local_models"]]
    assert "Qwen/Qwen3-8B" in names
    assert not any("whisper" in n.lower() for n in names)
    assert not any("neutral-asr" in n.lower() for n in names)
    kept = [m for m in vllm["local_models"] if m["name"] == "custom-asr"]
    assert kept and kept[0]["configured"] is True


def test_install_engine_plan_reports_occupied_vram(tmp_path):
    sh = Path(__file__).resolve().parents[1] / "scripts" / "install_engine.sh"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    smi = bin_dir / "nvidia-smi"
    smi.write_text(
        '#!/bin/bash\n'
        'case "$*" in\n'
        '  *memory.used,memory.free*) printf \'%s, %s\\n\' "${FAKE_SMI_USED:-0}" "${FAKE_SMI_FREE:-98304}" ;;\n'
        '  *name,memory.total*) printf \'NVIDIA RTX PRO 6000 Blackwell, %s\\n\' "${FAKE_SMI_TOTAL:-98304}" ;;\n'
        '  *) printf \'NVIDIA RTX PRO 6000 Blackwell, %s\\n\' "${FAKE_SMI_TOTAL:-98304}" ;;\n'
        'esac\n', encoding="utf-8")
    smi.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ENGINE_", "HF_", "XDG_", "STRATA_"))}
    env.update({
        "HOME": str(home),
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "ENGINE_UNAME_S": "Linux",
        "ENGINE_UNAME_M": "x86_64",
        "ENGINE_MEM_GB": "128",
        "ENGINE_DF_KB": str(500 * 1048576),
    })
    busy_env = {**env, "FAKE_SMI_USED": "95749", "FAKE_SMI_FREE": "1502", "FAKE_SMI_TOTAL": "98304"}
    r = subprocess.run(["bash", str(sh), "--plan"], env=busy_env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert len(lines) == 1, r.stdout
    plan = json.loads(lines[0])
    assert plan["ok"] is True and plan["model"] == "qwen-iq3s" and plan["download_gb"] == 94 and plan["already_running"] is False
    assert plan["vram_used_gb"] == 93.5 and plan["vram_free_gb"] == 1.5
    assert plan["vram_busy"] is True and plan["vram_warning"]
    assert plan["vram_gb"] == 96 and plan["vram_need_gb"] == 9.1 and plan["disk_need_gb"] == 99
    assert "9.1 GB" in plan["vram_warning"] and "94 GB" not in plan["vram_warning"]
    assert "释放显存" in plan["vram_warning"] and "只剩 1.5 GB" in plan["vram_warning"]
    assert "显存已被占用" in plan["text"] and "下载约 94 GB" in plan["text"] and "磁盘要留 99 GB" in plan["text"]
    assert plan["text"].count(plan["label"]) == 1

    idle_env = {**env, "FAKE_SMI_USED": "0", "FAKE_SMI_FREE": "98304", "FAKE_SMI_TOTAL": "98304"}
    r2 = subprocess.run(["bash", str(sh), "--plan"], env=idle_env, capture_output=True, text=True, timeout=120)
    assert r2.returncode == 0, r2.stderr
    plan2 = json.loads(r2.stdout)
    assert plan2["ok"] is True and plan2["model"] == "qwen-iq3s"
    assert plan2["vram_busy"] is False and plan2["vram_warning"] == ""
    assert plan2["vram_used_gb"] == 0.0 and plan2["vram_free_gb"] == 96.0
    assert "显存已被占用" not in plan2["text"]


# ---------- W1-B-Fixup-2：Codex 复审 P1 / P2 回归 ----------

def _managed_marker(tmp_path, port: int, model: str = "m1"):
    d = tmp_path / "Strata"
    bindir = d / "terminal" / "current" / "bin"
    bindir.mkdir(parents=True)
    exe = bindir / "strata.cmd"
    exe.write_text("@echo off\n", encoding="utf-8")
    marker = {"by": "familiar", "version": 1, "platform": "windows-x86_64", "strata_bin": str(exe),
              "data_dir": str(d), "preset": "familiar-engine", "model": model, "port": port,
              "service": {"kind": "runkey", "name": "com.yoliyoli.familiar.engine", "file": ""}}
    (d / "familiar-install.json").write_text(json.dumps(marker), encoding="utf-8")
    return d


async def _platform_app(tmp_path, config_text: str) -> App:
    (tmp_path / "config.toml").write_text(config_text, encoding="utf-8")
    cfg = load_config(tmp_path)
    cfg.probe_ttl_s, cfg.max_retries, cfg.engine_autosetup = 0, 0, True
    return App(cfg, llm_factory=LLMClient)


async def _close_app(a: App) -> None:
    tasks = [t for t in bg_tasks("engines.", "model_sources.") if not t.done()]
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    await a.llm.aclose()
    await a.close()


async def test_managed_strata_html_port_conflict_reports_failed_not_starting(app, monkeypatch, tmp_path):
    """P1-1：受管 Strata 端口回 HTML（且没有 Strata 身份）必须报 failed/port_conflict，不能报 starting/wait。"""
    html = HtmlWebUI()
    await html.start()
    try:
        d = _managed_marker(tmp_path, html.port)
        monkeypatch.setenv("STRATA_DATA_DIR", str(d))
        found = await engines.discover(app)
        rows = [e for e in found["engines"] if e.get("port") == html.port and e.get("_installation") == "managed"]
        assert len(rows) == 1
        row = rows[0]
        assert row["state"] == "failed"
        assert row["_marker_error"] == "port_conflict" and row["_start_block"] == "port_conflict"
        assert "其他服务占用" in row["note"]
        assert "wait" not in row["actions"]
        assert not any(e.get("state") == "starting" for e in found["engines"])
    finally:
        await html.stop()


async def test_discover_source_association_uses_selected_wire_model_only(app, monkeypatch):
    """P1-2a：多模型引擎的 source_id / registered 只看当前选中的 e.model，不聚合其它候选模型的来源。"""
    srv = FakeModelServer("vllm", "model-a", extra_models=["model-b"])
    await srv.start()
    try:
        set_ports(monkeypatch, srv)
        app.db.kv_set("models.sources", json.dumps({"items": [
            {"id": "sb", "name": "B", "preset": "custom", "base_url": srv.url + "/v1", "model": "model-b", "key": None}],
            "order": ["sb", "platform"], "disabled": ["platform"]}))
        app.model_sources.sync(force=True)
        found = await engines.discover(app)
        row = next(e for e in found["engines"] if e.get("port") == srv.port)
        assert row["model"] == "model-a"
        assert row["source_ids"] == [] and row["registered"] is False and row["source_id"] is None
        # 再登记选中的 model-a：只关联它，不被同引擎的 model-b 来源干扰
        data = app.model_sources._load()
        data["items"].append({"id": "sa", "name": "A", "preset": "custom", "base_url": srv.url + "/v1",
                              "model": "model-a", "key": None})
        data["order"] = ["sa", "sb", "platform"]
        app.db.kv_set("models.sources", json.dumps(data))
        app.model_sources.sync(force=True)
        found2 = await engines.discover(app)
        row2 = next(e for e in found2["engines"] if e.get("port") == srv.port)
        assert row2["source_ids"] == ["sa"] and row2["source_id"] == "sa" and row2["registered"] is True
        assert row2["_ambiguous_target"] is False
    finally:
        await srv.stop()


async def test_recover_explicit_platform_requires_unique_match_and_never_creates_user_source(tmp_path, monkeypatch):
    """P1-2b：显式 platform 目标没有唯一匹配时必须干净失败，不能丢掉 platform 后新建重复用户来源。"""
    srv = FakeModelServer("vllm", "chat-model")
    await srv.start()
    app = await _platform_app(tmp_path, '[models]\nchat = "chat-model"\n'
                              '[[providers]]\nname = "pa"\nbase_url = "http://127.0.0.1:9/v1"\nmodels = ["*"]\n')
    try:
        monkeypatch.setattr(engines, "SCRIPT", None)
        monkeypatch.setattr(engines, "lan_hosts", lambda: [])
        monkeypatch.setattr(engines, "PORTS", (("vllm", srv.port),))
        found = await app.rpc_call("models.discover", {})
        e = next(x for x in found["engines"] if x.get("port") == srv.port)
        r = await app.rpc_call("models.recover", {"action": "verify_and_use", "source_id": "platform",
                                                  "engine_id": e["engine_id"], "model": "chat-model"})
        assert r["ok"] is False and r["state"] == "failed" and r["reason_code"] == "not_found"
        assert not app.model_sources._load()["items"]
        assert not srv.chat_calls
    finally:
        await srv.stop()
        await _close_app(app)


async def test_recover_explicit_platform_rejects_ambiguous_matches(tmp_path, monkeypatch):
    srv = FakeModelServer("vllm", "chat-model")
    await srv.start()
    app = await _platform_app(tmp_path, '[models]\nchat = "chat-model"\n'
                              f'[[providers]]\nname = "pa"\nbase_url = "{srv.url}/v1"\nmodels = ["*"]\n'
                              f'[[providers]]\nname = "pb"\nbase_url = "{srv.url}/v1"\nmodels = ["*"]\n')
    try:
        monkeypatch.setattr(engines, "SCRIPT", None)
        monkeypatch.setattr(engines, "lan_hosts", lambda: [])
        monkeypatch.setattr(engines, "PORTS", (("vllm", srv.port),))
        found = await app.rpc_call("models.discover", {})
        e = next(x for x in found["engines"] if x.get("port") == srv.port)
        r = await app.rpc_call("models.recover", {"action": "verify_and_use", "source_id": "platform",
                                                  "engine_id": e["engine_id"], "model": "chat-model"})
        assert r["ok"] is False and r["state"] == "failed" and r["reason_code"] == "ambiguous_target"
        assert not app.model_sources._load()["items"]
        assert not srv.chat_calls
    finally:
        await srv.stop()
        await _close_app(app)


@pytest.mark.parametrize("style", ["ds_only", "qwen_only"])
async def test_reasoning_only_reply_never_passes(app, monkeypatch, style):
    """P1-3：DeepSeek / Qwen 只有思考、没有可见正文（即使关 thinking 重试后）reply 检查必须失败。"""
    srv = FakeModelServer("vllm", "reasoner", style=style)
    await srv.start()
    try:
        set_ports(monkeypatch, srv)
        prep = await app.model_sources.prepare_source(
            {"name": "推理模型", "base_url": srv.url + "/v1", "model": "reasoner"}, only_checks=("reply", "tools"))
        assert prep["saved"] is False
        by_id = {c["id"]: c for c in prep["checks"]}
        assert by_id["reply"]["ok"] is False and "回复正文为空" in (by_id["reply"]["error"] or "")
        assert by_id["tools"]["state"] == "skipped"
        if style == "ds_only":
            assert len([c for c in srv.chat_calls if c["label"] == "reply"]) >= 2
        assert not [s for s in app.model_sources.view(refresh=False)["sources"] if s["kind"] == "user"]
    finally:
        await srv.stop()


async def test_autosetup_and_manual_click_upgrade_preserve_order_to_pin(app, monkeypatch):
    """P2-4：自动接入进行中用户显式点接入并使用，同一操作升级 preserve_order=False，commit 把新模型置顶。"""
    srv = FakeModelServer("vllm", "chat-model", style="ok")
    await srv.start()
    try:
        set_ports(monkeypatch, srv)
        app.db.kv_set("models.sources", json.dumps({"items": [
            {"id": "old", "name": "旧来源", "preset": "custom", "base_url": "http://127.0.0.1:9/v1",
             "model": "old-model", "key": None}],
            "order": ["old", "platform"], "disabled": ["platform"]}))
        app.model_sources.sync(force=True)
        srv.releases["reply"] = asyncio.Event()
        srv.started["reply"] = asyncio.Event()
        found = await engines.discover(app)
        e = next(x for x in found["engines"] if x.get("port") == srv.port)
        auto_task = asyncio.create_task(engines.autosetup(app))
        await wait_until(lambda: (recovery._current_op(app) or {}).get("state") == "running", 5)
        await asyncio.wait_for(srv.started["reply"].wait(), 5)
        op = recovery._current_op(app)
        op_id = op["operation_id"]
        assert op.get("preserve_order") is True
        rev = app.model_sources.view(refresh=False)["order_rev"]
        manual = await app.rpc_call("models.recover", {"action": "verify_and_use", "engine_id": e["engine_id"],
                                                       "model": "chat-model", "rev": rev})
        assert manual["operation_id"] == op_id and manual["state"] == "running"
        assert recovery._current_op(app).get("preserve_order") is False
        srv.releases["reply"].set()
        auto_res = await asyncio.wait_for(auto_task, 10)
        assert auto_res["status"] == "ok"
        op2 = await wait_recovery(app, op_id, 10)
        assert op2["state"] == "ready"
        sid = op2["source_id"]
        saved = app.model_sources._load()
        assert saved["order"][0] == sid and "old" in saved["order"]
        v = app.model_sources.view(refresh=False)
        assert v["preferred_id"] == sid and v["sources"][0]["id"] == sid
    finally:
        await srv.stop()


@pytest.mark.parametrize("style,kind", [("tools_500", "upstream"), ("tools_400_other", "bad_request")])
async def test_tools_transport_error_preserves_original_kind_and_message(app, monkeypatch, style, kind):
    """P2-5：tools 探测遇到 HTTP 5xx / 其它 400 时保留原始错误分类与文案，不覆盖成 tools_unsupported。"""
    srv = FakeModelServer("vllm", "chat-model", style=style)
    await srv.start()
    try:
        set_ports(monkeypatch, srv)
        prep = await app.model_sources.prepare_source(
            {"name": "本机", "base_url": srv.url + "/v1", "model": "chat-model"}, only_checks=("reply", "tools"))
        assert prep["saved"] is False
        by_id = {c["id"]: c for c in prep["checks"]}
        assert by_id["reply"]["ok"] is True and by_id["tools"]["ok"] is False
        assert by_id["tools"]["error_kind"] == kind
        assert by_id["tools"]["error_kind"] != "tools_unsupported"
        assert "没有按要求调用工具" not in (by_id["tools"]["error"] or "")
        from pam.model.model_errors import message
        assert by_id["tools"]["error"] == message(kind)
        assert by_id["tools"]["error_detail"] is None and prep["error_detail"] is None
    finally:
        await srv.stop()


async def test_probe_preserves_explicit_owner_and_caps_context(app, monkeypatch):
    """P2-6：owned_by=vllm 不被 SGLang 探测覆盖；仅 context_length 不算 SGLang；上下文取模型与服务器较小值。"""
    vllm = FakeModelServer("vllm", "m-vllm", max_model_len=8192,
                           server_info={"model_path": "m-vllm", "context_length": 32768, "max_running_requests": 4})
    weak = FakeModelServer("unknown", "m-weak", max_model_len=None, server_info={"context_length": 32768})
    sgl = FakeModelServer("sglang", "m-sgl", max_model_len=8192, server_ctx=32768)
    await vllm.start()
    await weak.start()
    await sgl.start()
    try:
        monkeypatch.setattr(engines, "PORTS", (("sglang", vllm.port), ("sglang", weak.port), ("sglang", sgl.port)))
        found = await engines.discover(app)
        by_port = {e["port"]: e for e in found["engines"]}
        assert by_port[vllm.port]["kind"] == "vllm" and by_port[vllm.port]["n_ctx"] == 8192
        assert weak.port in by_port and by_port[weak.port]["kind"] != "sglang"
        assert by_port[sgl.port]["kind"] == "sglang" and by_port[sgl.port]["n_ctx"] == 8192
        async with httpx.AsyncClient(trust_env=False) as http:
            pv = await engines.probe(http, vllm.url, "sglang")
            assert pv["kind"] == "vllm" and pv["n_ctx"] == 8192
            pw = await engines.probe(http, weak.url, "sglang")
            assert pw["kind"] != "sglang" and pw["n_ctx"] is None
            facts_v = await engine_probe.engine_facts(http, vllm.url + "/v1", {}, "m-vllm")
            assert facts_v["ctx"] == 8192
            facts_s = await engine_probe.engine_facts(http, sgl.url + "/v1", {}, "m-sgl")
            assert facts_s["ctx"] == 8192
        for srv, exp_kind, exp_ctx in ((vllm, "vllm", 8192), (sgl, "sglang", 8192), (weak, "unknown", None)):
            probe = engine_probe.Probe(
                run=lambda *a, **k: asyncio.sleep(0), http=httpx.AsyncClient(trust_env=False), base=srv.url + "/v1",
                headers={}, wire_model=srv.model, opts={}, level="quick", local=True, paid=False,
                first_ms=0, warm_ms=0, first_token_s=10.0, budget_tokens=1000)
            try:
                info = await engine_probe.engine_info(probe)
                assert info["kind"] == exp_kind and info["n_ctx"] == exp_ctx
            finally:
                await probe.http.aclose()
    finally:
        await vllm.stop()
        await weak.stop()
        await sgl.stop()


async def test_autosetup_explicit_retry_race_keeps_live_fail_streak(app, monkeypatch):
    """P2-7：显式调用不能重置进行中的 fail_streak；失败累加读实时共享计数，不被旧快照覆盖回 3。"""
    srv = FakeModelServer("vllm", "muse-glimmer", style="muse_text")
    await srv.start()
    try:
        set_ports(monkeypatch, srv)
        engines._state(app)["fail_streak"] = 2
        started, release = asyncio.Event(), asyncio.Event()
        orig_discover = engines.discover

        async def gated_discover(*a, **kw):
            started.set()
            await release.wait()
            return await orig_discover(*a, **kw)

        monkeypatch.setattr(engines, "discover", gated_discover)
        auto_task = asyncio.create_task(engines.autosetup(app, auto=True))
        await asyncio.wait_for(started.wait(), 5)
        explicit = await engines.autosetup(app, auto=False)
        assert explicit["status"] == "none"
        assert engines._state(app)["fail_streak"] == 2  # 正在跑时显式重试不重置
        engines._state(app)["fail_streak"] = 0  # 模拟并发路径清理过计数
        release.set()
        res = await asyncio.wait_for(auto_task, 10)
        assert res["status"] == "failed"
        assert engines._state(app)["fail_streak"] == 1  # 实时 0 + 1，而不是旧快照 2 + 1
    finally:
        await srv.stop()


async def test_concurrent_lan_adopt_deduplicates_sources(app, monkeypatch):
    """P2-8：两个并发 LAN adopt 同一规范化 endpoint+model，提交路径去重，只留一条来源。"""
    srv = FakeModelServer("vllm", "chat-model", style="ok")
    await srv.start()
    try:
        set_ports(monkeypatch, srv)
        srv.releases["reply"] = asyncio.Event()
        srv.started["reply"] = asyncio.Event()
        engine = {"engine_id": "e:vllm:192.168.1.5:8000", "kind": "vllm", "name": "vLLM",
                  "base_url": srv.url + "/v1", "where": "lan", "state": "running",
                  "models": ["chat-model"], "loaded": [], "model": "chat-model",
                  "host": "192.168.1.5", "port": srv.port}
        t1 = asyncio.create_task(engines._adopt_impl(app, srv.url, "chat-model",
                                                     engine_id=engine["engine_id"], engine=dict(engine)))
        await asyncio.wait_for(srv.started["reply"].wait(), 5)
        t2 = asyncio.create_task(engines._adopt_impl(app, srv.url.replace("127.0.0.1", "localhost"), "chat-model",
                                                     engine_id=engine["engine_id"],
                                                     engine={**engine, "base_url": srv.url.replace("127.0.0.1", "localhost") + "/v1"}))
        await wait_until(lambda: len([c for c in srv.chat_calls if c["label"] == "reply"]) >= 2, 5)
        srv.releases["reply"].set()
        r1, r2 = await asyncio.wait_for(asyncio.gather(t1, t2), 10)
        assert r1["saved"] is True and r2["saved"] is True
        assert r1["id"] == r2["id"]
        users = [s for s in app.model_sources.view(refresh=False)["sources"] if s["kind"] == "user"]
        assert len(users) == 1 and len(app.model_sources._load()["items"]) == 1
    finally:
        await srv.stop()


async def test_autosetup_existing_local_source_shares_operation_with_manual_click(app, monkeypatch):
    """P2-9：autosetup 验证已有本机来源也走 recovery 操作，和用户点击共用一次 reply/tools 验证；保留停用检查。"""
    srv = FakeModelServer("vllm", "chat-model", style="ok")
    await srv.start()
    try:
        set_ports(monkeypatch, srv)
        app.db.kv_set("models.sources", json.dumps({"items": [
            {"id": "s1", "name": "本机", "preset": "custom", "base_url": srv.url + "/v1",
             "model": "chat-model", "key": None, "rev": 0}],
            "order": ["s1", "platform"], "disabled": ["platform"]}))
        app.model_sources.sync(force=True)
        srv.releases["reply"] = asyncio.Event()
        srv.started["reply"] = asyncio.Event()
        found = await engines.discover(app)
        e = next(x for x in found["engines"] if x.get("port") == srv.port)
        auto_task = asyncio.create_task(engines.autosetup(app))
        await wait_until(lambda: (recovery._current_op(app) or {}).get("state") == "running", 5)
        await asyncio.wait_for(srv.started["reply"].wait(), 5)
        op_id = recovery._current_op(app)["operation_id"]
        rev = app.model_sources.view(refresh=False)["order_rev"]
        manual = await app.rpc_call("models.recover", {"action": "verify_and_use", "source_id": "s1",
                                                       "engine_id": e["engine_id"],
                                                       "model": "chat-model", "rev": rev})
        assert manual["operation_id"] == op_id and manual["state"] == "running"
        srv.releases["reply"].set()
        auto_res = await asyncio.wait_for(auto_task, 10)
        assert auto_res["status"] == "ok" and auto_res["adopted"]["id"] == "s1"
        op = await wait_recovery(app, op_id, 10)
        assert op["state"] == "ready"
        # 只发了一轮 reply / tools（没有因为 autosetup + 手动点击重复探测）
        labels = [c["label"] for c in srv.chat_calls]
        assert labels.count("reply") == 1 and labels.count("tools") == 1
        assert len([s for s in app.model_sources.view(refresh=False)["sources"] if s["kind"] == "user"]) == 1
        # 等后台能力补测收尾后，停用来看看 autosetup 仍保留停用检查、不发起验证
        await wait_until(lambda: {"json_schema", "vision"}.issubset(
            {c["id"] for c in model_sources.capability_checks_of(app.model_sources._load()["items"][0])}), 10)
        d = app.model_sources._load()
        d["disabled"] = ["s1", "platform"]
        app.db.kv_set("models.sources", json.dumps(d))
        app.model_sources.sync(force=True)
        srv.chat_calls.clear()
        res = await engines.autosetup(app)
        assert res["status"] == "failed" and "已停用" in res["reason"]
        assert srv.chat_calls == [] and len(app.model_sources._load()["items"]) == 1
    finally:
        await srv.stop()


async def test_platform_capabilities_bound_to_exact_target_without_crosstalk(tmp_path, monkeypatch):
    """P2-10：平台后台 json_schema/vision 补测绑定精确 provider/alias 目标，结果按键持久化/读取，互不串。"""
    a = FakeModelServer("vllm", "chat-model", style="ok")
    b = FakeModelServer("vllm", "chat-model", style="ok")
    await a.start()
    await b.start()
    app = await _platform_app(tmp_path, '[models]\nchat = "chat-model"\n'
                              f'[[providers]]\nname = "pa"\nbase_url = "{a.url}/v1"\nmodels = ["*"]\n'
                              f'[[providers]]\nname = "pb"\nbase_url = "{b.url}/v1"\nmodels = ["*"]\n')
    try:
        monkeypatch.setattr(engines, "SCRIPT", None)
        monkeypatch.setattr(engines, "lan_hosts", lambda: [])
        monkeypatch.setattr(engines, "PORTS", (("vllm", a.port), ("vllm", b.port)))
        a.releases["schema"] = asyncio.Event()
        a.started["schema"] = asyncio.Event()
        found = await app.rpc_call("models.discover", {})
        ea = next(x for x in found["engines"] if x.get("port") == a.port)
        eb = next(x for x in found["engines"] if x.get("port") == b.port)
        r = await app.rpc_call("models.recover", {"action": "verify_and_use", "source_id": "platform",
                                                  "engine_id": ea["engine_id"], "model": "chat-model"})
        op = await wait_recovery(app, r["operation_id"], 10)
        assert op["state"] == "ready" and op["source_id"] == "platform"
        await asyncio.wait_for(a.started["schema"].wait(), 5)
        target_a = {"provider_name": "pa", "endpoint": engines.normalize_endpoint(a.url + "/v1"),
                    "alias": "chat-model", "wire_model": "chat-model"}
        target_b = {"provider_name": "pb", "endpoint": engines.normalize_endpoint(b.url + "/v1"),
                    "alias": "chat-model", "wire_model": "chat-model"}
        assert app.model_sources.platform_capability_checks(target_a) == []
        # 趁 A 的 schema 还挂着，验证 B 的目标：B 独立补测且结果只落在 B 目标键下
        r2 = await app.rpc_call("models.recover", {"action": "verify_and_use", "source_id": "platform",
                                                   "engine_id": eb["engine_id"], "model": "chat-model"})
        op2 = await wait_recovery(app, r2["operation_id"], 10)
        assert op2["state"] == "ready" and op2["source_id"] == "platform"
        await wait_until(lambda: {"json_schema", "vision"}.issubset(
            {c["id"] for c in app.model_sources.platform_capability_checks(target_b)}), 10)
        assert app.model_sources.platform_capability_checks(target_a) == []
        assert app.model_sources.platform_chat_target()["provider_name"] == "pb"
        a.releases["schema"].set()
        await wait_until(lambda: {"json_schema", "vision"}.issubset(
            {c["id"] for c in app.model_sources.platform_capability_checks(target_a)}), 10)
        caps_a = {c["id"]: c for c in app.model_sources.platform_capability_checks(target_a)}
        caps_b = {c["id"]: c for c in app.model_sources.platform_capability_checks(target_b)}
        assert caps_a["json_schema"]["ok"] and caps_a["vision"]["ok"]
        assert caps_b["json_schema"]["ok"] and caps_b["vision"]["ok"]
        row = next(s for s in app.model_sources.view(refresh=False)["sources"] if s["id"] == "platform")
        assert {c["id"] for c in row.get("capability_checks") or []} >= {"json_schema", "vision"}
        assert not app.model_sources._load()["items"]
    finally:
        a.releases.get("schema", asyncio.Event()).set()
        await a.stop()
        await b.stop()
        await _close_app(app)


async def test_discovered_local_engine_kinds_are_trusted_local_free(app):
    """发现的本地推理引擎（vLLM / Strata / SGLang / llama.cpp / Ollama）仍算可信本地免费（unlimited_eligible）。"""
    cases = [("vllm", 32768, "vllm"), ("strata", None, "strata"), ("sglang", None, "sglang"),
             ("llamacpp", None, "llama.cpp"), ("ollama", None, "ollama")]
    for kind, mml, expect_kind in cases:
        srv = FakeModelServer(kind, "chat-model", style="ok", max_model_len=mml)
        await srv.start()
        try:
            r = await app.rpc_call("models.set", {"preset": "custom", "name": f"本机 {kind}",
                                                  "base_url": srv.url + "/v1", "model": "chat-model"})
            assert r.get("saved") is True, (kind, r.get("error"))
            sid = r["id"]
            row = next(s for s in r["sources"] if s["id"] == sid)
            prov = next(p for p in app.cfg.providers if p.name.endswith("#" + sid))
            assert row["unlimited_eligible"] is True and row["cost_class"] == "trusted_local_free", kind
            assert prov.engine_kind == expect_kind, kind
        finally:
            await srv.stop()
