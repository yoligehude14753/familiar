// 干什么：语音输入（voice_input）的单测：按端选引擎（Mac 壳 native → core、Windows 壳 core、浏览器 web → core、非安全上下文没有）、不可用原因有文案、回落表、文字拼接、哪些原因让按钮常驻灰掉。
// 怎么跑（web/ 下）：npx rolldown test/dictation.test.ts --file /tmp/dictation.test.mjs --platform node && node --test /tmp/dictation.test.mjs
// 需要：web/node_modules；不依赖 React、Core、真实麦克风。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { FALLBACK, blocking, coreUsable, joinText, pickEngine, reasonText, type DictationState, type Reason } from '../src/lib/dictation'

const SECURE = { secure: true, core: false }
class Local { static available() {} }
Object.defineProperty(Local.prototype, 'processLocally', { value: false, writable: true })

test('Mac 壳：能力含 dictation 用系统识别；Core 能识别且壳允许录音时，系统识别不可用就改用 core', () => {
  const mac = { native: true, nativeCaps: ['app_lock', 'dictation', 'mic'], SR: undefined, ...SECURE }
  assert.equal(pickEngine(mac), 'native')
  assert.equal(pickEngine({ ...mac, core: true }), 'native')
  assert.equal(pickEngine({ ...mac, core: true, down: true }), 'core')
  assert.equal(pickEngine({ ...mac, core: false, down: true }), 'native', 'Core 也不行：留在系统识别、按钮灰着说原因')
  assert.equal(pickEngine({ ...mac, nativeCaps: ['dictation'], core: true, down: true }), 'native', '壳没声明 mic：不选 core')
})

test('Windows 壳（没有 dictation 能力）：直接 core，不试浏览器内核自带识别；壳没声明 mic 或 Core 不能识别就没有', () => {
  const win = { native: true, nativeCaps: ['mic'], SR: Local, secure: true, core: true }
  assert.equal(pickEngine(win), 'core')
  assert.equal(pickEngine({ ...win, core: false }), 'none')
  assert.equal(pickEngine({ ...win, nativeCaps: [] }), 'none')
  assert.equal(pickEngine({ ...win, nativeCaps: undefined }), 'none')
})

test('浏览器：Chrome 自带本机识别 web，不可用时 core；云端识别（没有 processLocally）不用', () => {
  const b = { native: false, nativeCaps: undefined, SR: Local, secure: true, core: true }
  assert.equal(pickEngine(b), 'web')
  assert.equal(pickEngine({ ...b, down: true }), 'core')
  assert.equal(pickEngine({ ...b, down: true, core: false }), 'none')
  class Cloud { static available() {} } // 旧 Chrome：没有 processLocally
  assert.equal(pickEngine({ ...b, SR: Cloud }), 'core')
  assert.equal(pickEngine({ ...b, SR: Cloud, core: false }), 'none')
  class NoAvail {}
  Object.defineProperty(NoAvail.prototype, 'processLocally', { value: false })
  assert.equal(pickEngine({ ...b, SR: NoAvail }), 'core')
  assert.equal(pickEngine({ ...b, SR: undefined, core: false }), 'none')
})

test('非安全上下文（http 的局域网地址）：web 和 core 都不可用，麦克风不出现；壳自己的 native 不受影响', () => {
  const b = { native: false, nativeCaps: undefined, SR: Local, secure: false, core: true }
  assert.equal(pickEngine(b), 'none')
  assert.equal(pickEngine({ native: true, nativeCaps: ['mic'], SR: undefined, secure: false, core: true }), 'none')
  assert.equal(pickEngine({ native: true, nativeCaps: ['dictation', 'mic'], SR: undefined, secure: false, core: true }), 'native')
})

test('Core 能识别 = available，或 reason 为 no_model（点了就开始下）；off / no_engine / engine_failed / 旧 Core 不算', () => {
  assert.equal(coreUsable({ available: true, reason: null }), true)
  assert.equal(coreUsable({ available: false, reason: 'no_model', model: { state: 'missing', have: 0, size: 10 } }), true)
  for (const reason of ['off', 'no_engine', 'engine_failed']) assert.equal(coreUsable({ available: false, reason }), false, reason)
  assert.equal(coreUsable(null), false)
})

test('每个原因都有文字（insecure_context 只用于内部判断，不显示）；回落表每个原因都有一项', () => {
  const all = Object.keys(FALLBACK) as Reason[]
  assert.ok(all.length >= 15)
  for (const r of all) if (r !== 'insecure_context') assert.ok(reasonText(r).length > 0, r)
  assert.equal(reasonText('insecure_context'), '')
  assert.equal(reasonText(null), '')
  assert.notEqual(reasonText('server_busy'), reasonText('server_down'))
})

test('回落表：引擎不可用类 → core；用户或硬件类不回落', () => {
  for (const r of ['no_on_device', 'unsupported_locale', 'install_failed', 'failed', 'no_engine'] as Reason[]) assert.equal(FALLBACK[r], 'core', r)
  for (const r of ['denied', 'mic_busy', 'no_mic', 'no_speech'] as Reason[]) assert.equal(FALLBACK[r], 'show', r)
})

test('权限 / 不支持让按钮常驻灰掉；没听到、失败、服务器忙只提示一次', () => {
  const s = (engine: DictationState['engine'], reason: Reason | null): DictationState => ({ engine, phase: 'idle', reason, checked: true, progress: null })
  assert.equal(blocking(s('native', null)), false)
  assert.equal(blocking(s('none', null)), true)
  assert.equal(blocking(s('native', 'denied')), true)
  assert.equal(blocking(s('native', 'speech_denied')), true)
  assert.equal(blocking(s('web', 'no_speech')), false)
  assert.equal(blocking(s('web', 'failed')), false)
  assert.equal(blocking(s('core', 'server_busy')), false)
  assert.equal(blocking(s('core', 'server_down')), false)
})

test('识别文字接在已有文字后面：中文直接接，英文单词之间补空格', () => {
  assert.equal(joinText('', '你好'), '你好')
  assert.equal(joinText('帮我查一下', '明天的天气'), '帮我查一下明天的天气')
  assert.equal(joinText('Hello', 'world'), 'Hello world')
  assert.equal(joinText('Hello ', 'world'), 'Hello world')
  assert.equal(joinText('ok.', 'Next'), 'ok. Next')
  assert.equal(joinText('提醒我', 'call Bob'), '提醒我call Bob')
  assert.equal(joinText('abc', ''), 'abc')
})
