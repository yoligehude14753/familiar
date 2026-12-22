// 干什么：lib/tunnel.ts 的 WS 流（只连着中继时云电脑查看页的 WebSocket 走 Noise 隧道）：REQ 带 ws:true、101 后经端口收发、
//         大消息分块拼回、文本 / 二进制标志、401 → 4401 关闭、没有隧道立刻关、查看器只放 /v1/ws、websockify 和本机核画面流 screencast。
// 怎么跑（web/ 下）：npx rolldown test/tunnelWs.test.ts --file /tmp/tunnelWs.test.mjs --platform node && node --test /tmp/tunnelWs.test.mjs
// 需要：web/node_modules；不连 Core，用假 NoiseSocket。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { Tunnel, setTunnel, bridgeWsPort, openTunnelWs } from '../src/lib/tunnel'
import { STREAM_MAX } from '../src/lib/noise'

const dec = new TextDecoder(), enc = new TextEncoder()
class FakeSock {
  sent: Uint8Array[] = []
  onstream: ((f: Uint8Array) => void) | null = null
  bufferedAmount = 0
  sendStream(f: Uint8Array) { this.sent.push(f.slice()) }
  /** Core 发一帧给端 */
  push(sid: number, kind: number, p: Uint8Array = new Uint8Array(0)) {
    const f = new Uint8Array(5 + p.length); new DataView(f.buffer).setUint32(0, sid); f[4] = kind; f.set(p, 5); this.onstream?.(f)
  }
}
const sid = (f: Uint8Array) => new DataView(f.buffer, f.byteOffset).getUint32(0)
/** MessagePort 投递是异步的：等到条件成立（最多 2 s），不靠固定的睡眠 */
async function until(f: () => boolean) { for (let i = 0; i < 200 && !f(); i++) await new Promise((r) => setTimeout(r, 10)); assert.ok(f(), 'timeout') }

function portPair() {
  const ch = new MessageChannel(), got: any[] = []
  ch.port1.onmessage = (e) => got.push(e.data)
  return { mine: ch.port1, theirs: ch.port2, got }
}

test('WS 流：101 后收发、分块拼回、端关闭发 END', async () => {
  const sock = new FakeSock(), t = new Tunnel(sock as any)
  setTunnel(t)
  const { mine, theirs, got } = portPair()
  bridgeWsPort(theirs, '/v1/browser/websockify?task=a&access_token=x', ['binary'])
  const req = JSON.parse(dec.decode(sock.sent[0].subarray(5)))
  assert.equal(sock.sent[0][4], 1)
  assert.deepEqual([req.ws, req.flow, req.body, req.path, req.protocols], [true, true, true, '/v1/browser/websockify?task=a&access_token=x', ['binary']])
  const id = sid(sock.sent[0])
  sock.push(id, 4, enc.encode(JSON.stringify({ status: 101, headers: [['Sec-WebSocket-Protocol', 'binary']] })))
  await until(() => got.length >= 1)
  assert.deepEqual(got.shift(), { t: 'open', protocol: 'binary' })
  // Core → 端：一条二进制消息分两块
  sock.push(id, 5, new Uint8Array([0x02, 1, 2, 3])); sock.push(id, 5, new Uint8Array([0x82, 4, 5]))
  sock.push(id, 5, new Uint8Array([0x81, ...enc.encode('hi')]))
  await until(() => got.length >= 2)
  assert.equal(got[0].t, 'msg'); assert.deepEqual([...new Uint8Array(got[0].data)], [1, 2, 3, 4, 5])
  assert.deepEqual(got[1], { t: 'msg', data: 'hi' })
  // 端 → Core：大于一块的消息分块，只有最后一块带 0x80
  const big = new Uint8Array(STREAM_MAX * 2).map((_, i) => i & 0xff)
  sock.sent = []
  mine.postMessage({ t: 'send', data: big.buffer }, [big.buffer])
  await until(() => sock.sent.filter((f) => f[4] === 2).length >= 3)
  const bodies = sock.sent.filter((f) => f[4] === 2)
  assert.equal(bodies.length, 3)
  assert.deepEqual(bodies.map((f) => f[5]), [0x02, 0x02, 0x82])
  assert.ok(bodies.every((f) => f.length <= STREAM_MAX))
  assert.equal(bodies.reduce((n, f) => n + f.length - 6, 0), STREAM_MAX * 2)
  mine.postMessage({ t: 'send', data: 'txt' }); await until(() => sock.sent.filter((f) => f[4] === 2).length >= 4)
  assert.deepEqual([...sock.sent.at(-1)!.subarray(5)], [0x81, ...enc.encode('txt')])
  mine.postMessage({ t: 'close' }); await until(() => sock.sent.at(-1)![4] === 3)
  assert.equal(sock.sent.at(-1)![4], 3)
  setTunnel(null)
})

test('WS 流：网关拒了（401）→ close 4401；连接断了 → 1006；没有隧道 → 立刻 1006', async () => {
  const sock = new FakeSock(), t = new Tunnel(sock as any)
  setTunnel(t)
  const a = portPair()
  bridgeWsPort(a.theirs, '/v1/ws', [])
  const id = sid(sock.sent[0])
  sock.push(id, 4, enc.encode(JSON.stringify({ status: 401, headers: [] }))); sock.push(id, 6)
  await until(() => a.got.length >= 1)
  assert.deepEqual(a.got, [{ t: 'close', code: 4401 }])
  const b = portPair()
  bridgeWsPort(b.theirs, '/v1/ws', [])
  const id2 = sid(sock.sent.at(-1)!)
  sock.push(id2, 4, enc.encode(JSON.stringify({ status: 101, headers: [] })))
  setTunnel(null) // Noise 断了
  await until(() => b.got.length >= 2)
  assert.deepEqual(b.got, [{ t: 'open', protocol: '' }, { t: 'close', code: 1006 }])
  const c = portPair()
  bridgeWsPort(c.theirs, '/v1/ws', [])
  await until(() => c.got.length >= 1)
  assert.deepEqual(c.got, [{ t: 'close', code: 1006 }])
})

test('查看器只放 /v1/ws、websockify 和 screencast', async () => {
  const sock = new FakeSock()
  setTunnel(new Tunnel(sock as any))
  for (const path of ['/v1/files/x', '/v1/wsx', '/v1/browser/websockify', '/v1/browser/screencast', '/v1/browser/screencastx?task=a', 42]) {
    const p = portPair()
    openTunnelWs(p.theirs, { path })
    await until(() => p.got.length >= 1)
    assert.deepEqual(p.got, [{ t: 'close', code: 1008 }], String(path))
  }
  assert.equal(sock.sent.length, 0)
  openTunnelWs(portPair().theirs, { path: '/v1/browser/websockify?task=a', protocols: ['binary', 3] })
  openTunnelWs(portPair().theirs, { path: '/v1/ws' })
  openTunnelWs(portPair().theirs, { path: '/v1/browser/screencast?task=a', protocols: [] })
  assert.deepEqual(sock.sent.map((f) => JSON.parse(dec.decode(f.subarray(5))).protocols), [['binary'], [], []])
  setTunnel(null)
})
