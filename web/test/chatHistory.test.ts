// 干什么：聊天会话表的历史重拉：会话删除事件 / chat.history 回 not_found 后从表里去掉，重连只重拉主聊天、打开着的和还在回复的会话，回复中的会话重连后不丢字。
// 怎么跑（web/ 下）：npx rolldown test/chatHistory.test.ts --file /tmp/chatHistory.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/chatHistory.test.mjs
// 需要：web/node_modules；不连 Core，用假 client。
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ChatStore, DRAFT, MAIN, loadErrAfter, loadErrHere, type LoadErr } from '../src/lib/chat'
import { CoreError } from '../src/lib/client'

const msg = (id: string, text: string, extra: any = {}) => ({ message_id: id, role: 'assistant', text, presentations: [], created_at: 1, ...extra })

function make(history: (sid: string | null) => any = () => ({ messages: [] })) {
  localStorage.removeItem('pam.main_session')
  let fn: (e: any) => void = () => {}
  const calls: { m: string; p: any }[] = []
  const c: any = {
    on: (f: any) => { fn = f }, onState: () => () => {}, info: { state: 'connected' }, session: { node_id: 'n', access_token: 'pat' },
    request: async (m: string, p: any) => {
      calls.push({ m, p })
      if (m === 'chat.history') { const r = history(p.session_id); if (r instanceof Error) throw r; return r }
      if (m === 'sessions.list') return { sessions: [] }
      if (m === 'approvals.list') return { approvals: [] }
      return {}
    },
  }
  const store = new ChatStore(c)
  const ev = (event: string, payload: any, seq = 0) => fn({ type: 'event', event, payload, seq, ts_ms: Date.now() })
  const histories = () => calls.filter((x) => x.m === 'chat.history').map((x) => x.p.session_id)
  return { store, calls, ev, histories }
}
const flush = () => new Promise((r) => setTimeout(r, 0))

test('sessions.updated deleted：会话从表里去掉，迟到的事件不再放回去，重连不再拉它的历史', async () => {
  const { store, ev, histories, calls } = make()
  await store.load('side_a')
  assert.ok(store.sessions.has('side_a'))
  ev('sessions.updated', { session_id: 'side_a', change: 'deleted' })
  assert.equal(store.sessions.has('side_a'), false)
  ev('agent.status', { session_id: 'side_a', activity: 'idle', background: 0 })
  ev('delta.turn_done', { session_id: 'side_a', status: 'cancelled' })
  store.get('side_a') // 页面渲染时取一次也不入表
  assert.equal(store.sessions.has('side_a'), false)
  calls.length = 0
  ev('_connected', { active_streams: [], status: [] })
  await flush()
  assert.deepEqual(histories(), [])
  await assert.rejects(store.load('side_a'), (e: any) => e.code === 'not_found')
  assert.deepEqual(histories(), [], '已删的会话不再发 chat.history')
})

test('其他 change（renamed / message）不删会话', async () => {
  const { store, ev } = make()
  await store.load('side_a')
  ev('sessions.updated', { session_id: 'side_a', change: 'renamed', title: 't' })
  ev('sessions.updated', { session_id: 'side_a', change: 'message' })
  assert.ok(store.sessions.has('side_a'))
})

test('chat.history 回 not_found：从表里去掉，下次重连不再拉；主聊天不受影响', async () => {
  let gone = false
  const { store, ev, histories, calls } = make((sid) => (sid === 'side_x' && gone ? new CoreError('not_found') : { messages: [] }))
  await store.load('side_x'); await store.load(MAIN)
  store.setActive('side_x')
  gone = true
  ev('_connected', { active_streams: [], status: [] })
  await flush()
  assert.equal(store.sessions.has('side_x'), false)
  assert.ok(store.sessions.has(MAIN))
  calls.length = 0
  ev('_connected', { active_streams: [], status: [] })
  await flush()
  assert.deepEqual(histories(), [null], '第二次重连只拉主聊天')
})

test('主聊天的 chat.history 出错不会被当成已删', async () => {
  let fail = false
  const { store, histories } = make(() => (fail ? new CoreError('not_found') : { messages: [] }))
  await store.load(MAIN)
  fail = true
  await assert.rejects(store.load(MAIN))
  assert.ok(store.sessions.has(MAIN))
  fail = false
  await store.load(MAIN)
  assert.equal(histories().length, 3, '之后照常能拉')
})

test('重连：只重拉主聊天和打开着的会话，其余标成未加载，打开时再拉', async () => {
  const { store, ev, histories, calls } = make((sid) => ({ messages: [msg(`${sid ?? 'main'}_1`, 'hi')] }))
  for (const s of [MAIN, 'side_1', 'side_2', 'side_3']) await store.load(s)
  store.setActive('side_2')
  calls.length = 0
  ev('_connected', { active_streams: [], status: [] })
  await flush()
  assert.deepEqual(histories().sort(), [null, 'side_2'].sort())
  assert.equal(store.get('side_1').loaded, false)
  assert.equal(store.get('side_3').loaded, false)
  assert.equal(store.get('side_1').messages.length, 1, '未加载的会话保留原来的消息，打开前不白屏')
  store.setActive(null)
  calls.length = 0
  ev('_connected', { active_streams: [], status: [] })
  await flush()
  assert.deepEqual(histories(), [null], '离开聊天页后只拉主聊天')
})

test('重连：旧 Core（hello_ok 不带 status）本地还在流式的会话也重拉', async () => {
  const { store, ev, histories, calls } = make()
  await store.load('side_s'); await store.load('side_idle')
  ev('delta.message_start', { session_id: 'side_s', message_id: 'a1', role: 'assistant' })
  calls.length = 0
  ev('_connected', { active_streams: [] })
  await flush()
  assert.ok(histories().includes('side_s'))
  assert.ok(!histories().includes('side_idle'))
})

test('新旁聊草稿页：不取历史、一进来就算加载完；前一个会话迟到的失败不算到草稿页和别的会话头上', async () => {
  const { store, histories } = make()
  await store.load(DRAFT)
  assert.deepEqual(histories(), [])
  assert.equal(store.get(DRAFT).loaded, true)

  let e: LoadErr = { sid: 'side_a', n: 0 }
  e = loadErrAfter(e, 'side_a', false)
  assert.equal(loadErrHere(e, 'side_a'), 1)
  assert.equal(loadErrHere(e, DRAFT), 0)
  assert.equal(loadErrHere(e, 'side_b'), 0)
  e = loadErrAfter(e, 'side_b', false)
  assert.equal(loadErrHere(e, 'side_b'), 1, '换了会话从 1 数起')
  e = loadErrAfter(e, 'side_b', false)
  assert.equal(loadErrHere(e, 'side_b'), 2)
  assert.equal(loadErrHere(loadErrAfter(e, 'side_b', true), 'side_b'), 0)
  assert.equal(loadErrHere({ sid: DRAFT, n: 3 }, DRAFT), 0, '草稿页没有历史可拉')
})
