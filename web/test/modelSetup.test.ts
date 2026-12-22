// 干什么：「还没有可用的模型」入口要不要出现、点了去哪（lib/modelSetup.ts，user journey 4.1）。
// 怎么跑（web/ 下）：npx rolldown test/modelSetup.test.ts --file /tmp/modelSetup.test.mjs --platform node && node --test /tmp/modelSetup.test.mjs
// 需要：web/node_modules；不依赖 React、Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { SETUP_ROUTE, needsModel, usableRows } from '../src/lib/modelSetup'

test('Core 给了 usable 就照它', () => {
  assert.equal(needsModel({ usable: false, sources: [{ kind: 'user', enabled: true }] }), true)
  assert.equal(needsModel({ usable: true, sources: [] }), false)
})

test('新 Core 消费 chat_state：usable 仍为 true 但 blocked 时也进恢复入口；unknown/ready 放行首次尝试', () => {
  assert.equal(needsModel({ usable: true, chat_state: 'blocked', sources: [{ kind: 'user', enabled: true, availability: 'offline' }] }), true)
  assert.equal(needsModel({ usable: true, chat_state: 'unknown', sources: [{ kind: 'user', enabled: true, availability: 'unverified' }] }), false)
  assert.equal(needsModel({ usable: true, chat_state: 'ready', sources: [{ kind: 'user', enabled: true, availability: 'ready' }] }), false)
})

test('还没读到 models.list 不显示入口', () => {
  assert.equal(needsModel(null), false)
  assert.equal(needsModel(undefined), false)
})

test('旧 Core 没有 usable：按来源行算，同 Core model_sources.usable', () => {
  assert.equal(needsModel({ sources: [{ kind: 'platform', enabled: true, providers: [] }] }), true)
  assert.equal(needsModel({ sources: [{ kind: 'platform', enabled: true, providers: ['local'] }] }), false)
  assert.equal(usableRows([{ kind: 'user', enabled: true }]), true)
  assert.equal(usableRows([{ kind: 'user', enabled: false }]), false)
  assert.equal(usableRows([{ kind: 'user', enabled: true, unreadable: true }]), false)
  assert.equal(usableRows([{ kind: 'share', enabled: true, state: 'revoked' }]), false)
  assert.equal(usableRows([{ kind: 'share', enabled: true, state: 'daily_limit' }]), true)
  assert.equal(usableRows([]), false)
})

test('入口打开 设置 › 模型 › 添加来源（填 key 和口令同一页；Mac 就绪页用同一 hash）', () => {
  assert.deepEqual(SETUP_ROUTE, { page: 'settings', q: { p: 'model', s: 'new' } })
})
