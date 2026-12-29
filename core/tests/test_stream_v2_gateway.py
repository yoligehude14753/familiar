"""Real WebSocket negotiation, snapshots and durable v2 completion.
Run: cd core && uv run pytest tests/test_stream_v2_gateway.py
Requires the local App/FakeLLM and aiohttp test fixtures.
"""
import asyncio
import json
import sqlite3

import pytest

from pam.model.llm import LLMResult, ToolCall
from pam.store.stream_v2 import TURN_WRITER
from test_conn_protocol import hello
from test_gateway import client as client, login


async def test_v2_real_reply_snapshot_offsets_and_durable_end(client, app, monkeypatch):
    release, started = asyncio.Event(), asyncio.Event()
    async def chat(messages, *, on_text=None, **kwargs):
        await on_text('A中')
        started.set()
        await release.wait()
        await on_text('🌊尾')
        return LLMResult(text='A中🌊尾', tool_calls=[], model='test', usage={})
    monkeypatch.setattr(app.llm, 'chat', chat)
    token = (await login(client, app))['access_token']
    w, ok = await hello(client, token, stream_modes=['v2'], connection_role='reader')
    try:
        ack = await w.req('chat.stream', {'side': True, 'text': 'hello'})
        assert ack['ok'], ack
        sid = ack['result']['session_id']
        assert 'stream_mode' not in ack['result']
        await asyncio.wait_for(started.wait(), 5)
        start = await w.until(lambda f: f.get('event') == 'delta.message_start' and f['payload'].get('role') == 'assistant')
        identity = start['payload']
        assert identity['generation'] and identity['epoch'] == ok['epoch'] and 'stream_mode' not in identity
        snap = await w.req('chat.stream.snapshot', dict(session_id=sid, message_id=identity['message_id'], request_id='snapshot-1'))
        assert snap['ok'], snap
        assert snap['result']['channels']['text'] == {'text': 'A中', 'end': 4}
        hist = await w.req('chat.history', {'session_id': sid})
        live = next(m for m in hist['result']['messages'] if m.get('streaming'))
        assert live['generation'] == identity['generation'] and 'stream_mode' not in hist['result']
        release.set()
        done = await w.until(lambda f: f.get('event') == 'delta.message_done' and f['payload'].get('generation') == identity['generation'])
        assert done['payload']['channel_ends']['text'] == 11
        row = app.db.one('SELECT content FROM messages WHERE message_id=?', (identity['message_id'],))
        assert row['content'] == 'A中🌊尾'
        assert not app.db.one("SELECT 1 FROM events WHERE session_id=? AND type IN ('delta.text_append','delta.reasoning')", (sid,))
        assert 'stream' not in app.session_store.session(sid)['context']
    finally:
        release.set()
        await w.ws.close()


async def test_v2_reconnect_and_revocation(client, app, monkeypatch):
    release = asyncio.Event()
    async def chat(messages, *, on_text=None, **kwargs):
        await on_text('prefix')
        await release.wait()
        return LLMResult(text='prefix', tool_calls=[], model='test', usage={})
    monkeypatch.setattr(app.llm, 'chat', chat)
    token = (await login(client, app))['access_token']
    w, _ = await hello(client, token, stream_modes=['v2'])
    ack = (await w.req('chat.stream', {'side': True, 'text': 'hello'}))['result']
    start = await w.until(lambda f: f.get('event') == 'delta.message_start' and f['payload'].get('role') == 'assistant')
    mid, sid = start['payload']['message_id'], ack['session_id']
    await w.ws.close()
    w, ok = await hello(client, token, stream_modes=['v2'])
    try:
        assert any(x['message_id'] == mid for x in ok['active_streams'])
        snap = await w.req('chat.stream.snapshot', {'session_id': sid, 'message_id': mid, 'request_id': 'reconnect'})
        assert snap['ok'], snap
        conn = next(c for c in client.gw.conns if c.stream_v2)
        with app.db.write() as c:
            c.execute('UPDATE auth_tokens SET revoked=1 WHERE token_hash=?', (conn.token_hash,))
        denied = await w.req('chat.stream.snapshot', {'session_id': sid, 'message_id': mid, 'request_id': 'revoked'})
        assert denied['error']['code'] == 'unauthorized'
    finally:
        release.set()
        await w.ws.close()


# ---------- 终态唯一、写者唯一、后续轮次能力复核（真实 WebSocket） ----------
DONE, START, TURN_DONE, PATCH = 'delta.message_done', 'delta.message_start', 'delta.turn_done', 'delta.message_patch'


def durable(app, sid, kind, mid=None):
    rows = app.db.all('SELECT seq, payload FROM events WHERE session_id=? AND type=? ORDER BY seq', (sid, kind))
    out = [dict(json.loads(r['payload']), seq=r['seq']) for r in rows]
    return [x for x in out if mid is None or x.get('message_id') == mid]


def frames_of(w, kind, mid=None, sid=None):
    return [f for f in w.frames if f.get('event') == kind
            and (mid is None or f['payload'].get('message_id') == mid)
            and (sid is None or f['payload'].get('session_id') == sid)]


async def settle(w):
    await w.req('chat.history', {'session_id': 'main'})  # 一次往返：泵已推完此前提交的事件


def assistant_starts(w, sid):
    return [f for f in frames_of(w, START, sid=sid) if f['payload'].get('role') == 'assistant']


async def open_v2(client, app, chat):
    token = (await login(client, app))['access_token']
    w, ok = await hello(client, token, stream_modes=['v2'], connection_role='reader')
    ack = await w.req('chat.stream', {'side': True, 'text': 'hello'})
    assert ack['ok'], ack
    return token, w, ok, ack['result']['session_id']


async def test_stop_mid_turn_emits_exactly_one_terminal_in_order(client, app, monkeypatch):
    started = asyncio.Event()
    async def chat(messages, *, on_text=None, **kwargs):
        await on_text('停之前的前缀')
        started.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(app.llm, 'chat', chat)
    _, w, _, sid = await open_v2(client, app, chat)
    try:
        await asyncio.wait_for(started.wait(), 5)
        start = (await w.until(lambda f: f.get('event') == START and f['payload'].get('role') == 'assistant'))['payload']
        mid = start['message_id']
        snap = await w.req('chat.stream.snapshot', {'session_id': sid, 'message_id': mid, 'request_id': 'stop'})
        assert snap['ok'], snap
        assert (await w.req('chat.cancel', {'session_id': sid}))['ok']
        await w.until(lambda f: f.get('event') == TURN_DONE and f['payload'].get('session_id') == sid, 10)
        await settle(w)
        done = frames_of(w, DONE, mid)
        assert len(done) == 1, done
        assert done[0]['payload']['generation'] == start['generation'] and done[0]['payload']['status'] == 'cancelled'
        assert len(durable(app, sid, DONE, mid)) == 1 and len(durable(app, sid, TURN_DONE)) == 1
        starts = [f for f in assistant_starts(w, sid) if f['payload']['message_id'] == mid]
        turn_done = frames_of(w, TURN_DONE, sid=sid)
        assert len(turn_done) == 1
        assert starts[0]['seq'] < done[0]['seq'] < turn_done[0]['seq']
        assert not frames_of(w, PATCH, mid)
        row = app.db.one('SELECT content FROM messages WHERE message_id=?', (mid,))
        assert row and row['content'] == '停之前的前缀'
    finally:
        await w.ws.close()


async def test_delete_session_mid_turn_never_duplicates_terminal(client, app, monkeypatch):
    started = asyncio.Event()
    async def chat(messages, *, on_text=None, **kwargs):
        await on_text('将被删除')
        started.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(app.llm, 'chat', chat)
    _, w, _, sid = await open_v2(client, app, chat)
    try:
        await asyncio.wait_for(started.wait(), 5)
        start = (await w.until(lambda f: f.get('event') == START and f['payload'].get('role') == 'assistant'))['payload']
        mid = start['message_id']
        snap = await w.req('chat.stream.snapshot', {'session_id': sid, 'message_id': mid, 'request_id': 'del'})
        assert snap['ok'] and snap['result']['state'] == 'streaming'
        deleted = await w.req('session.delete', {'session_id': sid}, timeout=15)
        assert deleted['ok'], deleted
        for _ in range(200):  # 删除推送帧可能随会话事件一起被清掉；以会话行消失为准
            if not app.db.one('SELECT 1 FROM sessions WHERE session_id=?', (sid,)):
                break
            await asyncio.sleep(0.05)
        assert not app.db.one('SELECT 1 FROM sessions WHERE session_id=?', (sid,))
        await settle(w)
        done = frames_of(w, DONE, mid)
        assert len(done) <= 1, done  # 删除先停回合：终态最多一个；删除事件本身是会话级终结
        assert all(f['payload'].get('generation') == start['generation'] for f in done)
        assert not frames_of(w, PATCH, mid)
        assert mid not in client.gw.streams.owners
        after = await w.req('chat.stream.snapshot', {'session_id': sid, 'message_id': mid, 'request_id': 'gone'})
        assert not after['ok'] and after['error']['code'] in ('not_found', 'stream_unavailable'), after
        sess = [f for f in w.frames if f.get('event') == 'sessions.updated' and f['payload'].get('change') == 'deleted'
                and f['payload'].get('session_id') == sid]
        if done and sess:
            assert done[0]['seq'] < sess[0]['seq']
    finally:
        await w.ws.close()


async def test_multi_segment_turn_one_terminal_per_message(client, app, monkeypatch):
    calls = []
    async def chat(messages, *, on_text=None, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            await on_text('先查一下。')
            return LLMResult(text='先查一下。', tool_calls=[ToolCall(id='c1', name='cron.list', arguments='{}')], model='test', usage={})
        text = '第一段。\n<message_break/>\n第二段。'
        for part in ('第一段。\n<message_break/>\n', '第二段。'):
            await on_text(part)
        return LLMResult(text=text, tool_calls=[], model='test', usage={})
    monkeypatch.setattr(app.llm, 'chat', chat)
    _, w, _, sid = await open_v2(client, app, chat)
    try:
        await w.until(lambda f: f.get('event') == TURN_DONE and f['payload'].get('session_id') == sid, 15)
        await settle(w)
        starts = assistant_starts(w, sid)
        assert len(starts) >= 2, [f['payload'] for f in starts]
        assert all(f['payload'].get('generation') for f in starts)
        last_done = 0
        for f in starts:
            mid = f['payload']['message_id']
            done = frames_of(w, DONE, mid)
            assert len(done) == 1, (mid, done)
            assert done[0]['payload']['generation'] == f['payload']['generation']
            assert f['seq'] < done[0]['seq'] and done[0]['seq'] > last_done
            last_done = done[0]['seq']
            assert len(durable(app, sid, DONE, mid)) == 1
        assert frames_of(w, DONE, starts[0]['payload']['message_id'])[0]['payload']['status'] == 'tool_calls'
        turn_done = frames_of(w, TURN_DONE, sid=sid)
        assert len(turn_done) == 1 and turn_done[0]['seq'] > last_done
        texts = [app.db.one('SELECT content FROM messages WHERE message_id=?', (f['payload']['message_id'],))['content'] for f in starts]
        assert texts[0] == '先查一下。' and '第二段。' in texts[-1]
    finally:
        await w.ws.close()


async def test_core_restart_reconnect_snapshot_resume_single_terminal(client, app, monkeypatch):
    started = asyncio.Event()
    async def chat(messages, *, on_text=None, **kwargs):
        await on_text('重启前')
        started.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(app.llm, 'chat', chat)
    token, w, _, sid = await open_v2(client, app, chat)
    await asyncio.wait_for(started.wait(), 5)
    start = (await w.until(lambda f: f.get('event') == START and f['payload'].get('role') == 'assistant'))['payload']
    mid = start['message_id']
    last_seq = max(f['seq'] for f in w.frames if f.get('seq'))
    await w.ws.close()
    w, ok = await hello(client, token, stream_modes=['v2'], connection_role='reader', last_seq=last_seq, epoch=app.epoch)
    try:
        assert [x['message_id'] for x in ok['active_streams']] == [mid]
        resumed = await w.req('chat.stream.snapshot', {'session_id': sid, 'message_id': mid, 'request_id': 'resume'})
        assert resumed['ok'] and resumed['result']['channels']['text'] == {'text': '重启前', 'end': 9}
        # 进程被杀：回合收尾不再执行，内存里的 owner / 写者全部丢失；新进程启动时补发 turn_done{interrupted}。
        monkeypatch.setattr(app.agent, '_settle_turn', lambda t: None)
        monkeypatch.setattr(app.agent, '_emit_fallback_turn_done', lambda *a, **k: None)  # 进程被杀：连兜底 turn_done 也不发
        app.agent.cancel(sid, how='host')
        for _ in range(100):
            if not app.agent.busy(sid):
                break
            await asyncio.sleep(0.05)
        registry = client.gw.streams
        registry.owners.clear()
        registry.stream_writers.clear()
        registry.writers.clear()
        registry.terminals.clear()
        app.bus._streams.clear()
        assert sid in app.agent.recovery.recover_turns()
        assert app.agent.recovery.recover_turns() == [] or sid not in app.agent.recovery.recover_turns()
        await w.until(lambda f: f.get('event') == TURN_DONE and f['payload'].get('session_id') == sid, 10)
        after = await w.req('chat.stream.snapshot', {'session_id': sid, 'message_id': mid, 'request_id': 'after-restart'})
        assert after['ok'] and after['result']['state'] == 'interrupted' and after['result']['channels'] == {}
        await settle(w)
        assert frames_of(w, DONE, mid) == [] and durable(app, sid, DONE, mid) == []
        turn_done = [x for x in durable(app, sid, TURN_DONE) if x.get('source') != 'system']  # 恢复后补的说明另算一轮（source:system）
        assert len(turn_done) == 1 and turn_done[0]['status'] == 'interrupted'
        assert turn_done[0]['seq'] > durable(app, sid, START, mid)[0]['seq']
    finally:
        await w.ws.close()


async def as_writer(token, coro_fn):
    reset = TURN_WRITER.set(token)
    try:
        return await coro_fn()
    finally:
        TURN_WRITER.reset(reset)


@pytest.mark.parametrize("status", ["cancelled", "error"])
async def test_superseded_writer_close_partial_never_saves_dirty_reply(app, status):
    """同轮重跑：第二个写者取代旧写者后，旧写者在取消 / 异常收尾时绝不能把半截回复补写进库。"""
    registry = app.agent.streams
    sid = app.session_store.new_session("side", title="重跑半截")
    await as_writer("A", lambda: registry.emit(START, dict(
        session_id=sid, role="assistant", message_id="m_old", user_turn_id="u1", turn_id="A")))
    await as_writer("A", lambda: registry.emit("delta.text_append", dict(
        session_id=sid, message_id="m_old", text="旧写者半截")))
    await as_writer("B", lambda: registry.emit(START, dict(
        session_id=sid, role="assistant", message_id="m_new", user_turn_id="u1", turn_id="B")))
    assert "m_old" not in registry.owners and "m_new" in registry.owners
    assert [e["status"] for e in durable(app, sid, DONE, "m_old")] == ["interrupted"]
    old_state = {"status": status, "_cur": {"mid": "m_old", "shown": "旧写者半截", "parts": []}}
    async def close_old():
        assert app.agent._close_partial(sid, old_state) == ("displaced", None)

    await as_writer("A", close_old)
    late_state = {"status": status, "_cur": {"mid": "m_late", "shown": "被取代后才开流", "parts": [("m_late_part", "旧段")]}}
    async def close_late():
        assert app.agent._close_partial(sid, late_state) == ("displaced", None)

    await as_writer("A", close_late)
    assert app.db.one("SELECT 1 FROM messages WHERE session_id=? AND message_id IN ('m_old','m_late','m_late_part')", (sid,)) is None


async def test_unopened_writer_close_partial_still_saves_normal_reply(app):
    """从未开过流的普通回合（静默 / 缓冲路径）收尾仍按原逻辑落半截回复，和「被取代」明确区分。"""
    sid = app.session_store.new_session("side", title="未开流")
    state = {"status": "cancelled", "_cur": {"mid": "m_direct", "shown": "没开过流的半截", "parts": []}}
    async def close_unopened():
        assert app.agent._close_partial(sid, state) == ("saved", "m_direct")

    await as_writer("C", close_unopened)
    row = app.db.one("SELECT content, meta FROM messages WHERE session_id=? AND message_id='m_direct'", (sid,))
    assert row is not None and row["content"] == "没开过流的半截"
    assert json.loads(row["meta"])["partial"] is True and json.loads(row["meta"])["status"] == "cancelled"


@pytest.mark.parametrize("sub", [True, False])
async def test_empty_current_step_keeps_written_csv(app, monkeypatch, sub):
    parent = app.session_store.main_session_id()
    sid = (app.session_store.new_session("subagent", title="导出", parent_id=parent) if sub
           else app.session_store.new_session("side", title="导出"))
    path = "notes/清单.csv"

    async def chat(messages, *, on_text=None, **kw):
        if any(m["role"] == "tool" for m in messages):
            assert not app.agent.turns.input_of(sid)[1]["_cur"]["shown"]
            raise asyncio.CancelledError
        await on_text("正在整理。")
        call = ToolCall(id="csv", name="file.write", arguments=json.dumps({"path": path, "content": "a,b"}))
        return LLMResult(text="正在整理。", tool_calls=[call], model="test", usage={})

    monkeypatch.setattr(app.llm, "chat", chat)
    result = await app.agent.run_turn("写清单", session_id=sid, origin="subagent" if sub else "chat")
    assert result["status"] == "cancelled" and app.ws.read(path).strip() == "a,b"
    card, = app.db.all("SELECT presentation_id,session_id,message_id FROM presentations WHERE kind='file'")
    if sub:
        assert card["session_id"] == parent and card["message_id"] is None
        assert result["published"] == app.agent.partial_published[sid] == [f"[[widget:{card['presentation_id']}]]"]
    else:
        assert card["session_id"] == sid and [card["message_id"]] == result["message_ids"]
        assert durable(app, sid, DONE, card["message_id"])[0]["status"] == "tool_calls"


async def test_older_claim_cannot_start_after_newer_reply(app, monkeypatch):
    from pam.model import concurrency

    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 2)
    sid = app.session_store.new_session("side", title="先占槽后开流")
    uid = app.session_store.add_message(sid, "user", "进度")
    first, resume = asyncio.Event(), asyncio.Event()
    before = app.agent._request_step

    async def hold_first(*args):
        if not first.is_set():
            first.set()
            await resume.wait()
        return await before(*args)

    async def chat(messages, *, on_text=None, **kw):
        await on_text("新回复。")
        return LLMResult(text="新回复。", tool_calls=[], model="test", usage={})

    monkeypatch.setattr(app.agent, "_request_step", hold_first)
    monkeypatch.setattr(app.llm, "chat", chat)
    old = asyncio.create_task(app.agent.run_turn("进度", session_id=sid, input_message_id=uid))
    try:
        await asyncio.wait_for(first.wait(), 10)
        winner = await app.agent.run_turn("进度", session_id=sid, input_message_id=uid)
    finally:
        resume.set()
    assert (await old)["status"] == "cancelled"
    assert winner["status"] == "done"
    assert [e["message_id"] for e in durable(app, sid, START) if e["role"] == "assistant"] == winner["message_ids"]
    assert (sid, uid) not in app.agent.streams.writers


async def test_cancel_while_landing_settles_all_staged_segments(client, app, monkeypatch):
    from pam.turn import vet

    monkeypatch.setitem(vet.DEFAULTS, "enabled", True)
    staged, resume = asyncio.Event(), asyncio.Event()
    stage = app.agent.streams.stage_message
    mids = []

    async def pause(sid, mid, *args, **kwargs):
        saved = await stage(sid, mid, *args, **kwargs)
        mids.append(mid)
        staged.set()
        await resume.wait()
        return saved

    async def chat(messages, *, on_text=None, **kw):
        text = "第一段。\n<message_break/>\n第二段。"
        await on_text(text)
        return LLMResult(text=text, tool_calls=[], model="test", usage={})

    monkeypatch.setattr(app.llm, "chat", chat)
    monkeypatch.setattr(app.agent.streams, "stage_message", pause)
    token, w, _, sid = await open_v2(client, app, chat)
    try:
        await asyncio.wait_for(staged.wait(), 10)
        app.agent.turns.task(sid).cancel()
        resume.set()
        await w.until(lambda f: f.get("event") == TURN_DONE and f["payload"]["session_id"] == sid, 10)
        turn, = durable(app, sid, TURN_DONE)
        assert turn["status"] == "cancelled" and len(mids) == 2
        history = (await w.req("chat.history", {"session_id": sid}))["result"]["messages"]
        for mid in mids:
            done, = durable(app, sid, DONE, mid)
            assert done["status"] == "complete" and done["seq"] < turn["seq"]
            assert mid not in app.agent.streams.owners
            assert any(m["message_id"] == mid and not m.get("streaming") for m in history)
        again, welcome = await hello(client, token, stream_modes=["v2"], connection_role="reader")
        try:
            assert not any(s["session_id"] == sid for s in welcome["active_streams"])
        finally:
            await again.ws.close()
    finally:
        resume.set()
        await w.ws.close()


@pytest.mark.parametrize("phase", ["streaming", "finishing", "muted", "sync_final", "async_final"])
async def test_commit_failure_preserves_draft_and_writer(app, phase):
    registry = app.agent.streams
    sid = app.session_store.new_session("side", title="撤稿回滚")
    mid = "draft"
    await as_writer("A", lambda: registry.emit(START, dict(session_id=sid, role="assistant", message_id=mid, turn_id="u")))
    await as_writer("A", lambda: registry.emit("delta.text_append", dict(session_id=sid, message_id=mid, text="原文")))

    def revoke(c):
        app.session_store.message_delete([mid], c=c)
        return ["file"]

    assert await as_writer("A", lambda: registry.stage_message(sid, mid, lambda c: app.session_store.add_message(
        sid, "assistant", "原文", message_id=mid, c=c), revoke=revoke))
    owner = registry.owners[mid]
    if phase == "finishing":
        assert app.bus._claim_final(owner, {}, owner.identity["generation"])
    if phase == "muted":
        app.bus.mute(sid)
    original = owner.state

    def deny_commit(action, arg, *rest):
        return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_TRANSACTION and arg == "COMMIT" else sqlite3.SQLITE_OK

    def save(c):
        app.session_store.message_patch(mid, content="定稿", c=c)

    app.db.conn.set_authorizer(deny_commit)
    try:
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            if phase == "async_final":
                await as_writer("A", lambda: registry.finish_message(sid, mid, save))
            elif phase == "sync_final":
                reset = TURN_WRITER.set("A")
                try:
                    registry.finish_message_sync(sid, mid, save)
                finally:
                    TURN_WRITER.reset(reset)
            else:
                registry.claim_writer(sid, "u", "B")
    finally:
        app.db.conn.set_authorizer(None)
        if phase == "muted":
            app.bus.unmute(sid)
    assert registry.writers[sid, "u"] == "A" and (sid, "A") not in registry.fenced_writers
    assert registry.owners[mid] is owner and owner.state == original and owner.revoke_draft is revoke
    assert owner.parts["text"] == ["原文"] and (sid, "u") not in registry.released_cards
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", (mid,))["content"] == "原文"
    assert not durable(app, sid, DONE, mid)
    assert registry.claim_writer(sid, "u", "B")
    assert owner.revoke_draft is None and mid not in registry.owners
    assert not app.db.one("SELECT 1 FROM messages WHERE message_id=?", (mid,))
    assert registry.released_cards[sid, "u"] == ["file"]
    assert [e["status"] for e in durable(app, sid, DONE, mid)] == ["interrupted"]


async def test_after_commit_error_cannot_reopen_durable_interruption(app):
    registry = app.agent.streams
    sid = app.session_store.new_session("side", title="提交后回调")
    await registry.emit(START, dict(session_id=sid, role="assistant", message_id="late", turn_id="u"))
    stream = registry.owners["late"]

    def fail():
        raise RuntimeError("after commit")

    with pytest.raises(RuntimeError, match="after commit"):
        await registry.finish_message(sid, "late", lambda c: app.db.after_commit(fail), "interrupted")
    assert stream.state == "interrupted"
    again = await registry.finish_message(sid, "late", lambda c: pytest.fail("duplicate final"))
    assert again["muted"]
    assert [e["status"] for e in durable(app, sid, DONE, "late")] == ["interrupted"]


async def test_delayed_step_start_cannot_reclaim_after_old_turn_done(app):
    registry = app.agent.streams
    sid = app.session_store.new_session("side", title="旧段延迟开流")
    assert registry.claim_writer(sid, "u", "old")
    assert registry.claim_writer(sid, "u", "new")
    registry.release_writer(sid, "old")
    payload = dict(session_id=sid, role="assistant", turn_id="u", reply_to_message_id="u")
    await as_writer("new", lambda: registry.emit(START, dict(payload, message_id="current")))
    late = await as_writer("old", lambda: registry.emit(START, dict(payload, message_id="late")))
    assert late["muted"] and not durable(app, sid, START, "late")
    assert registry.writers[sid, "u"] == "new" and not durable(app, sid, DONE, "current")
    await as_writer("new", lambda: registry.finish_message(sid, "current", lambda c: None))


@pytest.mark.parametrize("phase", ["partial", "partial_late_card", "review_cancel", "review_return", "finalizing", "direct_final"])
async def test_displaced_writer_close_out_leaves_card_for_winner_on_reload(client, app, monkeypatch, phase):
    """同一输入的两次运行都走 run_turn 和 _close_out，先让 A 收尾，再放 B 完成。"""
    from pam.model import concurrency
    from pam.turn import vet

    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 2)
    staged = phase in ("review_cancel", "review_return", "finalizing")
    monkeypatch.setitem(vet.DEFAULTS, "enabled", staged)
    sid = app.session_store.new_session("side", title="同轮交接")
    a_ready, a_release = asyncio.Event(), asyncio.Event()
    b_ready, b_release = asyncio.Event(), asyncio.Event()
    card = {}
    calls = []

    def create_card():
        card.update(app.presentations.create("option", {"options": [{"text": "继续"}, {"text": "结束"}]}, sid))

    async def chat(messages, *, on_text=None, **kwargs):
        calls.append(TURN_WRITER.get())
        if len(calls) == 1:  # 故意保留一个已完成的段，不能把被丢弃的回复改挂到它上面。
            await on_text("先查一下。")
            return LLMResult(text="先查一下。", tool_calls=[ToolCall(id="c1", name="cron.list", arguments="{}")],
                             model="test", usage={})
        if len(calls) == 2:
            if phase != "partial_late_card":
                create_card()
            text = "旧写者的回复。"
            await on_text(text)
            if phase.startswith("partial"):
                a_ready.set()
                await a_release.wait()
        else:
            text = "新写者的回复。"  # B 不知道 A 的卡片标记，交接时也要能找回早于 B 创建的卡。
            await on_text(text)
            b_ready.set()
            await b_release.wait()
        return LLMResult(text=text, tool_calls=[], model="test", usage={})

    async def review(sid, segs, mid, model, rq, ctx, state):
        if phase.startswith("review") and TURN_WRITER.get() == calls[0]:
            a_ready.set()
            await a_release.wait()
        return segs

    write_event = app.bus._write_event

    async def hold_final(kind, payload, *args, **kwargs):
        if (kind == DONE and payload["status"] == "complete" and TURN_WRITER.get() == calls[0]
                and payload["session_id"] == sid):
            a_ready.set()
            await a_release.wait()
        return await write_event(kind, payload, *args, **kwargs)

    monkeypatch.setattr(app.llm, "chat", chat)
    monkeypatch.setattr(app.agent.guards, "vet", review)
    if phase in ("finalizing", "direct_final"):
        monkeypatch.setattr(app.bus, "_write_event", hold_final)
    token = (await login(client, app))["access_token"]
    w, _ = await hello(client, token, stream_modes=["v2"], connection_role="reader")
    winner = None
    try:
        ack = await w.req("chat.stream", {"session_id": sid, "text": "查一下定时任务"})
        assert ack["ok"], ack
        await asyncio.wait_for(a_ready.wait(), 10)
        uid, state = app.agent.turns.input_of(sid)
        old_task = app.agent.turns.task(sid)
        earlier = state["message_ids"][0]
        if not staged:
            assert state["_cur"]["text"] == "旧写者的回复。"
            old = state["_cur"]["mid"]
            if card:
                assert app.presentations.get(card["presentation_id"])["message_id"] is None
        else:
            old = state["_reply_staged"]["mid"]
            assert app.db.one("SELECT content FROM messages WHERE message_id=?", (old,))["content"] == "旧写者的回复。"
            assert app.presentations.get(card["presentation_id"])["message_id"] == old
            app.reactions.set(old, "user", "👍", sid)

        winner = asyncio.create_task(app.agent.run_turn("查一下定时任务", session_id=sid, input_message_id=uid))
        await asyncio.wait_for(b_ready.wait(), 10)
        assert calls[0] == calls[1] != calls[2]
        if phase == "partial_late_card":
            create_card()  # 两轮都能按创建时间认领的未绑卡。
        pid = card["presentation_id"]
        assert app.presentations.get(pid)["message_id"] is None
        assert not app.db.one("SELECT 1 FROM messages WHERE message_id=?", (old,))
        assert not app.reactions.of(old)
        assert not any(old in json.loads(row["meta"] or "{}").get("reaction_of", [])
                       for row in app.session_store.history(sid, include_compacted=True))
        if phase.startswith("partial") or phase == "review_cancel":
            old_task.cancel()
        a_release.set()
        await w.until(lambda f: f.get("event") == TURN_DONE and f["payload"]["session_id"] == sid, 10)
        assert state["status"] == "cancelled" and state["message_ids"] == [earlier]
        assert not state["presentations"] and not app.presentations.for_message(earlier)
        assert app.presentations.get(pid)["message_id"] is None
        assert not app.db.one("SELECT 1 FROM messages WHERE message_id=?", (old,))
        assert [e["status"] for e in durable(app, sid, DONE, old)] == ["interrupted"]
        assert [e["status"] for e in durable(app, sid, DONE, earlier)] == ["tool_calls"]

        b_release.set()
        result = await winner
        assert result["status"] == "done"
        new, = result["message_ids"]
        assert app.presentations.get(pid)["message_id"] == new
        assert [e["host_message_id"] for e in durable(app, sid, "delta.presentation")
                if e["presentation_id"] == pid] == [new]
        hist = await w.req("chat.history", {"session_id": sid})
        assert hist["ok"], hist
        messages = hist["result"]["messages"]
        assert old not in {m["message_id"] for m in messages}
        assert [(m["message_id"], p["attached_to"]) for m in messages for p in m["presentations"]
                if p["presentation_id"] == pid] == [(new, new)]
    finally:
        a_release.set()
        b_release.set()
        if winner is not None and not winner.done():
            await winner
        await w.ws.close()


async def test_replacement_after_commit_preserves_final_reply_and_card(app, monkeypatch):
    registry = app.agent.streams
    sid = app.session_store.new_session("side", title="定稿已提交")
    mid = "m_committed"
    await as_writer("A", lambda: registry.emit(START, dict(
        session_id=sid, role="assistant", message_id=mid, turn_id="u1")))

    def stage(c):
        return app.session_store.add_message(sid, "assistant", "草稿", message_id=mid, c=c)

    assert await as_writer("A", lambda: registry.stage_message(
        sid, mid, stage, revoke=lambda c: pytest.fail("已经提交的定稿被撤回")))
    card = app.presentations.create("option", {"options": [{"text": "继续"}]}, sid, message_id=mid)
    settle = app.bus._settle_final

    def replace_before_publish(stream, payload, saved):
        # 数据库已提交，但事件循环还没把流从 finishing 改成 complete。
        assert saved["seq"] and stream.state == "finishing"
        assert registry.claim_writer(sid, "u1", "B")
        return settle(stream, payload, saved)

    monkeypatch.setattr(app.bus, "_settle_final", replace_before_publish)
    await as_writer("A", lambda: registry.finish_message(
        sid, mid, lambda c: app.session_store.message_patch(mid, content="定稿", c=c)))
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", (mid,))["content"] == "定稿"
    assert app.presentations.get(card["presentation_id"])["message_id"] == mid
    assert [e["status"] for e in durable(app, sid, DONE, mid)] == ["complete"]


async def test_single_writer_fences_stale_turn_writer(client, app):
    registry = client.gw.streams
    sid = app.session_store.new_session('side', title='w')
    def payload(mid, **extra):
        return dict(session_id=sid, message_id=mid, **extra)
    await as_writer('A', lambda: registry.emit(START, payload('m_a', role='assistant', turn_id='u1')))
    first = await as_writer('A', lambda: registry.emit('delta.text_append', payload('m_a', text='旧写者')))
    assert first['type'] == 'stream.frame'
    # 第二个写者（同一轮被重跑）认领：旧写者的在途流被收成 interrupted，且只有这一个终态
    await as_writer('B', lambda: registry.emit(START, payload('m_b', role='assistant', turn_id='u1')))
    fenced = durable(app, sid, DONE, 'm_a')
    assert len(fenced) == 1 and fenced[0]['status'] == 'interrupted' and fenced[0]['fenced'] is True
    late = await as_writer('A', lambda: registry.emit('delta.text_append', payload('m_a', text='迟到')))
    assert late['muted'] is True
    assert (await as_writer('A', lambda: registry.finish_message(sid, 'm_a', lambda c: pytest.fail('fenced save'))))['muted'] is True
    stolen = await as_writer('A', lambda: registry.emit('delta.text_append', payload('m_b', text='抢写')))
    assert stolen['muted']
    def save_b(c):
        app.session_store.add_message(sid, 'assistant', '新写者', message_id='m_b', c=c)
    assert (await as_writer('A', lambda: registry.finish_message(sid, 'm_b', lambda c: pytest.fail('stale writer saved'))))['muted']
    assert (await as_writer('B', lambda: registry.emit('delta.text_append', payload('m_b', text='新写者'))))['type'] == 'stream.frame'
    await as_writer('B', lambda: registry.finish_message(sid, 'm_b', save_b))
    assert (await as_writer('B', lambda: registry.finish_message(sid, 'm_b', lambda c: pytest.fail('second terminal'))))['muted']
    assert registry.finish_message_sync(sid, 'm_b', lambda c: pytest.fail('second terminal'))['muted']
    assert len(durable(app, sid, DONE, 'm_b')) == 1 and len(durable(app, sid, DONE, 'm_a')) == 1
    # 终态之后的旧式 message_done 改发补丁，不产生第二个终态
    receipt = registry.message_done(dict(session_id=sid, message_id='m_b', status='complete', text='核对后'))
    if receipt.get("pending"):
        await app.bus._deferred_task
    assert receipt["seq"] is not None
    assert len(durable(app, sid, DONE, 'm_b')) == 1
    patch, = durable(app, sid, PATCH, 'm_b')
    assert patch['text'] == '核对后' and patch['generation'] == durable(app, sid, DONE, 'm_b')[0]['generation']


async def test_restart_during_start_commit_fences_all_late_segments(client, app, monkeypatch):
    registry = client.gw.streams
    sid = app.session_store.new_session('side', title='重跑')
    committed, resume = asyncio.Event(), asyncio.Event()
    emit = registry.bus.emit_async

    async def hold_receipt(kind, payload, **kw):
        receipt = await emit(kind, payload, **kw)
        if kind == START and payload['message_id'] == 'old':
            committed.set()
            await resume.wait()
        return receipt

    monkeypatch.setattr(registry.bus, 'emit_async', hold_receipt)

    def start(token, mid):
        return as_writer(token, lambda: registry.emit(START, dict(
            session_id=sid, role='assistant', message_id=mid, user_turn_id='u1', turn_id=token)))

    first = asyncio.create_task(start('A', 'old'))
    await committed.wait()
    try:
        await start('B', 'new')
    finally:
        resume.set()
    assert (await first)['muted'] is True
    old, = durable(app, sid, DONE, 'old')
    assert old['status'] == 'interrupted' and old['fenced'] is True
    assert old['generation'] == durable(app, sid, START, 'old')[0]['generation']
    assert (await start('A', 'late'))['muted'] is True

    def refuse_save(c):
        pytest.fail('过期写者提交了正文')

    async def finish_late():
        assert registry.finish_message_sync(sid, 'late', refuse_save)['muted'] is True
        assert (await registry.finish_message(sid, 'late', refuse_save))['muted'] is True
        assert registry.message_done(dict(session_id=sid, message_id='late', status='complete')) is None

    await as_writer('A', finish_late)
    await as_writer('B', lambda: registry.finish_message(sid, 'new', lambda c: None))
    await as_writer('B', lambda: registry.bus.emit_async(TURN_DONE, dict(session_id=sid, status='done')))
    assert (await start('A', 'later'))['muted'] is True
    assert [e['message_id'] for e in durable(app, sid, START)] == ['old', 'new']
    assert [(e['message_id'], e['status']) for e in durable(app, sid, DONE)] == [('old', 'interrupted'), ('new', 'complete')]
    assert not durable(app, sid, PATCH)
    await as_writer('A', lambda: registry.bus.emit_async(TURN_DONE, dict(session_id=sid, status='cancelled')))
    assert (sid, 'u1') not in registry.writers and (sid, 'A') not in registry.fenced_writers


async def test_per_message_writer_ownership_allows_sibling_streams(client, app):
    """同一会话多条流独立写 / 订阅 / 终态：按各自 message_id 的 owner token 校验，取消一条不影响兄弟流。"""
    registry = client.gw.streams
    sid = app.session_store.new_session('side', title='w')
    def payload(mid, **extra):
        return dict(session_id=sid, message_id=mid, **extra)
    await as_writer('A', lambda: registry.emit(START, payload('m_a', role='assistant', turn_id='u1')))
    await as_writer('B', lambda: registry.emit(START, payload('m_b', role='assistant', turn_id='u2')))
    first = await as_writer('A', lambda: registry.emit('delta.text_append', payload('m_a', text='甲')))
    assert first['type'] == 'stream.frame'
    # 同会话第二个写者开自己的流，不会把兄弟流打断
    assert not durable(app, sid, DONE, 'm_a')
    assert 'm_a' in registry.owners and 'm_b' in registry.owners
    stolen = await as_writer('A', lambda: registry.emit('delta.text_append', payload('m_b', text='抢写')))
    assert stolen['muted'] is True
    def save_a(c):
        app.session_store.add_message(sid, 'assistant', '甲', message_id='m_a', c=c)
    def save_b(c):
        app.session_store.add_message(sid, 'assistant', '乙', message_id='m_b', c=c)
    assert (await as_writer('A', lambda: registry.finish_message(sid, 'm_a', save_a)))['payload']['status'] == 'complete'
    assert 'm_b' in registry.owners  # 取消 / 收尾 m_a 不影响兄弟流 m_b
    assert (await as_writer('A', lambda: registry.finish_message(sid, 'm_b', lambda c: pytest.fail('stale writer saved'))))['muted']
    assert (await as_writer('B', lambda: registry.emit('delta.text_append', payload('m_b', text='乙'))) )['type'] == 'stream.frame'
    await as_writer('B', lambda: registry.finish_message(sid, 'm_b', save_b))
    assert (await as_writer('B', lambda: registry.finish_message(sid, 'm_b', lambda c: pytest.fail('second terminal'))))['muted']
    assert registry.finish_message_sync(sid, 'm_b', lambda c: pytest.fail('second terminal'))['muted']
    assert len(durable(app, sid, DONE, 'm_b')) == 1 and len(durable(app, sid, DONE, 'm_a')) == 1
    registry.message_done(dict(session_id=sid, message_id='m_b', status='complete', text='核对后'))
    assert len(durable(app, sid, DONE, 'm_b')) == 1
    patch, = durable(app, sid, PATCH, 'm_b')
    assert patch['text'] == '核对后' and patch['generation'] == durable(app, sid, DONE, 'm_b')[0]['generation']


async def test_main_chat_streams_v2_without_persisting_text(client, app, monkeypatch):
    """主聊天（已有会话，不带 session_id）同样走 v2：开始事件带代次，正文只走快照 / 帧，events 表里没有正文增量。"""
    async def chat(messages, *, on_text=None, **kwargs):
        await on_text('主聊天')
        return LLMResult(text='主聊天', tool_calls=[], model='test', usage={})
    monkeypatch.setattr(app.llm, 'chat', chat)
    token = (await login(client, app))['access_token']
    w, _ = await hello(client, token, stream_modes=['v2'])
    try:
        sid = app.session_store.main_session_id()
        ack = await w.req('chat.stream', {'text': '你好'})
        assert ack['ok'] and ack['result']['session_id'] == sid, ack
        await w.until(lambda f: f.get('event') == TURN_DONE and f['payload'].get('session_id') == sid, 10)
        await settle(w)
        start, = assistant_starts(w, sid)
        done, = frames_of(w, DONE, start['payload']['message_id'])
        assert done['payload']['generation'] == start['payload']['generation'] and done['payload']['channel_ends'] == {'text': 9}
        assert not durable(app, sid, 'delta.text_append') and not durable(app, sid, 'delta.reasoning')
    finally:
        await w.ws.close()
