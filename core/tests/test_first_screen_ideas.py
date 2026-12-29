# 首屏推荐：新用户完成首次引导后只显示三条固定入口，首屏年报走确定触发。
from __future__ import annotations

import asyncio
import json

import pytest

from pam.base.rpc_base import RpcError

from pam.base import clock
from pam.chat import first_screen as fs_mod, intro
from pam.entry.rpc import Rpc
from pam.onboarding import state as onboarding


def rpc(app) -> Rpc:
    return Rpc(app, background=asyncio.ensure_future)


def texts(out: dict) -> list[str]:
    return [s["text"] for s in out["starters"]]


async def test_new_user_gets_the_three_fixed_prompts_once(app):
    onboarding.complete(app)
    out = await rpc(app).call("home.first_screen", {})
    assert texts(out) == [
        f"帮我生成 {clock.now_local().year} AI 年报",
        "我这几天忙了啥，帮我梳理一下",
        "mili，你记得我什么？",
    ]
    assert [s["kind"] for s in out["starters"]] == ["annual_report", "pick", "pick"]
    assert [s["by"] for s in out["starters"]] == ["trigger", "pick", "pick"]
    assert all(s["prompt"] == s["text"] and not s["refs"] for s in out["starters"])
    assert len({s["id"] for s in out["starters"]}) == 3

    intro.save_picks(app, intro.check_picks({"traits": ["student"], "tasks": ["remind"], "self": "做播客"}))
    assert texts(await rpc(app).call("home.first_screen", {})) == texts(out)


async def test_first_screen_respects_custom_name(app):
    onboarding.complete(app)
    await rpc(app).call("naming.set", {"assistant_name": "麦芽"})
    assert texts(await rpc(app).call("home.first_screen", {}))[-1] == "麦芽，你记得我什么？"


async def test_clearing_chat_does_not_restore_the_first_screen_prompts(app):
    onboarding.complete(app)
    first = await rpc(app).call("home.first_screen", {})
    assert len(first["starters"]) == 3

    with app.db.write() as c:
        onboarding.first_screen_consume_tx(c)
    await rpc(app).call("chat.clear", {})
    assert (await rpc(app).call("home.first_screen", {}))["starters"] == []


async def test_hidden_main_chat_input_does_not_consume_the_first_screen(app):
    onboarding.complete(app)
    app.agent.queue.intake("main", "internal background note", {"hidden": True})
    assert onboarding.first_screen_pending(app)
    assert len((await rpc(app).call("home.first_screen", {}))["starters"]) == 3


async def test_only_first_annual_starter_intake_keeps_the_dedicated_trigger(app):
    onboarding.complete(app)
    queue = app.agent.queue
    first, _, _ = queue.intake("main", "Generate report", {}, message_id="annual-trigger-first",
                               run={"annual_report_trigger": True})
    with pytest.raises(RpcError, match="已失效"):
        queue.intake("main", "Generate report", {}, message_id="annual-trigger-second",
                     run={"annual_report_trigger": True})
    one = json.loads(app.db.one("SELECT run FROM hybrid_inputs WHERE message_id=?", (first,))["run"])
    assert one["annual_report_trigger"] is True
    assert not queue.has_input("annual-trigger-second")


async def test_queued_report_cannot_be_steered_until_user_changes_request(app, monkeypatch):
    onboarding.complete(app)
    item = app.first_screen.ideas()[0]
    client = rpc(app)
    from conftest import hold_turn
    holder = hold_turn(app.agent, "main", None, visible=True, run={"origin": "chat", "turn_id": "current-turn"})
    try:
        ack = await client.call("chat.stream", {"text": item["prompt"], "first_screen_id": item["id"], "mode": "steer"})
        assert ack["delivery"] == "queue"
        mid = ack["message_id"]
        await client.call("chat.queue.edit", {"message_id": mid, "text": item["prompt"]})
        refused = await client.call("chat.queue.steer_now", {"message_id": mid})
        assert refused["delivery"] == "queue" and refused["steer"] == {"state": "rejected"}
        assert app.agent.queue.claim_steers("main") == []
        assert json.loads(app.agent.queue.queued_row(mid)["run"])["annual_report_trigger"]

        await client.call("chat.queue.edit", {"message_id": mid, "text": "帮我看看日程"})
        accepted = await client.call("chat.queue.steer_now", {"message_id": mid})
        assert accepted["delivery"] == "queue" and accepted["queued"] is True and accepted["preempted"] == holder.turn_id
        row = json.loads(app.agent.queue.queued_row(mid)["run"])
        assert not {"annual_report_trigger", "annual_report_trigger_year"}.intersection(row)
        assert not onboarding.first_screen_pending(app)
    finally:
        app.agent.turns.finish(holder, "cancelled")


def test_adding_an_attachment_cancels_first_screen_report_trigger(app, monkeypatch):
    onboarding.complete(app)
    queue = app.agent.queue
    monkeypatch.setattr(queue, "open", lambda sid: None)
    text = app.first_screen.ideas()[0]["prompt"]
    mid, _, _ = queue.intake("main", text, {}, run={"annual_report_trigger": True}, queued=True)
    queue.queue_edit(mid, text, {"attachments": [{"file_id": "test-note", "name": "notes.txt", "mime": "text/plain", "size": 12}]})
    assert "annual_report_trigger" not in json.loads(queue.queued_row(mid)["run"])


async def test_stale_report_button_never_becomes_a_model_request(app):
    onboarding.complete(app)
    item = app.first_screen.ideas()[0]
    app.agent.queue.intake("main", "hello", {})
    with pytest.raises(RpcError, match="已失效"):
        await rpc(app).call("chat.stream", {"text": item["prompt"], "first_screen_id": item["id"]})
    assert not app.db.one("SELECT 1 FROM messages WHERE content=?", (item["prompt"],))


async def test_legacy_user_is_suppressed_before_chat_is_cleared(app):
    sid = app.session_store.main_session_id()
    app.session_store.add_message(sid, "assistant", "已有聊天")
    onboarding.suppress_prior_users_first_screen(app)
    await rpc(app).call("chat.clear", {})
    assert (await rpc(app).call("home.first_screen", {}))["starters"] == []


async def test_english_prompts_keep_the_same_order_and_special_trigger(app):
    app.cfg.language = "en"
    onboarding.complete(app)
    out = await rpc(app).call("home.first_screen", {})
    assert texts(out) == [
        f"Generate my {clock.now_local().year} AI year in review",
        "What have I been busy with these past few days? Help me sort it out.",
        "mili, what do you remember about me?",
    ]
    assert out["starters"][0]["by"] == "trigger"


async def test_annual_trigger_requires_the_current_main_chat_entry(app):
    onboarding.complete(app)
    item = app.first_screen.ideas()[0]
    assert app.first_screen.direct_action_starter_owner(item["id"]) == "annual_report"
    assert app.first_screen.resolve_direct_action("main", item["id"], item["prompt"])["action"] == "generate"
    assert app.first_screen.resolve_direct_action("side-1", item["id"], item["prompt"]) is None
    assert app.first_screen.resolve_direct_action("main", item["id"], "other text") is None
    assert app.first_screen.resolve_direct_action("main", "old-starter", item["prompt"]) is None


def test_old_policy_tables_are_no_longer_used_for_starters():
    for key in ("picks", "picks_en", "meals"):
        assert fs_mod.pol(key, None) is None
    for key in ("generic", "generic_en", "ideas", "ideas_en", "ideas_max", "ideas_min"):
        assert fs_mod.pol(key, None) is None


@pytest.fixture(autouse=True)
def _single_slot_dynamic_limit(monkeypatch):
    """这些用例覆盖单槽下的排队 / 顺序语义：把动态并发上限固定为 1（多槽并发由 test_v0642_d1_main_concurrency 覆盖）。"""
    from pam.model import concurrency
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 1)
