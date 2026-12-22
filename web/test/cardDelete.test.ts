// 干什么：聊天里删一张卡（用户 11-12「卡片类消息没有删除键」）：走 messages.delete 带 presentation_id，本地只拿掉这张；
// Core 说整条删了（气泡删空）就移除整条；别的端删的（presentation.deleted）也拿掉。哪些卡能单删由 Core 的 menu 定（cardMenu.test.ts），不在这里。
// 怎么跑（web/ 下）：npx rolldown test/cardDelete.test.ts --file /tmp/cardDelete.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/cardDelete.test.mjs
// 需要：web/node_modules；不连 Core，用假 client。
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ChatStore } from '../src/lib/chat'
import { canDeleteMsg } from '../src/lib/reactions'

function make(reply: (m: string, p: any) => any = () => ({ ok: true })) {
  let fn: (e: any) => void = () => {}
  const calls: { m: string; p: any }[] = []
  const c: any = {
    on: (f: any) => { fn = f }, onState: () => () => {}, info: { state: 'connected' }, session: { node_id: 'n', access_token: 'pat' },
    request: async (m: string, p: any) => { calls.push({ m, p }); return reply(m, p) },
    bulkUrl: (p: string) => 'http://core' + p,
  }
  const store = new ChatStore(c)
  ;(store as any).touch('s1', (s: any) => {
    s.messages.push({ message_id: 'a1', role: 'assistant', text: '做好了', created_at: 1,
      presentations: [{ presentation_id: 'wgt_a', kind: 'file', data: {} }, { presentation_id: 'wgt_b', kind: 'letter', data: {} }] })
  })
  return { store, calls, ev: (event: string, payload: any) => fn({ type: 'event', event, payload, seq: 0, ts_ms: Date.now() }) }
}

const pids = (store: ChatStore) => store.get('s1').messages.find((m) => m.message_id === 'a1')?.presentations.map((p) => p.presentation_id)

test('删一张卡：同一个 messages.delete 带 presentation_id，本地只拿掉这张', async () => {
  const { store, calls } = make()
  await store.deleteCards('a1', ['wgt_a'])
  assert.deepEqual(calls.filter((x) => x.m === 'messages.delete').map((x) => x.p), [{ message_id: 'a1', presentation_id: 'wgt_a' }])
  assert.deepEqual(pids(store), ['wgt_b'])
  assert.equal(store.isDeleted('a1'), false)
})

test('Core 回 message_deleted：气泡删空了，整条移除', async () => {
  const { store } = make(() => ({ ok: true, message_deleted: true }))
  await store.deleteCards('a1', ['wgt_a'])
  assert.equal(pids(store), undefined)
  assert.equal(store.isDeleted('a1'), true)
})

test('别的端删的：presentation.deleted 只拿掉那张卡', () => {
  const { store, ev } = make()
  ev('presentation.deleted', { session_id: 's1', message_id: 'a1', presentation_id: 'wgt_b' })
  assert.deepEqual(pids(store), ['wgt_a'])
})

test('挂了选项卡的消息：普通回合的不能删，主动消息的能删', () => {
  const base = { stable: true, body: '你提过的事', option: true }
  assert.equal(canDeleteMsg(base), false)
  assert.equal(canDeleteMsg({ ...base, proactive: true }), true)
  assert.equal(canDeleteMsg({ ...base, proactive: true, streaming: true }), false)
  assert.equal(canDeleteMsg({ ...base, proactive: true, body: '' }), false)
})
