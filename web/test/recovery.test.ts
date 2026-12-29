// 干什么：换库待决恢复（Core 新加的 data.recovery.status / data.recovery.decide）：两条路说清楚（保留现在的数据 / 用这份备份恢复）、
//   二次确认的后果（备份之后的变化会丢掉）、decide 一定带 confirm + choice + verify；面板在 pending 非空时出现，没有待决时什么也不显示。
//   顺手回归：forget_pending 已不再由 Core 返回，页面上也不再读它（留着可选字段不报错）。
// 怎么跑（web/ 下）：npx rolldown test/recovery.test.ts --file /tmp/recovery.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/recovery.test.mjs
// 需要：web/node_modules；服务端渲染 + 假 client，不连 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { CoreCtx } from '../src/lib/core'
import { RecoveryPanel } from '../src/pages/DataControls'
import { dataOpError, recoveryActions, recoveryChoiceLabel, recoveryConfirm, recoveryDecideParams, recoveryHeldLine, recoveryWhat, type RecoveryStatus } from '../src/lib/dataOps'

const core = { info: { state: 'connected' }, on: undefined, onState: () => () => {}, request: async () => ({}) } as any
const render = (st: RecoveryStatus) => renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, h(RecoveryPanel, { st })))
const textOf = (html: string) => html.replace(/<[^>]*>/g, '')
const buttons = (html: string) => [...html.matchAll(/<button[^>]*>([^<]*)<\/button>/g)].map((m) => m[1])

const backup = { backup_id: 'bak_9', name: 'bak_9.zip', size: 3 * 1048576, created_at: Date.UTC(2026, 10, 2, 9, 30) }
const pending: RecoveryStatus = {
  pending: { legacy: true, op: 'import', phase: 'applying', why: 'legacy_ambiguous', backup_id: 'bak_9' },
  held: { workspace: 'recover:legacy', memory: 'recover:legacy' },
  backup,
}

test('为什么有这块面板：旧版记录无法确认恢复进度 Core 不自己回退（怕丢掉取消之后又收下的东西）', () => {
  const legacy = recoveryWhat(pending.pending!)
  assert.match(legacy, /旧版记录无法确认恢复进度/)
  assert.match(legacy, /请选择要保留的数据/) // 不跟用户说「Core 已经替你选好了」
  assert.match(recoveryWhat({ why: 'rollback_failed', phase: 'applying' }), /也没能还原/)
  assert.match(recoveryWhat({ phase: 'committed' }), /已恢复数据，尚未清理临时文件/) // 阶段说人话，不出现 committed
  assert.equal(recoveryWhat({}), '请选择要保留的数据。')
})

test('待决期间写入口关着：说清只能查看，不摆 Core 内部的资源名', () => {
  assert.match(recoveryHeldLine(pending.held)!, /只能查看/)
  assert.doesNotMatch(recoveryHeldLine(pending.held)!, /workspace|recover:legacy/)
  assert.equal(recoveryHeldLine({}), null)
  assert.equal(recoveryHeldLine(null), null)
})

test('两条路：有备份就能二选一；没备份只能保留现在的数据', () => {
  assert.deepEqual(recoveryActions(pending), ['keep_current', 'restore_backup'])
  const onlyId: RecoveryStatus = { pending: { backup_id: 'bak_9' }, backup: null }
  assert.deepEqual(recoveryActions(onlyId), ['keep_current', 'restore_backup']) // 备份列表里查不到也能用残留里记的那份
  assert.deepEqual(recoveryActions({ pending: { legacy: true }, backup: null }), ['keep_current'])
  assert.equal(recoveryChoiceLabel('keep_current'), '保留现在的数据')
  assert.equal(recoveryChoiceLabel('restore_backup'), '用这份备份恢复')
})

test('二次确认：各说各的后果，按钮用同一句话', () => {
  const keep = recoveryConfirm(pending, 'keep_current')
  assert.equal(keep.title, '保留现在的数据？')
  assert.equal(keep.ok, '保留现在的数据')
  assert.match(keep.body.join(''), /保留现有数据和恢复前的备份/)
  const restore = recoveryConfirm(pending, 'restore_backup')
  assert.equal(restore.title, '用这份备份恢复？')
  assert.equal(restore.ok, '用这份备份恢复')
  const body = restore.body.join('')
  assert.match(body, /备份之后的变化会丢掉/) // 破坏性后果必须先说
  assert.match(body, /2026/)
  assert.match(body, /自动备份当前数据/)
  // 没有备份对象时不说具体时间，也不编一个
  assert.doesNotMatch(recoveryConfirm({ pending: { backup_id: 'bak_9' }, backup: null }, 'restore_backup').body.join(''), /2026/)
})

test('decide 的参数：confirm 一定是 true，choice 二选一，verify 原样带上', () => {
  assert.deepEqual(recoveryDecideParams('keep_current', { passphrase: 'pw' }), { confirm: true, choice: 'keep_current', verify: { passphrase: 'pw' } })
  assert.deepEqual(recoveryDecideParams('restore_backup', {}), { confirm: true, choice: 'restore_backup', verify: {} })
})

test('待决期间的写操作被关着：recovery_pending 有自己的说法，不是笼统的「再试一次」', () => {
  assert.match(dataOpError({ code: 'recovery_pending' }, '兜底'), /保留现在的数据/)
  assert.equal(dataOpError({ code: 'other' }, '兜底'), '兜底')
})

test('面板：待决时出现，两条路都在，备份和时间写清；二次确认要先点才出', () => {
  const html = render(pending)
  const t = textOf(html)
  for (const s of ['上次数据恢复没有完成', '旧版记录无法确认恢复进度', '只能查看', '可以回到的备份', '3 MB', '2026']) assert.ok(t.includes(s), `缺「${s}」`)
  assert.deepEqual(buttons(html), ['保留现在的数据', '用这份备份恢复'])
  assert.doesNotMatch(t, /备份之后的变化会丢掉/) // 点之前不弹二次确认
})

test('面板：没有能用的备份时只给一条路，并说明只能保留现在的数据', () => {
  const html = render({ pending: { why: 'rollback_failed' }, held: {}, backup: null })
  const t = textOf(html)
  assert.ok(t.includes('没有能用的备份'))
  assert.deepEqual(buttons(html), ['保留现在的数据'])
})

test('面板：没有待决残留时不占位置（pending 为 null）', () => {
  assert.equal(render({ pending: null, held: {}, backup: null }), '')
})
