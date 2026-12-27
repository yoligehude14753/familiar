# W2-T5：跨设备 / 跨 Agent 编排与 edition.unrestricted 合并为单一「无限模式」开关；
# 两套 RPC 读写同一个持久开关、各发两个事件，付费防火墙严格保留。
from __future__ import annotations

from types import SimpleNamespace

import pytest

from pam.base import design
from pam.browser import edition as browser_edition
from pam.conf import client_config, edition
from pam.model import compute_kind as ck
from pam.model.llm import LLMClient
from pam.runtime import capabilities as cap

pytestmark = pytest.mark.real_edition


def test_policy_registered_and_packaged_default_off(app):
    unit = next(u for u in design.registry() if u["id"] == "orchestration.policy")
    assert unit["kind"] == "policy" and unit["path"] == "policies/orchestration.toml"
    assert unit["used_by"] == ["conf/edition.py", "conf/client_config.py", "runtime/capabilities.py", "tools/subagent/subagents.py"]
    assert edition.ORCHESTRATION_DOMAIN == "orchestration"
    assert edition.ORCHESTRATION_KEY == "unlimited"
    assert edition.ORCHESTRATION_UPDATED == "orchestration.updated"
    assert edition.orchestration_unlimited() is edition.unrestricted() is False
    assert edition.orchestration_state() == {"unlimited": False, "overridden": False}
    assert client_config.snapshot()["values"]["orchestration"] == {"unlimited": False}
    assert client_config.snapshot()["values"]["edition"] == {"unrestricted": False}


async def test_toggle_routes_validate_owner_gate_and_emit_both_events(app, monkeypatch):
    from pam.base.rpc_base import RpcError
    from pam.identity import trust

    routes = {route.name: route for route in edition.routes(app)}
    assert routes["orchestration.get"].owner == "U02-config-switch" and routes["orchestration.get"].kind == "read"
    assert routes["orchestration.set"].owner == "U02-config-switch" and routes["orchestration.set"].kind == "write"
    assert await routes["orchestration.get"].fn({}, None) == {"unlimited": False, "overridden": False}

    for bad in ({}, {"unlimited": "true"}, {"unlimited": 1}, {"unlimited": None}):
        with pytest.raises(RpcError) as exc:
            await routes["orchestration.set"].fn(bad, None)
        assert exc.value.code == "bad_request"

    seen_gate: list[tuple] = []

    def require(who, capability, **kw):
        seen_gate.append((who, capability, kw))
        if capability != "owner_device":
            raise AssertionError("orchestration.set 必须要求 owner_device")

    monkeypatch.setattr(trust, "require", require)
    events = []
    app.bus.observe(
        lambda ev: events.append(ev)
        if ev["event"] in (edition.EDITION_UPDATED, edition.ORCHESTRATION_UPDATED) else None
    )
    result = await routes["orchestration.set"].fn({"unlimited": True}, None)
    assert result == {"unlimited": True, "overridden": True}
    assert seen_gate and seen_gate[-1][1] == "owner_device"
    assert [ev["event"] for ev in events] == [edition.EDITION_UPDATED, edition.ORCHESTRATION_UPDATED]
    assert events[0]["payload"] == {"unrestricted": True, "overridden": True}
    assert events[1]["payload"] == {"unlimited": True, "overridden": True}
    assert client_config.snapshot()["values"]["edition"] == {"unrestricted": True}
    assert client_config.snapshot()["values"]["orchestration"] == {"unlimited": True}
    assert edition.unrestricted() is True  # 开编排同时打开同一个「无限模式」开关
    assert browser_edition.human_verification_only() is False
    assert app.modules.enabled("phone_sms") is True
    assert cap.supervisor_snapshot(app, session_id="main")["orchestration_unlimited"] is True

    off = await routes["orchestration.set"].fn({"unlimited": False}, None)
    assert off == {"unlimited": False, "overridden": True}
    assert [ev["event"] for ev in events[-2:]] == [edition.EDITION_UPDATED, edition.ORCHESTRATION_UPDATED]
    assert events[-2]["payload"] == {"unrestricted": False, "overridden": True}
    assert events[-1]["payload"] == {"unlimited": False, "overridden": True}
    assert edition.unrestricted() is False and app.modules.enabled("phone_sms") is False
    assert cap.supervisor_snapshot(app, session_id="main")["orchestration_unlimited"] is False


async def test_edition_set_toggles_orchestration_and_emits_both_events(app, monkeypatch):
    from pam.identity import trust

    monkeypatch.setattr(trust, "require", lambda *args, **kwargs: None)
    routes = {route.name: route.fn for route in edition.routes(app)}
    events = []
    app.bus.observe(
        lambda ev: events.append(ev)
        if ev["event"] in (edition.EDITION_UPDATED, edition.ORCHESTRATION_UPDATED) else None
    )
    on = await routes["edition.set"]({"unrestricted": True}, None)
    assert on == {"unrestricted": True, "overridden": True}
    assert [ev["event"] for ev in events] == [edition.EDITION_UPDATED, edition.ORCHESTRATION_UPDATED]
    assert events[0]["payload"] == {"unrestricted": True, "overridden": True}
    assert events[1]["payload"] == {"unlimited": True, "overridden": True}
    assert edition.orchestration_unlimited() is True
    assert client_config.snapshot()["values"]["orchestration"] == {"unlimited": True}
    assert cap.supervisor_snapshot(app, session_id="main")["orchestration_unlimited"] is True

    off = await routes["edition.set"]({"unrestricted": False}, None)
    assert off == {"unrestricted": False, "overridden": True}
    assert [ev["event"] for ev in events[-2:]] == [edition.EDITION_UPDATED, edition.ORCHESTRATION_UPDATED]
    assert events[-2]["payload"]["unrestricted"] is False and events[-1]["payload"]["unlimited"] is False
    assert edition.orchestration_unlimited() is False
    assert client_config.snapshot()["values"]["orchestration"] == {"unlimited": False}


def test_edition_and_orchestration_share_one_persisted_switch(app):
    edition.set_unrestricted(True)
    assert edition.orchestration_unlimited() is True
    assert edition.orchestration_state() == {"unlimited": True, "overridden": True}
    edition.set_orchestration_unlimited(False)
    assert edition.unrestricted() is False
    assert edition.state() == {"unrestricted": False, "overridden": True}
    assert edition.orchestration_state() == {"unlimited": False, "overridden": True}
    snap = client_config.snapshot()["values"]
    assert snap["edition"] == {"unrestricted": False} and snap["orchestration"] == {"unlimited": False}


def test_paid_firewall_stays_enforced_when_unified_switch_is_on(app):
    edition.set_unrestricted(True)
    assert edition.orchestration_unlimited() is True
    paid = SimpleNamespace(base_url="https://api.example.com/v1", user=True, sign=None, token_file=None)
    local = SimpleNamespace(base_url="http://127.0.0.1:11434/v1", user=True, sign=None, engine="ollama")
    assert ck.is_unlimited_eligible(paid) is False
    assert ck.is_unlimited_eligible(local) is True
    paid_self = SimpleNamespace(
        cfg=SimpleNamespace(providers_for=lambda _mdl: [paid]),
        sources=SimpleNamespace(source_info=lambda _mdl: {}),
    )
    local_self = SimpleNamespace(
        cfg=SimpleNamespace(providers_for=lambda _mdl: [local]),
        sources=SimpleNamespace(source_info=lambda _mdl: {}),
    )
    assert LLMClient._model_unlimited_eligible(paid_self, "paid-model", {}) is False
    assert LLMClient._model_unlimited_eligible(local_self, "local-model", {}) is True


def test_orchestration_toggle_gates_automatic_worker_selection_but_not_explicit_device(app, monkeypatch):
    from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
    from pam.project import rpc as project_rpc

    app.nodes.register("mac-worker", "Mac Worker", "macos", [{"name": "exec.run"}])
    app.nodes.attach("mac-worker", lambda *_a, **_k: None)
    app.agent_workers.register_node(
        "mac-worker", ["agent.computer.dsh", "agent.computer.dsh.project:p1"], max_concurrency=2
    )
    monkeypatch.setattr(project_rpc, "project_worker_node_ids", lambda _app, _pid: ["mac-worker"])
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    ctx.turn["project_id"] = "p1"

    monkeypatch.setattr(edition, "orchestration_unlimited", lambda: False)
    assert app.subagents._worker_target(ctx, None) == (None, None)  # 默认关：不自动跨设备选
    assert app.subagents._worker_target(ctx, "mac-worker") == ("mac-worker", None)  # 显式指定设备保留

    monkeypatch.setattr(edition, "orchestration_unlimited", lambda: True)
    assert app.subagents._worker_target(ctx, None) == ("mac-worker", None)  # 打开后才自动选
    assert app.subagents._worker_target(ctx, "mac-worker") == ("mac-worker", None)
