// Browser (WebSocket/Noise/tunnel/refresh) implementation of CoreTransport.
// Wraps the existing CoreClient web connection engine in a stable transport interface so native shells
// can swap in NativeTransport without changing CoreClient consumers.
import { CoreClient } from '../client'
import type { NativeSession, StoredSession } from '../bridge'
import type { EventFrame } from '../types'
import { hasTunnel, openTunnelWsHandle } from '../tunnel'
import {
  TransportError,
  type CoreTransport,
  type TransportHttpInit,
  type TransportHttpResponse,
  type TransportMode,
  type TransportStatePayload,
  type TransportStatus,
  type TransportWsHandle,
} from './types'

const dec = new TextDecoder()

function b64encode(bytes: Uint8Array): string {
  let bin = ''
  const step = 0x8000
  for (let i = 0; i < bytes.length; i += step) bin += String.fromCharCode(...bytes.subarray(i, i + step))
  return btoa(bin)
}
function b64decode(s: string): Uint8Array {
  const bin = atob(s)
  const out = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i)
  return out
}
function headersRecord(h: Headers): Record<string, string> {
  const out: Record<string, string> = {}
  h.forEach((v, k) => { out[k] = v })
  return out
}
function abortError(): Error {
  return typeof DOMException !== 'undefined' ? new DOMException('The operation was aborted.', 'AbortError') : Object.assign(new Error('The operation was aborted.'), { name: 'AbortError' })
}
function publicHeaders(headers?: Record<string, string>): Record<string, string> {
  const out: Record<string, string> = {}
  if (!headers) return out
  for (const [k, v] of Object.entries(headers)) {
    if (/^(authorization|cookie|x-pam-local)$/i.test(k)) continue
    if (typeof v === 'string') out[k] = v
  }
  return out
}

function requestInit(init: TransportHttpInit = {}): RequestInit {
  const headers = init.auth === 'none' ? publicHeaders(init.headers) : { ...(init.headers ?? {}) }
  let body: BodyInit | undefined
  if (init.bodyBase64 != null) body = b64decode(init.bodyBase64) as unknown as BodyInit
  else if (typeof init.body === 'string') body = init.body
  else if (init.body instanceof Uint8Array) body = init.body as unknown as BodyInit
  else if (init.body && typeof (init.body as ReadableStream<Uint8Array>).getReader === 'function') {
    body = init.body as unknown as BodyInit
    return {
      method: init.method ?? 'GET', headers,
      body,
      ...(init.signal ? { signal: init.signal } : {}),
      // Node/undici requires duplex for streamed request bodies; browsers ignore the extra property.
      ...({ duplex: 'half' } as Record<string, unknown>),
    } as RequestInit
  }
  return {
    method: init.method ?? 'GET', headers,
    ...(body !== undefined ? { body } : {}),
    ...(init.signal ? { signal: init.signal } : {}),
  }
}

function makeResponse(status: number, headers: Record<string, string>, bodyBytes: Uint8Array): TransportHttpResponse {
  return {
    status, headers, body: bodyBytes,
    async text() { return dec.decode(bodyBytes) },
    async json<T = unknown>() { return JSON.parse(dec.decode(bodyBytes)) as T },
    async bodyBase64() { return b64encode(bodyBytes) },
  }
}

export class WebTransport implements CoreTransport {
  readonly mode: TransportMode = 'web'
  private client: CoreClient
  private sessionSubs = new Set<(s: StoredSession | NativeSession | null) => void>()
  constructor(session: StoredSession | NativeSession) {
    this.client = new CoreClient(session as StoredSession, { mode: 'web' })
  }

  /** Underlying CoreClient (internal compatibility). */
  get core(): CoreClient { return this.client }

  start(session: StoredSession | NativeSession, _opts: { role?: 'control' | 'reader'; lastSeq?: number } = {}): void {
    void _opts
    this.client.session = session as StoredSession
    this.sessionSubs.forEach((fn) => fn(session))
    this.client.start()
  }

  stop(_reason: 'logout' | 'rebind' | 'user' = 'user'): void {
    void _reason
    this.client.stop()
    this.sessionSubs.forEach((fn) => fn(null))
  }

  request<T = unknown>(method: string, params: Record<string, unknown> = {}, timeoutMs?: number): Promise<T> {
    return this.client.request<T>(method, params, timeoutMs)
  }

  cancel(_id: string): void { void _id }

  sendBinary(bytes: Uint8Array): boolean { return this.client.sendBinary(bytes) }

  private fetchFor(path: string, init: TransportHttpInit): Promise<Response> {
    const req = requestInit(init)
    if (init.auth === 'none') {
      // Explicit unauthenticated request: never inject session Authorization (and strip any provided/auth headers).
      return fetch(this.client.httpUrl(path, { mode: 'none' }), req)
    }
    return this.client.httpFetchAuth(path, req)
  }

  async http(path: string, init: TransportHttpInit = {}): Promise<TransportHttpResponse> {
    if (init.signal?.aborted) throw abortError()
    const r = await this.fetchFor(path, init)
    const body = new Uint8Array(await r.arrayBuffer())
    return makeResponse(r.status, headersRecord(r.headers), body)
  }

  async httpStream(path: string, init: TransportHttpInit, onChunk: (b: Uint8Array) => void, onProgress?: (bytes: number) => void): Promise<TransportHttpResponse> {
    if (init.signal?.aborted) throw abortError()
    const r = await this.fetchFor(path, init)
    const headers = headersRecord(r.headers)
    if (!r.body) {
      const body = new Uint8Array(await r.arrayBuffer())
      if (body.length) { onChunk(body); onProgress?.(body.length) }
      return makeResponse(r.status, headers, body)
    }
    const reader = r.body.getReader()
    const chunks: Uint8Array[] = []
    let total = 0
    try {
      for (;;) {
        const { done, value } = await reader.read()
        if (done) break
        if (value?.length) { chunks.push(value); total += value.length; onChunk(value); onProgress?.(total) }
      }
    } finally { reader.releaseLock() }
    const all = new Uint8Array(total)
    let off = 0
    for (const c of chunks) { all.set(c, off); off += c.length }
    return makeResponse(r.status, headers, all)
  }

  onEvent(fn: (e: EventFrame) => void): () => void { return this.client.on(fn) }
  onState(fn: (s: any) => void): () => void { return this.client.onState(fn) }
  onSession(fn: (s: StoredSession | NativeSession | null) => void): () => void {
    this.sessionSubs.add(fn)
    return () => { this.sessionSubs.delete(fn) }
  }

  private statePayload(): TransportStatePayload {
    const info = this.client.info
    const base = this.client.httpBase()
    return {
      state: info.state,
      ...(info.coreId ? { coreId: info.coreId } : {}),
      ...((this.client as any).via ? { via: (this.client as any).via } : {}),
      via_relay: this.client.viaRelay(),
      uses_relay_http: this.client.usesRelayHttp(),
      http_base: base,
      ...(info.error ? { error: info.error } : {}),
      ...(info.retryIn != null ? { retryIn: info.retryIn } : {}),
      ...(info.fails != null ? { fails: info.fails } : {}),
      ...(info.role ? { role: info.role } : {}),
      ...(info.restarting ? { restarting: info.restarting } : {}),
      ...(typeof info.namingAsked === 'boolean' ? { namingAsked: info.namingAsked } : {}),
      ...(typeof info.credentialMasking === 'boolean' ? { credentialMasking: info.credentialMasking } : {}),
      seq: 0,
    }
  }

  status(): TransportStatus {
    const state = this.statePayload()
    return {
      mode: 'web', state,
      session: this.client.session,
      viaRelay: state.via_relay, usesRelayHttp: state.uses_relay_http, httpBase: state.http_base,
    }
  }

  viaRelay(): boolean { return this.client.viaRelay() }
  usesRelayHttp(): boolean { return this.client.usesRelayHttp() }
  httpBase(): string { return this.client.httpBase() }
  answeredBy(): 'mac' | 'phone' | 'computer' | null { return this.client.answeredBy() }
  ticketSrc(path: string, opts?: { fresh?: boolean; retries?: number }): Promise<string> { return this.client.ticketSrc(path, opts) }
  dropTicket(path: string): void { this.client.dropTicket(path) }
  bulkRoute(path: string, size?: number): { url: string; direct: boolean; conn?: boolean } { return this.client.bulkRoute(path, size) }
  deleteUpload(uploadId: string): Promise<boolean> { return this.client.deleteUpload(uploadId) }

  async openWs(path: string, protocols: string[] = []): Promise<TransportWsHandle> {
    if (hasTunnel()) {
      const h = openTunnelWsHandle(path, protocols)
      if (h) {
        return {
          send: (d) => h.send(d),
          close: () => h.close(),
          onMessage: (fn) => { h.onMessage(fn) },
          onClose: (fn) => { h.onClose(fn) },
        }
      }
    }
    const base = this.httpBase()
    const url = base.replace(/^http/, 'ws') + path
    const sock = new WebSocket(url, protocols)
    sock.binaryType = 'arraybuffer'
    const msgFns: Array<(d: string | Uint8Array) => void> = []
    const closeFns: Array<(code: number, reason: string) => void> = []
    let closed = false
    const finish = (code: number, reason: string) => {
      if (closed) return
      closed = true
      closeFns.forEach((fn) => fn(code, reason))
    }
    sock.onmessage = (ev) => {
      const data = typeof ev.data === 'string' ? ev.data : new Uint8Array(ev.data as ArrayBuffer)
      msgFns.forEach((fn) => fn(data))
    }
    sock.onclose = (ev) => finish(ev.code, ev.reason ?? '')
    sock.onerror = () => finish(1006, 'error')
    return {
      send: (d) => { if (sock.readyState === WebSocket.OPEN) sock.send(d as string | ArrayBuffer) },
      close: (code = 1000, reason = '') => { try { sock.close(code, reason) } catch { /* ignore */ } finish(code, reason) },
      onMessage: (fn) => { msgFns.push(fn) },
      onClose: (fn) => { closeFns.push(fn) },
    }
  }
}

export { TransportError }
