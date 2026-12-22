// 干什么：连上之前先说的话（lib/firstSend）：排队、多句按行接起来、只取走一次；没发的字放进主聊天草稿；按时段的问候。
// 怎么跑：web/test/run_all.sh firstSend
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { greeting, keepDraft, queueFirst, queuedFirst, savedDraft, takeFirst } from '../src/lib/firstSend'

const mem = () => {
  const m = new Map<string, string>()
  return { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => { m.set(k, v) }, removeItem: (k: string) => { m.delete(k) }, m }
}

test('排队：空白不排；连发两句按行接成一条；取走后就没有了', () => {
  const s = mem()
  assert.equal(queueFirst('   ', s), '')
  assert.equal(queuedFirst(s), '')
  assert.equal(queueFirst(' 帮我看看今天有什么事 ', s), '帮我看看今天有什么事')
  assert.equal(queueFirst('顺便查一下天气', s), '帮我看看今天有什么事\n顺便查一下天气')
  assert.equal(takeFirst(s), '帮我看看今天有什么事\n顺便查一下天气')
  assert.equal(takeFirst(s), '')
})

test('没发的字：写进主聊天输入框的草稿键，清空就删掉', () => {
  const s = mem()
  keepDraft('写到一半', s)
  assert.equal(s.m.get('pam.draft.__main__'), '写到一半')
  assert.equal(savedDraft(s), '写到一半')
  keepDraft('', s)
  assert.equal(s.m.has('pam.draft.__main__'), false)
})

test('存储不可用（隐私模式）时不抛错', () => {
  const bad = { getItem: () => { throw new Error('x') }, setItem: () => { throw new Error('x') }, removeItem: () => { throw new Error('x') } }
  assert.equal(queueFirst('你好', bad), '你好')
  assert.equal(queuedFirst(bad), '')
  assert.equal(takeFirst(bad), '')
  keepDraft('a', bad)
  assert.equal(savedDraft(null), '')
})

test('问候按时段', () => {
  const tr = (x: string) => x
  assert.deepEqual([2, 6, 12, 15, 21].map((h) => greeting(h, tr)), ['夜深了', '早上好', '中午好', '下午好', '晚上好'])
})
