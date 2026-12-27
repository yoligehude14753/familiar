// Native Contract v1 transport for Windows / Linux Electron main.
// Owns the single WebSocket / Noise connection, access-token rotation (HTTP refresh + Noise 4401 refresh_token/device_secret
// fallback), route selection, relay HTTP/WS tunnelling, RPC multiplexing, file transfer streams and session/logout purge.
// No Electron import: safeStorage codec, fetch and WebSocket are injectable for deterministic Node tests.
import { randomBytes } from 'node:crypto'
import * as fs from 'node:fs'
import * as path from 'node:path'
import { writePrivateJson } from '../private-json'
import {
  Codec, StoredSession, clearSessionFiles, readSession, writeDeviceSecret, readDeviceSecret,
  clearDeviceSecretFile, writeSession,
} from '../session-store'
import {
  AUTH_CLOSE_CODES, AUTH_ERROR_CODES, BridgeReply, NativeSessionPayload, NodePlatform, TRANSPORT_PROTOCOL,
  TransportClearAck, TransportError, TransportEventFrame, TransportHelloPayload, TransportHttpOpen, TransportHttpPush,
  TransportStatePayload, TransportStateName, TransportStatusPayload, TransportWsPush, decodeBase64, encodeBase64,
  errorEnvelope, isAuthErrorCode, isNativeSession, isRecord, isRelativeRequestPath, isTerminalLinkErrorCode, linkErrorForCode,
  mapHttpErrorCode, normalizeNativeSession, optionalElectron, toPublicSession,
} from './contract'
import { NoiseSocket, NoiseTunnel, PIN_MISMATCH, b64u } from './noise'
import {
  buildRequestHeaders, isConfiguredLocalCore, isLoopbackUrl, isRelayUrl, noiseUrlFor, relayCandidates, requestUrl,
  routeOrder, routeTier, trimBase, wsUrlFor,
} from './route'

type WebContentsLike = { send?(channel: string, ...args: unknown[]): void; executeJavaScript?(code: string): Promise<unknown> }
type FetchLike = (url: string, init?: Record<string, unknown>) => Promise<any>
type WebSocketFactory = new (url: string, protocols?: string | string[]) => any

export interface NativeCoreTransportOptions {
  platform: NodePlatform
  userData: string
  getWebContents: () => WebContentsLike | null
  onSession: (session: NativeSessionPayload | null, reason: 'refresh' | 'login' | 'join' | 'device') => void
  onState: (state: TransportStatePayload) => void
  onHello: (hello: TransportHelloPayload) => void
  onEvent: (event: TransportEventFrame) => void
  /** HTTP / WS response pushes (bridge/main forwards them to window.pamNative.onTransportHttp / onTransportWs). */
  onHttpPush?: (push: TransportHttpPush) => void
  onWsPush?: (push: TransportWsPush) => void
  /** Test seams / local Core auth (production main passes pamLocalHeaders). */
  fetch?: FetchLike
  WebSocket?: WebSocketFactory
  codec?: Codec
  localCoreUrl?: string
  localCoreHeaders?: () => Record<string, string>
  localAuthToken?: string
  displayName?: () => string
  build?: string
  now?: () => number
  connectTimeoutMs?: number
  requestTimeoutMs?: number
}

interface PendingRpc {
  resolve: (v: unknown) => void
  reject: (e: Error) => void
  timer: NodeJS.Timeout
  method: string
}

interface HttpStreamState {
  req: TransportHttpOpen
  chunks: Map<number, Buffer>
  nextSeq: number
  total: number
  started: boolean
  finished: boolean
  cancelled: boolean
  controller?: AbortController
  tunnelCancel?: () => void
  responseStarted: boolean
  sentSeq: number
}

interface WsStreamState {
  socket: any
  tunnelHandle?: { send(d: string | Uint8Array): void; close(): void }
  opened: boolean
  closed: boolean
}

interface InvokeFrame {
  id: string
  command: string
  params?: Record<string, unknown>
  timeout_ms?: number
}

interface InvokeHandler {
  onInvoke?: (frame: InvokeFrame) => Promise<{ ok: boolean; result?: unknown; error?: { code: string; message?: string } }>
  onCancel?: (id: string) => void
}

const SESSION_FILE = 'native-session.json'
const DEVICE_SECRET_FILE = 'device-secret.json'
const NODE_FILE = 'node.json'
const REPLAY_BUFFER = 1024
const HTTP_CHUNK = 64 * 1024

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => {
    const t = setTimeout(resolve, Math.max(0, ms))
    if (typeof (t as NodeJS.Timeout).unref === 'function') (t as NodeJS.Timeout).unref()
  })
}

function asBytes(data: unknown): Buffer {
  if (Buffer.isBuffer(data)) return data
  if (data instanceof Uint8Array) return Buffer.from(data)
  if (data instanceof ArrayBuffer) return Buffer.from(new Uint8Array(data))
  if (ArrayBuffer.isView(data)) return Buffer.from(data.buffer, data.byteOffset, data.byteLength)
  if (typeof data === 'string') return Buffer.from(data, 'utf8')
  return Buffer.alloc(0)
}

function frameDataToString(data: unknown): string {
  if (typeof data === 'string') return data
  return asBytes(data).toString('utf8')
}

function headersRecord(headers: unknown): Record<string, string> {
  const out: Record<string, string> = {}
  if (!headers) return out
  if (typeof (headers as { forEach?: unknown }).forEach === 'function' && !Array.isArray(headers)) {
    ;(headers as { forEach: (fn: (v: string, k: string) => void) => void }).forEach((v, k) => { out[String(k)] = String(v) })
    return out
  }
  if (Array.isArray(headers)) {
    for (const pair of headers) if (Array.isArray(pair) && pair.length >= 2) out[String(pair[0])] = String(pair[1])
    return out
  }
  if (typeof headers === 'object') {
    for (const [k, v] of Object.entries(headers as Record<string, unknown>)) if (v != null) out[k] = String(v)
  }
  return out
}

function normalizeEventFrame(f: Record<string, unknown>, now: number): TransportEventFrame | null {
  const event = typeof f.event === 'string' ? f.event : ''
  if (!event) return null
  const payload = isRecord(f.payload) ? f.payload : {}
  const seq = typeof f.seq === 'number' && Number.isFinite(f.seq) ? f.seq : 0
  const ts = typeof f.ts_ms === 'number' && Number.isFinite(f.ts_ms) ? f.ts_ms
    : (typeof f.ts === 'number' && Number.isFinite(f.ts) ? f.ts : now)
  return { event, payload, seq, ts_ms: ts }
}

function mapErrorState(code: string | undefined): TransportStatePayload['error'] {
  return linkErrorForCode(code)
}

export class NativeCoreTransport {
  static readonly protocol = TRANSPORT_PROTOCOL

  private readonly opts: NativeCoreTransportOptions
  private generation = 0
  private statusCurrent: TransportStatusPayload
  private stateSeq = 0
  private session: NativeSessionPayload | null = null
  private internalSession: { refresh_token?: string; device_secret?: string } = {}
  private ws: any = null
  private noise: NoiseSocket | null = null
  private tunnel: NoiseTunnel | null = null
  private via = ''
  private viaRelay = false
  private usesRelayHttp = false
  private stopped = true
  private startOpts: { lastSeq?: number; role?: 'control' | 'reader' } = {}
  private pending = new Map<string, PendingRpc>()
  private httpStreams = new Map<string, HttpStreamState>()
  private wsStreams = new Map<string, WsStreamState>()
  private eventBuffer: TransportEventFrame[] = []
  private seenSeqs = new Set<number>()
  private seenSeqOrder: number[] = []
  private lastEventSeq = 0
  private eventCoreId = ''
  private refreshing: Promise<NativeSessionPayload> | null = null
  private refreshAbort: AbortController | null = null
  private lastPersistOk = true
  private reconnectTimer: NodeJS.Timeout | null = null
  private heartbeatTimer: NodeJS.Timeout | null = null
  private invokeHandler: InvokeHandler = {}
  private stateListeners = new Set<(s: TransportStatePayload) => void>()
  private authAbort = new Map<string, AbortController>()
  private refreshRetriedError = false
  private readonly fetchFn: FetchLike
  private readonly WebSocketCtor: WebSocketFactory | undefined
  private readonly now: () => number

  constructor(o: NativeCoreTransportOptions) {
    this.opts = o
    this.now = o.now ?? Date.now
    this.fetchFn = o.fetch ?? ((url: string, init?: Record<string, unknown>) => (globalThis.fetch as unknown as FetchLike)(url, init))
    this.WebSocketCtor = o.WebSocket ?? (globalThis as { WebSocket?: WebSocketFactory }).WebSocket
    this.statusCurrent = {
      state: 'idle',
      via_relay: false,
      uses_relay_http: false,
      http_base: '',
      seq: 0,
    }
  }

  // ------------------------------------------------------------------ persistence / identity
  private userFile(name: string): string {
    return path.join(this.opts.userData, name)
  }

  private dynamicCodec(): Codec {
    if (this.opts.codec) return this.opts.codec
    try {
      const electron = optionalElectron() as { safeStorage?: { isEncryptionAvailable(): boolean; encryptString(s: string): Buffer; decryptString(b: Buffer): string } }
      const safe = electron?.safeStorage
      if (safe && typeof safe.isEncryptionAvailable === 'function' && typeof safe.encryptString === 'function') {
        return {
          available: () => safe.isEncryptionAvailable(),
          encrypt: (s) => safe.encryptString(s),
          decrypt: (b) => safe.decryptString(b),
        }
      }
    } catch { /* plain Node tests: private 0600 file without OS keychain */ }
    return {
      available: () => false,
      encrypt: (s) => Buffer.from(s, 'utf8'),
      decrypt: (b) => b.toString('utf8'),
    }
  }

  private persist(): { ok: true } | { ok: false; error: string } {
    if (!this.session) return { ok: true }
    try {
      const codec = this.dynamicCodec()
      const record = { ...this.session, ...(this.internalSession.refresh_token ? { refresh_token: this.internalSession.refresh_token } : {}), ...(this.internalSession.device_secret ? { device_secret: this.internalSession.device_secret } : {}) }
      writeSession(this.userFile(SESSION_FILE), record, codec)
      if (this.internalSession.device_secret) writeDeviceSecret(this.userFile(DEVICE_SECRET_FILE), this.internalSession.device_secret, codec)
      this.lastPersistOk = true
      this.cleanLegacySessionSecrets()
      return { ok: true }
    } catch (e) {
      const message = e instanceof Error ? e.message : String(e)
      console.warn('[pam-transport] persist session failed:', message)
      this.lastPersistOk = false
      return { ok: false, error: message }
    }
  }

  /** One-time upgrade path: pre-Contract-v1 shells stored refresh_token / device_secret in session.json. */
  private cleanLegacySessionSecrets(): void {
    try {
      const codec = this.dynamicCodec()
      const rec = readSession(this.userFile('session.json'), codec) as Record<string, unknown> | null
      if (!rec || (!('refresh_token' in rec) && !('device_secret' in rec))) return
      const clean = { ...rec }
      delete clean.refresh_token
      delete clean.device_secret
      writeSession(this.userFile('session.json'), clean as StoredSession, codec)
    } catch { /* best effort migration cleanup */ }
  }

  private legacyCredentials(expected?: NativeSessionPayload | null): { refresh_token?: string; device_secret?: string } {
    try {
      const codec = this.dynamicCodec()
      const rec = readSession(this.userFile('session.json'), codec) as Record<string, unknown> | null
      if (!rec) {
        const secret = readDeviceSecret(this.userFile(DEVICE_SECRET_FILE), codec)
        return secret ? { device_secret: secret } : {}
      }
      const base = typeof rec.base === 'string' ? trimBase(rec.base) : ''
      const node = typeof rec.node_id === 'string' ? rec.node_id : ''
      const host = typeof rec.host_id === 'string' ? rec.host_id : ''
      if (expected) {
        const baseOk = !base || base === trimBase(expected.base)
        const nodeOk = !node || node === expected.node_id || (!!host && host.toLowerCase() === (expected.host_id ?? '').toLowerCase())
        if (!baseOk || !nodeOk) return {}
      }
      const refresh = typeof rec.refresh_token === 'string' && rec.refresh_token ? rec.refresh_token : undefined
      let secret = typeof rec.device_secret === 'string' && rec.device_secret ? rec.device_secret : undefined
      if (!secret) secret = readDeviceSecret(this.userFile(DEVICE_SECRET_FILE), codec) ?? undefined
      return {
        ...(refresh ? { refresh_token: refresh } : {}),
        ...(secret ? { device_secret: secret } : {}),
      }
    } catch {
      return {}
    }
  }

  private loadPersisted(): { session: NativeSessionPayload | null; refresh_token?: string; device_secret?: string } {
    try {
      const codec = this.dynamicCodec()
      let record = readSession(this.userFile(SESSION_FILE), codec) as Record<string, unknown> | null
      if (!record) {
        // Upgrade path: pre-Contract-v1 shells kept the session (and optionally device_secret) in session.json.
        const legacy = readSession(this.userFile('session.json'), codec) as Record<string, unknown> | null
        if (legacy && typeof legacy.base === 'string' && typeof legacy.node_id === 'string' && typeof legacy.access_token === 'string') {
          record = legacy
        }
      }
      if (!record) return { session: null }
      const base = typeof record.base === 'string' ? record.base : ''
      const node = typeof record.node_id === 'string' ? record.node_id : ''
      const access = typeof record.access_token === 'string' ? record.access_token : ''
      if (!base || !node || !access) return { session: null }
      const refresh = typeof record.refresh_token === 'string' && record.refresh_token ? record.refresh_token : undefined
      let secret = typeof record.device_secret === 'string' && record.device_secret ? record.device_secret : undefined
      if (!secret) secret = readDeviceSecret(this.userFile(DEVICE_SECRET_FILE), codec) ?? undefined
      return { session: normalizeNativeSession(record), refresh_token: refresh, device_secret: secret }
    } catch {
      return { session: null }
    }
  }

  resolveNodeId(): string {
    const persisted = this.loadPersisted()
    if (persisted.session?.node_id) return persisted.session.node_id
    try {
      const nodeFile = this.userFile(NODE_FILE)
      if (fs.existsSync(nodeFile)) {
        const raw = JSON.parse(fs.readFileSync(nodeFile, 'utf8')) as { node_id?: unknown }
        if (typeof raw.node_id === 'string' && raw.node_id) return raw.node_id
      }
    } catch { /* generate below */ }
    const prefix = this.opts.platform === 'linux' ? 'linux' : 'win'
    const id = `${prefix}-${randomBytes(6).toString('hex')}`
    try { writePrivateJson(this.userFile(NODE_FILE), { node_id: id }) } catch { /* best effort */ }
    return id
  }

  private displayName(): string {
    return this.opts.displayName?.() ?? ''
  }

  private localCoreHeaders(): Record<string, string> {
    if (this.opts.localCoreHeaders) return this.opts.localCoreHeaders()
    if (this.opts.localAuthToken) return { 'X-Pam-Local': this.opts.localAuthToken }
    return {}
  }

  private accessToken(): string | undefined {
    return this.session?.access_token
  }

  private setInternalSession(session: NativeSessionPayload, refreshToken?: string, deviceSecret?: string): NativeSessionPayload {
    this.replaceInternalSession(session, refreshToken, deviceSecret)
    this.persist()
    return this.session!
  }

  private replaceInternalSession(session: NativeSessionPayload, refreshToken?: string, deviceSecret?: string): void {
    this.session = toPublicSession(session)
    this.internalSession = {
      ...(refreshToken !== undefined ? { refresh_token: refreshToken } : (this.internalSession.refresh_token ? { refresh_token: this.internalSession.refresh_token } : {})),
      ...(deviceSecret !== undefined ? { device_secret: deviceSecret } : (this.internalSession.device_secret ? { device_secret: this.internalSession.device_secret } : {})),
    }
  }

  // ------------------------------------------------------------------ state
  private emitState(patch: Partial<TransportStatePayload> & { state: TransportStateName }): void {
    const next: TransportStatePayload = {
      ...this.statusCurrent,
      via_relay: this.viaRelay,
      uses_relay_http: this.usesRelayHttp,
      http_base: this.httpBase(),
      ...patch,
      seq: ++this.stateSeq,
    }
    this.statusCurrent = next
    try { this.opts.onState({ ...next }) } catch { /* listener errors never break transport */ }
    for (const fn of this.stateListeners) {
      try { fn({ ...next }) } catch { /* ignore */ }
    }
  }

  onStateChange(fn: (s: TransportStatePayload) => void): () => void {
    this.stateListeners.add(fn)
    return () => { this.stateListeners.delete(fn) }
  }

  status(): TransportStatusPayload {
    return { ...this.statusCurrent, seq: this.stateSeq }
  }

  httpBase(): string {
    if (this.via) return this.via
    if (this.statusCurrent.state === 'idle') return ''
    return this.session?.base ?? ''
  }

  private pushHttp(push: TransportHttpPush): void {
    try { this.opts.onHttpPush?.(push) } catch { /* ignore */ }
  }

  private pushWs(push: TransportWsPush): void {
    try { this.opts.onWsPush?.(push) } catch { /* ignore */ }
  }

  // ------------------------------------------------------------------ start / stop / connect
  async start(session: NativeSessionPayload, opts: { lastSeq?: number; role?: 'control' | 'reader' } = {}): Promise<{ generation: number; session: NativeSessionPayload; state: TransportStatePayload }> {
    if (!isNativeSession(session)) throw new TransportError('invalid_session', 'session must contain base, node_id and access_token')
    const generation = ++this.generation
    this.teardown(false)
    this.stopped = false
    this.refreshRetriedError = false
    this.startOpts = { ...(opts.lastSeq !== undefined ? { lastSeq: opts.lastSeq } : {}), ...(opts.role ? { role: opts.role } : {}) }
    const previous = this.session
    const stored = this.loadPersisted()
    const incoming: Record<string, unknown> = { ...session }
    const refreshFromWire = typeof incoming.refresh_token === 'string' && incoming.refresh_token ? incoming.refresh_token : undefined
    const secretFromWire = typeof incoming.device_secret === 'string' && incoming.device_secret ? incoming.device_secret : undefined
    const sameIdentity = !!previous && previous.node_id === session.node_id && trimBase(previous.base) === trimBase(session.base)
    if (!sameIdentity && this.eventCoreId && (session.host_id || session.base) && this.eventCoreId !== (session.host_id || trimBase(session.base))) {
      this.clearEventBuffer()
    }
    const inherited = stored.session && stored.session.node_id === session.node_id && (trimBase(stored.session.base) === trimBase(session.base) || stored.session.host_id === session.host_id)
    const legacy = refreshFromWire && secretFromWire ? {} : this.legacyCredentials(session)
    const refresh = refreshFromWire ?? (inherited ? stored.refresh_token : undefined) ?? legacy.refresh_token
    const secret = secretFromWire ?? (inherited ? stored.device_secret : undefined) ?? legacy.device_secret
    this.setInternalSession(session, refresh, secret)
    if ((legacy.refresh_token || legacy.device_secret) && this.lastPersistOk) this.cleanLegacySessionSecrets()
    this.via = trimBase(session.base)
    this.viaRelay = isRelayUrl(session.base)
    this.usesRelayHttp = this.viaRelay
    this.emitState({ state: 'connecting', via: this.via, http_base: this.via, error: undefined, fails: 0, retryIn: undefined })

    try {
      await this.connectWithRoutes(generation, opts)
    } catch (e) {
      if (generation !== this.generation || this.stopped) throw new TransportError('cancelled')
      const err = e instanceof TransportError ? e : new TransportError('offline', e instanceof Error ? e.message : String(e))
      const linkErr = mapErrorState(err.code)
      this.emitState({ state: 'reconnecting', error: linkErr })
      // Auth failures on connect get one native refresh + reconnect attempt (native is the only refresher).
      if (isAuthErrorCode(err.code) && !this.refreshRetriedError && this.internalSession.refresh_token) {
        this.refreshRetriedError = true
        try {
          await this.refreshSession()
          if (generation !== this.generation || this.stopped) throw new TransportError('cancelled')
          await this.connectWithRoutes(generation, opts)
        } catch (e2) {
          if (generation !== this.generation || this.stopped) throw new TransportError('cancelled')
          const err2 = e2 instanceof TransportError ? e2 : new TransportError('offline', e2 instanceof Error ? e2.message : String(e2))
          this.emitState({ state: 'reconnecting', error: mapErrorState(err2.code) })
          if (!isTerminalLinkErrorCode(err2.code)) this.scheduleReconnect(generation, 1000)
          throw err2
        }
      } else {
        if (!isTerminalLinkErrorCode(err.code)) this.scheduleReconnect(generation, 1000)
        throw err
      }
    }
    if (generation !== this.generation || this.stopped) throw new TransportError('cancelled')
    return { generation, session: toPublicSession(this.session!), state: this.status() }
  }

  async stop(reason: 'logout' | 'rebind' | 'user' = 'user'): Promise<{ generation: number }> {
    const generation = ++this.generation
    void reason
    this.teardown(true)
    this.stopped = true
    this.via = ''
    this.viaRelay = false
    this.usesRelayHttp = false
    this.emitState({ state: 'idle', via_relay: false, uses_relay_http: false, http_base: '', error: undefined })
    return { generation }
  }

  stopSync(reason: 'logout' | 'rebind' | 'user' = 'user'): number {
    const generation = ++this.generation
    void reason
    this.teardown(true)
    this.stopped = true
    this.via = ''
    this.viaRelay = false
    this.usesRelayHttp = false
    this.emitState({ state: 'idle', via_relay: false, uses_relay_http: false, http_base: '', error: undefined })
    return generation
  }

  private teardown(failPending: boolean): void {
    if (this.reconnectTimer) { clearTimeout(this.reconnectTimer); this.reconnectTimer = null }
    if (this.heartbeatTimer) { clearInterval(this.heartbeatTimer); this.heartbeatTimer = null }
    for (const [, p] of this.pending) {
      clearTimeout(p.timer)
      if (failPending) p.reject(new TransportError('cancelled', p.method))
    }
    this.pending.clear()
    this.refreshing = null
    if (this.refreshAbort) {
      try { this.refreshAbort.abort() } catch { /* ignore */ }
      this.refreshAbort = null
    }
    const ws = this.ws
    this.ws = null
    this.noise = null
    if (ws) {
      try { ws.close(1000) } catch { /* already closed */ }
    }
    if (this.tunnel) {
      try { this.tunnel.fail() } catch { /* ignore */ }
      this.tunnel = null
    }
    for (const [, state] of this.httpStreams) {
      state.cancelled = true
      state.finished = true
      try { state.controller?.abort() } catch { /* ignore */ }
    }
    this.httpStreams.clear()
    for (const [, s] of this.wsStreams) {
      s.closed = true
      try { s.socket?.close?.() } catch { /* ignore */ }
      try { s.tunnelHandle?.close?.() } catch { /* ignore */ }
    }
    this.wsStreams.clear()
    for (const ctrl of this.authAbort.values()) {
      try { ctrl.abort() } catch { /* ignore */ }
    }
    this.authAbort.clear()
  }

  private clearEventBuffer(): void {
    this.eventBuffer = []
    this.seenSeqs.clear()
    this.seenSeqOrder = []
    this.lastEventSeq = 0
  }

  private async connectWithRoutes(generation: number, opts: { lastSeq?: number; role?: 'control' | 'reader' }): Promise<void> {
    const session = this.session
    if (!session) throw new TransportError('invalid_session')
    const routes = routeOrder(session)
    if (!routes.length) throw new TransportError('offline', 'no route')
    let lastErr: TransportError | null = null
    for (const route of routes) {
      if (generation !== this.generation || this.stopped) throw new TransportError('cancelled')
      try {
        await this.connectRoute(generation, route.url, route.core_pub, route.relay, opts)
        return
      } catch (e) {
        const err = e instanceof TransportError ? e : new TransportError('offline', e instanceof Error ? e.message : String(e))
        if (err.code === 'cancelled') throw err
        lastErr = err
      }
    }
    throw lastErr ?? new TransportError('offline', 'no reachable route')
  }

  private openSocketForRoute(url: string, corePub: string | undefined): { ws: any; noise: NoiseSocket | null } {
    const pin = corePub ?? this.session?.core_pub
    if (pin) {
      if (!this.WebSocketCtor) throw new TransportError('offline', 'WebSocket unavailable')
      const noise = new NoiseSocket(noiseUrlFor(url), b64u(pin), { WebSocket: this.WebSocketCtor })
      return { ws: noise, noise }
    }
    if (isRelayUrl(url)) throw new TransportError('pin_mismatch', 'relay route requires core_pub')
    if (!this.WebSocketCtor) throw new TransportError('offline', 'WebSocket unavailable')
    return { ws: new this.WebSocketCtor(wsUrlFor(url, '/v1/ws')), noise: null }
  }

  private async connectRoute(generation: number, routeUrl: string, corePub: string | undefined, relay: boolean, opts: { lastSeq?: number; role?: 'control' | 'reader' }): Promise<void> {
    const session = this.session!
    const { ws, noise } = this.openSocketForRoute(routeUrl, corePub)
    const connectTimeout = this.opts.connectTimeoutMs ?? 8000
    return new Promise<void>((resolve, reject) => {
      let done = false
      let helloTimer: NodeJS.Timeout | null = null
      const cleanupAttempt = () => {
        if (helloTimer) { clearTimeout(helloTimer); helloTimer = null }
        if (done) return
        done = true
        try { ws.close?.(1000) } catch { /* ignore */ }
      }
      const fail = (code: string, raw?: string) => {
        if (done) return
        cleanupAttempt()
        reject(new TransportError(code, raw))
      }
      helloTimer = setTimeout(() => fail('timeout', 'hello timeout'), connectTimeout)
      ws.onopen = () => {
        if (done || generation !== this.generation || this.stopped) { fail('cancelled'); return }
        try {
          const hello: Record<string, unknown> = {
            type: 'hello',
            stream_modes: ['v2'],
            connection_role: opts.role === 'control' ? 'control' : 'reader',
            access_token: session.access_token,
            node_id: session.node_id,
            platform: this.opts.platform,
            last_seq: opts.lastSeq ?? this.lastEventSeq,
            proto: TRANSPORT_PROTOCOL,
            route: isRelayUrl(routeUrl) ? 'relay' : undefined,
          }
          if (session.host_id) hello.bound = session.host_id
          if (this.opts.build) hello.build = this.opts.build
          // epoch / last_seq are intentionally supported when the caller supplies them.
          ws.send(JSON.stringify(hello))
        } catch (e) {
          fail('offline', e instanceof Error ? e.message : String(e))
        }
      }
      ws.onmessage = (m: { data: unknown }) => {
        if (done) return
        let f: any
        try { f = JSON.parse(frameDataToString(m.data)) } catch { return }
        if (!f || typeof f !== 'object') return
        if (f.type === 'hello_ok') {
          const expectedHost = typeof session.host_id === 'string' ? session.host_id : ''
          const gotHost = typeof f.host_id === 'string' ? f.host_id : ''
          if (expectedHost && gotHost && expectedHost.toLowerCase() !== gotHost.toLowerCase()) {
            fail('wrong_core', `host_id mismatch: ${gotHost}`)
            return
          }
          const expectedPub = typeof session.core_pub === 'string' ? session.core_pub : ''
          const gotPub = typeof f.core_pub === 'string' ? f.core_pub : ''
          if (expectedPub && gotPub && expectedPub !== gotPub) {
            fail('wrong_core', 'core_pub mismatch')
            return
          }
          if (helloTimer) { clearTimeout(helloTimer); helloTimer = null }
          done = true
          this.adoptConnectedSocket(generation, routeUrl, relay, ws, noise, f, opts)
          resolve()
          return
        }
        if (f.type === 'error') {
          const code = String(f.error?.code ?? f.code ?? 'unauthorized')
          fail(code, typeof f.error?.message === 'string' ? f.error.message : undefined)
          return
        }
      }
      ws.onclose = (ev: { code?: number }) => {
        if (done) return
        const code = Number(ev?.code ?? 0)
        if (code === 4401 || code === 4001 || code === 1008) fail('unauthorized', `closed ${code}`)
        else if (code === 4412) fail('wrong_core', `closed ${code}`)
        else if (code === 4426) fail('client_too_old', `closed ${code}`)
        else if (code === 4403) fail('lan_only', `closed ${code}`)
        else if (code === PIN_MISMATCH) fail('pin_mismatch', `closed ${code}`)
        else fail('offline', `closed ${code}`)
      }
      ws.onerror = () => fail('offline', 'websocket error')
    })
  }

  private adoptConnectedSocket(generation: number, routeUrl: string, relay: boolean, ws: any, noise: NoiseSocket | null, helloOk: any, opts: { lastSeq?: number; role?: 'control' | 'reader' }): void {
    this.ws = ws
    this.noise = noise
    this.tunnel = noise ? new NoiseTunnel(noise) : null
    this.via = trimBase(routeUrl)
    this.viaRelay = relay || isRelayUrl(routeUrl)
    this.usesRelayHttp = this.viaRelay
    const coreId = String(helloOk.core_id ?? this.eventCoreId ?? this.session?.host_id ?? '')
    if (coreId && this.eventCoreId && coreId !== this.eventCoreId) this.clearEventBuffer()
    if (coreId) this.eventCoreId = coreId
    if (this.session && Array.isArray(helloOk.roster) && helloOk.roster.length) {
      const roster = helloOk.roster.filter(isRecord).map((r: any) => ({
        core_id: String(r.core_id ?? ''), url: String(r.url ?? ''), priority: Number(r.priority) || 0,
        ...(typeof r.kind === 'string' ? { kind: r.kind } : {}),
      }))
      this.session = { ...this.session, roster }
      this.persist()
    }
    const role = typeof helloOk.role === 'string' ? helloOk.role : undefined
    const local = role === 'local' || helloOk.role === 'local'
    // Replay buffered events after the last delivered seq (gap → resync flag on hello).
    const explicitLastSeq = opts.lastSeq !== undefined && opts.lastSeq !== null
    const lastSeqInput = explicitLastSeq ? Number(opts.lastSeq) : this.lastEventSeq
    let resync = helloOk.reset === true || helloOk.resync === true
    const replay: TransportEventFrame[] = []
    if (explicitLastSeq && lastSeqInput > 0) {
      if (!this.eventBuffer.length) {
        resync = true
      } else {
        const firstAfter = this.eventBuffer.find((e) => e.seq > lastSeqInput)
        if (firstAfter && firstAfter.seq > lastSeqInput + 1) resync = true
        for (const e of this.eventBuffer) if (e.seq > lastSeqInput) replay.push(e)
      }
    }
    const helloPassthrough = [
      'role', 'host_id', 'disk', 'deps', 'voice', 'soul', 'modules', 'status', 'active_streams', 'roster',
      'proto', 'reset', 'epoch',
    ] as const
    const passthrough: Partial<TransportHelloPayload> = {}
    for (const key of helloPassthrough) {
      if (helloOk[key] !== undefined) (passthrough as Record<string, unknown>)[key] = helloOk[key]
    }
    const helloFrame: TransportHelloPayload = {
      ...passthrough,
      coreId,
      seq: typeof helloOk.seq === 'number' ? helloOk.seq : this.lastEventSeq,
      last_seq: lastSeqInput,
      ...(resync ? { resync: true } : {}),
      ...(isRecord(helloOk.client_config) ? { client_config: helloOk.client_config } : {}),
      ...(typeof helloOk.naming_asked === 'boolean' ? { naming_asked: helloOk.naming_asked } : {}),
      ...(typeof helloOk.credential_masking === 'boolean' ? { credential_masking: helloOk.credential_masking } : {}),
      ...(helloOk.restarting === 'soon' || helloOk.restarting === 'now' ? { restarting: helloOk.restarting } : {}),
      ...(typeof helloOk.now_ms === 'number' ? { now_ms: helloOk.now_ms } : {}),
      ...(typeof helloOk.started_at === 'number' ? { started_at: helloOk.started_at } : {}),
      ...(typeof helloOk.platform === 'string' ? { platform: helloOk.platform } : {}),
    }
    this.emitState({
      state: local ? 'local' : 'connected',
      coreId: coreId || undefined,
      via: this.via,
      via_relay: this.viaRelay,
      uses_relay_http: this.usesRelayHttp,
      http_base: this.via,
      role,
      error: undefined,
      fails: 0,
      retryIn: undefined,
      restarting: helloOk.restarting === 'soon' || helloOk.restarting === 'now' ? helloOk.restarting : undefined,
      ...(typeof helloOk.naming_asked === 'boolean' ? { namingAsked: helloOk.naming_asked } : {}),
      ...(typeof helloOk.credential_masking === 'boolean' ? { credentialMasking: helloOk.credential_masking } : {}),
    })
    try { this.opts.onHello(helloFrame) } catch { /* ignore */ }
    for (const frame of replay) {
      try { this.opts.onEvent({ ...frame }) } catch { /* ignore */ }
    }
    this.installSocketHandlers(generation, ws)
    this.startHeartbeat(generation)
  }

  private installSocketHandlers(generation: number, ws: any): void {
    ws.onmessage = (m: { data: unknown }) => {
      if (ws !== this.ws || generation !== this.generation) return
      let f: any
      try { f = JSON.parse(frameDataToString(m.data)) } catch { return }
      if (!f || typeof f !== 'object') return
      this.onSocketFrame(generation, f)
    }
    ws.onclose = (ev: { code?: number; reason?: string }) => {
      if (ws !== this.ws || generation !== this.generation) return
      this.handleSocketClosed(generation, Number(ev?.code ?? 1006))
    }
    ws.onerror = () => {
      if (ws !== this.ws || generation !== this.generation) return
      this.emitState({ state: 'reconnecting', error: 'lost' })
    }
  }

  private startHeartbeat(generation: number): void {
    if (this.heartbeatTimer) clearInterval(this.heartbeatTimer)
    this.heartbeatTimer = setInterval(() => {
      if (generation !== this.generation || !this.ws) return
      try {
        if (this.ws.readyState === 1) this.ws.send(JSON.stringify({ type: 'ping' }))
      } catch { /* close handler handles it */ }
    }, 20_000)
    if (typeof (this.heartbeatTimer as NodeJS.Timeout).unref === 'function') (this.heartbeatTimer as NodeJS.Timeout).unref()
  }

  private handleSocketClosed(generation: number, code: number): void {
    if (generation !== this.generation || this.stopped) return
    if (this.heartbeatTimer) { clearInterval(this.heartbeatTimer); this.heartbeatTimer = null }
    this.ws = null
    this.noise = null
    if (this.tunnel) { try { this.tunnel.fail() } catch { /* ignore */ } this.tunnel = null }
    for (const [, p] of this.pending) {
      clearTimeout(p.timer)
      p.reject(new TransportError('disconnected', p.method))
    }
    this.pending.clear()
    if (this.statusCurrent.restarting) {
      // Core requested restart: reconnect promptly without marking auth failure.
      this.emitState({ state: 'reconnecting', error: undefined })
      this.scheduleReconnect(generation, 500)
      return
    }
    if (code === 4412) {
      this.emitState({ state: 'reconnecting', error: 'wrong_core' })
      return
    }
    if (code === 4426) {
      this.emitState({ state: 'reconnecting', error: 'client_too_old' })
      return
    }
    if (code === 4403) {
      this.emitState({ state: 'reconnecting', error: 'lan_only' })
      this.scheduleReconnect(generation, 2000)
      return
    }
    if (code === PIN_MISMATCH) {
      this.emitState({ state: 'reconnecting', error: 'wrong_core' })
      return
    }
    if (AUTH_CLOSE_CODES.has(code)) {
      this.emitState({ state: 'reconnecting', error: 'auth' })
      void (async () => {
        try {
          await this.refreshSession()
          if (generation !== this.generation || this.stopped) return
          await this.connectWithRoutes(generation, this.reconnectOpts())
        } catch (e) {
          if (generation !== this.generation || this.stopped) return
          const err = e instanceof TransportError ? e : new TransportError('unauthorized')
          this.emitState({ state: 'reconnecting', error: mapErrorState(err.code) })
          // Retry later unless the device was removed / needs join / wrong core.
          if (!isTerminalLinkErrorCode(err.code)) this.scheduleReconnect(generation, 2000)
        }
      })()
      return
    }
    this.emitState({ state: 'reconnecting', error: 'lost' })
    this.scheduleReconnect(generation, 1000)
  }

  private scheduleReconnect(generation: number, delay: number): void {
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer)
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null
      if (generation !== this.generation || this.stopped || this.ws || !this.session) return
      void this.connectWithRoutes(generation, this.reconnectOpts()).catch((e) => {
        if (generation !== this.generation || this.stopped) return
        const err = e instanceof TransportError ? e : new TransportError('offline')
        this.emitState({ state: 'reconnecting', error: mapErrorState(err.code), fails: (this.statusCurrent.fails ?? 0) + 1 })
        if (!isTerminalLinkErrorCode(err.code)) {
          this.scheduleReconnect(generation, Math.min(30_000, delay * 2))
        }
      })
    }, delay)
    if (typeof this.reconnectTimer.unref === 'function') this.reconnectTimer.unref()
  }

  private reconnectOpts(): { role?: 'control' | 'reader' } {
    return this.startOpts.role ? { role: this.startOpts.role } : {}
  }

  private onSocketFrame(generation: number, f: any): void {
    if (generation !== this.generation) return
    switch (f.type) {
      case 'res': {
        const id = String(f.id ?? '')
        const p = this.pending.get(id)
        if (!p) return
        this.pending.delete(id)
        clearTimeout(p.timer)
        if (f.ok === true) {
          p.resolve(f.result)
        } else {
          const code = String(f.error?.code ?? f.code ?? 'unknown')
          const msg = typeof f.error?.message === 'string' ? f.error.message : undefined
          const data = isRecord(f.error) ? { ...f.error } : undefined
          if (data && data.code) delete data.code
          if (data && data.message) delete data.message
          p.reject(new TransportError(code, msg, Object.keys(data ?? {}).length ? data : undefined))
        }
        return
      }
      case 'event': {
        const frame = normalizeEventFrame(f, this.now())
        if (!frame) return
        if (frame.seq > 0) {
          if (this.seenSeqs.has(frame.seq)) return
          this.seenSeqs.add(frame.seq)
          this.seenSeqOrder.push(frame.seq)
          if (this.seenSeqOrder.length > REPLAY_BUFFER) {
            const old = this.seenSeqOrder.shift()
            if (old !== undefined) this.seenSeqs.delete(old)
          }
          if (frame.seq > this.lastEventSeq) this.lastEventSeq = frame.seq
        }
        this.eventBuffer.push(frame)
        if (this.eventBuffer.length > REPLAY_BUFFER) this.eventBuffer.splice(0, this.eventBuffer.length - REPLAY_BUFFER)
        if (frame.event === 'core.restarting') {
          const phase = (frame.payload as { phase?: unknown }).phase
          if (phase !== 'cancelled') this.emitState({ state: this.statusCurrent.state, restarting: phase === 'stopping' ? 'now' : 'soon' })
        }
        try { this.opts.onEvent({ ...frame }) } catch { /* ignore */ }
        return
      }
      case 'invoke': {
        const frame: InvokeFrame = {
          id: String(f.id ?? ''),
          command: String(f.command ?? ''),
          params: isRecord(f.params) ? f.params : {},
          ...(typeof f.timeout_ms === 'number' ? { timeout_ms: f.timeout_ms } : {}),
        }
        void this.handleInvoke(frame)
        return
      }
      case 'invoke.cancel': {
        try { this.invokeHandler.onCancel?.(String(f.id ?? '')) } catch { /* ignore */ }
        return
      }
      case 'hello_ok': {
        // Late/repeated hello_ok after connection: keep state in sync.
        if (typeof f.core_id === 'string' && f.core_id) this.emitState({ state: this.statusCurrent.state, coreId: f.core_id })
        return
      }
      default:
        return
    }
  }

  setInvokeHandlers(handler: InvokeHandler): void {
    this.invokeHandler = handler
  }

  private async handleInvoke(frame: InvokeFrame): Promise<void> {
    let reply: { ok: boolean; result?: unknown; error?: { code: string; message?: string } }
    if (!this.invokeHandler.onInvoke) {
      reply = { ok: false, error: { code: 'not_supported', message: 'node command handler unavailable' } }
    } else {
      try {
        reply = await this.invokeHandler.onInvoke(frame)
      } catch (e) {
        const err = e as { code?: unknown; message?: unknown }
        reply = { ok: false, error: { code: typeof err?.code === 'string' ? err.code : 'unknown', message: typeof err?.message === 'string' ? err.message : String(e) } }
      }
    }
    const id = `invres-${randomBytes(4).toString('hex')}`
    const params = reply.ok
      ? { invoke_id: frame.id, ok: true, result: reply.result ?? null }
      : { invoke_id: frame.id, ok: false, error: reply.error ?? { code: 'unknown' } }
    this.sendRequestFrame(id, 'client.invoke.result', params)
  }

  private sendRequestFrame(id: string, method: string, params: Record<string, unknown>): boolean {
    if (!this.ws || this.ws.readyState !== 1) return false
    try {
      this.ws.send(JSON.stringify({ type: 'req', id, method, params }))
      return true
    } catch {
      return false
    }
  }

  // ------------------------------------------------------------------ RPC
  async rpc(id: string, method: string, params: Record<string, unknown> = {}, timeoutMs?: number, _retried = false): Promise<unknown> {
    if (!this.ws || this.ws.readyState !== 1) throw new TransportError('disconnected', method)
    if (this.pending.has(id)) throw new TransportError('bad_request', `duplicate rpc id ${id}`)
    const timeout = timeoutMs && timeoutMs > 0 ? timeoutMs : (this.opts.requestTimeoutMs ?? 30_000)
    const result = await new Promise<unknown>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id)
        this.sendRequestFrame(`cancel-${id}`, 'client.cancel', { id })
        reject(new TransportError('timeout', method, undefined, true))
      }, timeout)
      this.pending.set(id, { resolve, reject, timer, method })
      if (!this.sendRequestFrame(id, method, params ?? {})) {
        clearTimeout(timer)
        this.pending.delete(id)
        reject(new TransportError('disconnected', method))
      }
    }).catch(async (e) => {
      if (!_retried && e instanceof TransportError && isAuthErrorCode(e.code) && this.internalSession.refresh_token) {
        await this.refreshSession()
        return this.rpc(id, method, params, timeoutMs, true)
      }
      throw e
    })
    return result
  }

  cancel(id: string): void {
    const p = this.pending.get(id)
    if (!p) return
    clearTimeout(p.timer)
    this.pending.delete(id)
    p.reject(new TransportError('cancelled', p.method))
  }

  // ------------------------------------------------------------------ HTTP streams
  async httpOpen(req: TransportHttpOpen): Promise<{ ok: true }> {
    if (!req || typeof req.id !== 'string' || !req.id) throw new TransportError('bad_request', 'http.open requires id')
    if (!isRelativeRequestPath(req.path)) throw new TransportError('bad_request', 'http.open requires a relative path starting with /')
    if (this.httpStreams.has(req.id)) throw new TransportError('bad_request', `duplicate http id ${req.id}`)
    const bodyMode = req.body_mode ?? 'none'
    const state: HttpStreamState = {
      req: { ...req, method: req.method || 'GET', body_mode: bodyMode },
      chunks: new Map(),
      nextSeq: 0,
      total: 0,
      started: false,
      finished: false,
      cancelled: false,
      responseStarted: false,
      sentSeq: 0,
    }
    this.httpStreams.set(req.id, state)
    if (bodyMode === 'none') {
      state.started = true
      void this.executeHttp(state)
    }
    return { ok: true }
  }

  async httpChunk(id: string, seq: number, data: Buffer): Promise<{ ok: true }> {
    const state = this.httpStreams.get(id)
    if (!state) throw new TransportError('bad_request', `unknown http stream ${id}`)
    if (state.cancelled || state.finished) throw new TransportError('cancelled', `http stream ${id} cancelled`)
    if (state.started) throw new TransportError('bad_request', 'body already ended')
    if (!Number.isInteger(seq) || seq < 0) throw new TransportError('bad_request', 'invalid chunk seq')
    state.chunks.set(seq, Buffer.from(data))
    state.total += data.length
    return { ok: true }
  }

  async httpEnd(id: string): Promise<{ ok: true }> {
    const state = this.httpStreams.get(id)
    if (!state) throw new TransportError('bad_request', `unknown http stream ${id}`)
    if (state.finished || state.cancelled) return { ok: true }
    if (!state.started) {
      state.started = true
      void this.executeHttp(state)
    }
    return { ok: true }
  }

  httpAck(id: string, _bytes: number): void {
    const state = this.httpStreams.get(id)
    if (state) state.req = { ...state.req }
  }

  httpCancel(id: string): void {
    const state = this.httpStreams.get(id)
    if (!state) return
    state.cancelled = true
    state.finished = true
    try { state.tunnelCancel?.() } catch { /* ignore */ }
    try { state.controller?.abort() } catch { /* ignore */ }
    this.httpStreams.delete(id)
  }

  private bodyOfHttp(state: HttpStreamState): Buffer | null {
    if ((state.req.body_mode ?? 'none') !== 'chunks') return null
    const keys = [...state.chunks.keys()].sort((a, b) => a - b)
    return Buffer.concat(keys.map((k) => state.chunks.get(k)!))
  }

  private buildHeadersFor(state: HttpStreamState): Record<string, string> {
    const activeBase = this.via || this.httpBase()
    const url = requestUrl(activeBase, state.req.path)
    return buildRequestHeaders({
      url,
      sessionBase: activeBase,
      accessToken: this.accessToken(),
      auth: state.req.auth ?? 'session',
      headers: state.req.headers ?? null,
      localCoreUrl: this.opts.localCoreUrl,
      localCoreHeaders: () => this.localCoreHeaders(),
    })
  }

  private async executeHttp(state: HttpStreamState): Promise<void> {
    const id = state.req.id
    const method = String(state.req.method || 'GET').toUpperCase()
    const body = this.bodyOfHttp(state)
    const timeout = state.req.timeout_ms && state.req.timeout_ms > 0 ? state.req.timeout_ms : 30_000
    let sent = 0
    const pushChunk = (chunk: Buffer) => {
      if (state.cancelled || !chunk.length) return
      this.pushHttp({
        type: 'transport.http.data',
        id,
        seq: state.sentSeq++,
        data_base64: chunk.toString('base64'),
      })
      sent += chunk.length
    }
    try {
      let status = 0
      let respHeaders: Record<string, string> = {}
      let completed = false
      const activeBase = this.via || this.httpBase()
      for (let attempt = 0; attempt < 2 && !completed; attempt++) {
        if (state.cancelled) return
        const headers = this.buildHeadersFor(state)
        const controller = new AbortController()
        state.controller = controller
        let timedOut = false
        const timer = setTimeout(() => {
          timedOut = true
          try { controller.abort() } catch { /* ignore */ }
          try { state.tunnelCancel?.() } catch { /* ignore */ }
        }, timeout)
        try {
          if (this.usesRelayHttp) {
            if (!this.tunnel) throw new TransportError('disconnected', 'relay tunnel not connected')
            let retryAfter401 = false
            let attemptStatus = 0
            let attemptHeaders: Record<string, string> = {}
            await new Promise<void>((resolve, reject) => {
              let handle: { cancel(): void } | null = null
              handle = this.tunnel!.openHttp(method, state.req.path, headers, body, {
                head: (st, hs) => {
                  attemptStatus = st
                  attemptHeaders = hs
                  if (st === 401 && (state.req.auth ?? 'session') !== 'none' && attempt === 0 && this.internalSession.refresh_token) {
                    retryAfter401 = true
                    try { handle?.cancel() } catch { /* ignore */ }
                  }
                },
                data: (chunk) => { if (!retryAfter401) pushChunk(Buffer.from(chunk)) },
                end: () => resolve(),
                error: (code) => {
                  if (retryAfter401) { resolve(); return }
                  if (state.cancelled) { reject(new TransportError('cancelled')); return }
                  reject(new TransportError(timedOut ? 'timeout' : (code || 'network'), code))
                },
              }, { signal: controller.signal })
              state.tunnelCancel = () => { try { handle?.cancel() } catch { /* ignore */ } }
              if (controller.signal.aborted) { try { handle.cancel() } catch { /* ignore */ } }
            })
            state.tunnelCancel = undefined
            status = attemptStatus
            respHeaders = attemptHeaders
            if (retryAfter401) {
              await this.refreshSession()
              continue
            }
            completed = true
          } else {
            const url = requestUrl(activeBase, state.req.path)
            const init: Record<string, unknown> = { method, headers, signal: controller.signal, redirect: 'follow' }
            if (body && method !== 'GET' && method !== 'HEAD') init.body = body
            const response = await this.fetchFn(url, init)
            status = Number(response.status ?? 0)
            respHeaders = headersRecord(response.headers)
            if (status === 401 && (state.req.auth ?? 'session') !== 'none' && attempt === 0 && this.internalSession.refresh_token) {
              try { response.body?.cancel?.() } catch { /* consume nothing */ }
              await this.refreshSession()
              continue
            }
            if (response.body && typeof response.body.getReader === 'function') {
              const reader = response.body.getReader()
              try {
                for (;;) {
                  const r = await reader.read()
                  if (r.done) break
                  if (r.value) pushChunk(Buffer.from(r.value))
                  if (state.cancelled) { try { await reader.cancel() } catch { /* ignore */ } return }
                }
              } finally {
                try { reader.releaseLock() } catch { /* ignore */ }
              }
            } else if (typeof response.arrayBuffer === 'function') {
              const buf = Buffer.from(await response.arrayBuffer())
              for (let i = 0; i < buf.length; i += HTTP_CHUNK) pushChunk(buf.subarray(i, i + HTTP_CHUNK))
            } else if (typeof response.body === 'string') {
              pushChunk(Buffer.from(response.body, 'utf8'))
            } else if (Buffer.isBuffer(response.body) || response.body instanceof Uint8Array) {
              pushChunk(Buffer.from(response.body))
            }
            completed = true
          }
        } finally {
          clearTimeout(timer)
          state.tunnelCancel = undefined
          state.controller = undefined
        }
      }
      if (state.cancelled) return
      if (!completed) throw new TransportError('network', 'no response')
      state.responseStarted = true
      state.finished = true
      this.pushHttp({
        type: 'transport.http.end',
        id,
        bytes: sent,
        status,
        headers: respHeaders,
      })
    } catch (e) {
      if (state.cancelled) return
      state.finished = true
      const err = e as { code?: unknown; message?: unknown; name?: unknown }
      const code = e instanceof TransportError ? e.code
        : err?.name === 'AbortError' ? 'timeout'
          : 'network'
      const message = typeof err?.message === 'string' ? err.message : String(e)
      this.pushHttp({ type: 'transport.http.error', id, code: code || 'network', message })
    } finally {
      if (this.httpStreams.get(id) === state) this.httpStreams.delete(id)
    }
  }

  private responseFromTunnel(result: { status: number; headers: Record<string, string>; body: Uint8Array }): any {
    const body = Buffer.from(result.body)
    return {
      status: result.status,
      headers: result.headers,
      body,
      arrayBuffer: async () => body.buffer.slice(body.byteOffset, body.byteOffset + body.byteLength),
    }
  }

  // ------------------------------------------------------------------ WebSocket tunnel
  async wsOpen(id: string, wsPath: string, protocols: string[] = []): Promise<{ ok: true }> {
    if (!id || !isRelativeRequestPath(wsPath)) throw new TransportError('bad_request', 'ws.open requires id and a relative path starting with /')
    if (this.wsStreams.has(id)) throw new TransportError('bad_request', `duplicate ws id ${id}`)
    const state: WsStreamState = { socket: null, opened: false, closed: false }
    this.wsStreams.set(id, state)
    const markClosed = (code: number, reason = '') => {
      if (state.closed) return
      state.closed = true
      this.wsStreams.delete(id)
      this.pushWs({ type: 'transport.ws.close', id, code, ...(reason ? { reason } : {}) })
    }
    const pushMessage = (data: string | Uint8Array) => {
      const text = typeof data === 'string'
      const buf = text ? Buffer.from(data, 'utf8') : Buffer.from(data)
      this.pushWs({ type: 'transport.ws.message', id, data_base64: buf.toString('base64'), text })
    }
    if (this.usesRelayHttp && this.tunnel) {
      const handle = this.tunnel.openWs(wsPath, protocols, {
        open: (protocol) => {
          state.opened = true
          this.pushWs({ type: 'transport.ws.open', id, protocol })
        },
        message: (data) => pushMessage(data),
        close: (code, reason) => markClosed(code, reason ?? ''),
        error: (code) => {
          this.pushWs({ type: 'transport.ws.error', id, code })
          markClosed(1006)
        },
      })
      state.tunnelHandle = handle
      return { ok: true }
    }
    if (!this.WebSocketCtor) throw new TransportError('offline', 'WebSocket unavailable')
    const url = wsUrlFor(this.httpBase(), wsPath)
    let socket: any
    try {
      socket = protocols.length ? new this.WebSocketCtor(url, protocols) : new this.WebSocketCtor(url)
    } catch (e) {
      this.wsStreams.delete(id)
      throw new TransportError('offline', e instanceof Error ? e.message : String(e))
    }
    state.socket = socket
    try { socket.binaryType = 'arraybuffer' } catch { /* ignore */ }
    const onOpen = () => {
      state.opened = true
      this.pushWs({ type: 'transport.ws.open', id, protocol: String(socket.protocol ?? protocols[0] ?? '') })
    }
    const onMessage = (ev: any) => {
      const d = ev?.data ?? ev
      if (typeof d === 'string') pushMessage(d)
      else pushMessage(asBytes(d))
    }
    const onClose = (ev: any) => markClosed(Number(ev?.code ?? 1000), typeof ev?.reason === 'string' ? ev.reason : '')
    const onError = () => {
      this.pushWs({ type: 'transport.ws.error', id, code: 'network' })
    }
    if (typeof socket.addEventListener === 'function') {
      socket.addEventListener('open', onOpen)
      socket.addEventListener('message', onMessage)
      socket.addEventListener('close', onClose)
      socket.addEventListener('error', onError)
    } else {
      socket.onopen = onOpen
      socket.onmessage = onMessage
      socket.onclose = onClose
      socket.onerror = onError
    }
    return { ok: true }
  }

  async wsSend(id: string, data: Buffer | string, text: boolean): Promise<{ ok: true }> {
    const state = this.wsStreams.get(id)
    if (!state || state.closed) throw new TransportError('disconnected', `ws ${id} closed`)
    try {
      if (state.tunnelHandle) {
        state.tunnelHandle.send(text ? String(data) : Buffer.from(data))
        return { ok: true }
      }
      if (!state.socket || state.socket.readyState !== 1) throw new TransportError('disconnected', `ws ${id} not open`)
      if (text) state.socket.send(typeof data === 'string' ? data : data.toString('utf8'))
      else state.socket.send(Buffer.from(data))
      return { ok: true }
    } catch (e) {
      if (e instanceof TransportError) throw e
      throw new TransportError('disconnected', e instanceof Error ? e.message : String(e))
    }
  }

  wsClose(id: string, code = 1000, reason = ''): void {
    const state = this.wsStreams.get(id)
    if (!state) return
    state.closed = true
    this.wsStreams.delete(id)
    try {
      if (state.tunnelHandle) state.tunnelHandle.close()
      else state.socket?.close?.(code, reason)
    } catch { /* ignore */ }
  }

  sendBinary(data: Buffer): boolean {
    const ws = this.ws
    if (!ws || ws.readyState !== 1) return false
    try {
      if (typeof ws.sendBytes === 'function') return ws.sendBytes(data)
      ws.send(data)
      return true
    } catch {
      return false
    }
  }

  // ------------------------------------------------------------------ auth (native is the only token owner)
  private async httpJson(url: string, body: Record<string, unknown>, opts: { timeoutMs?: number; signal?: AbortSignal; method?: string } = {}): Promise<{ status: number; data: any }> {
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), opts.timeoutMs ?? 15_000)
    const onAbort = () => controller.abort()
    opts.signal?.addEventListener('abort', onAbort, { once: true })
    try {
      const headers: Record<string, string> = { 'content-type': 'application/json' }
      // Local Core login/refresh/device carry the loopback operator token (X-Pam-Local); never sent to remote/relay origins.
      const baseForTarget = url.replace(/\/v1\/auth\/[a-z_]+.*$/, '')
      if (isConfiguredLocalCore(baseForTarget, this.session?.base ?? baseForTarget, this.opts.localCoreUrl)) {
        const local = this.localCoreHeaders()
        for (const [k, v] of Object.entries(local)) if (typeof v === 'string' && k.toLowerCase() === 'x-pam-local') headers['X-Pam-Local'] = v
      }
      const res = await this.fetchFn(url, {
        method: opts.method ?? 'POST',
        headers,
        body: JSON.stringify(body),
        signal: controller.signal,
      })
      let data: any = null
      try { data = await res.json() } catch { data = null }
      return { status: Number(res.status ?? 0), data }
    } finally {
      clearTimeout(timer)
      opts.signal?.removeEventListener('abort', onAbort)
    }
  }

  private errorFromHttp(status: number, data: any): TransportError {
    const errObj = data && typeof data === 'object' ? (data.error && typeof data.error === 'object' ? data.error : data) : {}
    const code = mapHttpErrorCode(status, typeof errObj.code === 'string' ? errObj.code : undefined)
    const message = typeof errObj.message === 'string' ? errObj.message : undefined
    const extra: Record<string, unknown> = {}
    if (errObj && typeof errObj === 'object') {
      for (const [k, v] of Object.entries(errObj)) if (!['code', 'message'].includes(k)) extra[k] = v
    }
    return new TransportError(code, message, Object.keys(extra).length ? extra : undefined)
  }

  private controllerForAuth(id?: string): { ctrl: AbortController; key: string; cleanup: () => void } {
    const key = id || 'auth'
    const ctrl = new AbortController()
    const prev = this.authAbort.get(key)
    if (prev) { try { prev.abort() } catch { /* ignore */ } }
    this.authAbort.set(key, ctrl)
    return { ctrl, key, cleanup: () => { if (this.authAbort.get(key) === ctrl) this.authAbort.delete(key) } }
  }

  private adoptAuthResponse(data: any, base: string, fallbackNodeId: string, reason: 'login' | 'device' | 'join'): NativeSessionPayload {
    if (!isRecord(data) || typeof data.access_token !== 'string' || !data.access_token) {
      throw new TransportError('invalid_session', 'auth response missing tokens')
    }
    if (data.host_id && this.session?.host_id && String(data.host_id).toLowerCase() !== String(this.session.host_id).toLowerCase()) {
      throw new TransportError('wrong_core', 'host_id mismatch', { host_id: data.host_id })
    }
    const nodeId = typeof data.node_id === 'string' && data.node_id ? data.node_id : fallbackNodeId
    const session = normalizeNativeSession({ ...data, base, node_id: nodeId }, { base, node_id: nodeId })
    if (!session) throw new TransportError('invalid_session', 'auth response missing base/node_id/access_token')
    const refresh = typeof data.refresh_token === 'string' ? data.refresh_token : undefined
    const secret = typeof data.device_secret === 'string' ? data.device_secret : undefined
    this.eventCoreId = ''
    const pub = this.setInternalSession(session, refresh, secret)
    this.emitSession(pub, reason)
    return pub
  }

  private emitSession(session: NativeSessionPayload | null, reason: 'refresh' | 'login' | 'join' | 'device'): void {
    try { this.opts.onSession(session ? toPublicSession(session) : null, reason) } catch { /* ignore */ }
  }

  async authLogin(p: { base: string; node_id?: string; display_name?: string; device_family?: 'phone' | 'computer'; bound?: string; id?: string }): Promise<NativeSessionPayload> {
    const base = trimBase(p.base)
    if (!base) throw new TransportError('bad_request', 'auth.login requires base')
    const { ctrl, cleanup } = this.controllerForAuth(p.id)
    const nodeId = p.node_id || this.resolveNodeId()
    const body: Record<string, unknown> = {
      node_id: nodeId,
      platform: this.opts.platform,
      display_name: p.display_name ?? this.displayName(),
      device_family: p.device_family ?? 'computer',
    }
    if (p.bound) body.bound = p.bound
    try {
      const { status, data } = await this.httpJson(`${base}/v1/auth/login`, body, { signal: ctrl.signal })
      if (status < 200 || status >= 300) throw this.errorFromHttp(status, data)
      return this.adoptAuthResponse(data, base, nodeId, 'login')
    } catch (e) {
      if (ctrl.signal.aborted) throw new TransportError('cancelled', 'auth login cancelled')
      throw e
    } finally { cleanup() }
  }

  async authDevice(p: { secret: string; base?: string; node_id?: string; display_name?: string; bound?: string; id?: string }): Promise<NativeSessionPayload> {
    const stored = this.loadPersisted()
    const legacy = this.legacyCredentials(this.session ?? stored.session ?? undefined)
    const base = trimBase(p.base || this.session?.base || stored.session?.base || '')
    if (!base) throw new TransportError('bad_request', 'auth.device requires base')
    const secret = (typeof p.secret === 'string' && p.secret)
      || this.internalSession.device_secret
      || stored.device_secret
      || legacy.device_secret
      || ''
    if (!secret) throw new TransportError('unauthorized', 'missing device secret')
    const { ctrl, cleanup } = this.controllerForAuth(p.id)
    const nodeId = p.node_id || this.resolveNodeId()
    const body: Record<string, unknown> = {
      secret,
      node_id: nodeId,
      platform: this.opts.platform,
      display_name: p.display_name ?? this.displayName(),
      device_family: 'computer',
    }
    if (p.bound) body.bound = p.bound
    try {
      const { status, data } = await this.httpJson(`${base}/v1/auth/device`, body, { signal: ctrl.signal })
      if (status < 200 || status >= 300) throw this.errorFromHttp(status, data)
      return this.adoptAuthResponse(data, base, nodeId, 'device')
    } catch (e) {
      if (ctrl.signal.aborted) throw new TransportError('cancelled', 'auth device cancelled')
      throw e
    } finally { cleanup() }
  }

  async authRefresh(): Promise<NativeSessionPayload> {
    return this.refreshSession()
  }

  private async refreshSession(): Promise<NativeSessionPayload> {
    if (this.refreshing) return this.refreshing
    let p: Promise<NativeSessionPayload>
    p = this.doRefresh().finally(() => { if (this.refreshing === p) this.refreshing = null })
    this.refreshing = p
    return p
  }

  private async doRefresh(): Promise<NativeSessionPayload> {
    const generation = this.generation
    const abort = new AbortController()
    this.refreshAbort = abort
    const signal = abort.signal
    const assertAlive = () => {
      if (signal.aborted || generation !== this.generation) throw new TransportError('cancelled')
    }
    try {
    const session = this.session ?? this.loadPersisted().session
    if (!session) throw new TransportError('unauthorized', 'no session to refresh')
    const stored = this.loadPersisted()
    const legacy = (this.internalSession.refresh_token && this.internalSession.device_secret) ? {} : this.legacyCredentials(session)
    const refreshToken = this.internalSession.refresh_token ?? stored.refresh_token ?? legacy.refresh_token ?? (session as { refresh_token?: string }).refresh_token
    const deviceSecret = this.internalSession.device_secret ?? stored.device_secret ?? legacy.device_secret ?? (session as { device_secret?: string }).device_secret
    const base = trimBase(session.base)
    if (!base) throw new TransportError('unauthorized', 'no base to refresh')
    const pin = session.core_pub
    const isRelay = isRelayUrl(base)
    let lastErr: TransportError | null = null
    if (!isRelay && refreshToken) {
      try {
        const body: Record<string, unknown> = { refresh_token: refreshToken, node_id: session.node_id }
        if (session.host_id) body.bound = session.host_id
        const { status, data } = await this.httpJson(`${base}/v1/auth/refresh`, body, { timeoutMs: 10_000, signal })
        assertAlive()
        if (status >= 200 && status < 300 && data?.access_token) {
          return this.applyRefresh(data, base, session, generation)
        }
        const err = this.errorFromHttp(status, data)
        lastErr = err
        // 403 authorization errors (device_removed / lan_only / wrong_core / device_limit) must not fall through to Noise.
        if (status === 403 && !['unauthorized', 'token_invalid', 'token_expired'].includes(err.code)) throw err
      } catch (e) {
        if (signal.aborted || generation !== this.generation) throw new TransportError('cancelled')
        if (e instanceof TransportError && e.code === 'cancelled') throw e
        if (e instanceof TransportError && !['network', 'timeout'].includes(e.code) && !e.retryLater) throw e
        lastErr = e instanceof TransportError ? e : new TransportError('network', e instanceof Error ? e.message : String(e))
      }
    }
    // Noise refresh fallback (relay-only route, or HTTP path unreachable / rejected): refresh_token then device_secret.
    const relayTargets = relayCandidates(session)
    if (pin && (!isRelay || relayTargets.length)) {
      const targets = isRelay ? [{ url: base }, ...relayTargets] : relayTargets.length ? [...relayTargets, { url: base }] : [{ url: base }]
      const seen = new Set<string>()
      let unreachable = true
      let rejected = false
      for (const target of targets) {
        assertAlive()
        const url = trimBase(target.url)
        if (!url || seen.has(url)) continue
        seen.add(url)
        let refreshRejected = false
        if (refreshToken) {
          const r = await this.noiseRefreshAttempt(url, pin, { refresh_token: refreshToken }, session, signal)
          assertAlive()
          if (r.kind === 'ok') return this.applyRefresh(r.data, base, session, generation)
          if (r.kind === 'unreachable') continue
          if (r.kind === 'rejected') { refreshRejected = true; unreachable = false }
          unreachable = false
        }
        if (deviceSecret) {
          const r = await this.noiseRefreshAttempt(url, pin, { device_secret: deviceSecret }, session, signal)
          assertAlive()
          if (r.kind === 'ok') return this.applyRefresh(r.data, base, session, generation)
          if (r.kind === 'rejected') { rejected = true; unreachable = false; break }
          if (r.kind === 'unreachable') continue
          unreachable = false
        } else if (refreshRejected) {
          rejected = true
          break
        }
      }
      if (rejected) throw new TransportError('unauthorized', 'refresh token rejected')
      if (!unreachable && lastErr) throw lastErr
    }
    // Plain HTTP refresh can still be attempted if base was relay? Relay has no HTTP refresh; fail offline.
    if (lastErr) throw lastErr
    throw new TransportError('offline', 'refresh unreachable')
    } finally {
      if (this.refreshAbort === abort) this.refreshAbort = null
    }
  }

  private applyRefresh(data: any, base: string, existing: NativeSessionPayload, generation: number): NativeSessionPayload {
    if (generation !== this.generation) throw new TransportError('cancelled')
    if (!isRecord(data) || typeof data.access_token !== 'string' || !data.access_token) {
      throw new TransportError('unauthorized', 'refresh response missing token')
    }
    if (data.host_id && existing.host_id && String(data.host_id).toLowerCase() !== String(existing.host_id).toLowerCase()) {
      throw new TransportError('wrong_core', 'host_id mismatch', { host_id: data.host_id })
    }
    const merged: Record<string, unknown> = {
      ...existing,
      ...data,
      base,
      node_id: typeof data.node_id === 'string' && data.node_id ? data.node_id : existing.node_id,
      transport_protocol: TRANSPORT_PROTOCOL,
    }
    const nodeId = typeof merged.node_id === 'string' ? merged.node_id : existing.node_id
    const publicSession = normalizeNativeSession(merged, { base, node_id: nodeId }) ?? toPublicSession(existing)
    const next = { ...publicSession, access_token: data.access_token, base, node_id: nodeId, ...(existing.custom_entry !== undefined ? { custom_entry: existing.custom_entry } : {}) }
    const refresh = typeof data.refresh_token === 'string' && data.refresh_token ? data.refresh_token : this.internalSession.refresh_token
    const secret = typeof data.device_secret === 'string' && data.device_secret ? data.device_secret : this.internalSession.device_secret
    const pub = this.setInternalSession(next, refresh, secret)
    this.emitSession(pub, 'refresh')
    return pub
  }

  private noiseRefreshAttempt(url: string, pin: string, cred: { refresh_token?: string; device_secret?: string }, session: NativeSessionPayload, signal?: AbortSignal): Promise<{ kind: 'ok'; data: any } | { kind: 'rejected' } | { kind: 'unreachable' }> {
    return new Promise((resolve) => {
      if (signal?.aborted) { resolve({ kind: 'unreachable' }); return }
      if (!this.WebSocketCtor) { resolve({ kind: 'unreachable' }); return }
      let sock: NoiseSocket
      try {
        sock = new NoiseSocket(noiseUrlFor(url), b64u(pin), { WebSocket: this.WebSocketCtor })
      } catch {
        resolve({ kind: 'unreachable' })
        return
      }
      let done = false
      let timer = setTimeout(() => finish({ kind: 'unreachable' }), 10_000)
      let onAbort: (() => void) | null = null
      const finish = (r: { kind: 'ok'; data: any } | { kind: 'rejected' } | { kind: 'unreachable' }) => {
        if (done) return
        done = true
        clearTimeout(timer)
        if (onAbort) signal?.removeEventListener('abort', onAbort)
        try { sock.close(1000) } catch { /* ignore */ }
        resolve(r)
      }
      onAbort = () => finish({ kind: 'unreachable' })
      signal?.addEventListener('abort', onAbort, { once: true })
      sock.onopen = () => {
        if (done) return
        clearTimeout(timer)
        timer = setTimeout(() => finish({ kind: 'unreachable' }), 10_000)
        const hello: Record<string, unknown> = {
          type: 'hello',
          ...(cred.refresh_token ? { refresh_token: cred.refresh_token } : { device_secret: cred.device_secret }),
          node_id: session.node_id,
          platform: this.opts.platform,
          display_name: this.displayName(),
          device_family: 'computer',
          proto: TRANSPORT_PROTOCOL,
          stream_modes: ['v2'],
          route: 'relay',
        }
        if (session.host_id) hello.bound = session.host_id
        try { sock.send(JSON.stringify(hello)) } catch { finish({ kind: 'unreachable' }) }
      }
      sock.onmessage = (m) => {
        let f: any
        try { f = JSON.parse(m.data) } catch { return }
        if (f?.type === 'hello_ok') {
          if (f.auth?.access_token) finish({ kind: 'ok', data: f.auth })
          else finish({ kind: 'rejected' })
          return
        }
        if (f?.type === 'error') {
          const code = String(f.error?.code ?? f.code ?? '')
          finish(isAuthErrorCode(code) || /unauthor|auth|token|secret/i.test(code) ? { kind: 'rejected' } : { kind: 'unreachable' })
        }
      }
      sock.onclose = (ev) => {
        const code = Number(ev?.code ?? 0)
        if (AUTH_CLOSE_CODES.has(code)) finish({ kind: 'rejected' })
        else finish({ kind: 'unreachable' })
      }
      sock.onerror = () => finish({ kind: 'unreachable' })
    })
  }

  async authJoin(p: { link: string; node_id?: string; display_name?: string; platform?: string; id?: string }): Promise<NativeSessionPayload> {
    const parsed = parseJoinLink(p.link)
    if (!parsed) throw new TransportError('bad_request', 'invalid join link')
    if (!this.WebSocketCtor) throw new TransportError('offline', 'WebSocket unavailable')
    const nodeId = p.node_id || this.resolveNodeId()
    const platform = p.platform || this.opts.platform
    const { ctrl, cleanup } = this.controllerForAuth(p.id)
    const sorted = [...parsed.roster].sort((a, b) => routeTier(a.kind) - routeTier(b.kind))
    let lastErr: TransportError | null = null
    try {
      for (const route of sorted) {
        if (ctrl.signal.aborted) throw new TransportError('cancelled', 'auth join cancelled')
        const reply = await this.joinAttempt(route.url, parsed.corePub, {
          type: 'hello', pairing_token: parsed.token, node_id: nodeId,
          platform, display_name: p.display_name ?? this.displayName(), device_family: 'computer',
          last_seq: 0, connection_role: 'control',
        }, ctrl.signal)
        if (reply.kind === 'ok') {
          const auth = reply.frame.auth
          if (reply.frame.host_id !== parsed.hostId || (reply.frame.core_pub !== undefined && reply.frame.core_pub !== parsed.corePub)
            || auth?.host_id !== parsed.hostId || auth?.core_pub !== parsed.corePub) {
            throw new TransportError('wrong_core', 'join reply host/public key mismatch')
          }
          if (typeof auth?.access_token !== 'string' || !auth.access_token) {
            throw new TransportError('invalid_session', 'join reply missing tokens')
          }
          return this.adoptAuthResponse({ ...auth, base: route.url, node_id: nodeId }, route.url, nodeId, 'join')
        }
        if (reply.kind === 'rejected') {
          lastErr = new TransportError(reply.code || 'unauthorized', reply.message)
          if (['unauthorized', 'node_taken', 'device_removed', 'client_too_old', 'wrong_core'].includes(reply.code)) throw lastErr
        } else {
          lastErr = new TransportError(reply.code || 'offline', reply.message)
        }
      }
      throw lastErr ?? new TransportError('offline', 'join unreachable')
    } finally { cleanup() }
  }

  private joinAttempt(url: string, corePub: string, hello: Record<string, unknown>, signal: AbortSignal): Promise<{ kind: 'ok'; frame: any } | { kind: 'rejected'; code: string; message?: string } | { kind: 'unreachable'; code?: string; message?: string }> {
    return new Promise((resolve) => {
      let sock: NoiseSocket
      try {
        sock = new NoiseSocket(noiseUrlFor(url), b64u(corePub), { WebSocket: this.WebSocketCtor })
      } catch {
        resolve({ kind: 'unreachable', code: 'offline' })
        return
      }
      let done = false
      const finish = (r: { kind: 'ok'; frame: any } | { kind: 'rejected'; code: string; message?: string } | { kind: 'unreachable'; code?: string; message?: string }) => {
        if (done) return
        done = true
        clearTimeout(timer)
        signal.removeEventListener('abort', abort)
        try { sock.close(1000) } catch { /* ignore */ }
        resolve(r)
      }
      const abort = () => finish({ kind: 'unreachable', code: 'cancelled' })
      signal.addEventListener('abort', abort, { once: true })
      const timer = setTimeout(() => finish({ kind: 'unreachable', code: 'timeout' }), 20_000)
      sock.onopen = () => {
        if (done) return
        try { sock.send(JSON.stringify(hello)) } catch { finish({ kind: 'unreachable', code: 'offline' }) }
      }
      sock.onmessage = (m) => {
        let f: any
        try { f = JSON.parse(m.data) } catch { return }
        if (f?.type === 'hello_ok') { finish({ kind: 'ok', frame: f }); return }
        if (f?.type === 'error') {
          const code = String(f.error?.code ?? f.code ?? 'unauthorized')
          finish({ kind: 'rejected', code, message: typeof f.error?.message === 'string' ? f.error.message : undefined })
        }
      }
      sock.onclose = (ev) => {
        const code = Number(ev?.code ?? 0)
        if (code === 4426) finish({ kind: 'rejected', code: 'client_too_old' })
        else if (code === 4412) finish({ kind: 'rejected', code: 'wrong_core' })
        else if (code === 4401 || code === 4001) finish({ kind: 'rejected', code: 'unauthorized' })
        else if (code === PIN_MISMATCH) finish({ kind: 'unreachable', code: 'pin_mismatch' })
        else finish({ kind: 'unreachable', code: 'offline' })
      }
      sock.onerror = () => finish({ kind: 'unreachable', code: 'offline' })
    })
  }

  authCancel(id?: string): void {
    const key = id || 'auth'
    const ctrl = this.authAbort.get(key)
    if (ctrl) ctrl.abort()
    if (!id) for (const c of this.authAbort.values()) c.abort()
  }

  // ------------------------------------------------------------------ logout purge
  async clearSession(): Promise<TransportClearAck | { ok: false; error: 'clear_failed'; retryable: true }> {
    this.generation++
    try {
      this.teardown(true)
      this.stopped = true
      this.session = null
      this.internalSession = {}
      this.via = ''
      this.viaRelay = false
      this.usesRelayHttp = false
      this.clearEventBuffer()
      this.eventCoreId = ''
      const codec = this.dynamicCodec()
      clearSessionFiles(this.userFile(SESSION_FILE))
      clearSessionFiles(this.userFile('session.json'))
      clearDeviceSecretFile(this.userFile(DEVICE_SECRET_FILE))
      // Remove any device-secret path the page/bridge store may have created in the same userData directory.
      clearDeviceSecretFile(this.userFile('device-secret.json'))
      void codec
      this.emitState({ state: 'idle', via_relay: false, uses_relay_http: false, http_base: '', error: undefined, restarting: undefined })
      return {
        ok: true,
        cleared: { transport: true, session: true, device_secret: true, tunnel: true, boot_cache: true },
        generation: this.generation,
      }
    } catch {
      return { ok: false, error: 'clear_failed', retryable: true }
    }
  }

  // Convenience for tests / main: persist a bridge-supplied session without connecting.
  saveSession(session: StoredSession | NativeSessionPayload, opts: { refresh_token?: string; device_secret?: string } = {}): { ok: true; generation: number } {
    if (!isNativeSession(session)) throw new TransportError('invalid_session')
    const stored = this.loadPersisted()
    const nonempty = (...vals: Array<unknown>): string | undefined => {
      for (const v of vals) if (typeof v === 'string' && v) return v
      return undefined
    }
    const refresh = nonempty(opts.refresh_token, (session as { refresh_token?: string }).refresh_token, stored.refresh_token)
    const secret = nonempty(opts.device_secret, (session as { device_secret?: string }).device_secret, stored.device_secret)
    const merged = { ...session, base: trimBase(session.base) }
    delete (merged as Record<string, unknown>).refresh_token
    delete (merged as Record<string, unknown>).device_secret
    const prevSession = this.session
    const prevInternal = { ...this.internalSession }
    this.replaceInternalSession(merged as NativeSessionPayload, typeof refresh === 'string' ? refresh : undefined, typeof secret === 'string' ? secret : undefined)
    const persisted = this.persist()
    if (!persisted.ok) {
      this.session = prevSession
      this.internalSession = prevInternal
      throw new TransportError('session_save_failed', persisted.error)
    }
    return { ok: true, generation: this.generation }
  }

  pushReplyEnvelope(reply: BridgeReply): BridgeReply {
    return reply
  }
}

// ------------------------------------------------------------------ join link parser
const JOIN_RE = /(?<![a-z0-9+.])[a-z][a-z0-9+.-]{1,31}:\/\/join\/?#([A-Za-z0-9_-]+=*)|(?:https?|app):\/\/[^\s<>"'#]+#join=([A-Za-z0-9_-]+=*)/i

export interface ParsedJoinLink {
  token: string
  roster: Array<{ url: string; kind?: string }>
  corePub: string
  hostId: string
  shareCode?: string
}

export function parseJoinLink(link: string | null | undefined): ParsedJoinLink | null {
  if (typeof link !== 'string') return null
  const m = JOIN_RE.exec(link)
  if (!m) return null
  const payload = m[1] ?? m[2]
  try {
    const decoded = Buffer.from(payload.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((payload.length + 3) % 4), 'base64').toString('utf8')
    const o = JSON.parse(decoded) as Record<string, any>
    if (o?.v !== 1 || typeof o.t !== 'string' || !o.t || typeof o.k !== 'string' || b64u(o.k).length !== 32) return null
    const roster = (Array.isArray(o.r) ? o.r : [])
      .filter((r: any) => r && typeof r.url === 'string' && r.url)
      .map((r: any) => ({ url: String(r.url).replace(/\/+$/, ''), ...(typeof r.kind === 'string' ? { kind: r.kind } : {}) }))
    if (!roster.length) return null
    return {
      token: o.t,
      roster,
      corePub: o.k,
      hostId: typeof o.h === 'string' ? o.h : '',
      ...(typeof o.s === 'string' && o.s ? { shareCode: o.s } : {}),
    }
  } catch {
    return null
  }
}

// re-export helpers that bridge/tests may want from the transport index
export { isLoopbackUrl, isRelayUrl, routeOrder, buildRequestHeaders, requestUrl }
export type { StoredSession }
export { errorEnvelope }
