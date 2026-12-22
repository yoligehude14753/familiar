// 干什么：重连后审批通知按 Core 的待批列表对账（S10-F1）：本地挂着 ap:a1、ap:a2，列表只剩 a2 待批 → 撤掉 ap:a1，ap:a2 留着；
// 不补弹时也照样撤；列表里已决定的卡不算待批。
// 怎么跑（仓库根）：web/test/run_all.sh approvalNotifyReconcile
// 需要：web/node_modules；不连 Core，用假 Notification 记录弹出和撤掉。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { reconcileApprovals } from '../src/lib/notifyPrefs'

const popped: string[] = []
const closed: string[] = []
const g = globalThis as any
g.Notification = class {
  static permission = 'granted'; onclick: any; onclose: any; tag: string
  constructor(_title: string, o: any) { this.tag = o.tag; popped.push(o.tag) }
  close() { closed.push(this.tag); this.onclose?.() }
}
g.document.hasFocus = () => false
g.focus ??= () => {}

const card = (approval_id: string, status = 'pending') => ({ approval_id, status, session_id: 'main', notify: { title: '要你批准', body: approval_id } })

test('reconcileApprovals_closes_missing_notifications：不在待批里的 ap:* 撤掉，还在等的留着', () => {
  reconcileApprovals([card('a1'), card('a2')], true)
  assert.deepEqual(popped, ['ap:a1', 'ap:a2'])
  const gone = reconcileApprovals([card('a2')], false)
  assert.deepEqual(gone, ['a1'])
  assert.deepEqual(closed, ['ap:a1'])
})

test('列表里已决定的卡不算待批，照样撤；没挂着的不重复撤', () => {
  closed.length = 0
  const gone = reconcileApprovals([card('a2', 'approved')], false)
  assert.deepEqual(gone, ['a2'])
  assert.deepEqual(closed, ['ap:a2'])
  assert.deepEqual(reconcileApprovals([], false), [])
})
