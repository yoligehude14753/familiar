// Native Transport Bridge contract v1 (Windows / Linux Electron main) tests.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createServer } from 'node:http'
import { once } from 'node:events'
import { Handshake } from '../dist/transport/noise.js'
import { NoiseSocket, NoiseTunnel, PIN_MISMATCH } from '../dist/transport/noise.js'
import { NativeCoreTransport, parseJoinLink } from '../dist/transport/native-transport.js'
import {
  TRANSPORT_PROTOCOL, REQUIRED_TRANSPORT_ERROR_CODES, TRANSPORT_ERROR_CODES, validClearAck, transportErrorReply,
  buildRequestHeaders, cleanRequestHeaders, requestUrl, wsUrlFor, routeOrder, isRelayUrl, isLoopbackUrl,
  PAGE_TO_NATIVE_MESSAGES, NATIVE_TO_PAGE_MESSAGES, TRANSPORT_HTTP_METHODS, TRANSPORT_STATES, TRANSPORT_LINK_ERRORS,
} from '../dist/transport/index.js'
import { readSession, writeSession } from '../dist/session-store.js'

const wait = (ms) => new Promise((r) => setTimeout(r, ms))
async function until(fn, timeout = 1500) {
  const end = Date.now() + timeout
  for (;;) {
    const v = await fn()
    if (v) return v
    if (Date.now() > end) throw new Error('timeout waiting for condition')
    await wait(5)
  }
}

class FakeWS {
  static instances = []
  constructor(url, protocols) {
    this.url = String(url)
    this.protocols = protocols
    this.readyState = 0
    this.sent = []
    this.closed = false
    this.binaryType = 'arraybuffer'
    FakeWS.instances.push(this)
  }
  send(data) {
    this.sent.push(data)
    if (typeof data === 'string' && this.onSent) this.onSent(data)
  }
  close(code = 1000) { this.closed = true; this.readyState = 3; this.closeCode = code }
  // helpers for tests
  open() { this.readyState = 1; this.onopen?.({}) }
  msg(obj) { this.onmessage?.({ data: JSON.stringify(obj) }) }
  drop(code = 1000) { this.readyState = 3; this.onclose?.({ code }) }
  jsonSent() { return this.sent.filter((x) => typeof x === 'string').map((x) => JSON.parse(x)) }
}

function newTransport(o = {}) {
  const dir = o.userData ?? mkdtempSync(join(tmpdir(), 'familiar-transport-'))
  const events = { events: [], states: [], hellos: [], sessions: [], http: [], ws: [] }
  const t = new NativeCoreTransport({
    platform: 'linux',
    userData: dir,
    getWebContents: () => null,
    onSession: (s, reason) => events.sessions.push({ s, reason }),
    onState: (s) => events.states.push(s),
    onHello: (h) => events.hellos.push(h),
    onEvent: (e) => events.events.push(e),
    onHttpPush: (p) => events.http.push(p),
    onWsPush: (p) => events.ws.push(p),
    WebSocket: FakeWS,
    localCoreUrl: o.localCoreUrl,
    localAuthToken: o.localAuthToken,
    ...o.extra,
  })
  return { t, dir, events }
}

test('contract constants and helper policy match shell_transport.json', () => {
  assert.equal(TRANSPORT_PROTOCOL, 1)
  assert.ok(REQUIRED_TRANSPORT_ERROR_CODES.every((c) => TRANSPORT_ERROR_CODES.includes(c)))
  assert.equal(validClearAck({ ok: true, cleared: { transport: true, session: true, device_secret: true, tunnel: true, boot_cache: true }, generation: 1 }), true)
  assert.equal(validClearAck({ ok: true, cleared: { transport: true, session: true, device_secret: false, tunnel: true, boot_cache: true }, generation: 1 }), false)
  assert.equal(isRelayUrl('https://relay.example/h/ovfhx4r6tihnqhrg'), true)
  assert.equal(isLoopbackUrl('http://127.0.0.1:18820'), true)
  assert.equal(isLoopbackUrl('https://example.com'), false)
  assert.equal(isLoopbackUrl('http://localhost:18820'), true)
  const proto = JSON.parse(readFileSync(new URL('../../proto/shell_transport.json', import.meta.url), 'utf8'))
  assert.deepEqual([...TRANSPORT_ERROR_CODES], proto.error_codes.transport)
  assert.deepEqual([...REQUIRED_TRANSPORT_ERROR_CODES], proto.error_codes.required)
  assert.deepEqual([...PAGE_TO_NATIVE_MESSAGES], proto.messages.page_to_native.map((m) => m.type))
  assert.deepEqual([...NATIVE_TO_PAGE_MESSAGES], proto.messages.native_to_page.map((m) => m.type))
  assert.deepEqual([...TRANSPORT_HTTP_METHODS], proto.http.methods)
  assert.deepEqual([...TRANSPORT_STATES], proto.payloads.TransportState.states)
  assert.deepEqual([...TRANSPORT_LINK_ERRORS], proto.payloads.TransportState.errors)
})

test('auth headers come from native memory and X-Pam-Local only targets the configured loopback local Core', () => {
  const clean = cleanRequestHeaders({ authorization: 'Bearer evil', 'X-Pam-Local': 'evil', cookie: 'x', 'content-type': 'application/json' })
  assert.deepEqual(clean, { 'content-type': 'application/json' })
  const local = buildRequestHeaders({ url: 'http://127.0.0.1:18820/v1/test', sessionBase: 'http://127.0.0.1:18820', accessToken: 'tok', localCoreUrl: 'http://127.0.0.1:18820', localCoreHeaders: () => ({ 'X-Pam-Local': 'local-token' }), headers: { authorization: 'Bearer page' } })
  assert.equal(local.Authorization, 'Bearer tok')
  assert.equal(local['X-Pam-Local'], 'local-token')
  const remote = buildRequestHeaders({ url: 'https://core.example/v1/test', sessionBase: 'https://core.example', accessToken: 'tok', localCoreUrl: 'http://127.0.0.1:18820', localCoreHeaders: () => ({ 'X-Pam-Local': 'local-token' }) })
  assert.equal(remote.Authorization, 'Bearer tok')
  assert.equal(remote['X-Pam-Local'], undefined)
  const relay = buildRequestHeaders({ url: 'https://relay.example/h/ovfhx4r6tihnqhrg', sessionBase: 'https://relay.example/h/ovfhx4r6tihnqhrg', accessToken: 'tok', localCoreUrl: 'http://127.0.0.1:18820', localCoreHeaders: () => ({ 'X-Pam-Local': 'local-token' }) })
  assert.equal(relay['X-Pam-Local'], undefined)
  const offOrigin = buildRequestHeaders({ url: 'https://evil.example/v1/test', sessionBase: 'https://core.example', accessToken: 'tok' })
  assert.equal(offOrigin.Authorization, undefined)
  const none = buildRequestHeaders({ url: 'http://127.0.0.1:18820/v1/health', sessionBase: 'http://127.0.0.1:18820', accessToken: 'tok', auth: 'none', localCoreUrl: 'http://127.0.0.1:18820', localCoreHeaders: () => ({ 'X-Pam-Local': 'local-token' }) })
  assert.equal(none.Authorization, undefined)
  assert.equal(none['X-Pam-Local'], undefined)
  // Tokens never travel in URLs.
  const u = new URL(requestUrl('http://127.0.0.1:18820', '/v1/test?access_token=secret&x=1'))
  assert.equal(u.searchParams.get('access_token'), null)
  assert.equal(u.searchParams.get('x'), '1')
  assert.equal(wsUrlFor('http://127.0.0.1:18820', '/v1/browser/websockify').startsWith('ws://127.0.0.1:18820/'), true)
  assert.throws(() => requestUrl('http://127.0.0.1:18820', 'https://evil.example/steal'), (e) => e.code === 'bad_request')
  assert.throws(() => requestUrl('http://127.0.0.1:18820', '//evil.example/steal'), (e) => e.code === 'bad_request')
})

test('routeOrder puts custom entry first, then base, then roster by priority', () => {
  const session = {
    base: 'https://core.example', node_id: 'linux-1', access_token: 'tok',
    custom_entry: { url: 'https://custom.example', saved_at: 1 },
    roster: [
      { core_id: 'c', url: 'https://relay.example/h/hhhh2222aaaa2222', priority: 9, kind: 'relay' },
      { core_id: 'c', url: 'http://192.168.1.5:18820', priority: 1, kind: 'lan' },
    ],
  }
  assert.deepEqual(routeOrder(session).map((r) => r.url), ['https://custom.example', 'https://core.example', 'http://192.168.1.5:18820', 'https://relay.example/h/hhhh2222aaaa2222'])
})

test('start → hello_ok → rpc / cancel / event dedupe and reconnect replay', async (t) => {
  FakeWS.instances = []
  const { t: tr, dir, events } = newTransport()
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const session = { base: 'http://127.0.0.1:18820', node_id: 'linux-1', access_token: 'acc1', host_id: 'hhhh2222aaaa2222' }
  const started = tr.start(session, { lastSeq: 0, role: 'reader' })
  const ws = await until(() => FakeWS.instances[0])
  assert.equal(ws.url, 'ws://127.0.0.1:18820/v1/ws')
  ws.open()
  const hello = ws.jsonSent()[0]
  assert.equal(hello.type, 'hello')
  assert.equal(hello.access_token, 'acc1')
  assert.equal(hello.platform, 'linux')
  assert.equal(hello.node_id, 'linux-1')
  assert.equal(hello.connection_role, 'reader')
  assert.equal(hello.lazy_widget_html, true)
  assert.equal(hello.stream_modes.includes('v2'), true)
  ws.msg({ type: 'hello_ok', core_id: 'core-1', seq: 10, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary', naming_asked: true })
  const res = await started
  assert.equal(res.generation, 1)
  assert.equal(res.session.access_token, 'acc1')
  assert.equal('refresh_token' in res.session, false)
  assert.equal(tr.status().state, 'connected')
  assert.equal(events.hellos[0].coreId, 'core-1')
  assert.equal(events.hellos[0].naming_asked, true)

  // RPC success + structured error + cancel
  const p = tr.rpc('r1', 'core.status', {})
  await until(() => ws.jsonSent().find((f) => f.type === 'req' && f.id === 'r1'))
  ws.msg({ type: 'res', id: 'r1', ok: true, result: { role: 'primary' } })
  assert.deepEqual(await p, { role: 'primary' })
  const bad = tr.rpc('r2', 'bad.method', {})
  await until(() => ws.jsonSent().find((f) => f.type === 'req' && f.id === 'r2'))
  ws.msg({ type: 'res', id: 'r2', ok: false, error: { code: 'forbidden', message: 'no' } })
  await assert.rejects(bad, (e) => e.code === 'forbidden' && /no/.test(e.message) && transportErrorReply(e).error.raw === 'no')
  const canceled = tr.rpc('r3', 'slow.method', {}, 5000)
  tr.cancel('r3')
  await assert.rejects(canceled, (e) => {
    assert.deepEqual(transportErrorReply(e).error, { code: 'cancelled' })
    return true
  })

  // Events dedupe by seq
  ws.msg({ type: 'event', event: 'delta.message_start', payload: { a: 1 }, seq: 11, ts_ms: 100 })
  ws.msg({ type: 'event', event: 'delta.message_start', payload: { a: 1 }, seq: 11, ts_ms: 101 })
  ws.msg({ type: 'event', event: 'delta.turn_done', payload: { ok: true }, seq: 12, ts_ms: 102 })
  assert.deepEqual(events.events.map((e) => e.seq), [11, 12])

  // Stop rejects pending RPC and closes socket.
  const pending = tr.rpc('r4', 'slow.method', {}, 5000)
  const stop = await tr.stop('user')
  assert.equal(stop.generation, 2)
  assert.equal(ws.closed, true)
  await assert.rejects(pending, (e) => e.code === 'cancelled')
  assert.equal(tr.status().state, 'idle')

  // Restart with lastSeq=11 replays buffered event seq 12 on the new connection.
  FakeWS.instances = []
  const started2 = tr.start(session, { lastSeq: 11, role: 'reader' })
  const ws2 = await until(() => FakeWS.instances[0])
  ws2.open()
  ws2.msg({ type: 'hello_ok', core_id: 'core-1', seq: 12, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary' })
  await started2
  assert.deepEqual(events.events.map((e) => e.seq), [11, 12, 12])
  // Old socket close must not schedule a reconnect / mutate current state.
  ws.drop(1006)
  assert.equal(tr.status().state, 'connected')
  await tr.stop('user')
})

test('http.open sends native Authorization / X-Pam-Local, streams chunks, supports request body chunks and retries 401 once', async (t) => {
  FakeWS.instances = []
  const seen = []
  const server = createServer((req, res) => {
    const chunks = []
    req.on('data', (c) => chunks.push(c))
    req.on('end', () => {
      const body = Buffer.concat(chunks).toString('utf8')
      seen.push({ url: req.url, method: req.method, headers: req.headers, body })
      if (req.url === '/v1/auth/refresh') {
        res.writeHead(200, { 'content-type': 'application/json' })
        res.end(JSON.stringify({ access_token: 'acc-refreshed', refresh_token: 'ref-2', expires_in: 3600, host_id: 'hhhh2222aaaa2222' }))
        return
      }
      if (req.url === '/v1/test-401' && req.headers.authorization === 'Bearer acc-old') {
        res.writeHead(401, { 'content-type': 'application/json' })
        res.end(JSON.stringify({ error: { code: 'token_invalid' } }))
        return
      }
      if (req.url === '/v1/echo') {
        res.writeHead(200, { 'content-type': 'text/plain', 'x-echo': 'yes' })
        res.end(body || 'hello')
        return
      }
      res.writeHead(200, { 'content-type': 'text/plain' })
      res.end('hello')
    })
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  t.after(() => server.close())
  const port = server.address().port
  const base = `http://127.0.0.1:${port}`
  const { t: tr, dir, events } = newTransport({ localCoreUrl: base, localAuthToken: 'local-secret' })
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const session = { base, node_id: 'linux-1', access_token: 'acc-old', refresh_token: 'ref-1', host_id: 'hhhh2222aaaa2222' }
  const started = tr.start(session)
  const ws = await until(() => FakeWS.instances[0])
  ws.open()
  ws.msg({ type: 'hello_ok', core_id: 'core-1', seq: 1, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary' })
  await started

  const endPromise = () => until(() => events.http.find((p) => p.type === 'transport.http.end'))
  await tr.httpOpen({ id: 'h1', method: 'GET', path: '/v1/test' })
  const end1 = await endPromise()
  const data1 = events.http.filter((p) => p.type === 'transport.http.data' && p.id === 'h1')
  assert.equal(Buffer.concat(data1.map((p) => Buffer.from(p.data_base64, 'base64'))).toString(), 'hello')
  assert.equal(end1.status, 200)
  assert.equal(seen.at(-1).url, '/v1/test')
  assert.equal(seen.at(-1).headers.authorization, 'Bearer acc-old')
  assert.equal(seen.at(-1).headers['x-pam-local'], 'local-secret')

  // Upload body via chunks (arriving out of order is fine), response echoes it.
  events.http.length = 0
  await tr.httpOpen({ id: 'h2', method: 'POST', path: '/v1/echo', body_mode: 'chunks' })
  await tr.httpChunk('h2', 1, Buffer.from('world'))
  await tr.httpChunk('h2', 0, Buffer.from('hello '))
  await tr.httpEnd('h2')
  const end2 = await until(() => events.http.find((p) => p.type === 'transport.http.end' && p.id === 'h2'))
  const data2 = events.http.filter((p) => p.type === 'transport.http.data' && p.id === 'h2')
  assert.equal(Buffer.concat(data2.map((p) => Buffer.from(p.data_base64, 'base64'))).toString(), 'hello world')
  assert.equal(seen.at(-1).headers.authorization, 'Bearer acc-old')

  // 401 triggers exactly one native refresh + retry with rotated token and pushes transport.session.
  events.http.length = 0
  events.sessions.length = 0
  await tr.httpOpen({ id: 'h3', method: 'GET', path: '/v1/test-401' })
  const end3 = await until(() => events.http.find((p) => p.type === 'transport.http.end' && p.id === 'h3'))
  assert.equal(end3.status, 200)
  assert.equal(seen.filter((r) => r.url === '/v1/auth/refresh').length, 1)
  const testCalls = seen.filter((r) => r.url === '/v1/test-401')
  assert.deepEqual(testCalls.map((r) => r.headers.authorization), ['Bearer acc-old', 'Bearer acc-refreshed'])
  assert.equal(events.sessions.length, 1)
  assert.equal(events.sessions[0].reason, 'refresh')
  assert.equal(events.sessions[0].s.access_token, 'acc-refreshed')
  await tr.stop('user')
})

test('http chunked upload to unknown/cancelled stream returns structured error and stop cancels in-flight work', async () => {
  FakeWS.instances = []
  const { t: tr, dir } = newTransport()
  await assert.rejects(tr.httpChunk('missing', 0, Buffer.from('x')), (e) => e.code === 'bad_request')
  const session = { base: 'http://127.0.0.1:18820', node_id: 'linux-1', access_token: 'acc' }
  const started = tr.start(session)
  const ws = await until(() => FakeWS.instances[0])
  ws.open()
  ws.msg({ type: 'hello_ok', core_id: 'core-1', seq: 1, proto: 1 })
  await started
  await assert.rejects(tr.httpChunk('nope', 0, Buffer.from('x')), (e) => e.code === 'bad_request')
  const pending = tr.rpc('r1', 'x', {})
  await tr.stop('logout')
  await assert.rejects(pending, (e) => e.code === 'cancelled')
  rmSync(dir, { recursive: true, force: true })
})

test('auth.login/auth.device/auth.refresh persist session, push public session without refresh_token, and clearSession purges files', async (t) => {
  FakeWS.instances = []
  const deviceBodies = []
  const server = createServer((req, res) => {
    const chunks = []
    req.on('data', (c) => chunks.push(c))
    req.on('end', () => {
      const body = JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}')
      res.writeHead(200, { 'content-type': 'application/json' })
      if (req.url === '/v1/auth/login') {
        res.end(JSON.stringify({ access_token: 'a1', refresh_token: 'r1', device_secret: 'pds_1', expires_in: 3600, owner_id: 'o1', host_id: 'hhhh2222aaaa2222', core_pub: 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA', node_id: body.node_id }))
      } else if (req.url === '/v1/auth/device') {
        deviceBodies.push(body)
        res.end(JSON.stringify({ access_token: 'a2', refresh_token: 'r2', device_secret: 'pds_2', expires_in: 3600, host_id: 'hhhh2222aaaa2222', node_id: 'linux-login' }))
      } else if (req.url === '/v1/auth/refresh') {
        res.end(JSON.stringify({ access_token: 'a3', refresh_token: 'r3', expires_in: 3600, host_id: 'hhhh2222aaaa2222', node_id: 'linux-login' }))
      } else {
        res.writeHead(404)
        res.end('{}')
      }
    })
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  t.after(() => server.close())
  const base = `http://127.0.0.1:${server.address().port}`
  const { t: tr, dir, events } = newTransport()
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const login = await tr.authLogin({ base, node_id: 'linux-login', display_name: 'Box' })
  assert.equal(login.access_token, 'a1')
  assert.equal('refresh_token' in login, false)
  assert.equal('device_secret' in login, false)
  assert.equal(events.sessions.at(-1).reason, 'login')
  const devEmpty = await tr.authDevice({ secret: '', base, node_id: 'linux-login' })
  assert.equal(devEmpty.access_token, 'a2')
  assert.equal('device_secret' in devEmpty, false)
  assert.equal(deviceBodies.at(-1).secret, 'pds_1', 'empty page secret falls back to native-held device_secret')
  const dev = await tr.authDevice({ secret: 'pds_1', base, node_id: 'linux-login' })
  assert.equal(dev.access_token, 'a2')
  assert.equal('refresh_token' in dev, false)
  const refreshed = await tr.authRefresh()
  assert.equal(refreshed.access_token, 'a3')
  assert.equal('refresh_token' in refreshed, false)
  assert.equal('device_secret' in refreshed, false)
  for (const e of events.sessions) {
    assert.equal('refresh_token' in e.s, false)
    assert.equal('device_secret' in e.s, false)
  }
  assert.equal(events.sessions.at(-1).reason, 'refresh')
  const ack = await tr.clearSession()
  assert.deepEqual(ack, { ok: true, cleared: { transport: true, session: true, device_secret: true, tunnel: true, boot_cache: true }, generation: ack.generation })
  assert.equal(typeof ack.generation, 'number')
  // files purged
  const { existsSync } = await import('node:fs')
  assert.equal(existsSync(join(dir, 'native-session.json')), false)
  assert.equal(existsSync(join(dir, 'device-secret.json')), false)
})

test('a local IPv6 route and its IPv4 fallback share identity but remain separately reachable', async t => {
  FakeWS.instances = []
  const { t: tr, dir } = newTransport({ extra: { platform: 'windows' } })
  t.after(() => { tr.stopSync(); rmSync(dir, { recursive: true, force: true }) })
  const base = 'http://127.0.0.1:18820'
  const started = tr.start({ base, node_id: 'win-1', access_token: 'a',
    custom_entry: { url: 'http://[::1]:18820', saved_at: 1 } })
  const ipv6 = await until(() => FakeWS.instances[0])
  assert.equal(ipv6.url, 'ws://[::1]:18820/v1/ws')
  ipv6.drop(1006)
  const ipv4 = await until(() => FakeWS.instances[1])
  assert.equal(ipv4.url, 'ws://127.0.0.1:18820/v1/ws')
  ipv4.open()
  ipv4.msg({ type: 'hello_ok', core_id: 'c', seq: 0 })
  await started
  assert.equal(tr.httpBase(), base)
})

test('route failover updates http_base to the active route instead of keeping the failed base', async (t) => {
  FakeWS.instances = []
  const { t: tr, dir, events } = newTransport()
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const session = {
    base: 'http://127.0.0.1:18821', node_id: 'linux-1', access_token: 'acc',
    roster: [{ core_id: 'core-1', url: 'http://127.0.0.1:18822', priority: 1, kind: 'lan' }],
  }
  const started = tr.start(session)
  const ws1 = await until(() => FakeWS.instances[0])
  ws1.open()
  ws1.drop(1006)
  const ws2 = await until(() => FakeWS.instances[1])
  assert.equal(ws2.url, 'ws://127.0.0.1:18822/v1/ws')
  ws2.open()
  ws2.msg({ type: 'hello_ok', core_id: 'core-1', seq: 1, proto: 1, role: 'primary' })
  const res = await started
  assert.equal(res.state.http_base, 'http://127.0.0.1:18822')
  assert.equal(tr.status().http_base, 'http://127.0.0.1:18822')
  assert.equal(tr.status().via, 'http://127.0.0.1:18822')
  assert.equal(events.states.at(-1).http_base, 'http://127.0.0.1:18822')
  await tr.stop('user')
})

test('internal reconnect sends the native last_event cursor, preserves hello passthrough, and honours reset', async (t) => {
  FakeWS.instances = []
  const { t: tr, dir, events } = newTransport({ extra: { platform: 'windows' } })
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const session = { base: 'http://127.0.0.1:18820', node_id: 'linux-1', access_token: 'acc', host_id: 'hhhh2222aaaa2222' }
  const started = tr.start(session)
  const ws1 = await until(() => FakeWS.instances[0])
  ws1.open()
  const firstFrame = ws1.jsonSent()[0]
  assert.equal(firstFrame.type, 'hello')
  assert.equal(firstFrame.platform, 'windows')
  assert.equal(firstFrame.lazy_widget_html, true)
  ws1.msg({
    type: 'hello_ok', core_id: 'core-1', seq: 10, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary',
    client_config: { theme: 'x' }, epoch: 'ep-1', reset: true,
  })
  await started
  const firstHello = events.hellos[0]
  assert.equal(firstHello.role, 'primary')
  assert.equal(firstHello.host_id, 'hhhh2222aaaa2222')
  assert.equal(firstHello.reset, true)
  assert.equal(firstHello.resync, true)
  assert.deepEqual(firstHello.client_config, { theme: 'x' })
  ws1.msg({ type: 'event', event: 'delta.a', payload: {}, seq: 11, ts_ms: 1 })
  ws1.msg({ type: 'event', event: 'delta.b', payload: {}, seq: 12, ts_ms: 2 })
  assert.deepEqual(events.events.map((e) => e.seq), [11, 12])

  // Drop the socket; native reconnect runs without web calling transport.start again.
  ws1.drop(1006)
  const ws2 = await until(() => FakeWS.instances[1], 2600)
  ws2.open()
  const hello2 = ws2.jsonSent()[0]
  assert.equal(hello2.type, 'hello')
  assert.equal(hello2.lazy_widget_html, true)
  assert.equal(hello2.last_seq, 12)
  ws2.msg({ type: 'hello_ok', core_id: 'core-1', seq: 10, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary' })
  await until(() => events.states.at(-1).state === 'connected')
  ws2.msg({ type: 'event', event: 'delta.c', payload: {}, seq: 13, ts_ms: 3 })
  assert.deepEqual(events.events.map((e) => e.seq), [11, 12, 13])
  await tr.stop('user')
})

test('wrong_core / client_too_old close codes and offline failures map to the contract state errors', async (t) => {
  FakeWS.instances = []
  const { t: tr, dir, events } = newTransport()
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const session = { base: 'http://127.0.0.1:18820', node_id: 'linux-1', access_token: 'acc', host_id: 'hhhh2222aaaa2222' }

  const p1 = tr.start(session)
  const ws1 = await until(() => FakeWS.instances.at(-1))
  ws1.open()
  ws1.drop(4412)
  await assert.rejects(p1, (e) => e.code === 'wrong_core')
  assert.equal(tr.status().error, 'wrong_core')
  await tr.stop('user')

  const p2 = tr.start(session)
  const ws2 = await until(() => FakeWS.instances.at(-1))
  ws2.open()
  ws2.drop(4426)
  await assert.rejects(p2, (e) => e.code === 'client_too_old')
  assert.equal(tr.status().error, 'client_too_old')
  await tr.stop('user')

  const before = FakeWS.instances.length
  const p3 = tr.start(session)
  const ws3 = await until(() => FakeWS.instances.at(-1))
  ws3.open()
  ws3.drop(1006)
  await assert.rejects(p3, (e) => e.code === 'offline')
  assert.equal(tr.status().error, 'lost')
  await tr.stop('user')
  await wait(20)
  assert.equal(FakeWS.instances.length, before + 1, 'terminal close codes must not schedule another attempt')

  const p4 = tr.start(session)
  const ws4 = await until(() => FakeWS.instances.at(-1))
  ws4.open()
  ws4.msg({ type: 'hello_ok', core_id: 'other-core', seq: 1, host_id: 'otherhost22222222', proto: 1, role: 'primary' })
  await assert.rejects(p4, (e) => e.code === 'wrong_core')
  await tr.stop('user')
})

test('initial connection failure schedules a native reconnect', async (t) => {
  FakeWS.instances = []
  const { t: tr, dir, events } = newTransport()
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const session = { base: 'http://127.0.0.1:18820', node_id: 'linux-1', access_token: 'acc', host_id: 'hhhh2222aaaa2222' }
  const p = tr.start(session)
  const ws1 = await until(() => FakeWS.instances[0])
  ws1.open()
  ws1.drop(1006)
  await assert.rejects(p, (e) => e.code === 'offline')
  assert.equal(events.states.at(-1).error, 'lost')
  const ws2 = await until(() => FakeWS.instances[1], 2600)
  ws2.open()
  ws2.msg({ type: 'hello_ok', core_id: 'core-1', seq: 1, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary' })
  await until(() => tr.status().state === 'connected')
  await tr.stop('user')
})

test('persistence failure is reported as session_save_failed and rolls back in-memory state', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-persist-fail-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const t2 = new NativeCoreTransport({
    platform: 'linux', userData: dir, getWebContents: () => null,
    onSession: () => {}, onState: () => {}, onHello: () => {}, onEvent: () => {},
    WebSocket: FakeWS,
    codec: { available: () => true, encrypt: () => { throw new Error('disk full') }, decrypt: () => '' },
  })
  const session = { base: 'http://127.0.0.1:18820', node_id: 'linux-1', access_token: 'acc' }
  assert.throws(() => t2.saveSession(session), (e) => e.code === 'session_save_failed' && /disk full/.test(e.message))
  assert.equal(t2.status().state, 'idle')
})

test('in-flight refresh cannot resurrect session or files after logout', async (t) => {
  FakeWS.instances = []
  let release
  const server = createServer((req, res) => {
    const chunks = []
    req.on('data', (c) => chunks.push(c))
    req.on('end', async () => {
      if (req.url === '/v1/auth/login') {
        res.writeHead(200, { 'content-type': 'application/json' })
        res.end(JSON.stringify({ access_token: 'a1', refresh_token: 'r1', device_secret: 'pds_1', expires_in: 3600, host_id: 'hhhh2222aaaa2222' }))
        return
      }
      if (req.url === '/v1/auth/refresh') {
        await new Promise((resolve) => { release = resolve })
        res.writeHead(200, { 'content-type': 'application/json' })
        res.end(JSON.stringify({ access_token: 'a2', refresh_token: 'r2', expires_in: 3600, host_id: 'hhhh2222aaaa2222' }))
        return
      }
      res.writeHead(404)
      res.end('{}')
    })
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  t.after(() => server.close())
  const { t: tr, dir, events } = newTransport()
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const base = `http://127.0.0.1:${server.address().port}`
  await tr.authLogin({ base, node_id: 'linux-1' })
  const before = events.sessions.length
  assert.equal(existsSync(join(dir, 'native-session.json')), true)
  const refreshing = tr.authRefresh()
  await until(() => !!release)
  const ack = await tr.clearSession()
  assert.equal(ack.ok, true)
  release()
  await assert.rejects(refreshing, (e) => e.code === 'cancelled')
  await wait(30)
  assert.equal(events.sessions.length, before)
  assert.equal(existsSync(join(dir, 'native-session.json')), false)
  assert.equal(existsSync(join(dir, 'device-secret.json')), false)
})

test('local RPC failures never send a method name or system error to the page', async (t) => {
  const { t: tr, dir } = newTransport()
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  await assert.rejects(tr.rpc('add', 'models.share_add'), (error) => {
    assert.deepEqual(transportErrorReply(error).error, { code: 'disconnected' })
    return true
  })
  assert.deepEqual(transportErrorReply(new Error('HTTP 401 EACCES')).error, { code: 'unknown' })
})

for (const locale of ['zh', 'en']) {
  test('direct and relay HTTP failures use the package language: ' + locale, async (t) => {
    const fail = () => { throw new Error('HTTP 401 EACCES C:\\private\\file') }
    const { t: tr, dir, events } = newTransport({ extra: { platform: 'windows', locale, fetch: fail } })
    t.after(() => rmSync(dir, { recursive: true, force: true }))
    tr.via = 'https://core.example'
    await tr.httpOpen({ id: 'direct', method: 'GET', path: '/v1/data' })
    tr.usesRelayHttp = true
    tr.tunnel = new NoiseTunnel({ sendStream: fail })
    await tr.httpOpen({ id: 'relay', method: 'GET', path: '/v1/data' })
    await until(() => events.http.length === 2)
    const message = locale === 'en' ? 'Connection interrupted. Check your network and try again.' : '连接中断了，请检查网络后重试。'
    for (const id of ['direct', 'relay']) {
      assert.deepEqual(events.http.find(p => p.id === id), { type: 'transport.http.error', id, code: 'network', message })
    }
  })
}

test('relay HTTP streaming pushes chunks, and cancel/timeout abort the tunnel stream', async (t) => {
  const { t: tr, dir, events } = newTransport()
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  tr.session = { base: 'https://relay.example/h/hhhh2222aaaa2222', node_id: 'linux-1', access_token: 'acc', host_id: 'hhhh2222aaaa2222' }
  tr.via = 'https://relay.example/h/hhhh2222aaaa2222'
  tr.viaRelay = true
  tr.usesRelayHttp = true
  let current = null
  tr.tunnel = {
    openHttp(_method, _path, _headers, _body, handlers) {
      current = { handlers, cancelled: false }
      return { cancel: () => { if (current) { current.cancelled = true; handlers.error?.('cancelled') } } }
    },
  }
  // streaming success
  await tr.httpOpen({ id: 'r1', method: 'GET', path: '/v1/data' })
  await until(() => current && current.handlers)
  current.handlers.head(200, { 'x-a': '1' })
  current.handlers.data(Buffer.from('hello'))
  current.handlers.data(Buffer.from(' world'))
  current.handlers.end()
  const end1 = await until(() => events.http.find((p) => p.type === 'transport.http.end' && p.id === 'r1'))
  assert.equal(end1.status, 200)
  assert.equal(end1.bytes, 11)
  const data1 = events.http.filter((p) => p.type === 'transport.http.data' && p.id === 'r1')
  assert.equal(Buffer.concat(data1.map((p) => Buffer.from(p.data_base64, 'base64'))).toString(), 'hello world')

  // cancel
  current = null
  await tr.httpOpen({ id: 'r2', method: 'GET', path: '/v1/slow' })
  await until(() => current && current.handlers)
  tr.httpCancel('r2')
  await wait(10)
  assert.equal(current.cancelled, true)
  assert.equal(events.http.some((p) => p.id === 'r2' && p.type !== 'transport.http.data'), false)

  // timeout surfaces code timeout and cancels the stream
  current = null
  await tr.httpOpen({ id: 'r3', method: 'GET', path: '/v1/hang', timeout_ms: 25 })
  await until(() => current && current.handlers)
  const err3 = await until(() => events.http.find((p) => p.type === 'transport.http.error' && p.id === 'r3'))
  assert.equal(err3.code, 'timeout')
  assert.equal(current.cancelled, true)
})

test('legacy session.json refresh_token and device_secret migrate into the native store', async (t) => {
  FakeWS.instances = []
  const dir = mkdtempSync(join(tmpdir(), 'familiar-legacy-migrate-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const plain = { available: () => false, encrypt: (s) => Buffer.from(s), decrypt: (b) => b.toString() }
  const base = 'http://127.0.0.1:18820'
  const legacy = {
    base, node_id: 'linux-1', access_token: 'old-access', refresh_token: 'legacy-ref', device_secret: 'legacy-secret',
    host_id: 'hhhh2222aaaa2222', saved_at: 1,
  }
  writeSession(join(dir, 'session.json'), legacy, plain)
  const server = createServer((req, res) => {
    const chunks = []
    req.on('data', (c) => chunks.push(c))
    req.on('end', () => {
      const body = JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}')
      res.writeHead(200, { 'content-type': 'application/json' })
      if (req.url === '/v1/auth/refresh') {
        assert.equal(body.refresh_token, 'legacy-ref')
        res.end(JSON.stringify({ access_token: 'new-access', refresh_token: 'new-ref', expires_in: 3600, host_id: 'hhhh2222aaaa2222' }))
      } else {
        res.end('{}')
      }
    })
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  t.after(() => server.close())
  const realBase = `http://127.0.0.1:${server.address().port}`
  writeSession(join(dir, 'session.json'), { ...legacy, base: realBase }, plain)
  const tr = new NativeCoreTransport({
    platform: 'linux', userData: dir, getWebContents: () => null,
    onSession: () => {}, onState: () => {}, onHello: () => {}, onEvent: () => {},
    WebSocket: FakeWS, codec: plain,
  })
  const started = tr.start({ base: realBase, node_id: 'linux-1', access_token: 'old-access', host_id: 'hhhh2222aaaa2222' })
  const ws = await until(() => FakeWS.instances.at(-1))
  ws.open()
  ws.msg({ type: 'hello_ok', core_id: 'core-1', seq: 1, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary' })
  await started
  const migrated = readSession(join(dir, 'session.json'), plain)
  assert.equal('refresh_token' in migrated, false)
  assert.equal('device_secret' in migrated, false)
  const nativeRec = readSession(join(dir, 'native-session.json'), plain)
  assert.equal(nativeRec.refresh_token, 'legacy-ref')
  assert.equal(nativeRec.device_secret, 'legacy-secret')
  const refreshed = await tr.authRefresh()
  assert.equal(refreshed.access_token, 'new-access')
  assert.equal('device_secret' in refreshed, false)
  await tr.stop('user')
})

test('relay HTTP streaming/cancel and relay WebSocket open protocol', async (t) => {
  const frames = []
  const sock = {
    bufferedAmount: 0,
    sendStream: (f) => frames.push(Buffer.from(f)),
  }
  const tunnel = new NoiseTunnel(sock)
  const onFrame = (sid, kind, payload = Buffer.alloc(0)) => {
    const buf = Buffer.alloc(5 + payload.length)
    buf.writeUInt32BE(sid, 0)
    buf[4] = kind
    payload.copy(buf, 5)
    tunnel.onFrame(buf)
  }
  const events = []
  const handle = tunnel.openHttp('GET', '/v1/data', {}, null, {
    head: (st, hs) => events.push(['head', st, hs]),
    data: (b) => events.push(['data', Buffer.from(b).toString()]),
    end: () => events.push(['end']),
    error: (code) => events.push(['error', code]),
  })
  onFrame(1, 4, Buffer.from(JSON.stringify({ status: 200, headers: [['x-test', '1']] })))
  onFrame(1, 5, Buffer.from('hello'))
  onFrame(1, 6)
  assert.deepEqual(events[0], ['head', 200, { 'x-test': '1' }])
  assert.deepEqual(events[1], ['data', 'hello'])
  assert.deepEqual(events[2], ['end'])
  assert.equal(frames.some((f) => f[4] === 1), true, 'REQ sent')

  frames.length = 0
  events.length = 0
  const cancelled = tunnel.openHttp('POST', '/v1/upload', {}, Buffer.alloc(10, 1), {
    error: (code) => events.push(['error', code]),
  })
  cancelled.cancel()
  assert.equal(frames.some((f) => f[4] === 7), true, 'RESET sent on cancel')
  assert.deepEqual(events, [['error', 'cancelled']])

  const wsEvents = []
  const wsHandle = tunnel.openWs('/v1/ws', ['binary'], {
    open: (protocol) => wsEvents.push(['open', protocol]),
    message: (d) => wsEvents.push(['message', String(d)]),
    close: (code) => wsEvents.push(['close', code]),
  })
  onFrame(5, 4, Buffer.from(JSON.stringify({ status: 101, headers: [['sec-websocket-protocol', 'binary']] })))
  assert.deepEqual(wsEvents, [['open', 'binary']])
  wsHandle.close()
  assert.equal(frames.some((f) => f[4] === 3), true, 'WS END sent on close')
  void t
})

test('parseJoinLink decodes both deep-link and web join forms', () => {
  const payload = Buffer.from(JSON.stringify({ v: 1, t: 'ppt_token', r: [{ url: 'http://127.0.0.1:18820/', kind: 'lan' }], k: Buffer.alloc(32, 1).toString('base64url'), h: 'hhhh2222aaaa2222' })).toString('base64url')
  const a = parseJoinLink(`familiar://join#${payload}`)
  const b = parseJoinLink(`https://core.example/#join=${payload}`)
  assert.equal(a.token, 'ppt_token')
  assert.equal(a.roster[0].url, 'http://127.0.0.1:18820')
  assert.equal(b.hostId, 'hhhh2222aaaa2222')
  assert.equal(parseJoinLink('not a link'), null)
})

test('NoiseSocket rejects a mismatched pinned Core public key with PIN_MISMATCH', async () => {
  const wsFrames = []
  const serverStatic = Buffer.alloc(32, 7)
  const responder = new Handshake(false, serverStatic)
  let clientSocket
  let msg1 = null
  class StubWS {
    constructor(url) { this.url = url; this.readyState = 0; this.binaryType = 'arraybuffer' }
    send(data) {
      msg1 = Buffer.from(data)
      // responder reads msg1, replies msg2 with its own static key
      responder.read(msg1)
      const msg2 = responder.write()
      // NoiseSocket expects msg2 back
      this.onmessage?.({ data: msg2.buffer.slice(msg2.byteOffset, msg2.byteOffset + msg2.byteLength) })
    }
    close(code) { this.closed = code; this.readyState = 3 }
  }
  const wrongPin = Buffer.alloc(32, 9)
  let closeCode = null
  clientSocket = new NoiseSocket('ws://127.0.0.1:1/v1/noise', wrongPin, { WebSocket: StubWS, callbacks: { onclose: (e) => { closeCode = e.code } } })
  // Trigger underlying open (NoiseSocket fake path sets ws.onopen in constructor)
  clientSocket['ws'].onopen?.()
  await wait(10)
  assert.equal(closeCode, PIN_MISMATCH)
  assert.ok(wsFrames.length >= 0)
  assert.ok(msg1 && msg1.length >= 32)
})

test('NoiseSocket handshake succeeds with matching pin and sends encrypted hello', async () => {
  const serverStatic = Buffer.alloc(32, 5)
  const responder = new Handshake(false, serverStatic)
  let clientSocket = null
  let received = null
  let sends = 0
  // Compute responder public key from a throwaway handshake message so pin matches serverStatic.
  const pub = (() => {
    const probe = new Handshake(false, serverStatic)
    const hs = new Handshake(true, Buffer.alloc(32, 2))
    const msg1 = hs.write()
    probe.read(msg1)
    const m2 = probe.write()
    hs.read(m2)
    return Buffer.from(hs.rs)
  })()
  let opened = false
  class StubWS2 {
    constructor() { this.readyState = 0; this.binaryType = 'arraybuffer' }
    send(data) {
      const buf = Buffer.from(data)
      sends++
      if (sends === 1) {
        // first send is msg1
        responder.read(buf)
        const msg2 = responder.write()
        this.onmessage?.({ data: msg2.buffer.slice(msg2.byteOffset, msg2.byteOffset + msg2.byteLength) })
        return
      }
      // second send is msg3 (carries the encrypted hello payload)
      received = Buffer.from(responder.read(buf)).toString('utf8')
    }
    close(code) { this.closed = code; this.readyState = 3 }
  }
  clientSocket = new NoiseSocket('ws://127.0.0.1:1/v1/noise', pub, {
    WebSocket: StubWS2,
    callbacks: { onopen: () => { opened = true }, onmessage: () => {} },
  })
  clientSocket['ws'].onopen?.()
  await wait(10)
  assert.equal(opened, true)
  clientSocket.send(JSON.stringify({ type: 'hello', ok: 1 }))
  assert.match(received, /"type":"hello"/)
})
