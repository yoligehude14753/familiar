// 干什么：一台设备一个绑定（docs/design/one-core-per-user.md）——会话里记着加入的那台 Familiar 的 host_id，登录 / 刷新 / 握手都带 bound；
//   Core 回 wrong_core（409 / error 帧 / 4412）或登录响应、hello_ok 的 host_id 对不上：停在选择页（info.error = wrong_core），不重试、不采用这台的名册、不覆盖会话；
//   「继续用原来的 Familiar」记下这条地址不再连、回到原来那台；「换到这个 Familiar」丢掉绑定、在这条地址上重新登录；老 Core / 老会话没有 host_id 时照常连。
// 怎么跑（web/ 下）：npx rolldown test/binding.test.ts --file /tmp/binding.test.mjs --platform node && node --test --test-force-exit /tmp/binding.test.mjs
// 需要：web/node_modules；不连 Core，用假 WebSocket / fetch。
import './env-stub'
import { test, beforeEach } from 'node:test'
import assert from 'node:assert/strict'
import { CoreClient, WrongCoreError, autoLogin, entryOrder } from '../src/lib/client'
import { clearRejected, mismatch, rejectUrl, rejectedUrls, withoutRejected } from '../src/lib/binding'
import { NET } from '../src/lib/net'

NET.helloTimeoutMs = 200
NET.authTimeoutMs = 200
NET.backoffMs = [0, 0, 0, 0]
NET.probeHttpMs = NET.probeHttpsMs = 30
NET.lanWaitMs = 20

const A = 'aaaaaaaaaaaaaaaa' // 设备加入的那台
const B = 'bbbbbbbbbbbbbbbb' // 落到的另一台
const g = globalThis as any
const res = (status: number, body: unknown = {}) => new Response(JSON.stringify(body), { status })

let opened: string[] = []
let hellos: any[] = []
/** 按 url 说这条入口是哪台 Familiar、怎么答：hostId 进 hello_ok；mode = frame 回 error wrong_core 帧；mode = close 只以 4412 关；mode = reject 以 4401 关（令牌失效） */
let behaviour: Record<string, { hostId?: string; mode?: 'frame' | 'close' | 'reject'; roster?: unknown }> = {}
class FakeWS {
  readyState = 0
  onopen: any = null; onmessage: any = null; onclose: any = null; onerror: any = null
  constructor(public url: string) {
    opened.push(url)
    setTimeout(() => {
      const b = this.b()
      if (b.mode === 'reject') { this.readyState = 3; this.onclose?.({ code: 4401 }); return }
      this.readyState = 1; this.onopen?.()
    }, 1)
  }
  b() { const k = Object.keys(behaviour).find((u) => this.url.includes(u.replace(/^http:\/\//, ''))); return (k && behaviour[k]) || {} }
  send(s: string) {
    const f = JSON.parse(s)
    const b = this.b()
    if (f.type === 'hello') {
      hellos.push({ url: this.url, ...f })
      if (b.mode === 'frame') setTimeout(() => { this.onmessage?.({ data: JSON.stringify({ type: 'error', error: { code: 'wrong_core', host_id: b.hostId } }) }); this.close(4412) }, 1)
      else if (b.mode === 'close') setTimeout(() => { this.readyState = 3; this.onclose?.({ code: 4412 }) }, 1)
      else setTimeout(() => this.onmessage?.({ data: JSON.stringify({ type: 'hello_ok', core_id: 'c1', seq: 0, role: 'primary', ...(b.hostId ? { host_id: b.hostId } : {}), ...(b.roster ? { roster: b.roster } : {}) }) }), 1)
    }
    if (f.type === 'req') setTimeout(() => this.onmessage?.({ data: JSON.stringify({ type: 'res', id: f.id, ok: true, result: {} }) }), 1)
  }
  close(code = 1000) { if (this.readyState === 3) return; this.readyState = 3; setTimeout(() => this.onclose?.({ code }), 0) }
}
g.WebSocket = FakeWS

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))
async function until(f: () => boolean, ms = 2000) { const t0 = Date.now(); while (!f()) { if (Date.now() - t0 > ms) return false; await sleep(5) } return true }
const session = (base: string, more: string[] = [], host_id: string | null = A) => ({
  access_token: 'pat_a', refresh_token: 'prt_a', expires_in: 3600, owner_id: 'o', base, node_id: 'n', saved_at: 0, ...(host_id ? { host_id } : {}),
  roster: more.map((url, i) => ({ core_id: 'c1', url, priority: i })),
}) as any
const stored = () => JSON.parse(localStorage.getItem('pam.session') || 'null')

beforeEach(() => {
  opened = []; hellos = []; behaviour = {}
  localStorage.removeItem('pam.session'); clearRejected()
  g.fetch = () => Promise.reject(new Error('offline'))
})

test('握手带上设备绑定的 host_id；两边一致照常连上', async () => {
  behaviour = { 'http://good.lan': { hostId: A } }
  const c = new CoreClient(session('http://good.lan'))
  c.start()
  assert.ok(await until(() => c.info.state === 'connected'))
  assert.equal(hellos[0].bound, A)
  assert.equal(c.info.error, undefined)
  c.stop()
})

test('Electron 只有在握手身份匹配后才收到主机确认，旧 Core 不补猜身份', async () => {
  const { webkit, __PAM_NATIVE__ } = g
  const connected: unknown[] = []
  try {
    g.__PAM_NATIVE__ = { platform: 'windows', capabilities: ['update_on_connect'] }
    g.webkit = { messageHandlers: { pam: { postMessage(m: { type: string; host_id?: string }) {
      if (m.type === 'update.connected') connected.push(m.host_id)
    } } } }
    for (const hostId of [B, A, undefined]) {
      const base = `http://${hostId ?? 'old'}.lan`
      behaviour = { [base]: { hostId } }
      const c = new CoreClient(session(base))
      try {
        c.start()
        assert.ok(await until(() => hostId === B ? c.info.error === 'wrong_core' : c.info.state === 'connected'))
      } finally { c.stop() }
    }
    assert.deepEqual(connected, [A, undefined])
  } finally { Object.assign(g, { webkit, __PAM_NATIVE__ }) }
})

test('同一主机更新令牌保留设备凭据，换主机不继承旧凭据和公钥', () => {
  const c = new CoreClient({ ...session('http://a.lan'), device_secret: 'pds_a', core_pub: 'pub_a' })
  ;(c as any).open = () => {}
  try {
    c.adopt(session('http://a-2.lan'))
    assert.equal(c.session.device_secret, 'pds_a')
    c.adopt(session('http://b.lan', [], B))
    assert.equal(c.session.device_secret, undefined)
    assert.equal(c.session.core_pub, undefined)
  } finally { c.stop() }
})

test('老 Core（hello_ok 没有 host_id）或老会话（没有绑定）：不核对，照常连', async () => {
  behaviour = { 'http://old.lan': {} }
  const c1 = new CoreClient(session('http://old.lan'))
  c1.start()
  assert.ok(await until(() => c1.info.state === 'connected'))
  c1.stop()
  behaviour = { 'http://other.lan': { hostId: B } }
  const c2 = new CoreClient(session('http://other.lan', [], null))
  c2.start()
  assert.ok(await until(() => c2.info.state === 'connected'))
  assert.equal(hellos.at(-1).bound, undefined)
  c2.stop()
})

test('hello_ok 的 host_id 对不上：停在选择页，不重试、不采用这台的名册', async () => {
  behaviour = { 'http://bad.lan': { hostId: B, roster: [{ core_id: 'c1', url: 'http://evil.lan', priority: 0 }] } }
  const c = new CoreClient(session('http://bad.lan'))
  c.start()
  assert.ok(await until(() => c.info.error === 'wrong_core'))
  const n = opened.length
  await sleep(120)
  assert.equal(opened.length, n, '停住后不再自动重连')
  assert.equal(c.info.state, 'idle')
  assert.deepEqual(c.wrong, { url: 'http://bad.lan', hostId: B })
  assert.ok(!JSON.stringify(c.session.roster).includes('evil'), '不采用它给的名册')
  c.retryNow(); c.retryNow(true)
  await sleep(60)
  assert.equal(opened.length, n, '重试不替用户选')
  c.stop()
})

test('Core 回 error wrong_core 帧 / 只以 4412 关：同样停在选择页', async () => {
  for (const mode of ['frame', 'close'] as const) {
    opened = []
    behaviour = { 'http://bad.lan': { hostId: B, mode } }
    const c = new CoreClient(session('http://bad.lan'))
    c.start()
    assert.ok(await until(() => c.info.error === 'wrong_core'), mode)
    await sleep(80)
    assert.equal(opened.length, 1, mode)
    assert.equal(c.wrong?.url, 'http://bad.lan')
    c.stop()
  }
})

test('刷新令牌时 Core 回 409 wrong_core / 回了别的 host_id：停在选择页，不覆盖会话', async () => {
  for (const reply of [() => res(409, { error: { code: 'wrong_core', host_id: B } }), () => res(200, { access_token: 'x', refresh_token: 'y', expires_in: 1, owner_id: 'o', roster: [], host_id: B })]) {
    opened = []
    behaviour = { 'http://bad.lan': { mode: 'reject' } }
    const sent: any[] = []
    g.fetch = async (u: string, o: RequestInit) => { if (String(u).endsWith('/v1/auth/refresh')) { sent.push(JSON.parse(String(o.body))); return reply() } throw new Error('offline') }
    const c = new CoreClient(session('http://bad.lan'))
    c.start()
    assert.ok(await until(() => c.info.error === 'wrong_core'))
    assert.equal(sent[0].bound, A)
    assert.equal(c.session.host_id, A)
    assert.equal(c.session.access_token, 'pat_a')
    c.stop()
  }
})

test('autoLogin 带上会话里的绑定；409 wrong_core / 响应的 host_id 对不上都抛 WrongCoreError，不存会话', async () => {
  localStorage.setItem('pam.session', JSON.stringify(session('http://core.lan')))
  const sent: any[] = []
  g.fetch = async (_u: string, o: RequestInit) => { sent.push(JSON.parse(String(o.body))); return res(409, { error: { code: 'wrong_core', host_id: B } }) }
  await assert.rejects(autoLogin('http://bad.lan'), (e) => e instanceof WrongCoreError && e.hostId === B)
  assert.equal(sent[0].bound, A)
  g.fetch = async () => res(200, { access_token: 'x', refresh_token: 'y', expires_in: 1, owner_id: 'o', roster: [], host_id: B }) // 老 Core 不核对 bound
  await assert.rejects(autoLogin('http://bad.lan'), WrongCoreError)
  assert.equal(stored().access_token, 'pat_a')
  assert.equal(stored().host_id, A)
  // 绑定一致 / 没有绑定：照常存
  g.fetch = async () => res(200, { access_token: 'x', refresh_token: 'y', expires_in: 1, owner_id: 'o', roster: [], host_id: A })
  assert.equal((await autoLogin('http://core.lan')).access_token, 'x')
  localStorage.removeItem('pam.session')
  sent.length = 0
  g.fetch = async (_u: string, o: RequestInit) => { sent.push(JSON.parse(String(o.body))); return res(200, { access_token: 'z', refresh_token: 'y', expires_in: 1, owner_id: 'o', roster: [], host_id: B }) }
  assert.equal((await autoLogin('http://new.lan')).host_id, B)
  assert.equal(sent[0].bound, undefined, '还没加入任何 Familiar：不带绑定')
})

test('「继续用原来的 Familiar」：这条地址记成不是它，回到名册里原来那台', async () => {
  behaviour = { 'http://bad.lan': { hostId: B }, 'http://good.lan': { hostId: A } }
  const c = new CoreClient(session('http://bad.lan', ['http://good.lan']))
  c.start()
  assert.ok(await until(() => c.info.error === 'wrong_core'))
  c.keepBound()
  assert.ok(await until(() => c.info.state === 'connected'), `没连上 ${c.info.state} ${opened}`)
  assert.equal(opened.at(-1)?.includes('good.lan'), true)
  assert.equal(c.session.base, 'http://good.lan')
  assert.deepEqual(rejectedUrls(A), ['http://bad.lan'])
  opened = []
  c.retryNow(true)
  assert.ok(await until(() => opened.length > 0))
  assert.ok(opened.every((u) => !u.includes('bad.lan')), `再连不碰它：${opened}`)
  c.stop()
})

test('「换到这个 Familiar」：丢掉绑定，在这条地址上不带 bound 重新登录，之后绑到它', async () => {
  behaviour = { 'http://bad.lan': { hostId: B } }
  const c = new CoreClient(session('http://bad.lan', ['http://good.lan']))
  localStorage.setItem('pam.session', JSON.stringify(c.session))
  c.start()
  assert.ok(await until(() => c.info.error === 'wrong_core'))
  const sent: any[] = []
  g.fetch = async (u: string, o: RequestInit) => {
    if (String(u).endsWith('/v1/auth/login')) { sent.push(JSON.parse(String(o.body))); return res(200, { access_token: 'pat_b', refresh_token: 'prt_b', expires_in: 3600, owner_id: 'o2', roster: [{ core_id: 'c1', url: 'http://bad.lan', priority: 0 }], host_id: B }) }
    throw new Error('offline')
  }
  await c.switchHere()
  assert.equal(sent.length, 1)
  assert.equal(sent[0].bound, undefined)
  assert.ok(await until(() => c.info.state === 'connected'))
  assert.equal(c.session.host_id, B)
  assert.equal(c.session.access_token, 'pat_b')
  assert.equal(stored().host_id, B)
  assert.equal(hellos.at(-1).bound, B)
  assert.deepEqual(rejectedUrls(A), [])
  c.stop()
})

test('「换到这个 Familiar」：不把清空后的空令牌 session.save 写给原生壳，拿到真实令牌后才存', async () => {
  behaviour = { 'http://bad.lan': { hostId: B } }
  const posted: any[] = []
  const savedNative = g.__PAM_NATIVE__
  const savedWebkit = g.webkit
  // Contract v1 session.save waits for an ack; legacy macOS shells reply { ok: true } after persisting.
  g.webkit = { messageHandlers: { pam: { postMessage: (m: any) => { posted.push(m); return Promise.resolve({ ok: true }) } } } }
  g.__PAM_NATIVE__ = { platform: 'macos', node_id: 'mac-1' }
  try {
    const c = new CoreClient(session('http://bad.lan', ['http://good.lan']))
    c.start()
    assert.ok(await until(() => c.info.error === 'wrong_core'))
    g.fetch = async (u: string) => {
      if (String(u).endsWith('/v1/auth/login')) return res(200, { access_token: 'pat_b', refresh_token: 'prt_b', expires_in: 3600, owner_id: 'o2', roster: [{ core_id: 'c1', url: 'http://bad.lan', priority: 0 }], host_id: B })
      throw new Error('offline')
    }
    await c.switchHere()
    assert.ok(await until(() => c.info.state === 'connected'))
    const saves = posted.filter((m) => m.type === 'session.save')
    assert.ok(saves.length > 0, '换成功后应把真实会话存给原生壳')
    for (const m of saves) {
      assert.ok(m.session.access_token, 'session.save 不能带空 access_token')
      assert.ok(m.session.refresh_token, 'session.save 不能带空 refresh_token')
    }
    assert.equal(saves.at(-1).session.host_id, B)
    assert.equal(saves.at(-1).session.access_token, 'pat_b')
    c.stop()
  } finally {
    g.webkit = savedWebkit
    if (savedNative === undefined) delete g.__PAM_NATIVE__
    else g.__PAM_NATIVE__ = savedNative
    ;(window as any).pamNative?.setSession?.(null)
  }
})

test('中继地址上不能「换到这个 Familiar」（没法在上面 HTTP 登录）', async () => {
  const relay = 'https://relay.example/h/' + B
  const c = new CoreClient(session('http://x.lan'))
  ;(c as any).wrong = { url: relay, hostId: B }
  let called = false
  g.fetch = async () => { called = true; return res(200, {}) }
  await c.switchHere()
  assert.equal(called, false)
})

test('不用的地址记录：只对这个绑定有效；一条都不剩就原样返回', () => {
  clearRejected()
  rejectUrl(A, 'http://bad.lan/')
  rejectUrl(A, 'http://bad.lan')
  assert.deepEqual(rejectedUrls(A), ['http://bad.lan'])
  assert.deepEqual(rejectedUrls(B), [])
  assert.deepEqual(rejectedUrls(undefined), [])
  const list = [{ url: 'http://bad.lan' }, { url: 'http://good.lan' }]
  assert.deepEqual(withoutRejected(list, A), [{ url: 'http://good.lan' }])
  assert.deepEqual(withoutRejected(list, B), list)
  assert.deepEqual(withoutRejected([{ url: 'http://bad.lan' }], A), [{ url: 'http://bad.lan' }])
  const order = entryOrder(null, 'http://bad.lan', undefined, [{ url: 'http://good.lan', core_id: 'local', priority: 0 }])
  assert.deepEqual(withoutRejected(order, A).map((x) => x.url), ['http://good.lan'])
})

test('mismatch：任何一边没有 host_id 都不算对不上，大小写不分', () => {
  assert.equal(mismatch(A, B), true)
  assert.equal(mismatch(A, A.toUpperCase()), false)
  assert.equal(mismatch(undefined, B), false)
  assert.equal(mismatch(A, undefined), false)
  assert.equal(mismatch('', ''), false)
})

test('用户选定的直连地址保持实际线路类型，只有中继入口标成 relay', () => {
  for (const [url, kind] of [['http://192.168.1.2:18820', 'lan'], ['https://relay.example/h/' + A, 'relay'], ['http://127.0.0.1:18820', 'local']]) {
    const order = entryOrder({ url, host_id: A, saved_at: 1 }, url, undefined, [])
    assert.equal(order.length, 1)
    assert.equal(order[0].kind, kind, url)
  }
})
