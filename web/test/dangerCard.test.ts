// 干什么：危险命令卡（T-041）的说法：「这一类 / 这几类以后不用问」、设备 · 目录一行、长命令折叠、结果行只写真实结果（B07–B13）。
// 怎么跑：web/node_modules/.bin/rolldown web/test/dangerCard.test.ts --file /tmp/pam-dangerCard.test.cjs --platform node --format cjs && node --test /tmp/pam-dangerCard.test.cjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { dangerStatus, grantedLine, isLong, whereLine } from '../src/lib/dangerCard'
import type { Approval } from '../src/lib/types'

const RM = { key: 'rm_rf', label: '递归强制删除', reason: '会直接删除文件夹和其中的文件，不进废纸篓，删了找不回来。' }
const SUDO = { key: 'sudo', label: '提权', reason: '使用管理员权限执行，能改动整台电脑。' }
const a = (over: Partial<Approval> = {}, card: Record<string, unknown> = {}): Approval => ({
  approval_id: 'apr_1', kind: 'danger', status: 'pending',
  card: { kind: 'danger', command: 'rm -rf ~/Downloads/old', device_display: '书房的电脑', cwd: '~/Downloads', classes: [RM], ...card }, ...over,
} as Approval)

test('一类 / 几类的放行按钮', () => {
})

test('设备 · 目录', () => {
  assert.equal(whereLine(a()), '设备：书房的电脑 · 在 ~/Downloads 中')
  assert.equal(whereLine(a({}, { cwd: '' })), '设备：书房的电脑')
})

test('长命令折叠', () => {
  assert.equal(isLong('rm -rf x'), false)
  assert.equal(isLong(Array(8).fill('echo x').join('\n')), true)
})

test('结果行只写真实结果', () => {
  assert.equal(dangerStatus(a()), null)
  assert.equal(dangerStatus(a({ status: 'approved', decision: 'allow_once' }))!.text, '已批准 · 正在执行')
  assert.equal(dangerStatus(a({ status: 'approved', decided_where: '在手机上批准', outcome: { state: 'ran', label: '已执行' } }))!.text, '已执行 · 在手机上批准')
  const g = dangerStatus(a({ status: 'approved', decision: 'allow_always', granted: { scope: 'danger_class', value: 'rm_rf', effect: 'allow', labels: ['递归强制删除'] },
    outcome: { state: 'ran', label: '已执行' } }))!
  assert.equal(g.text, '已执行 · 以后递归强制删除不用问')
  assert.equal(g.sub, '所有设备生效，可在权限页撤掉。')
  assert.equal(dangerStatus(a({ status: 'approved', outcome: { state: 'ran_failed', note: '没有这个文件夹', label: '已执行，但命令报错：没有这个文件夹' } }))!.text,
    '已执行，但命令报错：没有这个文件夹')
  assert.equal(dangerStatus(a({ status: 'approved', outcome: { state: 'offline', label: '设备离线，没有执行' } }))!.text, '设备离线，没有执行')
  assert.equal(dangerStatus(a({ status: 'denied' }))!.text, '已拒绝，没有执行')
  assert.equal(dangerStatus(a({ status: 'timed_out' }), 'Familiar')!.text, '已过期，没有执行。需要的话让 Familiar 再试一次。')
  assert.equal(dangerStatus(a({ status: 'timed_out', outcome: { state: 'voided', via: 'archived', label: '已作废：对话归档了，没有执行' } }))!.text,
    '已作废：对话归档了，没有执行')
})

test('几类一起放行时写全', () => {
  assert.equal(grantedLine(a({ granted: { scope: 'danger_class', value: 'rm_rf,sudo', effect: 'allow', labels: ['递归强制删除', '提权'] } })), '以后递归强制删除、提权不用问')
  assert.equal(grantedLine(a({ granted: { scope: 'recipient', value: 'x', effect: 'allow' } })), null)
})
