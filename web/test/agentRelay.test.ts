// 干什么：Windows 壳经页面调 Core 的转发（lib/agentRelay）——只放行 agents.ingest.plan / diff / push / aggregate 和本机采集的 sources.register / publish / list，
// 用户 / 管理类方法一律拒绝；没连上 Core 时拒；本机采集要的几个事件转给壳，别的不转。
// 怎么跑：web/test/run_all.sh agentRelay.test
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { RELAY_EVENTS, RELAY_METHODS, relayCall, relayEvent } from '../src/lib/agentRelay'

test('只转发 ingest plan/diff/push/aggregate 与本机采集所需方法，拒绝管理方法', async () => {
  const calls: [string, unknown][] = []
  const req = async (m: string, p?: unknown) => { calls.push([m, p]); return { ok: m } }
  const allowed: [string, Record<string, unknown>][] = [
    ['agents.ingest.plan', { device_id: 'w1' }],
    ['agents.ingest.aggregate', { device_id: 'w1', sessions: [] }],
    ['agents.ingest.diff', { device_id: 'w1', files: [] }],
    ['agents.ingest.push', { device_id: 'w1', files: [] }],
    ['sources.register', { source: 'win.fs', root: '/synthetic' }],
    ['sources.publish', { source: 'win.fs', items: [] }],
    ['sources.list', {}],
  ]
  for (const [method, params] of allowed) {
    assert.deepEqual(await relayCall(req, { method, params }), { ok: method })
  }
  assert.deepEqual(calls, allowed)
  // 删除数据、改开关这类用户 / 管理操作不让壳调
  for (const method of [
    'chat.send', 'data.reset', 'agents.ingest.set', 'agents.ingest.scan',
    'sources.forget', 'sources.set', 'sources.sync', undefined, 3,
  ]) {
    await assert.rejects(relayCall(req, { method, params: {} }), /forbidden/)
  }
  assert.equal(calls.length, allowed.length)
  assert.deepEqual([...RELAY_METHODS].sort(), [
    'agents.ingest.aggregate', 'agents.ingest.diff', 'agents.ingest.plan', 'agents.ingest.push',
    'sources.list', 'sources.publish', 'sources.register',
  ])
})

test('没连上 Core 时拒；params 不是对象时给空对象', async () => {
  await assert.rejects(relayCall(null, { method: 'agents.ingest.plan', params: {} }), /offline/)
  await assert.rejects(relayCall(null, { method: 'agents.ingest.aggregate', params: {} }), /offline/)
  await assert.rejects(relayCall(null, { method: 'agents.ingest.diff', params: {} }), /offline/)
  await assert.rejects(relayCall(null, { method: 'agents.ingest.push', params: {} }), /offline/)
  await assert.rejects(relayCall(null, { method: 'sources.list' }), /offline/)
  let got: unknown
  await relayCall(async (_m, p) => { got = p }, { method: 'agents.ingest.plan', params: [1, 2] })
  assert.deepEqual(got, {})
  await relayCall(async (_m, p) => { got = p }, { method: 'agents.ingest.aggregate' })
  assert.deepEqual(got, {})
  await relayCall(async (_m, p) => { got = p }, { method: 'agents.ingest.push' })
  assert.deepEqual(got, {})
  await relayCall(async (_m, p) => { got = p }, { method: 'sources.publish', params: null })
  assert.deepEqual(got, {})
})

test('本机采集要的事件转给 Windows 壳，别的事件、不在 Windows 壳里都不转', () => {
  const g = globalThis as any
  const got: [string, unknown][] = []
  g.pamWindows = { ingestEvent: (n: string, p: unknown) => got.push([n, p]) }
  relayEvent({ event: 'agent.status', payload: { session_id: 's', activity: 'working' } })
  assert.deepEqual(got, [])  // 还不在 Windows 壳里
  g.webkit = { messageHandlers: { pam: { postMessage() {} } } }
  g.__PAM_NATIVE__ = { platform: 'windows' }
  for (const event of ['agent.status', 'ingest.updated', 'ingest.sync_requested', 'chat.delta', 'approval.requested']) relayEvent({ event, payload: { x: 1 } })
  assert.deepEqual(got.map(([n]) => n), ['agent.status', 'ingest.updated', 'ingest.sync_requested'])
  assert.deepEqual([...RELAY_EVENTS].sort(), ['agent.status', 'ingest.sync_requested', 'ingest.updated'])
  delete g.pamWindows; delete g.webkit; delete g.__PAM_NATIVE__
})
