// 干什么：lib/pcm 的单测：48 kHz / 44.1 kHz 重采样到 16 kHz 的长度和取值、Float32 → s16le、帧头 5 字节（0x56 + 大端 stream_no）、切帧，
//   以及与 Android ServerDictationEngine.frame 同一输入得到同一字节（Kotlin 侧的写法逐字节对照）。
// 怎么跑（web/ 下）：npx rolldown test/pcm.test.ts --file /tmp/pcm.test.mjs --platform node && node --test /tmp/pcm.test.mjs
// 需要：web/node_modules；不依赖浏览器、Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { Resampler, frame, frames, resampleTo16k, toPcm16 } from '../src/lib/pcm'

const ramp = (n: number, rate: number) => Float32Array.from({ length: n }, (_, i) => i / rate) // 值 = 时间（秒），重采样后第 k 个应约等于 k/16000

test('48 kHz 一秒 → 16000 个采样，线性信号的取值落在 k/16000', () => {
  const o = resampleTo16k(ramp(48000, 48000), 48000)
  assert.equal(o.length, 16000)
  for (const k of [0, 1, 777, 15999]) assert.ok(Math.abs(o[k] - k / 16000) < 1e-5, String(k))
})

test('44.1 kHz 一秒 → 16000 个采样，取值落在 k/16000', () => {
  const o = resampleTo16k(ramp(44100, 44100), 44100)
  assert.equal(o.length, 16000)
  for (const k of [0, 1, 777, 15999]) assert.ok(Math.abs(o[k] - k / 16000) < 1e-5, String(k))
})

test('16 kHz 原样返回；分块 push 与整段一次得到同样的结果', () => {
  const x = ramp(480, 16000)
  assert.equal(resampleTo16k(x, 16000), x)
  const whole = resampleTo16k(ramp(4410, 44100), 44100)
  const r = new Resampler(44100), parts: number[] = []
  const src = ramp(4410, 44100)
  for (let i = 0; i < src.length; i += 128) parts.push(...r.push(src.subarray(i, i + 128)))
  assert.equal(parts.length, whole.length)
  for (let i = 0; i < whole.length; i++) assert.ok(Math.abs(parts[i] - whole[i]) < 1e-6, String(i))
})

test('Float32 → 16 位小端：0、满幅、负满幅、超范围截断', () => {
  const b = toPcm16(Float32Array.of(0, 1, -1, 2, -2, 0.5))
  const v = new DataView(b.buffer)
  assert.deepEqual([0, 1, 2, 3, 4, 5].map((i) => v.getInt16(i * 2, true)), [0, 32767, -32768, 32767, -32768, 16384])
  assert.deepEqual([...b.subarray(2, 4)], [0xff, 0x7f]) // 32767 小端
})

test('帧头：0x56 + stream_no 大端 4 字节 + PCM；奇数字节报错', () => {
  const f = frame(0x01020304, Uint8Array.of(0x10, 0x20))
  assert.deepEqual([...f], [0x56, 1, 2, 3, 4, 0x10, 0x20])
  assert.throws(() => frame(1, Uint8Array.of(1)))
})

// Android：frame(streamNo, ShortArray, n) = 0x56 | putInt(streamNo) 大端 | 每个 short 小端。同一输入 [1, -2, 0x1234, -32768]、stream_no 258：
test('与 Android ServerDictationEngine.frame 同一输入得到同一字节', () => {
  const shorts = [1, -2, 0x1234, -32768]
  const pcm = new Uint8Array(shorts.length * 2), dv = new DataView(pcm.buffer)
  shorts.forEach((s, i) => dv.setInt16(i * 2, s, true))
  const expected = [0x56, 0, 0, 1, 2, 0x01, 0x00, 0xfe, 0xff, 0x34, 0x12, 0x00, 0x80]
  assert.deepEqual([...frame(258, pcm)], expected)
})

test('切帧：每帧最多 maxSamples 个采样，帧头都带同一个 stream_no，拼回原字节', () => {
  const pcm = new Uint8Array(2 * 250).map((_, i) => i % 256)
  const fs = frames(9, pcm, 100)
  assert.deepEqual(fs.map((f) => f.length), [205, 205, 105])
  assert.ok(fs.every((f) => f[0] === 0x56 && new DataView(f.buffer, f.byteOffset).getUint32(1) === 9))
  const back = new Uint8Array(pcm.length); let o = 0
  for (const f of fs) { back.set(f.subarray(5), o); o += f.length - 5 }
  assert.deepEqual(back, pcm)
  assert.deepEqual(frames(9, new Uint8Array(0)), [])
})
