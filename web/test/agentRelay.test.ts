// 干什么：Windows 壳经页面调 Core 的转发（lib/agentRelay）——只放行 agents.ingest.plan / diff / push 和本机采集的 sources.register / publish / list，
// 没连上时拒；本机采集要的几个事件转给壳，别的不转。
// 怎么跑：web/test/run_all.sh agentRelay
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { RELAY_EVENTS, RELAY_METHODS, relayCall, relayEvent } from '../src/lib/agentRelay'

test('只转发其他 AI 工具会话和本机采集要的方法', async () => {
  const calls: [string, unknown][] = []
  const req = async (m: string, p?: unknown) => { calls.push([m, p]); return { ok: m } }
  assert.deepEqual(await relayCall(req, { method: 'agents.ingest.diff', params: { device_id: 'w1', files: [] } }), { ok: 'agents.ingest.diff' })
  assert.deepEqual(await relayCall(req, { method: 'sources.publish', params: { source: 'win.fs', items: [] } }), { ok: 'sources.publish' })
  assert.deepEqual(calls, [['agents.ingest.diff', { device_id: 'w1', files: [] }], ['sources.publish', { source: 'win.fs', items: [] }]])
  // 删数据、改开关这类用户操作不让壳调
  for (const method of ['chat.send', 'data.reset', 'agents.ingest.set', 'agents.ingest.scan', 'sources.forget', 'sources.set', 'sources.sync', undefined, 3]) {
    await assert.rejects(relayCall(req, { method, params: {} }), /forbidden/)
  }
  assert.equal(calls.length, 2)
  assert.deepEqual([...RELAY_METHODS].sort(), ['agents.ingest.diff', 'agents.ingest.plan', 'agents.ingest.push', 'sources.list', 'sources.publish', 'sources.register'])
})

test('没连上 Core 时拒；params 不是对象时给空对象', async () => {
  await assert.rejects(relayCall(null, { method: 'agents.ingest.plan', params: {} }), /offline/)
  let got: unknown
  await relayCall(async (_m, p) => { got = p }, { method: 'agents.ingest.plan', params: [1, 2] })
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
