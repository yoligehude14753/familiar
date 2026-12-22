// 干什么：握手上限 20 s（局域网 6 s）、重试封顶 15 s 带抖动、入口并发赛跑（首选慢 / 失败 → 下一条，先 hello_ok 的为准）、最近成功入口缓存（切网作废）。
// 怎么跑（web/ 下）：npx rolldown test/connRace.test.ts --file /tmp/connRace.test.mjs --platform node && node --test /tmp/connRace.test.mjs
// 需要：web/node_modules；不连 Core，用假 WebSocket / fetch。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { CoreClient } from '../src/lib/client'
import { NET, ROUTE, RouteStats, backoffDelay, helloTimeoutFor, jitteredBackoff, raceAlternate } from '../src/lib/net'

const DEFAULT_BACKOFF = [...NET.backoffMs]

// ---------- 纯逻辑 ----------
test('握手上限：局域网 6 s，其余一律 20 s', () => {
  assert.equal(helloTimeoutFor('http://192.168.1.5:18810'), 6_000)
  assert.equal(helloTimeoutFor('http://localhost:18810'), 6_000)
  assert.equal(helloTimeoutFor('http://10.0.0.8:18810'), 6_000)
  assert.equal(helloTimeoutFor('https://familiar.example.com'), 20_000)
  assert.equal(helloTimeoutFor('https://relay.example.com/h/abcdefghij234567'), 20_000)
  assert.equal(helloTimeoutFor('http://1.2.3.4:18810'), 20_000) // 国内明文公网入口：原来 12 s
  assert.equal(helloTimeoutFor('http://100.100.1.2:18810'), 20_000) // tailnet
  assert.equal(NET.raceDelayMs, 1_500)
})

test('退避：0.5 起 ×2 封顶 15 s，之后一直 15 s（没有 60 s）', () => {
  assert.deepEqual(DEFAULT_BACKOFF, [0, 500, 1000, 2000, 4000, 8000, 15000])
  assert.deepEqual([0, 1, 2, 3, 4, 5, 6, 7, 20, 5000].map((n) => backoffDelay(n)), [0, 500, 1000, 2000, 4000, 8000, 15000, 15000, 15000, 15000])
})

test('抖动只缩短、不超过 25%，各次不同', () => {
  assert.deepEqual([0, 1, 2, 6, 9].map((n) => jitteredBackoff(n, () => 1)), [0, 375, 750, 11250, 11250]) // 抖到最短
  assert.deepEqual([0, 1, 2, 6, 9].map((n) => jitteredBackoff(n, () => 0)), [0, 500, 1000, 15000, 15000]) // 不抖
  let seed = 7
  const rnd = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647 }
  const ds = Array.from({ length: 60 }, () => jitteredBackoff(10, rnd))
  assert.ok(ds.every((d) => d >= 11250 && d <= 15000), ds.join(','))
  assert.ok(new Set(ds).size > 20, '没错开')
  assert.equal(jitteredBackoff(6, () => 5), 11250) // rnd 越界按 1 算
})

const kinds = { lan: 'lan', pub: 'public', tail: 'tailscale', relay: 'relay' }
const E = (url: string, kind: string) => ({ url, kind })
const lan = E('http://192.168.1.5:18810', kinds.lan), pub = E('https://familiar.example.com', kinds.pub), tail = E('http://100.100.1.2:18810', kinds.tail), relay = E('https://relay.example.com/h/abcdefghij234567', kinds.relay)

test('赛跑的下一条：不含首选；档位低的先；同档按代价；失败过的靠后；降档的最后', () => {
  const st = new RouteStats()
  assert.equal(raceAlternate(pub.url, [pub, relay, tail], st)?.url, tail.url)
  assert.equal(raceAlternate(pub.url, [pub, relay], st)?.url, relay.url)
  assert.equal(raceAlternate(pub.url, [pub], st), undefined)
  assert.equal(raceAlternate(pub.url, [], st), undefined)
  st.ok(pub.url, 900); st.ok(tail.url, 200)
  assert.equal(raceAlternate(relay.url, [relay, pub, tail], st)?.url, tail.url)
  st.fail(tail.url)
  assert.equal(raceAlternate(relay.url, [relay, pub, tail], st)?.url, pub.url) // 最近失败的靠后
  assert.equal(raceAlternate(pub.url, [pub, tail], st)?.url, tail.url) // 只剩它时仍选它
  const d = new RouteStats()
  d.handshakeFail(pub.url); d.handshakeFail(pub.url)
  assert.equal(raceAlternate(tail.url, [tail, pub, relay], d)?.url, relay.url)
})

test('最近成功入口：hello_ok 记下，该入口失败 / 心跳慢 / 清空（切网）作废；探测通不算；Core 要重启期间的失败不算', () => {
  const st = new RouteStats()
  assert.equal(st.lastGood(), undefined)
  st.ok(pub.url, 300); assert.equal(st.lastGood(), undefined)
  st.handshakeOk(pub.url); assert.equal(st.lastGood(), pub.url)
  st.fail(lan.url); assert.equal(st.lastGood(), pub.url) // 别的入口失败不影响
  st.echo(pub.url, 300); assert.equal(st.lastGood(), pub.url)
  st.echo(pub.url, NET.probeHttpsMs + 1); assert.equal(st.lastGood(), undefined) // 比探测上限还慢 = 失败
  st.handshakeOk(tail.url); st.handshakeFail(tail.url); assert.equal(st.lastGood(), undefined)
  st.handshakeOk(pub.url); st.clear(); assert.equal(st.lastGood(), undefined)
  st.handshakeOk(pub.url); st.holdForRestart(); st.fail(pub.url); st.handshakeFail(pub.url); assert.equal(st.lastGood(), pub.url)
  assert.ok(ROUTE.restartHoldMs > 0)
})

// ---------- CoreClient：假 WebSocket ----------
const g = globalThis as any
let opened: string[] = []
let closed: string[] = []
/** url 含 hang：开了不回 hello_ok；slow：开了、hello_ok 慢 SLOW_MS；fail：开连接就失败（1006）；其余：快速 hello_ok */
const SLOW_MS = 400
class FakeWS {
  readyState = 0
  onopen: any = null; onmessage: any = null; onclose: any = null; onerror: any = null
  constructor(public url: string) {
    opened.push(url)
    setTimeout(() => {
      if (this.readyState === 3) return
      if (url.includes('fail')) { this.readyState = 3; this.onclose?.({ code: 1006 }); return }
      this.readyState = 1; this.onopen?.()
    }, 1)
  }
  send(s: string) {
    const f = JSON.parse(s)
    if (f.type === 'hello' && !this.url.includes('hang')) setTimeout(() => { if (this.readyState === 1) this.onmessage?.({ data: JSON.stringify({ type: 'hello_ok', core_id: 'c1', seq: 0, role: 'primary' }) }) }, this.url.includes('slow') ? SLOW_MS : 1)
    if (f.type === 'req') setTimeout(() => this.onmessage?.({ data: JSON.stringify({ type: 'res', id: f.id, ok: true, result: {} }) }), 1)
  }
  close() { if (this.readyState === 3) return; this.readyState = 3; closed.push(this.url); setTimeout(() => this.onclose?.({ code: 1000 }), 0) }
}
g.WebSocket = FakeWS
let fetches = 0
g.fetch = () => { fetches++; return Promise.reject(new Error('offline')) } // health 都探不通：选路退回按名册顺序轮着试（盲连）

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))
const session = (base: string, more: string[] = []) => ({
  access_token: 'pat_a', refresh_token: 'prt_a', expires_in: 3600, owner_id: 'o', base, node_id: 'n', saved_at: 0,
  roster: more.map((url, i) => ({ core_id: 'c1', url, priority: i })),
}) as any
async function until(f: () => boolean, ms = 3000) { const t0 = Date.now(); while (!f()) { if (Date.now() - t0 > ms) return false; await sleep(5) } return true }
const setFast = (race = 150) => { NET.helloTimeoutMs = 20_000; NET.authTimeoutMs = 60; NET.backoffMs = [0, 0, 0, 0]; NET.probeHttpMs = NET.probeHttpsMs = 30; NET.lanWaitMs = 20; NET.raceDelayMs = race }

test('首选入口慢：到点并发起下一条，先 hello_ok 的为准，输的被关', async () => {
  setFast(100); opened = []; closed = []
  const c = new CoreClient(session('http://slow.lan', ['http://ok.lan']))
  c.start()
  assert.ok(await until(() => c.info.state === 'connected'), `没连上：${c.info.state} ${opened.join(',')}`)
  assert.deepEqual(opened, ['ws://slow.lan/v1/ws', 'ws://ok.lan/v1/ws'])
  assert.equal((c as any).via, 'http://ok.lan')
  assert.ok(await until(() => closed.includes('ws://slow.lan/v1/ws')), '输掉的首选没被关')
  await sleep(SLOW_MS + 100) // 首选的迟到 hello_ok 不能改变结果
  assert.equal((c as any).via, 'http://ok.lan')
  assert.equal(c.info.state, 'connected')
  assert.equal(c.info.error, undefined)
  c.stop()
})

test('首选入口快：下一条从不打开', async () => {
  setFast(300); opened = []; closed = []
  const c = new CoreClient(session('http://ok.lan', ['http://ok2.lan']))
  c.start()
  assert.ok(await until(() => c.info.state === 'connected'))
  await sleep(450) // 过了赛跑延迟
  assert.deepEqual(opened, ['ws://ok.lan/v1/ws'])
  assert.equal((c as any).via, 'http://ok.lan')
  c.stop()
})

test('首选入口一开就失败：下一条立刻起，不等赛跑延迟；首选记一次握手失败', async () => {
  setFast(60_000); opened = []; closed = []
  const c = new CoreClient(session('http://fail.lan', ['http://ok.lan']))
  c.start()
  assert.ok(await until(() => c.info.state === 'connected', 1000), `没连上：${c.info.state} ${opened.join(',')}`)
  assert.deepEqual(opened, ['ws://fail.lan/v1/ws', 'ws://ok.lan/v1/ws'])
  const st = (c as any).route as RouteStats
  assert.ok(st.failRate('http://fail.lan')! > st.failRate('http://ok.lan')!, '首选的握手失败没记，或赢的也被记了失败') // 探测全不通时两条起点相同；赢的 hello_ok 后失败率下降，输的握手失败上升
  c.stop()
})

test('两条都失败才算一次失败，退避后整体重来', async () => {
  setFast(60_000); opened = []; closed = []
  const c = new CoreClient(session('http://fail.lan', ['http://fail2.lan']))
  c.start()
  assert.ok(await until(() => opened.length >= 4, 1500), `${opened.join(',')}`)
  assert.deepEqual(opened.slice(0, 4), ['ws://fail.lan/v1/ws', 'ws://fail2.lan/v1/ws', 'ws://fail2.lan/v1/ws', 'ws://fail.lan/v1/ws']) // 第二轮首选按名册轮转到第二条
  c.stop()
})

test('握手上限到点关掉卡住的首选，下一条接上', async () => {
  setFast(60_000); NET.helloTimeoutMs = 80; opened = []; closed = []
  const c = new CoreClient(session('http://hang.lan', ['http://ok.lan']))
  c.start()
  assert.ok(await until(() => c.info.state === 'connected', 1500), `没连上：${c.info.state} ${opened.join(',')}`)
  assert.deepEqual(opened, ['ws://hang.lan/v1/ws', 'ws://ok.lan/v1/ws'])
  c.stop()
})

test('最近成功入口：断开后先直连它，不先探 health、不先试名册第一条；切网作废后回到平常选路', async () => {
  setFast(60_000); opened = []; closed = []; fetches = 0
  const handlers: Record<string, ((e?: unknown) => void)[]> = {}
  g.addEventListener = (t: string, f: () => void) => { (handlers[t] ??= []).push(f) }
  const c = new CoreClient(session('http://fail.lan', ['http://ok.lan']))
  c.start()
  assert.ok(await until(() => c.info.state === 'connected'), opened.join(','))
  assert.equal(((c as any).route as RouteStats).lastGood(), 'http://ok.lan')
  // 断开（对端掉线）：下一轮先直连 ok.lan
  opened = []; fetches = 0
  const ws = (c as any).ws
  ws.readyState = 3; ws.onclose({ code: 1006 })
  assert.ok(await until(() => c.info.state === 'connected' && opened.length > 0), `${c.info.state} ${opened.join(',')}`)
  assert.equal(opened[0], 'ws://ok.lan/v1/ws')
  assert.equal(fetches, 0, '直连最近成功的入口时不该先探 health')
  // 切网：缓存作废，回到平常选路（health 全不通 → 名册顺序盲连，第一条是 fail.lan）
  handlers['pam-net-change']?.forEach((f) => f())
  assert.equal(((c as any).route as RouteStats).lastGood(), undefined)
  c.stop()
  g.addEventListener = () => {}
})

test('切网时掐掉在途的尝试：新尝试起来，旧入口的迟到回调不记失败、不排重试', async () => {
  setFast(60_000); opened = []; closed = []
  const f0 = g.fetch
  g.fetch = () => Promise.resolve(new Response('{}')) // health 通：选路不往 stats 里记失败，下面才看得出握手失败有没有被记
  const handlers: Record<string, ((e?: unknown) => void)[]> = {}
  g.addEventListener = (t: string, f: () => void) => { (handlers[t] ??= []).push(f) }
  const c = new CoreClient(session('http://hang.lan'))
  c.start()
  assert.ok(await until(() => opened.length === 1))
  handlers['pam-net-change']?.forEach((f) => f()) // 没连着：跳过退避立即重连
  assert.ok(await until(() => opened.length >= 2), opened.join(','))
  assert.ok(closed.includes('ws://hang.lan/v1/ws'), '旧尝试没被关')
  assert.equal(((c as any).route as RouteStats).failRate('http://hang.lan'), 0, '切网掐的尝试不能记成入口握手失败')
  c.stop()
  g.addEventListener = () => {}; g.fetch = f0
})
