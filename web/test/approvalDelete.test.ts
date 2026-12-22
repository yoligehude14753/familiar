// 干什么：聊天里删已结束的审批卡（用户 11-16「已作废的付款卡删不掉」）：approvals.delete；待批的不给删并说明原因；
// 删了之后迟到的事件 / 重新拉列表不把它画回来；别的端删的（approval.deleted）也整张拿掉。
// 怎么跑（web/ 下）：npx rolldown test/approvalDelete.test.ts --file /tmp/approvalDelete.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/approvalDelete.test.mjs
// 需要：web/node_modules；不连 Core，用假 client。
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ChatStore } from '../src/lib/chat'
import { menuError } from '../src/lib/cardMenu'

const card = (id: string, status: string, extra: any = {}) => ({ approval_id: id, status, kind: 'payment', session_id: 'main', created_at: 1, card: { kind: 'payment', merchant: 'x' }, ...extra })

function make(reply: (m: string, p: any) => any = () => ({ ok: true })) {
  let fn: (e: any) => void = () => {}
  const calls: { m: string; p: any }[] = []
  const c: any = {
    on: (f: any) => { fn = f }, onState: () => () => {}, info: { state: 'connected' }, session: { node_id: 'n', access_token: 'pat' },
    request: async (m: string, p: any) => { calls.push({ m, p }); return reply(m, p) },
    bulkUrl: (p: string) => 'http://core' + p,
  }
  const store = new ChatStore(c)
  const ev = (event: string, payload: any) => fn({ type: 'event', event, payload, seq: 0, ts_ms: Date.now() })
  ev('approval.decided', card('apr_void', 'timed_out'))
  ev('approval.requested', card('apr_wait', 'pending'))
  return { store, calls, ev }
}
const ids = (store: ChatStore) => store.approvals.map((a) => a.approval_id)

test('删一张已作废的卡：approvals.delete，本地整张拿掉，别的卡不动', async () => {
  const { store, calls } = make()
  assert.deepEqual(ids(store), ['apr_void', 'apr_wait'])
  await store.deleteApproval('apr_void')
  assert.deepEqual(calls.filter((x) => x.m === 'approvals.delete').map((x) => x.p), [{ approval_id: 'apr_void' }])
  assert.deepEqual(ids(store), ['apr_wait'])
})

test('待批的卡 Core 回 pending：抛出、卡还在，提示说明原因', async () => {
  const { store } = make((m) => { if (m === 'approvals.delete') throw Object.assign(new Error('x'), { code: 'pending' }); return {} })
  await assert.rejects(store.deleteApproval('apr_wait'), (e: any) => e.code === 'pending')
  assert.deepEqual(ids(store), ['apr_void', 'apr_wait'])
  assert.match(menuError({ id: 'delete' }, 'pending'), /还在等你批准/)
  assert.match(menuError({ id: 'delete' }, 'other'), /没能删除/)
})

test('别的端已经删了（not_found）按删掉处理', async () => {
  const { store } = make((m) => { if (m === 'approvals.delete') throw Object.assign(new Error('x'), { code: 'not_found' }); return {} })
  await store.deleteApproval('apr_void')
  assert.deepEqual(ids(store), ['apr_wait'])
})

test('别的端删的：approval.deleted 整张拿掉', () => {
  const { store, ev } = make()
  ev('approval.deleted', { approval_id: 'apr_void', session_id: 'main' })
  assert.deepEqual(ids(store), ['apr_wait'])
})

test('删后不复活：迟到的 approval.decided、重新拉列表都不再画它', async () => {
  const { store, ev } = make((m) => (m === 'approvals.list' ? { approvals: [card('apr_void', 'timed_out'), card('apr_wait', 'pending')] } : { ok: true }))
  await store.deleteApproval('apr_void')
  ev('approval.decided', card('apr_void', 'timed_out', { outcome: { state: 'voided', label: '已作废' } }))
  await store.loadApprovals('main')
  assert.deepEqual(ids(store), ['apr_wait'])
})
