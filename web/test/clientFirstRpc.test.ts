// 干什么：刚连上的首批请求（node.register / feed.list / chat.history…）没有任何回音时，不等 30 s 超时——先 ping 探一下，探不通判死路、断开换路；
//   合法的慢（有回包 / ping 有回音）不换；写请求换路后不重发；防抖（连续换路封顶）。对应 Android FirstRequestReroutingTest。
// 怎么跑（web/ 下）：npx rolldown test/clientFirstRpc.test.ts --file /tmp/clientFirstRpc.test.mjs --platform node && node --test /tmp/clientFirstRpc.test.mjs
// 需要：web/node_modules；不连 Core，用假 WebSocket / fetch。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { CoreClient } from '../src/lib/client'
import { NET, ROUTE, resendSafe } from '../src/lib/net'

NET.helloTimeoutMs = 200
NET.authTimeoutMs = 60
NET.backoffMs = [0, 0, 0, 0]
NET.probeHttpMs = NET.probeHttpsMs = 30
NET.lanWaitMs = 20
ROUTE.firstReplyMs = 100
ROUTE.firstProbeMs = 100
ROUTE.deadPathCooldownMs = 0
ROUTE.maxDeadPathReroutes = 2

const g = globalThis as any
// 在探测计时前创建响应，避免 Node 首次初始化 Response 的开销盖过备用入口的 20 ms 延迟。
const health = new Response('{}')
g.fetch = (url: string) => new Promise((r) => setTimeout(() => r(health.clone()), String(url).includes('ok.lan') ? 20 : 0))
let opened: string[] = []
let hellos: any[] = []
let reqs: { url: string; method: string; params?: any }[] = []
let pings: string[] = []
/** url 含 dead：hello_ok 之后什么都不回（死路）；slow：req 150 ms 后回、ping 不回；alive：req 500 ms 后回、ping 立即回；half：只回第一个 req；其余：立即回 */
class FakeWS {
  readyState = 0
  onopen: any = null; onmessage: any = null; onclose: any = null; onerror: any = null
  private first = true
  constructor(public url: string) {
    opened.push(url)
    setTimeout(() => { this.readyState = 1; this.onopen?.() }, 1)
  }
  private reply(id: string, ms: number) { setTimeout(() => { if (this.readyState === 1) this.onmessage?.({ data: JSON.stringify({ type: 'res', id, ok: true, result: { from: this.url } }) }) }, ms) }
  send(s: string) {
    const f = JSON.parse(s)
    if (f.type === 'hello') {
      hellos.push(f)
      setTimeout(() => this.onmessage?.({ data: JSON.stringify({ type: 'hello_ok', core_id: 'c1', seq: 0, role: 'primary' }) }), 1)
    }
    if (f.type === 'ping') {
      pings.push(this.url)
      if (this.url.includes('alive')) setTimeout(() => this.onmessage?.({ data: JSON.stringify({ type: 'pong' }) }), 1)
      else if (!this.url.includes('dead') && !this.url.includes('slow') && !this.url.includes('half')) setTimeout(() => this.onmessage?.({ data: JSON.stringify({ type: 'pong' }) }), 1)
    }
    if (f.type === 'req') {
      reqs.push({ url: this.url, method: f.method, params: f.params })
      if (this.url.includes('dead')) return
      if (this.url.includes('half')) { if (this.first) { this.first = false; this.reply(f.id, 1) } return }
      this.reply(f.id, this.url.includes('slow') ? 150 : this.url.includes('alive') ? 500 : 1)
    }
  }
  close() { if (this.readyState === 3) return; this.readyState = 3; setTimeout(() => this.onclose?.({ code: 1000 }), 0) }
}
g.WebSocket = FakeWS

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))
const session = (base: string, more: string[] = []) => ({
  access_token: 'pat_a', refresh_token: 'prt_a', expires_in: 3600, owner_id: 'o', base, node_id: 'n', saved_at: 0,
  roster: more.map((url, i) => ({ core_id: 'c1', url, priority: i })),
}) as any
async function until(f: () => boolean, ms = 3000) { const t0 = Date.now(); while (!f()) { if (Date.now() - t0 > ms) return false; await sleep(5) } return true }
const reset = () => { opened = []; hellos = []; reqs = []; pings = [] }
const up = (c: CoreClient) => c.info.state === 'connected'

test('首批请求没回音、ping 也没回音：不等 30 s，换到下一条入口；读请求在新连接上补发一次', async () => {
  reset()
  const c = new CoreClient(session('http://dead.lan', ['http://ok.lan']))
  c.start()
  assert.ok(await until(() => up(c)))
  assert.ok(opened[0].includes('dead'), `首选应是 dead：${opened.join(',')}`)
  const t0 = Date.now()
  const r = await c.request('feed.list', { mine: 1 }, 30_000) // 带个记号：连上后 jobs 预取也会发 feed.list，数补发次数只数这一条
  assert.ok(Date.now() - t0 < 3000, `应远小于 30 s：${Date.now() - t0} ms`)
  assert.ok(String(r.from).includes('ok.lan'), `回包应来自新入口：${r.from}`)
  assert.ok(opened.some((u) => u.includes('ok.lan')))
  assert.ok(hellos.length >= 2 && hellos.every(h => h.lazy_widget_html === true && h.connection_role === 'reader'))
  assert.ok(pings.some((u) => u.includes('dead')), '换路前应当探过一次')
  assert.equal(reqs.filter((q) => q.url.includes('ok.lan') && q.method === 'feed.list' && q.params?.mine).length, 1, JSON.stringify(reqs))
  c.stop()
})

test('写请求换路后不自动重发', async () => {
  reset()
  const c = new CoreClient(session('http://dead.lan', ['http://ok.lan']))
  c.start()
  assert.ok(await until(() => up(c)))
  await assert.rejects(() => c.request('devices.remove', { node_id: 'x' }, 30_000), (e: any) => e.code === 'disconnected')
  assert.ok(await until(() => opened.some((u) => u.includes('ok.lan')) && up(c)))
  await sleep(150)
  assert.equal(reqs.filter((q) => q.method === 'devices.remove').length, 1, '写请求只在死路上发过一次')
  assert.ok(!reqs.some((q) => q.url.includes('ok.lan') && q.method === 'devices.remove'))
  c.stop()
})

test('合法的慢：回包在探测窗口内到了，不换路', async () => {
  reset()
  const c = new CoreClient(session('http://slow.lan', ['http://ok.lan']))
  c.start()
  assert.ok(await until(() => up(c)))
  const r = await c.request('feed.list', {}, 30_000)
  assert.ok(String(r.from).includes('slow.lan'))
  await sleep(200)
  assert.equal(opened.length, 1)
  c.stop()
})

test('合法的慢：回包很晚，但 ping 有回音（链路活着），不换路、等到回包', async () => {
  reset()
  const c = new CoreClient(session('http://alive.lan', ['http://ok.lan']))
  c.start()
  assert.ok(await until(() => up(c)))
  const r = await c.request('feed.list', {}, 30_000)
  assert.ok(String(r.from).includes('alive.lan'))
  assert.ok(pings.some((u) => u.includes('alive')))
  assert.equal(opened.length, 1)
  c.stop()
})

test('这条连接已经回过包：之后的请求只走原来的超时，不触发首批判定', async () => {
  reset()
  const c = new CoreClient(session('http://half.lan', ['http://ok.lan']))
  c.start()
  assert.ok(await until(() => up(c)))
  await sleep(50) // 等 hello_ok 后自发的 core.status 拿到那条唯一的回包
  await assert.rejects(() => c.request('feed.list', {}, 500), (e: any) => e.code === 'timeout')
  assert.equal(opened.length, 1)
  c.stop()
})

test('防抖：连续换路封顶，所有入口都没回音时不来回抖', async () => {
  reset()
  const cap = ROUTE.maxDeadPathReroutes; ROUTE.maxDeadPathReroutes = 1
  const c = new CoreClient(session('http://dead-a.lan', ['http://dead-b.lan']))
  c.start()
  assert.ok(await until(() => up(c)))
  await assert.rejects(() => c.request('feed.list', {}, 30_000)) // 换路一次，补发那次在第二条上不再换
  assert.ok(await until(() => up(c)))
  const n = opened.length
  await assert.rejects(() => c.request('feed.list', {}, 600), (e: any) => e.code === 'timeout')
  assert.equal(opened.length, n, '封顶后不再换路')
  ROUTE.maxDeadPathReroutes = cap
  c.stop()
})

test('哪些请求换路后可以补发', () => {
  for (const m of ['feed.list', 'sessions.list', 'chat.history', 'node.register', 'chat.mark_seen', 'core.status']) assert.ok(resendSafe(m), m)
  for (const m of ['chat.stream', 'chat.option.select', 'devices.remove', 'session.delete', 'client.invoke.result']) assert.ok(!resendSafe(m), m)
})
