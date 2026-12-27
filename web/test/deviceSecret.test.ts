// 干什么：设备长期凭据（lib/deviceSecret.ts，docs/design/device-secret.md）的存取——localStorage 丢了要能从 IndexedDB 捞回来并补写。
// 怎么跑：web/test/run_all.sh deviceSecret
// 需要：web/node_modules；env-stub 提供 localStorage。node 里没有 indexedDB → 走"只有 localStorage"那条降级路。
import './env-stub'
import { goOtherEntry, resetThisDevice } from '../src/components/OtherEntry'
import { test, beforeEach } from 'node:test'
import assert from 'node:assert/strict'
import { browserResetPending, clearDeviceSecret, finishBrowserSetup, loadDeviceSecret, saveDeviceSecret, syncDeviceSecret } from '../src/lib/deviceSecret'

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


test('换地址保留未送出的草稿，确认重置才清凭据并阻止下一次自动登录', async () => {
  const { confirm } = g
  const draft = 'pam.draft.__main__'
  try {
    sessionStorage.setItem(draft, '未发送')
    saveDeviceSecret('pds_pre_reset')
    goOtherEntry()
    assert.equal(sessionStorage.getItem(draft), '未发送')
    assert.equal(browserResetPending(), false)
    g.confirm = () => false
    await resetThisDevice()
    assert.equal(await loadDeviceSecret(), 'pds_pre_reset')
    g.confirm = () => true
    await resetThisDevice()
    assert.equal(sessionStorage.getItem(draft), null)
    assert.equal(localStorage.getItem('pam.device_secret'), null)
    assert.equal(browserResetPending(), true)
    assert.equal(await loadDeviceSecret(), null)
    finishBrowserSetup()
    assert.equal(browserResetPending(), false)
  } finally { g.confirm = confirm; finishBrowserSetup(); sessionStorage.removeItem(draft) }
})

test('app: 不读写页面里共享的旧设备凭据', async () => {
  const { location } = g
  try {
    g.location = { protocol: 'app:' }
    localStorage.setItem('pam.device_secret', 'pds_previous_host')
    assert.equal(syncDeviceSecret(), null)
    assert.equal(await loadDeviceSecret(), null)
    assert.equal(saveDeviceSecret('pds_new_host'), false)
    await clearDeviceSecret()
    assert.equal(localStorage.getItem('pam.device_secret'), null)
  } finally { g.location = location }
})
