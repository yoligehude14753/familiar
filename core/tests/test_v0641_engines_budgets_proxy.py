# v0.6.4.1 regression guards: engine install/probe budgets, Windows PowerShell GPU fallback & encoding,
# dual-stack loopback probes, untrusted engine-kind spoofing, and loopback proxy bypass.
from __future__ import annotations

import asyncio
import socket
import threading
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from pam.agent_ingest import inject
from pam.annual_report import llm as annual_llm
from pam.app import App
from pam.conf.config import load_config
from pam.feeds import inspiration_remote
from pam.model import compute_kind, engine_probe, engine_win, engines, recovery
from pam.model.llm import LLMClient
from pam.tools.web.search_providers import base as sp_base
from pam.tools.web.search_providers.grok import GrokProvider
from conftest import bg_tasks


def _route(name: str):
    return next(r for r in engines.routes(object()) if r.name == name)


# ---------- 预算不变量 ----------


def test_budget_invariants_derive_route_and_plan_timeouts():
    assert engine_win.NVIDIA_SMI_TIMEOUT_S == 15
    assert engine_win.POWERSHELL_ADAPTER_TIMEOUT_S == 30
    assert engine_win.PROBE_TIMEOUT_S == 3
    assert engine_win.PLAN_BUDGET_S == 55
    assert engine_win.PLAN_BUDGET_S >= (
        engine_win.NVIDIA_SMI_TIMEOUT_S + engine_win.POWERSHELL_ADAPTER_TIMEOUT_S + engine_win.PROBE_TIMEOUT_S
    )
    assert engines.WIN_PLAN_TIMEOUT_S == engine_win.PLAN_BUDGET_S
    assert engines.ENGINE_START_ROUTE_TIMEOUT_S == max(120, engine_win.PLAN_BUDGET_S * 2 + 10)
    assert _route("models.engine_start").timeout_s >= engine_win.PLAN_BUDGET_S
    assert _route("models.recover").timeout_s >= recovery.RECOVER_BUDGET_S + 30


async def test_install_plan_on_windows_uses_plan_budget(monkeypatch):
    monkeypatch.setattr(engines, "_nt", lambda: True)
    monkeypatch.setattr(engines, "_install_argv", lambda *a: ["fake-installer", "--plan"])
    seen: list[float] = []

    async def fake_run(argv, timeout, **kw):
        seen.append(timeout)
        raise asyncio.TimeoutError

    monkeypatch.setattr(engines.subproc, "run", fake_run)
    out = await engines._install_plan(None)
    assert seen == [engine_win.PLAN_BUDGET_S]
    assert out["ok"] is False and str(engine_win.PLAN_BUDGET_S) in out["reason"]


async def test_models_recover_never_forwards_raw_error_detail(monkeypatch):
    from pam.identity import trust

    monkeypatch.setattr(trust, "require", lambda *a, **k: None)

    async def with_detail(app, payload):
        return {"ok": False, "state": "failed", "error_detail": "HTTP 503: engine down",
                "recovery": {"error": "RuntimeError: /tmp/engine.log", "error_detail": "HTTP 503: raw"}}

    monkeypatch.setattr(recovery, "recover", with_detail)
    from types import SimpleNamespace
    app = SimpleNamespace(cfg=SimpleNamespace(language="zh"))
    route = next(r for r in engines.routes(app) if r.name == "models.recover")
    out = await route.fn({"action": "inspect"}, None)
    assert out["error_detail"] is None and "HTTP 503" not in str(out)
    assert out["recovery"]["error_detail"] is None and "RuntimeError" not in str(out) and "/tmp/" not in str(out)

    async def without_detail(app, payload):
        return {"ok": True, "state": "ready"}

    monkeypatch.setattr(recovery, "recover", without_detail)
    out = await route.fn({"action": "inspect"}, None)
    assert "error_detail" not in out


# ---------- engine_win: PowerShell fallback / 编码 / IPv6 / 代理 ----------


def _real_detect_env(tmp_path: Path) -> dict:
    return {
        "ENGINE_MEM_GB": "64",
        "ENGINE_DF_KB": str(900 * 1048576),
        "LOCALAPPDATA": str(tmp_path / "lad"),
        "APPDATA": str(tmp_path / "ad"),
    }


def test_engine_win_detect_real_powershell_fallback_recognizes_rtx_5060_ti(tmp_path):
    calls: list[tuple[list[str], float]] = []

    def fake_run(argv, timeout=60, env=None):
        calls.append((list(argv), timeout))
        if "nvidia-smi" in str(argv[0]).lower():
            return 124, "timed out"
        return 0, "NVIDIA GeForce RTX 5060 Ti, 16384\n"

    info = engine_win.detect(_real_detect_env(tmp_path), fake_run)
    assert info["hooked"] is False
    assert info["gpu"] == "NVIDIA GeForce RTX 5060 Ti" and info["vram_mb"] == 16384
    assert info["vendor"] == "nvidia" and info["gpu_count"] == 1 and info["bad_gpu"] == ""
    assert len(calls) == 2
    assert "nvidia-smi" in str(calls[0][0][0]).lower() and calls[0][1] == engine_win.NVIDIA_SMI_TIMEOUT_S
    ps_argv, ps_timeout = calls[1]
    assert ps_argv[0] == "powershell.exe" and ps_timeout == engine_win.POWERSHELL_ADAPTER_TIMEOUT_S
    assert ps_argv[-1].startswith("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; ")
    assert engine_win._nvidia_supported("NVIDIA GeForce RTX 5060 Ti") is True
    assert engine_win._nvidia_supported("NVIDIA GeForce RTX 4090") is True


@pytest.mark.parametrize("name", [
    "Quadro RTX 3000",
    "NVIDIA GeForce GTX 1660",
    "NVIDIA GeForce RTX 2080",
    "Intel(R) Arc(TM) A770 Graphics",
])
def test_engine_win_powershell_fallback_rejects_unsupported_gpus(tmp_path, name):
    def fake_run(argv, timeout=60, env=None):
        if "nvidia-smi" in str(argv[0]).lower():
            return 124, "timed out"
        return 0, f"{name}, 8192\n"

    info = engine_win.detect(_real_detect_env(tmp_path), fake_run)
    assert info["gpu_count"] == 0 and info["gpu"] == "" and info["bad_gpu"] == name
    assert engine_win._nvidia_supported(name) is False


def test_engine_win_decode_output_and_run_capture_raw_bytes(monkeypatch):
    assert engine_win._decode_output("浅显卡".encode("utf-8")) == "浅显卡"
    assert "中文" in engine_win._decode_output("NVIDIA 显卡, 中文".encode("gbk"))
    calls: list[dict] = []

    def fake_subprocess(argv, **kw):
        calls.append(kw)
        return SimpleNamespace(returncode=0, stdout="显卡".encode("utf-8"), stderr=b"")

    monkeypatch.setattr(engine_win.subprocess, "run", fake_subprocess)
    rc, out = engine_win._run(["x"], timeout=1)
    assert rc == 0 and out == "显卡"
    assert calls and calls[0].get("text") is not True


def test_engine_win_nvidia_smi_resolves_standard_windows_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_win.shutil, "which", lambda _name: None)
    env = {"SystemRoot": str(tmp_path / "Win"), "ProgramFiles": str(tmp_path / "PF")}
    assert engine_win._nvidia_smi(env) == "nvidia-smi"
    p1 = Path(env["SystemRoot"]) / "System32" / "nvidia-smi.exe"
    p1.parent.mkdir(parents=True)
    p1.write_text("x", encoding="utf-8")
    assert engine_win._nvidia_smi(env) == str(p1)
    p1.unlink()
    p2 = Path(env["ProgramFiles"]) / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe"
    p2.parent.mkdir(parents=True)
    p2.write_text("x", encoding="utf-8")
    assert engine_win._nvidia_smi(env) == str(p2)


class _IPv6HTTPServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6


@contextmanager
def _http_server(routes: dict[str, tuple[int, str, bytes]], host: str = "127.0.0.1"):
    class Handler(BaseHTTPRequestHandler):
        def _serve(self, method: str):
            status, ctype, body = routes.get(self.path, (404, "application/json", b"{}"))
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(body)

        def do_GET(self):
            self._serve("GET")

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            self._serve("POST")

        def log_message(self, *args):
            pass

    server_cls = _IPv6HTTPServer if host == "::1" else ThreadingHTTPServer
    server = server_cls((host, 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_engine_win_probe_falls_back_to_ipv6_loopback(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    routes = {"/v1/models": (200, "application/json", b'{"data":[]}')}
    with _http_server(routes, host="::1") as port:
        assert engine_win._probe(port, timeout=2) is True


def test_engine_win_fetch_bypasses_proxy_for_loopback(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    env = {"LOCALAPPDATA": str(tmp_path / "lad"), "APPDATA": str(tmp_path / "ad")}
    routes = {"/install.ps1": (200, "text/plain", b"# local ps1\n")}
    with _http_server(routes) as port:
        dest = tmp_path / "install.ps1"
        engine_win.Installer(env)._fetch(f"http://127.0.0.1:{port}/install.ps1", str(dest))
        assert dest.read_text(encoding="utf-8") == "# local ps1\n"


def test_engine_win_fetch_public_url_keeps_default_opener(tmp_path, monkeypatch):
    seen: list[tuple] = []

    class Resp:
        def __init__(self):
            self.left = b"ok"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, *args):
            data, self.left = self.left, b""
            return data

    class Opener:
        def open(self, req, timeout=None):
            return Resp()

    def fake_build(*handlers):
        seen.append(handlers)
        return Opener()

    monkeypatch.setattr(engine_win.urllib.request, "build_opener", fake_build)
    env = {"LOCALAPPDATA": str(tmp_path / "lad"), "APPDATA": str(tmp_path / "ad")}
    dest = tmp_path / "pub.ps1"
    engine_win.Installer(env)._fetch("https://example.com/install.ps1", str(dest))
    assert seen == [()] and dest.read_bytes() == b"ok"


# ---------- engines: 双栈回环探测 / IPv6 方括号 / models 回退 ----------


@pytest.fixture
async def app(tmp_path, monkeypatch):
    monkeypatch.delenv("PAM_DEV_PROVIDERS", raising=False)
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


async def test_engines_discover_and_port_ready_use_ipv6_loopback_and_models_fallback(app, monkeypatch):
    monkeypatch.setattr(engines, "_managed_markers", lambda: [])
    body = b'{"models": [{"id": "chat-model", "owned_by": "vllm", "max_model_len": 8192}]}'
    routes = {"/v1/models": (200, "application/json", body)}
    with _http_server(routes, host="::1") as port:
        monkeypatch.setattr(engines, "PORTS", (("vllm", port),))
        found = await engines.discover(app, lan=False)
        rows = [e for e in found["engines"] if e.get("port") == port]
        assert len(rows) == 1
        e = rows[0]
        assert e["kind"] == "vllm" and e["where"] == "local" and e["model"] == "chat-model" and e["n_ctx"] == 8192
        assert e["base_url"] == f"http://[::1]:{port}/v1"
        assert await engines._port_ready("vllm", port=port) is True
        assert await engines._port_ready("strata", port=port) is False


def test_engines_preserve_brackets_for_non_loopback_ipv6_endpoints():
    assert engines.normalize_endpoint("http://[fd00::1]:8080/v1/") == "http://[fd00::1]:8080"
    assert engines.normalize_endpoint("http://[fd00::1]:8080/prefix/v1") == "http://[fd00::1]:8080/prefix"
    assert engines._key("http://[fd00::1]:8080/v1") == ("http", "fd00::1", 8080, "")
    assert engines.normalize_endpoint("http://[::1]:8080/v1") == "http://127.0.0.1:8080"


# ---------- engine_probe: 自报 owned_by 不可信 / vllm 不误判 / models 回退 ----------


async def _engine_info_for(models_payload: dict, *, local: bool = True, extra_routes: dict | None = None) -> dict:
    routes = {"/v1/models": models_payload, **(extra_routes or {})}

    def handler(req: httpx.Request) -> httpx.Response:
        val = routes.get(req.url.path)
        if val is None:
            return httpx.Response(404, json={"error": "not found"})
        if isinstance(val, str):
            return httpx.Response(200, text=val, headers={"content-type": "text/plain"})
        return httpx.Response(200, json=val)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False)

    async def _unused(*a, **k):
        raise RuntimeError("unused")

    p = engine_probe.Probe(
        run=_unused, http=http, base="http://127.0.0.1:11434/v1", headers={}, wire_model="m1",
        opts={}, level="quick", local=local, paid=False, first_ms=0, warm_ms=0,
        first_token_s=10.0, budget_tokens=1000,
    )
    try:
        return await engine_probe.engine_info(p)
    finally:
        await http.aclose()


async def test_engine_info_untrusted_owned_by_does_not_spoof_kind_or_mislabel_vllm():
    info = await _engine_info_for({"data": [{"id": "m1", "owned_by": "system", "max_model_len": 8192}]})
    assert info["kind"] == "unknown" and info["n_ctx"] == 8192

    for owner in ("library", "organization_owner"):
        info = await _engine_info_for({"models": [{"id": "m1", "owned_by": owner, "context_length": 4096}]})
        assert info["kind"] == "unknown" and info["n_ctx"] == 4096, owner

    info = await _engine_info_for(
        {"models": [{"id": "m1", "owned_by": "library"}]},
        extra_routes={"/api/ps": {"models": [{"name": "m1", "context_length": 4096}]}},
    )
    assert info["kind"] == "ollama" and info["loaded"] is True and info["n_ctx"] == 4096

    # 远端 / 私网代理在 /v1/models 自报 owned_by=vllm/sglang 不再单独当作引擎身份；必须由特征接口确认
    assert (await _engine_info_for({"data": [{"id": "m1", "owned_by": "vllm"}]}))["kind"] == "unknown"
    assert (await _engine_info_for({"data": [{"id": "m1", "owned_by": "sglang"}]}))["kind"] == "unknown"
    assert (await _engine_info_for({"data": [{"id": "m1", "max_model_len": 8192}]}))["kind"] == "unknown"
    assert (await _engine_info_for({"data": [{"id": "m1", "owned_by": "vllm"}]},
                                   extra_routes={"/metrics": "vllm:num_requests_running{model=\"m1\"} 0.0\n"}))["kind"] == "vllm"
    assert (await _engine_info_for({"data": [{"id": "m1", "owned_by": "sglang"}]},
                                   extra_routes={"/get_server_info": {"model_path": "m1", "context_length": 8192,
                                                                      "max_running_requests": 4}}))["kind"] == "sglang"


async def test_engine_facts_supports_models_list_fallback():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/models":
            return httpx.Response(200, json={"models": [{"id": "m1", "max_model_len": 4096}]})
        return httpx.Response(404, json={"error": "not found"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False) as http:
        facts = await engine_probe.engine_facts(http, "http://127.0.0.1:11434/v1", {}, "m1")
    assert facts["ctx"] == 4096


# ---------- is_local_url + 回环代理卫生 ----------


@pytest.mark.parametrize("url", [
    "http://localhost:11434/v1",
    "http://127.0.0.1:8000",
    "http://127.0.0.2/x",
    "http://[::1]:8080/v1",
    "https://[::1]/",
    "[::1]",
    "[::1]:8080",
    "localhost",
])
def test_compute_kind_is_local_url_true(url):
    assert compute_kind.is_local_url(url) is True


@pytest.mark.parametrize("url", [
    "",
    "http://0.0.0.0:8000",
    "http://192.168.1.10:8000",
    "http://10.0.0.5",
    "http://172.16.0.1",
    "http://[fd00::1]:8080",
    "http://example.com",
    "http://localhost.example.com",
    "http://127.0.0.1.evil.example",
])
def test_compute_kind_is_local_url_false(url):
    assert compute_kind.is_local_url(url) is False


async def test_search_provider_clients_disable_env_proxy_but_keep_explicit_proxy(monkeypatch):
    seen: list[dict] = []

    async def handler(req):
        return httpx.Response(200, json={"ok": True})

    class Client(httpx.AsyncClient):
        def __init__(self, **kw):
            seen.append(dict(kw))
            kw.pop("proxy", None)
            super().__init__(**{**kw, "transport": httpx.MockTransport(handler)})

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    data = await sp_base.request_json("GET", "http://127.0.0.1:8080/search", proxy="http://127.0.0.1:7890")
    assert data == {"ok": True}
    assert seen[-1]["trust_env"] is False and seen[-1]["proxy"] == "http://127.0.0.1:7890"
    await sp_base.request_json("GET", "http://127.0.0.1:8080/search")
    assert seen[-1]["trust_env"] is False and "proxy" not in seen[-1]
    await sp_base.request_json("GET", "http://192.168.1.20:8080/search")
    assert seen[-1]["trust_env"] is False and "proxy" not in seen[-1]
    # 公网目标保留环境代理（HTTPS_PROXY / ALL_PROXY），显式代理照旧可用
    await sp_base.request_json("GET", "https://search.example.com/search")
    assert "trust_env" not in seen[-1] and "proxy" not in seen[-1]
    await sp_base.request_json("GET", "https://search.example.com/search", proxy="http://127.0.0.1:7890")
    assert "trust_env" not in seen[-1] and seen[-1]["proxy"] == "http://127.0.0.1:7890"

    p = GrokProvider(jobs_url="http://127.0.0.1:9999/v1/search/jobs", api_key="k", proxy="http://127.0.0.1:7890")
    c = p._client()
    await c.aclose()
    assert seen[-1]["trust_env"] is False and seen[-1]["proxy"] == "http://127.0.0.1:7890"
    p2 = GrokProvider(jobs_url="http://127.0.0.1:9999/v1/search/jobs", api_key="k")
    c2 = p2._client()
    await c2.aclose()
    assert seen[-1]["trust_env"] is False and "proxy" not in seen[-1]
    p3 = GrokProvider(jobs_url="https://grok.example/v1/search/jobs", api_key="k")
    c3 = p3._client()
    await c3.aclose()
    assert "trust_env" not in seen[-1] and "proxy" not in seen[-1]
    p4 = GrokProvider(jobs_url="https://grok.example/v1/search/jobs", api_key="k", proxy="http://127.0.0.1:7890")
    c4 = p4._client()
    await c4.aclose()
    assert "trust_env" not in seen[-1] and seen[-1]["proxy"] == "http://127.0.0.1:7890"


async def test_annual_report_post_bypasses_proxy_for_local_and_lan(monkeypatch):
    built: list[tuple] = []
    called: list[str] = []

    class Resp:
        def read(self):
            return b"{}"

        def close(self):
            pass

    class Opener:
        def open(self, req, timeout=None):
            built.append(("open", req.full_url, timeout))
            return Resp()

    def fake_build(*handlers):
        built.append(("build", handlers))
        return Opener()

    monkeypatch.setattr(annual_llm.urllib.request, "build_opener", fake_build)
    monkeypatch.setattr(annual_llm.urllib.request, "urlopen",
                        lambda req, timeout=None: (called.append(req.full_url), Resp())[1])

    for url in (
        "http://127.0.0.1:11434/v1/chat/completions",
        "http://[::1]:8080/v1/chat/completions",
        "http://192.168.1.50:8080/v1/chat/completions",
    ):
        built.clear()
        called.clear()
        assert annual_llm._post(url, b"{}", "", 5) is not None
        assert not called, url
        builds = [x[1] for x in built if x[0] == "build"]
        assert builds and len(builds[0]) == 1 and isinstance(builds[0][0], urllib.request.ProxyHandler), url
        assert builds[0][0].proxies == {}, url

    built.clear()
    called.clear()
    annual_llm._post("https://api.deepseek.com/v1/chat/completions", b"{}", "", 5)
    assert called == ["https://api.deepseek.com/v1/chat/completions"]
    assert not [x for x in built if x[0] == "build"]


def test_inspiration_opener_bypasses_proxy_for_local_and_lan(monkeypatch):
    built: list[tuple] = []

    def fake_build(*handlers):
        built.append(handlers)
        return object()

    monkeypatch.setattr(inspiration_remote.urllib.request, "build_opener", fake_build)
    for url in ("http://127.0.0.1:8080/inspiration/index.json", "http://192.168.1.7/inspiration/index.json"):
        built.clear()
        assert inspiration_remote._opener_for(url) is not None
        handlers = built[-1]
        assert any(isinstance(h, urllib.request.ProxyHandler) and h.proxies == {} for h in handlers), url
        assert inspiration_remote._SameOriginAuth in handlers, url

    built.clear()
    assert inspiration_remote._opener_for("https://site.example/inspiration/index.json") is inspiration_remote._OPENER
    assert built == []


def test_agent_ingest_inject_curl_bypasses_proxy_for_loopback(tmp_path):
    curl_lines = [ln for ln in inject.SH.splitlines() if "curl" in ln]
    assert curl_lines and all("--noproxy '*'" in ln for ln in curl_lines)
    inject.write_scripts(tmp_path / "hooks", "http://127.0.0.1:18810/v1/ingest/agent_hook", "tok")
    sh = (tmp_path / "hooks" / f"{inject.MARKER}.sh").read_text(encoding="utf-8")
    assert "--noproxy '*'" in sh
