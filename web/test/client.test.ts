// 干什么：F77 回归——CoreClient 在入口挂住 / 刷新请求挂住 / 原生换令牌时不停住，按退避持续重连和自动登录。
// 怎么跑（web/ 下）：npx rolldown test/client.test.ts --file /tmp/client.test.mjs --platform node && node --test /tmp/client.test.mjs
// 需要：web/node_modules；不连 Core，用假 WebSocket / fetch。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { CoreClient, WrongCoreError, refreshOverNoise } from '../src/lib/client'
import { customEntry, loadSession, persistSession, type StoredSession } from '../src/lib/bridge'
import { NET } from '../src/lib/net'

NET.helloTimeoutMs = 60
NET.authTimeoutMs = 60
NET.backoffMs = [0, 0, 0, 0]
NET.probeHttpMs = NET.probeHttpsMs = 30
NET.lanWaitMs = 20

const g = globalThis as any
g.fetch = () => Promise.reject(new Error('offline')) // health 都探不通：选路退回按名册顺序轮着试
let opened: string[] = []
let hellos: any[] = []
let helloExtra: Record<string, unknown> = {} // 合进 hello_ok（如 roster）
/** url 含 hang：永远不 open、不 close（对端不应答）；含 reject：开了就以 4401 关（令牌失效）；其余：hello 回 hello_ok */
class FakeWS {
  readyState = 0
  onopen: any = null; onmessage: any = null; onclose: any = null; onerror: any = null
  constructor(public url: string) {
    opened.push(url)
    if (url.includes('hang')) return
    setTimeout(() => {
      if (url.includes('reject')) { this.readyState = 3; this.onclose?.({ code: 4401 }); return }
      this.readyState = 1; this.onopen?.()
    }, 1)
  }
  send(s: string) {
    const f = JSON.parse(s)
    if (f.type === 'hello') hellos.push(f)
    if (f.type === 'hello') setTimeout(() => this.onmessage?.({ data: JSON.stringify({ type: 'hello_ok', core_id: 'c1', seq: 0, role: 'primary', ...helloExtra }) }), 1)
    if (f.type === 'req') setTimeout(() => this.onmessage?.({ data: JSON.stringify({ type: 'res', id: f.id, ok: true, result: {} }) }), 1)
  }
  close() { if (this.readyState === 3) return; this.readyState = 3; setTimeout(() => this.onclose?.({ code: 1000 }), 0) }
}
g.WebSocket = FakeWS

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))
const session = (base: string, more: string[] = []) => ({
  access_token: 'pat_a', refresh_token: 'prt_a', expires_in: 3600, owner_id: 'o', base, node_id: 'n', saved_at: 0,
  roster: more.map((url, i) => ({ core_id: 'c1', url, priority: i })),
}) as any
async function until(f: () => boolean, ms = 2000) { const t0 = Date.now(); while (!f()) { if (Date.now() - t0 > ms) return false; await sleep(5) } return true }

test('资源地址只接受短期票据，非契约地址不能替换资源或进入缓存', async () => {
  const c = new CoreClient(session('https://core.test'))
  const path = '/v1/files/demo?inline=1'
  let calls = 0
  c.request = async <T>(method: string, params?: Record<string, unknown>) => {
    assert.equal(method, 'auth.url_ticket')
    assert.deepEqual(params, { path })
    calls++
    return (calls === 1 ? { url: 'https://other.test/file' } : { ticket: 'example', expires_in: 60 }) as T
  }
  assert.equal(await c.ticketSrc(path), c.httpUrl(path, { mode: 'none' }))
  assert.equal(/[?#&]access_token=/.test(await c.ticketSrc(path)), false, '回退地址也不带 bearer token')
  assert.equal(await c.ticketSrc(path), 'https://core.test/v1/files/demo?inline=1&ticket=example')
  assert.equal(calls, 2)
})

test('首选入口挂住不应答：限时判失败，换下一个入口连上', async () => {
  opened = []
  const c = new CoreClient(session('http://hang.lan', ['http://ok.lan']))
  c.start()
  assert.ok(await until(() => !!c.info.coreId), `没连上：${c.info.state} ${opened.join(',')}`)
  assert.deepEqual(opened.slice(0, 2), ['ws://hang.lan/v1/ws', 'ws://ok.lan/v1/ws'])
  assert.equal(c.info.state, 'connected') // 换一条路连上同一台云端 Core 不算「由这台 Mac 回答」
  c.stop()
})

test('选路：health 通的入口直接连，不先在挂住的首选入口上等握手超时', async () => {
  opened = []
  const f0 = g.fetch
  g.fetch = (url: string) => url.startsWith('http://ok.lan') ? Promise.resolve(new Response('{}')) : new Promise(() => {})
  const c = new CoreClient(session('http://hang.lan', ['http://ok.lan']))
  c.start()
  assert.ok(await until(() => !!c.info.coreId), `没连上：${c.info.state} ${opened.join(',')}`)
  assert.deepEqual(opened, ['ws://ok.lan/v1/ws'])
  c.stop(); g.fetch = f0
})

test('立即重试从首选入口重新来', async () => {
  opened = []
  const c = new CoreClient(session('http://ok.lan', ['http://ok2.lan']))
  c.start()
  assert.ok(await until(() => c.info.state === 'connected'))
  ;(c as any).urlIdx = 1 // 之前失败轮转到了别的入口
  opened = []
  c.retryNow()
  assert.ok(await until(() => opened.length > 0))
  assert.equal(opened[0], 'ws://ok.lan/v1/ws')
  c.stop()
})

test('刷新请求挂住：超时后继续按退避重试，不停发', async () => {
  opened = []
  let refreshCalls = 0
  g.fetch = (url: string, init: any) => {
    if (url.endsWith('/v1/auth/refresh')) refreshCalls++
    return new Promise((_, rej) => init?.signal?.addEventListener('abort', () => rej(new Error('aborted')))) // 永不应答，只认超时中止
  }
  const c = new CoreClient(session('http://reject.lan'))
  c.start()
  assert.ok(await until(() => refreshCalls >= 2, 3000), `只发了 ${refreshCalls} 次刷新`)
  assert.ok(opened.length >= 2, `只开了 ${opened.length} 次连接`)
  c.stop()
})

test('刷新令牌失效、本机免登录也不成（503）：进加入门（needs_join），不当成被移除、也不一直重发登录', async () => {
  opened = []
  const calls: string[] = []
  g.fetch = async (url: string) => {
    calls.push(url.replace(/^http:\/\/[^/]+/, ''))
    return new Response(JSON.stringify({ error: { code: url.endsWith('/refresh') ? 'unauthorized' : 'not_configured' } }), { status: url.endsWith('/refresh') ? 401 : 503 })
  }
  const c = new CoreClient(session('http://reject.lan'))
  c.start()
  assert.ok(await until(() => c.info.error === 'needs_join', 3000), calls.join(','))
  assert.equal(c.info.state, 'idle', '停在加入门，不假装还在连')
  const n = calls.length
  await sleep(300)
  assert.equal(calls.length, n, '进了加入门还在重发')
  c.stop()
})

for (const phase of ['自动登录', '手动登录', '刷新拒绝', '老核刷新', '新绑定已写入', '同机重试']) {
  test(`认证回包晚于换机或重试时只保留当前主机的令牌（${phase}）`, async () => {
    const a = { ...session('http://a.lan'), host_id: 'aaaaaaaaaaaaaaaa', device_secret: 'pds_a' }
    const b = { ...session('http://b.lan'), host_id: 'bbbbbbbbbbbbbbbb', device_secret: 'pds_b', access_token: 'pat_b', refresh_token: 'prt_b' }
    const commit = (s: StoredSession) => persistSession(s, { url: s.base, host_id: s.host_id, saved_at: s.saved_at })
    const client = new CoreClient(a)
    const original = g.fetch
    const loginUrls: string[] = []
    let answer!: (r: Response) => void
    const delayed = new Promise<Response>((resolve) => { answer = resolve })
    const delayRefresh = phase === '刷新拒绝' || phase === '老核刷新'
    g.fetch = async (url: string) => {
      if (url.endsWith('/auth/refresh')) return delayRefresh ? delayed : new Response('{}', { status: 401 })
      if (url.endsWith('/auth/login')) { loginUrls.push(url); return delayed }
      throw new Error('offline')
    }
    try {
      await commit(a)
      const auth = phase === '手动登录' ? client.relogin() : (client as any).refreshAuth()
      if (!delayRefresh) assert.ok(await until(() => loginUrls.length === 1))
      if (phase === '同机重试') client.retryNow(true)
      else {
        await commit(b)
        if (phase !== '新绑定已写入') client.adoptCommitted(b)
      }
      answer(phase === '刷新拒绝' ? new Response('{}', { status: 401 }) : Response.json({
        ...(phase === '老核刷新' ? {} : { host_id: a.host_id }), access_token: 'pat_new', refresh_token: 'prt_new', device_secret: 'pds_new',
      }))
      await auth
      assert.deepEqual(loginUrls, delayRefresh ? [] : [a.base + '/v1/auth/login'])
      const expected = phase === '同机重试' ? { ...a, refresh_token: 'prt_new', device_secret: 'pds_new' } : b
      assert.equal((await loadSession())?.refresh_token, expected.refresh_token)
      assert.equal(customEntry()?.url, expected.base)
      assert.equal(localStorage.getItem('pam.device_secret'), expected.device_secret)
      if (phase !== '新绑定已写入') {
        assert.equal(client.session.host_id, expected.host_id)
        assert.equal(client.session.refresh_token, expected.refresh_token)
      }
    } finally {
      client.stop(); g.fetch = original
      localStorage.removeItem('pam.session'); localStorage.removeItem('pam.device_secret')
    }
  })
}

test('原生推来新令牌：没连着就立刻用新令牌重连', async () => {
  opened = []
  g.fetch = () => new Promise(() => {})
  const c = new CoreClient(session('http://hang.lan'))
  c.start()
  await sleep(20)
  ;(window as any).pamNative.setSession({ ...session('http://ok.lan'), access_token: 'pat_b', refresh_token: 'prt_b' })
  assert.equal(c.session.access_token, 'pat_b')
  assert.equal(c.session.refresh_token, 'prt_b')
  assert.equal(c.session.base, 'http://hang.lan') // base 保持页面自己的入口
  assert.ok(await until(() => opened.length >= 2, 200), '换令牌后没有立即重连')
  c.stop()
})

test('hello_ok 带来的新名册里有局域网入口：连着公网时自动换过去', async () => {
  opened = []
  const f0 = g.fetch
  g.fetch = () => Promise.resolve(new Response('{}'))
  const lan = 'http://10.0.0.5:18820', cf = 'https://cf.example'
  helloExtra = { roster: [{ core_id: 'c1', url: lan, priority: 0, kind: 'lan' }, { core_id: 'c1', url: cf, priority: 1, kind: 'public' }] }
  const c = new CoreClient(session(cf, [cf]))
  c.start()
  assert.ok(await until(() => opened.includes('ws://10.0.0.5:18820/v1/ws')), `没换到局域网：${opened.join(',')}`)
  assert.equal(opened.find((u) => !u.includes('hang.lan')), 'wss://cf.example/v1/ws')
  assert.ok(await until(() => c.info.state === 'connected'))
  c.stop(); g.fetch = f0; helloExtra = {}
})

test('有没回的请求时先不换入口，空闲了再换', async () => {
  opened = []
  const f0 = g.fetch
  g.fetch = () => Promise.resolve(new Response('{}'))
  const lan = 'http://10.0.0.6:18820', cf = 'https://cf2.example'
  const c = new CoreClient(session(cf, [cf]))
  c.start()
  assert.ok(await until(() => c.info.state === 'connected'))
  ;(c as any).pending.set('busy', {})
  ;(c as any).adoptRoster([{ core_id: 'c1', url: lan, priority: 0, kind: 'lan' }, { core_id: 'c1', url: cf, priority: 1, kind: 'public' }])
  await sleep(400)
  assert.deepEqual(opened.filter((u) => !u.includes('hang.lan')), ['wss://cf2.example/v1/ws'], '请求没回时换了入口')
  ;(c as any).pending.delete('busy')
  assert.ok(await until(() => opened.includes('ws://10.0.0.6:18820/v1/ws'), 3000), `空闲后没换：${opened.join(',')}`)
  c.stop(); g.fetch = f0
})

test('计划内重启：准备中提示，断开这段算升级，重新连上清掉；撤销也清掉', async () => {
  opened = []
  const f0 = g.fetch
  g.fetch = () => Promise.resolve(new Response('{}'))
  const c = new CoreClient(session('http://ok.lan'))
  c.start()
  assert.ok(await until(() => c.info.state === 'connected'))
  const push = (phase: string) => (c as any).ws.onmessage({ data: JSON.stringify({ type: 'event', event: 'core.restarting', payload: { phase }, seq: null }) })
  push('draining')
  assert.equal(c.info.restarting, 'soon')
  push('cancelled')
  assert.equal(c.info.restarting, undefined)
  push('ready')
  const ws = (c as any).ws
  ws.readyState = 3; ws.onclose({ code: 1012 }) // Core 关停断开
  assert.equal(c.info.restarting, 'now')
  assert.ok(await until(() => c.info.state === 'connected' && opened.length >= 2))
  assert.equal(c.info.restarting, undefined)
  c.stop()
  helloExtra = { restarting: { drained: false, reason: 'upgrade' } } // 准备重启中连上来的端
  const d = new CoreClient(session('http://ok.lan'))
  d.start()
  assert.ok(await until(() => d.info.state === 'connected'))
  assert.equal(d.info.restarting, 'soon')
  d.stop(); g.fetch = f0; helloExtra = {}
})

test('普通断线不算升级', async () => {
  const c = new CoreClient(session('http://ok.lan'))
  c.start()
  assert.ok(await until(() => c.info.state === 'connected'))
  const ws = (c as any).ws
  ws.readyState = 3; ws.onclose({ code: 1006 })
  assert.equal(c.info.restarting, undefined)
  c.stop()
})

test('握手带上设备时区（R3-29：Core 按最近在用的设备判所在地）', async () => {
  opened = []; hellos = []
  const c = new CoreClient(session('http://ok.lan'))
  c.start()
  assert.ok(await until(() => hellos.length > 0))
  assert.equal(hellos[0].tz, Intl.DateTimeFormat().resolvedOptions().timeZone)
  c.stop()
})

test('确认码申请才发现绑定的不是这台（login_request 409 wrong_core）：reportWrongCore 进整屏选择，不再当连不上重试', async () => {
  opened = []
  g.fetch = () => new Promise(() => {})
  const c = new CoreClient(session('http://ok.lan'))
  c.reportWrongCore(new WrongCoreError('hostb', 'http://ok.lan'))
  assert.equal(c.info.error, 'wrong_core')
  assert.equal(c.wrong?.url, 'http://ok.lan')
  assert.equal(c.wrong?.hostId, 'hostb')
  c.retryNow(true)
  assert.equal(c.info.error, 'wrong_core', '重试替用户选了')
  c.stop()
})

test('v2 reader 握手与临时帧不推进持久事件游标', async () => {
  opened = []; hellos = []
  g.fetch = () => Promise.reject(new Error('offline'))
  const c = new CoreClient(session('http://ok.lan'))
  const received: any[] = []
  c.on((frame) => received.push(frame))
  c.start()
  assert.ok(await until(() => c.info.state === 'connected'))
  assert.deepEqual(hellos[0].stream_modes, ['v2'])
  assert.equal(hellos[0].connection_role, 'reader')
  const seq = localStorage.getItem('pam.seq.c1')
  const frame = { type: 'stream.frame', epoch: 'e', session_id: 's', turn_id: 't', message_id: 'm', generation: 'g', request_id: 'r', channel: 'text', start: 0, end: 3, text: '你' }
  ;(c as any).ws.onmessage({ data: JSON.stringify(frame) })
  assert.deepEqual(received.at(-1).payload, frame)
  assert.equal(received.at(-1).event, 'stream.frame')
  assert.equal(localStorage.getItem('pam.seq.c1'), seq)
  c.stop()
})

test('断线重连后每次握手都重新声明 v2 reader 能力（Core 按每轮校验读者能力）', async () => {
  opened = []; hellos = []
  g.fetch = () => Promise.reject(new Error('offline'))
  const c = new CoreClient(session('http://ok.lan'))
  c.start()
  assert.ok(await until(() => c.info.state === 'connected'))
  const ws = (c as any).ws
  ws.readyState = 3; ws.onclose({ code: 1006 })
  assert.ok(await until(() => hellos.length >= 2 && c.info.state === 'connected'), `没重连：${hellos.length}`)
  for (const hello of hellos) {
    assert.deepEqual(hello.stream_modes, ['v2'])
    assert.equal(hello.connection_role, 'reader')
  }
  c.stop()
})

// ---- D12 / 契约 2：中继上换令牌（Noise WS 的 hello → hello_ok.auth）----
/** 假的 Noise 连接：构造后立刻 open（真实 NoiseSocket 握手完才 onopen），send 出去的 hello 记进 hellos，按 reply 回包或按闭码关闭 */
type FakeReply = { auth?: any; close?: number; error?: any; silent?: boolean }
class FakeNoiseSock {
  readyState = 0
  onopen: any = null; onmessage: any = null; onclose: any = null
  private closed = false
  constructor(public url: string, private hellos: any[], private reply: (f: any, n: number) => FakeReply) {
    setTimeout(() => { if (!this.closed) { this.readyState = 1; this.onopen?.() } }, 0)
  }
  send(s: string) {
    const f = JSON.parse(s)
    this.hellos.push(f)
    const r = this.reply(f, this.hellos.length)
    if (r.silent) return // 对端不应答
    setTimeout(() => {
      if (this.closed) return
      if (r.close) { this.closed = true; this.readyState = 3; this.onclose?.({ code: r.close }); return }
      this.onmessage?.({ data: JSON.stringify(r.error ? { type: 'error', error: r.error } : { type: 'hello_ok', auth: r.auth }) })
    }, 0)
  }
  close() { this.closed = true; this.readyState = 3 }
}
const RELAY = 'https://relay.example/h/abcdefghijklmnop'
const PIN = new Uint8Array(32)
const relaySession = { node_id: 'n1', host_id: 'h1', refresh_token: 'prt_a' }
const authOk = (n: string) => ({ access_token: 'pat_' + n, refresh_token: 'prt_' + n, expires_in: 3600, roster: [], core_pub: 'PUB', host_id: 'h1' })

test('D12 契约 2：中继上发 hello 带 refresh_token（不带 access_token），从 hello_ok.auth 接住新会话', async () => {
  const hellos: any[] = []
  const urls: string[] = []
  const r = await refreshOverNoise({
    url: RELAY, pin: PIN, session: relaySession, deviceSecret: 'pds_x',
    open: (u) => { urls.push(u); return new FakeNoiseSock(u, hellos, () => ({ auth: authOk('b') })) as any },
  })
  assert.ok(r && 'res' in r, '换到了新会话')
  assert.equal((r as any).res.access_token, 'pat_b')
  assert.equal((r as any).res.refresh_token, 'prt_b')
  assert.deepEqual(urls, ['wss://relay.example/h/abcdefghijklmnop/v1/noise'], '中继地址只走 Noise（/v1/noise）')
  assert.equal(hellos.length, 1)
  const h = hellos[0]
  assert.equal(h.type, 'hello')
  assert.equal(h.refresh_token, 'prt_a', '首帧带刷新令牌')
  assert.ok(!('access_token' in h), '契约 2：刷新这一帧不带 access_token')
  assert.ok(!('device_secret' in h), '先只用刷新令牌，别一上来就交设备凭据')
  assert.equal(h.node_id, 'n1')
  assert.equal(h.bound, 'h1')
  assert.equal(h.platform, 'web')
  assert.equal(h.device_family, 'computer')
  assert.equal(h.route, 'relay')
  assert.deepEqual(h.stream_modes, ['v2'])
  assert.equal(typeof h.proto, 'number')
})

test('D12 契约 2：刷新令牌也过期（4401）→ 自动用 device_secret 重连一次，换了就不再试', async () => {
  const hellos: any[] = []
  const r = await refreshOverNoise({
    url: RELAY, pin: PIN, session: relaySession, deviceSecret: 'pds_x',
    open: (u) => new FakeNoiseSock(u, hellos, (_f, n) => (n === 1 ? { close: 4401 } : { auth: authOk('c') })) as any,
  })
  assert.ok(r && 'res' in r)
  assert.equal((r as any).res.access_token, 'pat_c')
  assert.equal(hellos.length, 2)
  assert.equal(hellos[0].refresh_token, 'prt_a')
  assert.equal(hellos[1].device_secret, 'pds_x', '第二帧只带设备凭据')
  assert.ok(!('refresh_token' in hellos[1]), '兜底那一帧不再带作废的刷新令牌')
  assert.equal(hellos[1].node_id, 'n1')
  assert.equal(hellos[1].route, 'relay')
})

test('包内页面刷新中继会话时只使用当前主机的设备凭据，不读另一台的缓存', async () => {
  const original = g.location
  try {
    g.location = { protocol: 'app:', origin: 'app://familiar' }
    localStorage.setItem('pam.device_secret', 'pds_old_host')
    for (const device_secret of [undefined, 'pds_current_host']) {
      const hellos: any[] = []
      const result = await refreshOverNoise({
        url: RELAY, pin: PIN, session: { ...relaySession, device_secret },
        open: (u) => new FakeNoiseSock(u, hellos, (_f, n) => n === 1 ? { close: 4401 } : { auth: authOk('b') }) as any,
      })
      assert.equal(hellos.length, device_secret ? 2 : 1)
      assert.equal(hellos[1]?.device_secret, device_secret)
      assert.ok(result && (device_secret ? 'res' in result : 'rejected' in result))
    }
  } finally { g.location = original; localStorage.removeItem('pam.device_secret') }
})

test('D12：错误帧 unauthorized 也算「这张凭据不认了」，同样落到 device_secret 兜底', async () => {
  const hellos: any[] = []
  const r = await refreshOverNoise({
    url: RELAY, pin: PIN, session: relaySession, deviceSecret: 'pds_x',
    open: (u) => new FakeNoiseSock(u, hellos, (_f, n) => (n === 1 ? { error: { code: 'unauthorized', message: 'x' } } : { auth: authOk('d') })) as any,
  })
  assert.ok(r && 'res' in r)
  assert.equal(hellos.length, 2)
  assert.equal(hellos[1].device_secret, 'pds_x')
})

test('D12：两张凭据都不认了（或本机没有设备凭据）→ 只报「要加入链接」，不无限重试', async () => {
  const hellos: any[] = []
  const r = await refreshOverNoise({
    url: RELAY, pin: PIN, session: relaySession, deviceSecret: 'pds_x',
    open: (u) => new FakeNoiseSock(u, hellos, () => ({ close: 4401 })) as any,
  })
  assert.deepEqual(r, { rejected: true })
  assert.equal(hellos.length, 2)
  const noSecret = await refreshOverNoise({
    url: RELAY, pin: PIN, session: relaySession, deviceSecret: null,
    open: (u) => new FakeNoiseSock(u, [], () => ({ close: 4401 })) as any,
  })
  assert.deepEqual(noSecret, { rejected: true }, '没有设备凭据就没什么可兜底的')
})

test('D12：对端不应答 / 连不上返回 null——那是网络的事，不能拿设备凭据去烧', async () => {
  const hellos: any[] = []
  assert.equal(await refreshOverNoise({
    url: RELAY, pin: PIN, session: relaySession, deviceSecret: 'pds_x',
    open: (u) => new FakeNoiseSock(u, hellos, () => ({ silent: true })) as any,
  }), null)
  assert.equal(hellos.length, 1, '超时后不再用设备凭据重来')
  assert.equal(await refreshOverNoise({
    url: RELAY, pin: PIN, session: relaySession, deviceSecret: 'pds_x',
    open: () => { throw new Error('boom') },
  }), null, '连 Noise 都建不起来：也是没换到')
  const tooMany = await refreshOverNoise({
    url: RELAY, pin: PIN, session: relaySession, deviceSecret: 'pds_x',
    open: (u) => new FakeNoiseSock(u, [], () => ({ error: { code: 'too_many', message: 'x' } })) as any,
  })
  assert.equal(tooMany, null, '通道忙 / 参数不被认：这次没换成，但凭据不认这个结论下不了')
})

test('D12：refreshAuth 在中继路由上改走 Noise（契约 2），HTTP 打不通时也回退到同一条通道', () => {
  const s = readFileSync('src/lib/client.ts', 'utf8')
  const tokens = (s.match(/private async refreshTokens\(\): Promise<LoginResult> \{[\s\S]*?\n  \}/) || [''])[0]
  assert.ok(tokens, '刷新令牌这一步单独一个方法（HTTP / Noise 两条路都在这里决）')
  assert.match(tokens, /const relay = this\.relayEntry\(\)/, '先找中继入口')
  assert.match(tokens, /if \(relay && isRelay\(this\.session\.base\)\) return this\.refreshOverRelay\(relay\)/, '只走中继的会话：不和 HTTP 磨蹭，直接走 Noise')
  assert.match(tokens, /if \(!relay \|\| !\(e as \{ unreachable\?: boolean \}\)\.unreachable\) throw e\n\s+return this\.refreshOverRelay\(relay\)/, 'HTTP 打不通（出门只剩中继）改走 Noise，别的失败照旧往上抛')
  const relay = (s.match(/private async refreshOverRelay\(t: Target\): Promise<LoginResult> \{[\s\S]*?\n  \}/) || [''])[0]
  assert.match(relay, /const r = await refreshOverNoise\(\{ url: t\.url, pin: b64u\(pin\), session: this\.session \}\)/, '中继用 login 时那把 Core 公钥钉 Noise 握手')
  assert.match(relay, /if \(r && 'res' in r\) return r\.res/, '换到就是新会话')
  assert.match(relay, /if \(r\) throw new NeedsJoinError\(\)/, '两张凭据都不认：要一条加入链接（不假装还在连）')
  assert.match(relay, /throw Object\.assign\(new Error\('refresh_unreachable'\), \{ unreachable: true \}\)/, '连不上：抛可重试的失败，照常退避')
  const http = (s.match(/private async refreshOverHttp\(\): Promise<LoginResult> \{[\s\S]*?\n  \}/) || [''])[0]
  assert.match(http, /throw Object\.assign\(new Error\('refresh_unreachable'\), \{ unreachable: true, cause: e \}\)/, 'HTTP 打不通要标出来，别当成令牌问题')
  assert.match(s, /saveDeviceSecret\(res\.device_secret\)/, '换令牌时 Core 换了设备凭据也照存（下次丢了令牌还靠它回来）')
  const entry = (s.match(/private relayEntry\(\): Target \| undefined \{[\s\S]*?\n  \}/) || [''])[0]
  assert.match(entry, /this\.via \? list\.find\(\(t\) => t\.url === this\.via && isRelay\(t\.url\)\) : undefined/, '正在连的中继入口优先')
  assert.match(entry, /list\.find\(\(t\) => isRelay\(t\.url\)\)/, '其次名册里第一条中继')
})
