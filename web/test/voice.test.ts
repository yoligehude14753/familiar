// 干什么：输入栏麦克风怎么显示的单测（回复中也可用 T-390；Core 下模型时显示进度）。
// 怎么跑（web/ 下）：npx rolldown test/voice.test.ts --file /tmp/voice.test.mjs --platform node && node --test /tmp/voice.test.mjs
// 需要：web/node_modules；不依赖 React、Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { micState } from '../src/lib/voice'

test('本机语音输入：没有可用引擎或模块关着就不放麦克风；缺权限灰掉；其余按识别阶段', () => {
  const b = { moduleOn: true, hasEngine: true, blocked: false, phase: 'idle' as const }
  assert.equal(micState({ ...b, moduleOn: false }), 'hidden')
  assert.equal(micState({ ...b, hasEngine: false }), 'hidden')
  assert.equal(micState({ ...b, hasEngine: false, blocked: true }), 'hidden')
  assert.equal(micState({ ...b, blocked: true }), 'off')
  assert.equal(micState(b), 'ready')
  assert.equal(micState({ ...b, phase: 'listening' }), 'listening')
  assert.equal(micState({ ...b, phase: 'starting' }), 'listening')
  assert.equal(micState({ ...b, phase: 'stopping' }), 'finishing')
  assert.equal(micState({ ...b, phase: 'preparing' }), 'preparing')
  assert.equal(micState({ ...b, phase: 'starting', downloading: true }), 'preparing')
})
