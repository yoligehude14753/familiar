// 干什么：加入链接 joinWithLink 的超时与重试策略（lib/join.ts；Mac 网页新用户冒烟 74 F4：经中继 / 公网的第一次握手常要 10–20 s，原来写死 10 s 必超时，第二次通道热了才成功）：
//   握手阶段给上限（局域网 6 s，其余 20 s）；hello 发出去后另外多等 20 s 的回话；被 Core 明确拒绝就停；全连不上才说「连不上」。
// 怎么跑（web/ 下）：npx rolldown test/joinTimeout.test.ts --file /tmp/joinTimeout.test.mjs --platform node && node --test --test-force-exit /tmp/joinTimeout.test.mjs
// 需要：web/node_modules；不连 Core、不连中继，用假连接 + 假计时器（不真等 20 s）。
import './env-stub'
import { test, mock, afterEach, beforeEach } from 'node:test'
import assert from 'node:assert/strict'
import { JOIN, JoinError, joinUsed, joinWithLink, type JoinSocketFactory } from '../src/lib/join'
const JOIN_PREFIX = 'familiar://join#'
import type { ClaimSocket } from '../src/lib/ownMachine'

const b64u = (s: string | Uint8Array) => Buffer.from(s).toString('base64').replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
const RELAY = 'https://relay.example/h/mmg42klgyqzwneis'
const LAN = 'http://192.168.1.20:8443'
const host = 'mmg42klgyqzwneis'
const pub = b64u(Uint8Array.from({ length: 32 }, (_, i) => i))
const link = (roster: string[], t = 'ppt_abc') => JOIN_PREFIX + b64u(JSON.stringify({ v: 1, t, r: roster.map((url) => ({ url })), k: pub, h: host }))

type Fake = ClaimSocket & { url: string; sent: string[]; closed: boolean; open(): void; reply(o: unknown): void }
let socks: Fake[] = []
const factory: JoinSocketFactory = (url) => {
  const s = { url, sent: [] as string[], closed: false, onopen: null, onmessage: null, onclose: null,
    send(x: string) { s.sent.push(x) }, close() { s.closed = true },
    open() { s.onopen?.() }, reply(o: unknown) { s.onmessage?.({ data: JSON.stringify(o) }) } } as unknown as Fake
  socks.push(s)
  return s
}
// 阶段 1（并发探 health）在这是「一条都不通」：直接退回按名册原序逐条握手，正好是这组用例要量的时序
const OFF = { probe: async () => false }
const flush = async () => { for (let i = 0; i < 10; i++) await Promise.resolve() }
// 每一拍先 flush 一次：阶段 1 的探路是微任务，握手计时器是在 flush 之后才挂上的（顺序反过来会少算一整段等待）
const tick = async (ms: number) => { await flush(); mock.timers.tick(ms); await flush() }
const settled = (p: Promise<unknown>) => { const r: { v?: unknown; e?: unknown; done: boolean } = { done: false }; p.then((v) => { r.v = v; r.done = true }, (e) => { r.e = e; r.done = true }); return r }
const OK = { type: 'hello_ok', host_id: host, auth: { host_id: host, core_pub: pub, access_token: 'tok', refresh_token: 'r', expires_in: 3600 } }

beforeEach(() => { socks = []; localStorage.removeItem('pam.session'); mock.timers.enable({ apis: ['setTimeout'] }) })
afterEach(() => mock.timers.reset())

test('中继入口：握手 12 s 才通也能加入（原来 10 s 就放弃，第一次必失败）', async () => {
  const r = settled(joinWithLink(link([RELAY]), factory, OFF))
  await tick(12_000)
  assert.equal(r.done, false, '12 s 还在等')
  socks[0].open(); await flush()
  assert.equal(socks[0].sent.length, 1, '连上后发 hello')
  assert.equal(JSON.parse(socks[0].sent[0]).pairing_token, 'ppt_abc')
  socks[0].reply(OK); await flush()
  assert.equal(r.done, true)
  assert.equal((r.v as { base: string }).base, RELAY)
  assert.equal(joinUsed(link([RELAY])), true, '成功后记下这条链接用过')
})

test('握手上限：局域网 6 s，其余（中继、公网）一律 20 s', async () => {
  for (const [url, ms] of [[RELAY, 20_000], ['https://familiar.example.com', 20_000], [LAN, 6_000]] as const) {
    socks = []
    const r = settled(joinWithLink(link([url]), factory, OFF))
    await tick(ms - 1)
    assert.equal(r.done, false, `${url} 在 ${ms - 1} ms 还在等`)
    await tick(1)
    assert.equal(r.done, true, `${url} 到 ${ms} ms 放弃`)
    assert.ok(r.e instanceof JoinError && r.e.code === 'unreachable')
    assert.equal(socks[0].closed, true)
  }
})

test('hello 发出后单独再等 20 s 回话；到点才算连不上（这时加入码可能已被 Core 用掉）', async () => {
  assert.equal(JOIN.replyMs, 20_000)
  const r = settled(joinWithLink(link([LAN]), factory, OFF))
  await tick(1_000); socks[0].open(); await flush()
  await tick(19_999)
  assert.equal(r.done, false, '握手只给局域网 6 s，但 hello 发出后按回话窗口等，不是 6 s')
  await tick(1)
  assert.equal(r.done, true)
  assert.ok(r.e instanceof JoinError && r.e.code === 'unreachable')
})

test('第一条连不上 → 换名册下一条；第二条成功就用它', async () => {
  const r = settled(joinWithLink(link([LAN, RELAY]), factory, OFF))
  await tick(6_000)
  assert.equal(socks.length, 2, '局域网 6 s 没通，开始试中继')
  socks[1].open(); await flush(); socks[1].reply(OK); await flush()
  assert.equal((r.v as { base: string }).base, RELAY)
})

test('Core 明确拒绝（令牌错 / 用过）就停，不再试后面的地址', async () => {
  const r = settled(joinWithLink(link([LAN, RELAY]), factory, OFF))
  await flush()
  socks[0].open(); await flush(); socks[0].reply({ type: 'error', error: { code: 'unauthorized' } }); await flush()
  assert.equal(r.done, true)
  assert.ok(r.e instanceof JoinError && r.e.code === 'rejected')
  assert.equal(socks.length, 1)
})

test('链接坏了直接按拒绝处理，不开任何连接', async () => {
  await assert.rejects(joinWithLink('familiar://join#xx', factory, OFF), (e: unknown) => e instanceof JoinError && e.code === 'rejected')
  assert.equal(socks.length, 0)
})

test('连接对端直接断开：算这条连不上，继续下一条', async () => {
  const r = settled(joinWithLink(link([LAN, RELAY]), factory, OFF))
  await flush()
  socks[0].onclose?.({ code: 1006 }); await flush()
  assert.equal(socks.length, 2)
  socks[1].onclose?.({ code: 1006 }); await flush()
  assert.ok(r.e instanceof JoinError && r.e.code === 'unreachable')
})
