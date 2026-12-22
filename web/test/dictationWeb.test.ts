// 干什么：浏览器本机识别（lib/dictation 的 web 引擎）的状态单测，用假 SpeechRecognition：发送 / 取消后不再写字、装语言包时「正在准备」且取消真的取消、
//   装失败说实话、停止后等不到最终结果 2 秒收尾、一次最长 120 秒、切到后台就停。
// 怎么跑（web/ 下）：npx rolldown test/dictationWeb.test.ts --file /tmp/dictationWeb.test.mjs --platform node && node --test /tmp/dictationWeb.test.mjs
// 需要：web/node_modules；不依赖 React、Core、真实麦克风。
import { FakeSR, setHidden, sr } from './fake-speech'
import { test, mock } from 'node:test'
import assert from 'node:assert/strict'
import { FINAL_WAIT_MS, MAX_MS, blocking, cancel, clearReason, dictationState as snapshot, reasonText, start, stop } from '../src/lib/dictation'
import { micState } from '../src/lib/voice'

const flush = () => new Promise((r) => setImmediate(r))

async function begin(said: string[]) {
  start((_, t) => { said.push(t) })
  await flush(); await flush()
  return sr.last as FakeSR
}

test('引擎是假浏览器本机识别', () => {
  assert.equal(snapshot().engine, 'web')
})

test('边听边发（取消）之后，后来的识别结果不再写回输入框', async () => {
  const said: string[] = []
  const r = await begin(said)
  assert.equal(snapshot().phase, 'listening')
  r.say('帮我')
  cancel()
  r.say('帮我查天气')
  r.end()
  assert.deepEqual(said, ['帮我'])
  assert.equal(r.aborted, true)
  assert.equal(snapshot().phase, 'idle')
})

test('装语言包时显示「正在准备」；这时取消真的取消，装完也不开录音', async () => {
  sr.avail = 'downloadable'
  const made = sr.made
  start(() => {})
  await flush(); await flush()
  assert.equal(snapshot().phase, 'preparing')
  assert.equal(micState({ moduleOn: true, hasEngine: true, blocked: false, phase: 'preparing' }), 'preparing')
  stop() // 还没开始录音：停 = 取消
  assert.equal(snapshot().phase, 'idle')
  sr.release!()
  await flush(); await flush()
  assert.equal(sr.made, made, '取消后不再建识别')
  assert.equal(snapshot().phase, 'idle')
  sr.avail = 'available'
})

test('语言包装失败说实话（不是「不支持这种语言」），而且下次还能再试', async () => {
  sr.avail = 'downloadable'; sr.installOk = false
  start(() => {})
  await flush(); await flush()
  sr.release!()
  await flush(); await flush()
  const s = snapshot()
  assert.equal(s.phase, 'idle')
  assert.equal(s.reason, 'install_failed')
  assert.notEqual(reasonText('install_failed'), reasonText('unsupported_locale'))
  assert.equal(blocking(s), false)
  sr.avail = 'available'; sr.installOk = true
  clearReason()
})

test('停止后等不到最终结果：2 秒后按已写进框的字收尾，不一直卡在「正在识别」', async () => {
  mock.timers.enable({ apis: ['setTimeout'] })
  try {
    const said: string[] = []
    const r = await begin(said)
    r.say('明天提醒我')
    stop()
    assert.equal(r.stopped, true)
    assert.equal(snapshot().phase, 'stopping')
    mock.timers.tick(FINAL_WAIT_MS - 1)
    assert.equal(snapshot().phase, 'stopping')
    mock.timers.tick(1)
    assert.equal(snapshot().phase, 'idle')
    assert.equal(r.aborted, true)
    assert.deepEqual(said, ['明天提醒我'])
  } finally { mock.timers.reset() }
})

test('一次最长 120 秒：到点自己停', async () => {
  mock.timers.enable({ apis: ['setTimeout'] })
  try {
    const r = await begin([])
    mock.timers.tick(MAX_MS - 1)
    assert.equal(r.stopped, false)
    mock.timers.tick(1)
    assert.equal(r.stopped, true)
    assert.equal(snapshot().phase, 'stopping')
    r.end()
    assert.equal(snapshot().phase, 'idle')
  } finally { mock.timers.reset() }
})

test('页面切到后台：停听写，已识别的字留着', async () => {
  const said: string[] = []
  const r = await begin(said)
  r.say('买牛奶')
  setHidden(true)
  assert.equal(r.stopped, true)
  assert.equal(snapshot().phase, 'stopping')
  r.say('买牛奶', true)
  r.end()
  setHidden(false)
  assert.equal(snapshot().phase, 'idle')
  assert.deepEqual(said, ['买牛奶', '买牛奶'])
})
