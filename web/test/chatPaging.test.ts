// 干什么：0.3.9.1 冒烟 A8 的 web 部分：chat.history 一页不满 50 条不再判到顶（以 Core 的 has_more 为准，旧 Core 拉空才算到顶）；
//   审批卡按时间插回消息之间，没有 message_id 的旧卡不再堆在末尾。
// 怎么跑（web/ 下）：npx rolldown test/chatPaging.test.ts --file /tmp/chatPaging.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/chatPaging.test.mjs
// 需要：web/node_modules；不连 Core，用假 client。
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ChatStore, MAIN } from '../src/lib/chat'
import { anchorApprovals } from '../src/lib/approvalAnchor'

const T = 1_794_312_000_000
const msg = (id: string, at: number, role = 'assistant') => ({ message_id: id, role, text: id, presentations: [], created_at: T + at })

function make(history: (p: any) => any) {
  localStorage.removeItem('pam.main_session')
  const c: any = {
    on: () => {}, onState: () => () => {}, info: { state: 'connected' }, session: { node_id: 'n', access_token: 'pat' },
    request: async (m: string, p: any) => (m === 'chat.history' ? history(p) : m === 'sessions.list' ? { sessions: [] } : m === 'approvals.list' ? { approvals: [] } : {}),
  }
  return new ChatStore(c)
}

test('Core 回 has_more：一页只有几条也接着往前翻，has_more=false 才到顶', async () => {
  const store = make((p) => (p.before ? { messages: [msg('m0', 1000)], has_more: false } : { messages: [msg('m1', 2000), msg('m2', 3000)], has_more: true }))
  await store.load(MAIN)
  assert.equal(store.get(MAIN).hasMore, true, '一页 2 条，但 Core 说还有更早的')
  await store.load(MAIN, 'm1')
  assert.deepEqual(store.get(MAIN).messages.map((m) => m.message_id), ['m0', 'm1', 'm2'])
  assert.equal(store.get(MAIN).hasMore, false)
})

test('旧 Core（不带 has_more）：不满一页不算到顶，往前拉空或拉回来的全是已有的才算', async () => {
  let older: any[] = [msg('m0', 1000)]
  const store = make((p) => ({ messages: p.before ? older : [msg('m1', 2000), msg('m2', 3000)] }))
  await store.load(MAIN)
  assert.equal(store.get(MAIN).hasMore, true)
  await store.load(MAIN, 'm1')
  assert.equal(store.get(MAIN).hasMore, true)
  older = [msg('m0', 1000)] // 重复的：没长出新消息
  await store.load(MAIN, 'm0')
  assert.equal(store.get(MAIN).hasMore, false)
  assert.deepEqual(store.get(MAIN).messages.map((m) => m.message_id), ['m0', 'm1', 'm2'], '重复的不再插一遍')
  older = []
  const s2 = make((p) => ({ messages: p.before ? [] : [msg('x', 1)] }))
  await s2.load('side_a'); await s2.load('side_a', 'x')
  assert.equal(s2.get('side_a').hasMore, false, '拉空就到顶')
  const s3 = make(() => ({ messages: [] }))
  await s3.load(MAIN)
  assert.equal(s3.get(MAIN).hasMore, false, '空会话不显示往前翻')
})

test('审批卡：没有 message_id 的按时间插回消息之间；比显示的都早的已决定卡到顶才放最前，没到顶不画；待批的放末尾', () => {
  const ms = [msg('u1', 1000, 'user'), msg('a1', 2000), msg('u2', 5000, 'user'), msg('a2', 6000)] as any[]
  const card = (id: string, at: number, status = 'approved', message_id: string | null = null) => ({ approval_id: id, kind: 'send', card: { kind: 'send' }, status, created_at: T + at, message_id }) as any
  const cards = [card('cron', 3000), card('old', 500), card('pend', 400, 'pending'), card('hit', 9000, 'denied', 'a1'), card('miss', 5500, 'approved', 'msg_tool_step')]
  const r = anchorApprovals(ms, ms, cards, true)
  assert.deepEqual(r.by.get('a1')?.map((a) => a.approval_id), ['cron', 'hit'], '定时任务发的卡（无 message_id）挂到它之前最近一条消息后，不再堆到末尾')
  assert.deepEqual(r.by.get('u2')?.map((a) => a.approval_id), ['miss'], 'message_id 是没正文的工具步：按时间挂')
  assert.deepEqual(r.head.map((a) => a.approval_id), ['old'])
  assert.deepEqual(r.tail.map((a) => a.approval_id), ['pend'])
  const notTop = anchorApprovals(ms, ms, cards, false)
  assert.deepEqual(notTop.head, [], '没翻到顶：更早的旧卡先不画，翻到那里再出现')
  assert.deepEqual(notTop.tail.map((a) => a.approval_id), ['pend'])
  const secs = anchorApprovals(ms, ms, [{ ...card('s', 0), created_at: (T + 3000) / 1000 }], true) // 秒级时间戳也认
  assert.deepEqual(secs.by.get('a1')?.map((a) => a.approval_id), ['s'])
})
