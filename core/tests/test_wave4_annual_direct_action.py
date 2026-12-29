# W4-T1 通用直接动作 / 交办查看 / 通用交付键契约测试（不写死年报专用分支）。
from __future__ import annotations

import asyncio
import json

import pytest

from pam.annual_report import plugin as annual_plugin
from pam.chat import first_screen, user_input
from pam.entry.rpc import Rpc
from pam.jobs import delegated
from pam.onboarding import state as onboarding
from pam.tools import annual_report as annual_tools
from pam.tools import reply
from pam.tools.annual_report import annual_report_tool


def rpc(app) -> Rpc:
    return Rpc(app, background=asyncio.ensure_future)


class DemoProvider:
    main_only = True
    run_keys = ("demo_trigger",)

    def recommendations(self, app, fs):
        return [{"owner": "demo_owner", "action": "launch", "args": {"n": 3}, "text_zh": "演示入口",
                 "text_en": "Demo starter", "projection": {"kind": "demo", "by": "trigger", "id_prefix": "fs_action_demo_owner_"},
                 "independent_turn": True}]

    def validate(self, app, session_id, action, args, prompt):
        return session_id == "main" and action == "launch" and args.get("n") == 3 and prompt == "演示入口"

    def owns_starter_id(self, starter_id):
        return isinstance(starter_id, str) and starter_id.startswith("fs_action_demo_owner_")

    def parse_projected_run(self, run, meta=None):
        if isinstance(run, dict) and run.get("demo_trigger") is True:
            return {"owner": "demo_owner", "action": "launch", "args": {"n": 3}}
        return None


@pytest.fixture
def demo_provider(app):
    first_screen.reset_direct_actions()
    first_screen.register_direct_action("demo_owner", DemoProvider())
    try:
        yield
    finally:
        first_screen.reset_direct_actions()
        annual_plugin.register(None, None)


async def test_generic_provider_recommendations_validate_and_generic_ids(app, demo_provider):
    onboarding.complete(app)
    items = app.first_screen.ideas()
    assert items[0]["text"] == "演示入口" and items[0]["kind"] == "demo" and items[0]["by"] == "trigger"
    assert items[0]["id"].startswith("fs_action_demo_owner_")
    action = app.first_screen.resolve_direct_action("main", items[0]["id"], "演示入口")
    assert action == {"owner": "demo_owner", "action": "launch", "args": {"n": 3}, "independent_turn": True,
                      "main_only": True, "block_attachments": True, "block_side": True}
    assert app.first_screen.resolve_direct_action("side-1", items[0]["id"], "演示入口") is None
    assert app.first_screen.resolve_direct_action("main", items[0]["id"], "改了文案") is None


async def test_direct_action_run_metadata_and_edit_strips_it(app, monkeypatch):
    onboarding.complete(app)
    item = app.first_screen.ideas()[0]
    client = rpc(app)
    from conftest import hold_turn
    from pam.model import concurrency
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 1)
    holder = hold_turn(app.agent, "main", visible=True, run={"origin": "chat", "turn_id": "current-turn"})
    try:
        assert app.agent.turns.active_count("main") == app.agent.turns.limit("main") == 1
        ack = await client.call("chat.stream", {"text": item["prompt"], "first_screen_id": item["id"], "mode": "steer"})
        assert ack["delivery"] == "queue"
        mid = ack["message_id"]
        row = app.agent.queue.queued_row(mid)
        run = json.loads(row["run"])
        assert run["direct_action"]["owner"] == "annual_report" and run["direct_action"]["action"] == "generate"
        assert run["annual_report_trigger"] is True and isinstance(run["annual_report_trigger_year"], int)
        meta = json.loads(row["meta"])
        assert meta["direct_action"]["owner"] == "annual_report"
        assert user_input.own_turn(meta) is True
        refused = await client.call("chat.queue.steer_now", {"message_id": mid})
        assert refused["delivery"] == "queue" and refused["steer"] == {"state": "rejected"}

        await client.call("chat.queue.edit", {"message_id": mid, "text": "帮我看看日程"})
        edited_run = json.loads(app.agent.queue.queued_row(mid)["run"])
        edited_meta = json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))["meta"])
        assert "direct_action" not in edited_run and "annual_report_trigger" not in edited_run
        assert "annual_report_trigger_year" not in edited_run
        assert "direct_action" not in edited_meta
        accepted = await client.call("chat.queue.steer_now", {"message_id": mid})
        assert accepted["delivery"] == "queue" and accepted["queued"] is True
        assert accepted["admission"] == "preempt" and accepted["preempted"] == holder.turn_id
        assert accepted["steer"] == {"state": "queued", "target": {"kind": "turn", "id": holder.turn_id}}
    finally:
        app.agent.turns.finish(holder, "cancelled")


def test_legacy_projected_run_resolves_and_strips_generically():
    annual_plugin.register(None, None)
    legacy = {"annual_report_trigger": True, "annual_report_trigger_year": 2026}
    action = first_screen.direct_action_of(legacy)
    assert action["owner"] == "annual_report" and action["action"] == "generate" and action["args"] == {"year": 2026}
    assert first_screen.direct_action_of({"annual_report_trigger": True})["args"]["year"] >= 2000
    stripped = first_screen.strip_direct_action({"direct_action": action, **legacy, "other": 1})
    assert stripped == {"other": 1}
    assert first_screen.projected_queue_fields(legacy) == {"annual_report_trigger": True}


def test_run_fields_for_projects_legacy_run_keys(app):
    action = first_screen.direct_action_of({"annual_report_trigger": True, "annual_report_trigger_year": 2026})
    fields = first_screen.run_fields_for(action, app)
    assert fields["direct_action"]["owner"] == "annual_report"
    assert fields["annual_report_trigger"] is True and fields["annual_report_trigger_year"] == 2026


async def test_delegated_view_and_kinds_are_registry_driven(app):
    class Src:
        def items(self, app, sid):
            return []

        def view(self, app, key):
            return {"kind": "demo_kind", "status": "done", "output": f"view:{key}"} if key == "k1" else None

    delegated.register_source("demo_kind", Src())
    assert "demo_kind" in delegated.registered_kinds()
    assert delegated.supports_view("demo_kind")
    assert delegated.view(app, "demo_kind", "k1") == {"kind": "demo_kind", "status": "done", "output": "view:k1"}
    got = await rpc(app).call("chat.delegated.view", {"kind": "demo_kind", "key": "k1"}, None)
    assert got == {"kind": "demo_kind", "status": "done", "output": "view:k1"}
    with pytest.raises(Exception):
        await rpc(app).call("chat.delegated.view", {"kind": "demo_kind", "key": "missing"}, None)
    delegated.register_view("demo_view", lambda _app, key: {"kind": "demo_view", "status": "ok", "output": key})
    assert delegated.supports_view("demo_view")
    assert delegated.view(app, "demo_view", "x")["output"] == "x"


def test_canonical_deliverable_key_and_annual_tool_metadata():
    assert reply.DELIVERABLE_DELIVERED == "deliverable_delivered"
    assert annual_tools.DELIVERABLE_DELIVERED == reply.DELIVERABLE_DELIVERED
    tool = annual_report_tool()
    assert {n for n, a in tool.actions.items() if a.read_only} == {"usage", "latest"}
    assert {n for n, a in tool.actions.items() if a.side_effect} == {"generate", "reangle", "restyle"}
    assert annual_tools.attach_card is not None
