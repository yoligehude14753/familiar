import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from pam.chat import sidechat
from pam.chat.sessions import delete_message, list_rows
from pam.datalife import cascade
from pam.hybrid import DesktopHybrid


@pytest.mark.parametrize("origin_kind", sidechat.ORIGIN_KINDS)
async def test_tagged_fork_remains_isolated_until_purged(app, fake_llm, origin_kind):
    parent_id = app.session_store.new_session("side", context={"origin_kind": origin_kind})
    anchor_id = app.session_store.add_message(parent_id, "user", "Cerulean orchids need indirect light.")
    child_id = sidechat.fork(app, parent_id, anchor_id)["session_id"]
    child = app.session_store.session(child_id)
    assert child["parent_id"] == parent_id
    assert child["context"]["origin_kind"] == origin_kind
    copied = app.session_store.history(child_id)
    assert [row["content"] for row in copied] == ["Cerulean orchids need indirect light."]
    assert child_id not in {row["session_id"] for row in list_rows(app)}

    own_id = app.session_store.add_message(child_id, "assistant", "Cerulean orchids tolerate small pots.")
    latest_id = app.session_store.add_message(child_id, "user", "What size pot works best?")
    ordinary_id = app.session_store.new_session("side")
    ordinary_message = app.session_store.add_message(ordinary_id, "user", "Cerulean orchids attract bees.")
    assert {item["ref"] for item in app.memory.search_chat(["cerulean orchids"], top_k=20)} == {f"chat:{ordinary_message}"}

    structured_summary = {
        "goal": ["Keep the orchids in indirect light and use small pots."],
        "constraints_preferences": [],
        "progress": {"done": [], "in_progress": [], "blocked": []},
        "key_decisions": [],
        "next_steps": [],
        "critical_context": [],
    }
    fake_llm.push(json.dumps(structured_summary, ensure_ascii=False))
    result = await app.agent.maybe_compact(child_id, force=True)
    assert (result["flushed"], result["compacted"]) == (0, 2)
    assert [call["role"] for call in fake_llm.calls] == ["compaction"]
    record = app.db.one("SELECT * FROM compactions WHERE compaction_id=?", (result["compaction_id"],))
    assert record["session_id"] == child_id and record["last_message_id"] == own_id
    assert {row["message_id"] for row in app.session_store.history(child_id)} == {latest_id, record["summary_message_id"]}
    summary_row = app.db.one("SELECT content FROM messages WHERE message_id=?", (record["summary_message_id"],))
    assert "Keep the orchids in indirect light and use small pots." in summary_row["content"]

    assert {row["session_id"] for row in sidechat.purge_tagged(app)} == {parent_id, child_id}
    assert app.db.one("SELECT 1 FROM compactions WHERE compaction_id=?", (record["compaction_id"],))
    sidechat.purge_tagged(app, apply=True)
    for table in ("sessions", "messages", "compactions"):
        assert not app.db.all(f"SELECT 1 FROM {table} WHERE session_id IN (?, ?)", (parent_id, child_id))
    assert app.db.one("SELECT 1 FROM messages WHERE message_id=?", (ordinary_message,))


async def test_hybrid_flush_checks_origin_before_forwarding_and_on_receipt(app, monkeypatch):
    session_id = app.session_store.new_session("side", context={"origin_kind": "probe"})
    ordinary_id = app.session_store.new_session("side")
    monkeypatch.setattr(DesktopHybrid, "enabled", True)
    monkeypatch.setattr(DesktopHybrid, "local", True)
    monkeypatch.setattr(app.cfg, "core_role", "hybrid")
    request = AsyncMock(return_value={"flushed": 1})
    monkeypatch.setattr(app.hybrid.link, "request", request)
    assert await app.hybrid.flush_memory("Synthetic transcript", session_id) == 0
    request.assert_not_awaited()
    assert await app.hybrid.flush_memory("Ordinary transcript", ordinary_id) == 1
    request.assert_awaited_once()

    monkeypatch.setattr(DesktopHybrid, "local", False)
    monkeypatch.setattr("pam.hybrid.trust.allows", lambda *args: True)
    flush = AsyncMock(return_value=1)
    monkeypatch.setattr(app.memory, "flush", flush)
    peer = SimpleNamespace(who={"node_id": "synthetic-peer"})
    assert await app.hybrid.rpc("memory.flush", {"session_id": session_id, "transcript": "Synthetic"}, peer) == {"flushed": 0}
    flush.assert_not_awaited()
    assert await app.hybrid.rpc("memory.flush", {"session_id": ordinary_id, "transcript": "Ordinary"}, peer) == {"flushed": 1}
    flush.assert_awaited_once_with("Ordinary")


def test_deleting_tagged_messages_does_not_select_relationship_rows(app, monkeypatch):
    session_id = app.session_store.new_session("side", context={"origin_kind": "dev"})
    tagged_message = app.session_store.add_message(session_id, "user", "Morgan grows orchids.")
    ordinary_id = app.session_store.new_session("side")
    ordinary_message = app.session_store.add_message(ordinary_id, "user", "Morgan grows orchids.")
    select_people = Mock(return_value=[])
    monkeypatch.setattr(cascade, "_people_lines", select_people)

    delete_message(app, tagged_message)
    app.session_store.add_message(session_id, "user", "Morgan grows orchids.")
    sidechat.purge_tagged(app, apply=True)
    select_people.assert_not_called()

    delete_message(app, ordinary_message)
    select_people.assert_called_once()
