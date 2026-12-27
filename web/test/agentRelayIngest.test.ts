// Windows 壳经页面转发 Core 的 ingest RPC：只放行 agents.ingest.plan / aggregate 和本机采集的 sources.register / publish / list；
// 旧 raw 上传方法不再放行；offline / forbidden / params 归一化保持原行为。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { RELAY_METHODS, relayCall } from '../src/lib/agentRelay'

test('只转发 ingest plan/diff/push/aggregate 与本机采集', async () => {
  const calls: [string, unknown][] = []
  const req = async (m: string, p?: unknown) => { calls.push([m, p]); return { ok: m } }
  assert.deepEqual(await relayCall(req, { method: 'agents.ingest.plan', params: { device_id: 'w1' } }), { ok: 'agents.ingest.plan' })
  assert.deepEqual(await relayCall(req, { method: 'agents.ingest.aggregate', params: { device_id: 'w1', sessions: [] } }), { ok: 'agents.ingest.aggregate' })
  assert.deepEqual(await relayCall(req, { method: 'agents.ingest.diff', params: { device_id: 'w1', files: [] } }), { ok: 'agents.ingest.diff' })
  assert.deepEqual(await relayCall(req, { method: 'agents.ingest.push', params: { device_id: 'w1', files: [] } }), { ok: 'agents.ingest.push' })
  assert.deepEqual(await relayCall(req, { method: 'sources.publish', params: { source: 'win.fs', items: [] } }), { ok: 'sources.publish' })
  assert.deepEqual(calls, [
    ['agents.ingest.plan', { device_id: 'w1' }],
    ['agents.ingest.aggregate', { device_id: 'w1', sessions: [] }],
    ['agents.ingest.diff', { device_id: 'w1', files: [] }],
    ['agents.ingest.push', { device_id: 'w1', files: [] }],
    ['sources.publish', { source: 'win.fs', items: [] }],
  ])
  for (const method of ['chat.send', 'data.reset', 'agents.ingest.set', 'agents.ingest.scan', 'sources.forget', 'sources.set', 'sources.sync', undefined, 3]) {
    await assert.rejects(relayCall(req, { method, params: {} }), /forbidden/)
  }
  assert.equal(calls.length, 5)
  assert.deepEqual([...RELAY_METHODS].sort(), ['agents.ingest.aggregate', 'agents.ingest.diff', 'agents.ingest.plan', 'agents.ingest.push', 'sources.list', 'sources.publish', 'sources.register'])
})

test('没连上 Core 时拒；params 不是对象时给空对象', async () => {
  await assert.rejects(relayCall(null, { method: 'agents.ingest.plan', params: {} }), /offline/)
  await assert.rejects(relayCall(null, { method: 'agents.ingest.aggregate', params: {} }), /offline/)
  await assert.rejects(relayCall(null, { method: 'agents.ingest.diff', params: {} }), /offline/)
  await assert.rejects(relayCall(null, { method: 'agents.ingest.push', params: {} }), /offline/)
  let got: unknown
  await relayCall(async (_m, p) => { got = p }, { method: 'agents.ingest.aggregate', params: [1, 2] })
  assert.deepEqual(got, {})
})
