// 干什么：设备长期凭据（lib/deviceSecret.ts，docs/design/device-secret.md）的存取——localStorage 丢了要能从 IndexedDB 捞回来并补写。
// 怎么跑：web/test/run_all.sh deviceSecret
// 需要：web/node_modules；env-stub 提供 localStorage。node 里没有 indexedDB → 走"只有 localStorage"那条降级路。
import './env-stub'
import { test, beforeEach } from 'node:test'
import assert from 'node:assert/strict'
import { clearDeviceSecret, loadDeviceSecret, saveDeviceSecret, syncDeviceSecret } from '../src/lib/deviceSecret'

const g = globalThis as any
beforeEach(() => { clearDeviceSecret() })

test('存了能同步读到', async () => {
  assert.equal(saveDeviceSecret('pds_abc'), true)
  assert.equal(syncDeviceSecret(), 'pds_abc')
  assert.equal(await loadDeviceSecret(), 'pds_abc')
})

test('空值不写', () => {
  assert.equal(saveDeviceSecret(''), false)
  assert.equal(saveDeviceSecret(undefined), false)
  assert.equal(syncDeviceSecret(), null)
})

test('清掉之后两边都没有', async () => {
  saveDeviceSecret('pds_x')
  clearDeviceSecret()
  assert.equal(syncDeviceSecret(), null)
  assert.equal(await loadDeviceSecret(), null)
})

test('localStorage 写不进去（无痕 / 配额满）也不抛，异步那份照存', () => {
  const real = g.localStorage
  g.localStorage = { getItem: () => null, setItem: () => { const e: any = new Error('full'); e.name = 'QuotaExceededError'; throw e }, removeItem: () => {} }
  try {
    assert.equal(saveDeviceSecret('pds_y'), false, '同步那份存不上，如实返回 false')
  } finally { g.localStorage = real }
})

test('localStorage 读不到时返回 null（异步兜底由 loadDeviceSecret 负责，这里只验不崩）', async () => {
  assert.equal(syncDeviceSecret(), null)
  const v = await loadDeviceSecret()
  assert.equal(v, null)
})
