from __future__ import annotations

import pytest


def add_chat(app, origin_kind=None):
    context = {"origin_kind": origin_kind} if origin_kind else None
    session_id = app.session_store.new_session("side", context=context)
    user_message = app.session_store.add_message(session_id, "user", "Cerulean orchids grow in window planters.")
    assistant_message = app.session_store.add_message(session_id, "assistant", "Cerulean orchids prefer indirect light.")
    return {user_message, assistant_message}, user_message


@pytest.fixture
def chat_messages(app):
    ordinary_ids, ordinary_user = add_chat(app)
    tagged_ids = set()
    tagged_users = []
    for origin_kind in ("test", "probe", "dev"):
        message_ids, user_message = add_chat(app, origin_kind)
        tagged_ids.update(message_ids)
        tagged_users.append(user_message)
    return ordinary_ids, ordinary_user, tagged_ids, tagged_users


def test_tagged_chat_is_excluded_from_memory_retrieval(app, chat_messages):
    ordinary_ids, ordinary_user, tagged_ids, _ = chat_messages
    results = app.memory.search_chat(["cerulean orchids"], top_k=20)
    assert {result["ref"] for result in results} == {f"chat:{message_id}" for message_id in ordinary_ids}
    assert "Cerulean orchids" in app.memory.get(f"chat:{ordinary_user}")
    assert all(app.memory.get(f"chat:{message_id}") is None for message_id in tagged_ids)


def test_tagged_chat_is_excluded_from_background_windows(app, chat_messages):
    ordinary_ids, _, tagged_ids, _ = chat_messages
    memory_rows, _, _ = app.memory.window()
    relationship_rows, _ = app.relationships.window()
    for rows in (memory_rows, relationship_rows):
        message_ids = {row["message_id"] for row in rows}
        assert ordinary_ids <= message_ids
        assert tagged_ids.isdisjoint(message_ids)


async def test_explicit_memory_notes_from_tagged_chat_are_skipped(app, chat_messages):
    _, ordinary_user, _, tagged_users = chat_messages
    note = "Cerulean orchids grow in window planters."
    for message_id in tagged_users:
        result = await app.memory.note(note, explicit=True, quote=note, source_message_id=message_id)
        assert result["status"] == "skipped"
    assert app.db.one("SELECT COUNT(*) AS count FROM memory_claims")["count"] == 0

    result = await app.memory.note(note, explicit=True, quote=note, source_message_id=ordinary_user)
    assert result["status"] == "accepted"
    assert app.db.one("SELECT COUNT(*) AS count FROM memory_claims")["count"] == 1
