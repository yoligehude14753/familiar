// 干什么：Mac 壳听写（lib/dictation 的 native 引擎）的状态单测，用假原生桥：等权限框时取消真的取消（旧壳开起来了也收掉）、
//   停止后壳迟迟不回最终结果 2 秒收尾、上一次的迟到事件不打断新的一次；
//   系统识别起不来（no_on_device 等引擎不可用类）这一次改用 Core，用户或硬件类（denied）不改。
// 怎么跑（web/ 下）：npx rolldown test/dictationNative.test.ts --file /tmp/dictationNative.test.mjs --platform node && node --test /tmp/dictationNative.test.mjs
// 需要：web/node_modules；不依赖 React、Core、真实麦克风。
import { push, sentTypes, shell } from './fake-native-dictation'
import { FakeLink, deferred, mic, openFakeMic } from './fake-core-link'
import { test, mock } from 'node:test'
import assert from 'node:assert/strict'
import { FINAL_WAIT_MS, attachDictation, cancel, refresh, dictationState as snapshot, setMicOpener, start, stop } from '../src/lib/dictation'

const flush = () => new Promise((r) => setImmediate(r))
const reset = () => { shell.sent.length = 0; shell.answer = null }

test('引擎是 Mac 壳原生', () => {
  assert.equal(snapshot().engine, 'native')
})

test('等权限框时点取消：真的取消；壳之后回了 session（旧壳）也立刻收掉，不进「正在听」', async () => {
  reset()
  const said: string[] = []
  start((_, t) => { said.push(t) })
  assert.equal(snapshot().phase, 'starting')
  cancel()
  assert.equal(snapshot().phase, 'idle')
  assert.deepEqual(sentTypes(), ['dictation.start', 'dictation.cancel'])
  shell.answer!({ session: 1 })
  await flush()
  assert.equal(snapshot().phase, 'idle')
  assert.deepEqual(sentTypes(), ['dictation.start', 'dictation.cancel', 'dictation.cancel'])
  push({ session: 1, kind: 'partial', text: '不该写进去' })
  assert.deepEqual(said, [])
})

test('等权限框时点停：没开始录音，等于取消；新壳回 cancelled 不报错', async () => {
  reset()
  start(() => {})
  stop()
  assert.equal(snapshot().phase, 'idle')
  shell.answer!({ error: 'cancelled' })
  await flush()
  assert.equal(snapshot().phase, 'idle')
  assert.equal(snapshot().reason, null)
})

test('停止后壳不回最终结果：2 秒后收尾，并让壳作废这一次', async () => {
  reset()
  mock.timers.enable({ apis: ['setTimeout'] })
  try {
    const said: string[] = []
    start((_, t) => { said.push(t) })
    shell.answer!({ session: 2 })
    await flush()
    assert.equal(snapshot().phase, 'listening')
    push({ session: 2, kind: 'partial', text: '下午三点开会' })
    stop()
    assert.equal(snapshot().phase, 'stopping')
    mock.timers.tick(FINAL_WAIT_MS)
    assert.equal(snapshot().phase, 'idle')
    assert.equal(sentTypes().at(-1), 'dictation.cancel')
    assert.deepEqual(said, ['下午三点开会'])
  } finally { mock.timers.reset() }
})

test('上一次迟到的 end / 文字不打断正在启动的新一次', async () => {
  reset()
  const said: string[] = []
  start((_, t) => { said.push(t) })
  push({ session: 2, kind: 'partial', text: '旧的' })
  push({ session: 2, kind: 'end' })
  assert.equal(snapshot().phase, 'starting')
  shell.answer!({ session: 3 })
  await flush()
  assert.equal(snapshot().phase, 'listening')
  push({ session: 3, kind: 'final', text: '新的' })
  push({ session: 3, kind: 'end' })
  assert.equal(snapshot().phase, 'idle')
  assert.deepEqual(said, ['新的'])
})

test('系统识别回 no_on_device：这一次改用 core（Core 能识别且壳允许录音）；引擎仍是 native', async () => {
  reset()
  const link = new FakeLink(), d = deferred()
  link.handlers['voice.dictation.start'] = () => d.p
  attachDictation(link); setMicOpener(openFakeMic)
  link.emit('_connected', { voice: { server: { available: true, reason: null, model: { state: 'ready', have: 1, size: 1 } } } })
  await flush()
  assert.equal(snapshot().engine, 'native')
  start(() => {})
  assert.equal(snapshot().phase, 'starting')
  shell.answer!({ error: 'no_on_device' })
  await flush()
  assert.deepEqual(link.methods(), ['voice.dictation.start'], '改用 Core 听写')
  assert.equal(snapshot().phase, 'starting', 'start 还没回')
  d.resolve({ dictation_id: 'dct_9', stream_no: 3 })
  await flush()
  assert.equal(snapshot().phase, 'listening')
  assert.equal(snapshot().engine, 'native')
  assert.equal(snapshot().reason, null)
  cancel()
  assert.equal(snapshot().phase, 'idle')
  assert.equal(sentTypes().filter((x) => x === 'dictation.cancel').length, 0, '壳那边没起过，不发壳的取消')
  assert.ok(link.methods().includes('voice.dictation.cancel'))
  assert.equal(mic.stopped, 1)
})

test('系统识别回 denied（没给权限）：不改用 core，直接显示；Core 不能识别时 no_on_device 也只是显示', async () => {
  reset()
  const link = new FakeLink()
  attachDictation(link); setMicOpener(openFakeMic)
  link.emit('_connected', { voice: { server: { available: true, reason: null } } }); await flush()
  start(() => {})
  shell.answer!({ error: 'denied' })
  await flush()
  assert.equal(snapshot().phase, 'idle')
  assert.equal(snapshot().reason, 'denied')
  assert.equal(link.reqs.length, 0)
  link.emit('_connected', { voice: { server: { available: false, reason: 'off' } } }); await flush()
  start(() => {})
  shell.answer!({ error: 'no_on_device' })
  await flush()
  assert.equal(snapshot().phase, 'idle')
  assert.equal(snapshot().reason, 'no_on_device')
  assert.equal(link.reqs.length, 0)
})

test('status 阶段就报 no_on_device / unsupported_locale：引擎直接选 core，用户不用先失败一次；可用时仍是 native；Core 不能识别时不改', async () => {
  reset()
  const link = new FakeLink()
  attachDictation(link)
  link.emit('_connected', { voice: { server: { available: true, reason: null } } }); await flush()
  shell.status = { available: false, reason: 'no_on_device' }
  await refresh()
  assert.equal(snapshot().engine, 'core')
  shell.status = { available: false, reason: 'unsupported_locale' }
  await refresh()
  assert.equal(snapshot().engine, 'core')
  shell.status = { available: true }
  await refresh()
  assert.equal(snapshot().engine, 'native')
  assert.equal(snapshot().reason, null)
  shell.status = { available: false, reason: 'denied' } // 用户类：不改 core
  await refresh()
  assert.equal(snapshot().engine, 'native')
  assert.equal(snapshot().reason, 'denied')
  link.emit('_connected', { voice: { server: { available: false, reason: 'off' } } }); await flush()
  shell.status = { available: false, reason: 'no_on_device' }
  await refresh()
  assert.equal(snapshot().engine, 'native', 'Core 也不能识别：留在系统识别，按钮灰着说原因')
  assert.equal(snapshot().reason, 'no_on_device')
  shell.status = { available: true }
  link.emit('_connected', { voice: { server: { available: true, reason: null } } }); await flush()
  await refresh()
  assert.equal(snapshot().engine, 'native')
})

test('start 中途壳报 failed：这一次改用 core；报 denied / 壳回 mic_busy 不改', async () => {
  reset()
  const link = new FakeLink(), d = deferred()
  link.handlers['voice.dictation.start'] = () => d.p
  attachDictation(link); setMicOpener(openFakeMic)
  link.emit('_connected', { voice: { server: { available: true, reason: null } } }); await flush()
  start(() => {})
  shell.answer!({ error: 'failed' })
  await flush()
  assert.deepEqual(link.methods(), ['voice.dictation.start'])
  d.resolve({ dictation_id: 'dct_f', stream_no: 4 })
  await flush()
  assert.equal(snapshot().phase, 'listening')
  cancel()
  const before = link.reqs.length
  start(() => {})
  shell.answer!({ error: 'mic_busy' })
  await flush()
  assert.equal(snapshot().reason, 'mic_busy')
  assert.equal(link.reqs.length, before)
})

test('壳推来的 error 事件带 os_code：原因照 reason 走，os_code 只进日志', async () => {
  reset()
  const warn = mock.method(console, 'warn', () => {})
  try {
    start(() => {})
    shell.answer!({ session: 9 }); await flush()
    push({ session: 9, kind: 'error', reason: 'failed', os_code: 203 })
    assert.equal(snapshot().reason, 'failed')
    assert.equal(warn.mock.calls.length, 1)
    assert.match(String(warn.mock.calls[0].arguments[0]), /203/)
    push({ session: 9, kind: 'end' })
  } finally { warn.mock.restore() }
})
