"""隔离 owner 的字节游标、删除围栏和真实公共网关协商。
运行：cd core && uv run pytest tests/test_stream_v2.py
依赖本地测试 App 和 WebSocket 测试客户端。"""
import pytest

from pam.store.stream_v2 import MessageStream
from pam.store.events import DELTA_MESSAGE_DONE, DELTA_MESSAGE_START, DELTA_REASONING, DELTA_TEXT_APPEND
from test_conn_protocol import hello
from test_gateway import client, connect, login  # noqa: F401


def new_owner(app, readers=None, max_bytes=65536, mid="m"):
    p = {"session_id": "s", "message_id": mid, "role": "assistant", "generation": "gen-" + mid, "turn_id": "t"}
    start = app.bus.emit(DELTA_MESSAGE_START, p)
    return MessageStream(app.bus, start, epoch=app.epoch, turn_id="t", readers=readers or {"alice": True}, max_bytes=max_bytes)


def test_owner_requires_committed_start(app):
    with pytest.raises(ValueError, match="committed"):
        MessageStream(app.bus, {"event": DELTA_MESSAGE_START, "seq": None}, epoch=app.epoch, turn_id="t", readers={"a": True})
    stream = new_owner(app)
    with pytest.raises(PermissionError):
        stream.subscribe("other", "r")


async def test_isolated_stream_filters_then_tracks_utf8_and_snapshot_cut(app):
    stream = new_owner(app, max_bytes=8)
    user, snapshot = stream.subscribe("alice", "r1")
    assert snapshot["channels"] == {} and snapshot["request_id"] == "r1"
    generation = snapshot["generation"]
    seq = app.bus.last_seq()
    async def emit(text, reasoning_id=None):
        p = {"session_id": "s", "message_id": "m", "text": text}
        if reasoning_id is not None:
            p["reasoning_id"] = reasoning_id
        return await app.bus.emit_async(DELTA_REASONING if reasoning_id else DELTA_TEXT_APPEND,
                                        p, stream=stream, generation=generation)
    app.bus.mute("s")
    assert (await emit("隐藏"))["muted"]
    app.bus.unmute("s")
    first = await emit("A中")
    assert (first["channel"], first["start"], first["end"]) == ("text", 0, 4)
    assert stream.poll(user) == [first]
    second, third = await emit("🧭", "r1"), await emit("🌊", "r2")
    assert [(f["channel"], f["start"], f["end"]) for f in stream.poll(user)] == [
        ("reasoning:r1", 0, 4), ("reasoning:r2", 0, 4)]
    assert "seq" not in second and "seq" not in third
    late, current = stream.subscribe("alice", "r2")
    assert current["channels"]["text"] == {"text": "A中", "end": 4}
    await emit("文🧭")
    assert stream.poll(late)[0]["start"] == 4
    await emit("0123456789")  # 单帧大过环上限，已应用的前缀都不能丢
    recovered, = stream.poll(user)
    assert recovered["channels"]["text"] == {"text": "A中文🧭0123456789", "end": 21}
    assert recovered["channels"]["reasoning:r2"] == {"text": "🌊", "end": 4}
    assert app.bus.last_seq() == seq
    with pytest.raises(ValueError):
        await app.bus.emit_async(DELTA_TEXT_APPEND, {"session_id": "s", "message_id": "other", "text": "不走消息流"})
    assert app.bus.last_seq() == seq


async def test_terminal_delete_and_new_owner_fence_old_stream(app, monkeypatch):
    owner = new_owner(app)
    reader, start = owner.subscribe("alice", "old")
    p = {"session_id": "s", "message_id": "m", "text": "最后一帧"}
    gen = start["generation"]
    owner.append(p, generation=gen)
    def save(c):
        app.session_store.add_message("s", "assistant", "最后一帧", message_id="m", touch=False, c=c)

    done = await app.bus.emit_async(DELTA_MESSAGE_DONE, dict(session_id="s", message_id="m", status="complete"),
                                    stream=owner, generation=gen, save_message=save)
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", ("m",))["content"] == "最后一帧"
    assert done["seq"] > owner.start_seq and done["payload"]["channel_ends"] == {"text": 12}
    terminal, = owner.poll(reader)
    assert terminal["state"] == "complete" and terminal["channel_ends"] == {"text": 12}
    assert terminal["channels"] == {}
    from pam.mem.forget_run import ForgetScope
    from pam.store import events
    events.forget(app, ForgetScope(messages=("m",), request_session="s"))
    assert all(e["payload"].get("message_id") != "m" for e in app.bus.since(0))
    assert owner.append(p, generation=gen) is None
    deleted, = owner.poll(reader)
    assert deleted["state"] == "deleted" and deleted["channels"] == deleted["channel_ends"] == {}
    restarted = new_owner(app, mid="replacement")
    assert restarted.append(p, generation=gen) is None
    with pytest.raises(PermissionError):
        restarted.poll(reader)


@pytest.mark.parametrize("scope", ["topic", "session", "message"])
async def test_forget_entry_points_clear_live_stream_snapshots(app, monkeypatch, scope):
    from pam.mem import forget_run

    owner = new_owner(app)
    reader, snapshot = owner.subscribe("alice", "before-forget")
    payload = {"session_id": "s", "message_id": "m", "text": "阿杰的私密消息"}
    await app.bus.emit_async(DELTA_TEXT_APPEND, payload, stream=owner, generation=snapshot["generation"])
    assert owner.poll(reader)[0]["text"] == payload["text"]

    if scope == "topic":
        app.forget.execute(["阿杰"])
    else:
        selected = (forget_run.ForgetScope(sessions=("s",)) if scope == "session"
                    else forget_run.ForgetScope(messages=("m",), request_session="s"))
        assert not forget_run.failed(forget_run.run(app, selected))

    after = owner.subscribe("alice", "after-forget")[1]
    assert after["state"] == "deleted"
    assert after["channels"] == after["channel_ends"] == {}
    assert owner.poll(reader)[0]["channels"] == {}
    assert owner.append(payload, generation=snapshot["generation"]) is None


async def test_reader_without_v2_is_rejected_control_is_allowed(client, app):
    """未声明 v2 的聊天读者握手即被拒（client_too_old，4426）；Mac 原生 control 连接不读正文，照常连上。"""
    tok = (await login(client, app))["access_token"]
    old, refused = await hello(client, tok, stream_modes=[], last_seq=0)
    assert refused["type"] == "error" and refused["error"]["code"] == "client_too_old"
    control, ok = await hello(client, tok, connection_role="control", last_seq=0)
    assert ok["type"] == "hello_ok" and ok["active_streams"] == []
    await control.ws.close()

async def test_failed_final_write_rolls_back_history_and_marker(app, monkeypatch):
    owner = new_owner(app)
    before = app.bus.last_seq()

    def fail(c):
        app.session_store.add_message("s", "assistant", "unfinished", message_id="m", touch=False, c=c)
        raise RuntimeError("failed to finalize")

    with pytest.raises(RuntimeError, match="failed to finalize"):
        await app.bus.emit_async(DELTA_MESSAGE_DONE, dict(session_id="s", message_id="m", status="complete"),
                                 stream=owner, generation=owner.identity["generation"], save_message=fail)
    assert app.bus.last_seq() == before
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", ("m",)) is None
    assert owner.subscribe("alice", "again")[1]["state"] == "interrupted"


async def test_forget_fences_already_queued_final_write(app, monkeypatch):
    import asyncio
    import threading

    from pam.mem.forget_run import ForgetScope
    from pam.store import events

    owner = new_owner(app)
    other_process = events.EventBus(app.db)
    marker = app.bus.since(owner.start_seq - 1)[0]
    with pytest.raises(ValueError, match="existing stream"):
        MessageStream(other_process, marker, epoch=app.epoch, turn_id="t", readers={"alice": True})
    reader, start = owner.subscribe("alice", "reconnect")
    loop = asyncio.get_running_loop()
    pending, release = asyncio.Event(), threading.Event()
    write = app.bus._insert

    def pause_insert(*args):
        loop.call_soon_threadsafe(pending.set)
        assert release.wait(5)
        return write(*args)

    monkeypatch.setattr(app.bus, "_insert", pause_insert)
    done = asyncio.create_task(app.bus.emit_async(
        DELTA_MESSAGE_DONE, {"session_id": "s", "message_id": "m", "status": "complete"},
        stream=owner, generation=start["generation"], save_message=lambda c: pytest.fail("late write")))
    try:
        await asyncio.wait_for(pending.wait(), 5)
        events.forget(app, ForgetScope(messages=("m",), request_session="s"))
    finally:
        release.set()
    assert (await done)["muted"]
    assert owner.poll(reader)[0]["state"] == "deleted"
    assert all(e["payload"].get("message_id") != "m" for e in app.bus.since(0))


async def test_cancel_while_committing_keeps_terminal_history_and_snapshot(app, monkeypatch):
    import asyncio
    import threading

    owner = new_owner(app)
    reader, start = owner.subscribe("alice", "req")
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    target_thread = None

    def on_statement(sql):
        if sql == "COMMIT" and threading.get_ident() == target_thread:
            loop.call_soon_threadsafe(entered.set)
            release.wait(5)

    def save(c):
        nonlocal target_thread
        target_thread = threading.get_ident()
        app.session_store.add_message("s", "assistant", "finished", message_id="m", touch=False, c=c)

    app.db.conn.set_trace_callback(on_statement)
    writer = asyncio.create_task(app.bus.emit_async(
        DELTA_MESSAGE_DONE, {"session_id": "s", "message_id": "m", "status": "complete"},
        stream=owner, generation=start["generation"], save_message=save))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        writer.cancel()
        await asyncio.sleep(0)
        assert not writer.done()
    finally:
        release.set()
        try:
            with pytest.raises(asyncio.CancelledError):
                await writer
        finally:
            app.db.conn.set_trace_callback(None)
    assert app.db.one("SELECT content FROM messages WHERE message_id='m'")["content"] == "finished"
    assert [e["event"] for e in app.bus.since(owner.start_seq)] == [DELTA_MESSAGE_DONE]
    assert owner.poll(reader)[0]["state"] == "complete"


def test_reader_revoked_and_owner_receipt_consumed_once(app, monkeypatch):
    import gc
    import weakref

    start = app.bus.emit(DELTA_MESSAGE_START, dict(session_id="s", message_id="m", role="assistant", turn_id="t", generation="g"))
    def claim():
        return MessageStream(app.bus, start, epoch=app.epoch, turn_id="t", readers={"alice": True, "bob": True})
    owner = claim()
    with pytest.raises(ValueError):
        claim()
    a, _ = owner.subscribe("alice", "a")
    b, _ = owner.subscribe("bob", "b")
    app.auth.remove_device("alice")
    with pytest.raises(PermissionError):
        owner.poll(a)
    with pytest.raises(PermissionError):
        owner.subscribe("alice", "again")
    assert owner.poll(b) == []
    ref = weakref.ref(owner)
    del owner
    gc.collect()
    assert ref() is None
    with pytest.raises(ValueError):
        claim()
