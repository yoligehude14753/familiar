// Native Transport adapter (contract v1, proto/shell_transport.json).
// In native mode the shell owns the single WebSocket/Noise connection, refresh rotation, relay/tunnel
// route selection and file transfer. Web only maps CoreTransport calls to bridge messages and pushes.
import {
  isNative,
  subscribeNativeTransportPush,
  type NativeSession,
  type StoredSession,
} from '../bridge'
import type { EventFrame } from '../types'
import {
  extractAuthSession,
  isBridgeErrorReply,
  isRecord,
  isTransportDescriptor,
  normalizeNativeSession,
  normalizeStatePayload,
  toTransportError,
} from './contract'
import {
  TransportError,
  type CoreTransport,
  type TransportHelloPayload,
  type TransportHttpInit,
  type TransportHttpResponse,
  type TransportMode,
  type TransportStatePayload,
  type TransportStatus,
  type TransportWsHandle,
} from './types'

type Handler = { postMessage(m: unknown): unknown }
const nativeHandler = (): Handler | undefined => {
  try {
    return (globalThis as any).window?.webkit?.messageHandlers?.pam as Handler | undefined
  } catch { return undefined }
}

const enc = new TextEncoder()
const dec = new TextDecoder()

function b64encode(bytes: Uint8Array): string {
  let bin = ''
  const step = 0x8000
  for (let i = 0; i < bytes.length; i += step) {
    bin += String.fromCharCode(...bytes.subarray(i, i + step))
  }
  return btoa(bin)
}
function b64decode(s: string): Uint8Array {
  const bin = atob(s)
  const out = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i)
  return out
}
function concat(chunks: Uint8Array[]): Uint8Array {
  const n = chunks.reduce((a, x) => a + x.length, 0)
  const out = new Uint8Array(n)
  let i = 0
  for (const c of chunks) { out.set(c, i); i += c.length }
  return out
}
function abortError(): Error {
  return typeof DOMException !== 'undefined' ? new DOMException('The operation was aborted.', 'AbortError') : Object.assign(new Error('The operation was aborted.'), { name: 'AbortError' })
}
function headersRecord(h: unknown): Record<string, string> {
  const out: Record<string, string> = {}
  if (!h) return out
  if (Array.isArray(h)) {
    for (const pair of h) if (Array.isArray(pair) && pair.length >= 2) out[String(pair[0])] = String(pair[1])
  } else if (typeof h === 'object') {
    for (const [k, v] of Object.entries(h as Record<string, unknown>)) if (v != null) out[k] = String(v)
  }
  return out
}
function cleanHeaders(h?: Record<string, string>): Record<string, string> | undefined {
  if (!h) return undefined
  const out: Record<string, string> = {}
  for (const [k, v] of Object.entries(h)) {
    if (typeof v !== 'string') continue
    const lk = k.toLowerCase()
    // Native memory is the only Authorization / X-Pam-Local source (zero-divergence rule 2).
    if (lk === 'authorization' || lk === 'cookie' || lk === 'x-pam-local' || lk === 'x-pam-bulk') continue
    out[k] = v
  }
  return Object.keys(out).length ? out : undefined
}

async function readBody(init: TransportHttpInit): Promise<Uint8Array | null> {
  if (init.bodyBase64 != null) return b64decode(init.bodyBase64)
  const b = init.body
  if (b == null) return null
  if (typeof b === 'string') return enc.encode(b)
  if (b instanceof Uint8Array) return b
  if (typeof (b as ReadableStream<Uint8Array>).getReader === 'function') {
    const reader = (b as ReadableStream<Uint8Array>).getReader()
    const parts: Uint8Array[] = []
    try {
      for (;;) { const r = await reader.read(); if (r.done) break; if (r.value) parts.push(r.value instanceof Uint8Array ? r.value : new Uint8Array(r.value)) }
    } finally { reader.releaseLock() }
    return concat(parts)
  }
  return new Uint8Array(await new Response(b as BodyInit).arrayBuffer())
}

function makeResponse(status: number, headers: Record<string, string>, bodyBytes: Uint8Array): TransportHttpResponse {
  return {
    status,
    headers,
    body: bodyBytes,
    async text() { return dec.decode(bodyBytes) },
    async json<T = unknown>() { return JSON.parse(dec.decode(bodyBytes)) as T },
    async bodyBase64() { return b64encode(bodyBytes) },
  }
}

async function postNative(m: Record<string, unknown>, timeoutMs = 30_000): Promise<unknown> {
  const h = nativeHandler()
  if (!h) throw new TransportError('bridge_unavailable', 'no native handler')
  let timer: ReturnType<typeof setTimeout> | undefined
  try {
    const p = Promise.resolve(h.postMessage(m))
    const reply = await (timeoutMs > 0 ? Promise.race([p, new Promise<null>((resolve) => { timer = setTimeout(() => resolve(null), timeoutMs) })]) : p)
    if (reply === null || reply === undefined) {
      const t = String(m.type ?? '')
      const needsReply = t === 'transport.rpc' || t === 'transport.auth.login' || t === 'transport.auth.device' || t === 'transport.auth.refresh' || t === 'transport.auth.join'
      if (needsReply || timeoutMs > 0) {
        if (!needsReply && timeoutMs > 0) return { ok: true }
        throw new TransportError('timeout', String(m.method ?? m.type ?? ''), undefined, true)
      }
      return { ok: true }
    }
    return reply
  } catch (e) {
    if (e instanceof TransportError) throw e
    throw new TransportError('bridge_rejected', e instanceof Error ? e.message : String(e))
  } finally { if (timer) clearTimeout(timer) }
}

function parsePostError(reply: unknown, fallback = 'unknown'): never {
  throw toTransportError(reply, fallback)
}

/** Fire-and-forget bridge calls: keep the failure visible instead of swallowing it silently (no empty catches). */
function warnBackground(action: string, e: unknown): void {
  console.warn('[pam] Native transport background call failed:', action, e)
}

// ---- Stateless auth helpers (used by client.ts login paths in native mode) ----
async function authCall(msg: Record<string, unknown>, timeoutMs = 30_000): Promise<NativeSession> {
  let reply: unknown
  try { reply = await postNative(msg, timeoutMs) } catch (e) { throw e }
  if (isBridgeErrorReply(reply)) throw toTransportError(reply)
  if (isRecord(reply) && reply.ok === false) throw toTransportError(reply)
  const s = extractAuthSession(reply)
  if (!s) throw new TransportError('invalid_session', 'auth reply missing session')
  return s
}
export interface NativeAuthLoginInput { base: string; node_id?: string; display_name?: string; device_family?: 'phone' | 'computer'; bound?: string }
export const nativeAuthLogin = (o: NativeAuthLoginInput, timeoutMs?: number) => authCall({
  type: 'transport.auth.login', base: o.base, ...(o.node_id ? { node_id: o.node_id } : {}),
  ...(o.display_name !== undefined ? { display_name: o.display_name } : {}),
  ...(o.device_family ? { device_family: o.device_family } : {}), ...(o.bound ? { bound: o.bound } : {}),
}, timeoutMs)
export interface NativeAuthDeviceInput { secret: string; base?: string; node_id?: string; display_name?: string; bound?: string }
export const nativeAuthDevice = (o: NativeAuthDeviceInput, timeoutMs?: number) => authCall({
  type: 'transport.auth.device', secret: o.secret, ...(o.base ? { base: o.base } : {}),
  ...(o.node_id ? { node_id: o.node_id } : {}), ...(o.display_name !== undefined ? { display_name: o.display_name } : {}),
  ...(o.bound ? { bound: o.bound } : {}),
}, timeoutMs)
export const nativeAuthRefresh = (timeoutMs?: number) => authCall({ type: 'transport.auth.refresh' }, timeoutMs)
export interface NativeAuthJoinInput { link: string; node_id?: string; display_name?: string; platform?: string }
export const nativeAuthJoin = (o: NativeAuthJoinInput, timeoutMs?: number) => authCall({
  type: 'transport.auth.join', link: o.link, ...(o.node_id ? { node_id: o.node_id } : {}),
  ...(o.display_name !== undefined ? { display_name: o.display_name } : {}), ...(o.platform ? { platform: o.platform } : {}),
}, timeoutMs)
export function nativeAuthCancel(id?: string): void {
  const h = nativeHandler()
  if (!h) return
  void Promise.resolve(h.postMessage({ type: 'transport.auth.cancel', ...(id ? { id } : {}) }))
    .catch((e) => warnBackground('transport.auth.cancel', e))
}

interface HttpCollector {
  chunks: Uint8Array[]
  total: number
  status: number
  headers: Record<string, string>
  resolve: (r: TransportHttpResponse) => void
  reject: (e: Error) => void
  onChunk?: (b: Uint8Array) => void
  onProgress?: (bytes: number) => void
  timer?: ReturnType<typeof setTimeout>
  timeoutMs?: number
  armTimer?: () => void
  signal?: AbortSignal
  onAbort?: () => void
  done: boolean
}

interface WsState {
  id: string
  queue: Array<{ kind: 'msg'; data: string | Uint8Array } | { kind: 'close'; code: number; reason: string }>
  msgFns: Array<(data: string | Uint8Array) => void>
  closeFns: Array<(code: number, reason: string) => void>
  opned: boolean
  openWait?: { resolve: () => void; reject: (e: Error) => void }
  closed: boolean
  closedInfo?: { code: number; reason: string }
}

export class NativeTransport implements CoreTransport {
  readonly mode: TransportMode = 'native'
  private session: StoredSession | NativeSession | null
  private statusCache: TransportStatus
  private eventSubs = new Set<(e: EventFrame) => void>()
  private stateSubs = new Set<(s: any) => void>()
  private sessionSubs = new Set<(s: StoredSession | NativeSession | null) => void>()
  private helloSubs = new Set<(h: TransportHelloPayload) => void>()
  private httpWaiters = new Map<string, HttpCollector>()
  private ws = new Map<string, WsState>()
  private rpcs = new Map<string, { reject: (e: Error) => void }>()
  private seqCounter = 0
  private lastEventSeq = 0
  private seenSeqs = new Set<number>()
  private seenOrder: number[] = []
  private unsubPush: (() => void) | null = null
  private generation = 0
  private ticketCache = new Map<string, { url: string; expiresAt: number }>()
  private ticketInflight = new Map<string, Promise<string>>()
  private wsCounter = 0
  private httpCounter = 0
  private started = false

  constructor(session: StoredSession | NativeSession | null = null) {
    this.session = session
    const base = session?.base ?? ''
    this.statusCache = {
      mode: 'native',
      state: { state: 'idle', via_relay: false, uses_relay_http: false, http_base: base, seq: 0 },
      session,
      viaRelay: false,
      usesRelayHttp: false,
      httpBase: base,
    }
    this.attach()
  }

  /** (Re)attach native push subscriptions idempotently. stop() keeps the adapter alive for a later start(). */
  attach(): void {
    if (this.unsubPush) return
    this.unsubPush = subscribeNativeTransportPush({
      event: (f) => this.onEventPush(f),
      state: (s) => this.onStatePush(s),
      hello: (h) => this.onHelloPush(h),
      http: (d) => this.onHttpPush(d),
      ws: (d) => this.onWsPush(d),
      session: (s) => this.onSessionPush(s),
    })
  }

  /** Unsubscribe native pushes while keeping this adapter reusable (CoreClient.stop() -> start() re-attaches). */
  detach(): void {
    const unsub = this.unsubPush
    this.unsubPush = null
    unsub?.()
  }

  /** Terminal detach + fail in-flight calls; call only when discarding the adapter. */
  dispose() {
    this.detach()
    this.failAll(new TransportError('disconnected'))
  }

  /** Reset event dedup state on a new connection generation or when native asks for a resync. */
  private resetEventDedup(): void {
    this.seenSeqs.clear()
    this.seenOrder = []
    this.lastEventSeq = 0
  }

  private failAll(e: Error) {
    for (const [, c] of this.httpWaiters) { if (c.timer) clearTimeout(c.timer); if (c.signal && c.onAbort) c.signal.removeEventListener('abort', c.onAbort); if (!c.done) { c.done = true; c.reject(e) } }
    this.httpWaiters.clear()
    for (const [, p] of this.rpcs) p.reject(e)
    this.rpcs.clear()
  }

  start(session: StoredSession | NativeSession, opts: { role?: 'control' | 'reader'; lastSeq?: number } = {}): void {
    if (this.started) this.stop('rebind')
    const prevBase = this.session?.base ?? ''
    const prevHost = (this.session as { host_id?: string } | null)?.host_id ?? ''
    const nextHost = (session as { host_id?: string } | null)?.host_id ?? ''
    if (prevBase && (prevBase !== session.base || prevHost !== nextHost)) {
      this.ticketCache.clear()
      this.ticketInflight.clear()
    }
    this.attach()
    this.generation++
    this.resetEventDedup()
    this.started = true
    this.session = session
    this.statusCache = {
      ...this.statusCache,
      session,
      state: { ...this.statusCache.state, state: 'connecting', http_base: session.base, seq: this.statusCache.state.seq + 1 },
      httpBase: session.base,
    }
    const wire = { ...session } as Record<string, unknown>
    // refresh_token is opaque to Web; never forward it in the bridge payload.
    delete wire.refresh_token
    delete wire.device_secret
    try {
      void postNative({ type: 'transport.start', session: wire, ...(opts.lastSeq != null ? { last_seq: opts.lastSeq } : {}), ...(opts.role ? { role: opts.role } : {}) }, 0)
        .then((reply) => { if (isBridgeErrorReply(reply)) this.emitBridgeError(reply.error.code) }).catch((e) => this.emitBridgeError(e instanceof TransportError ? e.code : 'bridge_rejected'))
    } catch (e) { this.emitBridgeError(e instanceof TransportError ? e.code : 'bridge_rejected') }
  }

  stop(reason: 'logout' | 'rebind' | 'user' = 'user'): void {
    if (this.started) {
      try { void postNative({ type: 'transport.stop', reason }, 0).catch((e) => warnBackground('transport.stop', e)) } catch { /* handler gone */ }
    }
    this.started = false
    this.statusCache = {
      ...this.statusCache,
      session: null,
      state: { ...this.statusCache.state, state: 'idle', via_relay: false, uses_relay_http: false, http_base: '', seq: this.statusCache.state.seq + 1 },
      viaRelay: false, usesRelayHttp: false, httpBase: '',
    }
    this.failAll(new TransportError('cancelled'))
    for (const s of this.ws.values()) this.finishWs(s, 1000, 'stop')
    this.ws.clear()
  }

  private emitBridgeError(code: string) {
    const st: TransportStatePayload = { ...this.statusCache.state, error: code as TransportStatePayload['error'], seq: this.statusCache.state.seq + 1 }
    this.statusCache = { ...this.statusCache, state: st }
    this.stateSubs.forEach((f) => f(st))
  }

  private onEventPush(f: any): void {
    if (!isRecord(f)) return
    const event = typeof f.event === 'string' ? f.event : ''
    if (!event) return
    const seq = typeof f.seq === 'number' && Number.isFinite(f.seq) ? f.seq : 0
    if (seq > 0) {
      if (this.seenSeqs.has(seq)) return
      this.seenSeqs.add(seq); this.seenOrder.push(seq)
      if (this.seenOrder.length > 1024) { const old = this.seenOrder.shift(); if (old != null) this.seenSeqs.delete(old) }
      if (seq > this.lastEventSeq) this.lastEventSeq = seq
    }
    const payload = isRecord(f.payload) ? f.payload : (f.payload as Record<string, unknown> ?? {})
    const frame: EventFrame = { type: 'event', event, payload, seq, ts_ms: typeof f.ts_ms === 'number' ? f.ts_ms : Date.now() }
    this.eventSubs.forEach((fn) => fn(frame))
  }

  private emitState(p: TransportStatePayload): void {
    this.statusCache = {
      ...this.statusCache,
      state: p,
      viaRelay: p.via_relay === true,
      usesRelayHttp: p.uses_relay_http === true,
      httpBase: p.http_base || p.via || this.session?.base || '',
    }
    this.stateSubs.forEach((fn) => fn(p))
  }

  private onStatePush(raw: any): void {
    const p = normalizeStatePayload(raw, this.statusCache.state.seq + 1)
    if (!p) return
    this.emitState(p)
  }

  private onHelloPush(raw: any): void {
    if (!isRecord(raw)) return
    // A resync hello means the shell lost/replaced its replay window; old seq numbers may overlap new events.
    if (raw.resync === true) this.resetEventDedup()
    const rawRestarting = raw.restarting === 'soon' || raw.restarting === 'now' ? raw.restarting
      : isRecord(raw.restarting) ? raw.restarting : undefined
    const stateRestarting = raw.restarting === 'soon' || raw.restarting === 'now' ? raw.restarting
      : isRecord(raw.restarting) ? 'soon' : undefined
    const hello: TransportHelloPayload = {
      ...raw,
      coreId: String(raw.coreId ?? raw.core_id ?? ''),
      seq: typeof raw.seq === 'number' ? raw.seq : 0,
      last_seq: typeof raw.last_seq === 'number' ? raw.last_seq : 0,
      ...(raw.resync === true ? { resync: true } : {}),
      ...(isRecord(raw.client_config) ? { client_config: raw.client_config } : {}),
      ...(typeof raw.naming_asked === 'boolean' ? { naming_asked: raw.naming_asked } : {}),
      ...(typeof raw.credential_masking === 'boolean' ? { credential_masking: raw.credential_masking } : {}),
      ...(rawRestarting !== undefined ? { restarting: rawRestarting } : {}),
      ...(typeof raw.now_ms === 'number' ? { now_ms: raw.now_ms } : {}),
      ...(typeof raw.started_at === 'number' ? { started_at: raw.started_at } : {}),
      ...(typeof raw.platform === 'string' ? { platform: raw.platform } : {}),
    }
    const role = typeof raw.role === 'string' ? raw.role : undefined
    const st: TransportStatePayload = {
      ...this.statusCache.state,
      state: role === 'local' ? 'local' : 'connected',
      ...(hello.coreId ? { coreId: hello.coreId } : {}),
      ...(stateRestarting ? { restarting: stateRestarting } : {}),
      ...(typeof hello.naming_asked === 'boolean' ? { namingAsked: hello.naming_asked } : {}),
      ...(typeof hello.credential_masking === 'boolean' ? { credentialMasking: hello.credential_masking } : {}),
      error: undefined,
      fails: 0,
      seq: this.statusCache.state.seq + 1,
    }
    this.emitState(st)
    this.helloSubs.forEach((fn) => fn(hello))
  }

  private onSessionPush(raw: any): void {
    if (raw === null) {
      this.session = null
      this.statusCache = { ...this.statusCache, session: null }
      this.sessionSubs.forEach((fn) => fn(null))
      return
    }
    const s = normalizeNativeSession(raw)
    if (!s) return
    this.session = s
    this.statusCache = { ...this.statusCache, session: s }
    this.sessionSubs.forEach((fn) => fn(s))
  }

  private onHttpPush(raw: any): void {
    if (!isRecord(raw)) return
    const id = typeof raw.id === 'string' ? raw.id : ''
    if (!id) return
    const c = this.httpWaiters.get(id)
    if (!c) return
    const type = typeof raw.type === 'string' ? raw.type : ''
    const dataB64 = typeof raw.data_base64 === 'string' ? raw.data_base64 : (typeof raw.data === 'string' ? raw.data : undefined)
    if (type === 'transport.http.error' || (raw.code !== undefined && raw.ok === undefined && dataB64 === undefined)) {
      this.finishHttp(id, null, new TransportError(String(raw.code ?? 'unknown'), typeof raw.message === 'string' ? raw.message : undefined))
      return
    }
    if (dataB64 !== undefined) {
      let bytes: Uint8Array
      try { bytes = b64decode(dataB64) } catch { this.finishHttp(id, null, new TransportError('bad_request', 'invalid base64')); return }
      c.armTimer?.() // 大文件流式传输期间每个分块都续期，不能按首块起算 30 s 必断
      c.chunks.push(bytes)
      c.total += bytes.length
      try { c.onChunk?.(bytes) } catch { /* consumer error */ }
      c.onProgress?.(c.total)
      try { void postNative({ type: 'transport.http.ack', id, bytes: c.total }, 0).catch((e) => warnBackground('transport.http.ack', e)) } catch { /* handler gone */ }
      if (type === 'transport.http.end' || (raw.status !== undefined && raw.end === true)) {
        c.status = typeof raw.status === 'number' ? raw.status : c.status
        if (raw.headers !== undefined) c.headers = headersRecord(raw.headers)
        this.finishHttp(id, makeResponse(c.status, c.headers, concat(c.chunks)))
      }
      return
    }
    if (type === 'transport.http.end' || raw.status !== undefined || raw.bytes !== undefined || raw.headers !== undefined) {
      c.status = typeof raw.status === 'number' ? raw.status : (typeof raw.bytes === 'number' ? c.status : 200)
      if (raw.headers !== undefined) c.headers = headersRecord(raw.headers)
      this.finishHttp(id, makeResponse(c.status, c.headers, concat(c.chunks)))
    }
  }

  private finishHttp(id: string, response: TransportHttpResponse | null, error?: Error): void {
    const c = this.httpWaiters.get(id)
    if (!c || c.done) return
    c.done = true
    if (c.timer) clearTimeout(c.timer)
    if (c.signal && c.onAbort) c.signal.removeEventListener('abort', c.onAbort)
    this.httpWaiters.delete(id)
    if (error) c.reject(error)
    else if (response) {
      try { void postNative({ type: 'transport.http.ack', id, bytes: c.total }, 0).catch((e) => warnBackground('transport.http.ack', e)) } catch { /* ignore */ }
      c.resolve(response)
    } else c.reject(new TransportError('unknown'))
  }

  private finishWs(state: WsState, code: number, reason: string): void {
    if (state.closed) return
    state.closed = true
    if (state.openWait) {
      const w = state.openWait; state.openWait = undefined
      this.ws.delete(state.id)
      w.reject(new TransportError(code === 1006 ? 'offline' : 'disconnected', reason || undefined))
      return
    }
    state.closedInfo = { code, reason }
    if (state.closeFns.length) state.closeFns.forEach((fn) => { try { fn(code, reason) } catch { /* ignore */ } })
    else state.queue.push({ kind: 'close', code, reason })
  }

  private onWsPush(raw: any): void {
    if (!isRecord(raw)) return
    const id = typeof raw.id === 'string' ? raw.id : ''
    const s = this.ws.get(id)
    if (!s) return
    const type = typeof raw.type === 'string' ? raw.type : ''
    if (type === 'transport.ws.open') {
      s.opned = true
      const w = s.openWait; s.openWait = undefined
      w?.resolve()
      return
    }
    if (type === 'transport.ws.error') { this.finishWs(s, 1006, String(raw.code ?? raw.message ?? 'error')); return }
    if (type === 'transport.ws.close') { this.finishWs(s, typeof raw.code === 'number' ? raw.code : 1000, typeof raw.reason === 'string' ? raw.reason : ''); return }
    if (type === 'transport.ws.message' || raw.data_base64 !== undefined) {
      let data: string | Uint8Array
      if (raw.text === true) {
        const bytes = typeof raw.data_base64 === 'string' ? b64decode(raw.data_base64) : enc.encode(String(raw.data ?? ''))
        data = dec.decode(bytes)
      } else if (typeof raw.data_base64 === 'string') {
        data = b64decode(raw.data_base64)
      } else {
        data = String(raw.data ?? '')
      }
      if (s.msgFns.length) s.msgFns.forEach((fn) => { try { fn(data) } catch { /* ignore */ } })
      else s.queue.push({ kind: 'msg', data })
    }
  }

  private listenWs(s: WsState, kind: 'msg' | 'close', fn: any): void {
    if (kind === 'msg') {
      s.msgFns.push(fn)
      for (const q of s.queue.filter((x) => x.kind === 'msg')) { try { fn((q as any).data) } catch { /* ignore */ } }
      s.queue = s.queue.filter((x) => x.kind !== 'msg')
    } else {
      s.closeFns.push(fn as (code: number, reason: string) => void)
      if (s.closedInfo) { const info = s.closedInfo; try { (fn as (c: number, r: string) => void)(info.code, info.reason) } catch { /* ignore */ } }
    }
  }

  request<T = unknown>(method: string, params: Record<string, unknown> = {}, timeoutMs = 30_000): Promise<T> {
    if (!nativeHandler()) return Promise.reject(new TransportError('offline'))
    const id = 'r' + (++this.seqCounter)
    return new Promise<T>((resolve, reject) => {
      let done = false
      const finish = (fn: () => void) => { if (done) return; done = true; this.rpcs.delete(id); clearTimeout(timer); fn() }
      const timer = setTimeout(() => {
        finish(() => { try { void postNative({ type: 'transport.cancel', id }, 0).catch((e) => warnBackground('transport.cancel', e)) } catch { /* ignore */ } reject(new TransportError('timeout', method, undefined, true)) })
      }, timeoutMs)
      this.rpcs.set(id, { reject: (e) => finish(() => reject(e)) })
      ;(async () => {
        try {
          const reply = await postNative({ type: 'transport.rpc', id, method, params, timeout_ms: timeoutMs }, Math.max(timeoutMs + 1000, 1000))
          if (isBridgeErrorReply(reply)) parsePostError(reply)
          if (isRecord(reply)) {
            if (reply.ok === false) parsePostError(reply)
            if (reply.ok === true) { finish(() => resolve((reply.result ?? reply.data ?? null) as T)); return }
            if (reply.type === 'res') {
              if (reply.ok === true) finish(() => resolve((reply.result ?? null) as T))
              else finish(() => reject(toTransportError(reply)))
              return
            }
            finish(() => resolve((reply.result ?? reply) as T))
            return
          }
          finish(() => resolve(reply as T))
        } catch (e) {
          finish(() => reject(e instanceof TransportError ? e : new TransportError('unknown', e instanceof Error ? e.message : String(e))))
        }
      })()
    })
  }

  cancel(id: string): void {
    const p = this.rpcs.get(id)
    try { void postNative({ type: 'transport.cancel', id }, 0).catch((e) => warnBackground('transport.cancel', e)) } catch { /* ignore */ }
    if (p) p.reject(new TransportError('cancelled'))
  }

  sendBinary(bytes: Uint8Array): boolean {
    if (!nativeHandler()) return false
    try {
      void postNative({ type: 'transport.binary', data_base64: b64encode(bytes) }, 0).catch((e) => warnBackground('transport.binary', e))
      return true
    } catch { return false }
  }

  async http(path: string, init: TransportHttpInit = {}): Promise<TransportHttpResponse> {
    return this.openHttp(path, init)
  }

  async httpStream(path: string, init: TransportHttpInit, onChunk: (b: Uint8Array) => void, onProgress?: (bytes: number) => void): Promise<TransportHttpResponse> {
    return this.openHttp(path, init, onChunk, onProgress)
  }

  private async openHttp(path: string, init: TransportHttpInit, onChunk?: (b: Uint8Array) => void, onProgress?: (bytes: number) => void): Promise<TransportHttpResponse> {
    if (!nativeHandler()) throw new TransportError('offline')
    if (init.signal?.aborted) throw abortError()
    const id = 'h' + (++this.httpCounter)
    const method = (init.method ?? 'GET').toUpperCase()
    const body = await readBody(init)
    const headers = cleanHeaders(init.headers)
    const timeoutMs = init.timeoutMs ?? 30_000
    const auth = init.auth ?? 'session'
    return new Promise<TransportHttpResponse>((resolve, reject) => {
      const c: HttpCollector = {
        chunks: [], total: 0, status: 200, headers: {}, resolve, reject, onChunk, onProgress, done: false, signal: init.signal,
      }
      c.onAbort = () => {
        try { void postNative({ type: 'transport.http.cancel', id }, 0).catch((e) => warnBackground('transport.http.cancel', e)) } catch { /* ignore */ }
        this.finishHttp(id, null, abortError())
      }
      c.timeoutMs = timeoutMs
      c.armTimer = () => {
        if (c.done) return
        if (c.timer) clearTimeout(c.timer)
        c.timer = setTimeout(() => {
          try { void postNative({ type: 'transport.http.cancel', id }, 0).catch((e) => warnBackground('transport.http.cancel', e)) } catch { /* ignore */ }
          this.finishHttp(id, null, new TransportError('timeout', path, undefined, true))
        }, timeoutMs)
      }
      c.armTimer()
      if (init.signal) init.signal.addEventListener('abort', c.onAbort, { once: true })
      this.httpWaiters.set(id, c)
      ;(async () => {
        try {
          const reply = await postNative({
            type: 'transport.http.open', id, method, path,
            ...(headers ? { headers } : {}), auth,
            body_mode: body && body.length ? 'chunks' : 'none',
            ...(body && body.length ? { total_bytes: body.length } : {}),
            timeout_ms: timeoutMs,
          }, Math.max(timeoutMs + 1000, 1000))
          if (isBridgeErrorReply(reply) || (isRecord(reply) && reply.ok === false)) { parsePostError(reply); return }
          if (body && body.length) {
            const chunkSize = 64 * 1024
            let seq = 0
            for (let i = 0; i < body.length; i += chunkSize) {
              const part = body.subarray(i, i + chunkSize)
              await postNative({ type: 'transport.http.chunk', id, seq: seq++, data_base64: b64encode(part) }, 10_000)
              c.armTimer?.() // 上传大文件同样要续期：每个已发出的分块都算活动
            }
            await postNative({ type: 'transport.http.end', id }, 10_000)
            c.armTimer?.()
          }
          if (isRecord(reply) && (typeof reply.status === 'number' || typeof reply.body_base64 === 'string')) {
            const status = typeof reply.status === 'number' ? reply.status : 200
            const hs = headersRecord(reply.headers)
            const b = typeof reply.body_base64 === 'string' ? b64decode(reply.body_base64) : new Uint8Array(0)
            if (b.length) { try { onChunk?.(b) } catch { /* ignore */ }; onProgress?.(b.length) }
            this.finishHttp(id, makeResponse(status, hs, b))
          }
          // Else: response arrives via transport.http.data / transport.http.end pushes.
        } catch (e) {
          this.finishHttp(id, null, e instanceof TransportError ? e : new TransportError('unknown', e instanceof Error ? e.message : String(e)))
        }
      })()
    })
  }

  onEvent(fn: (e: EventFrame) => void): () => void {
    this.eventSubs.add(fn)
    return () => { this.eventSubs.delete(fn) }
  }

  onState(fn: (s: any) => void): () => void {
    this.stateSubs.add(fn)
    fn(this.statusCache.state)
    return () => { this.stateSubs.delete(fn) }
  }

  onHello(fn: (h: TransportHelloPayload) => void): () => void {
    this.helloSubs.add(fn)
    return () => { this.helloSubs.delete(fn) }
  }

  onSession(fn: (s: StoredSession | NativeSession | null) => void): () => void {
    this.sessionSubs.add(fn)
    fn(this.session)
    return () => { this.sessionSubs.delete(fn) }
  }

  status(): TransportStatus {
    return {
      mode: 'native',
      state: { ...this.statusCache.state },
      session: this.statusCache.session,
      viaRelay: this.statusCache.viaRelay,
      usesRelayHttp: this.statusCache.usesRelayHttp,
      httpBase: this.statusCache.httpBase,
    }
  }

  viaRelay(): boolean { return this.statusCache.viaRelay }
  usesRelayHttp(): boolean { return this.statusCache.usesRelayHttp }
  httpBase(): string {
    return this.statusCache.state.http_base || this.statusCache.httpBase || this.session?.base || ''
  }

  answeredBy(): 'mac' | 'phone' | 'computer' | null {
    const base = this.httpBase()
    let host = ''
    try { host = new URL(base).hostname.replace(/^\[|\]$/g, '').toLowerCase() } catch { return null }
    if (!(host === 'localhost' || host === '::1' || /^127\./.test(host))) return null
    const p = (globalThis as any).window?.__PAM_NATIVE__?.platform
    if (p === 'macos') return 'mac'
    if (p === 'android' || p === 'ios') return 'phone'
    return 'computer'
  }

  dropTicket(path: string): void { this.ticketCache.delete(path) }

  async ticketSrc(path: string, opts: { fresh?: boolean; retries?: number } = {}): Promise<string> {
    if (!path || !path.startsWith('/')) return path
    const now = Date.now()
    const hit = this.ticketCache.get(path)
    if (!opts.fresh && hit && hit.expiresAt > now) return hit.url
    if (opts.fresh) { this.ticketCache.delete(path); this.ticketInflight.delete(path) }
    const going = this.ticketInflight.get(path)
    if (going) return going
    const backoff = [300, 900, 2000]
    const tries = Math.max(0, Math.min(3, opts.retries ?? 0))
    const p = (async () => {
      for (let k = 0; ; k++) {
        const r = await this.mintTicket(path)
        if (r.ticket) {
          if (this.ticketCache.size > 64) this.ticketCache.clear()
          this.ticketCache.set(path, { url: r.url, expiresAt: Date.now() + Math.min(30_000, Math.max(5_000, (r.expiresIn - 8) * 1000)) })
          return r.url
        }
        if (k >= tries) return r.url
        await new Promise<void>((res) => { setTimeout(res, backoff[Math.min(k, backoff.length - 1)]) })
      }
    })().finally(() => { if (this.ticketInflight.get(path) === p) this.ticketInflight.delete(path) })
    this.ticketInflight.set(path, p)
    return p
  }

  private fallbackUrl(path: string): string {
    const base = this.httpBase().replace(/\/+$/, '')
    if (!base) return path
    try {
      const u = new URL(base + path)
      u.hash = ''
      u.searchParams.delete('access_token')
      return u.toString()
    } catch { return base + path }
  }

  private async mintTicket(path: string): Promise<{ url: string; ticket: string; expiresIn: number }> {
    try {
      const r = await this.request<{ ticket?: unknown; expires_in?: unknown }>('auth.url_ticket', { path }, 5000)
      const n = Number(r?.expires_in)
      const expiresIn = Number.isFinite(n) && n > 0 ? n : 60
      const ticket = typeof r?.ticket === 'string' ? r.ticket : ''
      if (ticket) {
        const base = this.httpBase().replace(/\/+$/, '')
        const u = new URL((base || 'https://invalid.local') + path)
        u.hash = ''
        u.searchParams.delete('access_token')
        u.searchParams.set('ticket', ticket)
        if (!base) return { url: path + (path.includes('?') ? '&' : '?') + 'ticket=' + encodeURIComponent(ticket), ticket, expiresIn }
        return { url: u.toString(), ticket, expiresIn }
      }
    } catch { /* old Core / offline: fallback tokenless URL (native adds auth header) */ }
    return { url: this.fallbackUrl(path), ticket: '', expiresIn: 0 }
  }

  bulkRoute(path: string, _size = -1): { url: string; direct: boolean; conn?: boolean } {
    void _size
    return { url: this.httpBase().replace(/\/+$/, '') + path, direct: false }
  }

  async deleteUpload(uploadId: string): Promise<boolean> {
    const id = encodeURIComponent(String(uploadId || '').trim())
    if (!id) return false
    try {
      const r = await this.http(`/v1/uploads/${id}`, { method: 'DELETE' })
      return (r.status >= 200 && r.status < 300) || r.status === 404
    } catch (e) {
      console.warn('[pam] Upload cancellation failed:', e)
      return false
    }
  }

  openWs(path: string, protocols: string[] = []): Promise<TransportWsHandle> {
    const h = nativeHandler()
    if (!h) return Promise.reject(new TransportError('offline'))
    const id = 'w' + (++this.wsCounter)
    const state: WsState = { id, queue: [], msgFns: [], closeFns: [], opned: false, closed: false }
    this.ws.set(id, state)
    const handle: TransportWsHandle = {
      send: (data) => {
        const bytes = typeof data === 'string' ? enc.encode(data) : data
        try { void postNative({ type: 'transport.ws.send', id, data_base64: b64encode(bytes), text: typeof data === 'string' }, 0).catch((e) => warnBackground('transport.ws.send', e)) } catch { /* ignore */ }
      },
      close: (code = 1000, reason = '') => {
        try { void postNative({ type: 'transport.ws.close', id, code, reason }, 0).catch((e) => warnBackground('transport.ws.close', e)) } catch { /* ignore */ }
        this.finishWs(state, code, reason)
        this.ws.delete(id)
      },
      onMessage: (fn) => { this.listenWs(state, 'msg', fn) },
      onClose: (fn) => {
        this.listenWs(state, 'close', fn)
        if (state.closed) this.ws.delete(id)
      },
    }
    return new Promise<TransportWsHandle>((resolve, reject) => {
      state.openWait = { resolve: () => resolve(handle), reject }
      void postNative({ type: 'transport.ws.open', id, path, ...(protocols.length ? { protocols } : {}) }, 10_000)
        .then((reply) => {
          if (isBridgeErrorReply(reply) || (isRecord(reply) && reply.ok === false)) this.finishWs(state, 1006, 'open_failed')
        })
        .catch(() => this.finishWs(state, 1006, 'offline'))
    })
  }

  // Auth helpers implementing contract transport.auth.*.
  authLogin(o: NativeAuthLoginInput, timeoutMs?: number) { return nativeAuthLogin(o, timeoutMs) }
  authDevice(o: NativeAuthDeviceInput, timeoutMs?: number) { return nativeAuthDevice(o, timeoutMs) }
  authRefresh(timeoutMs?: number) { return nativeAuthRefresh(timeoutMs) }
  authJoin(o: NativeAuthJoinInput, timeoutMs?: number) { return nativeAuthJoin(o, timeoutMs) }
  authCancel(id?: string) { nativeAuthCancel(id) }
}

export const isNativeTransportSupported = (): boolean => isNative() && isTransportDescriptor((globalThis as any).window?.__PAM_NATIVE__?.transport)
