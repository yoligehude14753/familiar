// 干什么：桌面壳包内 app:// 页面没有 Service Worker 时，经当前 Noise 隧道完成 HTTP 读写（lib/tunnel.tunnelFetch）：
//         tunnelFetch GET/HEAD/POST(string/Uint8Array/Blob)/abort/no-tunnel/error；
//         CoreClient.httpFetchAuth 中继目标走隧道、非中继仍走普通 fetch（含 401/403 failureCode 分流）；
//         uploadResumable 与 browserDownload 在中继上走隧道而不是落到 Cloudflare 404。
// 怎么跑（web/ 下）：npx rolldown test/tunnelFetch.test.ts --file /tmp/tunnelFetch.test.mjs --platform node && node --test --test-force-exit /tmp/tunnelFetch.test.mjs
// 需要：web/node_modules；不连 Core，用假 NoiseSocket。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { Tunnel, setTunnel, tunnelFetch } from '../src/lib/tunnel'
import { CoreClient } from '../src/lib/client'
import { resetInterceptors, setHttpHandlers } from '../src/lib/http'
import { uploadResumable } from '../src/lib/resumable'
import { browserDownload } from '../src/lib/fileFetch'

const enc = new TextEncoder(), dec = new TextDecoder()
const sidOf = (f: Uint8Array) => new DataView(f.buffer, f.byteOffset).getUint32(0, false)
const RELAY = 'https://relay.example/h/aaaaaaaaaaaaaaaa'

interface Req { id: number; method: string; path: string; headers: [string, string][]; hasBody: boolean; body: Uint8Array | null; cancelled: boolean }
interface Reply { status?: number; headers?: [string, string][]; body?: Uint8Array | string; chunks?: Uint8Array[]; error?: string; afterHead?: boolean }

/** 假 NoiseSocket：按流帧协议（REQ/BODY/END → RES/DATA/FIN/RESET）回包；reply 返回 null 时不自动应答（abort 用） */
class FakeSock {
  sent: Uint8Array[] = []
  onstream: ((f: Uint8Array) => void) | null = null
  bufferedAmount = 0
  requests: Req[] = []
  cancelled: number[] = []
  private pending = new Map<number, { req: Req; parts: Uint8Array[] }>()
  constructor(private reply: (req: Req) => Reply | null = (r) => ({ status: 200, body: r.path })) {}
  sendStream(f: Uint8Array) {
    this.sent.push(f.slice())
    const id = sidOf(f), kind = f[4], p = f.subarray(5)
    if (kind === 1) {
      const m = JSON.parse(dec.decode(p))
      const req: Req = { id, method: m.method, path: m.path, headers: m.headers ?? [], hasBody: !!m.body, body: null, cancelled: false }
      this.requests.push(req)
      if (!req.hasBody) this.respond(req)
      else this.pending.set(id, { req, parts: [] })
    } else if (kind === 2) {
      const x = this.pending.get(id)
      if (x) x.parts.push(p.slice())
    } else if (kind === 3) {
      const x = this.pending.get(id)
      if (!x) return
      this.pending.delete(id)
      const n = x.parts.reduce((a, b) => a + b.length, 0), all = new Uint8Array(n)
      let o = 0
      for (const b of x.parts) { all.set(b, o); o += b.length }
      x.req.body = all
      this.respond(x.req)
    } else if (kind === 7) {
      this.cancelled.push(id)
      const x = this.pending.get(id)
      if (x) x.req.cancelled = true
    }
  }
  private respond(req: Req) {
    const r = this.reply(req)
    if (!r) return
    queueMicrotask(() => {
      if (r.error) {
        if (r.afterHead) this.push(req.id, 4, enc.encode(JSON.stringify({ status: r.status ?? 200, headers: r.headers ?? [] })))
        this.push(req.id, 7, enc.encode(JSON.stringify({ code: r.error })))
        return
      }
      const body = typeof r.body === 'string' ? enc.encode(r.body) : r.body ?? new Uint8Array(0)
      const chunks = r.chunks ?? [body]
      const length = chunks.reduce((n, c) => n + c.length, 0)
      this.push(req.id, 4, enc.encode(JSON.stringify({ status: r.status ?? 200, headers: r.headers ?? [], length })))
      for (const c of chunks) if (c.length) this.push(req.id, 5, c)
      this.push(req.id, 6)
    })
  }
  private push(sid: number, kind: number, p: Uint8Array = new Uint8Array(0)) {
    const f = new Uint8Array(5 + p.length)
    new DataView(f.buffer).setUint32(0, sid, false); f[4] = kind; f.set(p, 5)
    this.onstream?.(f)
  }
}

async function until(f: () => boolean, ms = 2000) {
  const t0 = Date.now()
  while (!f()) {
    if (Date.now() - t0 > ms) throw new Error('timeout')
    await new Promise((r) => setTimeout(r, 2))
  }
}

const tick = () => new Promise((r) => setTimeout(r, 5))

test('tunnelFetch GET：路径 / 查询串原样、过滤 hop-by-hop 头、响应分块拼回', async () => {
  const sock = new FakeSock(() => ({ status: 200, headers: [['content-type', 'text/plain'], ['x-test', '1']], chunks: [enc.encode('hel'), enc.encode('lo')] }))
  setTunnel(new Tunnel(sock as any))
  try {
    const r = await tunnelFetch('/v1/files/f1?inline=1', { headers: new Headers({ host: 'bad', connection: 'keep-alive', 'content-length': '99', 'x-keep': 'yes' }) })
    assert.equal(r.status, 200)
    assert.equal(r.headers.get('content-type'), 'text/plain')
    assert.equal(r.headers.get('content-length'), '5')
    assert.equal(r.headers.get('x-test'), '1')
    assert.equal(await r.text(), 'hello')
    const req = sock.requests[0]
    assert.equal(req.method, 'GET')
    assert.equal(req.path, '/v1/files/f1?inline=1')
    assert.equal(req.body, null)
    const hs = Object.fromEntries(req.headers.map(([k, v]) => [k.toLowerCase(), v]))
    assert.equal(hs['x-keep'], 'yes')
    assert.ok(!('host' in hs) && !('connection' in hs) && !('content-length' in hs))
  } finally { setTunnel(null) }
})

test('tunnelFetch HEAD / 204：不建响应体流，响应头照常保留', async () => {
  const sock = new FakeSock((r) => r.method === 'HEAD'
    ? { status: 200, headers: [['content-type', 'application/octet-stream'], ['x-n', '7']] }
    : { status: 204 })
  setTunnel(new Tunnel(sock as any))
  try {
    const h = await tunnelFetch('/v1/files/f1', { method: 'head' })
    assert.equal(h.status, 200)
    assert.equal(h.body, null)
    assert.equal(h.headers.get('x-n'), '7')
    assert.equal(await h.text(), '')
    const g = await tunnelFetch('/v1/empty')
    assert.equal(g.status, 204)
    assert.equal(g.body, null)
    assert.deepEqual(sock.requests.map((x) => `${x.method} ${x.path}`), ['HEAD /v1/files/f1', 'GET /v1/empty'])
  } finally { setTunnel(null) }
})

test('tunnelFetch POST body：string / Uint8Array / ArrayBuffer / ArrayBufferView / Blob 都转成字节', async () => {
  const sock = new FakeSock(() => ({ status: 201, body: 'ok' }))
  setTunnel(new Tunnel(sock as any))
  try {
    const cases: { body: BodyInit; expected: Uint8Array; headers?: HeadersInit }[] = [
      { body: 'ab', expected: new Uint8Array([97, 98]), headers: [['content-type', 'text/plain'], ['Host', 'drop'], ['x-a', '1']] },
      { body: new Uint8Array([1, 2, 3]), expected: new Uint8Array([1, 2, 3]), headers: { authorization: 'Bearer t', Connection: 'close', 'content-length': '3' } },
      { body: new Uint8Array([4, 5, 6, 7]).buffer, expected: new Uint8Array([4, 5, 6, 7]) },
      { body: new DataView(new Uint8Array([8, 9, 10]).buffer), expected: new Uint8Array([8, 9, 10]) },
      { body: new Blob(['blob-body']), expected: enc.encode('blob-body') },
    ]
    for (let i = 0; i < cases.length; i++) {
      const r = await tunnelFetch('/v1/echo', { method: 'post', headers: cases[i].headers, body: cases[i].body })
      assert.equal(r.status, 201)
      assert.equal(await r.text(), 'ok')
      const req = sock.requests[i]
      assert.equal(req.method, 'POST')
      assert.equal(req.path, '/v1/echo')
      assert.deepEqual([...req.body!], [...cases[i].expected], `case ${i}`)
      const hs = Object.fromEntries(req.headers.map(([k, v]) => [k.toLowerCase(), v]))
      assert.ok(!('host' in hs) && !('connection' in hs) && !('content-length' in hs), `case ${i} 过滤 hop-by-hop`)
      if (i === 0) assert.equal(hs['x-a'], '1')
      if (i === 1) assert.equal(hs.authorization, 'Bearer t')
    }
  } finally { setTunnel(null) }
})

test('tunnelFetch abort：调隧道取消函数并报 AbortError（响应前、响应流中）', async () => {
  const sock = new FakeSock(() => null)
  setTunnel(new Tunnel(sock as any))
  try {
    const ac = new AbortController()
    const p = tunnelFetch('/v1/slow', { signal: ac.signal })
    await until(() => sock.requests.length === 1)
    const id = sock.requests[0].id
    ac.abort()
    await assert.rejects(p, (e: any) => e?.name === 'AbortError')
    await until(() => sock.cancelled.includes(id))

    const ac2 = new AbortController()
    const p2 = tunnelFetch('/v1/stream', { signal: ac2.signal })
    await until(() => sock.requests.length === 2)
    const id2 = sock.requests[1].id
    sock['push'](id2, 4, enc.encode(JSON.stringify({ status: 200, headers: [['content-type', 'text/plain']] })))
    const r = await p2
    ac2.abort()
    await assert.rejects(r.text(), (e: any) => e?.name === 'AbortError')
    await until(() => sock.cancelled.includes(id2))

    // 上传发块被发送缓冲卡住时取消也能及时停手（不再继续灌字节）
    sock.bufferedAmount = 1024 * 1024
    const ac3 = new AbortController()
    const p3 = tunnelFetch('/v1/upload', { method: 'POST', body: new Uint8Array(100_000), signal: ac3.signal })
    await until(() => sock.requests.length === 3)
    const id3 = sock.requests[2].id
    ac3.abort()
    await assert.rejects(p3, (e: any) => e?.name === 'AbortError')
    await until(() => sock.cancelled.includes(id3))
    sock.bufferedAmount = 0
  } finally { setTunnel(null) }
})

test('tunnelFetch 没有隧道 / 隧道错误', async () => {
  setTunnel(null)
  await assert.rejects(tunnelFetch('/v1/files/x'), /no tunnel/)

  const sock = new FakeSock((r) => {
    if (r.path === '/v1/bad') return { error: 'boom' }
    if (r.path === '/v1/cut') return { status: 200, error: 'cut', afterHead: true }
    return { status: 200, body: 'ok' }
  })
  setTunnel(new Tunnel(sock as any))
  try {
    await assert.rejects(tunnelFetch('/v1/bad'), (e: any) => e instanceof TypeError && e.message === 'tunnel boom')
    const r = await tunnelFetch('/v1/cut')
    assert.equal(r.status, 200)
    await assert.rejects(r.text(), (e: any) => e instanceof TypeError && e.message === 'tunnel cut')
  } finally { setTunnel(null) }
})

test('CoreClient.httpFetchAuth：中继目标走隧道，局域网直连仍走普通 fetch', async () => {
  const g = globalThis as any
  const origFetch = g.fetch
  const fetchCalls: string[] = []
  g.fetch = async (input: string) => {
    fetchCalls.push(String(input))
    return new Response('from-network', { status: 200, headers: { 'content-type': 'text/plain' } })
  }
  const sock = new FakeSock((r) => ({ status: 200, headers: [['content-type', 'text/plain']], body: 'via-tunnel:' + r.path }))
  setTunnel(new Tunnel(sock as any))
  try {
    const relay = new CoreClient({ base: RELAY, access_token: 'tok_relay', refresh_token: 'r', node_id: 'n', owner_id: 'o', saved_at: 0, roster: [] } as any)
    assert.equal(relay.usesRelayHttp(), true)
    const r = await relay.httpFetchAuth('/v1/files/f1?x=1', { headers: { 'x-extra': '1' } })
    assert.equal(r.status, 200)
    assert.equal(await r.text(), 'via-tunnel:/v1/files/f1?x=1')
    assert.equal(fetchCalls.length, 0)
    assert.equal(sock.requests.length, 1)
    const hs = Object.fromEntries(sock.requests[0].headers.map(([k, v]) => [k.toLowerCase(), v]))
    assert.equal(hs.authorization, 'Bearer tok_relay')
    assert.equal(hs['x-extra'], '1')

    const lan = new CoreClient({ base: 'http://192.168.1.9:18810', access_token: 'tok_lan', refresh_token: 'r', node_id: 'n', owner_id: 'o', saved_at: 0, roster: [] } as any)
    assert.equal(lan.usesRelayHttp(), false)
    const lr = await lan.httpFetchAuth('/v1/files/f1')
    assert.equal(await lr.text(), 'from-network')
    assert.deepEqual(fetchCalls, ['http://192.168.1.9:18810/v1/files/f1'])
    assert.equal(sock.requests.length, 1, '直连不走隧道')
  } finally { g.fetch = origFetch; setTunnel(null) }
})

test('CoreClient.httpFetchAuth：中继隧道 401/403 用 failureCode 分流（403 不清态、401 才重登）', async () => {
  const g = globalThis as any
  const sock = new FakeSock((r) => r.path === '/v1/forbidden'
    ? { status: 403, headers: [['content-type', 'application/json']], body: JSON.stringify({ error: { code: 'fence_denied' } }) }
    : { status: 401, headers: [['content-type', 'application/json']], body: JSON.stringify({ error: { code: 'token_expired' } }) })
  setTunnel(new Tunnel(sock as any))
  try {
    const c = new CoreClient({ base: RELAY, access_token: 'tok', refresh_token: 'r', node_id: 'n', owner_id: 'o', saved_at: 0, roster: [] } as any)
    resetInterceptors()
    const notices: { text: string; code?: string; status?: number }[] = []
    let relogins = 0
    setHttpHandlers({ relogin: () => { relogins++ }, notice: (text, e) => notices.push({ text, ...e }) })
    const r = await c.httpFetchAuth('/v1/forbidden')
    assert.equal(r.status, 403)
    await tick()
    assert.equal(relogins, 0)
    assert.equal(notices.length, 1)
    assert.equal(notices[0].code, 'fence_denied')
    assert.equal(notices[0].status, 403)

    resetInterceptors()
    const reloginCalls: any[] = []
    setHttpHandlers({ relogin: (e) => reloginCalls.push(e), notice: () => {} })
    const u = await c.httpFetchAuth('/v1/unauth')
    assert.equal(u.status, 401)
    await tick()
    assert.equal(reloginCalls.length, 1)
    assert.equal(reloginCalls[0].code, 'token_expired')
    assert.equal(reloginCalls[0].status, 401)
    void g
  } finally { resetInterceptors(); setTunnel(null) }
})

test('uploadResumable：中继地址走 Noise 隧道续传，字节完整且不走网络 / 不带 X-Pam-Bulk', async () => {
  const g = globalThis as any
  const origFetch = g.fetch
  const fetchCalls: string[] = []
  g.fetch = (async (input: string) => { fetchCalls.push(String(input)); throw new Error('network should not be used') }) as any
  interface Up { data: number[]; size: number }
  const uploads = new Map<string, Up>()
  const sock = new FakeSock((req) => {
    const u = new URL('http://core.invalid' + req.path)
    if (u.pathname === '/v1/uploads' && req.method === 'POST') {
      const meta = JSON.parse(dec.decode(req.body ?? new Uint8Array(0)))
      uploads.set('up1', { data: [], size: meta.size })
      return { status: 200, headers: [['content-type', 'application/json']], body: JSON.stringify({ upload_id: 'up1', offset: 0, chunk_size: 4 }) }
    }
    if (u.pathname === '/v1/uploads/up1' && req.method === 'PUT') {
      const up = uploads.get('up1')!
      const off = Number(u.searchParams.get('offset'))
      assert.equal(off, up.data.length, '按 Core 的偏移续传')
      up.data.push(...(req.body ?? []))
      const done = up.data.length >= up.size
      return { status: 200, headers: [['content-type', 'application/json']], body: JSON.stringify(done
        ? { upload_id: 'up1', offset: up.data.length, size: up.size, file: { file_id: 'upl_up1', name: 'f.bin', size: up.size } }
        : { upload_id: 'up1', offset: up.data.length, size: up.size }) }
    }
    return { status: 404, headers: [['content-type', 'application/json']], body: JSON.stringify({ error: { code: 'not_found' } }) }
  })
  setTunnel(new Tunnel(sock as any))
  try {
    const data = new Uint8Array([0, 1, 2, 3, 4, 5, 6, 7, 8, 9])
    const c = { session: { access_token: 'tok' }, bulkRoute: (p: string) => ({ url: RELAY + p, direct: false }) } as any
    const r = await uploadResumable(c, new File([data], 'f.bin'))
    assert.deepEqual(r, { ok: true, att: { file_id: 'upl_up1', name: 'f.bin', size: 10 } })
    assert.deepEqual([...uploads.get('up1')!.data], [...data])
    assert.equal(fetchCalls.length, 0)
    assert.ok(sock.requests.some((x) => x.method === 'POST' && x.path === '/v1/uploads'))
    assert.ok(sock.requests.some((x) => x.method === 'PUT' && x.path.startsWith('/v1/uploads/up1?offset=')))
    for (const x of sock.requests) {
      const hs = Object.fromEntries(x.headers.map(([k, v]) => [k.toLowerCase(), v]))
      assert.equal(hs.authorization, 'Bearer tok')
      assert.ok(!('x-pam-bulk' in hs), '走聊天隧道时不应带 X-Pam-Bulk')
    }
  } finally { g.fetch = origFetch; setTunnel(null) }
})

test('browserDownload：中继地址经隧道取回 Blob 再下载，不落中继 404 链接', async () => {
  const g = globalThis as any
  const origFetch = g.fetch
  const fetchCalls: string[] = []
  g.fetch = (async (input: string) => { fetchCalls.push(String(input)); throw new Error('network should not be used') }) as any
  const sock = new FakeSock(() => ({ status: 200, headers: [['content-type', 'text/plain'], ['content-disposition', 'attachment; filename="a.txt"']], body: 'hello-file' }))
  setTunnel(new Tunnel(sock as any))

  const doc = g.document
  const saved = { createElement: doc.createElement, body: doc.body }
  const made: any[] = []
  doc.createElement = (tag: string) => { const a: any = { tag, clicked: 0, removed: 0, click() { a.clicked++ }, remove() { a.removed++ } }; made.push(a); return a }
  doc.body = { appendChild: (a: any) => { a.attached = true } }
  const created: Blob[] = [], revoked: string[] = []
  const savedUrl = { create: (URL as any).createObjectURL, revoke: (URL as any).revokeObjectURL }
  ;(URL as any).createObjectURL = (b: Blob) => { created.push(b); return 'blob:test/' + created.length }
  ;(URL as any).revokeObjectURL = (u: string) => { revoked.push(u) }
  const timers: (() => void)[] = []
  const savedTimeout = g.setTimeout
  g.setTimeout = ((f: () => void) => { timers.push(f); return 1 }) as any
  try {
    await browserDownload((p) => RELAY + p, '/v1/files/f1', 'a.txt', { authorization: 'Bearer tok' })
    assert.equal(fetchCalls.length, 0)
    assert.equal(made.length, 1)
    assert.equal(made[0].download, 'a.txt')
    assert.equal(made[0].href, 'blob:test/1')
    assert.equal(made[0].attached, true)
    assert.equal(made[0].clicked, 1)
    assert.equal(made[0].removed, 1)
    assert.equal(created.length, 1)
    assert.equal(await created[0].text(), 'hello-file')
    assert.equal(sock.requests.length, 1)
    assert.equal(`${sock.requests[0].method} ${sock.requests[0].path}`, 'GET /v1/files/f1')
    const hs = Object.fromEntries(sock.requests[0].headers.map(([k, v]) => [k.toLowerCase(), v]))
    assert.equal(hs.authorization, 'Bearer tok')
    assert.equal(timers.length, 1)
    timers[0]()
    assert.deepEqual(revoked, ['blob:test/1'])
  } finally {
    g.setTimeout = savedTimeout
    g.fetch = origFetch
    ;(URL as any).createObjectURL = savedUrl.create
    ;(URL as any).revokeObjectURL = savedUrl.revoke
    Object.assign(doc, saved)
    setTunnel(null)
  }
})
