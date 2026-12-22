// 干什么：lib/bulkConn.ts 第二条加密连接——hello 字段、中继地址带 kind=bulk、复用同一条、空闲才关、断了下次取新票重连、旧 Core 不反复取票、被拒退回 null、并发共用一次握手。
// 怎么跑（web/ 下）：npx rolldown test/bulkConn.test.ts --file /tmp/bulkConn.test.mjs --platform node && node --test /tmp/bulkConn.test.mjs
// 需要：web/node_modules；不连 Core，用假 NoiseSocket。
import './env-stub'
import { test, beforeEach } from 'node:test'
import assert from 'node:assert/strict'
import { bindBulk, bulkIsOpen, bulkOpened, bulkTunnel, bulkUrl, setBulkIdleMs, sweepBulk, BULK_IDLE_MS } from '../src/lib/bulkConn'

class FakeSock {
  static all: FakeSock[] = []
  onopen: (() => void) | null = null
  onmessage: ((m: { data: string }) => void) | null = null
  onclose: ((e: { code: number }) => void) | null = null
  onerror: (() => void) | null = null
  onstream: ((f: Uint8Array) => void) | null = null
  sent: string[] = []
  closed = false
  constructor(public url: string, public reply: (hello: any) => any = () => ({ type: 'hello_ok', mode: 'bulk', idle_s: 60 })) { FakeSock.all.push(this); queueMicrotask(() => this.onopen?.()) }
  send(s: string) { this.sent.push(s); const r = this.reply(JSON.parse(s)); if (r) queueMicrotask(() => this.onmessage?.({ data: JSON.stringify(r) })) }
  close(code = 1000) { if (this.closed) return; this.closed = true; queueMicrotask(() => this.onclose?.({ code })) }
}
class FakeTunnel { failed = false; active = 0; constructor(public sock: FakeSock) {} fail() { this.failed = true } }

let n = 0
const target = (over: Partial<Parameters<typeof bindBulk>[0] & object> = {}, reply?: (h: any) => any) => ({
  url: 'wss://r.example/h/abcdefghijklmnop/v1/noise', nodeId: 'phone-1',
  open: (u: string) => new FakeSock(u, reply) as any, mk: (s: any) => new FakeTunnel(s) as any,
  ticket: async () => 'tk' + ++n, ...over,
})

beforeEach(() => { bindBulk(null); setBulkIdleMs(BULK_IDLE_MS); FakeSock.all = []; n = 0 })

test('hello 带 mode=bulk、票据、设备 id，不带令牌；中继地址加 kind=bulk，其他入口不加', async () => {
  assert.equal(bulkUrl('wss://r.example/h/abcdefghijklmnop/v1/noise'), 'wss://r.example/h/abcdefghijklmnop/v1/noise?kind=bulk')
  assert.equal(bulkUrl('ws://203.0.113.9:28810/v1/noise'), 'ws://203.0.113.9:28810/v1/noise')
  bindBulk(target())
  assert.ok(await bulkTunnel())
  const s = FakeSock.all[0]
  assert.equal(s.url, 'wss://r.example/h/abcdefghijklmnop/v1/noise?kind=bulk')
  const h = JSON.parse(s.sent[0])
  assert.deepEqual(h, { type: 'hello', mode: 'bulk', ticket: 'tk1', node_id: 'phone-1' })
})

test('开着就复用；并发请求共用一次握手', async () => {
  bindBulk(target())
  const [a, b] = await Promise.all([bulkTunnel(), bulkTunnel()])
  assert.ok(a && a === b)
  assert.equal(FakeSock.all.length, 1)
  assert.ok((await bulkTunnel()) === a)
  assert.equal(FakeSock.all.length, 1)
})

test('没有在途流且空闲才关；关后再用重新取票；有在途流不关', async () => {
  setBulkIdleMs(100)
  bindBulk(target())
  const a = (await bulkTunnel()) as any
  sweepBulk(Date.now() + 50); assert.equal(bulkIsOpen(), true)
  a.active = 1; sweepBulk(Date.now() + 5000); assert.equal(bulkIsOpen(), true, '有在途流不算空闲')
  a.active = 0; sweepBulk(Date.now() + 10_000); assert.equal(bulkIsOpen(), false)
  const b = await bulkTunnel()
  assert.ok(b && b !== a)
  assert.deepEqual(FakeSock.all.map((s) => JSON.parse(s.sent[0]).ticket), ['tk1', 'tk2'])
})

test('对端断开：在途的流失败，下一次取新票重连', async () => {
  bindBulk(target())
  const before = bulkOpened()
  const a = (await bulkTunnel()) as any
  FakeSock.all[0].close(1006)
  await new Promise((r) => setTimeout(r, 5))
  assert.equal(a.failed, true); assert.equal(bulkIsOpen(), false)
  assert.ok(await bulkTunnel())
  assert.equal(bulkOpened() - before, 2)
  assert.equal(JSON.parse(FakeSock.all[1].sent[0]).ticket, 'tk2')
})

test('旧 Core 没有 bulk.ticket：返回 null、不再反复取票；换了聊天连接才重试', async () => {
  let asked = 0
  bindBulk(target({ ticket: async () => { asked++; throw Object.assign(new Error('x'), { code: 'unknown_method' }) } }))
  assert.equal(await bulkTunnel(), null); assert.equal(await bulkTunnel(), null)
  assert.equal(asked, 1)
  bindBulk(target())
  assert.ok(await bulkTunnel())
})

test('Core 拒绝（票据无效 / 只局域网等）：返回 null，不留半开连接', async () => {
  bindBulk(target({}, () => ({ type: 'error', error: { code: 'unauthorized', message: 'x' } })))
  assert.equal(await bulkTunnel(), null)
  assert.equal(bulkIsOpen(), false)
})

test('没有聊天连接：没有第二条', async () => {
  assert.equal(await bulkTunnel(), null)
})
