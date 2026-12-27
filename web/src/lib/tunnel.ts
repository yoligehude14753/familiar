// Noise 通道里的 HTTP（core/src/pam/mesh/tunnel.py，proto/CONTRACT.md「Noise 里的 HTTP」）：页面端。
// Service Worker（public/sw.js）拦下同源的数据请求（附件、产物、安装包、截图、网页产物），经 postMessage 交给这里，
// 这里在当前 Noise 连接上开一条流转给 Core，回应按块回给 Service Worker。没有 Noise 连接时回 notunnel，SW 照常走网络。
// 流帧：4 字节 stream_id（大端，本端奇数）+ 1 字节类型 + 负载；1 REQ 2 BODY 3 END 4 RES（{status, headers, length}）5 DATA 6 FIN 7 RESET 8 ACK（流控）
// 带 X-Pam-Bulk: 1 的请求（大文件直连，lib/bulkRoute.ts）SW 不拦；X-Pam-Bulk: conn 的转给页面后走第二条加密连接（lib/bulkConn.ts）。WS 流（openWs，REQ 带 ws:true）：BODY / DATA 负载首字节是标志（0x01 文本 / 0x02 二进制，0x80 末块）。只连着中继时云电脑查看页的
// 两条 WebSocket（/v1/ws、/v1/browser/websockify）经 bridgeWsPort 走这里（查看页在 iframe 里，经 MessagePort 收发）。
import type { NoiseSocket } from './noise'
import { STREAM_MAX } from './noise'
import { BULK_CONN } from './bulkRoute'
import { bulkTunnel, touchBulk } from './bulkConn'
import { interceptFailure } from './http'
import type { CoreTransport, TransportWsHandle } from './transport/types'

const REQ = 1, BODY = 2, END = 3, RES = 4, DATA = 5, FIN = 6, RESET = 7, ACK = 8
const ACK_EVERY = 256 * 1024 // 每收 256 KB 回一次 ACK（Core 每条流最多领先 1 MB，tunnel.py WINDOW）
const enc = new TextEncoder(), dec = new TextDecoder()

/** 上传分片大小：小片让发送缓冲的字节数量得准、ping / 聊天消息最多只排在一片后面 */
export const UPLOAD_FRAME = 16 * 1024

/** 聊天连接的发送缓冲里，控制帧（ping、聊天、RPC）前面最多排这么多字节：WS 发送缓冲是先进先出的，旧的 4 MB 上限在 100 KB/s 的线路上 = 40 s，端上据此把线路判死。
 *  比 bulk_min_mb 大的文件另开第二条连接（lib/bulkConn.ts），不在聊天连接上排队；小文件按这个上限等缓冲排空，不需要窗口测速。 */
export const BACKLOG_MAX = 64 * 1024

export interface StreamSink {
  head(status: number, headers: [string, string][]): void
  data(b: Uint8Array): void
  end(): void
  error(code: string): void
  /** true = 401/403 由调用方拿到响应体后用 failureCode + interceptFailure 分流（tunnelFetch）；SW / WS 仍在这里按状态兜底 */
  skipIntercept?: boolean
  /** 调用方已取消（tunnelFetch 的 abort）：上传发块期间据此提前停手，别再往连接里灌字节 */
  cancelled?: () => boolean
}

function frame(sid: number, kind: number, payload?: Uint8Array) {
  const p = payload ?? new Uint8Array(0)
  const out = new Uint8Array(5 + p.length)
  new DataView(out.buffer).setUint32(0, sid, false); out[4] = kind; out.set(p, 5)
  return out
}

export class Tunnel {
  private next = 1
  private sinks = new Map<number, StreamSink>()
  private unacked = new Map<number, number>()

  constructor(private sock: NoiseSocket) {
    sock.onstream = (f) => this.onFrame(f)
  }

  private onFrame(f: Uint8Array) {
    if (f.length < 5) return
    const sid = new DataView(f.buffer, f.byteOffset).getUint32(0, false), kind = f[4], p = f.subarray(5)
    const s = this.sinks.get(sid)
    if (!s) return
    if (kind === RES) { // RES 帧带 length（回应体字节数，M54）：补成 content-length，进度有总数
      const h = JSON.parse(dec.decode(p)), hs: [string, string][] = h.headers ?? []
      // 隧道里跑的也是 HTTP：Service Worker 拦下的附件 / 产物请求回 401 / 403 时走同一套分流
      // （规范 §2.2 契约 A）。这里拿不到回应体，只能按状态码判：401 清态回配对页，403 只提示。
      if ((h.status === 401 || h.status === 403) && !s.skipIntercept) interceptFailure(h.status, undefined)
      if (typeof h.length === 'number') hs.push(['content-length', String(h.length)])
      s.head(h.status, hs)
    }
    else if (kind === DATA) {
      s.data(p.slice())
      const n = (this.unacked.get(sid) ?? 0) + p.length
      if (n >= ACK_EVERY) { const a = new Uint8Array(4); new DataView(a.buffer).setUint32(0, n, false); try { this.sock.sendStream(frame(sid, ACK, a)) } catch { /* 已断 */ } this.unacked.set(sid, 0) }
      else this.unacked.set(sid, n)
    }
    else if (kind === FIN) { this.sinks.delete(sid); this.unacked.delete(sid); s.end() }
    else if (kind === RESET) { this.sinks.delete(sid); let code = 'reset'; try { code = JSON.parse(dec.decode(p)).code } catch { /* 空负载 */ } s.error(code) }
  }

  /** 开一条流；body 按块发，发送缓冲满了就等。返回取消函数 */
  async open(method: string, path: string, headers: [string, string][], body: Uint8Array | null, sink: StreamSink): Promise<() => void> {
    const sid = this.next; this.next += 2
    const cancel = () => { if (this.sinks.delete(sid)) { try { this.sock.sendStream(frame(sid, RESET)) } catch { /* 已断 */ } } }
    this.sinks.set(sid, sink)
    this.sock.sendStream(frame(sid, REQ, enc.encode(JSON.stringify({ method, path, headers, body: body != null, flow: true }))))
    const aborted = () => !!sink.cancelled?.()
    if (body) {
      const step = Math.min(UPLOAD_FRAME, STREAM_MAX) - 5
      for (let i = 0; i < body.length; i += step) {
        // 发送缓冲排到 BACKLOG_MAX 就等：让 ping / 聊天消息不被整段上传压在后面
        while (this.sock.bufferedAmount > BACKLOG_MAX) {
          if (aborted()) { cancel(); return cancel }
          await new Promise((r) => setTimeout(r, 2))
        }
        if (!this.sinks.has(sid) || aborted()) { cancel(); return cancel } // 对端已 RESET / 调用方取消
        this.sock.sendStream(frame(sid, BODY, body.subarray(i, i + step)))
      }
      if (aborted()) { cancel(); return cancel }
      this.sock.sendStream(frame(sid, END))
    }
    return cancel
  }

  /** WebSocket 流：status 101 后 open；之后收发整条消息；对面关了 / 被拒 / 连接断了都只回调一次 close（401 → 4401，其余没打开的 → 1006） */
  openWs(path: string, protocols: string[], sink: WsSink): WsHandle {
    const sid = this.next; this.next += 2
    let opened = false, status = 0, kind = 0, parts: Uint8Array[] = [], done = false
    const finish = (code: number) => { if (done) return; done = true; this.sinks.delete(sid); sink.close(code) }
    this.sinks.set(sid, {
      head: (st, headers) => {
        status = st
        // WS 升级被拒也是 HTTP 回应：401 是令牌不行（清态回配对页），403 是这件事不许做（只提示，不踢人）
        if (st !== 101) { if (st === 401 || st === 403) interceptFailure(st, undefined); return }
        opened = true
        sink.open(headers.find(([k]) => k.toLowerCase() === 'sec-websocket-protocol')?.[1] ?? '')
      },
      data: (b) => {
        if (!opened || !b.length) return
        if (!parts.length) kind = b[0] & 0x0f
        parts.push(b.subarray(1))
        if (!(b[0] & 0x80)) return
        const n = parts.reduce((a, x) => a + x.length, 0), all = new Uint8Array(n)
        let i = 0; for (const x of parts) { all.set(x, i); i += x.length }
        parts = []
        sink.message(kind === WS_TEXT ? dec.decode(all) : all.buffer)
      },
      end: () => finish(opened ? 1000 : status === 401 ? 4401 : 1006),
      error: () => finish(1006),
    })
    this.sock.sendStream(frame(sid, REQ, enc.encode(JSON.stringify({ method: 'GET', path, headers: [], body: true, flow: true, ws: true, protocols }))))
    const max = STREAM_MAX - 6
    return {
      send: (d) => {
        if (done || !opened) return
        const b = typeof d === 'string' ? enc.encode(d) : d, k = typeof d === 'string' ? WS_TEXT : WS_BINARY
        for (let i = 0; i < Math.max(b.length, 1); i += max) {
          const part = b.subarray(i, i + max), out = new Uint8Array(1 + part.length)
          out[0] = k | (i + max >= b.length ? 0x80 : 0); out.set(part, 1)
          this.sock.sendStream(frame(sid, BODY, out))
        }
      },
      close: () => { if (done) return; try { this.sock.sendStream(frame(sid, END)) } catch { /* 已断 */ } finish(1000) },
    }
  }

  /** 在途的流条数（第二条连接据此判空闲） */
  get active() { return this.sinks.size }

  /** 连接断了：所有在途的流都报错，让 SW 那边结束 */
  fail() { for (const s of this.sinks.values()) s.error('disconnected'); this.sinks.clear() }
}

const WS_TEXT = 0x01, WS_BINARY = 0x02
export interface WsSink { open(protocol: string): void; message(data: string | ArrayBuffer): void; close(code: number): void }
export interface WsHandle { send(d: string | Uint8Array): void; close(): void }

let current: Tunnel | null = null
/** Native Transport v1：外壳实现 transport.ws.*（relay tunnel）；页面不构造 WebSocket。 */
let nativeWsTransport: CoreTransport | null = null
/** CoreClient 在原生传输模式下注册/注销（只有声明 ws_tunnel 的外壳才注册）。 */
export function setTunnelTransport(t: CoreTransport | null) { nativeWsTransport = t }
/** 现在有没有 Noise 隧道（查看器决定要不要让查看页走隧道） */
export const hasTunnel = () => !!current
/** 浏览器 Noise 隧道或原生 transport.ws.* 可用（查看页决定 tunnel=1 与 WS 流走哪条）。 */
export const hasWsTunnel = () => !!current || !!nativeWsTransport

/**
 * 查看页（iframe）要一条经隧道的 WebSocket：它发来 {path, protocols} 和一个 MessagePort，这里开 WS 流，消息经端口来回。
 * 端口协议：→ 页 {t:'open', protocol} / {t:'msg', data} / {t:'close', code}；← 页 {t:'send', data} / {t:'close'}。没有隧道立刻回 close 1006。
 */
export function bridgeWsPort(port: MessagePort, path: string, protocols: string[]) {
  const t = current
  if (t) {
    let h: WsHandle | null = null
    h = t.openWs(path, protocols, {
      open: (protocol) => port.postMessage({ t: 'open', protocol }),
      message: (data) => port.postMessage({ t: 'msg', data }, typeof data === 'string' ? [] : [data]),
      close: (code) => { port.postMessage({ t: 'close', code }); port.close(); h = null },
    })
    port.onmessage = (e) => {
      const m = e.data
      if (m?.t === 'send') h?.send(typeof m.data === 'string' ? m.data : new Uint8Array(m.data))
      else if (m?.t === 'close') { h?.close(); h = null }
    }
    return
  }
  const nt = nativeWsTransport
  if (!nt) { port.postMessage({ t: 'close', code: 1006 }); port.close(); return }
  // Native shell owns transport.ws.*: bridge the viewer MessagePort to CoreTransport.openWs.
  let handle: TransportWsHandle | null = null
  let closed = false
  let closeAfterOpen = false
  const queued: Array<string | Uint8Array> = []
  const closePort = (code: number) => {
    if (closed) return
    closed = true
    port.postMessage({ t: 'close', code })
    port.close()
  }
  port.onmessage = (e) => {
    const m = e.data
    if (!m || closed) return
    if (m.t === 'send') {
      const data = typeof m.data === 'string' ? m.data : new Uint8Array(m.data)
      if (handle) handle.send(data)
      else queued.push(data)
    } else if (m.t === 'close') {
      if (handle) handle.close()
      else closeAfterOpen = true
    }
  }
  nt.openWs(path, protocols).then((h) => {
    if (closed) { try { h.close() } catch { /* already closed */ } return }
    handle = h
    h.onMessage((data) => {
      if (closed) return
      if (typeof data === 'string') port.postMessage({ t: 'msg', data })
      else {
        const buf = data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength) as ArrayBuffer
        port.postMessage({ t: 'msg', data: buf }, [buf])
      }
    })
    h.onClose((code) => closePort(code))
    port.postMessage({ t: 'open', protocol: '' })
    for (const q of queued.splice(0)) h.send(q)
    if (closeAfterOpen) { closePort(1000); try { h.close() } catch { /* already closed */ } }
  }).catch(() => closePort(1006))
}
/** Open a tunnel WebSocket stream with delayed callbacks (CoreTransport.openWs / native adapter parity). */
export function openTunnelWsHandle(path: string, protocols: string[] = []): { send(d: string | ArrayBuffer | Uint8Array): void; close(code?: number, reason?: string): void; onMessage(fn: (d: string | Uint8Array) => void): void; onClose(fn: (code: number, reason: string) => void): void } | null {
  const t = current
  if (!t) return null
  const msgFns: Array<(d: string | Uint8Array) => void> = []
  const closeFns: Array<(code: number, reason: string) => void> = []
  const queue: Array<{ kind: 'msg'; data: string | Uint8Array } | { kind: 'close'; code: number }> = []
  let closed = false
  let closedCode = 0
  const h = t.openWs(path, protocols, {
    open: () => {},
    message: (data) => {
      const v = typeof data === 'string' ? data : new Uint8Array(data)
      if (msgFns.length) msgFns.forEach((fn) => fn(v))
      else queue.push({ kind: 'msg', data: v })
    },
    close: (code) => {
      closed = true; closedCode = code
      if (closeFns.length) closeFns.forEach((fn) => fn(code, ''))
      else queue.push({ kind: 'close', code })
    },
  })
  return {
    send: (d) => { h.send(typeof d === 'string' ? d : d instanceof Uint8Array ? d : new Uint8Array(d)) },
    close: () => { h.close() },
    onMessage: (fn) => {
      msgFns.push(fn)
      for (const q of queue.filter((x) => x.kind === 'msg')) fn((q as { data: string | Uint8Array }).data)
      queue.splice(0, queue.length, ...queue.filter((x) => x.kind !== 'msg'))
    },
    onClose: (fn) => {
      closeFns.push(fn)
      if (closed) fn(closedCode, '')
      else for (const q of queue.filter((x) => x.kind === 'close')) fn((q as { code: number }).code, '')
    },
  }
}

/** CoreClient 在 Noise 连上 / 断开时调 */
export function setTunnel(t: Tunnel | null) { current?.fail(); current = t; announce() }

const DROP_HEADERS = /^(host|connection|content-length)$/i

function tunnelHeaders(h: HeadersInit | undefined): [string, string][] {
  const out: [string, string][] = []
  if (!h) return out
  const add = (k: string, v: string) => { if (!DROP_HEADERS.test(k)) out.push([k, v]) }
  if (typeof Headers !== 'undefined' && h instanceof Headers) h.forEach((v, k) => add(k, v))
  else if (Array.isArray(h)) for (const [k, v] of h) add(String(k), String(v))
  else for (const [k, v] of Object.entries(h as Record<string, string>)) if (v != null) add(k, String(v))
  return out
}

async function tunnelBody(body: BodyInit | null | undefined): Promise<Uint8Array | null> {
  if (body == null) return null
  if (body instanceof Uint8Array) return body
  if (body instanceof ArrayBuffer) return new Uint8Array(body)
  if (ArrayBuffer.isView(body)) return new Uint8Array(body.buffer, body.byteOffset, body.byteLength)
  if (typeof body === 'string') return enc.encode(body)
  if (typeof Blob !== 'undefined' && body instanceof Blob) return new Uint8Array(await body.arrayBuffer())
  return new Uint8Array(await new Response(body as BodyInit).arrayBuffer())
}

function abortError(): Error {
  return typeof DOMException !== 'undefined' ? new DOMException('The operation was aborted.', 'AbortError') : Object.assign(new Error('The operation was aborted.'), { name: 'AbortError' })
}

/**
 * 不经网络、直接在当前 Noise 隧道上发一次 HTTP（桌面壳包内 app:// 页面没有 Service Worker，中继又不转普通 HTTP）。
 * 语义与 public/sw.js 的 ask() 一致：头到就 resolve 一个标准 Response，响应体按 DATA 块进 ReadableStream；
 * 101/204/205/304 或 HEAD 不建流；signal abort 时调 Tunnel.open 返回的取消函数并让响应 / 流报 AbortError。
 */
export async function tunnelFetch(path: string, init?: RequestInit): Promise<Response> {
  const t = current
  if (!t) throw new Error('no tunnel')
  const method = (init?.method || 'GET').toUpperCase()
  const headers = tunnelHeaders(init?.headers)
  const signal = init?.signal ?? undefined
  if (signal?.aborted) throw abortError()
  const body = await tunnelBody(init?.body)
  if (signal?.aborted) throw abortError()

  return new Promise<Response>((resolve, reject) => {
    let ctrl: ReadableStreamDefaultController<Uint8Array> | null = null
    let cancel: (() => void) | null = null
    let cancelCalled = false
    let cancelled = false
    let finished = false
    let settled = false
    const stop = () => {
      cancelled = true
      if (cancelCalled) return
      cancelCalled = true
      try { cancel?.() } catch { /* 已断 */ }
    }
    const cleanup = () => { if (signal) signal.removeEventListener('abort', onAbort) }
    const fail = (err: Error) => {
      if (finished) return
      finished = true; cleanup()
      if (ctrl) { try { ctrl.error(err) } catch { /* 已关 */ } }
      else if (!settled) { settled = true; reject(err) }
    }
    const onAbort = () => {
      if (finished) return
      const err = abortError()
      stop()
      if (ctrl) { finished = true; cleanup(); try { ctrl.error(err) } catch { /* 已关 */ } }
      else if (!settled) { finished = true; settled = true; cleanup(); reject(err) }
    }
    if (signal) signal.addEventListener('abort', onAbort, { once: true })

    void t.open(method, path, headers, body, {
      skipIntercept: true,
      cancelled: () => cancelled,
      head: (status, hs) => {
        if (finished || settled) return
        if (signal?.aborted) { onAbort(); return }
        const nobody = [101, 204, 205, 304].includes(status) || method === 'HEAD'
        const stream = nobody ? null : new ReadableStream<Uint8Array>({
          start: (c) => { ctrl = c },
          cancel: () => { if (finished) return; finished = true; cleanup(); stop() },
        })
        try {
          const r = new Response(stream, { status, headers: hs })
          settled = true
          if (nobody) { finished = true; cleanup() }
          resolve(r)
        } catch (e) {
          stop()
          if (!settled) { settled = true; cleanup(); reject(e instanceof Error ? e : new Error(String(e))) }
        }
      },
      data: (b) => { if (!finished && !cancelled) { try { ctrl?.enqueue(b) } catch { /* 流已关 */ } } },
      end: () => { if (finished) return; finished = true; cleanup(); try { ctrl?.close() } catch { /* 已关 */ } },
      error: (code) => fail(new TypeError('tunnel ' + code)),
    }).then((c) => {
      cancel = c
      if (cancelled) c()
    }, (e) => fail(e instanceof Error ? e : new Error(String(e))))
  })
}

function announce() {
  navigator.serviceWorker?.controller?.postMessage({ type: 'pam-tunnel-ready', ready: !!current })
}

/** 注册 Service Worker 并接它转来的请求（只在 HTTPS / localhost 下有 SW；局域网 http 地址没有，照常走网络） */
export function installTunnelBridge() {
  if (!('serviceWorker' in navigator) || !window.isSecureContext) return
  navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => {})
  navigator.serviceWorker.addEventListener('controllerchange', announce)
  navigator.serviceWorker.addEventListener('message', (ev: MessageEvent) => {
    const m = ev.data, port = ev.ports[0]
    if (!m || m.type !== 'pam-tunnel-fetch' || !port) return
    // X-Pam-Bulk: conn：大文件走第二条加密连接（取不到票 / 连不上时退回聊天隧道）；这个头只是页面内选路的标记，不发给 Core
    const conn = (m.headers as [string, string][]).some(([k, v]) => k.toLowerCase() === 'x-pam-bulk' && v === BULK_CONN)
    const headers = (m.headers as [string, string][]).filter(([k]) => k.toLowerCase() !== 'x-pam-bulk')
    if (!current) { port.postMessage({ t: 'notunnel' }); return }
    port.postMessage({ t: 'ack' })
    let cancel: (() => void) | null = null, cancelled = false
    port.onmessage = (e) => { if (e.data?.t === 'cancel') { cancelled = true; cancel?.() } }
    void (async () => {
      const bulk = conn ? await bulkTunnel() : null
      const t = bulk ?? current
      if (!t) throw new Error('no tunnel')
      if (cancelled) return
      touchBulk(bulk)
      const done = (): void => touchBulk(bulk)
      return t.open(m.method, m.path, headers, m.body ? new Uint8Array(m.body) : null, {
        head: (status, h) => port.postMessage({ t: 'head', status, headers: h }),
        data: (b) => port.postMessage({ t: 'data', b }, [b.buffer]),
        end: () => { done(); port.postMessage({ t: 'end' }) },
        error: (code) => { done(); port.postMessage({ t: 'error', code }) },
      })
    })().then((c) => { cancel = c ?? null; if (cancelled) c?.() }, () => port.postMessage({ t: 'error', code: 'send_failed' }))
  })
  announce()
}

/** vnc 页要的隧道 WebSocket：只给它自己用的几条路（Core 那边同样只放这些；screencast 是本机核的 CDP 画面流） */
const TUNNEL_WS = /^\/v1\/(ws(\?|$)|browser\/(websockify|screencast)\?)/
export function openTunnelWs(port: MessagePort, m: { path?: unknown; protocols?: unknown }) {
  const path = typeof m.path === 'string' ? m.path : ''
  if (!TUNNEL_WS.test(path)) { port.postMessage({ t: 'close', code: 1008 }); port.close(); return }
  bridgeWsPort(port, path, Array.isArray(m.protocols) ? m.protocols.filter((x): x is string => typeof x === 'string').slice(0, 4) : [])
}
