// 干什么：聊天同步的两条跨端规则，逐条跑共享用例 proto/vectors/chat-history-merge.json（mergeHistory / mergeQueue）和 chat-turn-end-note.json（turnEndNote）；
//   Android 的 ChatSyncVectorsTest 读同一份文件。另测整理中状态（delta.compaction_*）和过期页不重开流。
// 怎么跑：web/node_modules/.bin/rolldown web/test/chatSync.test.ts --file /tmp/chatSync.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/chatSync.test.mjs（从仓库根跑）
// 需要：web/node_modules；不连 Core。
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { ChatStore, mergeHistory, mergeQueue, turnEndNote, type QueueItem } from '../src/lib/chat'
import type { Message } from '../src/lib/types'

type VecMsg = { id: string; role: 'user' | 'assistant'; text?: string; streaming?: boolean; cmid?: string; failed?: boolean }
const vectors = (name: string) => JSON.parse(readFileSync(`proto/vectors/${name}.json`, 'utf8')).cases as any[]
const toMsg = (m: VecMsg): Message => ({ message_id: m.id, role: m.role, text: m.text ?? '', presentations: [], created_at: 1,
  ...(m.streaming ? { streaming: true } : {}), ...(m.cmid ? { cmid: m.cmid } : {}), ...(m.failed ? { error: '没发出去' } : {}) })

for (const c of vectors('chat-history-merge')) {
  test(`chat-history-merge / ${c.name}`, () => {
    const i = c.input
    if (i.fn === 'mergeQueue') {
      const q = (x: any): QueueItem => ({ message_id: x.id, text: x.text, ...(x.cmid ? { cmid: x.cmid } : {}), ...(x.local ? { local: true } : {}) })
      assert.deepEqual(mergeQueue(i.mine.map(q), i.core.map(q)).map((x) => x.message_id), c.expect.ids)
      return
    }
    const out = mergeHistory(i.local.map(toMsg), i.page.map(toMsg), { deleted: new Set(i.deleted ?? []) })
    assert.deepEqual(out.map((m) => m.message_id), c.expect.ids)
    for (const [id, want] of Object.entries(c.expect.streaming ?? {})) assert.equal(!!out.find((m) => m.message_id === id)?.streaming, want, id)
    for (const [id, want] of Object.entries(c.expect.text ?? {})) assert.equal(out.find((m) => m.message_id === id)?.text, want, id)
  })
}

for (const c of vectors('chat-turn-end-note')) {
  test(`chat-turn-end-note / ${c.name}`, () => {
    const i = c.input
    const msgs: Message[] = i.messages.map(toMsg)
    const wasStreaming = new Set(msgs.filter((m) => m.streaming && m.role === 'assistant').map((m) => m.message_id))
    const r = turnEndNote(msgs, { status: i.status, how: i.how, origin: i.origin }, wasStreaming, i.note ?? null)
    assert.deepEqual(r.note ? { kind: r.note.kind, after: r.note.after } : null, c.expect.note)
    const marked = Object.fromEntries(r.messages.filter((m) => m.status).map((m) => [m.message_id, m.status]))
    assert.deepEqual(marked, c.expect.status)
  })
}

function make(history: () => any) {
  localStorage.removeItem('pam.main_session')
  let fn: (e: any) => void = () => {}
  const calls: string[] = []
  const c: any = {
    on: (f: any) => { fn = f }, onState: () => () => {}, info: { state: 'connected' }, session: { node_id: 'n', access_token: 'pat' },
    request: async (m: string) => { calls.push(m); if (m === 'chat.history') return history(); return {} },
  }
  const store = new ChatStore(c)
  const ev = (event: string, payload: any) => fn({ type: 'event', event, payload, seq: 0, ts_ms: Date.now() })
  return { store, ev, calls }
}

test('compaction_started_sets_compacting / compaction_done_clears', () => {
  const { store, ev } = make(() => ({ messages: [] }))
  ev('delta.compaction_started', { session_id: 'side_a' })
  assert.equal(store.get('side_a').compacting, true)
  ev('delta.compaction_done', { session_id: 'side_a', compacted: 3 })
  assert.equal(store.get('side_a').compacting, false)
  ev('delta.compaction_started', { session_id: 'side_a' })
  ev('delta.turn_done', { session_id: 'side_a', status: 'complete' }) // 回合收尾也收起
  assert.equal(store.get('side_a').compacting, false)
})

test('过期页里标着进行中的已收口消息：合并后不再订阅快照，会话不回到进行中（r2 S08-F3）', async () => {
  let page: any = { messages: [{ message_id: 'a1', role: 'assistant', text: '完整的回复', presentations: [], created_at: 1 }] }
  const { store, calls } = make(() => page)
  await store.load('side_a')
  page = { messages: [{ message_id: 'a1', role: 'assistant', text: '', presentations: [], created_at: 1, streaming: true,
    epoch: 'e1', session_id: 'side_a', turn_id: 't1', generation: 'g1' }] }
  await store.load('side_a')
  const a1 = store.get('side_a').messages.find((m) => m.message_id === 'a1')!
  assert.equal(a1.streaming, undefined)
  assert.equal(a1.text, '完整的回复')
  assert.equal(calls.includes('chat.stream.snapshot'), false)
})
