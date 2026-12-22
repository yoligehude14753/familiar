// 干什么：NoiseSocket.sendBytes（二进制业务帧，语音上行用）：标志位带 2（bit1），超过分片大小时分片、只有最后一片带 bit0，拼回来与原字节一致；没握手完不发。
// 怎么跑（web/ 下）：npx rolldown test/noiseBytes.test.ts --file /tmp/noiseBytes.test.mjs --platform node && node --test /tmp/noiseBytes.test.mjs
// 需要：web/node_modules；不连 Core，用假 WebSocket。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { Cipher, NoiseSocket, STREAM_MAX } from '../src/lib/noise'

class FakeWs { binaryType = ''; sent: Uint8Array[] = []; bufferedAmount = 0; send(b: Uint8Array) { this.sent.push(b) } close() {} }
const key = new Uint8Array(32).fill(7)
function sock() {
  ;(globalThis as any).WebSocket = FakeWs
  const s = new NoiseSocket('wss://x/v1/noise', new Uint8Array(32)) as any
  s.readyState = 1; s.tx = new Cipher(key)
  return { s: s as NoiseSocket, ws: s.ws as FakeWs }
}
const open = (ws: FakeWs) => { const rx = new Cipher(key); return ws.sent.map((c) => rx.decrypt(new Uint8Array(0), c)) }

test('小帧：一条消息，标志位 = 末块(1) | 二进制(2)', () => {
  const { s, ws } = sock()
  assert.equal(s.sendBytes(Uint8Array.from([0x56, 0, 0, 0, 1, 9, 9])), true)
  const m = open(ws)
  assert.equal(m.length, 1)
  assert.equal(m[0][0], 3)
  assert.deepEqual([...m[0].subarray(1)], [0x56, 0, 0, 0, 1, 9, 9])
})

test('超过分片大小：分成多片，前面的只带 2、最后一片带 3，拼回原字节', () => {
  const { s, ws } = sock()
  const b = new Uint8Array(STREAM_MAX * 2 + 10).map((_, i) => i % 251)
  s.sendBytes(b)
  const m = open(ws)
  assert.equal(m.length, 3)
  assert.deepEqual(m.map((x) => x[0]), [2, 2, 3])
  const all = new Uint8Array(b.length); let o = 0
  for (const x of m) { all.set(x.subarray(1), o); o += x.length - 1 }
  assert.deepEqual(all, b)
})

test('握手没完成（没有 tx）不发，返回 false', () => {
  ;(globalThis as any).WebSocket = FakeWs
  const s = new NoiseSocket('wss://x/v1/noise', new Uint8Array(32)) as any
  s.readyState = 1
  assert.equal(s.sendBytes(Uint8Array.of(1)), false)
  assert.equal((s.ws as FakeWs).sent.length, 0)
})
