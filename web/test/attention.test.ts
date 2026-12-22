// 干什么：已读判定用的「用户真在看」（bugs-0.3.9.3 MN1）——macOS 壳推来的窗口状态优先，浏览器里看 visibilityState + hasFocus。
// 怎么跑（web/ 下）：npx rolldown test/attention.test.ts --file /tmp/attention.test.mjs --platform node && node --test /tmp/attention.test.mjs
// 需要：web/node_modules；纯函数，不连 Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { attending } from '../src/lib/attention'

const doc = (visibilityState: string, focus: boolean) => ({ visibilityState, hasFocus: () => focus })

test('壳推来的状态优先：窗口被挡住时页面仍报 visible + 有焦点，也算没在看', () => {
  assert.equal(attending({ win: { __pamAttention: false }, doc: doc('visible', true) }), false)
  assert.equal(attending({ win: { __pamAttention: true }, doc: doc('visible', true) }), true)
  assert.equal(attending({ win: { __pamAttention: true }, doc: doc('hidden', false) }), true)
})

test('浏览器（壳没推过）：可见且有焦点才算在看', () => {
  assert.equal(attending({ win: {}, doc: doc('visible', true) }), true)
  assert.equal(attending({ win: {}, doc: doc('visible', false) }), false)
  assert.equal(attending({ win: {}, doc: doc('hidden', true) }), false)
  assert.equal(attending({ win: { __pamAttention: 'yes' }, doc: doc('visible', false) }), false)
})

test('没有 document（非浏览器环境）算没在看', () => {
  assert.equal(attending({ win: undefined, doc: undefined }), false)
})
