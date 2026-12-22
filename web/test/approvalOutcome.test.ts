// 干什么：审批卡状态行接上批准后的结果（已发出 / 已付 / 没付成：原因 / 结果不明），喊停 / 归档作废的写「已作废」不写「已过期」（T-184）。
// 怎么跑：web/node_modules/.bin/rolldown web/test/approvalOutcome.test.ts --file /tmp/pam-approvalOutcome.test.cjs --platform node --format cjs && node --test /tmp/pam-approvalOutcome.test.cjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { withOutcome } from '../src/lib/approvalOutcome'
import type { Approval } from '../src/lib/types'

const a = (over: Partial<Approval>): Approval => ({ approval_id: 'apr_1', kind: 'send', status: 'approved', card: { kind: 'send', channel: 'email' }, ...over } as Approval)
const ok = { icon: 'check', text: '已批准' }

test('批准后的结果接在后面；失败换叉、不明换钟', () => {
  assert.deepEqual(withOutcome(a({ outcome: { state: 'sent', label: '已发出' } }), ok), { icon: 'check', text: '已批准 · 已发出' })
  assert.deepEqual(withOutcome(a({ outcome: { state: 'unpaid', label: '没付成：余额不足' } }), ok), { icon: 'close', text: '已批准 · 没付成：余额不足' })
  assert.deepEqual(withOutcome(a({ outcome: { state: 'unknown', label: '结果不明，可能已经生效' } }), ok), { icon: 'clock', text: '已批准 · 结果不明，可能已经生效' })
  assert.deepEqual(withOutcome(a({}), ok), ok)
})

test('作废的卡整句换掉「已过期」；自然过期照旧', () => {
  const expired = { icon: 'clock', text: '已过期，没有发送。' }
  assert.deepEqual(withOutcome(a({ status: 'timed_out', outcome: { state: 'voided', via: 'stopped', label: '已作废：停下了，没有执行' } }), expired),
    { icon: 'close', text: '已作废：停下了，没有执行' })
  assert.deepEqual(withOutcome(a({ status: 'timed_out' }), expired), expired)
  assert.equal(withOutcome(a({ status: 'pending', outcome: { state: 'sent', label: '已发出' } }), null), null)
})
