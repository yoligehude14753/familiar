// 干什么：称呼的纯逻辑（lib/naming）与静默标记（components/Naming 的 silentNaming）：
//         ①「随机取名」不会随机到眼下显示的名字（输入框空着时就是占位的默认名 Familiar），第一次点就换；
//         ② 设置页没改动时「保存」不可点，空着 = 默认名，和 Core 记的一样也算没改（bugs-0.3.9.3 MC21）；
//         ③ 设备信息照传（时区 / 语言 / 平台）；
//         ④ 连上后静默调一次 naming.set({device,hint,lang})：整屏 NamingGate 阻断页已删，静默这一下才让 Core 记下「问过了」，
//            发过一次就不再发（Core 幂等，但别每次重连都打接口），失败不下结论、下次连上再试。
// 怎么跑：web/test/run_all.sh naming
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test, beforeEach } from 'node:test'
import assert from 'node:assert/strict'
import { deviceInfo, namingAsked, namingChanged, namingSetParams, nextPick, silentNamingFor } from '../src/lib/naming'

const LIST = ['Familiar', '栗子', '团子', '布丁']

beforeEach(() => { try { localStorage.removeItem('pam.naming_asked') } catch { /* ignore */ } })

test('随机：输入框空着、占位是默认名时，不会随机到默认名', () => {
  for (let i = 0; i < 200; i++) assert.notEqual(nextPick(LIST, 'Familiar', []), 'Familiar')
})

test('随机：不重复上一次给过的；都给过了就只避开眼下这个；列表只有它自己时原样返回', () => {
  for (let i = 0; i < 100; i++) assert.equal(nextPick(LIST, '栗子', ['团子', '布丁']), 'Familiar')
  for (let i = 0; i < 100; i++) assert.notEqual(nextPick(LIST, '栗子', ['Familiar', '团子', '布丁']), '栗子')
  assert.equal(nextPick(['Familiar'], 'Familiar', []), 'Familiar')
})

test('保存：两个名字都和 Core 记的一样就算没改，首尾空格不算改动', () => {
  const saved = { user: 'yoligehude', assistant: 'Familiar' }
  assert.equal(namingChanged(saved, { user: 'yoligehude', assistant: 'Familiar' }), false)
  assert.equal(namingChanged(saved, { user: ' yoligehude ', assistant: 'Familiar' }), false)
  assert.equal(namingChanged(saved, { user: 'yoligehude', assistant: '栗子' }), true)
  assert.equal(namingChanged(saved, { user: 'Yoli', assistant: 'Familiar' }), true)
})

test('设备信息：时区、语言从运行环境取，平台照传，机型留空', () => {
  const d = deviceInfo('macos')
  assert.equal(d.platform, 'macos')
  assert.equal(d.model, '')
  assert.equal(d.timezone, Intl.DateTimeFormat().resolvedOptions().timeZone)
  assert.equal(d.locale, (globalThis as any).navigator?.language || '')
  assert.deepEqual(Object.keys(deviceInfo('web')).sort(), ['locale', 'model', 'platform', 'timezone'])
  assert.equal(deviceInfo('windows').platform, 'windows')
})

test('静默标记的参数：带 device（平台）、lang，hint 没有系统账户名时不带', () => {
  const p = namingSetParams('macos') as any
  assert.equal(typeof p.device, 'object')
  assert.equal(p.device.platform, 'macos')
  assert.equal(typeof p.lang, 'string')
  assert.equal('user_name' in p, false, '静默那一下不写名字')
  assert.equal('picks' in p, false, '22 个多选标签随阻断页一起删了')
})

test('静默标记只发一次：发过就不再打接口，失败不记「问过了」下次连上再试', async () => {
  assert.equal(namingAsked(), false)
  let calls = 0
  const ok = { request: async () => { calls++; return {} } } as any
  assert.equal(await silentNamingFor(ok, 'macos'), true)
  assert.equal(calls, 1)
  assert.equal(namingAsked(), true)
  assert.equal(await silentNamingFor(ok, 'macos'), false, '本机记过了就不再发')
  assert.equal(calls, 1)

  localStorage.removeItem('pam.naming_asked')
  const bad = { request: async () => { calls++; throw new Error('offline') } } as any
  assert.equal(await silentNamingFor(bad, 'macos'), false)
  assert.equal(calls, 2, '确实试了一次')
  assert.equal(namingAsked(), false, '失败不下结论：下次连上还会再发')
  assert.equal(await silentNamingFor(ok, 'macos'), true, '走通了才记下')
})
