// 干什么：心情只显示 Core 的 reaction_summary（每方表情 + 落地动画色组），端上不按 emoji 猜色组（lib/reactions.ts）。
// 怎么跑（web/ 下）：npx rolldown test/reactionSummary.test.ts --file /tmp/reactionSummary.test.mjs --platform node && node --test --test-force-exit /tmp/reactionSummary.test.mjs
// 需要：web/node_modules；纯函数，不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { assistantReaction, assistantTone, summaryOf, userReaction, userTone } from '../src/lib/reactions'
import type { Message } from '../src/lib/types'

const msg = (o: Partial<Message>) => o as Message

test('表情用 reaction_summary，色组读 reactions[].tone', () => {
  const m = msg({ reactions: [{ by: 'user', emoji: '❤️', tone: 'red' }, { by: 'assistant', emoji: '😢', tone: 'blue' }], reaction_summary: { user: '❤️', assistant: '😢' } })
  assert.equal(userReaction(m), '❤️'); assert.equal(assistantReaction(m), '😢')
  assert.equal(userTone(m), 'red'); assert.equal(assistantTone(m), 'blue')
})

test('没有摘要：表情从列表取，没有 tone 的默认 accent（不按 emoji 猜）', () => {
  const m = msg({ reactions: [{ by: 'user', emoji: '❤️' }, { by: 'assistant', emoji: '👍' }] })
  assert.equal(userReaction(m), '❤️'); assert.equal(assistantReaction(m), '👍')
  assert.equal(userTone(m), 'accent'); assert.equal(assistantTone(m), 'accent')
})

test('summaryOf：Core 给的原样；没给只按列表同步每方表情', () => {
  const core = { user: '🙏', assistant: null }
  assert.deepEqual(summaryOf([], core), core)
  assert.deepEqual(summaryOf([{ by: 'user', emoji: '❤️', tone: 'red' }, { by: 'assistant', emoji: '😢', tone: 'blue' }]), { user: '❤️', assistant: '😢' })
  assert.deepEqual(summaryOf([]), { user: null, assistant: null })
})

import { trayOf } from '../src/lib/reactions'
test('托盘色组取自 core.status.reactions.tones', () => {
  assert.deepEqual(trayOf({ reactions: { tray: ['👍'], tones: { '👍': 'yellow' } } }).tones, { '👍': 'yellow' })
  assert.deepEqual(trayOf(null).tones, {})
})
