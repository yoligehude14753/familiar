# 斜杠命令生命周期：快命令立即回 done；/compact 立即回 running 并在后台压，
# 同 client_command_id 的重发只挂到同一次任务上；完成后写持久 slash_note 提示并推 delta.message_done。
from __future__ import annotations

import asyncio
import json

from pam.entry.rpc import Rpc


def make_rpc(app):
    tasks: list[asyncio.Task] = []

    def background(coro):
        task = asyncio.ensure_future(coro)
        tasks.append(task)
        return task

    return Rpc(app, background=background), tasks


async def wait_until(pred, timeout: float = 5.0) -> None:
    end = asyncio.get_running_loop().time() + timeout
    while not pred():
        assert asyncio.get_running_loop().time() < end, "等待条件超时"
        await asyncio.sleep(0.01)


async def test_fast_slash_returns_done_and_is_idempotent(app):
    rpc, _ = make_rpc(app)
    ack = await rpc.call("chat.stream", {"text": "/status", "client_command_id": "cmd_status_0001"})
    assert ack["message_id"] is None and ack["session_id"] == "main"
    assert ack["command_id"] == "cmd_status_0001" and ack["status"] == "done"
    assert "上下文" in ack["text"]
    again = await rpc.call("chat.stream", {"text": "/status", "client_command_id": "cmd_status_0001"})
    assert again == ack
    fallback = await rpc.call("chat.stream", {"text": "/status", "client_message_id": "cm_status_fallback_01"})
    assert fallback["command_id"] == "cm_status_fallback_01" and fallback["status"] == "done"
    generated = await rpc.call("chat.stream", {"text": "/status"})
    assert isinstance(generated["command_id"], str) and generated["command_id"]
    assert not [row for row in app.db.all("SELECT role, content FROM messages WHERE session_id='main'") if row["role"] == "user"]


async def test_compact_ack_running_dedup_and_durable_note(app, monkeypatch):
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []

    async def slow_compact(sid, force=False, **kw):
        calls.append(sid)
        started.set()
        await release.wait()
        return {"compacted": 4}

    monkeypatch.setattr(app.agent, "maybe_compact", slow_compact)
    rpc, tasks = make_rpc(app)
    ack = await asyncio.wait_for(rpc.call("chat.stream", {"text": "/compact", "client_command_id": "cmd_compact_0001"}), 1)
    assert ack["message_id"] is None and ack["status"] == "running"
    assert ack["command_id"] == "cmd_compact_0001" and "整理" in ack["text"]
    await asyncio.wait_for(started.wait(), 2)
    retry = await rpc.call("chat.stream", {"text": "/compact", "client_command_id": "cmd_compact_0001"})
    assert retry["status"] == "running" and retry["command_id"] == "cmd_compact_0001"
    other = await rpc.call("chat.stream", {"text": "/compact", "client_command_id": "cmd_compact_0002"})
    assert other["status"] == "running" and other["session_id"] == "main"
    assert calls == ["main"]  # 同会话运行中的重复命令挂到同一次任务
    release.set()
    await wait_until(lambda: app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id='main' AND role='assistant'")["n"] >= 1)
    await asyncio.wait_for(asyncio.gather(*tasks), 3)
    rows = app.db.all("SELECT message_id, role, content, meta FROM messages WHERE session_id='main' ORDER BY created_at, rowid")
    notes = [r for r in rows if r["role"] == "assistant"]
    assert len(notes) == 1 and "4" in notes[0]["content"]
    assert json.loads(notes[0]["meta"]).get("slash_note") is True
    assert [r for r in rows if r["role"] == "user"] == []
    done_events = [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM events WHERE type='delta.message_done' ORDER BY seq")]
    note_event = next(p for p in done_events if p.get("slash_note"))
    assert note_event["command_id"] == "cmd_compact_0001" and note_event["text"] == notes[0]["content"]
    history = (await rpc.call("chat.history", {"limit": 20}))["messages"]
    assert [m["role"] for m in history] == ["assistant"] and "4" in history[0]["text"]
    done = await rpc.call("chat.stream", {"text": "/compact", "client_command_id": "cmd_compact_0001"})
    assert done["status"] == "done" and "4" in done["text"]
    alias_done = await rpc.call("chat.stream", {"text": "/compact", "client_command_id": "cmd_compact_0002"})
    assert alias_done["status"] == "done" and "4" in alias_done["text"]
    assert calls == ["main"]


async def test_compact_background_failure_posts_visible_note(app, monkeypatch):
    async def broken_compact(sid, force=False, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(app.agent, "maybe_compact", broken_compact)
    rpc, tasks = make_rpc(app)
    ack = await rpc.call("chat.stream", {"text": "/compact", "client_command_id": "cmd_compact_fail_1"})
    assert ack["status"] == "running"
    await asyncio.wait_for(asyncio.gather(*tasks), 3)
    rows = app.db.all("SELECT content, meta FROM messages WHERE session_id='main' AND role='assistant'")
    assert len(rows) == 1 and "没整理成" in rows[0]["content"]
    assert json.loads(rows[0]["meta"]).get("slash_note") is True
    retry = await rpc.call("chat.stream", {"text": "/compact", "client_command_id": "cmd_compact_fail_1"})
    assert retry["status"] == "failed" and "没整理成" in retry["text"]


async def test_compact_replay_after_completion_returns_note_message_id(app, monkeypatch):
    async def fast_compact(sid, force=False, **kw):
        return {"compacted": 3}

    monkeypatch.setattr(app.agent, "maybe_compact", fast_compact)
    rpc, tasks = make_rpc(app)
    ack = await rpc.call("chat.stream", {"text": "/compact", "client_command_id": "cmd_compact_replay_1"})
    assert ack["status"] == "running"
    await wait_until(lambda: app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id='main' AND role='assistant'")["n"] == 1)
    await asyncio.wait_for(asyncio.gather(*tasks), 3)
    row = app.db.one("SELECT message_id FROM messages WHERE session_id='main' AND role='assistant'")
    replay = await rpc.call("chat.stream", {"text": "/compact", "client_command_id": "cmd_compact_replay_1"})
    assert replay["status"] == "done" and "3" in replay["text"]
    assert replay["note_message_id"] == row["message_id"]


async def test_compact_without_client_command_id_omits_running_text(app, monkeypatch):
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_compact(sid, force=False, **kw):
        started.set()
        await release.wait()
        return {"compacted": 5}

    monkeypatch.setattr(app.agent, "maybe_compact", slow_compact)
    rpc, tasks = make_rpc(app)
    ack = await asyncio.wait_for(rpc.call("chat.stream", {"text": "/compact"}), 1)
    assert ack["message_id"] is None and ack["status"] == "running"
    assert ack.get("text") is None
    await asyncio.wait_for(started.wait(), 2)
    joined = await rpc.call("chat.stream", {"text": "/compact"})
    assert joined["status"] == "running"
    assert joined.get("text") is None
    release.set()
    await wait_until(lambda: app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id='main' AND role='assistant'")["n"] == 1)
    await asyncio.wait_for(asyncio.gather(*tasks), 3)
    done_events = [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM events WHERE type='delta.message_done' ORDER BY seq")]
    note_event = next(p for p in done_events if p.get("slash_note"))
    assert "5" in note_event["text"]
    rows = app.db.all("SELECT content, meta FROM messages WHERE session_id='main' AND role='assistant'")
    assert len(rows) == 1 and "5" in rows[0]["content"]
    assert json.loads(rows[0]["meta"]).get("slash_note") is True
