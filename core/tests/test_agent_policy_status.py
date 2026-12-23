# 验证 Agent 状态只读、装配迁移和设置回执的事务边界。
# 在 core 下运行 python -m pytest -n0 -q tests/test_agent_policy_status.py。
# 依赖 conftest 的临时库，不读写真实工具配置。
import asyncio
import json
import threading

import pytest
from conftest import mk

from pam.agent_ingest import AgentIngest, inject, policy, routes
from pam.base.rpc_base import RpcError


def _cursor_agent(result):
    return next(row for row in result["agents"] if row["agent"] == "cursor")


def test_status_reads_legacy_decision_without_migrating_until_assembly(app, tmp_path, monkeypatch):
    ai = app.agent_ingest
    monkeypatch.setattr(ai, "hooks_status", lambda: {})
    app.db.kv_set(policy.SETTINGS_KEY, '{"agents":{"cursor":false}}')
    assert not app.db.kv_get(policy.POLICY_KEY)
    assert _cursor_agent(ai.status())["enabled"] is False
    assert not app.db.kv_get(policy.POLICY_KEY)

    restarted = mk(app, AgentIngest, h=tmp_path)
    assert restarted.agent_on("cursor") is False
    assert json.loads(app.db.kv_get(policy.POLICY_KEY))["agents"]["cursor"]["read"] is False
    app.db.kv_set(policy.SETTINGS_KEY, '{"agents":{"cursor":true}}')
    assert _cursor_agent(ai.status())["enabled"] is False
    assert json.loads(app.db.kv_get(policy.SETTINGS_KEY))["agents"]["cursor"] is True


def test_status_never_repairs_or_grants_unreadable_policy(app, monkeypatch):
    ai = app.agent_ingest
    monkeypatch.setattr(ai, "hooks_status", lambda: {})
    app.db.kv_set(policy.POLICY_KEY, "{bad")
    result = ai.status()
    assert not _cursor_agent(result)["enabled"]
    assert "cursor" in result["source_policy"]["blocked"]
    assert app.db.kv_get(policy.POLICY_KEY) == "{bad"


@pytest.mark.parametrize("method,agents,enabled", [("set", {"cursor": False}, False), ("enable", ["cursor"], True)])
async def test_control_receipt_no_stats(app, monkeypatch, method, agents, enabled):
    ai = app.agent_ingest
    app.ingest.register_source("agent.cursor", platform="core", origin_kind="agent_runtime")
    owner = threading.get_ident()
    hooks_applied = []
    events = []

    def apply_hooks():
        assert not app.db.in_write()
        hooks_applied.append(threading.get_ident())
        return []

    monkeypatch.setattr(ai, "apply_hooks", apply_hooks)
    monkeypatch.setattr(ai, "status", lambda: pytest.fail("开关回执不应等待统计"))
    app.bus.observe(lambda ev: events.append((ev["event"], app.db.in_write()))
                    if ev["event"] in ("ingest.updated", "modules.updated") else None)
    read_controls = ai._agent_controls

    def committed_controls():
        assert threading.get_ident() != owner and app.db.in_write()
        return read_controls()

    monkeypatch.setattr(ai, "_agent_controls", committed_controls)
    handler = {r.name: r.fn for r in routes(app)}[f"agents.ingest.{method}"]
    with pytest.raises(RpcError):
        await handler({"agents": agents, "control_only": "false"}, None)
    assert not hooks_applied and not events
    result = await handler({"agents": agents, "control_only": True}, None)
    row = _cursor_agent(result)
    assert row["enabled"] is enabled and set(row) == {"agent", "name", "enabled", "source_policy"}
    assert "observations" not in row and "progress" not in row
    assert row["source_policy"]["status"] == "resolved" and result["applied"] == []
    assert ai.agent_on("cursor") is enabled
    assert hooks_applied and events and all(not in_write for _, in_write in events)
    if method == "enable":
        assert result["enabled"] == ["cursor"] and result["hooks"] is False
        assert set(result) == {"agents", "enabled", "hooks", "applied"}


async def test_failed_settings_batch_does_not_publish_partial_policy(app, monkeypatch):
    ai = app.agent_ingest
    row = app.ingest.register_source("agent.cursor", platform="core", origin_kind="agent_runtime")
    assert row["read_enabled"] is True
    original_policy = app.db.kv_get(policy.POLICY_KEY)
    original_settings = app.db.kv_get(policy.SETTINGS_KEY)
    original_events = app.db.all("SELECT seq, type, payload FROM events ORDER BY seq")
    monkeypatch.setattr(ai, "apply_hooks", lambda: pytest.fail("写入失败不应改 hook"))

    def fail_save(_):
        raise OSError("write failed")

    monkeypatch.setattr(ai, "_save", fail_save)
    handler = {r.name: r.fn for r in routes(app)}["agents.ingest.set"]
    with pytest.raises(OSError, match="write failed"):
        await handler({"agents": {"cursor": False, "codex": False}, "control_only": True}, None)
    assert app.db.kv_get(policy.POLICY_KEY) == original_policy
    assert app.db.kv_get(policy.SETTINGS_KEY) == original_settings
    assert app.ingest.get_source("agent.cursor")["read_enabled"] is True
    assert app.db.all("SELECT seq, type, payload FROM events ORDER BY seq") == original_events


async def test_failed_enable_rolls_back_module_rows_and_events(app, monkeypatch):
    ai = app.agent_ingest
    app.modules.set("agent_ingest", False)
    assert not app.modules.enabled("agent_ingest")
    original_policy = app.db.kv_get(policy.POLICY_KEY)
    original_settings = app.db.kv_get(policy.SETTINGS_KEY)
    original_events = app.db.all("SELECT seq, type, payload FROM events ORDER BY seq")
    monkeypatch.setattr(ai, "apply_hooks", lambda: pytest.fail("写入失败不应改 hook"))

    def fail_save(_):
        raise OSError("write failed")

    monkeypatch.setattr(ai, "_save", fail_save)
    handler = {r.name: r.fn for r in routes(app)}["agents.ingest.enable"]
    with pytest.raises(OSError, match="write failed"):
        await handler({"agents": ["cursor"], "hooks": True, "control_only": True}, None)
    assert app.modules.enabled("agent_ingest") is False
    assert app.db.kv_get(policy.POLICY_KEY) == original_policy
    assert app.db.kv_get(policy.SETTINGS_KEY) == original_settings
    assert app.ingest.get_source("agent.cursor") is None
    assert app.db.all("SELECT seq, type, payload FROM events ORDER BY seq") == original_events


async def test_failed_module_switch_rolls_back_enable_writes(app, monkeypatch):
    ai = app.agent_ingest
    app.modules.set("agent_ingest", False)
    original_policy = app.db.kv_get(policy.POLICY_KEY)
    original_settings = app.db.kv_get(policy.SETTINGS_KEY)
    original_events = app.db.all("SELECT seq, type, payload FROM events ORDER BY seq")
    monkeypatch.setattr(ai, "apply_hooks", lambda: pytest.fail("写入失败不应改 hook"))

    def fail_set(*args, **kwargs):
        raise OSError("module failed")

    monkeypatch.setattr(app.modules, "set", fail_set)
    handler = {r.name: r.fn for r in routes(app)}["agents.ingest.enable"]
    with pytest.raises(OSError, match="module failed"):
        await handler({"agents": ["cursor"], "hooks": True, "control_only": True}, None)
    assert app.modules.enabled("agent_ingest") is False
    assert app.db.kv_get(policy.POLICY_KEY) == original_policy
    assert app.db.kv_get(policy.SETTINGS_KEY) == original_settings
    assert app.ingest.get_source("agent.cursor") is None
    assert app.db.all("SELECT seq, type, payload FROM events ORDER BY seq") == original_events


async def test_hook_trigger_switch_control_only_and_default_compat(app, tmp_path, monkeypatch):
    home = tmp_path / "home"
    for name in (".claude", ".codex", ".cursor"):
        (home / name).mkdir(parents=True)
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    ai = app.agent_ingest
    ai._save({"local": True, "hooks": False, "agents": {}})
    assert ai.local() is True
    applied = []
    original_apply = ai.apply_hooks

    def apply_hooks():
        assert not app.db.in_write()
        applied.append(1)
        return original_apply()

    monkeypatch.setattr(ai, "apply_hooks", apply_hooks)
    handler = {r.name: r.fn for r in routes(app)}["agents.ingest.set"]
    out = await handler({"agents": {"claude": True, "codex": True, "cursor": False}, "hooks": True, "control_only": True}, None)
    assert set(out) == {"agents", "applied"} and out["applied"] and applied
    assert all(set(a) == {"agent", "name", "enabled", "source_policy"} for a in out["agents"])
    assert _cursor_agent(out)["enabled"] is False
    assert next(a for a in out["agents"] if a["agent"] == "claude")["enabled"] is True
    assert ai.settings()["hooks"] is True
    assert inject.installed("claude", home) and inject.installed("codex", home)
    assert not inject.installed("cursor", home)  # 读取关掉的工具不装会话结束 hook
    out = await handler({"hooks": False, "control_only": True}, None)
    assert ai.settings()["hooks"] is False
    assert not any(inject.installed(t, home) for t in inject.TARGETS)
    assert all(not inject.config_path(t, home).exists() for t in inject.TARGETS)

    enable = {r.name: r.fn for r in routes(app)}["agents.ingest.enable"]
    out = await enable({"agents": ["claude"], "control_only": True}, None)
    assert out["hooks"] is False and not any(inject.installed(t, home) for t in inject.TARGETS)
    full = await enable({"agents": ["claude"]}, None)
    assert {"local", "agents", "last_scan", "home", "enabled", "hooks", "applied"} <= set(full)
    assert all("observations" in a and "files" in a and "progress" in a for a in full["agents"])


async def test_status_hook_switch_reads_do_not_write_or_migrate(app, monkeypatch):
    ai = app.agent_ingest
    monkeypatch.setattr(ai, "hooks_status", lambda: {})
    app.db.kv_set(policy.SETTINGS_KEY, '{"agents":{"cursor":false},"local":true}')
    settings = app.db.kv_get(policy.SETTINGS_KEY)
    assert app.db.kv_get(policy.POLICY_KEY) is None
    status = ai.status()
    assert _cursor_agent(status)["enabled"] is False
    assert app.db.kv_get(policy.SETTINGS_KEY) == settings
    assert app.db.kv_get(policy.POLICY_KEY) is None
    # 控制视图只读策略，也不触发装配迁移或隐式写回 hooks 键。
    controls = ai._agent_controls()
    assert next(a for a in controls if a["agent"] == "cursor")["enabled"] is False
    assert app.db.kv_get(policy.SETTINGS_KEY) == settings
    assert app.db.kv_get(policy.POLICY_KEY) is None


@pytest.mark.parametrize("method,agents", [("set", {"cursor": False}), ("enable", ["cursor"])])
async def test_control_events_dispatch_on_loop_thread_without_write_lock(app, monkeypatch, method, agents):
    ai = app.agent_ingest
    app.ingest.register_source("agent.cursor", platform="core", origin_kind="agent_runtime")
    monkeypatch.setattr(ai, "apply_hooks", lambda: [])
    app.bus._loop = None  # 模拟总线还没在事件循环里绑定过
    loop_thread = threading.get_ident()
    seen = []

    def observe(ev):
        if ev["event"] in ("ingest.updated", "modules.updated"):
            seen.append((ev["event"], threading.get_ident(), app.db.in_write()))

    app.bus.observe(observe)
    handler = {r.name: r.fn for r in routes(app)}[f"agents.ingest.{method}"]
    await handler({"agents": agents, "control_only": True}, None)
    assert seen, "设置成功应发出更新事件"
    assert all(thread == loop_thread and not in_write for _, thread, in_write in seen), seen


def test_malformed_nested_settings_fail_closed_without_read_crash(app, tmp_path, monkeypatch):
    ai = app.agent_ingest
    ai.h = tmp_path
    monkeypatch.setattr(ai, "hooks_status", lambda: {})
    monkeypatch.setattr("pam.agent_ingest.sys.platform", "linux")
    app.cfg.core_id = "heyi"
    app.db.kv_set(policy.SETTINGS_KEY, '{"agents":"bad","hooks":"yes","local":"always"}')
    controls = ai._agent_controls()
    assert all(not row["enabled"] and row["source_policy"]["status"] == "blocked" for row in controls)
    settings = ai.settings()
    assert settings["agents"] == {} and settings["hooks"] is False and settings["local"] is None
    assert ai.local() is False


async def test_committed_enable_settlement_failure_keeps_committed_state_and_dispatches(app, monkeypatch):
    ai = app.agent_ingest
    app.modules.set("agent_ingest", False)
    assert not app.modules.enabled("agent_ingest")
    events = []
    sync_calls = []

    def fail_sync(changed):
        sync_calls.append((list(changed), app.db.in_write()))
        raise OSError("sync failed")

    monkeypatch.setattr(app.tasks, "sync_modules", fail_sync)
    monkeypatch.setattr(ai, "apply_hooks", lambda: [])
    app.bus.observe(lambda ev: events.append((ev["event"], app.db.in_write()))
                    if ev["event"] in ("ingest.updated", "modules.updated") else None)
    handler = {r.name: r.fn for r in routes(app)}["agents.ingest.enable"]
    out = await handler({"agents": ["cursor"], "hooks": True, "control_only": True}, None)
    for _ in range(5):
        if any(name == "modules.updated" for name, _ in events):
            break
        await asyncio.sleep(0)
    assert out["enabled"] == ["cursor"] and out["hooks"] is True
    assert app.modules.enabled("agent_ingest") is True
    assert app.modules.overrides().get("agent_ingest") is not False
    assert app.ingest.get_source("agent.cursor") is not None
    assert app.ingest.get_source("agent.cursor")["read_enabled"] is True
    assert sync_calls and sync_calls[0][0] == ["agent_ingest"] and sync_calls[0][1] is False
    assert any(name == "modules.updated" and not in_write for name, in_write in events)
    assert any(name == "ingest.updated" and not in_write for name, in_write in events)


async def test_failed_enable_rolls_back_module_switch_without_side_effects(app, monkeypatch):
    ai = app.agent_ingest
    app.modules.set("agent_ingest", False)
    assert not app.modules.enabled("agent_ingest")
    orig_policy = app.db.kv_get(policy.POLICY_KEY)
    orig_settings = app.db.kv_get(policy.SETTINGS_KEY)
    orig_events = app.db.all("SELECT seq, type, payload FROM events ORDER BY seq")
    side_effects = []
    events = []
    real_set = app.modules.set

    def set_then_fail(*args, **kwargs):
        real_set(*args, **kwargs)
        raise OSError("after module set")

    monkeypatch.setattr(app.modules, "set", set_then_fail)
    monkeypatch.setattr(app.modules, "_halt", lambda off: side_effects.append(("halt", list(off))) or {})
    monkeypatch.setattr(app.modules, "_notify_children", lambda changed: side_effects.append(("notify", list(changed))))
    monkeypatch.setattr(app.tasks, "sync_modules", lambda changed=None: side_effects.append(("sync", list(changed or []))))
    monkeypatch.setattr(ai, "apply_hooks", lambda: pytest.fail("写入失败不应改 hook"))
    app.bus.observe(lambda ev: events.append(ev["event"])
                    if ev["event"] in ("ingest.updated", "modules.updated", "inspiration.updated") else None)
    handler = {r.name: r.fn for r in routes(app)}["agents.ingest.enable"]
    with pytest.raises(OSError, match="after module set"):
        await handler({"agents": ["cursor"], "hooks": True, "control_only": True}, None)
    assert side_effects == [] and events == []
    assert app.modules.enabled("agent_ingest") is False
    assert app.modules.overrides().get("agent_ingest") is False
    assert app.db.kv_get(policy.POLICY_KEY) == orig_policy
    assert app.db.kv_get(policy.SETTINGS_KEY) == orig_settings
    assert app.ingest.get_source("agent.cursor") is None
    assert app.db.all("SELECT seq, type, payload FROM events ORDER BY seq") == orig_events


def test_rolled_back_module_switch_leaves_no_visible_state_sides_effects_or_events(app, monkeypatch):
    app.modules.set("agent_ingest", False)
    assert app.modules.enabled("agent_ingest") is False
    assert app.modules.overrides().get("agent_ingest") is False  # 预热进程内缓存
    events, side_effects = [], []
    app.bus.observe(lambda ev: events.append(ev["event"]) if ev["event"] in ("modules.updated", "inspiration.updated") else None)
    monkeypatch.setattr(app.tasks, "sync_modules", lambda changed=None: side_effects.append(("sync", list(changed or []))))
    monkeypatch.setattr(app.modules, "_halt", lambda off: side_effects.append(("halt", list(off))) or {})
    monkeypatch.setattr(app.modules, "_notify_children", lambda changed: side_effects.append(("notify", list(changed))))
    with pytest.raises(RuntimeError, match="abort"):
        with app.db.write():
            app.modules.set("agent_ingest", True)
            assert app.modules.enabled("agent_ingest") is True  # 事务内自己看得到未提交写
            raise RuntimeError("abort")
    assert app.modules.enabled("agent_ingest") is False
    assert app.modules.overrides().get("agent_ingest") is False
    assert events == [] and side_effects == []


async def test_uncommitted_module_switch_is_invisible_and_commit_dispatches(app):
    app.modules.set("agent_ingest", False)
    assert app.modules.enabled("agent_ingest") is False
    assert app.modules.overrides().get("agent_ingest") is False  # 预热进程内缓存
    entered, release = threading.Event(), threading.Event()
    events, result = [], []
    app.bus.observe(lambda ev: events.append((ev["event"], app.db.in_write()))
                    if ev["event"] == "modules.updated" else None)

    def writer():
        try:
            with app.db.write():
                out = app.modules.set("agent_ingest", True)
                entered.set()
                assert release.wait(5)
            result.append(out)
        except BaseException as exc:  # noqa: BLE001
            result.append(exc)

    task = asyncio.create_task(asyncio.to_thread(writer))
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        # 未提交事务对其他线程不可见，也不能把未提交值写进共享缓存
        assert app.modules.enabled("agent_ingest") is False
        assert app.modules.overrides().get("agent_ingest") is False
        assert events == []
    finally:
        release.set()
        await task
    assert result and not isinstance(result[0], BaseException), result
    assert result[0]["changed"] and "agent_ingest" in result[0]["changed"]
    assert app.modules.enabled("agent_ingest") is True
    assert app.modules.overrides().get("agent_ingest") is not False
    for _ in range(5):
        if events:
            break
        await asyncio.sleep(0)
    assert events and all(name == "modules.updated" and not in_write for name, in_write in events)


async def test_tool_and_reset_transactions_dispatch_only_after_outer_commit(app):
    assert app.modules.tool_ok("file.write") is True
    events = []
    app.bus.observe(lambda ev: events.append((ev["event"], app.db.in_write()))
                    if ev["event"] == "modules.updated" else None)
    with pytest.raises(RuntimeError, match="abort"):
        with app.db.write():
            out = app.modules.set_tool("file.write", False)
            assert out["changed"] is True and app.modules.tool_ok("file.write") is False
            raise RuntimeError("abort")
    assert events == [] and app.modules.tool_ok("file.write") is True
    app.modules.set_tool("file.write", False)
    assert app.modules.tool_ok("file.write") is False
    events.clear()
    with app.db.write():
        res = app.modules.reset()
        assert res["tools_reset"] is True and events == []
    assert app.modules.tool_ok("file.write") is True
    for _ in range(5):
        if events:
            break
        await asyncio.sleep(0)
    assert events and all(name == "modules.updated" and not in_write for name, in_write in events)


def test_enable_delegates_module_transaction_without_private_field_reflection():
    from pathlib import Path
    import pam.agent_ingest as agent_ingest

    source = Path(agent_ingest.__file__).read_text(encoding="utf-8")
    body = source[source.index("    def enable("):source.index("    @staticmethod\n    def switched_on")]
    for field in ("_cache", "_choice_epoch_cache", "_tool_cache", "_edition_seen"):
        assert field not in body
    assert "setattr(" not in body


def test_policy_blocked_does_not_write_hooks_or_claim_kept(app, tmp_path, monkeypatch):
    from pam.agent_ingest import TOKEN_KEY
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    ai = app.agent_ingest
    ai._save({"local": True, "hooks": True, "agents": {}})
    app.db.kv_set(policy.POLICY_KEY, "{bad")
    out = ai.apply_hooks()
    assert not inject.installed("claude", home)
    assert not ai.hook_dir.exists() and app.db.kv_get(TOKEN_KEY) is None
    assert not any(row.get("kept") for row in out)
