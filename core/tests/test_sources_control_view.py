# sources.list / set / register 的 control_only 视图与完整体对账：不碰历史统计、模块/策略边界、
# 设备开关不改变水位语义、旧客户端默认返回不变。
from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from pam.agent_ingest import policy, routes as agent_routes
from pam.agent_ingest.sources import AGENTS
from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc
from pam.ingest import rpc as ingest_rpc


class Conn:
    def __init__(self, node: str = "mac1"):
        self.who = {"platform": "macos", "node_id": node}
        self.node_ids = {node}
        self.platform = "macos"


def client(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def handlers(app) -> dict:
    return {r.name: r.fn for r in ingest_rpc.routes(app, None) + agent_routes(app)}


def control_view(page: dict) -> dict:
    assert set(page) == {"sources", "media_text"}
    assert set(page["media_text"]) == {"on", "max_seconds", "frames", "backfill"}
    return {row["source"]: row for row in page["sources"]}


def test_control_view_matches_full_fields_and_device_cursor_semantics(app):
    async def check():
        r = client(app)
        c = Conn()
        await r.call("sources.register", {"source": "mac.safari_history", "platform": "macos", "origin_kind": "browser",
                                          "permission": "granted", "state": "idle"}, c)
        big = {"baseline": json.dumps({f"id{i}": "h" * 40 for i in range(600)}), "published": "1"}
        out = await r.call("sources.publish", {"source": "mac.safari_history", "device_id": "mac1",
                                               "items": [{"kind": "browser.visit", "text": "a"}], "cursor": big}, c)
        assert out["added"] == 1 and out["cursor"] == big
        app.ingest.register_source("agent.codex", platform="core", origin_kind="agent_runtime")
        app.ingest.put_observations("agent.codex", [{"kind": "agent.transcript", "text": "会话"}], cursor={"offset": 1}, device_id="mac1")
        app.ingest.set_switches("agent.codex", sync_enabled=False)

        # 单独关掉一台设备：控制视图只列出关着的那台，且不改源水位。
        off = await r.call("sources.set", {"source": "mac.safari_history", "device_id": "mac2", "read_enabled": False, "control_only": True})
        assert set(off) == {"source"} and off["source"]["cursor"] == control_view(
            await r.call("sources.list", {"control_only": True}))["mac.safari_history"]["cursor"]
        with patch.object(app.ingest, "tally", wraps=app.ingest.tally) as tally:
            full = await r.call("sources.list", {"include_agent_ingest": True})
            assert [call.args[0] for call in tally.call_args_list] == [row["source"] for row in full["sources"]]
        control = await r.call("sources.list", {"control_only": True})
        assert control["media_text"] == {k: full["media_text"][k] for k in control["media_text"]}
        assert set(full) == {"sources", "images", "media_text", "agent_ingest"}
        assert full["agent_ingest"] is not None and set(full["agent_ingest"]) == {"agents"}
        assert [a["agent"] for a in full["agent_ingest"]["agents"]] == list(AGENTS)
        assert all(set(a) == {"agent", "enabled", "observation_count"} for a in full["agent_ingest"]["agents"])
        codex_summary = next(a for a in full["agent_ingest"]["agents"] if a["agent"] == "codex")
        full_by = {row["source"]: row for row in full["sources"]}
        assert codex_summary["observation_count"] == full_by["agent.codex"]["observations"] == 1
        assert codex_summary["enabled"] is full_by["agent.codex"]["read_enabled"] is True

        control_by = control_view(control)
        assert set(control_by) == set(full_by)
        for source, row in control_by.items():
            assert set(row) == {"source", "read_enabled", "sync_enabled", "cursor", "devices"}
            full_row = full_by[source]
            assert row["source"] == source
            assert row["read_enabled"] is full_row["read_enabled"]
            assert row["sync_enabled"] is full_row["sync_enabled"]
            assert row["cursor"] == full_row["cursor"]
            assert row["devices"] == [{"device_id": d["device_id"], "read_enabled": False}
                                      for d in full_row["devices"] if not d["read_enabled"]]
        assert control_by["mac.safari_history"]["cursor"]["baseline"].endswith(f"（共 {len(big['baseline'])} 字，已省略）")
        assert control_by["mac.safari_history"]["devices"] == [{"device_id": "mac2", "read_enabled": False}]
        assert control_by["agent.codex"]["devices"] == [] and control_by["agent.codex"]["sync_enabled"] is False

        # 禁用设备的游标语义：关着的那台上报回旧水位且不写入；另一台照旧；重新打开后恢复。
        cursor_before = control_by["mac.safari_history"]["cursor"]
        denied = await r.call("sources.publish", {"source": "mac.safari_history", "device_id": "mac2",
                                                   "items": [{"kind": "browser.visit", "text": "b"}], "cursor": {"published": "2"}},
                              Conn("mac2"))
        assert denied["added"] == 0 and denied["cursor"] == big
        assert control_view(await r.call("sources.list", {"control_only": True}))["mac.safari_history"]["cursor"] == cursor_before
        await r.call("sources.set", {"source": "mac.safari_history", "device_id": "mac2", "read_enabled": True, "control_only": True})
        allowed = await r.call("sources.publish", {"source": "mac.safari_history", "device_id": "mac2",
                                                    "items": [{"kind": "browser.visit", "text": "b"}], "cursor": {"published": "2"}},
                               Conn("mac2"))
        assert allowed["added"] == 1 and allowed["cursor"] == {"published": "2"}
        assert control_view(await r.call("sources.list", {"control_only": True}))["mac.safari_history"]["devices"] == []

    import asyncio

    asyncio.run(check())


def test_control_only_bypasses_stats_and_defaults_stay_compatible(app, monkeypatch):
    async def check():
        r = client(app)
        c = Conn()
        reg = await r.call("sources.register", {"source": "mac.mail", "platform": "macos", "origin_kind": "mail"}, c)
        assert reg["source"]["source"] == "mac.mail" and "observations" in reg["source"] and "devices" in reg["source"]
        await r.call("sources.publish", {"source": "mac.mail", "device_id": "mac1",
                                         "items": [{"kind": "mail.message", "text": "邮件"}], "cursor": {"rowid": 1}}, c)
        old_set = await r.call("sources.set", {"source": "mac.mail", "sync_enabled": False})
        assert old_set["source"]["observations"] == 1 and old_set["source"]["pending"] == 1
        old_list = await r.call("sources.list", {})
        assert set(old_list) == {"sources", "images", "media_text"}
        assert await r.call("sources.list", {"include_agent_ingest": False}) == old_list
        with monkeypatch.context() as patch:
            def no_agent_status(*args, **kwargs):
                pytest.fail("同包摘要不应额外请求工具状态或分类统计")

            patch.setattr(app.agent_ingest, "status", no_agent_status)
            patch.setattr(app.agent_ingest, "_status_counts", no_agent_status)
            enriched = await r.call("sources.list", {"include_agent_ingest": True})
            summary = enriched.pop("agent_ingest")
            assert enriched == old_list
            assert [a["agent"] for a in summary["agents"]] == list(AGENTS)
            assert all(a["observation_count"] == 0 for a in summary["agents"])
        old_enable = await r.call("agents.ingest.enable", {"agents": ["claude"], "hooks": False})
        assert {"local", "agents", "last_scan", "home", "enabled", "hooks", "applied"} <= set(old_enable)
        assert old_enable["enabled"] == ["claude"]
        assert all("observations" in a and "files" in a and "progress" in a for a in old_enable["agents"])
        old_agent_set = await r.call("agents.ingest.set", {"agents": {"cursor": False}})
        assert {"local", "agents", "last_scan", "home", "applied"} <= set(old_agent_set)
        assert next(a for a in old_agent_set["agents"] if a["agent"] == "cursor")["enabled"] is False

        async def no_stats(*args, **kwargs):
            pytest.fail("control_only 回执不应计算历史统计")

        def no_stats_sync(*args, **kwargs):
            pytest.fail("control_only 回执不应计算历史统计")

        with monkeypatch.context() as patch:
            patch.setattr(app.ingest, "tally", no_stats_sync)
            patch.setattr(app.agent_ingest, "status", no_stats_sync)
            patch.setattr(app.agent_ingest, "_status_counts", no_stats_sync)
            patch.setattr(app.agent_ingest, "list_progress", no_stats_sync)
            patch.setattr(ingest_rpc.images, "status", no_stats)
            patch.setattr(ingest_rpc.media_text, "status", no_stats_sync)

            before_read = app.db.one("SELECT COUNT(*) AS n FROM events")["n"]
            control_list = await r.call("sources.list", {"control_only": True})
            assert await r.call("sources.list", {"control_only": True, "include_agent_ingest": True}) == control_list
            assert app.db.one("SELECT COUNT(*) AS n FROM events")["n"] == before_read  # 控制读不落事件/不隐式写入
            control_by = control_view(control_list)
            assert control_by["mac.mail"]["cursor"] == {"rowid": 1}
            reg_brief = await r.call("sources.register", {"source": "mac.notes", "platform": "macos", "origin_kind": "app",
                                                          "control_only": True}, c)
            assert set(reg_brief) == {"source"}
            assert set(reg_brief["source"]) == {"source", "read_enabled", "sync_enabled", "cursor", "devices"}
            set_brief = await r.call("sources.set", {"source": "mac.mail", "read_enabled": False, "control_only": True})
            assert set(set_brief) == {"source"} and set(set_brief["source"]) == {"source", "read_enabled", "sync_enabled", "cursor", "devices"}
            assert set_brief["source"]["read_enabled"] is False
            assert control_view(await r.call("sources.list", {"control_only": True}))["mac.mail"] == set_brief["source"]

            enable_brief = await r.call("agents.ingest.enable", {"agents": ["cursor"], "control_only": True})
            assert set(enable_brief) == {"agents", "enabled", "hooks", "applied"}
            assert enable_brief["enabled"] == ["cursor"] and enable_brief["hooks"] is False
            assert all(set(a) == {"agent", "name", "enabled", "source_policy"} for a in enable_brief["agents"])
            cursor = next(a for a in enable_brief["agents"] if a["agent"] == "cursor")
            assert cursor["enabled"] is True and cursor["source_policy"]["status"] == "resolved"
            other = next(a for a in enable_brief["agents"] if a["agent"] == "claude")
            assert other["enabled"] is False
            set_agent_brief = await r.call("agents.ingest.set", {"agents": {"cursor": False}, "control_only": True})
            assert set(set_agent_brief) == {"agents", "applied"}
            assert next(a for a in set_agent_brief["agents"] if a["agent"] == "cursor")["enabled"] is False
            assert all(set(a) == {"agent", "name", "enabled", "source_policy"} for a in set_agent_brief["agents"])

    import asyncio

    asyncio.run(check())


def test_control_only_validation_and_policy_module_boundaries(app, monkeypatch):
    async def check():
        r = client(app)
        h = handlers(app)
        for method in ("sources.list", "sources.set", "sources.register"):
            with pytest.raises(RpcError) as e:
                await r.call(method, {"source": "mac.mail", "platform": "macos", "origin_kind": "mail",
                                      "read_enabled": True, "control_only": "true"}, Conn())
            assert e.value.code == "bad_request", method
        for value in (None, 1, "true"):
            with pytest.raises(RpcError) as e:
                await r.call("sources.list", {"include_agent_ingest": value})
            assert e.value.code == "bad_request"
        for method, params in (("sources.list", {"control_only": "yes"}), ("sources.list", {"include_agent_ingest": 1}),
                               ("sources.set", {"source": "mac.mail", "read_enabled": True, "control_only": 1}),
                               ("sources.register", {"source": "mac.mail", "platform": "macos", "origin_kind": "mail", "control_only": None})):
            with pytest.raises(RpcError) as e:
                await h[method](params, None)
            assert e.value.code == "bad_request", method
        with pytest.raises(RpcError) as e:
            await r.call("sources.set", {"source": "mac.nope", "read_enabled": True, "control_only": True})
        assert e.value.code == "not_found"
        with pytest.raises(RpcError) as e:
            await h["sources.set"]({"source": "mac.nope", "read_enabled": True, "control_only": True}, None)
        assert e.value.code == "not_found"
        with pytest.raises(RpcError) as e:
            await r.call("sources.set", {"source": "mac.nope", "device_id": "d1", "sync_enabled": False})
        assert e.value.code == "bad_request"

        await r.call("sources.register", {"source": "agent.codex", "platform": "core", "origin_kind": "agent_runtime"}, Conn())
        app.ingest.put_observations("agent.codex", [{"kind": "agent.transcript", "text": "秘密会话"}], device_id="mac1")
        full = await r.call("sources.list", {"include_agent_ingest": True})
        assert next(a for a in full["agent_ingest"]["agents"] if a["agent"] == "codex")["observation_count"] == 1

        # agent_ingest 模块关着：完整列表的摘要必须为 null，RPC 也被模块闸门挡住。
        app.modules.set("agent_ingest", False)
        page = await r.call("sources.list", {"include_agent_ingest": True})
        assert page["agent_ingest"] is None
        assert next(s for s in page["sources"] if s["source"] == "agent.codex")["observations"] == 1
        assert "observation_count" not in json.dumps(page)
        for method, params in (("agents.ingest.status", {}), ("agents.ingest.set", {"agents": {"codex": False}}),
                               ("agents.ingest.enable", {"agents": "all"})):
            with pytest.raises(RpcError) as e:
                await r.call(method, params)
            assert e.value.code == "module_disabled"
        app.modules.set("agent_ingest", True)
        assert (await r.call("sources.list", {"include_agent_ingest": True}))["agent_ingest"] is not None

        # 策略读不出来：保守排除，读接口不能修写策略，控制视图也不能放行。
        app.db.kv_set(policy.POLICY_KEY, "{bad")
        settings_before = app.db.kv_get(policy.SETTINGS_KEY)
        full = await r.call("sources.list", {"include_agent_ingest": True})
        codex = next(s for s in full["sources"] if s["source"] == "agent.codex")
        assert codex["read_enabled"] is False and codex["source_policy"]["status"] == "blocked"
        assert next(a for a in full["agent_ingest"]["agents"] if a["agent"] == "codex")["enabled"] is False
        control = control_view(await r.call("sources.list", {"control_only": True}))
        assert control["agent.codex"]["read_enabled"] is False
        assert app.db.kv_get(policy.POLICY_KEY) == "{bad" and app.db.kv_get(policy.SETTINGS_KEY) == settings_before

        # ingest 模块关着：所有 sources.*（含 control_only）回 module_disabled。
        app.modules.set("ingest", False)
        for method, params in (("sources.list", {}), ("sources.list", {"control_only": True}),
                               ("sources.set", {"source": "agent.codex", "read_enabled": True, "control_only": True}),
                               ("sources.register", {"source": "mac.mail", "platform": "macos", "origin_kind": "mail", "control_only": True})):
            with pytest.raises(RpcError) as e:
                await r.call(method, params)
            assert e.value.code == "module_disabled", method

    import asyncio

    asyncio.run(check())
