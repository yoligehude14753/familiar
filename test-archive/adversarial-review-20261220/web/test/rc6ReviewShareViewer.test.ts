// 干什么：RC6 第二轮 W29/W30 分享可用性、访客查看器片段切换代次、桌面平台分享能力和预览桥 Esc 优先级的行为回归。
// 怎么跑（仓库根）：web/test/run_all.sh rc6ReviewShareViewer
// 需要：web/node_modules；不连真实 Core / 网络。查看器使用真实 Noise 握手桩，桥用注入脚本的事件冒泡状态机执行。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { runInNewContext } from 'node:vm'
import { sha256 } from '@noble/hashes/sha2.js'
import { x25519 } from '@noble/curves/ed25519.js'
import { Handshake } from '../src/lib/noise'
import { base32, b64uEncode } from '../src/lib/bytes'
import { withPreviewBridge } from '../src/pages/ArtifactView'
import {
  ANNUAL_REPORT_SHARE_TARGETS, ANNUAL_REPORT_SHARE_TEXT, PLATFORM_SHARE_UA_TOKEN,
  annualReportShareContent, annualReportShareCopy, appLinkErrorState, appLinkState,
  copyValidatedShareContent, copyValidatedUrl, currentPlatformShareAvailable, platformShareAvailable,
  shareLinkErrorState, shareLinkState, sharePanelView, sharedLinkUrlOf,
} from '../src/lib/annualReportShare'
import {
  PLATFORM_SHARE_URLS, PLATFORM_SHARE_UA_TOKEN as WINDOWS_UA_TOKEN, handleWindowOpen,
  isPlatformShareUrl, navigationVerdict, windowOpenTarget,
} from '../../windows/src/navigation'

const URL_FULL = 'https://familiar.example/annual-report-viewer.html'
  + '#relay=https%3A%2F%2Frelay.example&host_id=h-1&core_pub=pubKey&token=tok_annual'

test('W29 复现：旧卡分享收到 stale/conflict 不得把响应里的 share_url 当作成功链接', () => {
  for (const error of ['stale', 'conflict']) {
    const state = shareLinkState({ ok: false, error, share_url: URL_FULL, shared: true })
    assert.equal(state.kind, 'stale', `${error} 必须进入旧报告状态`)
    const view = sharePanelView(state, true)
    assert.equal(view.showLink, false)
    assert.equal(view.showFullCopy, false)
    assert.equal(view.showPlatforms, false)
    assert.equal(view.showSystemShare, false)
  }
})

test('W30 复现：桌面壳不能调起自定义平台协议时，分享面板必须提供可兑现的复制/手动粘贴降级', () => {
  const view = sharePanelView({ kind: 'ready', url: URL_FULL }, true, false)
  assert.equal(view.showPlatforms, false)
  assert.equal(view.showFullCopy, true)
  assert.equal(view.showPlatformManualHint, true)
  assert.equal(view.showManualHint, false)
})

test('W29 分享可用性：stale/conflict/非 ok/无有效 URL 不产生可复制链接或成功状态', () => {
  const publishStale = {
    ok: false, error: 'stale', code: 'stale', stale: true, conflict: true,
    artifact_id: 'a1', presentation_id: 'p1', shared: true, available: false, copyable: false,
    visitor_url: null, app_url_available: false, unavailable: 'stale',
    share_url: URL_FULL, annual_view_url: URL_FULL, url: 'https://familiar.example/#/artifacts?a=a1',
    message: '这张年报卡片来自旧版本，请打开最新报告后再分享',
  }
  for (const response of [
    publishStale,
    { ...publishStale, error: 'conflict', code: 'conflict', stale: false },
    { ...publishStale, error: '', ok: true },
    { ...publishStale, error: 'stale_artifact', stale: false, conflict: false, ok: undefined },
  ]) {
    const state = shareLinkState(response)
    assert.equal(state.kind, 'stale')
    assert.equal('url' in state, false)
    const view = sharePanelView(state, true)
    assert.deepEqual(
      [view.showLink, view.showText, view.showFullCopy, view.showPlatforms, view.showSystemShare, view.showOpenLatest],
      [false, false, false, false, false, true],
    )
  }
  assert.equal(shareLinkState({ ok: false, error: 'offline', share_url: URL_FULL }).kind, 'retry')
  assert.equal(shareLinkState({ ok: false, share_url: URL_FULL }).kind, 'retry')
  assert.equal(shareLinkState({ ok: true, url: 'https://familiar.example/#/artifacts?a=a1' }).kind, 'retry')
  assert.equal(shareLinkState({ ok: true, available: true, copyable: true, visitor_url: URL_FULL, share_url: URL_FULL }).kind, 'ready')
  assert.equal(shareLinkState({ ok: true, available: true, copyable: true, visitor_url: URL_FULL }).kind, 'ready')
  assert.equal(shareLinkState({ ok: true, available: true, copyable: true, share_url: URL_FULL }).kind, 'ready')
  assert.equal(shareLinkState({ ok: true, available: true, copyable: false, share_url: URL_FULL }).kind, 'retry')
  assert.equal(shareLinkState({ ok: true, available: false, share_url: URL_FULL }).kind, 'retry')
  assert.equal(shareLinkState({ ok: true, unavailable: 'stale', share_url: URL_FULL }).kind, 'stale')
  assert.equal(shareLinkState({ ok: false, error: 'no_public_base' }).kind, 'no-link')
  assert.equal(shareLinkState({ ok: true, unavailable: 'no_public_base', visitor_url: null }).kind, 'no-link')
  assert.equal(shareLinkErrorState({ code: 'stale', message: 'old' }).kind, 'stale')
  assert.equal(shareLinkErrorState({ code: 'conflict', message: 'changed' }).kind, 'stale')
  assert.equal(shareLinkErrorState({ code: 'no_public_base' }).kind, 'no-link')
  assert.equal(shareLinkErrorState({ code: 'offline' }, 'offline note').kind, 'retry')

  assert.equal(appLinkState({ ok: true, url: 'https://familiar.example/#/artifacts?a=a1', share_url: URL_FULL, shared: true }).kind, 'ready')
  assert.equal(appLinkState({ ok: true, share_url: URL_FULL, visitor_url: URL_FULL, available: true, copyable: true, app_url_available: false }).kind, 'unavailable')
  assert.equal(appLinkState({ ok: false, error: 'no_public_base', url: 'https://familiar.example/#/artifacts?a=a1' }).kind, 'unavailable')
  assert.equal(appLinkState({ ok: false, error: 'offline', url: 'https://familiar.example/#/artifacts?a=a1' }).kind, 'retry')
  assert.equal(appLinkState({ ok: true, url: '/#/artifacts?a=a1', visitor_url: URL_FULL }).kind, 'unavailable')
  assert.equal(appLinkState({ ok: true, url: 'https://familiar.example/#/artifacts?a=a1', app_url_available: false, visitor_url: URL_FULL }).kind, 'unavailable')
  assert.equal(appLinkState({ ...publishStale, ok: true, url: 'https://familiar.example/#/artifacts?a=a1' }).kind, 'stale')
  assert.equal(appLinkErrorState({ code: 'conflict' }).kind, 'stale')
  assert.equal(appLinkErrorState({ code: 'no_public_base' }).kind, 'unavailable')
  assert.equal(sharedLinkUrlOf({ share_url: URL_FULL, available: true, copyable: true }), URL_FULL)
  assert.equal(sharedLinkUrlOf({ visitor_url: URL_FULL, available: true, copyable: true }), URL_FULL)
  assert.equal(sharedLinkUrlOf({ share_url: URL_FULL, unavailable: 'no_public_base', available: false, copyable: false }), '')
  assert.equal(sharedLinkUrlOf({ share_url: URL_FULL, available: false }), '')
  assert.equal(sharedLinkUrlOf({ share_url: URL_FULL, copyable: false }), '')
  assert.equal(sharedLinkUrlOf({ unavailable: 'no_public_base' }), '')
  assert.equal(sharedLinkUrlOf({ share_url: '' }), '')
})

test('W29 复制出口：无效字段不调用剪贴板/不提示成功，有效字段只复制明确 URL 或完整内容', async () => {
  const writes: string[] = []
  let copied = 0
  let failed = 0
  const sink = {
    write: async (text: string) => { writes.push(text) },
    onCopied: () => { copied++ },
    onFailed: () => { failed++ },
  }
  for (const invalid of [undefined, null, '', '   ', 'undefined', 'null', '/v1/shared/tok', '/#/artifacts?a=a1', 'javascript:alert(1)', 'https://']) {
    assert.equal(await copyValidatedUrl(invalid, 'share', sink), false)
    assert.equal(await copyValidatedUrl(invalid, 'app', sink), false)
    assert.equal(await copyValidatedShareContent(invalid, sink), false)
  }
  assert.deepEqual(writes, [])
  assert.deepEqual([copied, failed], [0, 0])

  assert.equal(await copyValidatedUrl(URL_FULL, 'share', sink), true)
  assert.deepEqual(writes, [URL_FULL])
  assert.deepEqual([copied, failed], [1, 0])
  const appUrl = 'https://familiar.example/#/artifacts?a=a1'
  assert.equal(await copyValidatedUrl(appUrl, 'app', sink), true)
  assert.deepEqual(writes, [URL_FULL, appUrl])
  assert.deepEqual([copied, failed], [2, 0])
  assert.equal(await copyValidatedShareContent(URL_FULL, sink), true)
  assert.equal(writes.at(-1), annualReportShareContent(URL_FULL))
  assert.equal(writes.at(-1), `${ANNUAL_REPORT_SHARE_TEXT}\n${URL_FULL}`)
  assert.deepEqual([copied, failed], [3, 0])

  assert.equal(await copyValidatedUrl(URL_FULL, 'share', {
    write: async () => { throw new Error('clipboard denied') },
    onCopied: () => { copied++ },
    onFailed: () => { failed++ },
  }), false)
  assert.deepEqual([copied, failed], [3, 1])
})

test('W29 中英文文案：旧卡冲突与桌面降级都有本地化提示且不宣称发送成功', () => {
  const zh = annualReportShareCopy('zh')
  const en = annualReportShareCopy('en')
  for (const [key, value] of Object.entries(zh)) {
    assert.match(value, /[\u4e00-\u9fff]/, `zh.${key}`)
    assert.doesNotMatch(value, /已发送|发送成功/)
  }
  for (const [key, value] of Object.entries(en)) {
    assert.doesNotMatch(value, /[\u4e00-\u9fff]/, `en.${key}`)
    assert.match(value, /[A-Za-z]/, `en.${key}`)
    assert.doesNotMatch(value, /sent successfully|already sent/i)
  }
  assert.match(zh.staleHint, /最新报告/)
  assert.match(en.staleHint, /latest report/i)
  assert.match(zh.platformUnavailableHint, /复制分享内容/)
  assert.match(en.platformUnavailableHint, /Copy share text/i)
  assert.match(zh.sharedLinkUnavailable, /停止分享/)
  assert.match(en.sharedLinkUnavailable, /stop sharing/i)
})

test('W30 桌面平台分享：真实能力协商暴露降级，Windows/Electron 固定白名单只调起精确目标', () => {
  assert.equal(PLATFORM_SHARE_UA_TOKEN, WINDOWS_UA_TOKEN)
  assert.deepEqual([...new Set(ANNUAL_REPORT_SHARE_TARGETS.map((target) => target.url))].sort(), [...PLATFORM_SHARE_URLS].sort())
  assert.equal(platformShareAvailable({ native: false }), true, '浏览器保持现状')
  assert.equal(platformShareAvailable({ native: true, platform: 'macos', capabilities: ['share_platforms'] }), true)
  assert.equal(platformShareAvailable({ native: true, platform: 'macos', capabilities: [] }), false)
  assert.equal(platformShareAvailable({ native: true, platform: 'ios', capabilities: ['files', 'share_code'] }), false)
  assert.equal(platformShareAvailable({ native: true, platform: 'windows', userAgent: `Mozilla/5.0 ${WINDOWS_UA_TOKEN}` }), true)
  assert.equal(platformShareAvailable({ native: true, platform: 'linux', userAgent: `Mozilla/5.0 ${WINDOWS_UA_TOKEN}` }), true)
  assert.equal(platformShareAvailable({ native: true, platform: 'windows', userAgent: 'Mozilla/5.0 FamiliarSharePlatforms/10' }), false)
  assert.equal(platformShareAvailable({ native: true, platform: 'windows', userAgent: 'Mozilla/5.0' }), false)
  assert.equal(currentPlatformShareAvailable({}), true)
  assert.equal(currentPlatformShareAvailable({ __PAM_NATIVE__: { platform: 'macos', capabilities: ['share_platforms'] }, webkit: { messageHandlers: { pam: {} } } }), true)
  assert.equal(currentPlatformShareAvailable({ __PAM_NATIVE__: { platform: 'macos', capabilities: [] }, webkit: { messageHandlers: { pam: {} } } }), false)
  assert.equal(currentPlatformShareAvailable({ __PAM_NATIVE__: { platform: 'macos', capabilities: ['share_platforms'] } }), true)
  assert.equal(currentPlatformShareAvailable({ __PAM_NATIVE__: { platform: 'ios', capabilities: ['share_platforms'] } }), true)
  assert.equal(currentPlatformShareAvailable({ __PAM_NATIVE__: { platform: 'ios', capabilities: [] } }), false)

  const navDescriptor = Object.getOwnPropertyDescriptor(globalThis, 'navigator')
  try {
    Object.defineProperty(globalThis, 'navigator', {
      configurable: true,
      value: { userAgent: `Mozilla/5.0 ${PLATFORM_SHARE_UA_TOKEN}` },
    })
    const electron = { __PAM_NATIVE__: { platform: 'windows', capabilities: [] }, webkit: { messageHandlers: { pam: {} } } }
    assert.equal(currentPlatformShareAvailable(electron), true)
    Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { userAgent: 'Mozilla/5.0' } })
    assert.equal(currentPlatformShareAvailable(electron), false)
  } finally {
    if (navDescriptor) Object.defineProperty(globalThis, 'navigator', navDescriptor)
  }

  const opened: string[] = []
  for (const target of ANNUAL_REPORT_SHARE_TARGETS) {
    assert.equal(windowOpenTarget(target.url), 'platform')
    assert.equal(isPlatformShareUrl(target.url), true)
    assert.deepEqual(handleWindowOpen(target.url, (url) => { opened.push(url) }), { action: 'deny' })
  }
  assert.deepEqual(opened, ANNUAL_REPORT_SHARE_TARGETS.map((target) => target.url))
  assert.equal(windowOpenTarget('https://familiar.example/docs'), 'browser')
  assert.deepEqual(handleWindowOpen('https://familiar.example/docs', (url) => { opened.push(url) }), { action: 'deny' })
  assert.equal(opened.at(-1), 'https://familiar.example/docs')
  const beforeDenied = opened.length
  for (const unsafe of [
    'weixin://evil', 'weixin:///', 'weixin://?x=1', 'Weixin://', 'xhsdiscover://evil',
    'mqq://open', 'feishu://app', 'javascript:alert(1)', 'file:///etc/passwd',
    'data:text/html,hi', 'ms-msdt://diagnostic', 'https://example.com@evil.example/',
  ]) {
    if (!unsafe.startsWith('https://')) assert.equal(windowOpenTarget(unsafe), 'deny', unsafe)
    if (!unsafe.startsWith('https://')) assert.deepEqual(handleWindowOpen(unsafe, (url) => { opened.push(url) }), { action: 'deny' })
  }
  assert.equal(opened.length, beforeDenied, '非白名单 scheme/URL 不交给系统打开')
  assert.equal(navigationVerdict('weixin://', 'https://familiar.example/', 'file:///app/'), 'deny')
})

// ---- 查看器运行时桩：真实 Noise 握手 + window hashchange/message 监听 + history.replaceState 顺序 ----

const g = globalThis as any
const enc = new TextEncoder()
const dec = new TextDecoder()
const ANNUAL_PUBLIC = x25519.getPublicKey(new Uint8Array(32).fill(7))
const ANNUAL_HOST = base32(sha256(ANNUAL_PUBLIC).subarray(0, 10))
const ANNUAL_CORE_PUB = b64uEncode(ANNUAL_PUBLIC)
const RELAY = 'https://relay.example:8443'
const VIEWER_PATH = '/annual-report-viewer.html'
const VIEWER_SEARCH = '?lang=zh&keep=query'

type FakeElement = {
  id: string
  textContent: string
  hidden: boolean
  dataset: Record<string, string>
  href: string
  srcdoc: string
  contentWindow: Record<string, unknown>
  parentNode: FakeParent | null
  listeners: Record<string, Array<(event: any) => void>>
  addEventListener(type: string, fn: (event: any) => void): void
  click(): void
  cloneNode(): FakeElement
  removeAttribute(name: string): void
  replaceWith(next: FakeElement): void
}

type FakeParent = {
  children: FakeElement[]
  replaceChild(next: FakeElement, old: FakeElement): void
}

function fakeElement(id: string, counter: { n: number }): FakeElement {
  const listeners: Record<string, Array<(event: any) => void>> = {}
  const el: FakeElement = {
    id,
    textContent: '',
    hidden: false,
    dataset: {},
    href: '',
    srcdoc: '',
    contentWindow: { marker: `${id}-window-${++counter.n}` },
    parentNode: null,
    listeners,
    addEventListener(type, fn) { (listeners[type] ??= []).push(fn) },
    click() { for (const fn of listeners.click ?? []) fn({}) },
    cloneNode() { return fakeElement(id, counter) },
    removeAttribute(name) { if (name === 'srcdoc') el.srcdoc = ''; if (name === 'href') el.href = '' },
    replaceWith(next) { el.parentNode?.replaceChild(next, el) },
  }
  return el
}

type ViewerConnection = {
  url: string
  hello: any
  helloText: string
  closed: boolean
  closeCode: number | null
  stage: string
  createdAtEvent: number
  reply(body: unknown): void
  forceReply(body: unknown): void
}

type ViewerHarness = {
  elements: Record<string, FakeElement>
  frame(): FakeElement
  historyCalls: Array<{ url: string; connectionsAtCall: number; eventIndex: number }>
  connections: ViewerConnection[]
  events: string[]
  setHash(fragment: string): void
  dispatchMessage(data: unknown, source: unknown): void
}

function fragment(token: string): string {
  return new URLSearchParams({
    relay: RELAY,
    host_id: ANNUAL_HOST,
    core_pub: ANNUAL_CORE_PUB,
    token,
  }).toString()
}

function installViewerHarness(initialFragment: string): ViewerHarness {
  const elements: Record<string, FakeElement> = {}
  const counter = { n: 0 }
  for (const id of ['status-mark', 'status-title', 'status-detail', 'retry', 'download-app', 'report-frame', 'page-eyebrow', 'page-title', 'page-footer']) {
    elements[id] = fakeElement(id, counter)
  }
  elements.retry.hidden = true
  elements['download-app'].hidden = true
  elements['report-frame'].hidden = true
  const parent: FakeParent = {
    children: [elements['report-frame']],
    replaceChild(next, old) {
      const i = parent.children.indexOf(old)
      if (i >= 0) parent.children[i] = next
      old.parentNode = null
      next.parentNode = parent
    },
  }
  elements['report-frame'].parentNode = parent
  const doc = {
    title: '',
    querySelector(selector: string) { return elements[selector.replace(/^#/, '')] ?? null },
    addEventListener() {},
    removeEventListener() {},
    visibilityState: 'visible',
    hidden: false,
  }
  const events: string[] = []
  const listeners: Record<string, Array<(event: any) => void>> = {}
  const historyCalls: ViewerHarness['historyCalls'] = []
  const connections: ViewerConnection[] = []
  const location = {
    href: `https://site.example${VIEWER_PATH}${VIEWER_SEARCH}#${initialFragment}`,
    pathname: VIEWER_PATH,
    search: VIEWER_SEARCH,
    hash: `#${initialFragment}`,
    origin: 'https://site.example',
    protocol: 'https:',
    host: 'site.example',
  }
  const history = {
    replaceState(_state: unknown, _title: string, target: string) {
      events.push('history.replaceState')
      historyCalls.push({ url: String(target), connectionsAtCall: connections.length, eventIndex: events.length - 1 })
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
      events.push('ws.new')
      const record: ViewerConnection = {
        url,
        hello: null,
        helloText: '',
        closed: false,
        closeCode: null,
        stage: 'msg1',
        createdAtEvent: events.length - 1,
        reply: (body: unknown) => this.deliverReply(body, false),
        forceReply: (body: unknown) => this.deliverReply(body, true),
      }
      this.record = record
      connections.push(record)
      queueMicrotask(() => { if (!this.wsClosed) this.onopen?.() })
    }

    private deliverReply(body: unknown, force: boolean) {
      if (!this.tx || (!force && this.wsClosed)) return
      const payload = enc.encode(typeof body === 'string' ? body : JSON.stringify(body))
      const plain = new Uint8Array(1 + payload.length)
      plain[0] = 1
      plain.set(payload, 1)
      const bytes = this.tx.encrypt(new Uint8Array(0), plain)
      if (this.wsClosed && !force) return
      const copy = new Uint8Array(bytes)
      this.onmessage?.({ data: copy.buffer })
    }

    send(data: string | ArrayBuffer | Uint8Array) {
      const bytes = data instanceof Uint8Array ? data : new Uint8Array(data as ArrayBuffer)
      if (this.record.stage === 'msg1') {
        this.server = new Handshake(false, new Uint8Array(32).fill(7))
        this.server.read(bytes)
        this.record.stage = 'msg2'
        const msg = this.server.write()
        if (!this.wsClosed) this.onmessage?.({ data: msg.buffer.slice(msg.byteOffset, msg.byteOffset + msg.byteLength) })
        return
      }
      if (this.record.stage === 'msg2') {
        const payload = this.server!.read(bytes)
        this.record.helloText = dec.decode(payload)
        this.record.hello = JSON.parse(this.record.helloText)
        this.record.stage = 'ready'
        const [tx, rx] = this.server!.split()
        this.rx = rx
        this.tx = tx
      }
    }

    close(code = 1000) {
      if (this.wsClosed) return
      this.wsClosed = true
      events.push('ws.close')
      this.record.closed = true
      this.record.closeCode = code
    }
  }

  Object.defineProperty(g, 'window', { value: g, configurable: true, writable: true })
  Object.defineProperty(g, 'document', { value: doc, configurable: true, writable: true })
  Object.defineProperty(g, 'location', { value: location, configurable: true, writable: true })
  Object.defineProperty(g, 'history', { value: history, configurable: true, writable: true })
  g.addEventListener = (type: string, fn: (event: any) => void) => { (listeners[type] ??= []).push(fn) }
  g.removeEventListener = (type: string, fn: (event: any) => void) => {
    const list = listeners[type]
    if (!list) return
    const i = list.indexOf(fn)
    if (i >= 0) list.splice(i, 1)
  }
  g.WebSocket = FakeWebSocket

  return {
    elements,
    frame: () => parent.children[0],
    historyCalls,
    connections,
    events,
    setHash(next: string) {
      location.hash = `#${next}`
      location.href = `https://site.example${VIEWER_PATH}${VIEWER_SEARCH}#${next}`
      for (const fn of [...(listeners.hashchange ?? [])]) fn({ type: 'hashchange' })
    },
    dispatchMessage(data: unknown, source: unknown) {
      for (const fn of [...(listeners.message ?? [])]) fn({ data, source })
    },
  }
}

async function waitUntil(cond: () => boolean, timeoutMs = 1000): Promise<void> {
  const start = Date.now()
  while (!cond()) {
    if (Date.now() - start > timeoutMs) throw new Error('waitUntil timeout')
    await new Promise((resolve) => setTimeout(resolve, 5))
  }
}

const TOKEN_A = 'A'.repeat(24)
const TOKEN_B = 'B'.repeat(24)
const TOKEN_C = 'C'.repeat(24)
const TOKEN_D = 'D'.repeat(24)
const TOKEN_E = 'E'.repeat(24)
const viewer = installViewerHarness(fragment(TOKEN_A))
await import('../src/annual-report-viewer')

test('W30 查看器：hashchange 清理旧代次，A→B、A→无效、连接中切 B 与同链接重试均正确', async (t) => {
  const mark = viewer.elements['status-mark']
  const title = viewer.elements['status-title']
  const detail = viewer.elements['status-detail']
  const retry = viewer.elements.retry
  const download = viewer.elements['download-app']

  await t.test('初始 A：先清 fragment 再建连，授权一份后展示并关闭连接', async () => {
    assert.equal(viewer.historyCalls.length, 1)
    assert.equal(viewer.historyCalls[0].url, `${VIEWER_PATH}${VIEWER_SEARCH}`)
    assert.equal(viewer.historyCalls[0].connectionsAtCall, 0)
    await waitUntil(() => viewer.connections.length === 1 && !!viewer.connections[0].hello)
    assert.deepEqual(viewer.connections[0].hello, { type: 'hello', mode: 'annual_view', token: TOKEN_A })
    viewer.connections[0].reply({ type: 'annual_view', html: '<html lang="zh"><head></head><body>REPORT-A</body></html>' })
    await waitUntil(() => mark.dataset.state === 'ready')
    assert.match(viewer.frame().srcdoc, /REPORT-A/)
    assert.equal(viewer.connections[0].closed, true)
    assert.equal(download.hidden, false)
  })

  await t.test('A→B：先清 fragment/断开旧连接/释放旧 iframe/隐藏下载，再连 B', async () => {
    viewer.setHash(fragment(TOKEN_B))
    assert.equal(viewer.historyCalls.length, 2)
    assert.equal(viewer.historyCalls[1].url, `${VIEWER_PATH}${VIEWER_SEARCH}`)
    assert.equal(viewer.events.indexOf('history.replaceState', viewer.connections[0].createdAtEvent + 1) < viewer.events.indexOf('ws.new', viewer.connections[0].createdAtEvent + 1), true)
    assert.equal(viewer.connections.length, 2)
    assert.equal(viewer.events.lastIndexOf('history.replaceState') < viewer.connections[1].createdAtEvent, true)
    assert.equal(viewer.frame().srcdoc, '')
    assert.equal(viewer.frame().hidden, true)
    assert.equal(download.hidden, true)
    assert.equal(download.href, '')
    assert.equal(mark.dataset.state, 'loading')
    await waitUntil(() => !!viewer.connections[1].hello)
    assert.deepEqual(viewer.connections[1].hello, { type: 'hello', mode: 'annual_view', token: TOKEN_B })
    viewer.connections[1].reply({ type: 'annual_view', html: '<html lang="en"><head></head><body>REPORT-B</body></html>' })
    await waitUntil(() => mark.dataset.state === 'ready')
    assert.match(viewer.frame().srcdoc, /REPORT-B/)
    assert.doesNotMatch(viewer.frame().srcdoc, /REPORT-A/)
    assert.equal(download.href, 'https://site.example/download?lang=en')
    assert.equal(download.hidden, false)
    assert.equal(viewer.connections[1].closed, true)
  })

  await t.test('B→无效链接：不建新连接，旧报告/下载入口清掉，错误为无效而非可用', async () => {
    const before = viewer.connections.length
    viewer.setHash('relay=not-valid')
    assert.equal(viewer.connections.length, before)
    assert.equal(viewer.historyCalls.length, 3)
    assert.equal(viewer.historyCalls[2].url, `${VIEWER_PATH}${VIEWER_SEARCH}`)
    assert.equal(viewer.frame().srcdoc, '')
    assert.equal(viewer.frame().hidden, true)
    assert.equal(download.hidden, true)
    assert.equal(download.href, '')
    assert.equal(mark.dataset.state, 'error')
    assert.equal(title.textContent, '链接无效或不完整')
    assert.equal(retry.hidden, true)
    // 旧代次迟到帧不得把无效状态覆盖回旧报告。
    viewer.connections.at(-1)!.forceReply({ type: 'annual_view', html: '<html><body>LATE-B</body></html>' })
    assert.equal(viewer.frame().srcdoc, '')
    assert.equal(mark.dataset.state, 'error')
    assert.equal(download.hidden, true)
  })

  await t.test('A 尚在连接中切 B：旧连接关闭、旧结果迟到不得覆盖 B', async () => {
    viewer.setHash(fragment(TOKEN_C))
    await waitUntil(() => viewer.connections.length === 3 && !!viewer.connections[2].hello)
    const connectingA = viewer.connections[2]
    viewer.setHash(fragment(TOKEN_D))
    assert.equal(connectingA.closed, true)
    assert.equal(viewer.connections.length, 4)
    assert.equal(viewer.frame().srcdoc, '')
    assert.equal(viewer.frame().hidden, true)
    assert.equal(download.hidden, true)
    assert.equal(mark.dataset.state, 'loading')
    connectingA.forceReply({ type: 'annual_view', html: '<html><body>STALE-C</body></html>' })
    assert.equal(viewer.frame().srcdoc, '')
    assert.equal(mark.dataset.state, 'loading')
    assert.equal(download.hidden, true)
    await waitUntil(() => !!viewer.connections[3].hello)
    assert.deepEqual(viewer.connections[3].hello, { type: 'hello', mode: 'annual_view', token: TOKEN_D })
    viewer.connections[3].reply({ type: 'annual_view', html: '<html lang="zh"><head></head><body>FRESH-D</body></html>' })
    await waitUntil(() => mark.dataset.state === 'ready')
    assert.match(viewer.frame().srcdoc, /FRESH-D/)
    assert.doesNotMatch(viewer.frame().srcdoc, /STALE-C/)
    connectingA.forceReply({ type: 'annual_view', html: '<html><body>STALE-C-2</body></html>' })
    assert.match(viewer.frame().srcdoc, /FRESH-D/)
    assert.doesNotMatch(viewer.frame().srcdoc, /STALE-C/)
    assert.equal(download.hidden, false)
  })

  await t.test('同链接重试：错误后清掉旧代次，用原 token 重连，一次授权仍只显示一份并关闭连接', async () => {
    viewer.setHash(fragment(TOKEN_E))
    await waitUntil(() => viewer.connections.length === 5 && !!viewer.connections[4].hello)
    const bad = viewer.connections[4]
    bad.reply({ type: 'error', error: { code: 'not_found' } })
    await waitUntil(() => mark.dataset.state === 'error' && bad.closed)
    assert.equal(retry.hidden, false)
    assert.equal(viewer.frame().hidden, true)
    assert.equal(viewer.frame().srcdoc, '')
    assert.equal(download.hidden, true)
    retry.click()
    await waitUntil(() => viewer.connections.length === 6 && !!viewer.connections[5].hello)
    assert.deepEqual(viewer.connections[5].hello, { type: 'hello', mode: 'annual_view', token: TOKEN_E })
    assert.equal(mark.dataset.state, 'loading')
    assert.equal(viewer.frame().hidden, true)
    assert.equal(viewer.frame().srcdoc, '')
    assert.equal(download.hidden, true)
    const good = viewer.connections[5]
    good.reply({ type: 'annual_view', html: '<html lang="en"><head></head><body>RETRY-E</body></html>' })
    await waitUntil(() => mark.dataset.state === 'ready')
    assert.match(viewer.frame().srcdoc, /RETRY-E/)
    assert.equal(good.closed, true)
    assert.equal(download.hidden, false)
    // 已关闭的连接再送第二份报告也不得改写。
    good.forceReply({ type: 'annual_view', html: '<html><body>SECOND-E</body></html>' })
    assert.doesNotMatch(viewer.frame().srcdoc, /SECOND-E/)
  })
})

// ---- W30 预览桥 Esc：直接执行 ArtifactView 注入到预览页的真实桥脚本 + 模拟实际 wrapped.html 的保存面板事件行为 ----

type EventTargetStub = {
  addEventListener(type: string, fn: (event: any) => void, capture?: boolean | { capture?: boolean }): void
  removeEventListener(type: string, fn: (event: any) => void, capture?: boolean | { capture?: boolean }): void
}

function makeEventTarget(): EventTargetStub & {
  listeners: Record<string, { capture: Array<(event: any) => void>; bubble: Array<(event: any) => void> }>
} {
  const listeners: Record<string, { capture: Array<(event: any) => void>; bubble: Array<(event: any) => void> }> = {}
  const bucket = (type: string) => (listeners[type] ??= { capture: [], bubble: [] })
  return {
    listeners,
    addEventListener(type, fn, capture = false) {
      const isCapture = typeof capture === 'boolean' ? capture : Boolean(capture?.capture)
      const list = bucket(type)[isCapture ? 'capture' : 'bubble']
      if (!list.includes(fn)) list.push(fn)
    },
    removeEventListener(type, fn, capture = false) {
      const isCapture = typeof capture === 'boolean' ? capture : Boolean(capture?.capture)
      const list = bucket(type)[isCapture ? 'capture' : 'bubble']
      const i = list.indexOf(fn)
      if (i >= 0) list.splice(i, 1)
    },
  }
}

function runPreviewBridgeFixture(opts: { reportPanel?: boolean; pageConsumes?: boolean } = {}) {
  const html = withPreviewBridge('<!doctype html><html><head></head><body><p>preview fixture</p></body></html>', 0)
  const match = /<script>([\s\S]*?)<\/script>/.exec(html)
  assert.ok(match, 'withPreviewBridge must inject its script into the generated preview document')
  const messages: Array<Record<string, unknown>> = []
  let backCount = 0
  const parent = {
    postMessage(data: Record<string, unknown>) {
      messages.push(JSON.parse(JSON.stringify(data)))
      if (data?.pam === 'esc') backCount++
    },
  }
  const windowTarget = makeEventTarget()
  const documentTarget = makeEventTarget()
  const storage = () => {
    const mem = new Map<string, string>()
    return {
      getItem: (k: string) => mem.get(k) ?? null,
      setItem: (k: string, v: string) => { mem.set(k, String(v)) },
      removeItem: (k: string) => { mem.delete(k) },
    }
  }
  const localStorage = storage()
  const sessionStorage = storage()
  const sandbox: Record<string, any> = {
    parent,
    document: {
      addEventListener: documentTarget.addEventListener,
      removeEventListener: documentTarget.removeEventListener,
    },
    addEventListener: windowTarget.addEventListener,
    removeEventListener: windowTarget.removeEventListener,
    localStorage,
    sessionStorage,
    Object,
    setTimeout,
    clearTimeout,
    KeyboardEvent: function () {},
  }
  sandbox.window = { localStorage, sessionStorage }
  runInNewContext(match[1], sandbox)

  let panelOpen = Boolean(opts.reportPanel)
  if (opts.reportPanel) {
    // 与 core/src/pam/annual_report/templates/wrapped.html 的 document keydown/onKey 一致：
    // 面板开着时首次 Esc 只 closePanel 并 preventDefault；关闭后 Esc 自己 post({pam:'esc'}) 并 preventDefault。
    documentTarget.addEventListener('keydown', (e: any) => {
      if (e.metaKey || e.ctrlKey || e.altKey) return
      if (panelOpen && e.key !== 'Escape') return
      if (e.key === 'Escape') {
        if (panelOpen) {
          panelOpen = false
          e.preventDefault()
          return
        }
        parent.postMessage({ pam: 'esc' })
        e.preventDefault()
      }
    })
  }
  if (opts.pageConsumes) {
    documentTarget.addEventListener('keydown', (e: any) => {
      if (e.key === 'Escape') e.preventDefault()
    })
  }

  const press = (key: string) => {
    const event = {
      key,
      defaultPrevented: false,
      propagationStopped: false,
      immediateStopped: false,
      metaKey: false,
      ctrlKey: false,
      altKey: false,
      preventDefault() { this.defaultPrevented = true },
      stopPropagation() { this.propagationStopped = true },
      stopImmediatePropagation() { this.propagationStopped = true; this.immediateStopped = true },
    }
    const run = (target: EventTargetStub & { listeners: any }, phase: 'capture' | 'bubble') => {
      for (const fn of [...(target.listeners.keydown?.[phase] ?? [])]) {
        if (event.propagationStopped) break
        fn(event)
        if (event.immediateStopped) break
      }
    }
    // 目标是 iframe 的 document：window capture → document capture → document bubble → window bubble。
    run(windowTarget, 'capture')
    if (!event.propagationStopped) run(documentTarget, 'capture')
    if (!event.propagationStopped) run(documentTarget, 'bubble')
    if (!event.propagationStopped) run(windowTarget, 'bubble')
    return event
  }
  return { press, messages, get backCount() { return backCount }, get panelOpen() { return panelOpen } }
}

test('W30 Esc 优先级：真实桥脚本在保存面板先处理时首次不返回，第二次只返回一次', () => {
  const fixture = runPreviewBridgeFixture({ reportPanel: true })
  assert.ok(fixture.panelOpen)
  const first = fixture.press('Escape')
  assert.equal(first.defaultPrevented, true, '报告保存面板消费了首次 Esc')
  assert.equal(fixture.panelOpen, false, '首次 Esc 关闭保存面板')
  assert.equal(fixture.backCount, 0, '首次 Esc 不得同时退出预览/返回一页')
  assert.deepEqual(fixture.messages, [])

  const second = fixture.press('Escape')
  assert.equal(second.defaultPrevented, true)
  assert.equal(fixture.backCount, 1, '第二次 Esc 只返回一页')
  assert.deepEqual(fixture.messages, [{ pam: 'esc' }], '报告自己发的 esc 与桥去重，不重复返回')
})

test('W30 Esc 兼容：普通 HTML 预览 Esc 仍返回一次；主动 preventDefault 的页内层可消费事件', () => {
  const plain = runPreviewBridgeFixture()
  plain.press('Escape')
  assert.equal(plain.backCount, 1)
  assert.deepEqual(plain.messages, [{ pam: 'esc' }])

  const consuming = runPreviewBridgeFixture({ pageConsumes: true })
  const event = consuming.press('Escape')
  assert.equal(event.defaultPrevented, true)
  assert.equal(consuming.backCount, 0)
  assert.deepEqual(consuming.messages, [])
})
