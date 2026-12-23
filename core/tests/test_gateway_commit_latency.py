"""Verify gateway responsiveness during a deterministic delay at a stream event's SQLite COMMIT."""
import asyncio
import threading

import pytest
from test_gateway import client, connect, login  # noqa: F401 — provides the local TestServer fixture
from pam.store.events import DELTA_MESSAGE_DONE, DELTA_MESSAGE_START


# 正文 / 思考只走 stream v2 不入库；一条流式助手消息落库的是开始事件和与消息行同事务的终态（用户消息的开始事件在循环线程同步写，不在此列）
@pytest.mark.parametrize(('event_type', 'marker'), [(DELTA_MESSAGE_START, 'assistant'), (DELTA_MESSAGE_DONE, 'channel_ends')])
async def test_ping_during_stream_commit(client, app, fake_llm, event_type, marker):
    chat_token = await login(client, app, 'chat-client')
    chat, chat_hello = await connect(client, chat_token['access_token'], node_id='chat-client')
    ping_token = await login(client, app, 'ping-client')
    ping, ping_hello = await connect(client, ping_token['access_token'], node_id='ping-client')
    assert chat_hello['type'] == ping_hello['type'] == 'hello_ok'
    fake_llm.push({'reasoning': '先检查条件，再给出结论。', 'text': '已检查，可以继续。'})

    entered = threading.Event()
    pong_received = threading.Event()
    commit_resumed = threading.Event()
    matching_transaction = False

    def trace(statement):
        nonlocal matching_transaction
        if entered.is_set():
            return
        if statement.startswith('INSERT INTO events(') and f"'{event_type}'" in statement and marker in statement:
            matching_transaction = True
        elif matching_transaction and statement == 'COMMIT':
            entered.set()
            # Bounded fallback lets a blocked loop resume and report the failed assertion.
            pong_received.wait(1.5)
            commit_resumed.set()
        elif statement == 'ROLLBACK':
            matching_transaction = False

    app.db.conn.set_trace_callback(trace)
    try:
        await chat.send({'type': 'req', 'id': 'stream', 'method': 'chat.stream', 'params': {'text': '请检查一下'}})
        assert await asyncio.to_thread(entered.wait, 5), f'{event_type} did not reach SQLite COMMIT'
        await ping.send({'type': 'ping'})
        await ping.until(lambda frame: frame.get('type') == 'pong')
        responsive = not commit_resumed.is_set()
        pong_received.set()
        await chat.until(lambda frame: frame.get('event') == 'delta.turn_done')
        assert responsive, f'gateway pong could only return after {event_type} COMMIT resumed'
    finally:
        pong_received.set()
        app.db.conn.set_trace_callback(None)


@pytest.mark.parametrize(("method", "query"), [
    ("proactive.triggers.run_now", "SELECT id, source, device_id, observed_at FROM observations"),
    ("goals.list", "FROM work_links WHERE ended_at IS NULL"),
])
async def test_ping_while_reading_candidates(client, app, monkeypatch, method, query):
    from test_proactive_triggers import obs

    token = await login(client, app, "slow-reader")
    reader, _ = await connect(client, token["access_token"], node_id="slow-reader")
    token = await login(client, app, "foreground")
    foreground, _ = await connect(client, token["access_token"], node_id="foreground")
    obs(app, "drop-during-scan", "mac.fs", "file", "candidate belonging to a deleted observation")

    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    timed_out = threading.Event()
    read = app.db.all

    def hold_scan(sql, args=()):
        rows = read(sql, args)
        if query in sql:
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(3):
                timed_out.set()
        return rows

    monkeypatch.setattr(app.db, "all", hold_scan)
    request = asyncio.create_task(reader.req(method))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        await foreground.send({"type": "ping"})
        await foreground.until(lambda frame: frame.get("type") == "pong")
        assert not timed_out.is_set()
        if method == "proactive.triggers.run_now":
            with app.db.write() as c:
                c.execute("DELETE FROM observations WHERE id=?", ("drop-during-scan",))
    finally:
        release.set()
        response = await request
    assert response["ok"]
    if method == "proactive.triggers.run_now":
        assert response["result"]["collected"] == 0
        assert not app.db.one("SELECT 1 FROM proactive_triggers WHERE refs LIKE '%drop-during-scan%'")
