"""RC6 Core 统一来源健康、定向自检与原生恢复回归。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from pam.model import engines
from test_model_sources import KEY_A, KEY_B, add, make_app, server, mapp  # noqa: F401
from conftest import bg_tasks

PLATFORM = "platform"


async def settle_recover(app, r: dict, timeout: float = 15.0) -> dict:
    """等待异步 models.recover 操作到达终态，并整理成原同步调用同形的结果。"""
    from pam.model import recovery

    if not isinstance(r, dict) or r.get("state") != "running":
        return r
    op_id = r.get("operation_id")
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        op = recovery._current_op(app)
        if isinstance(op, dict) and op.get("operation_id") == op_id and op.get("state") != "running":
            ready = op.get("state") == "ready"
            out = {**r, "ok": ready, "state": op.get("state"), "stage": op.get("stage"),
                   "source_id": op.get("source_id"), "operation_id": op_id,
                   "recovery": recovery._public_op(app, op), "order_rev": recovery._revision(app)}
            if not ready and op.get("reason_code"):
                out["reason_code"] = op["reason_code"]
            if op.get("error"):
                out["error"] = op["error"]
            if op.get("choices"):
                out["choices"] = op["choices"]
            if isinstance(op.get("test"), dict):
                out["test"] = op["test"]
            if op.get("source_id"):
                out["id"] = op["source_id"]
            return out
        await asyncio.sleep(0.01)
    raise AssertionError(f"恢复操作 {op_id} 在 {timeout}s 内没有到达终态")


@pytest.fixture(autouse=True)
def _rpc(monkeypatch):
    from pam.app import App

    async def rpc_call(self, method, params):
        from pam.entry.rpc import Rpc
        if not hasattr(self, "_test_rpc"):
            self._test_rpc = Rpc(self, background=lambda c: None)
        return await self._test_rpc.call(method, params)
    monkeypatch.setattr(App, "rpc_call", rpc_call, raising=False)


async def test_known_offline_source_is_not_retried_as_last_route(server, tmp_path):
    app = make_app(tmp_path / "pam")
    try:
        a = (await add(app, server, "a", KEY_A))["id"]
        await app.rpc_call("models.order", {"order": [a, PLATFORM], "disabled": [PLATFORM]})
        server.mode["a"] = "down"
        server.calls.clear()
        with pytest.raises(Exception):
            await app.llm.chat([{"role": "user", "content": "hi"}])
        n = len(server.calls)
        assert n > 0
        v = app.model_sources.view(refresh=False)
        row = next(s for s in v["sources"] if s["id"] == a)
        assert v["usable"] is True  # 旧契约：配置还在
        assert v["chat_state"] == "blocked" and v["active_id"] is None
        assert row["availability"] == "offline" and row["reason_code"] == "upstream"
        assert row["health"] == "cooling" and row["retry_after_s"] and row["actions"]
        assert v["recovery"]["recommended_action"] == "inspect_local"
        with pytest.raises(Exception):
            await app.llm.chat([{"role": "user", "content": "again"}])
        assert len(server.calls) == n  # 明确离线后只剩最后一条也不重复打上游
    finally:
        await app.llm.aclose()
        await app.close()


async def test_platform_retest_locks_failed_provider_and_changes_no_config(server, tmp_path):
    (tmp_path / "config.toml").write_text(
        f'[[providers]]\nname = "first"\nbase_url = "{server.url}/a/v1"\nmodels = ["*"]\n'
        f'[[providers]]\nname = "second"\nbase_url = "{server.url}/b/v1"\nmodels = ["*"]\n')
    app = make_app(tmp_path)
    try:
        v0 = app.model_sources.view(refresh=False)
        rev0, order0, disabled0 = v0["order_rev"], list(app.cfg.sources), list(app.cfg.disabled_models)
        server.mode["a"] = "down"
        server.calls.clear()
        # 最近一次真实聊天目标是 first；它失败，另一个 Provider 正常也不能把平台自检冒充成功。
        base = app.cfg.base_model_for("chat")
        app.llm.served["chat"] = (base, "first", 1.0)
        app.llm._served_generation["chat"] = app.llm._generation
        r = await app.rpc_call("models.test", {"id": "platform", "level": "basic"})
        assert r["ok"] is False and r["source_id"] == "platform"
        assert any(p == "a" for p, _ in server.calls) and not any(p == "b" for p, _ in server.calls)
        assert not [s for s in app.model_sources.view(refresh=False)["sources"] if s["kind"] == "user"]
        assert app.model_sources._load()["order"] == []  # 没有创建平台 KV 条目
        assert app.model_sources.view(refresh=False)["order_rev"] == rev0
        assert list(app.cfg.sources) == order0 and list(app.cfg.disabled_models) == disabled0
        # 修复后同一条显式 platform 自检成功，不增来源、不改顺序
        server.mode["a"] = "ok"
        r = await app.rpc_call("models.test", {"id": "platform", "level": "basic"})
        assert r["ok"] is True and r["checks"][0]["state"] == "pass" and r["summary"]
        assert not [s for s in app.model_sources.view(refresh=False)["sources"] if s["kind"] == "user"]
    finally:
        await app.llm.aclose()
        await app.close()


async def test_platform_preference_after_engine_chat_uses_configured_primary(server, tmp_path, monkeypatch):
    from test_engines import FakeEngine
    from test_model_sources import _assert_device_capacity, _expect_source_updates

    strata = await FakeEngine("strata", ["qwen-chat"]).start()
    monkeypatch.setattr(engines, "PORTS", (("strata", strata.port),))
    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    (tmp_path / "config.toml").write_text(
        '[models]\nchat = "primary"\nfallback = ["secondary"]\n'
        f'[[providers]]\nname = "ds"\nbase_url = "{server.url}/ds/v1"\n'
        'models = ["primary"]\nconcurrency = 4\nupstream = { primary = "deepseek-chat" }\n'
        f'[[providers]]\nname = "strata"\nbase_url = "{strata.url}/v1"\n'
        'models = ["secondary"]\nconcurrency = 1\nupstream = { secondary = "qwen-chat" }\n')
    app = make_app(tmp_path)
    ms = app.model_sources

    async def select(**target):
        req = {"action": "verify_and_use", "rev": ms.view(refresh=False)["order_rev"], **target}
        return await settle_recover(app, await app.rpc_call("models.recover", req))

    try:
        assert ms.view(refresh=False)["sources"][0]["model"] == "deepseek-chat"
        await _assert_device_capacity(app, 4)
        other = (await add(app, server, "lan", KEY_A))["id"]
        found = await app.rpc_call("models.discover", {})
        engine = next(e for e in found["engines"] if e.get("port") == strata.port)
        async with _expect_source_updates(app, devices=1):
            assert (await select(engine_id=engine["engine_id"], model=engine["model"]))["ok"]
        assert ms.platform_chat_target()["provider_name"] == "strata"
        await _assert_device_capacity(app, 1)
        current = ms.view(refresh=False)["sources"][0]
        assert (current["model"], current["default_model"]) == ("qwen-chat", "deepseek-chat")
        assert (await app.llm.chat([{"role": "user", "content": "hi"}], role="chat")).provider == "strata"
        assert (await select(source_id=other))["ok"]
        assert app.llm.served_chat()[1] == "strata"  # 中间没有在其他来源发消息
        assert next(s for s in ms.view(refresh=False)["sources"] if s["id"] == PLATFORM)["model"] == "deepseek-chat"
        assert (await select(source_id=PLATFORM))["ok"]
        assert ms.platform_chat_target()["provider_name"] == "ds"
        await _assert_device_capacity(app, 4)
        assert ms.view(refresh=False)["sources"][0]["model"] == "deepseek-chat"
        assert (await app.llm.chat([{"role": "user", "content": "hi"}], role="chat")).provider == "ds"
        server.mode["ds"] = "down"
        assert (await app.llm.chat([{"role": "user", "content": "hi"}], role="chat")).provider == "strata"
        assert ms.view(refresh=False)["sources"][0]["model"] == "qwen-chat"
    finally:
        await app.llm.aclose()
        await app.close()
        await strata.runner.cleanup()


async def test_setup_test_rejects_placeholders_and_selects_single_platform(server, tmp_path):
    from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext, bind

    (tmp_path / "config.toml").write_text(f'[[providers]]\nname = "first"\nbase_url = "{server.url}/a/v1"\nmodels = ["*"]\n')
    app = make_app(tmp_path)
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    try:
        async def call(action, **kw):
            return await bind(app.tools.get("setup"), action).handler(app, ctx, {"action": action, **kw})
        server.calls.clear()
        bad = await call("test", id="p1")
        assert "没有这个模型来源" in bad["error"] and not server.calls
        r = await call("test", id="platform", level="basic")
        assert r["ok"] and r["id"] == "platform" and any(p == "a" for p, _ in server.calls)
        noid = await call("test", level="basic")
        assert noid["ok"] and noid["id"] == "platform"
    finally:
        await app.llm.aclose()
        await app.close()


async def test_recover_verify_enables_pins_and_sets_recovery(server, tmp_path):
    app = make_app(tmp_path / "pam")
    try:
        a = (await add(app, server, "a", KEY_A))["id"]
        b = (await add(app, server, "b", KEY_B))["id"]
        await app.rpc_call("models.order", {"order": [a, b, PLATFORM], "disabled": [a, PLATFORM]})
        app.model_sources.mark_served(b)
        before = app.model_sources.view(refresh=False)
        assert before["active_id"] == b and before["last_served_id"] == b
        server.mode["a"] = "ok"
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r = await settle_recover(app, await app.rpc_call("models.recover", {"action": "verify_and_use", "source_id": a, "rev": rev}))
        assert r["ok"] and r["state"] == "ready" and r["source_id"] == a and r["test"]["ok"]
        v = app.model_sources.view(refresh=False)
        assert v["sources"][0]["id"] == a and next(s for s in v["sources"] if s["id"] == a)["enabled"]
        assert v["preferred_id"] == a and v["chat_state"] == "ready" and v["recovery"]["state"] == "ready"
        assert v["active_id"] == a and v["last_served_id"] == b
        assert v["recovery"]["recommended_action"] == "none"
        assert v["recovery"]["version"] == 2 and v["recovery"]["single_commit"] is True and v["recovery"]["precise_targets"] is True
    finally:
        await app.llm.aclose()
        await app.close()


async def test_order_changes_active_route_but_preserves_last_served(server, tmp_path):
    app = make_app(tmp_path / "pam")
    try:
        a = (await add(app, server, "a", KEY_A))["id"]
        b = (await add(app, server, "b", KEY_B))["id"]
        await app.rpc_call("models.order", {"order": [a, b, PLATFORM], "disabled": [PLATFORM]})
        app.model_sources.mark_served(a)
        before = app.model_sources.view(refresh=False)
        assert before["preferred_id"] == a and before["active_id"] == a and before["last_served_id"] == a

        after = await app.rpc_call("models.order", {"order": [b, a, PLATFORM], "disabled": [PLATFORM]})
        assert after["preferred_id"] == b and after["active_id"] == b
        assert after["last_served_id"] == a

        ap = next(p for p in app.cfg.providers if p.name.endswith("#" + a))
        app.llm.health.invalidate({ap.name})
        unknown_first = await app.rpc_call("models.order", {"order": [a, b, PLATFORM], "disabled": [PLATFORM]})
        by_id = {row["id"]: row for row in unknown_first["sources"]}
        assert by_id[a]["availability"] == "unverified" and by_id[b]["availability"] == "ready"
        assert unknown_first["preferred_id"] == a and unknown_first["active_id"] is None
        assert unknown_first["in_use"] == a and unknown_first["last_served_id"] == a
    finally:
        await app.llm.aclose()
        await app.close()


async def test_recover_inspect_is_readonly_and_returns_choices(server, tmp_path):
    app = make_app(tmp_path / "pam")
    try:
        r = await app.rpc_call("models.recover", {"action": "inspect"})
        assert r["ok"] and r["state"] in ("awaiting_confirmation", "blocked")
        assert "engines" in r and "choices" in r and r["order_rev"] == app.model_sources.view(refresh=False)["order_rev"]
        assert r["recovery"]["version"] == 2 and r["recovery"]["single_commit"] is True and r["recovery"]["precise_targets"] is True
        assert not app.model_sources._load()["items"]
    finally:
        await app.llm.aclose()
        await app.close()


async def test_managed_windows_marker_discovers_stopped_and_recover_start(server, tmp_path, monkeypatch):
    d = tmp_path / "Strata"
    bindir = d / "terminal" / "current" / "bin"
    bindir.mkdir(parents=True)
    exe = bindir / "strata.cmd"
    exe.write_text("@echo off\n", encoding="utf-8")
    marker = {"by": "familiar", "version": 1, "platform": "windows-x86_64", "strata_bin": str(exe),
              "data_dir": str(d), "state_dir": str(d / "logs"), "config_dir": str(tmp_path / "roaming"),
              "preset": "familiar-engine", "model": "qwen-q2", "port": 18899,
              "service": {"kind": "runkey", "name": "com.yoliyoli.familiar.engine", "file": ""}}
    (d / "familiar-install.json").write_text(json.dumps(marker), encoding="utf-8")
    monkeypatch.setenv("STRATA_DATA_DIR", str(d))
    monkeypatch.setattr(engines, "PORTS", ())
    monkeypatch.setattr(engines, "SCRIPT", None)
    app = make_app(tmp_path / "pam")
    spawned = []
    async def fake_start(argv, **kw):
        spawned.append(list(argv))
        return SimpleNamespace(pid=4242, returncode=None)
    async def fake_watch(*a, **kw):
        return None
    monkeypatch.setattr(engines.subproc, "start", fake_start)
    monkeypatch.setattr(engines, "_watch_start", fake_watch)
    monkeypatch.setattr(engines, "kick", lambda *a, **k: False)
    try:
        found = await app.rpc_call("models.discover", {})
        row = next(e for e in found["engines"] if e.get("installation") == "managed")
        assert row["state"] == "stopped" and row["engine_id"] and row["chat_capable"] is None
        assert row["start_allowed"] is True and "start_and_use" in row["actions"]
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": row["engine_id"], "rev": rev})
        assert r["ok"] and r["state"] == "running" and r["stage"] == "starting" and r["operation_id"]
        assert spawned and spawned[0][-2:] == ["--no-tui", "--yes"]
        assert "launch" in spawned[0] and str(exe) in spawned[0]
    finally:
        engines._state(app).pop("starting", None)
        engines._state(app).pop("starting_op", None)
        await app.llm.aclose()
        await app.close()


async def test_broken_managed_marker_is_not_startable(tmp_path, monkeypatch):
    d = tmp_path / "Strata"
    d.mkdir()
    (d / "familiar-install.json").write_text(json.dumps({
        "by": "familiar", "version": 1, "platform": "windows-x86_64", "strata_bin": str(d / "missing.exe"),
        "data_dir": str(d), "preset": "familiar-engine", "port": 18899,
        "service": {"kind": "runkey", "name": "x"}}), encoding="utf-8")
    monkeypatch.setenv("STRATA_DATA_DIR", str(d))
    monkeypatch.setattr(engines, "PORTS", ())
    monkeypatch.setattr(engines, "SCRIPT", None)
    app = make_app(tmp_path / "pam")
    try:
        e = (await app.rpc_call("models.discover", {}))["engines"][0]
        assert e["state"] == "failed" and "start_and_use" not in e["actions"]
    finally:
        await app.llm.aclose()
        await app.close()


async def test_complete_engine_use_verifies_adopts_and_pins_idempotently(tmp_path, monkeypatch):
    from pam.model import recovery
    from test_engines import FakeEngine

    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: coro.close())
    fake = await FakeEngine("strata", ["qwen-chat"]).start()
    monkeypatch.setattr(engines, "PORTS", (("strata", fake.port),))
    d = tmp_path / "Strata"
    bindir = d / "terminal" / "current" / "bin"
    bindir.mkdir(parents=True)
    exe = bindir / "strata.cmd"
    exe.write_text("@echo off\n", encoding="utf-8")
    marker = {"by": "familiar", "version": 1, "platform": "windows-x86_64", "strata_bin": str(exe),
              "data_dir": str(d), "state_dir": str(d / "logs"), "config_dir": str(tmp_path / "roaming"),
              "preset": "familiar-engine", "model": "qwen-chat", "port": fake.port,
              "service": {"kind": "runkey", "name": "com.yoliyoli.familiar.engine", "file": ""}}
    (d / "familiar-install.json").write_text(json.dumps(marker), encoding="utf-8")
    monkeypatch.setenv("STRATA_DATA_DIR", str(d))
    app = make_app(tmp_path / "pam")
    try:
        found = await app.rpc_call("models.discover", {})
        engine_id = next(e["engine_id"] for e in found["engines"] if e.get("installation") == "managed")
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r1 = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": engine_id, "rev": rev})
        assert r1["ok"] and r1["state"] == "ready" and r1["operation_id"] and r1["source_id"]
        v = app.model_sources.view(refresh=False)
        assert len([s for s in v["sources"] if s["kind"] == "user"]) == 1
        sid = v["preferred_id"]
        assert r1["source_id"] == sid
        assert v["sources"][0]["id"] == sid and v["sources"][0]["availability"] == "ready"
        assert v["chat_state"] == "ready" and v["recovery"]["state"] == "ready"
        assert v["recovery"]["operation_id"] == r1["operation_id"]
        # 同一来源再次验证成功：不重复新增 / 重排 / 无意义增加版本
        rev2 = app.model_sources.view(refresh=False)["order_rev"]
        r2 = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": engine_id, "rev": rev2})
        assert r2["ok"] and r2["state"] == "ready" and r2["order_rev"] == rev2
        v2 = app.model_sources.view(refresh=False)
        assert [s["id"] for s in v2["sources"] if s["kind"] == "user"] == [sid]
        assert v2["preferred_id"] == sid
        drow = next(e for e in (await app.rpc_call("models.discover", {}))["engines"] if e.get("installation") == "managed")
        assert drow["registered"] is True and drow["source_id"] == sid and drow["availability"] == "ready"
        assert "verify_and_use" in drow["actions"]
        # 不存在的操作 ID 无法提交，也不改配置
        before = app.model_sources._load()
        assert await recovery.complete_engine_use(app, engine_id=engine_id, port=fake.port, operation_id="op-not-exist", model=None) is False
        assert app.model_sources._load() == before
    finally:
        await fake.runner.cleanup()
        await app.llm.aclose()
        await app.close()


async def test_complete_engine_use_reuses_platform_without_user_duplicate(tmp_path, monkeypatch):
    from test_engines import FakeEngine

    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: coro.close())
    fake = await FakeEngine("strata", ["qwen-chat"]).start()
    monkeypatch.setattr(engines, "PORTS", (("strata", fake.port),))
    (tmp_path / "config.toml").write_text(
        f'[[providers]]\nname = "local-platform"\nbase_url = "{fake.url}/v1"\nmodels = ["*"]\n')
    app = make_app(tmp_path)
    try:
        v0 = app.model_sources.view(refresh=False)
        assert any(s["id"] == PLATFORM for s in v0["sources"])
        rev = v0["order_rev"]
        r = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": f"e:strata:127.0.0.1:{fake.port}", "rev": rev})
        assert r["ok"] and r["state"] == "ready" and r["source_id"] == PLATFORM
        v = app.model_sources.view(refresh=False)
        assert not [s for s in v["sources"] if s["kind"] == "user"]
        assert v["preferred_id"] == PLATFORM and v["sources"][0]["id"] == PLATFORM
        assert v["chat_state"] == "ready"
        drow = (await app.rpc_call("models.discover", {}))["engines"][0]
        assert drow["registered"] and drow["source_id"] == PLATFORM and drow["source_enabled"] is True
        assert app.model_sources.platform_chat_target()["alias"] == "qwen-chat"
    finally:
        await fake.runner.cleanup()
        await app.llm.aclose()
        await app.close()


async def test_recover_install_reuses_installer_and_stops_on_bad_plan(server, tmp_path, monkeypatch):
    app = make_app(tmp_path / "pam")
    calls = []

    plans = []

    async def bad_plan(model=None):
        plans.append(model)
        return {"ok": False, "reason": "硬件不支持", "class": "gpu_unsupported", "next": "使用 API"}

    async def fake_install_start(a, model="", allow_untested=False, *, recovery_op=None):
        calls.append((model, recovery_op))
        return {"started": True, "state": "running"}

    monkeypatch.setattr(engines, "install_plan", bad_plan)
    monkeypatch.setattr(engines, "install_start", fake_install_start)
    try:
        r = await app.rpc_call("models.recover", {"action": "install_and_use"})
        assert r["ok"] is False and r["state"] == "blocked" and r["plan"]["reason"] == "硬件不支持"
        assert not calls

        async def good_plan(model=None):
            plans.append(model)
            return {"ok": True, "model": "qwen-q2", "strata_model": "Q2_0", "family": "qwen", "port": 18099}
        monkeypatch.setattr(engines, "install_plan", good_plan)
        r = await app.rpc_call("models.recover", {"action": "install_and_use", "model": "qwen-q2"})
        assert r["ok"] and r["state"] == "running" and r["stage"] == "installing" and r["operation_id"]
        assert plans[-1] == "qwen-q2"
        assert calls and calls[0][0] == "qwen-q2" and calls[0][1].get("mode") == "use"
        assert calls[0][1].get("plan_model") == "qwen-q2" and calls[0][1].get("strata_model") == "Q2_0"
        # 上一个操作未完成时，不同目标的安装请求按 busy 竞争处理，不覆盖原操作
        r_busy = await app.rpc_call("models.recover", {"action": "install_and_use", "model": "qwen-iq3xxs"})
        assert r_busy["ok"] is False and r_busy["reason_code"] == "busy" and r_busy["operation_id"] == r["operation_id"]
        # 未指定模型时也把 Core 已确认的计划 ID 交给安装器（新操作）
        from pam.model import recovery as _recovery
        _recovery.finish_operation(app, r["operation_id"], "failed", reason_code="test_done", stage="installing")
        async def auto_plan(model=None):
            plans.append(model)
            return {"ok": True, "model": "qwen-iq3xxs", "strata_model": "IQ3_XXS", "family": "qwen", "port": 18099}
        monkeypatch.setattr(engines, "install_plan", auto_plan)
        calls.clear()
        r = await app.rpc_call("models.recover", {"action": "install_and_use"})
        assert r["ok"] and plans[-1] is None and calls and calls[0][0] == "qwen-iq3xxs"
        rev = app.model_sources.view(refresh=False)["order_rev"]
        with pytest.raises(Exception, match="conflict|改过"):
            await app.rpc_call("models.recover", {"action": "inspect", "rev": rev + 99})
    finally:
        engines._state(app).pop("install_op", None)
        engines._state(app).pop("recovery", None)
        await app.llm.aclose()
        await app.close()


# ---------- M1 / P1-06：恢复探测租约只由真实执行者领取和释放 ----------
import asyncio
import time

from aiohttp import web

from pam.conf.config import load_config
from pam.model.llm import LLMClient, LLMError

MSGS = [{"role": "user", "content": "hi"}]


class _LeaseServer:
    """可控的 OpenAI 兼容服务：按 path 回 503 / 正常；可把请求挂起等测试释放。"""

    def __init__(self):
        self.mode: dict[str, str] = {}
        self.calls: list[str] = []
        self.hold: asyncio.Event | None = None
        self.arrived: asyncio.Event | None = None
        self.url = ""

    async def models(self, req):
        return web.json_response({"data": []})

    async def chat(self, req):
        path = req.match_info["path"]
        body = await req.json()
        self.calls.append(path)
        if self.hold is not None:
            if self.arrived is not None:
                self.arrived.set()
            await self.hold.wait()
        if self.mode.get(path) == "down":
            return web.json_response({"error": "engine restarting"}, status=503)
        return web.json_response({"model": body["model"], "choices": [{"index": 0, "message": {"role": "assistant", "content": f"来自 {path}"},
                                                                       "finish_reason": "stop"}], "usage": {"prompt_tokens": 3, "completion_tokens": 2}})


async def _lease_server():
    fake = _LeaseServer()
    wa = web.Application()
    wa.router.add_post("/{path}/v1/chat/completions", fake.chat)
    wa.router.add_get("/{path}/v1/models", fake.models)
    runner = web.AppRunner(wa)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    fake.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    return fake, runner


async def _add_lease_sources(app, fake, ids=("a", "b")):
    items = [{"id": p, "name": f"来源{p.upper()}", "preset": "custom", "base_url": f"{fake.url}/{p}/v1", "model": f"m-{p}", "key": None} for p in ids]
    app.db.kv_set("models.sources", json.dumps({"items": items, "order": [*ids, PLATFORM], "disabled": [PLATFORM]}))
    app.model_sources.sync(force=True)


def _expire_cooldowns(app):
    past = time.monotonic() - 1
    for k in list(app.llm._down):
        app.llm._down[k] = past


async def test_probe_lease_first_success_does_not_strand_second_provider(server, tmp_path):
    app = make_app(tmp_path / "pam")
    try:
        a = (await add(app, server, "a", KEY_A))["id"]
        b = (await add(app, server, "b", KEY_B))["id"]
        await app.rpc_call("models.order", {"order": [a, b, PLATFORM], "disabled": [PLATFORM]})
        server.mode.update(a="down", b="down")
        with pytest.raises(LLMError):
            await app.llm.chat(MSGS)
        _expire_cooldowns(app)
        server.mode.update(a="ok", b="ok")
        res = await app.llm.chat(MSGS)
        assert res.provider.endswith("#" + a)
        # 第一条成功就返回，第二条到期 Provider 的资格没有被提前领取或泄漏
        bp = next(p for p in app.cfg.providers if p.name.endswith("#" + b))
        for k in app.llm._route_keys(bp, "src:" + b):
            assert not app.llm.health.probe_active(k)
        await app.rpc_call("models.order", {"order": [b, PLATFORM], "disabled": [a, PLATFORM]})
        assert (await app.llm.chat(MSGS)).provider.endswith("#" + b)
    finally:
        await app.llm.aclose()
        await app.close()


async def test_probe_lease_other_request_skip_keeps_owner_qualification(tmp_path):
    fake, runner = await _lease_server()
    (tmp_path / "config.toml").write_text(
        f'[[providers]]\nname = "local"\nbase_url = "{fake.url}/a/v1"\nmodels = ["*"]\n')
    app = make_app(tmp_path)
    try:
        plat = next(p for p in app.cfg.providers if not p.user)
        app.cfg.max_retries = 0
        fake.mode["a"] = "down"
        with pytest.raises(LLMError):
            await app.llm.chat(MSGS)
        _expire_cooldowns(app)
        fake.mode["a"] = "ok"
        fake.hold, fake.arrived = asyncio.Event(), asyncio.Event()
        first = asyncio.create_task(app.llm.chat(MSGS))
        await asyncio.wait_for(fake.arrived.wait(), 5)
        # A 正在恢复并已持有租约；B 跳过该 Provider 直接退出，不能释放 A 的资格
        n = len(fake.calls)
        with pytest.raises(LLMError):
            await app.llm.chat(MSGS)
        assert len(fake.calls) == n
        keys = app.llm._route_keys(plat, app.cfg.base_model_for("chat"))
        assert any(app.llm.health.probe_active(k) for k in keys)
        assert any((app.llm.health.meta.get(k) or {}).get("probe_inflight") is True for k in keys)
        fake.hold.set()
        res = await asyncio.wait_for(first, 5)
        assert res.text == "来自 a"
        assert not any(app.llm.health.probe_active(k) for k in keys)
    finally:
        await runner.cleanup()
        await app.llm.aclose()
        await app.close()


@pytest.mark.parametrize("how", ["cancel", "timeout"])
async def test_probe_lease_released_on_cancel_and_timeout(tmp_path, how):
    fake, runner = await _lease_server()
    (tmp_path / "config.toml").write_text(
        f'[[providers]]\nname = "local"\nbase_url = "{fake.url}/a/v1"\nmodels = ["*"]\n')
    app = make_app(tmp_path)
    try:
        plat = next(p for p in app.cfg.providers if not p.user)
        app.cfg.max_retries = 0
        fake.mode["a"] = "down"
        with pytest.raises(LLMError):
            await app.llm.chat(MSGS)
        _expire_cooldowns(app)
        fake.mode["a"] = "ok"
        fake.hold, fake.arrived = asyncio.Event(), asyncio.Event()
        keys = app.llm._route_keys(plat, app.cfg.base_model_for("chat"))
        if how == "cancel":
            task = asyncio.create_task(app.llm.chat(MSGS))
            await asyncio.wait_for(fake.arrived.wait(), 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises((LLMError, TimeoutError)):
                await app.llm.chat(MSGS, timeout_s=0.05)
        assert not any(app.llm.health.probe_active(k) for k in keys)
        fake.hold.set()
        fake.hold = None
        assert (await asyncio.wait_for(app.llm.chat(MSGS), 5)).text == "来自 a"
        assert not any(app.llm.health.probe_active(k) for k in keys)
    finally:
        await runner.cleanup()
        await app.llm.aclose()
        await app.close()


async def test_probe_lease_expiry_is_unknown_and_reacquirable(server, tmp_path):
    app = make_app(tmp_path / "pam")
    try:
        a = (await add(app, server, "a", KEY_A))["id"]
        await app.rpc_call("models.order", {"order": [a, PLATFORM], "disabled": [PLATFORM]})
        prov = next(p for p in app.cfg.providers if p.name.endswith("#" + a))
        mdl = "src:" + a
        app.llm.health.cool([prov.name, f"{prov.name}|{mdl}"], "upstream", 0.01, generation=app.llm._generation)
        await asyncio.sleep(0.03)
        keys = app.llm._route_keys(prov, mdl)
        lease = app.llm.health.acquire_probes(keys, app.llm._generation, "owner-a", ttl=0.02)
        assert lease
        assert app.llm.health.state(keys, generation=app.llm._generation)["state"] == "probing"
        await asyncio.sleep(0.05)
        st = app.llm.health.state(keys, generation=app.llm._generation)
        assert st["state"] != "probing"
        assert app.llm.route_block(prov, mdl)[0] == "eligible"
        assert app.llm.has_eligible_model(mdl) is True
        other = app.llm.health.acquire_probes(keys, app.llm._generation, "owner-b", ttl=1.0)
        assert other
        assert app.llm.health.release_probe(lease[0]) is False  # 过期租约不能释放新租约
        assert all(app.llm.health.lease_active(l) for l in other)
        for l in other:
            assert app.llm.health.release_probe(l) is True
    finally:
        await app.llm.aclose()
        await app.close()


# ---------- M3 / P0-05：安装计划模型 ID、安装标记量化名和实际聊天模型分开 ----------
async def _install_case(tmp_path, monkeypatch, models: list[str]):  # noqa: F811
    from pam.model import recovery
    from test_engines import FakeEngine

    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: coro.close())
    fake = await FakeEngine("strata", models).start()
    monkeypatch.setattr(engines, "PORTS", (("strata", fake.port),))
    d = tmp_path / "Strata"
    bindir = d / "terminal" / "current" / "bin"
    bindir.mkdir(parents=True)
    exe = bindir / "strata.cmd"
    exe.write_text("@echo off\n", encoding="utf-8")
    marker = {"by": "familiar", "version": 1, "platform": "windows-x86_64", "strata_bin": str(exe),
              "data_dir": str(d), "state_dir": str(d / "logs"), "config_dir": str(tmp_path / "roaming"),
              "preset": "familiar-engine", "model": "Q2_0", "port": fake.port,
              "service": {"kind": "runkey", "name": "com.yoliyoli.familiar.engine", "file": ""}}
    (d / "familiar-install.json").write_text(json.dumps(marker), encoding="utf-8")
    monkeypatch.setenv("STRATA_DATA_DIR", str(d))
    return fake, marker


@pytest.mark.parametrize("requested", ["requested-B", None])
async def test_blocked_install_cannot_substitute_running_model(tmp_path, monkeypatch, requested):
    fake, _ = await _install_case(tmp_path, monkeypatch, ["qwen-chat"])
    app = make_app(tmp_path / "pam")

    async def disk_full(model=None):
        assert model == requested
        return {"ok": False, "already_running": True, "port": fake.port, "fail_code": "disk",
                "reason": "磁盘不足", "strata_model": "IQ3_XXS"}

    monkeypatch.setattr(engines, "install_plan", disk_full)
    try:
        before = app.model_sources._load()
        req = {"action": "install_and_use"}
        if requested:
            req["model"] = requested
        result = await app.rpc_call("models.recover", req)
        if requested:
            assert not result["ok"] and result["state"] == "blocked"
            assert result["stage"] == "planning" and result["plan"]["fail_code"] == "disk"
            assert app.model_sources._load() == before
        else:
            assert result["ok"] and result["state"] == "ready"
            assert app.model_sources._load()["items"][0]["model"] == "qwen-chat"
    finally:
        await fake.runner.cleanup()
        await app.llm.aclose()
        await app.close()


async def test_install_plan_model_binds_actual_published_chat_model(tmp_path, monkeypatch):
    from pam.model import recovery

    fake, marker = await _install_case(tmp_path, monkeypatch, ["qwen3.8-q2-chat"])
    app = make_app(tmp_path / "pam")
    try:
        op_id = "op-plan"
        engines._state(app)["recovery"] = {
            "version": 1, "operation_id": op_id, "state": "running", "stage": "installing", "mode": "use",
            "engine_id": None, "model": "qwen-q2", "plan_model": "qwen-q2", "strata_model": "Q2_0",
            "port": fake.port, "plan": {"ok": True, "model": "qwen-q2", "strata_model": "Q2_0", "family": "qwen", "port": fake.port},
        }
        ok = await recovery.complete_install_use(app, operation_id=op_id, port=fake.port)
        assert ok is True
        v = app.model_sources.view(refresh=False)
        users = [s for s in v["sources"] if s["kind"] == "user"]
        assert len(users) == 1
        item = next(x for x in app.model_sources._load()["items"] if x["id"] == users[0]["id"])
        # 保存的是服务公布的实际聊天模型 ID，不是计划 ID qwen-q2 或量化名 Q2_0
        assert item["model"] == "qwen3.8-q2-chat"
        assert users[0]["availability"] == "ready" and v["chat_state"] == "ready"
    finally:
        await fake.runner.cleanup()
        await app.llm.aclose()
        await app.close()


async def test_install_plan_model_ambiguous_chat_models_returns_choices(tmp_path, monkeypatch):
    from pam.model import recovery

    fake, marker = await _install_case(tmp_path, monkeypatch, ["chat-one", "chat-two"])
    app = make_app(tmp_path / "pam")
    try:
        op_id = "op-amb"
        engines._state(app)["recovery"] = {
            "version": 1, "operation_id": op_id, "state": "running", "stage": "installing", "mode": "use",
            "model": "qwen-q2", "plan_model": "qwen-q2", "strata_model": "Q2_0", "port": fake.port,
            "plan": {"ok": True, "model": "qwen-q2", "strata_model": "Q2_0", "family": "qwen", "port": fake.port},
        }
        ok = await recovery.complete_install_use(app, operation_id=op_id, port=fake.port)
        assert ok is False
        op = engines._state(app)["recovery"]
        assert op.get("reason_code") == "ambiguous_target"
        assert sorted(c["model"] for c in op.get("choices") or []) == ["chat-one", "chat-two"]
        assert not [s for s in app.model_sources.view(refresh=False)["sources"] if s["kind"] == "user"]
    finally:
        await fake.runner.cleanup()
        await app.llm.aclose()
        await app.close()


# ---------- M4 / P0-03、P0-04：统一恢复操作、原子提交与 watcher 收口 ----------
async def test_recover_failed_verify_terminal_not_deleted_by_inspect(server, tmp_path):
    app = make_app(tmp_path / "pam")
    try:
        a = (await add(app, server, "a", KEY_A))["id"]
        b = (await add(app, server, "b", KEY_B))["id"]
        rpc = __import__("pam.entry.rpc", fromlist=["Rpc"]).Rpc(app, background=lambda c: None)
        await rpc.call("models.order", {"order": [a, b, PLATFORM], "disabled": [a, PLATFORM]})
        rev = app.model_sources.view(refresh=False)["order_rev"]
        server.mode["a"] = "down"
        r = await settle_recover(app, await app.rpc_call("models.recover", {"action": "verify_and_use", "source_id": a, "rev": rev}))
        assert r["ok"] is False and r["state"] == "failed" and r["stage"] == "verifying" and r["reason_code"] == "upstream"
        op_id = r["operation_id"]
        v = app.model_sources.view(refresh=False)
        assert v["recovery"]["state"] == "failed" and v["recovery"]["operation_id"] == op_id
        # 运行失败的来源不自动启用 / 置首
        assert a in app.model_sources._load()["disabled"]
        # failed + verifying 仍可重新 inspect，且不会清掉终态记录
        ins = await app.rpc_call("models.recover", {"action": "inspect"})
        assert ins["ok"] and "engines" in ins and "choices" in ins
        assert app.model_sources.view(refresh=False)["recovery"]["state"] == "failed"
        assert app.model_sources.view(refresh=False)["recovery"]["operation_id"] == op_id
    finally:
        await app.llm.aclose()
        await app.close()


async def test_recover_verify_config_changed_during_retest(server, tmp_path, monkeypatch):
    app = make_app(tmp_path / "pam")
    try:
        a = (await add(app, server, "a", KEY_A))["id"]
        b = (await add(app, server, "b", KEY_B))["id"]
        rpc = __import__("pam.entry.rpc", fromlist=["Rpc"]).Rpc(app, background=lambda c: None)
        await rpc.call("models.order", {"order": [a, b, PLATFORM], "disabled": [PLATFORM]})
        rev = app.model_sources.view(refresh=False)["order_rev"]
        started, release = asyncio.Event(), asyncio.Event()
        orig = app.model_sources.retest

        async def slow_retest(sid, level="quick", *, target=None, persist=True, only_checks=None):
            started.set()
            await release.wait()
            if only_checks is None:
                return await orig(sid, level=level, target=target, persist=persist)
            return await orig(sid, level=level, target=target, persist=persist, only_checks=only_checks)
        monkeypatch.setattr(app.model_sources, "retest", slow_retest)
        r0 = await app.rpc_call("models.recover", {"action": "verify_and_use", "source_id": a, "rev": rev})
        assert r0["ok"] and r0["state"] == "running" and r0["operation_id"]
        await asyncio.wait_for(started.wait(), 5)
        # 等待期间用户把顺序改成 b 在前：旧操作最终必须 config_changed，不覆盖用户后续选择
        await rpc.call("models.order", {"order": [b, a, PLATFORM], "disabled": [PLATFORM]})
        release.set()
        r = await settle_recover(app, r0, timeout=5)
        assert r["ok"] is False and r["state"] == "failed" and r["reason_code"] == "config_changed"
        saved = app.model_sources._load()
        assert saved["order"][:2] == [b, a] and a not in saved["disabled"]
        assert app.model_sources.view(refresh=False)["recovery"]["reason_code"] == "config_changed"
    finally:
        await app.llm.aclose()
        await app.close()


async def test_recover_verify_busy_and_duplicate_operation(server, tmp_path, monkeypatch):
    app = make_app(tmp_path / "pam")
    try:
        a = (await add(app, server, "a", KEY_A))["id"]
        b = (await add(app, server, "b", KEY_B))["id"]
        rpc = __import__("pam.entry.rpc", fromlist=["Rpc"]).Rpc(app, background=lambda c: None)
        await rpc.call("models.order", {"order": [a, b, PLATFORM], "disabled": [PLATFORM]})
        rev = app.model_sources.view(refresh=False)["order_rev"]
        started, release = asyncio.Event(), asyncio.Event()
        calls = []
        orig = app.model_sources.retest

        async def slow_retest(sid, level="quick", *, target=None, persist=True, only_checks=None):
            calls.append(sid)
            started.set()
            await release.wait()
            if only_checks is None:
                return await orig(sid, level=level, target=target, persist=persist)
            return await orig(sid, level=level, target=target, persist=persist, only_checks=only_checks)
        monkeypatch.setattr(app.model_sources, "retest", slow_retest)
        first = await app.rpc_call("models.recover", {"action": "verify_and_use", "source_id": a, "rev": rev})
        assert first["ok"] and first["state"] == "running"
        await asyncio.wait_for(started.wait(), 5)
        op_id = app.model_sources.view(refresh=False)["recovery"].get("operation_id")
        # 同一动作、同一目标、同一版本重复点击：返回现有 operation_id，不启动第二份验证
        dup = await app.rpc_call("models.recover", {"action": "verify_and_use", "source_id": a, "rev": rev})
        assert dup["operation_id"] == op_id and dup["state"] == "running" and calls == [a]
        # 不同目标竞争：busy + 当前活动操作，不覆盖原操作、不伪造第二个 running
        other = await app.rpc_call("models.recover", {"action": "verify_and_use", "source_id": b, "rev": rev})
        assert other["ok"] is False and other["reason_code"] == "busy" and other["operation_id"] == op_id
        assert calls == [a] and app.model_sources.view(refresh=False)["recovery"]["operation_id"] == op_id
        release.set()
        res = await settle_recover(app, first, timeout=5)
        assert res["ok"] and res["state"] == "ready" and res["operation_id"] == op_id and calls and calls[0] == a
    finally:
        await app.llm.aclose()
        await app.close()


async def test_recover_verify_timeout_and_rpc_cancel_publish_terminal(server, tmp_path, monkeypatch):
    from pam.base.rpc_base import RpcError
    from pam.entry.rpc import Rpc
    from pam.model import recovery

    app = make_app(tmp_path / "pam")
    try:
        a = (await add(app, server, "a", KEY_A))["id"]
        rpc = Rpc(app, background=lambda c: None)
        await rpc.call("models.order", {"order": [a, PLATFORM], "disabled": [PLATFORM]})
        orig = app.model_sources.retest

        async def slow_retest(sid, level="quick", *, target=None, persist=True, only_checks=None):
            await asyncio.sleep(2)
            if only_checks is None:
                return await orig(sid, level=level, target=target, persist=persist)
            return await orig(sid, level=level, target=target, persist=persist, only_checks=only_checks)
        monkeypatch.setattr(app.model_sources, "retest", slow_retest)
        # 内部统一预算到点：发布 verify_timeout 终态并返回失败响应
        monkeypatch.setattr(recovery, "RECOVER_BUDGET_S", 0.05)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r = await settle_recover(app, await app.rpc_call("models.recover", {"action": "verify_and_use", "source_id": a, "rev": rev}))
        assert r["ok"] is False and r["state"] == "failed" and r["reason_code"] == "verify_timeout"
        assert app.model_sources.view(refresh=False)["recovery"]["state"] == "failed"
        # 外层 RPC 不再挂住等待验证：受理即返回 running，验证预算到点由 Core 发布终态
        monkeypatch.setattr(recovery, "RECOVER_BUDGET_S", 110.0)
        monkeypatch.setattr(recovery, "RECOVER_BUDGET_S", 0.05)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r2 = await rpc.call("models.recover", {"action": "verify_and_use", "source_id": a, "rev": rev})
        assert r2["ok"] and r2["state"] == "running" and r2["operation_id"]
        done = await settle_recover(app, r2)
        assert done["state"] == "failed" and done["reason_code"] == "verify_timeout"
    finally:
        await app.llm.aclose()
        await app.close()


async def test_watch_start_config_changed_during_wait_terminal_and_new_operation(tmp_path, monkeypatch):
    from pam.model import recovery
    from test_engines import FakeEngine
    import os
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    d = tmp_path / "Strata"
    bindir = d / "terminal" / "current" / "bin"
    bindir.mkdir(parents=True)
    exe = bindir / "strata.cmd"
    exe.write_text("@echo off\n", encoding="utf-8")
    marker = {"by": "familiar", "version": 1, "platform": "windows-x86_64", "strata_bin": str(exe),
              "data_dir": str(d), "preset": "familiar-engine", "model": "chat-model", "port": port,
              "service": {"kind": "runkey", "name": "com.yoliyoli.familiar.engine", "file": ""}}
    (d / "familiar-install.json").write_text(json.dumps(marker), encoding="utf-8")
    monkeypatch.setenv("STRATA_DATA_DIR", str(d))
    monkeypatch.setattr(engines, "PORTS", ())
    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    app = make_app(tmp_path / "pam")
    fake = None
    try:
        # 同地址已有一条 A 来源（启用）
        app.db.kv_set("models.sources", json.dumps({"items": [
            {"id": "a", "name": "来源A", "preset": "custom", "base_url": f"http://127.0.0.1:{port}/v1",
             "model": "chat-model", "key": None, "rev": 0},
            {"id": "b", "name": "来源B", "preset": "custom", "base_url": "http://127.0.0.1:9/v1",
             "model": "other-model", "key": None, "rev": 0}],
            "order": ["a", "b", PLATFORM], "disabled": [PLATFORM]}))
        app.model_sources.sync(force=True)
        found = await engines.discover(app)
        engine_id = next(e["engine_id"] for e in found["engines"] if e.get("port") == port)
        watchers = []
        real_spawn = engines.bg.spawn

        def capture_spawn(coro, **kw):
            if kw.get("name") == "engines.watch_start":
                watchers.append(coro)
                return None
            return real_spawn(coro, **kw)
        monkeypatch.setattr(engines.bg, "spawn", capture_spawn)
        spawned = []

        async def fake_start(argv, **kw):
            spawned.append(list(argv))
            return SimpleNamespace(pid=4242, returncode=None)
        monkeypatch.setattr(engines.subproc, "start", fake_start)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": engine_id, "rev": rev})
        assert r["ok"] and r["state"] == "running" and r["stage"] == "starting"
        op_id = r["operation_id"]
        assert watchers and spawned
        # 等待期间用户停用 A（顺序 / 开关版本变化）
        await app.rpc_call("models.order", {"order": ["a", "b", PLATFORM], "disabled": ["a", PLATFORM]})
        # A 现在真实就绪
        fake = await FakeEngine("strata", ["chat-model"]).start(port)
        # 快速推进 watcher 的时间源
        import asyncio as _asyncio
        orig_sleep = _asyncio.sleep
        async def fast_sleep(delay, *a, **kw):
            return await orig_sleep(0 if delay == 2.0 else delay)
        monkeypatch.setattr(engines.asyncio, "sleep", fast_sleep)
        await asyncio.wait_for(watchers[0], 10)
        rec = app.model_sources.view(refresh=False)["recovery"]
        assert rec["operation_id"] == op_id and rec["state"] == "failed" and rec["reason_code"] == "config_changed"
        # A 仍由用户停用；没有半成功来源，也没有自动启用
        saved = app.model_sources._load()
        assert "a" in saved["disabled"] and sorted(x["id"] for x in saved["items"]) == ["a", "b"]
        assert not engines._state(app).get("starting")
        # 失败后可以立即发起新操作，并且不被旧 watcher 清理
        server_rev = app.model_sources.view(refresh=False)["order_rev"]
        r2 = await settle_recover(app, await app.rpc_call("models.recover", {"action": "verify_and_use", "source_id": "a", "rev": server_rev}))
        assert r2["ok"] and r2["state"] == "ready" and r2["operation_id"] != op_id
    finally:
        if fake is not None:
            await fake.runner.cleanup()
        await app.llm.aclose()
        await app.close()


async def test_watch_start_failure_publishes_failed_terminal(tmp_path, monkeypatch):
    d = tmp_path / "Strata"
    bindir = d / "terminal" / "current" / "bin"
    bindir.mkdir(parents=True)
    exe = bindir / "strata.cmd"
    exe.write_text("@echo off\n", encoding="utf-8")
    marker = {"by": "familiar", "version": 1, "platform": "windows-x86_64", "strata_bin": str(exe),
              "data_dir": str(d), "preset": "familiar-engine", "model": "qwen-chat", "port": 18899,
              "service": {"kind": "runkey", "name": "com.yoliyoli.familiar.engine", "file": ""}}
    (d / "familiar-install.json").write_text(json.dumps(marker), encoding="utf-8")
    monkeypatch.setenv("STRATA_DATA_DIR", str(d))
    monkeypatch.setattr(engines, "PORTS", ())
    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    app = make_app(tmp_path / "pam")
    try:
        found = await engines.discover(app)
        engine_id = next(e["engine_id"] for e in found["engines"] if e.get("port") == 18899)
        watchers = []
        monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: watchers.append(coro))
        async def bad_start(argv, **kw):
            return SimpleNamespace(pid=4242, returncode=1)
        monkeypatch.setattr(engines.subproc, "start", bad_start)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": engine_id, "rev": rev})
        assert r["ok"] and r["state"] == "running"
        import asyncio as _asyncio
        orig_sleep = _asyncio.sleep
        async def fast_sleep(delay, *a, **kw):
            return await orig_sleep(0 if delay == 2.0 else delay)
        monkeypatch.setattr(engines.asyncio, "sleep", fast_sleep)
        await asyncio.wait_for(watchers[0], 10)
        rec = app.model_sources.view(refresh=False)["recovery"]
        assert rec["operation_id"] == r["operation_id"] and rec["state"] == "failed"
        assert rec["reason_code"] in ("startup", "start_failed")
        assert not engines._state(app).get("starting") and not engines._state(app).get("starting_op")
    finally:
        await app.llm.aclose()
        await app.close()


async def test_watch_install_ownership_and_install_cancel_terminal(tmp_path, monkeypatch):
    from pam.model import recovery

    app = make_app(tmp_path / "pam")
    try:
        log, pid = engines._install_files(app)
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(engines.RUN_MARK + "t\nSTEP:start:model\n", encoding="utf-8")
        pid.write_text("111", encoding="utf-8")
        fields = {"mode": "use", "model": "qwen-q2", "plan_model": "qwen-q2", "strata_model": "Q2_0",
                  "port": 18099, "plan": {"ok": True, "model": "qwen-q2", "strata_model": "Q2_0", "port": 18099}}
        old_op, _ = recovery.begin_operation(app, "install_and_use", stage="installing", **fields)
        old_id = old_op["operation_id"]
        # 模拟新安装任务已接手 PID 文件并建立了新操作
        pid.write_text("222", encoding="utf-8")
        new_op = {**old_op, "operation_id": "op-new-current", "state": "running", "stage": "installing"}
        engines._state(app)["recovery"] = new_op
        # 旧 watcher 运行：不能删除新 PID 文件，也不能覆盖新操作
        await engines._watch_install(app, pid, old_op, expected_pid="111")
        assert pid.read_text() == "222"
        assert engines._state(app)["recovery"]["operation_id"] == "op-new-current"
        assert engines._state(app)["recovery"]["state"] == "running"
        # 当前安装被取消：按 operation_id 落 cancelled 终态并清 PID 文件
        engines._state(app)["install_op"] = {"operation_id": "op-new-current"}
        pid.write_text(str(__import__("os").getpid()), encoding="utf-8")
        monkeypatch.setattr(engines.oscompat, "stop_tree", lambda pgid, grace=5.0: True)
        out = engines.install_cancel(app, grace=0)
        assert out["cancelled"] is True
        rec = engines._state(app)["recovery"]
        assert rec["operation_id"] == "op-new-current" and rec["state"] == "cancelled" and rec["reason_code"] == "cancelled"
        assert not pid.exists() and "install_op" not in engines._state(app)
    finally:
        await app.llm.aclose()
        await app.close()


async def test_complete_engine_use_false_and_exception_marks_failed(tmp_path, monkeypatch):
    from pam.model import recovery
    from test_engines import FakeEngine

    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: coro.close())
    fake = await FakeEngine("strata", ["qwen-chat"]).start()
    monkeypatch.setattr(engines, "PORTS", (("strata", fake.port),))
    app = make_app(tmp_path / "pam")
    try:
        found = await engines.discover(app)
        e = next(x for x in found["engines"] if x.get("port") == fake.port)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        fields = {"engine_id": e["engine_id"], "port": fake.port, "mode": "use",
                  "target": {"engine_id": e["engine_id"], "endpoint": engines.normalize_endpoint(e["base_url"]),
                             "service_kind": "strata", "installation": "external"},
                  "expected_target_enabled": None, "expected_matches": [], "accept_snapshots": {}}
        # 指定模型不存在 → 正式失败终态，不登记
        op, _ = recovery.begin_operation(app, "start_and_use", stage="verifying", rev=rev, **fields)
        before = app.model_sources._load()
        ok = await recovery.complete_engine_use(app, engine_id=e["engine_id"], port=fake.port,
                                                operation_id=op["operation_id"], model="not-a-model")
        assert ok is False
        rec = engines._state(app)["recovery"]
        assert rec["state"] == "failed" and rec["reason_code"] == "model_not_found"
        assert app.model_sources._load() == before
        # retest 抛异常 → verify_failed 终态
        rev2 = app.model_sources.view(refresh=False)["order_rev"]
        op2, _ = recovery.begin_operation(app, "start_and_use", stage="verifying", rev=rev2, **fields)
        async def boom(*a, **kw):
            raise RuntimeError("boom")
        monkeypatch.setattr(app.model_sources, "prepare_source", boom)
        async def no_match(*a, **kw):
            return []
        # 目标未登记时走 prepare_source；让它异常
        ok2 = await recovery.complete_engine_use(app, engine_id=e["engine_id"], port=fake.port,
                                                 operation_id=op2["operation_id"], model="qwen-chat")
        assert ok2 is False
        rec2 = engines._state(app)["recovery"]
        assert rec2["state"] == "failed" and rec2["reason_code"] == "verify_failed"
    finally:
        await fake.runner.cleanup()
        await app.llm.aclose()
        await app.close()


async def test_recover_platform_updates_only_target_provider_health(tmp_path, monkeypatch):
    from test_engines import FakeEngine

    a = await FakeEngine("strata", ["chat-model"]).start()
    b = await FakeEngine("strata", ["chat-model"]).start()
    try:
        (tmp_path / "config.toml").write_text(
            f'[models]\nchat = "chat-model"\n'
            f'[[providers]]\nname = "pa"\nbase_url = "{a.url}/v1"\nmodels = ["*"]\n'
            f'[[providers]]\nname = "pb"\nbase_url = "{b.url}/v1"\nmodels = ["*"]\n')
        app = make_app(tmp_path)
        try:
            monkeypatch.setattr(engines, "PORTS", (("strata", a.port), ("strata", b.port)))
            monkeypatch.setattr(engines, "SCRIPT", None)
            monkeypatch.setattr(engines, "lan_hosts", lambda: [])
            found = await engines.discover(app)
            ea = next(x for x in found["engines"] if x.get("port") == a.port)
            rev = app.model_sources.view(refresh=False)["order_rev"]
            r = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": ea["engine_id"], "rev": rev})
            assert r["ok"] and r["state"] == "ready" and r["source_id"] == PLATFORM
            alias = app.cfg.base_model_for("chat")
            assert app.llm.provider_health("pa", alias)["state"] == "healthy"
            # 不能用 _mark_source_healthy("platform") 把另一台 Provider 也标成成功
            assert app.llm.provider_health("pb", alias)["state"] != "healthy"
            # 平台后台 json_schema/vision 能力补测只打目标 A；等它收尾后再清请求计数，避免和前台聊天混在一起
            pending = [t for t in bg_tasks("model_sources.") if not t.done()]
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            target_a = {"provider_name": "pa", "endpoint": engines.normalize_endpoint(a.url + "/v1"),
                        "alias": alias, "wire_model": "chat-model"}
            caps = app.model_sources.platform_capability_checks(target_a)
            assert {c["id"] for c in caps} >= {"json_schema", "vision"}
            saved_caps = app.model_sources._load()["platform_capabilities"]
            assert saved_caps[app.model_sources._platform_cap_key(target_a)]["checks"] == caps
            assert a.calls
            assert b.calls == []
            # 默认前台聊天命中刚才选择的 A（即使配置顺序 A 在前、B 也在）
            a.calls.clear()
            b.calls.clear()
            res = await app.llm.chat([{"role": "user", "content": "hi"}], role="chat")
            assert res.text == "42" and a.calls == ["chat-model"] and b.calls == []
        finally:
            await app.llm.aclose()
            await app.close()
    finally:
        await a.runner.cleanup()
        await b.runner.cleanup()


async def test_watch_install_done_without_chat_model_keeps_install_and_fails(tmp_path, monkeypatch):
    from pam.model import recovery
    from test_engines import FakeEngine

    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: coro.close())
    fake = await FakeEngine("strata", []).start()
    monkeypatch.setattr(engines, "PORTS", (("strata", fake.port),))
    d = tmp_path / "Strata"
    bindir = d / "terminal" / "current" / "bin"
    bindir.mkdir(parents=True)
    exe = bindir / "strata.cmd"
    exe.write_text("@echo off\n", encoding="utf-8")
    marker = {"by": "familiar", "version": 1, "platform": "windows-x86_64", "strata_bin": str(exe),
              "data_dir": str(d), "preset": "familiar-engine", "model": "Q2_0", "port": fake.port,
              "service": {"kind": "runkey", "name": "com.yoliyoli.familiar.engine", "file": ""}}
    (d / "familiar-install.json").write_text(json.dumps(marker), encoding="utf-8")
    monkeypatch.setenv("STRATA_DATA_DIR", str(d))
    app = make_app(tmp_path / "pam")
    try:
        log, pid = engines._install_files(app)
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(engines.RUN_MARK + "t\nSTEP:start:wait\nSTEP:done:wait\n", encoding="utf-8")
        pid.write_text("12345", encoding="utf-8")
        fields = {"mode": "use", "model": "qwen-q2", "plan_model": "qwen-q2", "strata_model": "Q2_0",
                  "port": fake.port, "plan": {"ok": True, "model": "qwen-q2", "strata_model": "Q2_0", "port": fake.port}}
        op, _ = recovery.begin_operation(app, "install_and_use", stage="installing", **fields)
        monkeypatch.setattr(engines, "_alive", lambda p: False)
        await engines._watch_install(app, pid, op, expected_pid="12345")
        rec = app.model_sources.view(refresh=False)["recovery"]
        assert rec["operation_id"] == op["operation_id"] and rec["state"] == "failed"
        assert rec["reason_code"] == "no_chat_model"
        # 安装成果保留（服务仍可被发现），但没有登记任何来源
        assert not [s for s in app.model_sources.view(refresh=False)["sources"] if s["kind"] == "user"]
        assert not pid.exists()
    finally:
        await fake.runner.cleanup()
        await app.llm.aclose()
        await app.close()


async def test_attach_observes_existing_install_without_fabricating_recovery_running(tmp_path, monkeypatch):
    app = make_app(tmp_path / "pam")
    watchers = []
    monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: watchers.append(coro))
    try:
        log, pid = engines._install_files(app)
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(engines.RUN_MARK + "t\nSTEP:start:model\n", encoding="utf-8")
        pid.write_text(str(__import__("os").getpid()), encoding="utf-8")
        engines.attach(app)
        assert len(watchers) == 1
        assert not engines._state(app).get("recovery")
        assert log.exists() and pid.exists()  # 启动记录与安装进度保留
    finally:
        for coro in watchers:
            coro.close()
        await app.llm.aclose()
        await app.close()


# ---------- Core↔Web 精确恢复契约（version 2 / precise targets / adopt engine_id）----------
async def test_models_list_declares_precise_recovery_contract(tmp_path):
    app = make_app(tmp_path / "pam")
    try:
        lst = await app.rpc_call("models.list", {})
        rec = lst["recovery"]
        assert rec["version"] == 2 and rec["single_commit"] is True and rec["precise_targets"] is True
        assert rec["state"] in ("idle", "blocked", "ready") and "recommended_action" in rec
    finally:
        await app.llm.aclose()
        await app.close()


async def test_inspect_running_engine_choices_are_precise_verify_targets(tmp_path, monkeypatch):
    from test_engines import FakeEngine

    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    fake = await FakeEngine("strata", ["chat-model"]).start()
    monkeypatch.setattr(engines, "PORTS", (("strata", fake.port),))
    app = make_app(tmp_path / "pam")
    try:
        found = await app.rpc_call("models.discover", {})
        e = next(x for x in found["engines"] if x.get("port") == fake.port)
        eid = e["engine_id"]
        ins = await app.rpc_call("models.recover", {"action": "inspect"})
        rev = ins["order_rev"]
        assert ins["recovery"]["version"] == 2 and ins["recovery"]["precise_targets"] is True
        assert not any(c.get("action") == "adopt" or c.get("rpc") == "models.adopt" for c in ins["choices"])
        ch = next(c for c in ins["choices"] if c.get("engine_id") == eid and c.get("action") == "verify_and_use")
        assert ch["model"] == "chat-model" and ch["revision"] == rev and "source_id" not in ch
        # 已登记且唯一的运行中引擎：同一精确目标附 source_id，且不再重复给只有 source_id 的旧选项
        app.db.kv_set("models.sources", json.dumps({"items": [
            {"id": "s1", "name": "本机", "preset": "custom", "base_url": fake.url + "/v1", "model": "chat-model", "key": None}],
            "order": ["s1", PLATFORM], "disabled": [PLATFORM]}))
        app.model_sources.sync(force=True)
        ins2 = await app.rpc_call("models.recover", {"action": "inspect"})
        rev2 = ins2["order_rev"]
        ch2 = next(c for c in ins2["choices"] if c.get("engine_id") == eid and c.get("action") == "verify_and_use")
        assert ch2["source_id"] == "s1" and ch2["model"] == "chat-model" and ch2["revision"] == rev2
        assert not [c for c in ins2["choices"] if c.get("source_id") == "s1" and not c.get("engine_id")]
        assert not any(c.get("action") == "adopt" for c in ins2["choices"])
    finally:
        await fake.runner.cleanup()
        await app.llm.aclose()
        await app.close()


async def test_recover_verify_engine_id_model_single_commit_pins(tmp_path, monkeypatch):
    from test_engines import FakeEngine

    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    fake = await FakeEngine("strata", ["chat-model"]).start()
    monkeypatch.setattr(engines, "PORTS", (("strata", fake.port),))
    app = make_app(tmp_path / "pam")
    try:
        found = await app.rpc_call("models.discover", {})
        e = next(x for x in found["engines"] if x.get("port") == fake.port)
        eid = e["engine_id"]
        # 新版 Web 只发 action + engine_id + model（不带 source_id）
        ins = await app.rpc_call("models.recover", {"action": "inspect"})
        rev = ins["order_rev"]
        ch = next(c for c in ins["choices"] if c.get("engine_id") == eid and c.get("action") == "verify_and_use")
        assert ch["model"] == "chat-model" and ch["revision"] == rev
        # 确认不会走普通 models.set 的两段式提交路径
        async def no_regular_commit(prepared, who="models.set"):
            raise AssertionError("verify_and_use 不应调用普通来源提交")
        monkeypatch.setattr(app.model_sources, "commit_source", no_regular_commit)
        r = await settle_recover(app, await app.rpc_call("models.recover", {"action": "verify_and_use", "engine_id": eid, "model": ch["model"], "rev": ch["revision"]}))
        assert r["ok"] and r["state"] == "ready" and r["source_id"] and r["stage"] == "done"
        assert r["recovery"]["version"] == 2 and r["recovery"]["single_commit"] is True and r["recovery"]["precise_targets"] is True
        v = app.model_sources.view(refresh=False)
        users = [x for x in v["sources"] if x["kind"] == "user"]
        assert len(users) == 1 and users[0]["id"] == r["source_id"]
        assert v["preferred_id"] == r["source_id"] and v["sources"][0]["id"] == r["source_id"]
        assert v["sources"][0]["enabled"] is True and v["chat_state"] == "ready"
        saved = app.model_sources._load()["items"][0]
        assert saved["model"] == "chat-model" and saved["id"] == r["source_id"]
        assert v["order_rev"] > rev and v["recovery"]["operation_id"] == r["operation_id"]
        # 已登记后再次仅用 engine_id + model 验证：复用同一来源、不重复新增/重排
        rev2 = v["order_rev"]
        r2 = await settle_recover(app, await app.rpc_call("models.recover", {"action": "verify_and_use", "engine_id": eid, "model": "chat-model", "rev": rev2}))
        assert r2["ok"] and r2["state"] == "ready" and r2["source_id"] == r["source_id"]
        assert app.model_sources.view(refresh=False)["order_rev"] == rev2
        assert len([x for x in app.model_sources._load()["items"] if x["id"] == r["source_id"]]) == 1
    finally:
        await fake.runner.cleanup()
        await app.llm.aclose()
        await app.close()


async def test_models_adopt_route_passes_and_validates_engine_id(tmp_path, monkeypatch):
    from test_engines import FakeEngine

    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: coro.close())
    e1, e2 = await FakeEngine("strata", ["model-b"]).start(), await FakeEngine("strata", ["model-b"]).start()
    monkeypatch.setattr(engines, "PORTS", (("strata", e1.port), ("strata", e2.port)))
    app = make_app(tmp_path / "pam")
    try:
        found = await app.rpc_call("models.discover", {})
        eid1 = next(x["engine_id"] for x in found["engines"] if x.get("port") == e1.port)
        eid2 = next(x["engine_id"] for x in found["engines"] if x.get("port") == e2.port)
        # 不存在的实例：明确拒绝且不登记
        bad = await app.rpc_call("models.adopt", {"base_url": e1.url, "model": "model-b", "engine_id": "e:strata:missing"})
        assert bad["saved"] is False and bad["engine_id"] == "e:strata:missing" and bad["reason_code"] == "engine_not_found"
        assert not app.model_sources._load()["items"]
        # 实例与地址不一致：拒绝，不把另一台引擎登记到请求地址上
        mismatch = await app.rpc_call("models.adopt", {"base_url": e1.url, "model": "model-b", "engine_id": eid2})
        assert mismatch["saved"] is False and mismatch["engine_id"] == eid2 and mismatch["reason_code"] == "engine_mismatch"
        assert not app.model_sources._load()["items"]
        # 正确绑定实例：传给内部 adopt 并回显 engine_id
        ok = await app.rpc_call("models.adopt", {"base_url": e1.url, "model": "model-b", "engine_id": eid1})
        assert ok["saved"] is True and ok["id"] and ok["engine_id"] == eid1
        item = next(x for x in app.model_sources._load()["items"] if x["id"] == ok["id"])
        assert item["model"] == "model-b" and item["base_url"] == e1.url + "/v1"
        # 只给 engine_id（省略 base_url）也能按实例地址解析并绑定
        ok2 = await app.rpc_call("models.adopt", {"engine_id": eid2, "model": "model-b"})
        assert ok2["saved"] is True and ok2["id"] != ok["id"] and ok2["engine_id"] == eid2
    finally:
        await e1.runner.cleanup()
        await e2.runner.cleanup()
        await app.llm.aclose()
        await app.close()


# ---------- Codex 第一轮复审 R01 / R02 ----------

def _reserve_stopped_port() -> tuple[int, socket.socket | None]:
    """分配一个当前未监听的本机端口。Linux 持未 listen 的绑定套接字防止并行 worker 抢占同端口；
    macOS/Windows 避开系统临时端口段并立刻关闭，避免 connect 触发 SYN 超时。"""
    import os
    import socket
    import sys

    if sys.platform.startswith("linux"):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1], s
    base = 21000 + (os.getpid() % 700) * 10
    for off in range(100):
        cand = 21000 + ((base - 21000 + off) % 7900)
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", cand))
            s.close()
            return cand, None
        except OSError:
            s.close()
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port, None


def _stopped_strata_marker(tmp_path, port: int, model: str = "model-a"):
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


async def _fast_start_watchers(monkeypatch):
    import asyncio as _asyncio
    orig_sleep = _asyncio.sleep
    async def fast_sleep(delay, *a, **kw):
        return await orig_sleep(0 if delay == 2.0 else delay)
    monkeypatch.setattr(engines.asyncio, "sleep", fast_sleep)


async def test_start_handoff_exception_and_cancel_leave_terminal_operation(tmp_path, monkeypatch):
    from pam.model import recovery

    port, hold = _reserve_stopped_port()
    d = _stopped_strata_marker(tmp_path, port)
    monkeypatch.setenv("STRATA_DATA_DIR", str(d))
    monkeypatch.setattr(engines, "PORTS", ())
    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: coro.close())
    app = make_app(tmp_path / "pam")
    mode = {"value": "boom"}
    try:
        found = await engines.discover(app)
        engine_id = next(e["engine_id"] for e in found["engines"] if e.get("port") == port)

        async def fake_start(argv, **kw):
            if mode["value"] == "boom":
                raise RuntimeError("spawn failed")
            if mode["value"] == "cancel":
                raise asyncio.CancelledError()
            return SimpleNamespace(pid=4242, returncode=None)

        monkeypatch.setattr(engines.subproc, "start", fake_start)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": engine_id, "rev": rev})
        assert r["ok"] is False and r["state"] == "failed" and r["reason_code"] == "start_failed"
        rec = app.model_sources.view(refresh=False)["recovery"]
        assert rec["operation_id"] == r["operation_id"] and rec["state"] == "failed"
        assert not engines._state(app).get("starting") and not engines._state(app).get("starting_op")

        mode["value"] = "cancel"
        rev = app.model_sources.view(refresh=False)["order_rev"]
        with pytest.raises(asyncio.CancelledError):
            await recovery.recover(app, {"action": "start_and_use", "engine_id": engine_id, "rev": rev})
        rec = app.model_sources.view(refresh=False)["recovery"]
        assert rec["state"] == "cancelled" and rec["operation_id"] != r["operation_id"]
        assert not engines._state(app).get("starting")

        mode["value"] = "ok"
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r3 = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": engine_id, "rev": rev})
        assert r3["ok"] and r3["state"] == "running" and r3["operation_id"] not in (r["operation_id"], rec["operation_id"])
    finally:
        if hold is not None:
            hold.close()
        await app.llm.aclose()
        await app.close()


async def test_install_handoff_failure_pid_failure_and_next_recovery(tmp_path, monkeypatch):
    from pam.model import recovery

    app = make_app(tmp_path / "pam")
    try:
        async def good_plan(model=None):
            return {"ok": True, "model": "qwen-q2", "strata_model": "Q2_0", "family": "qwen", "port": 18099}

        monkeypatch.setattr(engines, "install_plan", good_plan)
        monkeypatch.setattr(engines, "_install_argv", lambda *a, **kw: ["fake-install"])
        state = {"mode": "boom"}
        stopped = []

        async def fake_start(argv, **kw):
            if state["mode"] == "boom":
                raise OSError("cannot spawn installer")
            return SimpleNamespace(pid=7654, returncode=None)

        monkeypatch.setattr(engines.subproc, "start", fake_start)
        monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: coro.close())
        monkeypatch.setattr(engines.oscompat, "stop_tree", lambda pid, grace=2.0: stopped.append(pid) or True)

        r = await app.rpc_call("models.recover", {"action": "install_and_use", "model": "qwen-q2"})
        assert r["ok"] is False and r["state"] == "failed" and r["reason_code"] == "install_start_failed"
        rec = app.model_sources.view(refresh=False)["recovery"]
        assert rec["operation_id"] == r["operation_id"] and rec["state"] == "failed"
        assert not engines._state(app).get("installing")

        # PID 文件写入失败：已经拉起的进程必须被收掉，操作落终态
        log_file = tmp_path / "install.log"
        pid_dir = tmp_path / "pid_is_a_directory"
        pid_dir.mkdir()
        monkeypatch.setattr(engines, "_install_files", lambda _app: (log_file, pid_dir))
        state["mode"] = "ok"
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r2 = await app.rpc_call("models.recover", {"action": "install_and_use", "model": "qwen-q2", "rev": rev})
        assert r2["ok"] is False and r2["state"] == "failed" and r2["reason_code"] == "install_start_failed"
        assert stopped == [7654]
        rec2 = app.model_sources.view(refresh=False)["recovery"]
        assert rec2["operation_id"] == r2["operation_id"] and rec2["state"] == "failed"
        assert not engines._state(app).get("installing")

        # 修复环境后下一次恢复仍可受理
        real_log = tmp_path / "real-install.log"
        monkeypatch.setattr(engines, "_install_files", lambda _app: (real_log, tmp_path / "real.pid"))
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r3 = await app.rpc_call("models.recover", {"action": "install_and_use", "model": "qwen-q2", "rev": rev})
        assert r3["ok"] and r3["state"] == "running" and r3["operation_id"] not in (r["operation_id"], r2["operation_id"])
    finally:
        await app.llm.aclose()
        await app.close()


@pytest.mark.parametrize("lang", ["zh", "en"])
@pytest.mark.parametrize("stage,reason", [("verifying", "verify_failed"), ("saving", "save_failed")])
async def test_recovery_exception_stays_out_of_models_updated(mapp, server, monkeypatch, caplog, lang, stage, reason):
    from pam.model import model_errors, recovery

    mapp.cfg.language = lang
    sid = (await add(mapp, server, "a", KEY_A))["id"]
    error = OSError(5, "OSError reading file", "/tmp/private/provider.json")
    if stage == "verifying":
        monkeypatch.setattr(mapp.model_sources, "retest", AsyncMock(side_effect=error))
    else:
        monkeypatch.setattr(recovery, "commit_verified_target", Mock(side_effect=error))

    result = await settle_recover(mapp, await mapp.rpc_call("models.recover", {"action": "verify_and_use", "source_id": sid}))
    events = [e["payload"]["recovery"] for e in mapp.bus.since(0) if e["event"] == "models.updated"
              and e["payload"].get("recovery", {}).get("operation_id") == result["operation_id"]]
    failed, = [op for op in events if op["state"] == "failed"]
    assert failed["stage"] == stage and failed["reason_code"] == reason
    assert failed["error"] == model_errors.message(reason, lang) == recovery._current_op(mapp)["error"]
    assert not failed.get("error_detail")
    assert all(text not in json.dumps(events) for text in ("/tmp/", "provider.json", "OSError", "Errno", "Traceback"))
    assert any(record.exc_info and record.exc_info[1] is error for record in caplog.records)


async def test_commit_transaction_exception_terminal_and_recoverable(server, tmp_path, monkeypatch):
    app = make_app(tmp_path / "pam")
    try:
        a = (await add(app, server, "a", KEY_A))["id"]
        await app.rpc_call("models.order", {"order": [a, PLATFORM], "disabled": [PLATFORM]})
        before = app.model_sources._load()
        orig = app.db.kv_set_tx
        def boom(*a, **kw):
            raise RuntimeError("disk write failed")
        monkeypatch.setattr(app.db, "kv_set_tx", boom)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r = await settle_recover(app, await app.rpc_call("models.recover", {"action": "verify_and_use", "source_id": a, "rev": rev}))
        assert r["ok"] is False and r["state"] == "failed" and r["reason_code"] == "save_failed"
        rec = app.model_sources.view(refresh=False)["recovery"]
        assert rec["operation_id"] == r["operation_id"] and rec["state"] == "failed"
        assert app.model_sources._load() == before  # 未提交任何半成品配置
        monkeypatch.setattr(app.db, "kv_set_tx", orig)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r2 = await settle_recover(app, await app.rpc_call("models.recover", {"action": "verify_and_use", "source_id": a, "rev": rev}))
        assert r2["ok"] and r2["state"] == "ready" and r2["operation_id"] != r["operation_id"]
    finally:
        await app.llm.aclose()
        await app.close()


async def test_watch_start_explicit_model_survives_async_start(tmp_path, monkeypatch):
    from test_engines import FakeEngine

    port, hold = _reserve_stopped_port()
    d = _stopped_strata_marker(tmp_path, port, model="model-a")
    monkeypatch.setenv("STRATA_DATA_DIR", str(d))
    monkeypatch.setattr(engines, "PORTS", ())
    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    app = make_app(tmp_path / "pam")
    fake = None
    try:
        found = await engines.discover(app)
        engine_id = next(e["engine_id"] for e in found["engines"] if e.get("port") == port)
        watchers = []
        real_spawn = engines.bg.spawn

        def capture_spawn(coro, **kw):
            if kw.get("name") == "engines.watch_start":
                watchers.append(coro)
                return None
            return real_spawn(coro, **kw)
        monkeypatch.setattr(engines.bg, "spawn", capture_spawn)
        async def fake_start(argv, **kw):
            return SimpleNamespace(pid=4242, returncode=None)
        monkeypatch.setattr(engines.subproc, "start", fake_start)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": engine_id,
                                                  "model": "model-a", "rev": rev})
        assert r["ok"] and r["state"] == "running"
        # 真实引擎公布顺序为 B,A；必须仍选择用户指定的 A（第二候选）
        if hold is not None:
            hold.close()
        fake = await FakeEngine("strata", ["model-b", "model-a"]).start(port)
        await _fast_start_watchers(monkeypatch)
        await asyncio.wait_for(watchers[0], 10)
        rec = app.model_sources.view(refresh=False)["recovery"]
        assert rec["operation_id"] == r["operation_id"] and rec["state"] == "ready", rec
        item = next(x for x in app.model_sources._load()["items"] if x.get("model") in ("model-a", "model-b"))
        assert item["model"] == "model-a"
        fake.calls.clear()
        await app.llm.chat([{"role": "user", "content": "hi"}], role="chat")
        assert "model-a" in fake.calls and "model-b" not in fake.calls
    finally:
        if hold is not None:
            hold.close()
        if fake is not None:
            await fake.runner.cleanup()
        await app.llm.aclose()
        await app.close()


async def test_watch_start_explicit_model_missing_fails_not_fallback(tmp_path, monkeypatch):
    from test_engines import FakeEngine

    port, hold = _reserve_stopped_port()
    d = _stopped_strata_marker(tmp_path, port, model="model-a")
    monkeypatch.setenv("STRATA_DATA_DIR", str(d))
    monkeypatch.setattr(engines, "PORTS", ())
    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    app = make_app(tmp_path / "pam")
    fake = None
    try:
        found = await engines.discover(app)
        engine_id = next(e["engine_id"] for e in found["engines"] if e.get("port") == port)
        watchers = []
        monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: watchers.append(coro))
        async def fake_start(argv, **kw):
            return SimpleNamespace(pid=4242, returncode=None)
        monkeypatch.setattr(engines.subproc, "start", fake_start)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": engine_id,
                                                  "model": "model-a", "rev": rev})
        assert r["ok"] and r["state"] == "running"
        if hold is not None:
            hold.close()
        fake = await FakeEngine("strata", ["model-b"]).start(port)  # 指定 A 不存在，只有 B
        await _fast_start_watchers(monkeypatch)
        await asyncio.wait_for(watchers[0], 10)
        rec = app.model_sources.view(refresh=False)["recovery"]
        assert rec["operation_id"] == r["operation_id"] and rec["state"] == "failed"
        assert rec.get("reason_code") == "model_not_found"
        assert not [x for x in app.model_sources._load()["items"] if x.get("model") == "model-b"]
        assert not fake.calls  # 没有把 B 当作成功目标去跑普通聊天验证
    finally:
        if hold is not None:
            hold.close()
        if fake is not None:
            await fake.runner.cleanup()
        await app.llm.aclose()
        await app.close()


# ---------- Codex 第二轮复评 R02-A / R02-B ----------

@pytest.mark.parametrize("models", [["model-b", "model-a"], ["model-a", "model-b"]])
async def test_watch_start_without_explicit_model_multi_candidates_requires_choice(tmp_path, monkeypatch, models):
    from test_engines import FakeEngine

    port, hold = _reserve_stopped_port()
    d = _stopped_strata_marker(tmp_path, port, model=models[0])
    monkeypatch.setenv("STRATA_DATA_DIR", str(d))
    monkeypatch.setattr(engines, "PORTS", ())
    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    app = make_app(tmp_path / "pam")
    fake = None
    try:
        found = await engines.discover(app)
        engine_id = next(e["engine_id"] for e in found["engines"] if e.get("port") == port)
        watchers = []
        monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: watchers.append(coro))
        async def fake_start(argv, **kw):
            return SimpleNamespace(pid=4242, returncode=None)
        monkeypatch.setattr(engines.subproc, "start", fake_start)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": engine_id, "rev": rev})
        assert r["ok"] and r["state"] == "running"
        if hold is not None:
            hold.close()
        fake = await FakeEngine("strata", models).start(port)
        await _fast_start_watchers(monkeypatch)
        await asyncio.wait_for(watchers[0], 10)
        rec = app.model_sources.view(refresh=False)["recovery"]
        assert rec["operation_id"] == r["operation_id"] and rec["state"] == "failed"
        assert rec.get("reason_code") == "ambiguous_target"
        assert not [x for x in app.model_sources._load()["items"] if x.get("model") in models]
        assert not fake.calls  # 没有把任何探测首候选拿去跑普通聊天验证
    finally:
        if hold is not None:
            hold.close()
        if fake is not None:
            await fake.runner.cleanup()
        await app.llm.aclose()
        await app.close()


async def test_verify_engine_route_without_model_multi_candidates_requires_choice(tmp_path, monkeypatch):
    from test_engines import FakeEngine

    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    fake = await FakeEngine("strata", ["model-b", "model-a"]).start()
    monkeypatch.setattr(engines, "PORTS", (("strata", fake.port),))
    app = make_app(tmp_path / "pam")
    try:
        found = await app.rpc_call("models.discover", {})
        eid = next(e["engine_id"] for e in found["engines"] if e.get("port") == fake.port)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r = await settle_recover(app, await app.rpc_call("models.recover", {"action": "verify_and_use", "engine_id": eid, "rev": rev}))
        assert r["ok"] is False and r["state"] == "failed" and r["reason_code"] == "ambiguous_target"
        assert sorted(c["model"] for c in (r.get("choices") or [])) == ["model-a", "model-b"]
        assert not [x for x in app.model_sources._load()["items"] if x.get("model") in ("model-a", "model-b")]
        assert not fake.calls
    finally:
        await fake.runner.cleanup()
        await app.llm.aclose()
        await app.close()


async def test_verify_engine_route_without_model_single_candidate_still_uses_it(tmp_path, monkeypatch):
    from test_engines import FakeEngine

    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    fake = await FakeEngine("strata", ["only-model"]).start()
    monkeypatch.setattr(engines, "PORTS", (("strata", fake.port),))
    app = make_app(tmp_path / "pam")
    try:
        found = await app.rpc_call("models.discover", {})
        eid = next(e["engine_id"] for e in found["engines"] if e.get("port") == fake.port)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r = await settle_recover(app, await app.rpc_call("models.recover", {"action": "verify_and_use", "engine_id": eid, "rev": rev}))
        assert r["ok"] and r["state"] == "ready"
        item = next(x for x in app.model_sources._load()["items"] if x.get("model") == "only-model")
        assert item["model"] == "only-model"
    finally:
        await fake.runner.cleanup()
        await app.llm.aclose()
        await app.close()


async def test_starting_engine_request_reuse_compares_model_and_version(server, tmp_path, monkeypatch):
    port, hold = _reserve_stopped_port()
    d = _stopped_strata_marker(tmp_path, port, model="model-a")
    monkeypatch.setenv("STRATA_DATA_DIR", str(d))
    monkeypatch.setattr(engines, "PORTS", ())
    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    app = make_app(tmp_path / "pam")
    watchers = []
    try:
        other = (await add(app, server, "x", KEY_A))["id"]
        found = await engines.discover(app)
        engine_id = next(e["engine_id"] for e in found["engines"] if e.get("port") == port)
        monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: watchers.append(coro))
        async def fake_start(argv, **kw):
            return SimpleNamespace(pid=4242, returncode=None)
        monkeypatch.setattr(engines.subproc, "start", fake_start)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r1 = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": engine_id,
                                                   "model": "model-a", "rev": rev})
        assert r1["ok"] and r1["state"] == "running" and watchers
        # 同实例同模型同版本：幂等复用原操作 ID，不新建 watcher
        r_same = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": engine_id,
                                                       "model": "model-a", "rev": rev})
        assert r_same["ok"] and r_same["state"] == "running" and r_same["operation_id"] == r1["operation_id"]
        assert len(watchers) == 1
        # 同实例不同模型：busy，不冒充已受理成功，也不打断原操作
        r_other = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": engine_id,
                                                        "model": "model-b", "rev": rev})
        assert r_other["ok"] is False and r_other["state"] != "running" and r_other["reason_code"] == "busy"
        assert len(watchers) == 1
        rec = app.model_sources.view(refresh=False)["recovery"]
        assert rec["state"] == "running" and rec["operation_id"] == r1["operation_id"]
        # 版本变化后，同模型请求也不得错误复用旧操作
        cur_order = list(app.model_sources._load().get("order") or [])
        flipped = list(reversed(cur_order)) if len(cur_order) > 1 else [*cur_order, PLATFORM]
        await app.rpc_call("models.order", {"order": flipped, "disabled": []})
        rev_new = app.model_sources.view(refresh=False)["order_rev"]
        assert rev_new != rev
        r_newrev = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": engine_id,
                                                         "model": "model-a", "rev": rev_new})
        assert r_newrev["ok"] is False and r_newrev["reason_code"] == "busy"
        assert len(watchers) == 1
        rec2 = app.model_sources.view(refresh=False)["recovery"]
        assert rec2["state"] == "running" and rec2["operation_id"] == r1["operation_id"]
    finally:
        if hold is not None:
            hold.close()
        for w in watchers:
            w.close()
        await app.llm.aclose()
        await app.close()


async def test_starting_engine_conflict_request_does_not_steal_original_watcher_result(tmp_path, monkeypatch):
    from test_engines import FakeEngine

    port, hold = _reserve_stopped_port()
    d = _stopped_strata_marker(tmp_path, port, model="model-a")
    monkeypatch.setenv("STRATA_DATA_DIR", str(d))
    monkeypatch.setattr(engines, "PORTS", ())
    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    app = make_app(tmp_path / "pam")
    watchers = []
    fake = None
    try:
        found = await engines.discover(app)
        engine_id = next(e["engine_id"] for e in found["engines"] if e.get("port") == port)
        monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: watchers.append(coro))
        async def fake_start(argv, **kw):
            return SimpleNamespace(pid=4242, returncode=None)
        monkeypatch.setattr(engines.subproc, "start", fake_start)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r_a = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": engine_id,
                                                    "model": "model-a", "rev": rev})
        assert r_a["ok"] and r_a["state"] == "running" and len(watchers) == 1
        # 同一 revision 下 A 启动中请求 B：明确 busy，不替换/打断原 A 操作
        r_b = await app.rpc_call("models.recover", {"action": "start_and_use", "engine_id": engine_id,
                                                    "model": "model-b", "rev": rev})
        assert r_b["ok"] is False and r_b["reason_code"] == "busy" and len(watchers) == 1
        rec = app.model_sources.view(refresh=False)["recovery"]
        assert rec["state"] == "running" and rec["operation_id"] == r_a["operation_id"]

        # 原 watcher 真正执行到 ready，只保存 A，普通聊天只命中 A
        if hold is not None:
            hold.close()
        fake = await FakeEngine("strata", ["model-b", "model-a"]).start(port)
        await _fast_start_watchers(monkeypatch)
        await asyncio.wait_for(watchers[0], 10)
        rec2 = app.model_sources.view(refresh=False)["recovery"]
        assert rec2["operation_id"] == r_a["operation_id"] and rec2["state"] == "ready", rec2
        items = app.model_sources._load()["items"]
        assert [x.get("model") for x in items] == ["model-a"]
        fake.calls.clear()
        await app.llm.chat([{"role": "user", "content": "hi"}], role="chat")
        assert fake.calls == ["model-a"]
    finally:
        if hold is not None:
            hold.close()
        if fake is not None:
            await fake.runner.cleanup()
        for w in watchers:
            w.close()
        await app.llm.aclose()
        await app.close()


async def test_verify_registered_source_with_invalid_saved_model_or_empty_candidates(tmp_path, monkeypatch):
    from test_engines import FakeEngine

    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])
    monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: coro.close())
    fake = await FakeEngine("strata", ["model-b", "model-c"]).start()
    monkeypatch.setattr(engines, "PORTS", (("strata", fake.port),))
    app = make_app(tmp_path / "pam")
    try:
        app.db.kv_set("models.sources", json.dumps({"items": [
            {"id": "s1", "name": "旧来源", "preset": "custom", "base_url": fake.url + "/v1",
             "model": "model-a", "key": None, "rev": 0}],
            "order": ["s1", PLATFORM], "disabled": [PLATFORM]}))
        app.model_sources.sync(force=True)
        found = await app.rpc_call("models.discover", {})
        eid = next(e["engine_id"] for e in found["engines"] if e.get("port") == fake.port)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r = await app.rpc_call("models.recover", {"action": "verify_and_use", "source_id": "s1",
                                                  "engine_id": eid, "rev": rev})
        assert r["ok"] is False and r["state"] == "failed" and r["reason_code"] == "model_not_found"
        assert not r.get("choices")
        before = app.model_sources._load()
        assert next(x for x in before["items"] if x["id"] == "s1")["model"] == "model-a"
        # 显式指定 B/C 仍受来源保存模型一致性保护，不能改掉旧来源目标
        with pytest.raises(Exception, match="目标来源与引擎的实际地址或模型不一致"):
            await app.rpc_call("models.recover", {"action": "verify_and_use", "source_id": "s1",
                                                  "engine_id": eid, "model": "model-b", "rev": rev})
        assert app.model_sources._load() == before

        # 没有任何聊天候选：统一返回 no_chat_model，不返回空候选的 ambiguous_target
        await fake.runner.cleanup()
        fake = await FakeEngine("strata", []).start(fake.port)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        r2 = await app.rpc_call("models.recover", {"action": "verify_and_use", "source_id": "s1",
                                                   "engine_id": eid, "rev": rev})
        assert r2["ok"] is False and r2["state"] == "failed" and r2["reason_code"] == "no_chat_model"
        assert not r2.get("choices")
    finally:
        if fake is not None:
            await fake.runner.cleanup()
        await app.llm.aclose()
        await app.close()


@pytest.mark.parametrize("lang", ["zh", "en"])
async def test_commit_sync_failure_logs_second_error_and_localizes_result(server, tmp_path, monkeypatch, caplog, lang):
    from pam.model import model_errors, recovery

    app = make_app(tmp_path / "pam")
    try:
        app.cfg.language = lang
        a = (await add(app, server, "a", KEY_A))["id"]
        app.model_sources.sync(force=True)
        rev = app.model_sources.view(refresh=False)["order_rev"]
        op, _ = recovery.begin_operation(app, "verify_and_use", stage="saving", rev=rev, source_id=a)
        orig_sync = app.model_sources.sync
        calls = []
        second = RuntimeError("第二次同步失败 /tmp/private/provider.json")

        def flaky_sync(*args, **kwargs):
            calls.append((args, kwargs))
            if len(calls) == 1:
                raise RuntimeError("第一次同步失败")
            if len(calls) == 2:
                raise second
            return orig_sync(*args, **kwargs)
        monkeypatch.setattr(app.model_sources, "sync", flaky_sync)
        res = recovery.commit_verified_target(app, op["operation_id"],
                                              {"sid": a, "kind": "existing_user", "checks": None, "target": {}})
        assert len(calls) == 2
        assert res["ok"] is False and res["state"] == "failed" and res["stage"] == "saving"
        assert res["reason_code"] == "sync_failed" and res["saved"] is True
        assert any(record.exc_info and record.exc_info[1] is second for record in caplog.records)
        failed, = [e["payload"]["recovery"] for e in app.bus.since(0) if e["event"] == "models.updated"
                   and e["payload"].get("recovery", {}).get("operation_id") == op["operation_id"]
                   and e["payload"]["recovery"]["state"] == "failed"]
        assert res["error"] == res["recovery"]["error"] == failed["error"] == model_errors.message("sync_failed", lang)
        blob = json.dumps([res, failed], ensure_ascii=False)
        assert all(text not in blob for text in ("第一次同步失败", "第二次同步失败", "RuntimeError", "/tmp/", "provider.json", "Traceback"))
        raw = engines._state(app)["recovery"]
        assert raw["operation_id"] == op["operation_id"] and raw["state"] == "failed"
        assert raw["reason_code"] == "sync_failed"
    finally:
        await app.llm.aclose()
        await app.close()


async def test_watch_install_verify_exception_keeps_error_on_failed_op(tmp_path, monkeypatch):
    from pam.model import recovery

    app = make_app(tmp_path / "pam")
    try:
        log, pid = engines._install_files(app)
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(engines.RUN_MARK + "t\nSTEP:start:wait\nSTEP:done:wait\n", encoding="utf-8")
        pid.write_text("12345", encoding="utf-8")
        op, _ = recovery.begin_operation(app, "install_and_use", stage="installing",
                                         mode="use", model="qwen-q2", port=18099)
        monkeypatch.setattr(engines, "_alive", lambda p: False)

        async def boom(*a, **kw):
            raise RuntimeError("安装后验证失败")
        monkeypatch.setattr(recovery, "complete_install_use", boom)
        await engines._watch_install(app, pid, op, expected_pid="12345")
        raw = engines._state(app)["recovery"]
        assert raw["operation_id"] == op["operation_id"] and raw["state"] == "failed"
        assert raw["reason_code"] == "verify_failed" and raw["stage"] == "verifying"
        assert "安装后验证失败" in raw["error"]
        assert not pid.exists()
    finally:
        await app.llm.aclose()
        await app.close()


async def test_watch_start_verify_exception_keeps_error_on_failed_op(tmp_path, monkeypatch):
    from pam.model import recovery

    app = make_app(tmp_path / "pam")
    try:
        op, _ = recovery.begin_operation(app, "start_and_use", stage="starting",
                                         engine_id="e:strata:127.0.0.1:18099", mode="use")

        async def fast_sleep(delay, *a, **kw):
            return None

        async def ready(*a, **kw):
            return True

        async def boom(*a, **kw):
            raise RuntimeError("启动后验证失败")
        monkeypatch.setattr(engines.asyncio, "sleep", fast_sleep)
        monkeypatch.setattr(engines, "_port_ready", ready)
        monkeypatch.setattr(recovery, "complete_engine_use", boom)
        await engines._watch_start(app, "strata", "测试引擎", None, None, False,
                                   engine_id="e:strata:127.0.0.1:18099", port=18099,
                                   recovery_op={"operation_id": op["operation_id"], "mode": "use"})
        raw = engines._state(app)["recovery"]
        assert raw["operation_id"] == op["operation_id"] and raw["state"] == "failed"
        assert raw["reason_code"] == "verify_failed" and raw["stage"] == "verifying"
        assert "启动后验证失败" in raw["error"]
        assert not engines._state(app).get("starting") and not engines._state(app).get("starting_op")
    finally:
        await app.llm.aclose()
        await app.close()
