// 干什么：「忘掉 X」预览卡和「不再记的话题」（T-097）的说法：只列有的类、结果句、过期、别的设备处理、材料不露正文、话题行带日期（C01–C15、C28–C33）。
// 怎么跑：web/node_modules/.bin/rolldown web/test/forgetCard.test.ts --file /tmp/pam-forgetCard.test.cjs --platform node --format cjs && node --test /tmp/pam-forgetCard.test.cjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { blockLine, coldLine, elsewhere, forgottenLine, itemLine, phase, statusLine, summary, topicLine, type ForgetCategory, type ForgetData } from '../src/lib/forgetCard'

const NOV3 = new Date(new Date().getFullYear(), 10, 3, 10).getTime()
const cats: ForgetCategory[] = [
  { key: 'memory', count: 3, items: [{ text: '他在准备换工作' }] },
  { key: 'chat', count: 5, items: [{ text: '帮我想想换工作的事', at: NOV3 }] },
  { key: 'material', count: 12, items: [{ text: '短信', at: NOV3 }] },
]
const d = (over: Partial<ForgetData> = {}): ForgetData => ({ plan_id: 'p1', topic: '换工作', status: 'pending', categories: cats, expires_at: Date.now() + 60_000, ...over })

test('预览一句只列有的类', () => {
  assert.equal(summary(cats), '记忆条目 3 条；聊天原话 5 条；读到的材料 12 份。')
  assert.equal(summary([cats[0], { key: 'chat', count: 0, items: [] }]), '记忆条目 3 条。')
})

test('展开后的行：聊天带日期，材料只写类别', () => {
  assert.equal(itemLine('memory', cats[0].items[0]), '他在准备换工作')
  assert.equal(itemLine('chat', cats[1].items[0]), '「帮我想想换工作的事」 · 11月3日')
  assert.equal(itemLine('material', cats[2].items[0]), '短信 · 11月3日')
})

test('卡现在是哪一屏', () => {
  assert.equal(phase(d(), null), 'pending')
  assert.equal(phase(d({ expires_at: 1 }), null), 'expired')
  assert.equal(phase(d({ status: 'not_found', categories: [] }), null), 'not_found')
  assert.equal(phase(d(), { status: 'forgotten' }), 'forgotten')
})

test('结果和状态行', () => {
  assert.equal(forgottenLine(cats), '已忘掉：记忆条目 3 条、聊天原话 5 条、读到的材料 12 份。')
  assert.equal(coldLine(new Date(new Date().getFullYear(), 10, 26).getTime()), '备份中的内容最晚会在 11月26日 删除。')
  assert.equal(blockLine('换工作', false), '以后也不再记关于「换工作」的。')
  assert.equal(blockLine('换工作', true), '已经忘掉，以后也不再记关于「换工作」的。')
  assert.equal(statusLine('not_found', '装修'), '没找到和「装修」有关的内容。')
  assert.equal(statusLine('expired', 'x'), '已过期，要忘掉的话，请重新说一次。')
  assert.equal(statusLine('cancelled', 'x'), '没有忘')
  assert.equal(statusLine('pending', 'x'), '')
})

test('别的设备处理的才写', () => {
  assert.equal(elsewhere({ status: 'forgotten', node_id: 'mac-1' }, 'web-2'), true)
  assert.equal(elsewhere({ status: 'forgotten', node_id: 'web-2' }, 'web-2'), false)
  assert.equal(elsewhere({ status: 'forgotten' }, 'web-2'), false)
})

test('不再记的话题一行', () => {
  assert.equal(topicLine({ label: '换工作', terms: ['换工作'], at: new Date(new Date().getFullYear(), 10, 12).getTime() }), '换工作 · 11月12日说的')
  assert.equal(topicLine({ label: '体检报告', terms: ['体检报告'], at: null }), '体检报告')
})
