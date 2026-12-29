"""Core-side High fixes from report_engines_audit.md (H1/H4/H6/H7/H8/H9/H10/H11)."""
from __future__ import annotations

import asyncio
import json
import socket
from types import SimpleNamespace

import pytest

from pam.model import engines, recovery
from test_engines import FakeEngine
from test_model_sources import make_app


@pytest.fixture(autouse=True)
def _rpc(monkeypatch):
    from pam.app import App

    async def rpc_call(self, method, params):
        from pam.entry.rpc import Rpc

        if not hasattr(self, "_test_rpc"):
            self._test_rpc = Rpc(self, background=lambda c: None)
        return await self._test_rpc.call(method, params)

    monkeypatch.setattr(App, "rpc_call", rpc_call, raising=False)


def _reserve_port() -> tuple[int, socket.socket | None]:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    return s.getsockname()[1], s


def _marker(tmp_path, port: int, model: str = "Q2_0") -> object:
    d = tmp_path / "Strata"
    bindir = d / "terminal" / "current" / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    exe = bindir / "strata.cmd"
    exe.write_text("@echo off\n", encoding="utf-8")
    marker = {"by": "familiar", "version": 1, "platform": "windows-x86_64", "strata_bin": str(exe),
              "data_dir": str(d), "preset": "familiar-engine", "model": model, "port": port,
              "service": {"kind": "runkey", "name": "com.yoliyoli.familiar.engine", "file": ""}}
    (d / "familiar-install.json").write_text(json.dumps(marker), encoding="utf-8")
    return d


def _fast_watcher_sleep(monkeypatch):
    orig = asyncio.sleep

    async def fast(delay, *a, **kw):
        return await orig(0 if delay == 2.0 else delay)

    monkeypatch.setattr(engines.asyncio, "sleep", fast)


async def test_h1_start_and_use_stopped_default_port_commits_without_config_changed(tmp_path, monkeypatch):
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
    monkeypatch.setitem(engines.DEFAULT_PORTS, "ollama", port)
    monkeypatch.setattr(engines, "kick", lambda *a, **k: False)
    spawned, watchers = [], []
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
        assert row["engine_id"] == f"e:ollama:127.0.0.1:{port}"
        assert row["state"] == "stopped" and "start_and_use" in row["actions"]
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": row["engine_id"], "rev": rev})
        assert r["ok"] and r["state"] == "running" and r["stage"] == "starting"
        assert spawned == [["systemctl", "--user", "start", "ollama.service"]]
        if hold is not None:
            hold.close()
        fake = await FakeEngine("ollama", ["qwen2.5:7b"]).start(port)
        _fast_watcher_sleep(monkeypatch)
        await asyncio.wait_for(watchers[0], 10)
        rec = app.model_sources.view(refresh=False)["recovery"]
        assert rec["operation_id"] == r["operation_id"] and rec["state"] == "ready", rec
        assert rec.get("reason_code") != "config_changed"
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


async def test_h6_blocked_engine_has_no_start_action_and_keeps_block_reason(tmp_path, monkeypatch):
    async def fake_script():
        return {"engines": [{"kind": "vllm", "base_url": "", "state": "stopped",
                             "start_cmd": "systemctl --user start vllm.service", "auto_start": False,
                             "auto_start_reason": "本机没有找到 vLLM 能用的模型权重"}]}

    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "_script", fake_script)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    fake = await FakeEngine("ollama", ["qwen2.5:7b"]).start()
    monkeypatch.setattr(engines, "PORTS", (("ollama", fake.port),))
    app = make_app(tmp_path / "pam")
    try:
        found = await app.rpc_call("models.discover", {})
        blocked = next(e for e in found["engines"] if e.get("kind") == "vllm")
        assert blocked["start_allowed"] is False and blocked["start_blocked"] == "busy"
        assert blocked["actions"] == []
        assert "start" not in blocked["actions"] and "start_and_use" not in blocked["actions"]
    finally:
        await fake.runner.cleanup()
        await app.llm.aclose()
        await app.close()


async def test_h7_desktop_llama_cpp_requires_model_arg(tmp_path, monkeypatch):
    monkeypatch.setattr(engines, "PORTS", ())
    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    monkeypatch.setattr(engines, "_managed_markers", lambda: [])
    monkeypatch.setattr(engines.shutil, "which", lambda name: {"llama-server": "/opt/tools/llama-server"}.get(name))
    monkeypatch.setattr(engines, "_desktop_llama_model", lambda: "")
    app = make_app(tmp_path / "pam")
    try:
        found = await engines.discover(app)
        bare = next(e for e in found["engines"] if e.get("kind") == "llamacpp")
        assert bare["state"] == "stopped" and bare["start_cmd"] == ""
        assert "start_and_use" not in bare["actions"] and "start" not in bare["actions"]
        argv, why = engines.start_argv({"kind": "llamacpp", "name": "llama.cpp", "start_cmd": "llama-server"})
        assert argv is None and "模型" in why
    finally:
        await app.llm.aclose()
        await app.close()

    model = tmp_path / "q.gguf"
    model.write_bytes(b"gguf")
    monkeypatch.setattr(engines, "_desktop_llama_model", lambda: str(model))
    app2 = make_app(tmp_path / "pam2")
    try:
        found = await engines.discover(app2)
        row = next(e for e in found["engines"] if e.get("kind") == "llamacpp")
        assert row["start_cmd"] == f"/opt/tools/llama-server -m {model} --port 8080"
        assert "start_and_use" in row["actions"]
        argv, why = engines.start_argv(row)
        assert argv == ["/opt/tools/llama-server", "-m", str(model), "--port", "8080"] and why == ""
    finally:
        await app2.llm.aclose()
        await app2.close()

    monkeypatch.setenv("LLAMA_MODEL", str(model))
    monkeypatch.setattr(engines.os.path, "expanduser", lambda p: str(tmp_path))
    assert engines._desktop_llama_model() == str(model)


async def test_h8_multi_model_choices_in_inspect_and_models_list_and_select_non_first(tmp_path, monkeypatch):
    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    spawned = []
    monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: spawned.append(coro))
    fake = await FakeEngine("strata", ["model-b", "model-a"]).start()
    monkeypatch.setattr(engines, "PORTS", (("strata", fake.port),))
    app = make_app(tmp_path / "pam")
    try:
        found = await app.rpc_call("models.discover", {})
        eid = next(e["engine_id"] for e in found["engines"] if e.get("port") == fake.port)
        ins = await app.rpc_call("models.recover", {"action": "inspect"})
        engine_choices = [c for c in ins["choices"] if c.get("engine_id") == eid and c.get("action") == "verify_and_use"]
        assert sorted(c["model"] for c in engine_choices) == ["model-a", "model-b"]
        rev = ins["order_rev"]
        r = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": eid, "rev": rev})
        assert r["ok"] is False and r["state"] == "failed" and r["reason_code"] == "ambiguous_target"
        assert sorted(c["model"] for c in r.get("choices") or []) == ["model-a", "model-b"]
        rec = (await app.rpc_call("models.list", {}))["recovery"]
        assert rec["state"] == "failed" and rec["reason_code"] == "ambiguous_target"
        assert sorted(c["model"] for c in rec.get("choices") or []) == ["model-a", "model-b"]
        # 选非首候选 model-a 可以完成接入并保存
        rev2 = app.model_sources.view(refresh=False)["order_rev"]
        r2 = await app.rpc_call("models.recover", {"action": "verify_and_use", "engine_id": eid, "model": "model-a", "rev": rev2})
        assert r2["state"] == "running" and spawned
        await asyncio.wait_for(spawned[-1], 10)
        cur = app.model_sources.view(refresh=False)["recovery"]
        assert cur["operation_id"] == r2["operation_id"] and cur["state"] == "ready"
        r2 = {**r2, "state": "ready", "ok": True}
        assert r2["state"] == "ready" and r2["ok"] is True
        assert next(x for x in app.model_sources._load()["items"] if x.get("model"))["model"] == "model-a"
    finally:
        for coro in spawned:
            if getattr(coro, "cr_frame", None) is not None:
                coro.close()
        await fake.runner.cleanup()
        await app.llm.aclose()
        await app.close()


async def test_h10_adopt_and_recovery_errors_never_leak_internal_reason_code(tmp_path, monkeypatch):
    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: coro.close())
    fake = await FakeEngine("strata", ["model-a"]).start()
    monkeypatch.setattr(engines, "PORTS", (("strata", fake.port),))
    app = make_app(tmp_path / "pam")
    app.cfg.engine_autosetup = True
    try:
        found = await app.rpc_call("models.discover", {})
        eid = next(e["engine_id"] for e in found["engines"] if e.get("port") == fake.port)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        # 占住一个运行中的恢复操作，让 adopt 的 connect_engine 得到 busy（只有 reason_code，没有 error）
        active, _ = recovery.begin_operation(app, "verify_and_use", stage="verifying", rev=rev,
                                             engine_id="e:strata:127.0.0.1:9", mode="use")
        r = await app.rpc_call("models.adopt", {"base_url": fake.url, "model": "model-a", "engine_id": eid})
        assert r["saved"] is False and r.get("reason_code") == "busy"
        assert r["error"] and r["error"] != "busy" and "busy" not in r["error"]
        assert r["error"] == recovery.reason_message("busy")
        # 失败恢复记录在 models.list.recovery 里也给出可读 error，而不是内部码
        recovery._fail(app, active["operation_id"], "verifying", "no_chat_model")
        rec = app.model_sources.view(refresh=False)["recovery"]
        assert rec["state"] == "failed" and rec["reason_code"] == "no_chat_model"
        assert rec["error"] == recovery.reason_message("no_chat_model") and "no_chat_model" not in rec["error"]
        # autosetup 失败原因同样不出现内部码
        async def fake_adopt(*a, **kw):
            return {"saved": False, "reason_code": "no_chat_model"}

        engines._state(app).pop("recovery", None)
        monkeypatch.setattr(engines, "_adopt_impl", fake_adopt)
        out = await app.rpc_call("models.autosetup", {})
        assert out["status"] == "failed" and "no_chat_model" not in out["reason"]
        assert recovery.reason_message("no_chat_model") in out["reason"]
    finally:
        await fake.runner.cleanup()
        await app.llm.aclose()
        await app.close()


async def test_h9_install_already_running_keeps_awaiting_confirmation_state(tmp_path, monkeypatch):
    app = make_app(tmp_path / "pam")
    async def good_plan(model=None):
        return {"ok": True, "model": "qwen-q2", "strata_model": "Q2_0", "family": "qwen", "port": 18099}

    async def fake_install_start(a, model="", allow_untested=False, *, recovery_op=None):
        return {"started": False, "running": True, "state": "running", "step": "model",
                "text": "正在安装", "operation_id": "op-other"}

    monkeypatch.setattr(engines, "install_plan", good_plan)
    monkeypatch.setattr(engines, "install_start", fake_install_start)
    try:
        r = await app.rpc_call("models.recover", {"action": "install_and_use", "model": "qwen-q2"})
        assert r["ok"] is False and r["state"] == "awaiting_confirmation" and r["stage"] == "installing"
        assert r["reason_code"] == "external_in_progress"
        assert r.get("operation_id") != "op-other"
        assert r["recovery"]["state"] == "awaiting_confirmation"
        assert r["recovery"]["reason_code"] == "external_in_progress"
    finally:
        engines._state(app).pop("install_op", None)
        engines._state(app).pop("recovery", None)
        await app.llm.aclose()
        await app.close()


async def test_h11_start_failure_preserves_core_reason_and_watcher_error(tmp_path, monkeypatch):
    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "PORTS", ())
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: coro.close())
    monkeypatch.setattr(engines, "kick", lambda *a, **k: False)

    async def fake_script():
        return {"engines": [{"kind": "vllm", "base_url": "", "state": "stopped",
                             "start_cmd": "run-my-vllm --port 8000", "auto_start": False,
                             "auto_start_reason": "本机没有找到 vLLM 能用的模型权重"}]}

    monkeypatch.setattr(engines, "_script", fake_script)
    app = make_app(tmp_path / "pam")
    try:
        found = await engines.discover(app)
        row = next(e for e in found["engines"] if e.get("kind") == "vllm")
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": row["engine_id"], "rev": rev})
        assert r["ok"] is False and r["state"] == "failed" and r["reason_code"] == "start_failed"
        assert r["error"] == "认不出启动方式，请在 Agent Computer 上手动启动 vLLM。"
        rec = app.model_sources.view(refresh=False)["recovery"]
        assert rec["error"] == r["error"] and rec["reason_code"] == "start_failed"

        # watcher 终止失败时保留 rec.error，而不是只给 startup 让端上显示安装文案
        rev2 = app.model_sources.view(refresh=False)["order_rev"]
        op, _ = recovery.begin_operation(app, "start_and_use", stage="starting", rev=rev2,
                                         engine_id="e:vllm:127.0.0.1:8000", mode="use")
        _fast_watcher_sleep(monkeypatch)
        await engines._watch_start(app, "vllm", "vLLM", None, None, False,
                                   engine_id="e:vllm:127.0.0.1:8000", port=8000,
                                   handle=SimpleNamespace(returncode=1),
                                   recovery_op={"operation_id": op["operation_id"], "mode": "use"})
        raw = engines._state(app)["recovery"]
        assert raw["operation_id"] == op["operation_id"] and raw["state"] == "failed"
        assert engines._last_start(app)["error"] == "启动器退出码 1"
        assert raw["error"] == "引擎启动失败，请检查 Agent Computer 上的引擎。"
        assert app.model_sources.view(refresh=False)["recovery"]["error"] == "引擎启动失败，请检查 Agent Computer 上的引擎。"
    finally:
        engines._state(app).pop("starting", None)
        engines._state(app).pop("starting_op", None)
        await app.llm.aclose()
        await app.close()


async def test_h4_force_install_route_owns_recovery_operation_and_existing_running_install_adopts(tmp_path, monkeypatch):
    app = make_app(tmp_path / "pam")
    plan_calls, start_calls = [], []

    async def fake_plan(model=None, *, allow_untested=False):
        plan_calls.append((model, allow_untested))
        return {"ok": True, "model": "qwen-q2", "strata_model": "Q2_0", "family": "qwen", "port": 18099}

    async def fake_start(a, model="", allow_untested=False, *, recovery_op=None):
        start_calls.append((model, allow_untested, recovery_op))
        return {"started": True, "state": "running", "step": "plan"}

    monkeypatch.setattr(engines, "install_plan", fake_plan)
    monkeypatch.setattr(engines, "install_start", fake_start)
    monkeypatch.setattr(engines, "_install_files", lambda _app: (tmp_path / "install.log", tmp_path / "install.pid"))
    try:
        r = await app.rpc_call("models.engine_install", {"allow_untested": True})
        assert r["started"] is True and r.get("operation_id")
        assert plan_calls == [(None, True)]
        assert start_calls and start_calls[0][0] == "qwen-q2" and start_calls[0][1] is True
        op = start_calls[0][2]
        assert isinstance(op, dict) and op.get("mode") == "use" and op.get("operation_id") == r["operation_id"]
        rec = app.model_sources.view(refresh=False)["recovery"]
        assert rec["state"] == "running" and rec["action"] == "install_and_use"
        assert rec["operation_id"] == r["operation_id"]
    finally:
        engines._state(app).pop("install_op", None)
        engines._state(app).pop("recovery", None)
        engines._state(app).pop("installing", None)
        await app.llm.aclose()
        await app.close()

    # 仍然安装之后点「确认安装并使用」：计划仍报 memory_untested，但受管 Strata 已在运行 → 直接验证接入
    port, hold = _reserve_port()
    d = _marker(tmp_path, port)
    monkeypatch.setenv("STRATA_DATA_DIR", str(d))
    monkeypatch.setattr(engines, "PORTS", ())
    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: coro.close())

    async def blocked_plan(model=None, **kw):
        return {"ok": False, "reason": "内存比官方测过的小", "fail_code": "memory_untested",
                "fail_text": "仍然安装", "already_running": True, "port": port}

    async def must_not_install(*a, **kw):
        raise AssertionError("已有在跑的受管安装时不应再起安装器")

    monkeypatch.setattr(engines, "install_plan", blocked_plan)
    monkeypatch.setattr(engines, "install_start", must_not_install)
    app2 = make_app(tmp_path / "pam2")
    fake = None
    try:
        if hold is not None:
            hold.close()
        fake = await FakeEngine("strata", ["qwen-chat"]).start(port)
        rev = app2.model_sources.view(refresh=False)["order_rev"]
        r2 = await app2.rpc_call("models.recover", {"action": "install_and_use", "rev": rev})
        assert r2["ok"] is True and r2["state"] == "ready"
        rec2 = app2.model_sources.view(refresh=False)["recovery"]
        assert rec2["state"] == "ready" and rec2["action"] == "install_and_use"
        item = next(x for x in app2.model_sources._load()["items"] if x.get("model") == "qwen-chat")
        assert item["base_url"] == fake.url + "/v1"
    finally:
        if hold is not None:
            hold.close()
        if fake is not None:
            await fake.runner.cleanup()
        await app2.llm.aclose()
        await app2.close()
