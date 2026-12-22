// 干什么：重连唯一入口（CoreClient.restart / teardown）、续传游标起头、lan_only 选路过滤的回归（修复方案 01 R1 / R3 / R5）。
// 怎么跑（web/ 下）：npx rolldown test/connRestart.test.ts --file /tmp/connRestart.test.mjs --platform node && node --test /tmp/connRestart.test.mjs
// 需要：web/node_modules；不连 Core，用假 WebSocket / fetch。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { CoreClient, CoreError } from '../src/lib/client'
import { NET } from '../src/lib/net'

NET.helloTimeoutMs = 60
NET.authTimeoutMs = 200
NET.backoffMs = [0, 0, 0, 0]
NET.probeHttpMs = NET.probeHttpsMs = 30
NET.lanWaitMs = 20

const g = globalThis as any
g.fetch = () => Promise.reject(new Error('offline'))
let opened: string[] = []
let sockets: FakeWS[] = []
let hellos: any[] = []
let helloExtra: Record<string, unknown> = {}
/** true：close() 同步触发 onclose（同 NoiseSocket.close），false：异步（同浏览器原生 WebSocket） */
let syncClose = false
/** url 含 lanonly：回 lan_only 错误帧并以 4403 关；含 hang：永不应答；其余 hello 回 hello_ok */
class FakeWS {
  readyState = 0
  onopen: any = null; onmessage: any = null; onclose: any = null; onerror: any = null
  constructor(public url: string) {
    opened.push(url); sockets.push(this)
    if (url.includes('hang')) return
    setTimeout(() => { if (this.readyState === 0) { this.readyState = 1; this.onopen?.() } }, 1)
  }
  send(s: string) {
    const f = JSON.parse(s)
    if (f.type === 'hello') {
      hellos.push(f)
      if (this.url.includes('lanonly')) {
        setTimeout(() => {
          this.onmessage?.({ data: JSON.stringify({ type: 'error', error: { code: 'lan_only', message: 'x' } }) })
          this.readyState = 3; this.onclose?.({ code: 4403 })
        }, 1)
        return
      }
      setTimeout(() => this.onmessage?.({ data: JSON.stringify({ type: 'hello_ok', core_id: 'c1', seq: 0, role: 'primary', ...helloExtra }) }), 1)
    }
    if (f.type === 'req') setTimeout(() => this.onmessage?.({ data: JSON.stringify({ type: 'res', id: f.id, ok: true, result: {} }) }), 1)
  }
  close() {
    if (this.readyState === 3) return
    this.readyState = 3
    if (syncClose) this.onclose?.({ code: 1000 }); else setTimeout(() => this.onclose?.({ code: 1000 }), 0)
  }
}
g.WebSocket = FakeWS

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))
const session = (base: string, roster: { url: string; core_id?: string; kind?: string }[] = []) => ({
  access_token: 'pat_a', refresh_token: 'prt_a', expires_in: 3600, owner_id: 'o', base, node_id: 'n', saved_at: 0,
  roster: roster.map((r, i) => ({ priority: i, ...r })),
}) as any
async function until(f: () => boolean, ms = 2000) { const t0 = Date.now(); while (!f()) { if (Date.now() - t0 > ms) return false; await sleep(5) } return true }
const live = () => sockets.filter((s) => s.readyState === 1)
const reset = () => { opened = []; sockets = []; hellos = []; helloExtra = {}; syncClose = false; g.fetch = () => Promise.reject(new Error('offline')) }

test('刷新令牌途中点了重试：刷新回来不再开第二条，始终只有一条活连接', async () => {
  reset()
  const c = new CoreClient(session('http://ok.lan'))
  c.start()
  assert.ok(await until(() => c.info.state === 'connected'))
  let answer: (r: Response) => void = () => {}
  g.fetch = () => new Promise<Response>((r) => { answer = r })
  const refreshing = (c as any).refreshAuth()
  c.retryNow()
  assert.ok(await until(() => c.info.state === 'connected' && opened.length === 2))
  answer(new Response(JSON.stringify({ access_token: 'pat_b', refresh_token: 'prt_b', expires_in: 3600, owner_id: 'o' })))
  await refreshing
  await sleep(50)
  assert.equal(opened.length, 2, `刷新回来又开了连接：${opened.join(',')}`)
  assert.equal(live().length, 1)
  assert.equal(c.session.access_token, 'pat_b') // 新令牌照存，下次重连用
  c.stop()
})

test('同步触发 onclose 的连接（Noise）重试：不多排一次 0 ms 重连', async () => {
  reset(); syncClose = true
  const c = new CoreClient(session('http://ok.lan'))
  c.start()
  assert.ok(await until(() => c.info.state === 'connected'))
  c.retryNow()
  assert.ok(await until(() => c.info.state === 'connected' && opened.length === 2))
  await sleep(50)
  assert.equal(opened.length, 2, `多开了：${opened.join(',')}`)
  assert.equal(live().length, 1)
  c.stop()
})

test('重试时旧连接上没回的请求当场以 disconnected 结算，不等 30 s 超时', async () => {
  reset()
  const c = new CoreClient(session('http://ok.lan'))
  c.start()
  assert.ok(await until(() => c.info.state === 'connected'))
  let err: unknown
  ;(c as any).pending.set('old', { resolve: () => {}, reject: (e: unknown) => { err = e }, timer: 0 })
  c.retryNow()
  assert.ok(err instanceof CoreError && err.code === 'disconnected', String(err))
  assert.equal((c as any).pending.size, 0)
  c.stop()
})

test('被顶掉的旧连接迟到的事件不分发（页面不会收到两遍）', async () => {
  reset()
  const c = new CoreClient(session('http://ok.lan'))
  const got: string[] = []
  c.on((f) => { if (f.event === 'feed.updated') got.push(String(f.seq)) })
  c.start()
  assert.ok(await until(() => c.info.state === 'connected'))
  const old = (c as any).ws as FakeWS
  c.retryNow()
  old.onmessage?.({ data: JSON.stringify({ type: 'event', event: 'feed.updated', payload: {}, seq: 7, ts_ms: 0 }) })
  assert.deepEqual(got, [])
  c.stop()
})

test('名册入口没有 core_id：重连照样带上次的 epoch 和游标，Core 空时游标 0 也带 epoch', async () => {
  reset()
  localStorage.removeItem('pam.lastcore'); localStorage.removeItem('pam.seq.c1'); localStorage.removeItem('pam.epoch.c1')
  helloExtra = { epoch: 'E1', seq: 0 }
  const c = new CoreClient(session('http://hang.lan', [{ url: 'http://ok.lan' }]))
  c.start()
  assert.ok(await until(() => c.info.state === 'connected'), opened.join(','))
  assert.equal(localStorage.getItem('pam.epoch.c1'), 'E1')
  assert.equal(localStorage.getItem('pam.seq.c1'), '0')
  const ws = (c as any).ws as FakeWS
  ws.readyState = 3; ws.onclose({ code: 1006 })
  assert.ok(await until(() => hellos.length >= 2 && c.info.state === 'connected'), `没重连：${hellos.length}`)
  const again = hellos.at(-1)
  assert.equal(again.epoch, 'E1')
  assert.equal(again.last_seq, 0)
  c.stop()
})

test('hello_ok 已有 epoch 后游标不再被 Core 当前 seq 覆盖；reset 才重新起头', async () => {
  reset()
  localStorage.setItem('pam.lastcore', 'c1'); localStorage.setItem('pam.epoch.c1', 'E1'); localStorage.setItem('pam.seq.c1', '3')
  helloExtra = { epoch: 'E1', seq: 9 }
  const c = new CoreClient(session('http://ok.lan'))
  c.start()
  assert.ok(await until(() => c.info.state === 'connected'))
  assert.equal(hellos[0].last_seq, 3)
  assert.equal(localStorage.getItem('pam.seq.c1'), '3') // 补推的事件会把它推进，不由 hello_ok 跳到 9
  c.stop()
})

test('收到 lan_only（4403）：之后选路跳过公网 / 中继入口；用户点重试恢复', async () => {
  reset()
  const c = new CoreClient(session('http://lanonly.example', [{ url: 'https://pub.example', kind: 'public' }, { url: 'http://10.0.0.9:18820', kind: 'lan' }]))
  c.start()
  assert.ok(await until(() => (c as any).lanLatched === true), opened.join(','))
  const kinds = (c as any).routes().map((t: any) => t.kind)
  assert.ok(!kinds.includes('public') && !kinds.includes('relay'), kinds.join(','))
  c.stop()
  c.retryNow(true)
  assert.equal((c as any).lanLatched, false)
  c.stop()
})
