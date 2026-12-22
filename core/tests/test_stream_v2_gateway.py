"""Real WebSocket negotiation, snapshots and durable v2 completion.
Run: cd core && uv run pytest tests/test_stream_v2_gateway.py
Requires the local App/FakeLLM and aiohttp test fixtures.
"""
import asyncio
import json

import pytest

from pam.model.llm import LLMResult, ToolCall
from test_conn_protocol import hello
from test_gateway import client, login  # noqa: F401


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
        app.agent.cancel(sid, how='host')
        for _ in range(100):
            if not app.agent.busy(sid):
                break
            await asyncio.sleep(0.05)
        registry = client.gw.streams
        registry.owners.clear(); registry.stream_writers.clear(); registry.writers.clear(); registry.terminals.clear()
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


async def test_single_writer_fences_stale_turn_writer(client, app):
    from pam.store.stream_v2 import TURN_WRITER
    registry = client.gw.streams
    sid = app.session_store.new_session('side', title='w')
    def payload(mid, **extra):
        return dict(session_id=sid, message_id=mid, **extra)
    async def as_writer(token, coro_fn):
        reset = TURN_WRITER.set(token)
        try:
            return await coro_fn()
        finally:
            TURN_WRITER.reset(reset)
    await as_writer('A', lambda: registry.emit(START, payload('m_a', role='assistant', turn_id='u1')))
    first = await as_writer('A', lambda: registry.emit('delta.text_append', payload('m_a', text='旧写者')))
    assert first['type'] == 'stream.frame'
    # 第二个写者（同一轮被重跑）认领：旧写者的在途流被收成 interrupted，且只有这一个终态
    await as_writer('B', lambda: registry.emit(START, payload('m_b', role='assistant', turn_id='u1')))
    fenced = durable(app, sid, DONE, 'm_a')
    assert len(fenced) == 1 and fenced[0]['status'] == 'interrupted' and fenced[0]['fenced'] is True
    late = await as_writer('A', lambda: registry.emit('delta.text_append', payload('m_a', text='迟到')))
    assert late is None or late.get('muted')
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
