// 干什么：Wave 5 T1 统一原生传输桥契约（proto/shell_transport.json v1）的单元/契约回归：
//   - 契约 JSON / schema 与 Web 常量一致；结构化错误码、登出 ack 严格校验；
//   - bridge 平台判定 / 能力协商 / 新消息登记 / 未知与旧壳降级；
//   - NativeTransport 覆盖 start/stop、RPC、事件/状态/hello 推送去重、HTTP 直回与流式分块、
//     ticketSrc（不带 bearer token）、bulk/delete upload、WS 通道、auth.*；
//   - CoreClient 原生模式：不建 WebSocket / fetch、状态映射、请求走 native、HTTP 走 native、
//     file.open 用带票 URL、登出同步清 bootCache 且保留 participant。
// 怎么跑（web/ 下）：bash test/run_all.sh wave5NativeBridge
// 需要：web/node_modules；不连 Core，全部用假的 native 桥。
import './env-stub'
import './dom-stub'
import { test, beforeEach, afterEach } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import {
  NATIVE_MESSAGES, clearWebSessionStorageForLogout, getTicketSource, isAndroidShell, isElectronShell, isIosShell,
  isLinuxShell, isMacShell, isNative, isNativeTransportShell, isShellFirstOpen, isWindowsShell, nativeCall, nativePost,
  onNativeSession, shellAccepts, shellCan, signOutLocal, SignOutLocalError, saveOwnerSession, clearOwnerSession, loadSession,
} from '../src/lib/bridge'
import { clearDeviceSecret, loadDeviceSecret, saveDeviceSecret } from '../src/lib/deviceSecret'
import { bootCachePresent, bootClear, bootGet, bootSet } from '../src/lib/bootCache'
import {
  BOOT_CACHE_KEY, EVENT_REPLAY_MIN_BUFFER, PAGE_TO_NATIVE_MESSAGES, PARTICIPANT_STORAGE_KEY,
  REQUIRED_TRANSPORT_ERROR_CODES, RETRY_LATER_ERROR_CODES, SESSION_CLEAR_MESSAGE,
  SHELL_TRANSPORT_PROTOCOL, TRANSPORT_ERROR_CODES, extractAuthSession, isBridgeErrorReply,
  isTransportDescriptor, normalizeNativeSession, normalizeStatePayload, toTransportError,
  validSessionClearAck, validateTransportErrorCodes,
} from '../src/lib/transport/contract'
import { NativeTransport, createTransport, detectTransportMode } from '../src/lib/transport'
import { TransportError } from '../src/lib/transport/types'
import { CoreClient, autoLogin, cloudReturnLeft, deviceLogin, platform, deviceFamily, remotePrimary } from '../src/lib/client'
import { browserDownload, dragOut, fetchFile } from '../src/lib/fileFetch'
import { openTunnelWs } from '../src/lib/tunnel'
import { freshEvent } from '../src/lib/notifyPrefs'

const g = globalThis as any
const sleep = (ms = 5) => new Promise((r) => setTimeout(r, ms))
async function until(f: () => boolean, ms = 500) {
  const t0 = Date.now()
  while (!f()) {
    if (Date.now() - t0 > ms) return false
    await sleep(5)
  }
  return true
}

const FULL_CLEAR = {
  ok: true,
  cleared: { transport: true, session: true, device_secret: true, tunnel: true, boot_cache: true },
  generation: 7,
} as const

interface FakeNative {
  posted: any[]
  handler: (m: any) => unknown
  install: (opts?: { descriptor?: boolean; platform?: string; capabilities?: string[]; session?: any }) => void
}

function fakeNative(handler: (m: any) => unknown = () => ({ ok: true })): FakeNative {
  const posted: any[] = []
  const f: FakeNative = {
    posted, handler,
    install(opts = {}) {
      g.webkit = {
        messageHandlers: {
          pam: {
            postMessage: (m: any) => { posted.push(m); return Promise.resolve(f.handler(m)) },
          },
        },
      }
      if (opts.descriptor === false) {
        g.__PAM_NATIVE__ = { platform: opts.platform ?? 'windows', node_id: 'node-1', session: opts.session ?? null, capabilities: opts.capabilities ?? [] }
      } else {
        g.__PAM_NATIVE__ = {
          platform: opts.platform ?? 'android', node_id: 'node-1', session: opts.session ?? null,
          capabilities: opts.capabilities ?? ['native_transport', 'files'],
          transport: { protocol: 1, mode: 'native', auth: ['login', 'device', 'refresh', 'join'], relay_tunnel: true, ws_tunnel: true },
        }
      }
    },
  }
  return f
}

const androidSession = () => ({
  transport_protocol: 1 as const, base: 'https://core.example', node_id: 'node-1', access_token: 'pat_a',
  owner_id: 'owner-1', roster: [{ core_id: 'c1', url: 'https://core.example', priority: 0 }], saved_at: 1,
})

let fake: FakeNative
let wsOpened = 0
let fetchCalls = 0
const realFetch = g.fetch
const realWS = g.WebSocket

beforeEach(() => {
  wsOpened = 0; fetchCalls = 0
  g.WebSocket = class { constructor() { wsOpened++; throw new Error('native mode must not construct WebSocket') } }
  g.fetch = (...args: unknown[]) => { fetchCalls++; return Promise.reject(new Error('native mode must not call fetch: ' + String(args[0]))) }
  fake = fakeNative()
})

afterEach(() => {
  g.WebSocket = realWS
  g.fetch = realFetch
  delete g.webkit
  delete g.__PAM_NATIVE__
  bootClear()
})

test('契约 JSON / schema 与 Web 常量一致，覆盖全部新消息与错误码', () => {
  const doc = JSON.parse(readFileSync(resolve('../proto/shell_transport.json'), 'utf8'))
  const schema = JSON.parse(readFileSync(resolve('../proto/shell_transport.schema.json'), 'utf8'))
  assert.equal(doc.name, 'pam.shell_transport')
  assert.equal(doc.protocol, SHELL_TRANSPORT_PROTOCOL)
  assert.equal(schema.properties.name.const, 'pam.shell_transport')
  assert.equal(schema.properties.protocol.const, SHELL_TRANSPORT_PROTOCOL)
  assert.equal(doc.events.replay_min_buffer, EVENT_REPLAY_MIN_BUFFER)
  assert.equal(doc.logout.message.type, SESSION_CLEAR_MESSAGE.type)
  assert.equal(doc.logout.message.scope, SESSION_CLEAR_MESSAGE.scope)
  assert.equal(doc.logout.message.clear_boot_cache, true)
  assert.equal(doc.logout.web_storage.boot_cache_key, BOOT_CACHE_KEY)
  assert.ok(doc.logout.web_storage.preserve_keys.includes(PARTICIPANT_STORAGE_KEY))
  assert.deepEqual(doc.payloads.NativeSession.forbidden, ['refresh_token'])
  assert.ok(doc.zero_divergence.web_never_constructs_ws_noise_tunnel_serviceworker_in_native_mode)
  for (const m of doc.messages.page_to_native) assert.ok(m.type in NATIVE_MESSAGES, `NATIVE_MESSAGES 缺少契约消息 ${m.type}`)
  for (const m of PAGE_TO_NATIVE_MESSAGES) assert.ok(m in NATIVE_MESSAGES, `缺 ${m}`)
  for (const c of REQUIRED_TRANSPORT_ERROR_CODES) assert.ok(doc.error_codes.required.includes(c), c)
  for (const c of TRANSPORT_ERROR_CODES) assert.ok(doc.error_codes.transport.includes(c), c)
  for (const c of RETRY_LATER_ERROR_CODES) assert.ok(TRANSPORT_ERROR_CODES.includes(c as any), c)
  assert.equal(validateTransportErrorCodes(doc.error_codes.transport).ok, true)
  assert.equal(validateTransportErrorCodes(['timeout']).ok, false)
  assert.equal(isTransportDescriptor(doc.transport), true)
  assert.equal(isTransportDescriptor({ protocol: 2, mode: 'native' }), false)
})

test('结构化错误：toTransportError / normalize* / session.clear 严格 ack', () => {
  assert.equal(isBridgeErrorReply({ ok: false, error: { code: 'timeout' } }), true)
  assert.equal(isBridgeErrorReply({ ok: false, error: {} }), false)
  const e = toTransportError({ ok: false, error: { code: 'timeout', raw: 'r', data: { a: 1 } } })
  assert.ok(e instanceof TransportError)
  assert.equal(e.code, 'timeout'); assert.equal(e.raw, 'r'); assert.deepEqual(e.data, { a: 1 }); assert.equal(e.retryLater, true)
  assert.equal(toTransportError({ ok: false, error: { code: 'clear_failed' } }).retryLater, false)

  const norm = normalizeNativeSession({ ...androidSession(), refresh_token: 'secret', device_secret: 'pds' })
  assert.ok(norm)
  assert.equal('refresh_token' in (norm as any), false)
  assert.equal('device_secret' in (norm as any), false)
  assert.equal(norm.base, 'https://core.example')
  assert.equal(normalizeNativeSession({ base: 'x' }), null)

  const st = normalizeStatePayload({ state: 'connected', coreId: 'c1', via: 'https://core.example', via_relay: false, uses_relay_http: false, http_base: 'https://core.example', seq: 3 })
  assert.equal(st?.state, 'connected'); assert.equal(st?.seq, 3)
  assert.equal(normalizeStatePayload({ state: 'bogus', seq: 1 }), null)

  assert.equal(validSessionClearAck(FULL_CLEAR), true)
  assert.equal(validSessionClearAck({ ...FULL_CLEAR, ok: false }), false)
  assert.equal(validSessionClearAck({ ok: true }), false, '旧壳 {ok:true} 不算完成清理')
  assert.equal(validSessionClearAck(true), false, '旧壳 true 不算完成清理')
  assert.equal(validSessionClearAck({ ...FULL_CLEAR, cleared: { ...FULL_CLEAR.cleared, transport: false } }), false)
  assert.equal(validSessionClearAck({ ...FULL_CLEAR, cleared: { ...FULL_CLEAR.cleared, session: false } }), false)
  assert.equal(validSessionClearAck({ ...FULL_CLEAR, cleared: { ...FULL_CLEAR.cleared, device_secret: false } }), false)
  assert.equal(validSessionClearAck({ ...FULL_CLEAR, cleared: { ...FULL_CLEAR.cleared, tunnel: false } }), false)
  assert.equal(validSessionClearAck({ ...FULL_CLEAR, generation: undefined }), false)
  assert.equal(validSessionClearAck({ ...FULL_CLEAR, cleared: { ...FULL_CLEAR.cleared, boot_cache: 'yes' } }), false)

  assert.equal(extractAuthSession({ ok: true, session: androidSession() })?.access_token, 'pat_a')
  assert.equal(extractAuthSession({ ok: false, error: { code: 'unauthorized' } }), null)
  assert.equal(extractAuthSession({ ...androidSession(), ok: true })?.access_token, 'pat_a')
})

test('能力协商与平台判定：Android / Mac / Windows / Linux + 旧壳降级', async () => {
  fake.install({ platform: 'android' })
  assert.equal(isNative(), true)
  assert.equal(isNativeTransportShell(), true)
  assert.equal(isAndroidShell(), true)
  assert.equal(isMacShell(), false, 'Android 不能再被当成 Mac 壳')
  assert.equal(isIosShell(), false)
  assert.equal(isElectronShell(), false)
  assert.equal(platform(), 'android')
  assert.equal(deviceFamily(), 'phone')
  assert.equal(shellCan('native_transport'), true)
  assert.equal(shellAccepts('transport.rpc'), true)
  assert.equal(shellAccepts('node.projects.get'), false, '未声明 node_projects 不发')
  assert.equal(shellAccepts('permissions.blocked_apps.add'), false, '未声明 permissions 不发')
  const before = fake.posted.length
  assert.equal(await nativeCall({ type: 'node.projects.get' }), null)
  assert.equal(fake.posted.length, before, '缺少能力时不发消息')
  fake.install({ platform: 'windows' })
  assert.equal(isWindowsShell(), true); assert.equal(isLinuxShell(), false); assert.equal(isMacShell(), false)
  assert.equal(platform(), 'windows'); assert.equal(isElectronShell(), true); assert.equal(deviceFamily(), 'computer')
  fake.install({ platform: 'linux' })
  assert.equal(isLinuxShell(), true); assert.equal(isWindowsShell(), false); assert.equal(platform(), 'linux')
  fake.install({ platform: 'macos' })
  assert.equal(isMacShell(), true); assert.equal(platform(), 'macos')
  // Legacy shells without transport descriptor keep legacy 'web' behavior and skip transport.* messages.
  fake.install({ platform: 'windows', descriptor: false })
  assert.equal(isNativeTransportShell(), false)
  assert.equal(platform(), 'web')
  assert.equal(detectTransportMode(), 'web')
  assert.equal(shellAccepts('transport.rpc'), false)
  const before2 = fake.posted.length
  assert.equal(await nativeCall({ type: 'transport.rpc', id: 'x', method: 'core.status', params: {} }), null)
  assert.equal(fake.posted.length, before2)
  nativePost({ type: 'transport.start', session: androidSession() } as any)
  assert.equal(fake.posted.length, before2, '未知/旧壳不发送新契约消息')
  fake.install({ platform: 'linux', descriptor: false, capabilities: ['local_core'] })
  assert.equal(platform(), 'web')
  // Legacy Mac shell (no transport descriptor): only MAC_BUILTIN capabilities are accepted; new v1 messages must not be sent.
  fake.install({ platform: 'macos', descriptor: false })
  assert.equal(isMacShell(), true)
  assert.equal(isNativeTransportShell(), false)
  assert.equal(shellAccepts('file.open'), true, 'Mac 自带 files 能力')
  assert.equal(shellAccepts('permissions.blocked_apps.add'), true, 'Mac 自带 permissions 能力')
  assert.equal(shellAccepts('transport.rpc'), false)
  assert.equal(shellAccepts('node.projects.get'), false)
  assert.equal(shellAccepts('ownmachine.ssh.start'), false)
  assert.equal(shellAccepts('ownmachine.open'), false)
  // Deprecated ownmachine.open stays accepted on Mac when the shell declares own_machine_ssh.
  fake.install({ platform: 'macos', capabilities: ['native_transport', 'files', 'own_machine_ssh'] })
  assert.equal(shellAccepts('ownmachine.open'), true)
  // Android first-open completes via firstopen.done like Electron/Mac.
  fake.install({ platform: 'android' })
  g.__PAM_NATIVE__.firstOpen = true
  assert.equal(isShellFirstOpen(), true)
  g.__PAM_NATIVE__.firstOpen = false
  assert.equal(isShellFirstOpen(), false)
})

test('NativeTransport：start 不带 refresh_token、RPC/错误/超时/取消、推送去重与状态映射', async () => {
  fake.install({ platform: 'android' })
  const t = createTransport({ mode: 'native', session: androidSession() }) as NativeTransport
  assert.ok(t instanceof NativeTransport)
  assert.equal(t.mode, 'native')
  const webT = createTransport({ mode: 'web', session: androidSession() })
  assert.equal(webT.mode, 'web')
  // 只验证工厂返回类型；立刻停掉，避免它的 CoreClient 在后面的测试里响应原生推送开浏览器 WebSocket。
  webT.stop()
  assert.equal(fake.posted.length, 0)
  t.start(androidSession(), { role: 'reader', lastSeq: 4 })
  const startMsg = fake.posted.find((m) => m.type === 'transport.start')
  assert.ok(startMsg)
  assert.equal(startMsg.session.access_token, 'pat_a')
  assert.equal('refresh_token' in startMsg.session, false, 'refresh_token 永不过 Web')
  assert.equal(startMsg.last_seq, 4); assert.equal(startMsg.role, 'reader')
  assert.equal(wsOpened, 0); assert.equal(fetchCalls, 0)

  // RPC ok + error + timeout (timeout sends cancel)
  const h = (m: any) => {
    if (m.type === 'transport.rpc' && m.method === 'core.status') return { ok: true, result: { role: 'primary' } }
    if (m.type === 'transport.rpc' && m.method === 'devices.remove') return { ok: false, error: { code: 'too_many', message: 'slow down', data: { wait: 3 } } }
    if (m.type === 'transport.rpc' && m.method === 'hang') return new Promise(() => {})
    return { ok: true }
  }
  fake.handler = h
  fake.posted.length = 0
  assert.deepEqual(await t.request('core.status'), { role: 'primary' })
  assert.equal(fake.posted.find((m) => m.type === 'transport.rpc')?.params && true, true)
  await assert.rejects(() => t.request('devices.remove', { id: 'n1' }), (e: any) => e instanceof TransportError && e.code === 'too_many' && e.data?.wait === 3)
  await assert.rejects(() => t.request('hang', {}, 20), (e: any) => e instanceof TransportError && e.code === 'timeout' && e.retryLater === true)
  await sleep(5)
  assert.ok(fake.posted.some((m) => m.type === 'transport.cancel'), '超时后通知原生取消')

  // State / hello / event pushes with seq dedup + session push strips refresh_token
  const states: any[] = []; const events: any[] = []; const sessions: any[] = []
  t.onState((s) => states.push(s)); t.onEvent((e) => events.push(e)); t.onSession((s) => sessions.push(s))
  g.pamNative.onTransportHello({ coreId: 'c1', seq: 5, last_seq: 0, naming_asked: true })
  assert.equal(t.status().state.state, 'connected')
  assert.equal(t.status().state.coreId, 'c1')
  assert.equal(t.status().state.namingAsked, true)
  g.pamNative.onTransportState({ state: 'local', coreId: 'c1', via: 'http://127.0.0.1:18820', via_relay: false, uses_relay_http: false, http_base: 'http://127.0.0.1:18820', role: 'local', seq: 6 })
  assert.equal(t.httpBase(), 'http://127.0.0.1:18820')
  assert.equal(t.viaRelay(), false)
  g.pamNative.onTransportState({ state: 'connected', coreId: 'c1', via: 'https://relay.example/h/abcdefghijklmnop', via_relay: true, uses_relay_http: true, http_base: 'https://relay.example/h/abcdefghijklmnop', seq: 7 })
  assert.equal(t.viaRelay(), true); assert.equal(t.usesRelayHttp(), true)
  g.pamNative.onTransportEvent({ event: 'chat.updated', payload: { n: 1 }, seq: 11, ts_ms: 100 })
  g.pamNative.onTransportEvent({ event: 'chat.updated', payload: { n: 1 }, seq: 11, ts_ms: 100 })
  g.pamNative.onTransportEvent({ event: 'chat.updated', payload: { n: 2 }, seq: 12, ts_ms: 101 })
  assert.deepEqual(events.filter((e) => e.event === 'chat.updated').map((e) => e.seq), [11, 12], '按 seq 去重')
  g.pamNative.onTransportSession({ ...androidSession(), access_token: 'pat_new', refresh_token: 'prt_secret' })
  assert.equal(t.status().session?.access_token, 'pat_new')
  assert.equal('refresh_token' in (sessions.at(-1) as any), false)

  // stop / dispose
  t.stop('logout')
  assert.equal(fake.posted.at(-1)?.type, 'transport.stop')
  assert.equal(fake.posted.at(-1)?.reason, 'logout')
  assert.equal(t.status().state.state, 'idle')
  t.dispose()
})

test('NativeTransport：HTTP 直回/流式分块/ack/清理鉴权头/取消、ticketSrc、bulk、deleteUpload', async () => {
  fake.install({ platform: 'windows' })
  const t = new NativeTransport(androidSession())
  t.start(androidSession())
  fake.handler = (m: any) => {
    if (m.type === 'transport.http.open' && m.path === '/v1/files/direct') {
      return { ok: true, status: 200, headers: { 'content-type': 'application/json' }, body_base64: btoa('{"ok":true}') }
    }
    if (m.type === 'transport.http.open' && m.path === '/v1/files/stream') {
      const id = m.id
      setTimeout(() => {
        g.pamNative.onTransportHttp({ type: 'transport.http.data', id, seq: 0, data_base64: btoa('hel') })
        g.pamNative.onTransportHttp({ type: 'transport.http.data', id, seq: 1, data_base64: btoa('lo') })
        g.pamNative.onTransportHttp({ type: 'transport.http.end', id, bytes: 5, status: 200, headers: { 'content-type': 'text/plain' } })
      }, 1)
      return { ok: true }
    }
    if (m.type === 'transport.http.open' && m.path === '/v1/uploads/up_1') return { ok: true, status: 404, headers: {}, body_base64: '' }
    if (m.type === 'transport.rpc' && m.method === 'auth.url_ticket') return { ok: true, result: { ticket: 'tkt_1', expires_in: 60 } }
    return { ok: true }
  }
  fake.posted.length = 0
  const direct = await t.http('/v1/files/direct', {
    method: 'POST', headers: { authorization: 'Bearer leak', 'x-pam-local': '1', 'content-type': 'application/json' },
    body: '{"a":1}', auth: 'session',
  })
  assert.equal(direct.status, 200)
  assert.deepEqual(await direct.json(), { ok: true })
  const open = fake.posted.find((m) => m.type === 'transport.http.open' && m.path === '/v1/files/direct')
  assert.equal(open.auth, 'session')
  assert.equal(open.headers.authorization, undefined, '授权头由原生内存加，不从 Web 传')
  assert.equal(open.headers['x-pam-local'], undefined)
  assert.equal(open.headers['content-type'], 'application/json')
  assert.equal(open.body_mode, 'chunks'); assert.equal(open.total_bytes, 7)
  const chunks = fake.posted.filter((m) => m.type === 'transport.http.chunk')
  assert.equal(chunks.length, 1)
  assert.equal(atob(chunks[0].data_base64), '{"a":1}')
  assert.ok(fake.posted.some((m) => m.type === 'transport.http.end' && m.id === open.id))

  fake.posted.length = 0
  const got: string[] = []; const progress: number[] = []
  const stream = await t.httpStream('/v1/files/stream', { method: 'GET' }, (b) => got.push(new TextDecoder().decode(b)), (n) => progress.push(n))
  assert.equal(stream.status, 200)
  assert.equal(await stream.text(), 'hello')
  assert.equal(got.join(''), 'hello')
  assert.deepEqual(progress, [3, 5])
  const streamId = fake.posted.find((m) => m.type === 'transport.http.open' && m.path === '/v1/files/stream').id
  assert.ok(fake.posted.some((m) => m.type === 'transport.http.ack' && m.id === streamId), '消费后回 ack')
  await sleep(5)
  assert.equal(wsOpened, 0); assert.equal(fetchCalls, 0)

  // ticketSrc: ticketed URL with no bearer token; caches and dropTicket refreshes
  const path = '/v1/files/demo?inline=1'
  const u1 = await t.ticketSrc(path)
  assert.equal(u1, 'https://core.example/v1/files/demo?inline=1&ticket=tkt_1')
  assert.equal(/[?#&]access_token=/.test(u1), false)
  assert.equal(await t.ticketSrc(path), u1)
  t.dropTicket(path)
  await t.ticketSrc(path)
  assert.equal(fake.posted.filter((m) => m.type === 'transport.rpc' && m.method === 'auth.url_ticket').length, 2)
  // Ticket failure falls back to a tokenless URL (native adds auth header)
  fake.handler = () => ({ ok: false, error: { code: 'unknown_method' } })
  const u2 = await t.ticketSrc('/v1/files/x')
  assert.equal(u2, 'https://core.example/v1/files/x')
  assert.equal(/[?#&]access_token=/.test(u2), false)

  // bulkRoute tokenless & deleteUpload via native HTTP (404 treated as already gone)
  assert.deepEqual(t.bulkRoute('/v1/upload', 99), { url: 'https://core.example/v1/upload', direct: false })
  fake.handler = (m: any) => m.type === 'transport.http.open' && m.method === 'DELETE' ? { ok: true, status: 404, headers: {}, body_base64: '' } : { ok: true }
  assert.equal(await t.deleteUpload('up_1'), true)
  assert.ok(fake.posted.some((m) => m.type === 'transport.http.open' && m.method === 'DELETE' && m.path === '/v1/uploads/up_1'))
  t.dispose()
})

test('NativeTransport：WS 通道与 transport.auth.* 消息契约', async () => {
  fake.install({ platform: 'android' })
  const t = new NativeTransport(androidSession())
  t.start(androidSession())
  fake.handler = (m: any) => {
    if (m.type === 'transport.rpc' && m.method === 'core.status') return { ok: true, result: { role: 'primary' } }
    if (m.type === 'transport.ws.open') {
      const id = m.id
      setTimeout(() => {
        g.pamNative.onTransportWs({ type: 'transport.ws.open', id, protocol: 'pam' })
        g.pamNative.onTransportWs({ type: 'transport.ws.message', id, data_base64: btoa('hi'), text: true })
      }, 1)
      return { ok: true }
    }
    if (m.type === 'transport.auth.login') return { ok: true, session: { ...androidSession(), access_token: 'pat_login' } }
    if (m.type === 'transport.auth.device') return { ok: true, session: { ...androidSession(), access_token: 'pat_dev' } }
    if (m.type === 'transport.auth.refresh') return { ok: true, session: { ...androidSession(), access_token: 'pat_ref' } }
    if (m.type === 'transport.auth.join') return { ok: false, error: { code: 'unauthorized' } }
    return { ok: true }
  }
  const ws = await t.openWs('/v1/ws', ['pam'])
  const msgs: any[] = []; const closes: any[] = []
  ws.onMessage((d) => msgs.push(d))
  ws.onClose((c, r) => closes.push([c, r]))
  await sleep(10)
  assert.deepEqual(msgs, ['hi'])
  ws.send('yo')
  ws.send(new Uint8Array([1, 2, 3]))
  await sleep(5)
  const sends = fake.posted.filter((m) => m.type === 'transport.ws.send')
  assert.equal(sends.length, 2)
  assert.equal(sends[0].text, true)
  assert.equal(atob(sends[0].data_base64), 'yo')
  assert.equal(sends[1].text, false)
  assert.deepEqual([...atob(sends[1].data_base64)].map((c) => c.charCodeAt(0)), [1, 2, 3])
  ws.close(1000, 'bye')
  assert.equal(fake.posted.at(-1)?.type, 'transport.ws.close')
  assert.equal(closes.length, 1)

  assert.equal((await t.authLogin({ base: 'https://core.example', node_id: 'n', display_name: 'd', device_family: 'phone', bound: 'h' })).access_token, 'pat_login')
  assert.equal((await t.authDevice({ secret: 'pds_1', base: 'https://core.example', node_id: 'n' })).access_token, 'pat_dev')
  assert.equal((await t.authRefresh()).access_token, 'pat_ref')
  await assert.rejects(() => t.authJoin({ link: 'https://core.example/#join=x' }), (e: any) => e instanceof TransportError && e.code === 'unauthorized')
  const loginMsg = fake.posted.find((m) => m.type === 'transport.auth.login')
  assert.deepEqual({ base: loginMsg.base, device_family: loginMsg.device_family, bound: loginMsg.bound }, { base: 'https://core.example', device_family: 'phone', bound: 'h' })
  const joinMsg = fake.posted.find((m) => m.type === 'transport.auth.join')
  assert.equal(joinMsg.link, 'https://core.example/#join=x')
  assert.equal(wsOpened, 0); assert.equal(fetchCalls, 0)
  t.dispose()
})

test('CoreClient 原生模式：请求/HTTP 走 native、状态映射、无 WebSocket/fetch', async () => {
  fake.install({ platform: 'android' })
  fake.handler = (m: any) => {
    if (m.type === 'transport.rpc' && m.method === 'core.status') return { ok: true, result: { role: 'primary' } }
    if (m.type === 'transport.rpc' && m.method === 'devices.remove') return { ok: false, error: { code: 'fence_denied', message: 'no' } }
    if (m.type === 'transport.http.open' && m.path === '/v1/first_screen') return { ok: true, status: 200, headers: { 'content-type': 'application/json' }, body_base64: btoa('{"items":[]}') }
    return { ok: true }
  }
  const c = new CoreClient(androidSession() as any)
  const events: any[] = []
  c.on((e) => events.push(e))
  c.start()
  assert.equal(fake.posted[0].type, 'transport.start')
  const hello = { coreId: 'core-1', seq: 0, last_seq: 0, naming_asked: true, role: 'primary' }
  g.pamNative.onTransportHello(hello)
  assert.equal(c.info.state, 'connected')
  assert.equal(c.info.coreId, 'core-1')
  assert.equal(c.info.namingAsked, true)
  assert.ok(events.some((e) => e.event === '_connected'))
  assert.deepEqual(await c.request('core.status'), { role: 'primary' })
  await assert.rejects(() => c.request('devices.remove'), (e: any) => e.code === 'fence_denied')
  const r = await c.httpFetchAuth('/v1/first_screen', { headers: { authorization: 'Bearer stale' } })
  assert.equal(r.status, 200)
  assert.deepEqual(await r.json(), { items: [] })
  assert.equal(c.httpUrl('/v1/files/x').includes('access_token'), false, '原生模式 httpUrl 不带 bearer token')
  assert.deepEqual(c.httpAuthHeaders({ authorization: 'Bearer stale', 'x-test': '1' }), { 'x-test': '1' })
  assert.equal(wsOpened, 0); assert.equal(fetchCalls, 0)
  c.stop()
  assert.ok(fake.posted.some((m) => m.type === 'transport.stop'))
})

test('file.open 使用短期票据地址，不向原生传带 bearer token 的 URL', async () => {
  fake.install({ platform: 'android' })
  fake.handler = (m: any) => {
    if (m.type === 'transport.rpc' && m.method === 'auth.url_ticket') return { ok: true, result: { ticket: 'tkt_file', expires_in: 60 } }
    if (m.type === 'file.open') return { ok: true }
    return { ok: true }
  }
  const c = new CoreClient(androidSession() as any)
  c.start()
  const res = await fetchFile(c.httpUrl.bind(c), 'k-ticket', '/v1/files/f1?inline=1', 'a.txt', 'open', null, () => c.httpAuthHeaders())
  assert.deepEqual(res, { ok: true })
  const open = fake.posted.find((m) => m.type === 'file.open')
  assert.ok(open)
  assert.equal(open.url, 'https://core.example/v1/files/f1?inline=1&ticket=tkt_file')
  assert.equal(/[?#&]access_token=/.test(open.url), false, 'URL 不泄漏 bearer token')
  assert.equal(JSON.stringify(open).includes('pat_a'), false, 'file.open 报文不含 bearer token')
  c.stop()
  // Without an active CoreClient ticket source, legacy behavior (httpUrl + headers) is preserved.
  await fetchFile(() => 'http://legacy.core/v1/files/f2', 'k-legacy', '/v1/files/f2', 'b.txt', 'open', null, () => ({ authorization: 'Bearer tok' }))
  const legacy = fake.posted.filter((m) => m.type === 'file.open').at(-1)
  assert.equal(legacy.url, 'http://legacy.core/v1/files/f2')
  assert.equal(legacy.headers.authorization, 'Bearer tok')
})

test('登出：bootClear 同步清空、session.clear 严格 ack、participant 保留、失败只重试本机清理', async () => {
  fake.install({ platform: 'android' })
  fake.handler = (m: any) => m.type === 'session.clear' ? FULL_CLEAR : { ok: true }
  localStorage.setItem('pam.main_session', 'main')
  sessionStorage.setItem(PARTICIPANT_STORAGE_KEY, '{"participantId":"p1"}')
  sessionStorage.setItem('pam.draft.new', 'draft')
  bootSet('o1', 'main', [{ message_id: 'm1', role: 'assistant', text: 'x', presentations: [], created_at: 1 } as any])
  assert.equal(bootCachePresent(), true)
  assert.deepEqual(clearWebSessionStorageForLogout(), { bootCacheCleared: true })
  assert.equal(bootCachePresent(), false)
  assert.equal(localStorage.getItem('pam.main_session'), null)
  assert.equal(sessionStorage.getItem(PARTICIPANT_STORAGE_KEY), '{"participantId":"p1"}')
  assert.equal(sessionStorage.getItem('pam.draft.new'), null)

  bootSet('o1', 'main', [{ message_id: 'm2', role: 'assistant', text: 'y', presentations: [], created_at: 1 } as any])
  sessionStorage.setItem('pam.draft.new', 'draft2')
  fake.handler = (m: any) => {
    if (m.type === 'session.clear') {
      // 等待原生 ack 期间有迟到的缓存写回，signOutLocal 必须在确认后再清一次
      bootSet('o1', 'main', [{ message_id: 'late', role: 'assistant', text: 'z', presentations: [], created_at: 1 } as any])
      return FULL_CLEAR
    }
    return { ok: true }
  }
  await signOutLocal({ timeoutMs: 50 })
  const clear = fake.posted.filter((m) => m.type === 'session.clear').at(-1)
  assert.deepEqual(clear, { type: 'session.clear', scope: 'local', clear_boot_cache: true })
  assert.equal(bootCachePresent(), false, 'ack 后再次同步清掉迟到写回')
  assert.equal(sessionStorage.getItem(PARTICIPANT_STORAGE_KEY), '{"participantId":"p1"}')
  assert.equal(sessionStorage.getItem('pam.draft.new'), null)

  // Strict failures: legacy ack / partial cleared / timeout / rejection all reject and return structured failure.
  for (const reply of [{ ok: true }, true, { ...FULL_CLEAR, cleared: { ...FULL_CLEAR.cleared, tunnel: false } }]) {
    fake.handler = () => reply
    await assert.rejects(() => signOutLocal({ timeoutMs: 50 }), SignOutLocalError)
    const r = await clearOwnerSession({ timeoutMs: 50 })
    assert.equal(r.ok, false)
    if (!r.ok) assert.equal(r.error, 'clear_failed')
  }
  fake.handler = () => { throw new Error('native rejected') }
  await assert.rejects(() => signOutLocal({ timeoutMs: 50 }), SignOutLocalError)
  fake.handler = () => new Promise(() => {})
  await assert.rejects(() => signOutLocal({ timeoutMs: 20 }), SignOutLocalError)

  // saveOwnerSession returns structured ok + generation
  fake.handler = (m: any) => m.type === 'session.save' ? { ok: true, generation: 9 } : { ok: true }
  assert.deepEqual(await saveOwnerSession(androidSession() as any), { ok: true, generation: 9 })
  fake.handler = () => ({ ok: false, error: { code: 'session_save_failed' } })
  assert.deepEqual(await saveOwnerSession(androidSession() as any), { ok: false })
})

test('未知/旧壳与浏览器降级：createTransport 回落到 WebTransport，bridge 仍可工作', async () => {
  // Browser (no native handler)
  const web = createTransport({ session: androidSession() as any })
  assert.equal(web.mode, 'web')
  assert.equal(detectTransportMode(), 'web')
  assert.equal(isNative(), false)
  assert.equal(platform(), 'web')
  // Legacy Windows shell without transport descriptor is not native transport
  fake.install({ platform: 'windows', descriptor: false })
  assert.equal(detectTransportMode(), 'web')
  assert.equal(platform(), 'web')
  assert.equal(createTransport({ session: androidSession() as any }).mode, 'web')
  // Capability probing: shell without files omits file.open
  fake.install({ platform: 'android', capabilities: ['native_transport'] })
  assert.equal(shellCan('files'), false)
  fake.posted.length = 0
  assert.equal(await nativeCall({ type: 'file.open', mode: 'save', url: '/v1/files/x', name: 'x', key: 'k' }), null)
  assert.equal(fake.posted.length, 0)
  fake.install({ platform: 'android', capabilities: ['native_transport', 'node_projects', 'permissions'] })
  assert.equal(shellCan('node_projects'), true)
  assert.equal(shellAccepts('node.projects.get'), true)
  assert.equal(shellAccepts('permissions.blocked_apps.add'), true)
  assert.equal(shellAccepts('permissions.blocked.add'), true)
  assert.ok('ownmachine.ssh.status' in NATIVE_MESSAGES)
})

test('mac-solo 首连和重放：两种推送顺序都不把回环 primary 变成临时接替', async () => {
  const base = 'http://127.0.0.1:18840'
  fake.install({ platform: 'macos' })
  fake.handler = m => m.method === 'core.status' ? { ok: true, result: { role: 'primary' } } : { ok: true }
  const c = new CoreClient({ ...androidSession(), base } as any)
  const states: string[] = []
  c.onState(info => states.push(info.state))
  c.start()
  try {
    const oldSnapshot = { state: 'local', role: 'local', coreId: 'mac-solo', http_base: base }
    const hello = { core_id: 'mac-solo', role: 'primary', seq: 1 }
    g.pamNative.onTransportHello(hello)
    g.pamNative.onTransportState(oldSnapshot)
    assert.equal(c.info.role, 'primary')
    g.pamNative.onTransportState({ state: 'reconnecting' })
    g.pamNative.onTransportState(oldSnapshot)
    g.pamNative.onTransportHello(hello)
    await new Promise<void>(resolve => setImmediate(resolve))
    assert.equal(c.info.state, 'connected')
    assert.equal(c.info.role, 'primary')
    assert.equal(states.includes('local'), false)
    assert.equal(c.info.backOnCloudAt, 0)
    assert.equal(remotePrimary(c.info.role, c.httpBase()), false)
  } finally { c.destroy() }
})

test('回云时间只来自真实 local 到远端 primary，重连保留来源，回环和 hybrid 不触发', () => {
  fake.install({ platform: 'windows' })
  const c = new CoreClient(androidSession() as any)
  c.start()
  const connect = (coreId: string, role: string, base: string) => {
    g.pamNative.onTransportState({ state: role === 'local' ? 'local' : 'connected', role, coreId, http_base: base })
    g.pamNative.onTransportHello({ coreId, role, seq: 1 })
  }
  const fallback = () => connect('mac-local', 'local', 'http://127.0.0.1:18810')
  try {
    fallback()
    assert.equal(c.info.state, 'local')
    connect('win-solo', 'primary', 'http://localhost:18820')
    assert.equal(c.info.backOnCloudAt, 0)
    fallback()
    connect('hybrid', 'hybrid', 'https://core.example')
    assert.equal(c.info.backOnCloudAt, 0)
    fallback()
    g.pamNative.onTransportState({ state: 'reconnecting' })
    connect('cloud', 'primary', 'https://core.example')
    const at = c.info.backOnCloudAt
    assert.ok(at && at > 0)
    assert.equal(remotePrimary(c.info.role, c.httpBase()), true)
    connect('cloud', 'primary', 'https://core.example')
    assert.equal(c.info.backOnCloudAt, at)
    connect('mac-solo', 'primary', 'http://[::1]:18840')
    assert.equal(c.info.backOnCloudAt, 0)
  } finally { c.destroy() }
})

test('旧 Mac 壳先发 hello，等真实线路再报回云，重放的远端地址不能套给同名回环主核', async () => {
  fake.install({ platform: 'macos' })
  const c = new CoreClient(androidSession() as any)
  const local = { state: 'local', coreId: 'fallback', via: 'http://127.0.0.1:18810' }
  const cloud = { state: 'connected', coreId: 'primary', via: 'https://cloud.example' }
  fake.handler = m => m.method === 'core.status' ? { ok: true, result: { role: 'local' } } : { ok: true }
  c.start()
  try {
    g.pamNative.onTransportHello({ coreId: local.coreId })
    g.pamNative.onTransportState(local)
    assert.ok(await until(() => c.info.role === 'local'))
    g.pamNative.onTransportState({ state: 'reconnecting' })
    g.pamNative.onTransportHello({ coreId: cloud.coreId, role: 'primary' })
    g.pamNative.onTransportState(local)
    assert.equal(c.info.coreId, cloud.coreId)
    assert.equal(cloudReturnLeft(c.info), 0)
    g.pamNative.onTransportState(cloud)
    assert.ok(cloudReturnLeft(c.info) > 0)
    g.pamNative.onTransportHello({ coreId: local.coreId, role: 'local' })
    g.pamNative.onTransportState(local)
    g.pamNative.onTransportState(cloud)
    g.pamNative.onTransportHello({ coreId: cloud.coreId, role: 'primary' })
    assert.equal(cloudReturnLeft(c.info), 0)
    g.pamNative.onTransportState({ ...cloud, via: 'http://127.0.0.1:18840' })
    assert.equal(cloudReturnLeft(c.info), 0)
    assert.equal(c.info.backOnCloudAt, 0)
  } finally { c.destroy() }
})

test('Mac 同页回切采用握手时间，重放不重置，旧回切时间不能在本机主核展示', () => {
  fake.install({ platform: 'macos' })
  const c = new CoreClient(androidSession() as any)
  c.start()
  try {
    const at = Date.now() - 2500
    const hello = { coreId: 'cloud', role: 'primary', seq: 3, back_on_cloud: at, connection_generation: 3, transport_via: 'https://cloud.example' }
    g.pamNative.onTransportHello(hello)
    assert.ok(cloudReturnLeft(c.info) > 0)
    g.pamNative.onTransportState({ state: 'connected', coreId: 'cloud', http_base: hello.transport_via, connection_generation: 3 })
    g.pamNative.onTransportHello(hello)
    assert.equal(c.info.backOnCloudAt, at)
    assert.equal(cloudReturnLeft(c.info, at + 7999), 1)
    assert.equal(cloudReturnLeft(c.info, at + 8000), 0)
    const loopback = 'http://127.0.0.1:18840'
    g.pamNative.onTransportHello({ ...hello, coreId: 'mac-solo', transport_via: loopback, connection_generation: 4 })
    g.pamNative.onTransportState({ state: 'connected', role: 'primary', coreId: 'mac-solo', http_base: loopback, connection_generation: 4 })
    assert.equal(remotePrimary(c.info.role, c.httpBase()), false)
    g.pamNative.onTransportHello(hello)
    assert.equal(c.info.coreId, 'mac-solo')
    assert.equal(cloudReturnLeft(c.info), 0)
    g.pamNative.onTransportHello({ coreId: 'fallback', role: 'local', connection_generation: 5 })
    g.pamNative.onTransportHello({ ...hello, connection_generation: 6, back_on_cloud: 0 })
    assert.equal(cloudReturnLeft(c.info), 0, '原生明确回传 0 时不自行生成时间')
  } finally { c.destroy() }
})

test('旧握手迟到的 core.status 不改变下一条同名连接的角色', async () => {
  fake.install({ platform: 'windows' })
  let resolve!: (reply: unknown) => void
  const pending = new Promise(r => { resolve = r })
  fake.handler = m => m.method === 'core.status' ? pending : { ok: true }
  const c = new CoreClient(androidSession() as any)
  c.start()
  try {
    g.pamNative.onTransportHello({ coreId: 'same' })
    g.pamNative.onTransportState({ state: 'reconnecting' })
    g.pamNative.onTransportHello({ coreId: 'same', role: 'primary' })
    g.pamNative.onTransportState({ state: 'connected', coreId: 'same', via: 'https://cloud.example' })
    resolve({ ok: true, result: { role: 'local' } })
    await new Promise<void>(done => setImmediate(done))
    assert.equal(c.info.role, 'primary')
    assert.equal(cloudReturnLeft(c.info), 0)
  } finally { c.destroy() }
})

test('Mac 新代次 state 先到时拒绝旧握手，缺角色的同代握手可采用原生补查结果', async () => {
  fake.install({ platform: 'macos' })
  let resolve!: (reply: unknown) => void
  const pending = new Promise(r => { resolve = r })
  fake.handler = m => m.method === 'core.status' ? pending : { ok: true }
  const c = new CoreClient(androidSession() as any)
  const url = 'https://cloud.example'
  const old = { coreId: 'same', connection_generation: 11, transport_via: 'http://127.0.0.1:18810' }
  const current = { coreId: 'same', connection_generation: 12, transport_via: url }
  c.start()
  try {
    g.pamNative.onTransportHello(old)
    g.pamNative.onTransportState({ ...current, state: 'connected', via: url })
    resolve({ ok: true, result: { role: 'local' } })
    await new Promise<void>(done => setImmediate(done))
    assert.notEqual(c.info.role, 'local')
    g.pamNative.onTransportHello({ ...old, role: 'local' })
    assert.notEqual(c.info.role, 'local')
    g.pamNative.onTransportHello(current)
    const at = Date.now() - 2000
    g.pamNative.onTransportState({ ...current, state: 'connected', via: url, role: 'primary', back_on_cloud: at })
    await new Promise<void>(done => setImmediate(done))
    assert.equal(c.info.role, 'primary')
    assert.equal(c.info.backOnCloudAt, at)
    assert.equal(cloudReturnLeft(c.info, at + 2100), 5900)
  } finally { c.destroy() }
})

for (const hasRole of [true, false]) test(`浏览器从旧本机核回云并 reset，远端${hasRole ? '握手' : '补查'}确认角色，只给同一绑定恢复一次原始时间`, async () => {
  let resets = 0
  let at = 0
  const original = g.location.reload
  const session = (host_id: string, base = 'https://cloud.example') =>
    ({ ...androidSession(), host_id, base, roster: [], refresh_token: 'prt_test' })
  g.location.reload = () => { resets++; at = Number(sessionStorage.getItem('pam.back_on_cloud.host-a')) }
  g.WebSocket = class {
    readyState = 1
    onopen?: () => void
    onmessage?: (m: { data: string }) => void
    constructor(private url: string) { queueMicrotask(() => this.onopen?.()) }
    send(s: string) {
      const f = JSON.parse(s)
      const local = this.url.startsWith('ws://127.')
      const reply = f.type === 'hello'
        ? { type: 'hello_ok', core_id: 'same', host_id: f.bound, seq: 1, reset: !local, role: !local && hasRole ? 'primary' : undefined }
        : { type: 'res', id: f.id, ok: true, result: f.method === 'core.status' ? { role: local ? 'local' : 'primary' } : {} }
      queueMicrotask(() => this.onmessage?.({ data: JSON.stringify(reply) }))
    }
    close() { this.readyState = 3 }
  }
  const first = new CoreClient(session('host-a', 'http://127.0.0.1:18810'))
  const other = new CoreClient(session('host-b'))
  const restored = new CoreClient(session('host-a'))
  try {
    first.start()
    assert.ok(await until(() => first.info.state === 'local'))
    const before = Date.now()
    first.adopt(session('host-a'))
    assert.ok(await until(() => resets === 1))
    assert.ok(at >= before && at <= Date.now())
    first.stop()
    other.start()
    assert.ok(await until(() => other.info.role === 'primary'))
    assert.equal(cloudReturnLeft(other.info), 0)
    other.stop()
    restored.start()
    assert.ok(await until(() => restored.info.role === 'primary'))
    assert.equal(restored.info.backOnCloudAt, at)
    assert.equal(cloudReturnLeft(restored.info, at + 3200), 4800)
    assert.equal(sessionStorage.getItem('pam.back_on_cloud.host-a'), null)
    assert.equal(resets, 1)
  } finally {
    first.destroy(); other.destroy(); restored.destroy()
    g.location.reload = original
    sessionStorage.removeItem('pam.back_on_cloud.host-a')
    localStorage.removeItem('pam.session')
  }
})

test('CoreClient 原生模式 stop -> start 后仍接收推送；hello_ok 全字段与通知/relay 副作用生效', async () => {
  fake.install({ platform: 'android' })
  let pushSettings = 0
  fake.handler = (m: any) => {
    if (m.type === 'transport.rpc' && m.method === 'push.settings') { pushSettings++; return { ok: true, result: { classes: ['blocked'] } } }
    return { ok: true }
  }
  const c = new CoreClient(androidSession() as any)
  const events: any[] = []
  c.on((e) => events.push(e))
  c.start(); c.stop(); c.start()
  assert.ok(getTicketSource(), 'stop 后重新 start 恢复票据源')
  const coreNow = Date.now() - 24 * 3600_000
  const hello = {
    coreId: 'core-1', seq: 7, last_seq: 0, role: 'primary',
    naming_asked: true, credential_masking: true, now_ms: coreNow,
    client_config: { values: { links: { download: 'https://dl.example' } }, rev: 'r1' },
    disk: { level: 'low' }, deps: { ok: false }, voice: { server: { available: true } }, soul: { typing_ping_ms: 4321 },
  }
  g.pamNative.onTransportHello(hello)
  assert.equal(c.info.state, 'connected')
  assert.equal(c.info.coreId, 'core-1')
  assert.equal(c.info.namingAsked, true)
  assert.equal(c.info.credentialMasking, true)
  const conn = events.filter((e) => e.event === '_connected').at(-1)
  assert.ok(conn, 'hello 触发 _connected')
  assert.equal(conn.payload.core_id, 'core-1')
  assert.equal(conn.payload.role, 'primary')
  assert.equal(conn.payload.client_config.rev, 'r1')
  assert.deepEqual(conn.payload.disk, { level: 'low' })
  assert.deepEqual(conn.payload.deps, { ok: false })
  assert.equal(conn.payload.voice.server.available, true)
  assert.equal(conn.payload.soul.typing_ping_ms, 4321)
  assert.equal(freshEvent(coreNow + 1000), true, 'noteCoreNow 校准 Core 钟（老时间戳仍按 Core 钟判新鲜）')
  await sleep(5)
  assert.ok(pushSettings > 0, 'onNotifyConnected 触发 push.settings')
  assert.ok(fake.posted.some((m) => m.type === 'transport.rpc' && m.method === 'core.status'), 'hello 后像浏览器一样探测 core.status')
  g.pamNative.onTransportEvent({ event: 'chat.updated', payload: { n: 1 }, seq: 8, ts_ms: Date.now() })
  assert.ok(events.some((e) => e.event === 'chat.updated'), '事件转发给监听者')
  g.pamNative.onTransportState({ state: 'reconnecting', via_relay: false, uses_relay_http: false, http_base: '', seq: 9 })
  assert.ok(events.some((e) => e.event === '_disconnected'), '状态离网触发 _disconnected')
  c.stop()
})

test('CoreClient 原生模式事件触发 relayEvent / handleNotifyEvent / agentIngestReady', async () => {
  fake.install({ platform: 'windows' })
  let ready = 0
  const ingested: any[] = []
  const popped: string[] = []
  const realNotification = g.Notification
  const realAttention = g.__pamAttention
  g.Notification = class { static permission = 'granted'; constructor(t: string) { popped.push(t) } close() {} }
  g.__pamAttention = false
  g.pamWindows = { onAgentRpc: () => {}, agentIngestReady: () => { ready++ }, ingestEvent: (e: any, p: any) => ingested.push([e, p]) }
  const c = new CoreClient(androidSession() as any)
  c.start()
  const now = Date.now()
  g.pamNative.onTransportHello({ coreId: 'c1', seq: 1, last_seq: 0, now_ms: now })
  assert.equal(ready, 1)
  g.pamNative.onTransportEvent({ event: 'agent.status', payload: { s: 1 }, seq: 2, ts_ms: now })
  assert.deepEqual(ingested, [['agent.status', { s: 1 }]])
  g.pamNative.onTransportEvent({ event: 'bot_message', payload: { session_id: 'main', message_id: 'm_notify', title: 'Familiar', preview: 'hi', source: 'proactive', push: { cls: 'asked', alert: true, key: 'k_notify' } }, seq: 3, ts_ms: now })
  assert.equal(popped.length, 1, 'handleNotifyEvent 在原生模式弹页面通知')
  delete g.pamWindows
  if (realNotification === undefined) delete g.Notification; else g.Notification = realNotification
  if (realAttention === undefined) delete g.__pamAttention; else g.__pamAttention = realAttention
  c.stop()
})

test('CoreClient 原生模式 retryNow / relogin / adopt / adoptCommitted / switchHere 不建浏览器 WebSocket', async () => {
  fake.install({ platform: 'android' })
  fake.handler = (m: any) => {
    if (m.type === 'transport.auth.login') return { ok: true, session: { ...androidSession(), access_token: 'pat_relogin' } }
    if (m.type === 'session.save') return { ok: true, generation: 2 }
    return { ok: true }
  }
  const c = new CoreClient(androidSession() as any)
  c.start()
  const starts = () => fake.posted.filter((m) => m.type === 'transport.start').length
  let n = starts()
  c.retryNow(true)
  assert.equal(starts(), n + 1, 'retryNow 原生走 transport.start')
  n = starts()
  await c.relogin()
  assert.equal(starts(), n + 1, 'relogin 重新登录后重启原生传输')
  assert.equal(c.session.access_token, 'pat_relogin')
  n = starts()
  c.adopt({ ...androidSession(), access_token: 'pat_adopt' } as any)
  assert.equal(starts(), n + 1, 'adopt 原生重启传输')
  n = starts()
  c.adoptCommitted({ ...androidSession(), access_token: 'pat_commit' } as any)
  assert.equal(starts(), n + 1, 'adoptCommitted 原生重启传输')
  fake.handler = (m: any) => {
    if (m.type === 'transport.auth.login') return { ok: true, session: { ...androidSession(), base: 'https://other.example', host_id: 'host-new', access_token: 'pat_switch' } }
    if (m.type === 'session.save') return { ok: true, generation: 3 }
    return { ok: true }
  }
  c.wrong = { url: 'https://other.example', hostId: 'host-new' }
  n = starts()
  await c.switchHere()
  assert.equal(starts(), n + 1, 'switchHere 原生重启传输')
  assert.equal(c.session.base, 'https://other.example')
  n = starts()
  ;(c as any).open()
  assert.equal(wsOpened, 0)
  assert.equal(fetchCalls, 0)
  assert.equal(starts(), n, 'open() 在原生模式不建浏览器连接')
  ;(c as any).restart()
  assert.equal(starts(), n + 1, 'restart() 在原生模式只重启原生传输')
  assert.equal(wsOpened, 0)
  assert.equal(fetchCalls, 0)
  c.stop()
})

test('原生登录 / session.save 不携带空 refresh_token / device_secret（P1-5）', async () => {
  fake.install({ platform: 'android' })
  g.pamNative.setSession(null)
  fake.handler = (m: any) => {
    if (m.type === 'transport.auth.login') return { ok: true, session: { ...androidSession(), access_token: 'pat_login' } }
    if (m.type === 'transport.auth.device') return { ok: true, session: { ...androidSession(), access_token: 'pat_dev' } }
    if (m.type === 'session.save') return { ok: true, generation: 3 }
    return { ok: true }
  }
  const login = await autoLogin('https://core.example')
  assert.equal('refresh_token' in login, false, '不伪造空 refresh_token')
  assert.equal('device_secret' in login, false)
  let save = fake.posted.filter((m) => m.type === 'session.save').at(-1)
  assert.ok(save)
  assert.equal('refresh_token' in save.session, false)
  assert.equal('device_secret' in save.session, false)
  const dev = await deviceLogin('https://core.example')
  assert.ok(dev)
  await sleep(5)
  save = fake.posted.filter((m) => m.type === 'session.save').at(-1)
  assert.equal('refresh_token' in save.session, false)
  assert.equal('device_secret' in save.session, false)
  await saveOwnerSession({ ...androidSession(), refresh_token: '', device_secret: '' } as any)
  save = fake.posted.filter((m) => m.type === 'session.save').at(-1)
  assert.equal('refresh_token' in save.session, false, '空 refresh_token 不发给原生')
  assert.equal('device_secret' in save.session, false, '空 device_secret 不发给原生')
  await saveOwnerSession({ ...androidSession(), refresh_token: 'rt', device_secret: 'ds' } as any)
  save = fake.posted.filter((m) => m.type === 'session.save').at(-1)
  assert.equal('refresh_token' in save.session, false, 'v1 原生模式 Web 不转发 refresh_token')
  assert.equal('device_secret' in save.session, false, 'v1 原生模式 Web 不转发 device_secret')
})

test('原生无 files 能力下载走 transport.http，回退地址不带令牌（P0-1 / P1-6）', async () => {
  fake.install({ platform: 'windows', capabilities: ['native_transport'] })
  fake.handler = (m: any) => {
    if (m.type === 'transport.http.open' && m.path === '/v1/files/f1') return { ok: true, status: 200, headers: { 'content-type': 'text/plain' }, body_base64: btoa('hello') }
    return { ok: true }
  }
  const c = new CoreClient(androidSession() as any)
  c.start()
  const doc = g.document
  const saved = { createElement: doc.createElement, body: doc.body }
  const made: any[] = []
  doc.createElement = (tag: string) => { const a: any = { tag, clicked: 0, removed: 0, click() { a.clicked++ }, remove() { a.removed++ } }; made.push(a); return a }
  doc.body = { appendChild: (a: any) => { a.attached = true } }
  const created: Blob[] = []
  const savedUrl = { create: (URL as any).createObjectURL, revoke: (URL as any).revokeObjectURL }
  ;(URL as any).createObjectURL = (b: Blob) => { created.push(b); return 'blob:test/' + created.length }
  ;(URL as any).revokeObjectURL = () => {}
  try {
    await browserDownload(c, '/v1/files/f1', 'f1.txt')
    assert.ok(fake.posted.some((m) => m.type === 'transport.http.open' && m.path === '/v1/files/f1'), '原生下载走 transport.http')
    assert.equal(made.length, 1)
    assert.equal(made[0].href, 'blob:test/1')
    assert.equal(await created[0].text(), 'hello')
    // failure -> ticketed URL (still no bearer token in URL)
    fake.handler = (m: any) => {
      if (m.type === 'transport.http.open') return { ok: false, error: { code: 'offline' } }
      if (m.type === 'transport.rpc' && m.method === 'auth.url_ticket') return { ok: true, result: { ticket: 'tkt_dl', expires_in: 60 } }
      return { ok: true }
    }
    await browserDownload(c, '/v1/files/f2', 'f2.txt')
    const ticketAnchor = made.at(-1)
    assert.match(String(ticketAnchor.href), /ticket=tkt_dl/)
    assert.equal(/access_token=/.test(String(ticketAnchor.href)), false)
    // old Core / no ticket -> tokenless fallback
    fake.handler = () => ({ ok: false, error: { code: 'offline' } })
    await browserDownload(c, '/v1/files/f3', 'f3.txt')
    assert.equal(made.at(-1).href, 'https://core.example/v1/files/f3')
    assert.equal(/access_token=/.test(String(made.at(-1).href)), false)
  } finally {
    Object.assign(doc, saved)
    ;(URL as any).createObjectURL = savedUrl.create
    ;(URL as any).revokeObjectURL = savedUrl.revoke
    c.stop()
  }
})

test('fileFetch / dragOut 永不回退到带 bearer token 的 URL；dragOut 同步发送（P0-1 / P2-6）', async () => {
  fake.install({ platform: 'macos', capabilities: ['native_transport', 'files'] })
  fake.handler = (m: any) => m.type === 'file.open' || m.type === 'file.drag' ? { ok: true } : { ok: true }
  const tokenUrl = (p: string) => `https://core.example${p}?x=1#access_token=pat_leak`
  await fetchFile(tokenUrl, 'k-leak', '/v1/files/f1', 'a.txt', 'open', null, () => ({ authorization: 'Bearer tok' }))
  const open = fake.posted.find((m) => m.type === 'file.open' && m.key === 'k-leak')
  assert.ok(open)
  assert.equal(/[?#&]access_token=/.test(open.url), false)
  assert.equal(JSON.stringify(open).includes('pat_leak'), false)
  const onDrag = dragOut(tokenUrl, 'k-drag-leak', '/v1/files/f2', 'b.txt', () => ({ authorization: 'Bearer tok' }))
  onDrag({ preventDefault() {} } as any)
  const drag = fake.posted.find((m) => m.type === 'file.drag' && m.key === 'k-drag-leak')
  assert.ok(drag, 'dragstart 同步发 file.drag')
  assert.equal(/[?#&]access_token=/.test(drag.url), false)
  assert.equal(JSON.stringify(drag).includes('pat_leak'), false)
  assert.equal(drag.headers.authorization, 'Bearer tok')
  // Prewarmed ticket URL with CoreClient
  const c = new CoreClient(androidSession() as any)
  fake.handler = (m: any) => {
    if (m.type === 'transport.rpc' && m.method === 'auth.url_ticket') return { ok: true, result: { ticket: 'tkt_drag', expires_in: 60 } }
    return { ok: true }
  }
  c.start()
  try {
    const onDrag2 = dragOut(c.httpUrl.bind(c), 'k-drag-ticket', '/v1/files/f3', 'c.txt', () => c.httpAuthHeaders())
    assert.ok(await until(() => fake.posted.some((m) => m.type === 'transport.rpc' && m.method === 'auth.url_ticket')), '拖前预热换票')
    await sleep(5)
    onDrag2({ preventDefault() {} } as any)
    const drag2 = fake.posted.find((m) => m.type === 'file.drag' && m.key === 'k-drag-ticket')
    assert.equal(drag2.url, 'https://core.example/v1/files/f3?ticket=tkt_drag')
    assert.equal(/[?#&]access_token=/.test(drag2.url), false)
  } finally { c.stop() }
})

test('退出登录等待 IndexedDB device_secret 删除完成后再返回（P1-4）', async () => {
  const store = new Map<string, string>()
  let deleteDone = false
  const txWith = () => {
    const tx: any = { oncomplete: null, onabort: null }
    const finish = (ms = 0) => setTimeout(() => tx.oncomplete?.(), ms)
    tx.objectStore = () => ({
      get(key: string) { const req: any = {}; queueMicrotask(() => { req.result = store.get(key); req.onsuccess?.() }); return req },
      put(value: string, key: string) { setTimeout(() => { store.set(key, value); finish(20) }, 0); return {} },
      delete(key: string) { setTimeout(() => { store.delete(key); deleteDone = true; finish(20) }, 0); return {} },
    })
    return tx
  }
  const db: any = {
    objectStoreNames: { contains: () => true },
    close() {},
    transaction: () => txWith(),
  }
  const realIDB = g.indexedDB
  g.indexedDB = { open() { const req: any = { result: db }; queueMicrotask(() => { req.onupgradeneeded?.(); req.onsuccess?.() }); return req } }
  delete g.webkit
  try {
    saveDeviceSecret('pds_logout_test')
    assert.ok(await until(() => store.get('device_secret') === 'pds_logout_test'), 'fake IDB 写入完成')
    await signOutLocal()
    assert.equal(deleteDone, true, 'signOutLocal 等到 IDB delete 事务提交')
    assert.equal(store.has('device_secret'), false, 'IndexedDB 里 device_secret 已删除')
    assert.equal(await loadDeviceSecret(), null, '重新加载拿不到旧 device_secret')
    assert.equal(localStorage.getItem('pam.device_secret'), null)
  } finally {
    if (realIDB === undefined) delete g.indexedDB; else g.indexedDB = realIDB
    await clearDeviceSecret()
  }
})

test('session.clear v1 字符串错误归一化为 clear_failed，legacy 壳仍可退出（P1-8）', async () => {
  fake.install({ platform: 'android' })
  fake.handler = (m: any) => m.type === 'session.clear' ? { ok: false, error: 'clear_failed', retryable: true } : { ok: true }
  const r = await clearOwnerSession({ timeoutMs: 50 })
  assert.equal(r.ok, false)
  if (!r.ok) assert.equal(r.error, 'clear_failed')
  await assert.rejects(() => signOutLocal({ timeoutMs: 50 }), SignOutLocalError)
  fake.install({ platform: 'windows', descriptor: false })
  fake.handler = (m: any) => m.type === 'session.clear' ? { ok: true } : { ok: true }
  await signOutLocal({ timeoutMs: 50 })
})

test('applyNativeSession 归一化：页面不持有 refresh_token / device_secret（P2-7）', async () => {
  fake.install({ platform: 'android' })
  const got: any[] = []
  const off = onNativeSession((s) => got.push(s))
  try {
    g.pamNative.setSession({ ...androidSession(), access_token: 'pat_s', refresh_token: 'prt_secret', device_secret: 'pds_secret' })
    assert.equal(got.length, 1)
    assert.equal('refresh_token' in got[0], false)
    assert.equal('device_secret' in got[0], false)
    g.pamNative.onTransportSession({ ...androidSession(), access_token: 'pat_t', refresh_token: 'prt2', device_secret: 'pds2' })
    assert.equal('refresh_token' in got.at(-1), false)
    assert.equal('device_secret' in got.at(-1), false)
    const s = await loadSession()
    assert.equal('refresh_token' in (s as any), false)
    assert.equal('device_secret' in (s as any), false)
  } finally {
    off()
    g.pamNative.setSession(null)
  }
})

test('NativeTransport 在 start 新 generation 与 hello resync 时重置事件去重（P2-8）', async () => {
  fake.install({ platform: 'android' })
  const t = new NativeTransport(androidSession())
  const events: any[] = []
  t.onEvent((e) => events.push(e))
  t.start(androidSession())
  g.pamNative.onTransportEvent({ event: 'chat.updated', payload: { n: 1 }, seq: 20, ts_ms: 1 })
  g.pamNative.onTransportEvent({ event: 'chat.updated', payload: { n: 1 }, seq: 20, ts_ms: 1 })
  assert.equal(events.length, 1, '同 seq 去重')
  g.pamNative.onTransportHello({ coreId: 'c1', seq: 20, last_seq: 0, resync: true })
  g.pamNative.onTransportEvent({ event: 'chat.updated', payload: { n: 2 }, seq: 20, ts_ms: 2 })
  assert.equal(events.length, 2, 'resync 后允许相同 seq 的新事件')
  t.stop('user')
  t.start(androidSession())
  g.pamNative.onTransportEvent({ event: 'chat.updated', payload: { n: 3 }, seq: 20, ts_ms: 3 })
  assert.equal(events.length, 3, '新 generation 重置去重')
  t.dispose()
})

test('原生模式查看器 WS 走 transport.ws.*（P2-3）', async () => {
  fake.install({ platform: 'android' })
  fake.handler = (m: any) => {
    if (m.type === 'transport.ws.open') {
      const id = m.id
      setTimeout(() => {
        g.pamNative.onTransportWs({ type: 'transport.ws.open', id, protocol: 'binary' })
        g.pamNative.onTransportWs({ type: 'transport.ws.message', id, data_base64: btoa('hello'), text: true })
      }, 1)
      return { ok: true }
    }
    return { ok: true }
  }
  const c = new CoreClient(androidSession() as any)
  c.start()
  const ch = new MessageChannel()
  const got: any[] = []
  ch.port1.onmessage = (e) => got.push(e.data)
  try {
    openTunnelWs(ch.port2, { path: '/v1/ws', protocols: [] })
    assert.ok(await until(() => got.some((x) => x.t === 'msg')), '收到原生 WS 消息')
    const open = fake.posted.find((m) => m.type === 'transport.ws.open')
    assert.ok(open)
    assert.equal(open.path, '/v1/ws')
    assert.ok(got.some((x) => x.t === 'open'))
    assert.deepEqual(got.find((x) => x.t === 'msg'), { t: 'msg', data: 'hello' })
    ch.port1.postMessage({ t: 'send', data: 'yo' })
    await sleep(5)
    assert.ok(fake.posted.some((m) => m.type === 'transport.ws.send'), '页面发送走 transport.ws.send')
  } finally {
    c.stop()
    ch.port1.close?.(); ch.port2.close?.()
  }
})
