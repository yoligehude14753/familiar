// 干什么：聊天页「没加载出来」的原因（lib/chat.ts loadFailReason）：连着 = 线上服务没响应；没连着 = 正在换线路，连续失败到门槛才说当前网络连不上。
// 怎么跑（web/ 下）：npx rolldown test/chatLoadFailReason.test.ts --file /tmp/chatLoadFailReason.test.mjs --platform node && node --test /tmp/chatLoadFailReason.test.mjs
// 需要：web/node_modules；纯逻辑。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { loadFailReason } from '../src/lib/chat'
import { CONN_UI } from '../src/lib/net'

test('连着但历史没拉到：线上服务没响应', () => {
  assert.equal(loadFailReason('connected', 0, CONN_UI.unreachableFails), 'slow')
  assert.equal(loadFailReason('local', undefined, CONN_UI.unreachableFails), 'slow')
})

test('没连着：先说正在换线路，连续失败到门槛才说当前网络连不上', () => {
  assert.equal(loadFailReason('reconnecting', 1, CONN_UI.unreachableFails), 'switching')
  assert.equal(loadFailReason('connecting', undefined, CONN_UI.unreachableFails), 'switching')
  assert.equal(loadFailReason('reconnecting', CONN_UI.unreachableFails - 1, CONN_UI.unreachableFails), 'switching')
  assert.equal(loadFailReason('reconnecting', CONN_UI.unreachableFails, CONN_UI.unreachableFails), 'no_network')
  assert.equal(loadFailReason('idle', 9, CONN_UI.unreachableFails), 'no_network')
})
