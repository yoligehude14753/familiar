// R4-15：生产 ChatStore 的重复回执/历史/事件交错；H1 迟到不能回滚 H2，旁聊事件不影响主聊，权威审批状态以 Core 为准。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ChatStore } from '../src/lib/chat'

const sid = 'main', cmid = 'client-test-001', text = 'Q'
const queued = { message_id: cmid, text, delivery: 'queue' }
const hOld = { messages: [], queue: [queued], has_more: false }
const hNew = { messages: [{ message_id: cmid, role: 'user', text, created_at: 1, presentations: [] }, { message_id: 'ans', role: 'assistant', text: 'done', created_at: 2, presentations: [] }], queue: [], has_more: false }
const tick = () => new Promise((r) => setImmediate(r))
const status = (s: string) => ({ sessions: [{ session_id: sid, status: s, is_primary: true, kind: 'main' }] })

function harness() {
  let cb: any
  const calls: string[] = []
  const pending: { m: string; r: (v: any) => void }[] = []
  let streams = 0
  const client: any = {
    info: { state: 'connected' }, session: { node_id: 'T' }, on: (f: any) => { cb = f }, onState: () => () => {},
    request: async (m: string) => {
      calls.push(m)
      if (m === 'chat.stream') {
        if (!streams++) throw Object.assign(new Error('lost'), { code: 'timeout' })
        return { message_id: cmid, session_id: sid, duplicate: true, queued: true, delivery: 'queue' }
      }
      return new Promise((r) => pending.push({ m, r }))
    },
  }
  const store = new ChatStore(client)
  const ev = (event: string, p: any = {}) => cb({ type: 'event', event, payload: { session_id: sid, ...p }, seq: 0, ts_ms: Date.now() })
  const state = () => ({ queue: store.get(sid).queue.map((x: any) => x.message_id), messages: store.get(sid).messages.map((x: any) => x.message_id), activity: store.busy(sid), streaming: store.get(sid).streaming })
  const answer = (m: string, v: any, which = 0) => {
    const idx = pending.map((x, i) => (x.m === m ? i : -1)).filter((i) => i >= 0)[which]
    assert.ok(idx !== undefined, `missing pending ${m}#${which}`)
    const [item] = pending.splice(idx, 1)
    item.r(v)
  }
  const count = (m: string) => pending.filter((x) => x.m === m).length
  const start = async () => {
    const init = store.load(sid)
    answer('chat.history', { messages: [], queue: [], has_more: false })
    await init
    ev('agent.status', { activity: 'working' })
    await store.send(sid, text, false, undefined, undefined, undefined, undefined, 'chat.stream', cmid).catch(() => {})
    const p = store.queueRetry(sid, store.get(sid).queue[0].message_id)
    await tick()
    return { p }
  }
  return { ev, store, state, start, answer, count, pending }
}

test('R4-15 late H1 history cannot resurrect old queue or wipe H2 terminal answer', async () => {
  const { start, ev, answer, count, state } = harness()
  const { p } = await start()
  ev('delta.message_start', { role: 'user', message_id: cmid, text, queued: true })
  ev('delta.message_start', { role: 'user', message_id: cmid, text, dequeued: true })
  ev('delta.turn_done', { status: 'done' })
  ev('agent.status', { activity: 'idle' })
  await tick()
  assert.equal(count('chat.history'), 2, 'duplicate H1 + turn_done H2')
  answer('chat.history', hNew, 1) // H2 returns first
  await tick()
  assert.deepEqual(state().messages, [cmid, 'ans'])
  assert.deepEqual(state().queue, [])
  answer('chat.history', hOld, 0) // H1 returns late; loadSeq makes it stale
  await tick()
  await p
  await tick()
  assert.deepEqual(state().messages, [cmid, 'ans'])
  assert.deepEqual(state().queue, [])
})

test('R4-15 other-session status does not invalidate main idle; needs_approval -> working follows Core', async () => {
  for (const mode of ['other session status', 'needs_approval to working']) {
    const { start, ev, answer, state } = harness()
    const { p } = await start()
    if (mode === 'needs_approval to working') ev('agent.status', { activity: 'needs_approval' })
    answer('chat.history', hNew, 0)
    await tick()
    if (mode === 'other session status') ev('agent.status', { session_id: 'side-2', activity: 'working' })
    answer('sessions.list', status(mode === 'needs_approval to working' ? 'working' : 'idle'), 0)
    await p
    await tick()
    assert.deepEqual(state().messages, [cmid, 'ans'], mode)
    assert.deepEqual(state().queue, [], mode)
    assert.equal(state().activity, mode === 'needs_approval to working' ? 'working' : 'idle', mode)
  }
})

test('R4-15 dequeue and idle during H1 history request are preserved (old snapshot queue not written)', async () => {
  const { start, ev, answer, count, state } = harness()
  const { p } = await start()
  ev('delta.message_start', { role: 'user', message_id: cmid, text, dequeued: true })
  ev('chat.queue.updated', { items: [] })
  ev('agent.status', { activity: 'idle' })
  answer('chat.history', hOld, 0)
  await tick()
  if (count('sessions.list') > 0) answer('sessions.list', status('idle'), 0)
  await p
  await tick()
  assert.deepEqual(state().queue, [])
  assert.equal(state().activity, 'idle')
})


test('R4-15 queued/dequeued events during H1 keep the user message and clear stale local queue', async () => {
  for (const withQueued of [true, false]) {
    const { start, ev, answer, count, state } = harness()
    const { p } = await start()
    if (withQueued) ev('delta.message_start', { role: 'user', message_id: cmid, text, queued: true })
    ev('delta.message_start', { role: 'user', message_id: cmid, text, dequeued: true })
    ev('chat.queue.updated', { items: [] })
    ev('agent.status', { activity: 'idle' })
    answer('chat.history', hOld, 0)
    await tick()
    if (count('sessions.list') > 0) answer('sessions.list', status('idle'), 0)
    await p
    await tick()
    assert.deepEqual(state().queue, [], `withQueued=${withQueued}`)
    assert.ok(state().messages.includes(cmid), `dequeued user message must survive stale H1: ${JSON.stringify(state())}`)
    assert.equal(state().activity, 'idle')
  }
})

test('R4-15 approval event during H1 still queries authoritative sessions.list and applies working', async () => {
  const { start, ev, answer, state, store } = harness()
  const { p } = await start()
  ev('agent.status', { activity: 'needs_approval' })
  answer('chat.history', hNew, 0)
  await tick()
  assert.equal(state().queue.length, 0, JSON.stringify({ state: state(), rawQueue: store.get(sid).queue }))
  answer('sessions.list', status('working'), 0)
  await p
  await tick()
  assert.deepEqual(state().messages, [cmid, 'ans'])
  assert.deepEqual(state().queue, [])
  assert.equal(state().activity, 'working')
})
