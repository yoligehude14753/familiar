// 干什么：「应用锁」模块关掉只是不能再打开：这台设备的锁还开着时设置行照常显示（进去解锁后自己关），没开着的就不显示。
// 怎么跑（web/ 下）：npx rolldown test/appLockModule.test.ts --file /tmp/appLockModule.test.mjs --platform node && node --test /tmp/appLockModule.test.mjs
// 需要：web/node_modules；不连 Core、不需要真的 Mac 壳（appLockShell-stub 替身）。
import './env-stub'
import './appLockShell-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { rowOn } from '../src/lib/settingsRows'
import { seedRows } from './rowsFixture'

seedRows()  // Core 的 settings.rows 回答（fixture）
import { setModuleTable } from '../src/lib/modules'
import { appLockConfigured, appLockGet, appLockSet } from '../src/lib/bridge'

const m = (enabled: boolean) => ({ enabled, core: false, name: '', summary: '', requires: [], default: false })

test('模块关着、这台设备的锁开着：应用锁一行照常显示；在本机关掉之后就不显示', async () => {
  const g = globalThis as any
  setModuleTable({ app_lock: m(false), connectors: m(true) })
  assert.equal(appLockConfigured(), true)
  assert.equal(rowOn('app-lock'), true)
  assert.equal(rowOn('connectors'), true)
  g.__nativeReply = (msg: any) => msg.type === 'app_lock.set' ? { ok: true } : null
  await appLockSet({ enabled: false })
  assert.equal(appLockConfigured(), false)
  assert.equal(rowOn('app-lock'), false)
  setModuleTable({ app_lock: m(true), connectors: m(true) })
  assert.equal(rowOn('app-lock'), true)
  // 以原生 get 的结果为准（别处改过开关）
  g.__nativeReply = (msg: any) => msg.type === 'app_lock.get' ? { enabled: true, after_s: 900, available: true, biometry: 'none', module_off: true } : null
  await appLockGet()
  setModuleTable({ app_lock: m(false), connectors: m(true) })
  assert.equal(rowOn('app-lock'), true)
})
