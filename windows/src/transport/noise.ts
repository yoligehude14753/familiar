// Noise_XX_25519_AESGCM_SHA256 (same wire protocol as core/src/pam/identity/noise.py and web/src/lib/noise.ts)
// plus the HTTP / WebSocket stream framing used inside a Noise connection to reach a Core behind the relay.
// Implemented with Node's built-in crypto so Electron main has no extra runtime dependency.
import {
  createCipheriv,
  createDecipheriv,
  createHash,
  createHmac,
  createPrivateKey,
  createPublicKey,
  diffieHellman,
  generateKeyPairSync,
  randomBytes,
} from 'node:crypto'

const PROTOCOL = Buffer.from('Noise_XX_25519_AESGCM_SHA256', 'utf8')
const TAG = 16
const DH = 32
const MAX_MSG = 65535
const CHUNK = MAX_MSG - TAG - 1 - 18
export const STREAM_MAX = CHUNK
const MAX_FRAME = 16 * 1024 * 1024
export const PIN_MISMATCH = 4010
const PKCS8_X25519_PREFIX = Buffer.from('302e020100300506032b656e04220420', 'hex')
const SPKI_X25519_PREFIX = Buffer.from('302a300506032b656e032100', 'hex')

function cat(...parts: Uint8Array[]): Uint8Array {
  const total = parts.reduce((n, p) => n + p.length, 0)
  const out = new Uint8Array(total)
  let i = 0
  for (const p of parts) { out.set(p, i); i += p.length }
  return out
}

function eq(a: Uint8Array, b: Uint8Array): boolean {
  return a.length === b.length && a.every((v, i) => v === b[i])
}

function hkdf(ck: Uint8Array, ikm: Uint8Array): [Uint8Array, Uint8Array] {
  const tk = createHmac('sha256', ck).update(ikm).digest()
  const o1 = createHmac('sha256', tk).update(Buffer.from([1])).digest()
  const o2 = createHmac('sha256', tk).update(cat(o1, Buffer.from([2]))).digest()
  return [new Uint8Array(o1), new Uint8Array(o2)]
}

function sha256(data: Uint8Array): Uint8Array {
  return new Uint8Array(createHash('sha256').update(data).digest())
}

function x25519Private(raw: Uint8Array) {
  return createPrivateKey({ key: Buffer.concat([PKCS8_X25519_PREFIX, Buffer.from(raw)]), format: 'der', type: 'pkcs8' })
}

function x25519Public(raw: Uint8Array) {
  return createPublicKey({ key: Buffer.concat([SPKI_X25519_PREFIX, Buffer.from(raw)]), format: 'der', type: 'spki' })
}

function rawPublicOf(privateKey: ReturnType<typeof x25519Private>): Buffer {
  const jwk = createPublicKey(privateKey).export({ format: 'jwk' }) as { x?: string }
  if (!jwk.x) throw new Error('x25519 public key export failed')
  return Buffer.from(jwk.x, 'base64url')
}

function randomSecretKey(): Buffer {
  const { privateKey } = generateKeyPairSync('x25519')
  const jwk = privateKey.export({ format: 'jwk' }) as { d?: string }
  if (!jwk.d) return randomBytes(32)
  return Buffer.from(jwk.d, 'base64url')
}

function dh(privateRaw: Uint8Array, publicRaw: Uint8Array): Uint8Array {
  return new Uint8Array(diffieHellman({ privateKey: x25519Private(privateRaw), publicKey: x25519Public(publicRaw) }))
}

function publicFromPrivate(privateRaw: Uint8Array): Buffer {
  return rawPublicOf(x25519Private(privateRaw))
}

function b64urlDecode(s: string): Buffer {
  return Buffer.from(s.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((s.length + 3) % 4), 'base64')
}

export const b64u = (s: string): Uint8Array => new Uint8Array(b64urlDecode(s))

export class Cipher {
  n = 0
  constructor(public k: Uint8Array | null = null) {}

  private nonce(): Buffer {
    const b = Buffer.alloc(12)
    b.writeBigUInt64BE(BigInt(this.n), 4) // AES-GCM: big-endian counter in the last 8 bytes
    return b
  }

  encrypt(ad: Uint8Array, pt: Uint8Array): Uint8Array {
    if (!this.k) return pt
    const c = createCipheriv('aes-256-gcm', this.k, this.nonce(), { authTagLength: TAG })
    if (ad.length) c.setAAD(ad)
    const out = Buffer.concat([c.update(pt), c.final(), c.getAuthTag()])
    this.n++
    return new Uint8Array(out)
  }

  decrypt(ad: Uint8Array, ct: Uint8Array): Uint8Array {
    if (!this.k) return ct
    if (ct.length < TAG) throw new Error('ciphertext too short')
    const d = createDecipheriv('aes-256-gcm', this.k, this.nonce(), { authTagLength: TAG })
    d.setAuthTag(Buffer.from(ct.subarray(ct.length - TAG)))
    if (ad.length) d.setAAD(ad)
    const out = Buffer.concat([d.update(Buffer.from(ct.subarray(0, ct.length - TAG))), d.final()])
    this.n++
    return new Uint8Array(out)
  }
}

/** Noise XX handshake (initiator side, same as web NoiseSocket / Core gateway). */
export class Handshake {
  h: Uint8Array
  ck: Uint8Array
  c = new Cipher()
  step = 0
  e: Uint8Array | null = null
  re: Uint8Array | null = null
  rs: Uint8Array | null = null
  private readonly staticRaw: Buffer
  private readonly eFixed?: Uint8Array

  constructor(public initiator: boolean, s: Uint8Array, prologue = new Uint8Array(0), eFixed?: Uint8Array) {
    const h = new Uint8Array(32)
    h.set(PROTOCOL)
    this.h = h
    this.ck = new Uint8Array(h)
    this.staticRaw = Buffer.from(s)
    this.eFixed = eFixed
    this.mixHash(prologue)
  }

  private mixHash(d: Uint8Array): void { this.h = sha256(cat(this.h, d)) }
  private mixKey(ikm: Uint8Array): void {
    const [ck, k] = hkdf(this.ck, ikm)
    this.ck = ck
    this.c = new Cipher(k)
  }
  private enc(pt: Uint8Array): Uint8Array {
    const c = this.c.encrypt(this.h, pt)
    this.mixHash(c)
    return c
  }
  private dec(ct: Uint8Array): Uint8Array {
    const p = this.c.decrypt(this.h, ct)
    this.mixHash(ct)
    return p
  }
  private newE(): Buffer {
    this.e = this.eFixed ? Buffer.from(this.eFixed) : randomSecretKey()
    const pe = publicFromPrivate(this.e)
    this.mixHash(pe)
    return pe
  }

  write(payload = new Uint8Array(0)): Uint8Array {
    const parts: Uint8Array[] = []
    if (this.step === 0) {
      parts.push(this.newE())
    } else if (this.step === 1) {
      parts.push(this.newE())
      this.mixKey(dh(this.e!, this.re!))
      parts.push(this.enc(publicFromPrivate(this.staticRaw)))
      this.mixKey(dh(this.staticRaw, this.re!))
    } else if (this.step === 2) {
      parts.push(this.enc(publicFromPrivate(this.staticRaw)))
      this.mixKey(dh(this.staticRaw, this.re!))
    } else {
      throw new Error('handshake done')
    }
    parts.push(this.enc(payload))
    this.step++
    return cat(...parts)
  }

  read(m: Uint8Array): Uint8Array {
    if (m.length > MAX_MSG) throw new Error('too large')
    if (this.step === 0) {
      this.re = m.slice(0, DH)
      m = m.slice(DH)
      this.mixHash(this.re)
    } else if (this.step === 1) {
      this.re = m.slice(0, DH)
      m = m.slice(DH)
      this.mixHash(this.re)
      this.mixKey(dh(this.e!, this.re))
      this.rs = this.dec(m.slice(0, DH + TAG))
      m = m.slice(DH + TAG)
      this.mixKey(dh(this.e!, this.rs))
    } else if (this.step === 2) {
      this.rs = this.dec(m.slice(0, DH + TAG))
      m = m.slice(DH + TAG)
      this.mixKey(dh(this.e!, this.rs))
    } else {
      throw new Error('handshake done')
    }
    const p = this.dec(m)
    this.step++
    return p
  }

  split(): [Cipher, Cipher] {
    const [k1, k2] = hkdf(this.ck, new Uint8Array(0))
    const a = new Cipher(k1)
    const b = new Cipher(k2)
    return this.initiator ? [a, b] : [b, a]
  }
}

export interface NoiseSocketCallbacks {
  onopen?: () => void
  onmessage?: (m: { data: string }) => void
  onclose?: (e: { code: number }) => void
  onerror?: () => void
  onstream?: (f: Uint8Array) => void
  onrx?: () => void
}

type WebSocketCtor = new (url: string, protocols?: string | string[]) => any

function defaultWebSocket(): WebSocketCtor | undefined {
  return (globalThis as { WebSocket?: WebSocketCtor }).WebSocket
}

function bytesOf(data: unknown): Uint8Array {
  if (Buffer.isBuffer(data)) return new Uint8Array(data)
  if (data instanceof Uint8Array) return new Uint8Array(data)
  if (data instanceof ArrayBuffer) return new Uint8Array(data)
  if (ArrayBuffer.isView(data)) return new Uint8Array(data.buffer, data.byteOffset, data.byteLength)
  if (typeof data === 'string') return new TextEncoder().encode(data)
  throw new Error('unsupported websocket frame')
}

/** Browser/Electron WebSocket shape over Noise: first send() becomes msg3 (carries hello); later frames are encrypted. */
export class NoiseSocket {
  static readonly CONNECTING = 0
  static readonly OPEN = 1
  static readonly CLOSING = 2
  static readonly CLOSED = 3
  readyState = 0
  onopen: (() => void) | null = null
  onmessage: ((m: { data: string }) => void) | null = null
  onclose: ((e: { code: number }) => void) | null = null
  onerror: (() => void) | null = null
  onstream: ((f: Uint8Array) => void) | null = null
  onrx: (() => void) | null = null
  private ws: any
  private hs: Handshake
  private tx: Cipher | null = null
  private rx: Cipher | null = null
  private buf: Uint8Array[] = []
  private bufLen = 0
  private gotMsg2 = false
  private closed = false

  constructor(url: string, pin: Uint8Array, opts: { WebSocket?: WebSocketCtor; callbacks?: NoiseSocketCallbacks; staticKey?: Uint8Array; ephemeralKey?: Uint8Array } = {}) {
    const WS = opts.WebSocket ?? defaultWebSocket()
    if (!WS) throw new Error('WebSocket is not available')
    const cb = opts.callbacks
    if (cb) {
      this.onopen = cb.onopen ?? null
      this.onmessage = cb.onmessage ?? null
      this.onclose = cb.onclose ?? null
      this.onerror = cb.onerror ?? null
      this.onstream = cb.onstream ?? null
      this.onrx = cb.onrx ?? null
    }
    this.hs = new Handshake(true, opts.staticKey ?? randomBytes(32), new Uint8Array(0), opts.ephemeralKey)
    const pinCopy = new Uint8Array(pin)
    this.pinKey = pinCopy
    this.ws = new WS(url)
    try { this.ws.binaryType = 'arraybuffer' } catch { /* fake sockets may not expose it */ }
    const assign = (name: string, fn: (arg?: any) => void) => {
      if (typeof this.ws.addEventListener === 'function') {
        this.ws.addEventListener(name, (ev: any) => fn(ev))
      } else {
        // Fake/injected WebSocket objects use onopen/onmessage properties.
        (this.ws as any)[name] = (ev: any) => fn(ev)
      }
    }
    // Node's undici WebSocket and browser WebSockets both support on* properties; injected fakes do too.
    if (typeof this.ws.addEventListener !== 'function') {
      this.ws.onopen = () => {
        try { this.ws.send(this.hs.write()) } catch { this.finish(1006) }
      }
      this.ws.onmessage = (ev: any) => this.onData(bytesOf(ev?.data ?? ev))
      this.ws.onclose = (ev: any) => this.finish(Number(ev?.code ?? 1000))
      this.ws.onerror = () => this.onerror?.()
    } else {
      assign('open', () => {
        try { this.ws.send(this.hs.write()) } catch { this.finish(1006) }
      })
      assign('message', (ev: any) => this.onData(bytesOf(ev?.data ?? ev)))
      assign('close', (ev: any) => this.finish(Number(ev?.code ?? 1000)))
      assign('error', () => this.onerror?.())
    }
  }

  private onData(b: Uint8Array): void {
    if (this.closed) return
    try {
      this.onrx?.()
      if (!this.gotMsg2) {
        this.hs.read(b)
        this.gotMsg2 = true
        if (!this.hs.rs || !eq(this.hs.rs, this.pin())) {
          try { this.ws.close(1000) } catch { /* already closed */ }
          this.finish(PIN_MISMATCH)
          return
        }
        this.readyState = 1
        this.onopen?.()
        return
      }
      if (!this.rx) return
      const pt = this.rx.decrypt(new Uint8Array(0), b)
      const flag = pt[0]
      if (flag & 4) {
        this.onstream?.(pt.subarray(1))
        return
      }
      this.buf.push(pt.subarray(1))
      this.bufLen += pt.length - 1
      if (this.bufLen > MAX_FRAME) throw new Error('frame too large')
      if (flag & 1) {
        const all = cat(...this.buf)
        this.buf = []
        this.bufLen = 0
        if (!(flag & 2)) this.onmessage?.({ data: new TextDecoder().decode(all) })
      }
    } catch {
      try { this.ws.close(1000) } catch { /* already closed */ }
      this.finish(1002)
    }
  }

  private pinKey: Uint8Array = new Uint8Array(0)
  setPin(pin: Uint8Array): void { this.pinKey = new Uint8Array(pin) }
  private pin(): Uint8Array { return this.pinKey }

  send(s: string): void {
    if (this.readyState !== 1) return
    const data = Buffer.from(s, 'utf8')
    if (!this.tx) {
      try {
        this.ws.send(this.hs.write(data))
        ;[this.tx, this.rx] = this.hs.split()
      } catch {
        this.finish(1006)
      }
      return
    }
    for (let i = 0; i < Math.max(data.length, 1); i += CHUNK) {
      const part = data.subarray(i, i + CHUNK)
      const flag = i + CHUNK >= data.length ? 1 : 0
      this.ws.send(this.tx.encrypt(new Uint8Array(0), cat(new Uint8Array([flag]), part)))
    }
  }

  sendBytes(b: Uint8Array): boolean {
    if (this.readyState !== 1 || !this.tx) return false
    const data = Buffer.from(b)
    for (let i = 0; i < Math.max(data.length, 1); i += CHUNK) {
      const part = data.subarray(i, i + CHUNK)
      const flag = (i + CHUNK >= data.length ? 1 : 0) | 2
      this.ws.send(this.tx.encrypt(new Uint8Array(0), cat(new Uint8Array([flag]), part)))
    }
    return true
  }

  sendStream(f: Uint8Array): void {
    if (this.readyState !== 1 || !this.tx) throw new Error('noise not open')
    if (f.length > CHUNK) throw new Error('stream frame too large')
    this.ws.send(this.tx.encrypt(new Uint8Array(0), cat(new Uint8Array([5]), f)))
  }

  get bufferedAmount(): number { return Number(this.ws?.bufferedAmount ?? 0) }

  close(code = 1000): void {
    try { this.ws.close(code) } catch { /* already closed */ }
    this.finish(code)
  }

  private finish(code: number): void {
    if (this.closed) return
    this.closed = true
    this.readyState = 3
    this.onclose?.({ code })
  }
}

// ---- HTTP / WebSocket tunnel inside a Noise connection (same framing as web/src/lib/tunnel.ts) ----
const REQ = 1
const BODY = 2
const END = 3
const RES = 4
const DATA = 5
const FIN = 6
const RESET = 7
const ACK = 8
const ACK_EVERY = 256 * 1024
const UPLOAD_FRAME = 16 * 1024
const BACKLOG_MAX = 64 * 1024
const WS_TEXT = 0x01
const WS_BINARY = 0x02

export interface TunnelHttpResult {
  status: number
  headers: Record<string, string>
  body: Uint8Array
}

export interface TunnelWsHandlers {
  open?: (protocol: string) => void
  message?: (data: string | Uint8Array) => void
  close?: (code: number, reason?: string) => void
  error?: (code: string) => void
}

export interface TunnelHttpHandlers {
  head?: (status: number, headers: Record<string, string>) => void
  data?: (chunk: Uint8Array) => void
  end?: () => void
  error?: (code: string, message?: string) => void
}

export interface TunnelHttpHandle {
  cancel(): void
}

interface TunnelSink {
  kind: 'http' | 'ws'
  head?: (status: number, headers: Record<string, string>, length?: number) => void
  data?: (chunk: Uint8Array) => void
  end?: () => void
  error?: (code: string) => void
  unacked?: number
}

export class NoiseTunnel {
  private next = 1
  private sinks = new Map<number, TunnelSink>()

  constructor(private sock: NoiseSocket) {
    sock.onstream = (f) => this.onFrame(f)
  }

  private frame(sid: number, kind: number, payload?: Uint8Array): Uint8Array {
    const p = payload ?? new Uint8Array(0)
    const out = new Uint8Array(5 + p.length)
    new DataView(out.buffer).setUint32(0, sid, false)
    out[4] = kind
    out.set(p, 5)
    return out
  }

  private onFrame(f: Uint8Array): void {
    if (f.length < 5) return
    const sid = new DataView(f.buffer, f.byteOffset, f.byteLength).getUint32(0, false)
    const kind = f[4]
    const p = f.subarray(5)
    const s = this.sinks.get(sid)
    if (!s) return
    if (kind === RES) {
      try {
        const h = JSON.parse(Buffer.from(p).toString('utf8')) as { status?: number; headers?: [string, string][] | Record<string, string>; length?: number }
        const headers: Record<string, string> = {}
        if (Array.isArray(h.headers)) for (const pair of h.headers) if (Array.isArray(pair) && pair.length >= 2) headers[String(pair[0])] = String(pair[1])
        else if (h.headers && typeof h.headers === 'object') for (const [k, v] of Object.entries(h.headers)) headers[String(k)] = String(v)
        s.head?.(Number(h.status ?? 0), headers, typeof h.length === 'number' ? h.length : undefined)
      } catch {
        s.head?.(0, {})
      }
    } else if (kind === DATA) {
      const chunk = p.slice()
      s.data?.(chunk)
      const n = (s.unacked ?? 0) + chunk.length
      if (n >= ACK_EVERY) {
        const a = new Uint8Array(4)
        new DataView(a.buffer).setUint32(0, n, false)
        try { this.sock.sendStream(this.frame(sid, ACK, a)) } catch { /* closed */ }
        s.unacked = 0
      } else {
        s.unacked = n
      }
    } else if (kind === FIN) {
      this.sinks.delete(sid)
      s.end?.()
    } else if (kind === RESET) {
      this.sinks.delete(sid)
      let code = 'reset'
      try { code = String((JSON.parse(Buffer.from(p).toString('utf8')) as { code?: string }).code || 'reset') } catch { /* empty */ }
      s.error?.(code)
    }
  }

  private async sendSid(sid: number, kind: number, payload?: Uint8Array): Promise<void> {
    const step = Math.min(UPLOAD_FRAME, STREAM_MAX) - 5
    if (payload && payload.length > step) {
      for (let i = 0; i < payload.length; i += step) {
        while (this.sock.bufferedAmount > BACKLOG_MAX) await new Promise((r) => setTimeout(r, 2))
        if (!this.sinks.has(sid)) return
        this.sock.sendStream(this.frame(sid, kind, payload.subarray(i, i + step)))
      }
    } else if (payload && payload.length) {
      this.sock.sendStream(this.frame(sid, kind, payload))
    } else {
      this.sock.sendStream(this.frame(sid, kind))
    }
  }

  /** Open a streaming HTTP request over the Noise stream tunnel; cancel() sends RESET and settles error('cancelled'). */
  openHttp(method: string, path: string, headers: Record<string, string> = {}, body: Uint8Array | null = null,
    handlers: TunnelHttpHandlers = {}, opts: { signal?: AbortSignal } = {}): TunnelHttpHandle {
    const sid = this.next
    this.next += 2
    const drop = /^(host|connection|content-length|transfer-encoding)$/i
    const pairs = Object.entries(headers).filter(([k]) => !drop.test(k)).map(([k, v]) => [k, String(v)]) as [string, string][]
    let done = false
    let onAbort: (() => void) | null = null
    const cleanup = () => {
      if (done) return
      done = true
      this.sinks.delete(sid)
      if (onAbort) opts.signal?.removeEventListener('abort', onAbort)
    }
    const cancel = (notify = true) => {
      if (done) return
      cleanup()
      try { this.sock.sendStream(this.frame(sid, RESET, new Uint8Array(Buffer.from(JSON.stringify({ code: 'cancelled' }), 'utf8')))) } catch { /* closed */ }
      if (notify) handlers.error?.('cancelled')
    }
    onAbort = () => cancel(true)
    opts.signal?.addEventListener('abort', onAbort, { once: true })
    this.sinks.set(sid, {
      kind: 'http',
      head: (st, hs) => { if (!done) handlers.head?.(st, hs) },
      data: (b) => { if (!done) handlers.data?.(b) },
      end: () => {
        if (done) return
        cleanup()
        handlers.end?.()
      },
      error: (code) => {
        if (done) return
        cleanup()
        handlers.error?.(code)
      },
    })
    try {
      this.sock.sendStream(this.frame(sid, REQ, new Uint8Array(Buffer.from(JSON.stringify({ method: method.toUpperCase(), path, headers: pairs, body: body != null, flow: true }), 'utf8'))))
      if (body != null) {
        void this.sendSid(sid, BODY, body).then(() => {
          if (!done && this.sinks.has(sid)) this.sock.sendStream(this.frame(sid, END))
        }).catch((e) => {
          if (done) return
          cleanup()
          handlers.error?.(e instanceof Error ? e.message : String(e))
        })
      }
    } catch (e) {
      if (!done) {
        cleanup()
        handlers.error?.(e instanceof Error ? e.message : String(e))
      }
    }
    return { cancel: () => cancel(true) }
  }

  /** Perform a buffered HTTP request over the Noise stream tunnel. */
  async request(method: string, path: string, headers: Record<string, string> = {}, body: Uint8Array | null = null,
    opts: { signal?: AbortSignal } = {}): Promise<TunnelHttpResult> {
    const chunks: Uint8Array[] = []
    let status = 0
    let respHeaders: Record<string, string> = {}
    return new Promise<TunnelHttpResult>((resolve, reject) => {
      this.openHttp(method, path, headers, body, {
        head: (st, hs) => { status = st; respHeaders = hs },
        data: (b) => { chunks.push(b) },
        end: () => resolve({ status, headers: respHeaders, body: Buffer.concat(chunks.map((c) => Buffer.from(c))) }),
        error: (code) => reject(new Error(code)),
      }, opts)
    })
  }

  openWs(path: string, protocols: string[], handlers: TunnelWsHandlers): { send(data: string | Uint8Array): void; close(): void } {
    const sid = this.next
    this.next += 2
    let opened = false
    let done = false
    let status = 0
    let kind = 0
    let parts: Uint8Array[] = []
    const finish = (code: number) => {
      if (done) return
      done = true
      this.sinks.delete(sid)
      handlers.close?.(code)
    }
    this.sinks.set(sid, {
      kind: 'ws',
      head: (st, hs) => {
        status = st
        if (st !== 101) {
          const code = st === 401 || st === 403 ? 'unauthorized' : st >= 500 ? 'network' : 'bad_request'
          handlers.error?.(code)
          return
        }
        opened = true
        const key = Object.keys(hs || {}).find((k) => k.toLowerCase() === 'sec-websocket-protocol')
        handlers.open?.(key ? String(hs[key] || '') : '')
      },
      data: (b) => {
        if (!opened || !b.length) return
        if (!parts.length) kind = b[0] & 0x0f
        parts.push(b.subarray(1))
        if (!(b[0] & 0x80)) return
        const all = Buffer.concat(parts.map((x) => Buffer.from(x)))
        parts = []
        handlers.message?.(kind === WS_TEXT ? all.toString('utf8') : new Uint8Array(all))
      },
      end: () => finish(opened ? 1000 : status === 401 ? 4401 : 1006),
      error: () => finish(1006),
    })
    try {
      this.sock.sendStream(this.frame(sid, REQ, new Uint8Array(Buffer.from(JSON.stringify({ method: 'GET', path, headers: [], body: true, flow: true, ws: true, protocols }), 'utf8'))))
    } catch {
      finish(1006)
    }
    const enc = new TextEncoder()
    const max = STREAM_MAX - 6
    return {
      send: (d) => {
        if (done || !opened) return
        const b = typeof d === 'string' ? enc.encode(d) : d
        const k = typeof d === 'string' ? WS_TEXT : WS_BINARY
        for (let i = 0; i < Math.max(b.length, 1); i += max) {
          const part = b.subarray(i, i + max)
          const out = new Uint8Array(1 + part.length)
          out[0] = k | (i + max >= b.length ? 0x80 : 0)
          out.set(part, 1)
          try { this.sock.sendStream(this.frame(sid, BODY, out)) } catch { /* closed */ }
        }
      },
      close: () => {
        if (done) return
        try { this.sock.sendStream(this.frame(sid, END)) } catch { /* closed */ }
        finish(1000)
      },
    }
  }

  fail(): void {
    for (const s of this.sinks.values()) s.error?.('disconnected')
    this.sinks.clear()
  }
}
