// 干什么：lib/dictation 的 core 引擎（交给 Core 识别）的状态单测，用假连接和假麦克风：start 返回前阶段是 starting 且不发音频、返回后才 listening 并补发攒着的音频；
//   voice.transcript 更新文字、endpoint 后收尾；busy / idle_timeout / engine_failed 映射；麦克风权限被拒 → denied；断线收尾并停麦克风；取消发 cancel；
//   Core 没模型：握手 no_model 仍选 core，点了回 not_available + model 显示进度、不是失败，下好后回到空闲，带 error → server_down。
// 怎么跑（web/ 下）：npx rolldown test/dictationCore.test.ts --file /tmp/dictationCore.test.mjs --platform node && node --test /tmp/dictationCore.test.mjs
// 需要：web/node_modules；不依赖 React、Core、真实麦克风。
import './env-stub'
import { FakeLink, chunk, deferred, mic, openFakeMic } from './fake-core-link'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { FINAL_WAIT_MS, attachDictation, cancel, dictationState as snapshot, setMicOpener, start, stop } from '../src/lib/dictation'

const flush = async () => { for (let i = 0; i < 5; i++) await new Promise((r) => setImmediate(r)) }
const link = new FakeLink()
const ok = { available: true, reason: null, sample_rate_hz: 16000, max_streams: 2, model: { state: 'ready', have: 100, size: 100 } }
const hello = (server: unknown) => ({ voice: { dictation: true, server } })
const startOk = (id = 'dct_1', no = 7) => { const d = deferred(); link.handlers['voice.dictation.start'] = () => d.p; return { done: () => d.resolve({ dictation_id: id, stream_no: no, sample_rate_hz: 16000 }), fail: (e: unknown) => d.reject(e) } }
const reset = () => { link.reqs.length = 0; link.bin.length = 0; link.connected = true; link.handlers = {}; mic.stopped = 0; mic.opened = 0; mic.error = null; mic.cb = null }
const frameNo = (f: Uint8Array) => new DataView(f.buffer, f.byteOffset).getUint32(1)

attachDictation(link)
setMicOpener(openFakeMic)

test('握手 server.available 为真：引擎是 core；旧 Core（没有 server 字段）、off、no_engine、engine_failed 都不是', async () => {
  assert.equal(snapshot().engine, 'none')
  link.emit('_connected', hello(ok)); await flush()
  assert.equal(snapshot().engine, 'core')
  link.emit('_connected', { voice: { dictation: true } }); await flush()
  assert.equal(snapshot().engine, 'none')
  for (const reason of ['off', 'no_engine', 'engine_failed']) {
    link.emit('_connected', hello({ available: false, reason })); await flush()
    assert.equal(snapshot().engine, 'none', reason)
  }
  link.emit('_connected', hello(ok)); await flush()
  assert.equal(snapshot().engine, 'core')
})

test('start 返回前阶段是 starting、不发音频；返回后才 listening，并把攒着的音频按帧补发出去', async () => {
  reset()
  const s = startOk()
  const said: [string, string][] = []
  start((k, t) => { said.push([k, t]) })
  await flush()
  assert.equal(snapshot().phase, 'starting')
  assert.deepEqual(link.methods(), ['voice.dictation.start'])
  assert.deepEqual(link.reqs[0].params, { sample_rate_hz: 16000 })
  mic.cb!(chunk()); mic.cb!(chunk())
  assert.equal(link.bin.length, 0, 'start 返回前不发音频')
  s.done(); await flush()
  assert.equal(snapshot().phase, 'listening')
  assert.ok(link.bin.length >= 2)
  assert.ok(link.bin.every((f) => f[0] === 0x56 && frameNo(f) === 7 && (f.length - 5) % 2 === 0 && f.length - 5 <= 3200))
  const n = link.bin.length
  mic.cb!(chunk())
  assert.ok(link.bin.length > n, 'listening 后实时发')
  // 100 ms @48 kHz → 1600 个 16 kHz 采样 = 3200 字节
  assert.equal(link.bin.slice(0, 2).reduce((a, f) => a + f.length - 5, 0) >= 5000, true)
  // 整句更新（不是增量），endpoint 当 final，并自动停
  link.emit('voice.transcript', { id: 'dct_1', role: 'user', status: 'partial', text: '你好' })
  link.emit('voice.transcript', { id: 'other', role: 'user', status: 'partial', text: '别人的' })
  assert.deepEqual(said, [['partial', '你好']])
  link.handlers['voice.dictation.finish'] = async () => ({ text: '你好世界', backend: 'server' })
  link.emit('voice.transcript', { id: 'dct_1', role: 'user', status: 'partial', text: '你好世界', endpoint: true })
  assert.equal(snapshot().phase, 'stopping')
  await flush()
  assert.deepEqual(said.at(-1), ['final', '你好世界'])
  assert.equal(snapshot().phase, 'idle')
  assert.equal(snapshot().reason, null)
  assert.equal(mic.stopped, 1)
  assert.deepEqual(link.reqs.at(-1), { method: 'voice.dictation.finish', params: { dictation_id: 'dct_1' } })
})

test('停止后 Core 不回最终结果：到 FINAL_WAIT_MS 按已识别的收尾，并让 Core 作废这一路', async () => {
  reset()
  const s = startOk('dct_2', 8); start(() => {}); await flush(); s.done(); await flush()
  link.handlers['voice.dictation.finish'] = () => new Promise(() => {})
  stop()
  assert.equal(snapshot().phase, 'stopping')
  await new Promise((r) => setTimeout(r, FINAL_WAIT_MS + 100))
  assert.equal(snapshot().phase, 'idle')
  assert.ok(link.methods().includes('voice.dictation.cancel'))
  assert.equal(mic.stopped, 1)
})

test('迟到的旧 start 回包不关新会话：取消后再开一次，旧回包到了新的一次仍在 listening、新麦克风不被停', async () => {
  reset()
  const first = deferred(), second = deferred()
  const pending = [first, second]
  link.handlers['voice.dictation.start'] = () => pending.shift()!.p
  start(() => {}); await flush()
  cancel()
  assert.equal(mic.stopped, 1, '取消停掉第一次的麦克风')
  start(() => {}); await flush()
  second.resolve({ dictation_id: 'dct_new', stream_no: 11, sample_rate_hz: 16000 }); await flush()
  assert.equal(snapshot().phase, 'listening')
  first.resolve({ dictation_id: 'dct_old', stream_no: 12, sample_rate_hz: 16000 }); await flush()
  assert.equal(snapshot().phase, 'listening', '新的一次不受旧回包影响')
  assert.equal(mic.stopped, 1, '新麦克风没被旧回包停掉')
  assert.ok(link.reqs.some((r) => r.method === 'voice.dictation.cancel' && r.params.dictation_id === 'dct_old'), '旧的那一路让 Core 作废')
  cancel()
})

test('finish 慢（3 秒）才回整句：照样写进框，不被兜底计时器先打掉', async () => {
  reset()
  const s = startOk('dct_slow', 13); const said: [string, string][] = []
  start((k, t) => { said.push([k, t]) }); await flush(); s.done(); await flush()
  link.handlers['voice.dictation.finish'] = () => new Promise((r) => setTimeout(() => r({ text: '慢慢说完' }), 3000))
  stop()
  await new Promise((r) => setTimeout(r, 3200))
  assert.deepEqual(said.at(-1), ['final', '慢慢说完'])
  assert.equal(snapshot().phase, 'idle')
  assert.ok(!link.methods().includes('voice.dictation.cancel'), '没先发 cancel')
})

test('finish 回错误码：idle_timeout → no_speech、busy → server_busy、engine_failed → server_down（码直传）', async () => {
  for (const [code, why] of [['idle_timeout', 'no_speech'], ['busy', 'server_busy'], ['engine_failed', 'server_down']] as const) {
    reset()
    const s = startOk('dct_f', 14); start(() => {}); await flush(); s.done(); await flush()
    link.handlers['voice.dictation.finish'] = async () => { throw { code } }
    stop(); await flush()
    assert.equal(snapshot().phase, 'idle', code)
    assert.equal(snapshot().reason, why, code)
  }
})

test('错误码：busy → server_busy；engine_failed / bad_frame / not_available（不带 model）→ server_down；idle_timeout → no_speech', async () => {
  for (const [code, why] of [['busy', 'server_busy'], ['engine_failed', 'server_down'], ['bad_frame', 'server_down'], ['not_available', 'server_down']] as const) {
    reset()
    const s = startOk(); start(() => {}); await flush()
    s.fail({ code }); await flush()
    assert.equal(snapshot().phase, 'idle', code)
    assert.equal(snapshot().reason, why, code)
    assert.equal(mic.stopped, 1, code + ' 麦克风停掉')
  }
  for (const [code, why] of [['busy', 'server_busy'], ['idle_timeout', 'no_speech'], ['engine_failed', 'server_down']] as const) { // 听的途中 Core 推来 voice.error
    reset()
    const s = startOk(); start(() => {}); await flush(); s.done(); await flush()
    link.emit('voice.error', { id: 'dct_1', error: { code } })
    assert.equal(snapshot().phase, 'idle', code)
    assert.equal(snapshot().reason, why, code)
    assert.equal(mic.stopped, 1)
  }
})

test('getUserMedia 被拒：NotAllowedError → denied、NotFoundError → no_mic、NotReadableError → mic_busy；都不向 Core 发 start', async () => {
  for (const [name, why] of [['NotAllowedError', 'denied'], ['SecurityError', 'denied'], ['NotFoundError', 'no_mic'], ['NotReadableError', 'mic_busy']] as const) {
    reset(); mic.error = { name }
    start(() => {}); await flush()
    assert.equal(snapshot().phase, 'idle', name)
    assert.equal(snapshot().reason, why, name)
    assert.equal(link.reqs.length, 0, name)
  }
})

test('连接断开：收尾（已识别的字留在框里）、停麦克风、原因 server_down；引擎随握手消失', async () => {
  reset()
  const s = startOk(); const said: string[] = []
  start((_, t) => { said.push(t) }); await flush(); s.done(); await flush()
  link.emit('voice.transcript', { id: 'dct_1', role: 'user', status: 'partial', text: '帮我查' })
  link.emit('_disconnected'); await flush()
  assert.equal(snapshot().phase, 'idle')
  assert.equal(snapshot().reason, 'server_down')
  assert.equal(mic.stopped, 1)
  assert.deepEqual(said, ['帮我查'])
  assert.equal(snapshot().engine, 'none')
  link.emit('_connected', hello(ok)); await flush()
  assert.equal(snapshot().engine, 'core')
})

test('取消：向 Core 发 voice.dictation.cancel、停麦克风；启动途中取消不开录音后的识别', async () => {
  reset()
  const s = startOk('dct_3', 9); start(() => {}); await flush(); s.done(); await flush()
  cancel()
  assert.equal(snapshot().phase, 'idle')
  assert.deepEqual(link.reqs.at(-1), { method: 'voice.dictation.cancel', params: { dictation_id: 'dct_3' } })
  assert.equal(mic.stopped, 1)
  // start 还没回就取消：回来以后不进 listening，Core 那一路作废
  reset()
  const s2 = startOk('dct_4', 10); start(() => {}); await flush()
  cancel(); s2.done(); await flush()
  assert.equal(snapshot().phase, 'idle')
  assert.ok(link.reqs.some((r) => r.method === 'voice.dictation.cancel' && r.params.dictation_id === 'dct_4'))
  assert.equal(mic.stopped, 1)
})

test('Core 没模型：握手 no_model 仍选 core；点麦克风回 not_available + model → 阶段 starting 显示进度、不是失败；下好后回到空闲可用', async () => {
  reset()
  link.emit('_connected', hello({ available: false, reason: 'no_model', sample_rate_hz: 16000, max_streams: 2, model: { state: 'missing', have: 0, size: 100 } })); await flush()
  assert.equal(snapshot().engine, 'core')
  link.handlers['voice.dictation.start'] = async () => { throw { code: 'not_available', data: { code: 'not_available', model: { state: 'downloading', have: 10, size: 100 } } } }
  start(() => {}); await flush()
  assert.equal(snapshot().phase, 'starting')
  assert.deepEqual(snapshot().progress, { have: 10, size: 100 })
  assert.equal(snapshot().reason, null)
  assert.equal(mic.stopped, 1, '麦克风轨道停掉')
  link.emit('voice.model', { state: 'downloading', have: 60, size: 100 })
  assert.deepEqual(snapshot().progress, { have: 60, size: 100 })
  assert.equal(snapshot().phase, 'starting')
  link.emit('voice.model', { state: 'ready', have: 100, size: 100 }); await flush()
  assert.equal(snapshot().phase, 'idle')
  assert.equal(snapshot().progress, null)
  assert.equal(snapshot().reason, null)
  assert.equal(snapshot().engine, 'core')
  assert.equal(link.methods().filter((m) => m === 'voice.dictation.start').length, 1, '不自动开麦：用户再点一次才 start')
})

test('Core 下模型失败（voice.model 带 error）→ server_down；等模型时点取消就回空闲', async () => {
  reset()
  link.emit('_connected', hello({ available: false, reason: 'no_model', model: { state: 'missing', have: 0, size: 100 } })); await flush()
  link.handlers['voice.dictation.start'] = async () => { throw { code: 'not_available', data: { model: { state: 'downloading', have: 0, size: 100 } } } }
  start(() => {}); await flush()
  assert.equal(snapshot().phase, 'starting')
  link.emit('voice.model', { state: 'missing', have: 30, size: 100, error: 'network' }); await flush()
  assert.equal(snapshot().phase, 'idle')
  assert.equal(snapshot().reason, 'server_down')
  start(() => {}); await flush()
  assert.equal(snapshot().phase, 'starting')
  cancel()
  assert.equal(snapshot().phase, 'idle')
  assert.equal(snapshot().progress, null)
})

test('新装 Core 要先问（not_available + model.ask）：第一次点只提示要下载、不下；再点一次才调 voice.model.download 并显示进度（D-PRO-11）', async () => {
  reset()
  link.emit('_connected', hello({ available: false, reason: 'no_model', model: { state: 'missing', have: 0, size: 80 * 1048576 } })); await flush()
  link.handlers['voice.dictation.start'] = async () => { throw { code: 'not_available', data: { code: 'not_available', model: { state: 'missing', have: 0, size: 80 * 1048576, ask: true } } } }
  link.handlers['voice.model.download'] = async () => ({ model: { state: 'downloading', have: 0, size: 80 * 1048576 } })
  start(() => {}); await flush()
  assert.equal(snapshot().phase, 'idle')
  assert.equal(snapshot().reason, 'model_ask')
  assert.ok(!link.methods().includes('voice.model.download'), '第一次点不下')
  start(() => {}); await flush()
  assert.ok(link.methods().includes('voice.model.download'), '再点一次才算同意')
  assert.equal(snapshot().phase, 'starting')
  assert.equal(snapshot().reason, null)
  link.emit('voice.model', { state: 'ready', have: 80 * 1048576, size: 80 * 1048576 }); await flush()
  assert.equal(snapshot().phase, 'idle')
})
