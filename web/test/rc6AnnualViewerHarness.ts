// 干什么：RC6 年报访客查看器的 node 测试桩（不碰真浏览器/网络）。
// 给 annual-report-viewer.ts 提供最小 DOM、history 和 WebSocket；WebSocket 另一端用真实 Noise Handshake
// 走完整 msg1/msg2/msg3，测试可以断言查看器清了 fragment、按 host_id 连接、只发指定的 annual_view hello，
// 再注入授权成功或 Core 的 not_found 拒绝帧。只供 web/test/rc6AnnualContract.test.ts 使用。
import './env-stub'
import { sha256 } from '@noble/hashes/sha2.js'
import { x25519 } from '@noble/curves/ed25519.js'
import { Handshake } from '../src/lib/noise'
import { base32, b64uEncode } from '../src/lib/bytes'

const g = globalThis as any
const enc = new TextEncoder()
const dec = new TextDecoder()

function fakeElement(id: string) {
  const listeners: Record<string, Array<(event: any) => void>> = {}
  return {
    id,
    textContent: '',
    style: {} as Record<string, string>,
    children: [] as any[],
    disabled: false,
    append(...nodes: any[]) { this.children.push(...nodes) },
    after(node: any) { this.children.push(node) },
    replaceChildren(...nodes: any[]) { this.children = nodes },
    hidden: false,
    dataset: {} as Record<string, string>,
    href: '',
    srcdoc: '',
    contentWindow: {} as Record<string, unknown>,
    addEventListener(type: string, fn: (event: any) => void) { (listeners[type] ??= []).push(fn) },
    click() { for (const fn of listeners.click ?? []) fn({}) },
    listeners,
  }
}

export const ANNUAL_PUBLIC = x25519.getPublicKey(new Uint8Array(32).fill(7))
export const ANNUAL_HOST = base32(sha256(ANNUAL_PUBLIC).subarray(0, 10))
export const ANNUAL_CORE_PUB = b64uEncode(ANNUAL_PUBLIC)
export const ANNUAL_TOKEN = 'AnnualToken_1234567890ab' // 24 chars, base64url shape
export const ANNUAL_RELAY = 'https://relay.example:8443'
export const ANNUAL_PATH = '/annual-report-viewer.html'
export const ANNUAL_SEARCH = '?lang=zh&keep=query'

export type ViewerConnection = {
  url: string
  hello: any
  helloText: string
  closed: boolean
  closeCode: number | null
  stage: string
  reply(body: unknown): void
}

export type ViewerHarness = {
  elements: Record<string, ReturnType<typeof fakeElement>>
  historyCalls: Array<{ url: string; connectionsAtCall: number }>
  messageListeners: Array<(event: any) => void>
  connections: ViewerConnection[]
  dispatchMessage(data: unknown, source: unknown): void
  fragment: string
}

export function installAnnualViewerHarness(fragment: string = ''): ViewerHarness {
  const fragmentText = fragment || new URLSearchParams({
    relay: ANNUAL_RELAY,
    host_id: ANNUAL_HOST,
    core_pub: ANNUAL_CORE_PUB,
    token: ANNUAL_TOKEN,
  }).toString()
  const elements: Record<string, ReturnType<typeof fakeElement>> = {}
  for (const id of ['status-mark', 'status-title', 'status-detail', 'retry', 'download-app', 'report-frame', 'page-eyebrow', 'page-title', 'page-footer']) {
    elements[id] = fakeElement(id)
  }
  elements.retry.hidden = true
  elements['download-app'].hidden = true
  elements['report-frame'].hidden = true
  elements['report-frame'].contentWindow = { marker: 'report-frame-window' }
  const doc = {
    title: '',
    createElement(tag: string) { return fakeElement(tag) },
    querySelector(selector: string) { return elements[selector.replace(/^#/, '')] ?? null },
    addEventListener() {},
    removeEventListener() {},
    visibilityState: 'visible',
    hidden: false,
  }
  const historyCalls: ViewerHarness['historyCalls'] = []
  const connections: ViewerConnection[] = []
  const messageListeners: ViewerHarness['messageListeners'] = []
  const location = {
    href: `https://site.example${ANNUAL_PATH}${ANNUAL_SEARCH}#${fragmentText}`,
    pathname: ANNUAL_PATH,
    search: ANNUAL_SEARCH,
    hash: `#${fragmentText}`,
    origin: 'https://site.example',
    protocol: 'https:',
    host: 'site.example',
  }
  const history = {
    replaceState(_state: unknown, _title: string, target: string) {
      historyCalls.push({ url: String(target), connectionsAtCall: connections.length })
      const next = new URL(String(target), location.origin)
      location.href = next.href
      location.pathname = next.pathname
      location.search = next.search
      location.hash = next.hash
    },
  }

  class FakeWebSocket {
    binaryType = ''
    bufferedAmount = 0
    onopen: (() => void) | null = null
    onmessage: ((event: { data: ArrayBuffer }) => void) | null = null
    onclose: ((event: { code: number }) => void) | null = null
    onerror: (() => void) | null = null
    private server: Handshake | null = null
    private rx: any = null
    private tx: any = null
    private record: ViewerConnection
    private wsClosed = false

    constructor(url: string) {
      const record: ViewerConnection = {
        url,
        hello: null,
        helloText: '',
        closed: false,
        closeCode: null,
        stage: 'msg1',
        reply: (body: unknown) => {
          if (!this.tx || this.wsClosed) return
          const payload = enc.encode(typeof body === 'string' ? body : JSON.stringify(body))
          const plain = new Uint8Array(1 + payload.length)
          plain[0] = 1 // NoiseSocket 的最后一块标志
          plain.set(payload, 1)
          this.deliver(this.tx.encrypt(new Uint8Array(0), plain))
        },
      }
      this.record = record
      connections.push(record)
      // NoiseSocket 的构造器先 new WebSocket，再挂 ws.onopen；微任务保证挂完再发 msg1。
      queueMicrotask(() => { if (!this.wsClosed) this.onopen?.() })
    }

    send(data: string | ArrayBuffer | Uint8Array) {
      const bytes = data instanceof Uint8Array ? data : new Uint8Array(data as ArrayBuffer)
      if (this.record.stage === 'msg1') {
        this.server = new Handshake(false, new Uint8Array(32).fill(7))
        this.server.read(bytes)
        this.record.stage = 'msg2'
        this.deliver(this.server.write()) // 服务端 msg2：e_s || enc(s_s) || enc(空)
        return
      }
      if (this.record.stage === 'msg2') {
        const payload = this.server!.read(bytes) // 客户端 msg3：静态公钥 + hello
        this.record.helloText = dec.decode(payload)
        this.record.hello = JSON.parse(this.record.helloText)
        this.record.stage = 'ready'
        const [tx, rx] = this.server!.split() // 与 NoiseSocket 同约定：[tx, rx]；服务端非发起方为 [b, a]
        this.rx = rx
        this.tx = tx
      }
    }

    close(code = 1000) {
      if (this.wsClosed) return
      this.wsClosed = true
      this.record.closed = true
      this.record.closeCode = code
    }

    deliver(bytes: Uint8Array) {
      if (this.wsClosed) return
      const copy = new Uint8Array(bytes)
      this.onmessage?.({ data: copy.buffer })
    }
  }

  Object.defineProperty(g, 'window', { value: g, configurable: true, writable: true })
  Object.defineProperty(g, 'document', { value: doc, configurable: true, writable: true })
  Object.defineProperty(g, 'location', { value: location, configurable: true, writable: true })
  Object.defineProperty(g, 'history', { value: history, configurable: true, writable: true })
  g.addEventListener = (type: string, fn: (event: any) => void) => { if (type === 'message') messageListeners.push(fn) }
  g.removeEventListener = () => {}
  g.WebSocket = FakeWebSocket

  return {
    elements,
    historyCalls,
    messageListeners,
    connections,
    dispatchMessage(data: unknown, source: unknown) {
      for (const fn of messageListeners) fn({ data, source })
    },
    fragment: fragmentText,
  }
}

export const viewerHarness = installAnnualViewerHarness()

export async function waitUntil(cond: () => boolean, timeoutMs = 1000): Promise<void> {
  const start = Date.now()
  while (!cond()) {
    if (Date.now() - start > timeoutMs) throw new Error('waitUntil timeout')
    await new Promise((resolve) => setTimeout(resolve, 5))
  }
}
