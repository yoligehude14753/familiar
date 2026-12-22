// 干什么：动态里「做好的结果」那条的回到对话路由（主聊天只带消息 id、旁聊带会话 id、缺字段时的退路）。
// 怎么跑：bash test/run_all.sh feedOutput
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { backRoute, canOpen } from '../src/lib/feedOutput'
import type { FeedOutputCard } from '../src/lib/types'

const card = (o: Partial<FeedOutputCard>): FeedOutputCard => ({ kind: 'letter', artifact_id: 'art_1', source: 'chat', session_id: 'main', message_id: 'msg_1', main: true, ...o })

test('主聊天只带消息 id，旁聊带会话 id', () => {
  assert.deepEqual(backRoute(card({})), { page: 'chat', q: { m: 'msg_1' } })
  assert.deepEqual(backRoute(card({ main: false, session_id: 'ses_2' })), { page: 'chat', q: { s: 'ses_2', m: 'msg_1' } })
})

test('缺消息 id 回到会话，缺会话不给回到对话', () => {
  assert.deepEqual(backRoute(card({ main: false, session_id: 'ses_2', message_id: null })), { page: 'chat', q: { s: 'ses_2' } })
  assert.equal(backRoute(card({ session_id: null })), null)
  assert.equal(canOpen(card({ artifact_id: '' })), false)
})
