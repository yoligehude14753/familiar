// 干什么：iPhone 壳里向 Core 报 ios、设备算手机，不当 Mac 壳（没有钥匙串密码页、本机权限页、Finder 项），能力只按壳声明的算。
// 怎么跑（web/ 下）：npx rolldown test/iosShell.test.ts --file /tmp/iosShell.test.mjs --platform node && node --test /tmp/iosShell.test.mjs
// 需要：web/node_modules；不连 Core，用假的 iPhone 壳桥。
import './env-stub'
import { posted } from './iosShell-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { isIosShell, isMacShell, isNative, isWindowsShell, nativeCall, shellAccepts, shellCan } from '../src/lib/bridge'
import { nativeFiles } from '../src/lib/fileFetch'
import { visibleGroups } from '../src/lib/settingsRows'
import { seedRows } from './rowsFixture'
import { deviceFamily, platform } from '../src/lib/client'
import { forPlatform } from '../src/lib/modules'

test('iPhone 壳：向 Core 报 ios、设备算手机', () => {
  assert.equal(isNative(), true)
  assert.equal(isIosShell(), true)
  assert.equal(isWindowsShell(), false)
  assert.equal(platform(), 'ios')
  assert.equal(deviceFamily(), 'phone')
})

test('iPhone 壳：不算 Mac 壳，设置里不列钥匙串密码页，应用锁按声明列出', () => {
  assert.equal(isMacShell(), false)
  seedRows()
  const keys = visibleGroups().flat().map((r) => r.key)
  assert.ok(!keys.includes('vault'))
  assert.equal(shellCan('app_lock'), true)
})

test('iPhone 壳：声明了的能力走原生，Mac 专有的消息不发', async () => {
  assert.equal(nativeFiles(), true)
  assert.equal(shellAccepts('file.open'), true)
  assert.equal(shellAccepts('dev.get'), false)
  assert.equal(shellAccepts('permissions.set'), false)
  assert.equal(shellAccepts('ownmachine.open'), false)
  posted.length = 0
  assert.equal(await nativeCall({ type: 'vault.list' }), null)
  assert.equal(posted.length, 0)
})

test('iPhone 壳：模块管理页按 ios 筛，只在安卓上的模块不列', () => {
  assert.equal(forPlatform('default_assistant', { platforms: ['android'] }, 'ios'), false)
  assert.equal(forPlatform('diaries', { platforms: [] }, 'ios'), true)
})
