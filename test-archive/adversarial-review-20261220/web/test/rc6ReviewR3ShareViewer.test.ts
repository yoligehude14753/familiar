// 干什么：RC6 第三轮 W29 分享/查看器回归（R2-27 / R2-28 / R2-29）。
//   R2-27 可见版本绑定：全屏预览/年报入口向 artifacts.share 传 expected_sha256/presentation_id，stale 不得展示/复制/系统分享新链接。
//   R2-28 已打开面板/列表失效与复制前复核：事件订阅清理、network.updated 刷新、复制动作使用最新有效地址。
//   R2-29 查看器快速连续 hashchange：真实事件顺序（先 B 后 C，事件带 newURL）最终只加载 C，旧事件不清空新 URL、不误报无效。
// 怎么跑（仓库根）：web/test/run_all.sh rc6ReviewR3ShareViewer
// 需要：web/node_modules；不连真实 Core / 网络（Noise 用桩，分享用可注入 API stub）。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { sha256 } from '@noble/hashes/sha2.js'
import { x25519 } from '@noble/curves/ed25519.js'
import { Handshake } from '../src/lib/noise'
import { base32, b64uEncode } from '../src/lib/bytes'
import { forward, forwardNote } from '../src/lib/artifactShare'
import { ANNUAL_REPORT_SHARE_TEXT, annualReportShareContent, shareLinkState, sharePanelView } from '../src/lib/annualReportShare'

const ROOT = existsSync('web/src/components/WidgetCards.tsx') ? resolve(process.cwd(), 'web')
  : existsSync('src/components/WidgetCards.tsx') ? process.cwd() : resolve(process.cwd(), '..')

// ───────────────────────── R2-27 / R2-28：分享绑定与失效（可注入 Core stub） ─────────────────────────

const SHA_A = 'a'.repeat(64)
const SHA_B = 'b'.repeat(64)
const SHA_C = 'c'.repeat(64)
const URL_A = 'https://familiar.example/v1/shared/tok-a'
const URL_B = 'https://familiar.example/v1/shared/tok-b'

function clipboardRig(opts: { share?: (d: unknown) => Promise<void> } = {}) {
  const log: string[] = []
  const clip: string[] = []
  const shared: unknown[] = []
  const c = {
    request: async (m: string, p: any) => {
      log.push(`${m} ${JSON.stringify(p)}`)
      return { ok: true, share_url: URL_A, available: true, copyable: true }
    },
  } as any
  const g = globalThis as any
  g.ClipboardItem = class { constructor(public d: Record<string, Promise<Blob>>) {} }
  Object.defineProperty(globalThis, 'navigator', {
    configurable: true,
    value: {
      share: opts.share ?? (async (d: unknown) => { shared.push(d) }),
      clipboard: { write: async (items: any[]) => { clip.push(await (await items[0].d['text/plain']).text()) } },
    },
  })
  return { c, log, clip, shared }
}

test('R2-27 全屏/年报转发带 expected_sha256，Core 返回 stale 即使夹带 share_url 也不复制/不系统分享', async () => {
  const r = clipboardRig()
  // 旧签名第 5 参在 f808 被忽略；修复后必须把可见版本作为 expected_sha256 发给 Core。
  const staleResponse = {
    ok: false, error: 'stale', code: 'stale', stale: true, conflict: true,
    share_url: URL_B, annual_view_url: URL_B, visitor_url: URL_B,
    artifact_sha256: SHA_B, expected_sha256: SHA_A, available: false, copyable: false,
  }
  r.c.request = async (m: string, p: any) => {
    r.log.push(`${m} ${JSON.stringify(p)}`)
    if (m === 'artifacts.share' && p?.expected_sha256 === SHA_A) return staleResponse
    return { ok: true, share_url: URL_A, available: true, copyable: true }
  }
  const result = await (forward as any)(r.c, 'a1', '年报 A', undefined, { expectedSha256: SHA_A, presentationId: 'p1' })
  assert.equal(result, 'stale', 'stale 冲突必须成为独立结果')
  assert.equal(r.log.length, 1)
  const params = JSON.parse(r.log[0].slice('artifacts.share '.length))
  assert.equal(params.artifact_id, 'a1')
  assert.equal(params.link, true)
  assert.equal(params.expected_sha256, SHA_A)
  assert.equal(params.presentation_id, 'p1')
  assert.deepEqual(r.clip, [], 'stale 不得写入剪贴板')
  assert.deepEqual(r.shared, [], 'stale 不得打开系统分享')
  assert.match(forwardNote('stale' as any)?.text ?? '', /最新报告|刷新/)
})

test('R2-27 旧预览已知 share_url 也必须带可见版本重新核对，不能用缓存旧地址绕过', async () => {
  const r = clipboardRig()
  r.c.request = async (m: string, p: any) => {
    r.log.push(`${m} ${JSON.stringify(p)}`)
    return { ok: true, share_url: URL_B, available: true, copyable: true }
  }
  const out = await (forward as any)(r.c, 'a1', '年报 A', URL_A, { expectedSha256: SHA_A })
  assert.equal(out, 'shared')
  assert.equal(r.log.length, 1, '传了可见版本就必须向 Core 重新核对，不得直接用 known')
  const params = JSON.parse(r.log[0].slice('artifacts.share '.length))
  assert.equal(params.expected_sha256, SHA_A)
  assert.deepEqual(r.shared, [{ title: '年报 A', url: URL_B }], '核对成功后走系统分享，只使用 Core 当前确认的有效地址')
  assert.deepEqual(r.clip, [], '系统分享可用时不再重复写剪贴板')
})

test('R2-27 跨设备更新保持页面打开：A 未刷新前点转发被 stale 拒绝，重载 B 后才能发 B 链接', async () => {
  // 用可注入 API stub 模拟 artifacts.get / artifacts.share 与 artifacts.updated 的跨设备顺序。
  let current: any = { artifact_id: 'a1', title: '年报', sha256: SHA_A, content: 'REPORT-A' }
  let shareCalls = 0
  const request = async (method: string, params: any = {}) => {
    if (method === 'artifacts.get') return { ...current }
    if (method === 'artifacts.share') {
      shareCalls++
      if (params.expected_sha256 !== current.sha256) {
        return { ok: false, error: 'stale', code: 'stale', stale: true, conflict: true, share_url: URL_B, available: false, copyable: false }
      }
      return { ok: true, share_url: `https://familiar.example/v1/shared/${current.sha256.slice(0, 6)}`, available: true, copyable: true }
    }
    throw new Error(method)
  }
  const visibleA = await request('artifacts.get', { artifact_id: 'a1' })
  // 设备 2 换视角/语言生成 B：页面仍保持打开，尚未收到或尚未完成重载。
  current = { artifact_id: 'a1', title: '年报', sha256: SHA_B, content: 'REPORT-B' }
  const r = clipboardRig()
  r.c.request = request
  const stale = await (forward as any)(r.c, 'a1', '年报', visibleA.share_url, { expectedSha256: visibleA.sha256 })
  assert.equal(stale, 'stale')
  assert.equal(shareCalls, 1)
  assert.deepEqual(r.clip, [])
  assert.deepEqual(r.shared, [])
  // 收到 artifacts.updated 后重载到 B；再次转发只发 B 的版本标识并复制 B 链接。
  const visibleB = await request('artifacts.get', { artifact_id: 'a1' })
  assert.equal(visibleB.sha256, SHA_B)
  const ok = await (forward as any)(r.c, 'a1', '年报', visibleB.share_url, { expectedSha256: visibleB.sha256 })
  assert.equal(ok, 'shared')
  assert.equal(shareCalls, 2)
  assert.deepEqual(r.shared, [{ title: '年报', url: `https://familiar.example/v1/shared/${SHA_B.slice(0, 6)}` }])
  assert.deepEqual(r.clip, [])
})

test('R2-28 面板/列表源接线：WidgetCards 订阅更新并复核、SharedLinks 订阅 network.updated 并在复制前重查', () => {
  const widget = readFileSync(join(ROOT, 'src/components/WidgetCards.tsx'), 'utf8')
  assert.match(widget, /artifacts\.updated/, 'WidgetCards 必须订阅 artifacts.updated')
  assert.match(widget, /network\.updated/, 'WidgetCards 必须响应 network.updated')
  assert.match(widget, /expected_sha256|artifact_sha256/, 'WidgetCards 请求必须带可见版本')
  const shared = readFileSync(join(ROOT, 'src/components/SharedLinks.tsx'), 'utf8')
  assert.match(shared, /network\.updated/, 'SharedLinks 必须随 network.updated 重拉')
  assert.match(shared, /freshSharedLink|freshShared|artifacts\.shares/, 'SharedLinks 复制前必须复核最新列表')
  const view = readFileSync(join(ROOT, 'src/pages/ArtifactView.tsx'), 'utf8')
  assert.match(view, /expectedSha256|visibleArtifactSha|sha256/, 'ArtifactView 转发必须绑定可见版本')
})

test('R2-28 面板失效/复制前复核纯逻辑：unshare/updated 清空 URL 禁用复制，重做后只从 Core 取新地址', async () => {
  const mod: any = await import('../src/lib/annualReportShare')
  assert.equal(typeof mod.SharePanelController, 'function', '应提供可注入 API 的分享面板控制器')
  const calls: Array<{ m: string; p: any }> = []
  const states: any[] = []
  let next: any = { ok: true, share_url: URL_A, available: true, copyable: true }
  const ctrl = new mod.SharePanelController({
    request: async (m: string, p: any) => { calls.push({ m, p }); return next },
  }, (s: any) => states.push(s))
  const targetA = mod.cardShareTarget({ artifact_id: 'a1', artifact_sha256: SHA_A }, 'p1')
  await ctrl.refresh(targetA)
  assert.deepEqual(calls[0], {
    m: 'artifacts.share',
    p: { artifact_id: 'a1', link: true, presentation_id: 'p1', expected_sha256: SHA_A },
  })
  assert.equal(ctrl.state?.kind, 'ready')
  assert.equal(ctrl.state?.url, URL_A)

  // 另一端停止分享：事件到达即清空，不能继续复制旧链接。
  ctrl.onEvent('artifacts.updated', { artifact_id: 'a1', change: 'unshared' })
  assert.equal(ctrl.state?.kind, 'expired')
  assert.equal(ctrl.state?.url, undefined)
  const before = calls.length
  let acted = ''
  await ctrl.withFreshLink(async (url: string) => { acted = url })
  assert.equal(calls.length, before + 1, '动作前必须再向 Core 复核')
  assert.equal(calls.at(-1).p.expected_sha256, SHA_A, '复核仍绑定当前可见卡片版本')
  assert.equal(acted, URL_A, '复核成功后只用 Core 刚返回的新地址')

  // 另一端重做 B：原面板收到 updated 标记过期，旧 URL 清空；带旧版本复核返回 stale 不得执行动作。
  ctrl.onEvent('artifacts.updated', { artifact_id: 'a1', change: 'updated', sha256: SHA_B })
  assert.equal(ctrl.state?.kind, 'expired')
  assert.equal(ctrl.state?.url, undefined)
  next = { ok: false, error: 'stale', code: 'stale', stale: true, conflict: true, share_url: URL_B }
  acted = ''
  await ctrl.withFreshLink(async (url: string) => { acted = url })
  assert.equal(ctrl.state?.kind, 'stale')
  assert.equal(acted, '', 'stale 不得执行复制/系统分享')
  assert.equal(ctrl.state?.url, undefined)

  // 页面重载到 B 后重新打开：绑定 B 的 hash，拿到新链接。
  next = { ok: true, share_url: URL_B, available: true, copyable: true }
  const targetB = mod.cardShareTarget({ artifact_id: 'a1', artifact_sha256: SHA_B }, 'p2')
  await ctrl.refresh(targetB)
  assert.equal(calls.at(-1).p.expected_sha256, SHA_B)
  assert.equal(calls.at(-1).p.presentation_id, 'p2')
  assert.equal(ctrl.state?.url, URL_B)
  ctrl.dispose()
  const countAfterDispose = calls.length
  await ctrl.withFreshLink(async () => { throw new Error('disposed controller must not act') })
  assert.equal(calls.length, countAfterDispose, 'dispose 后不再发起请求')
})

test('R2-28 SharedLinks 复制前复核：只复制最新有效地址，失效/空地址不写剪贴板，停止分享不受影响', async () => {
  const mod: any = await import('../src/lib/annualReportShare')
  assert.equal(typeof mod.copyFreshSharedLink, 'function', '应提供复制前复核 helper')
  const writes: string[] = []
  const sink = { write: async (t: string) => { writes.push(t) }, onCopied: () => {}, onFailed: () => {} }
  let rows: any[] = [{ artifact_id: 'a1', share_url: URL_A, available: true, copyable: true }]
  let asked = 0
  const rpc = { request: async (m: string, p: any) => { asked++; assert.equal(m, 'artifacts.shares'); return { shares: rows } } }
  const got = await mod.copyFreshSharedLink(rpc, 'a1', sink)
  assert.equal(asked, 1)
  assert.equal(got, URL_A)
  assert.deepEqual(writes, [URL_A])

  // 切仅局域网后旧行地址不可用：即使调用方拿着旧的 URL_A，也不能复制。
  rows = [{ artifact_id: 'a1', share_url: URL_A, visitor_url: URL_A, available: false, copyable: false, unavailable: 'no_public_base' }]
  const no = await mod.copyFreshSharedLink(rpc, 'a1', sink)
  assert.equal(no, '')
  assert.deepEqual(writes, [URL_A], '失效地址不得写入剪贴板')
  rows = []
  assert.equal(await mod.copyFreshSharedLink(rpc, 'a1', sink), '')
  assert.deepEqual(writes, [URL_A], '空列表不得写入剪贴板')

  // 新地址有效：使用刚取到的地址，而不是旧列表地址。
  rows = [{ artifact_id: 'a1', share_url: URL_B, available: true, copyable: true }]
  const fresh = await mod.copyFreshSharedLink(rpc, 'a1', sink)
  assert.equal(fresh, URL_B)
  assert.deepEqual(writes, [URL_A, URL_B])

  // 停止分享仍是独立的写请求，不受复制复核失败影响。
  const stops: any[] = []
  const stopRpc = { request: async (m: string, p: any) => { stops.push([m, p]); return { shared: false } } }
  const stopMod: any = await import('../src/lib/artifactShare')
  assert.equal(await stopMod.stopSharing(stopRpc, 'a1'), true)
  assert.deepEqual(stops, [['artifacts.unshare', { artifact_id: 'a1' }]])
})

test('R2-28 文案：过期/刷新状态不出链接和复制动作，提供刷新提示且不宣称已发送', async () => {
  const mod: any = await import('../src/lib/annualReportShare')
  const state = shareLinkState({ ok: false, error: 'stale', stale: true, share_url: URL_A })
  const view = sharePanelView(state, true)
  assert.equal(view.showLink, false)
  const expired = mod.sharePanelView({ kind: 'expired', note: '' }, true)
  assert.deepEqual([expired.showLink, expired.showFullCopy, expired.showPlatforms, expired.showSystemShare], [false, false, false, false])
  const zh = mod.annualReportShareCopy('zh')
  const en = mod.annualReportShareCopy('en')
  for (const [k, v] of Object.entries(zh)) {
    assert.match(String(v), /[\u4e00-\u9fff]/, `zh.${k}`)
    assert.doesNotMatch(String(v), /已发送|发送成功/)
  }
  for (const [k, v] of Object.entries(en)) {
    assert.doesNotMatch(String(v), /[\u4e00-\u9fff]/, `en.${k}`)
    assert.doesNotMatch(String(v), /sent successfully|already sent/i)
  }
})

test('R2-28 模板/资源：面板按钮全部复核，SharedLinks 空/失效按钮禁用与停止分享保持可用', () => {
  const widget = readFileSync(join(ROOT, 'src/components/WidgetCards.tsx'), 'utf8')
  assert.match(widget, /withFreshLink|SharePanelController/, 'WidgetCards 复制/系统分享/平台动作统一走复核')
  assert.doesNotMatch(widget, /copyLink\(link,/, '不得直接用面板缓存的 link 复制')
  const shared = readFileSync(join(ROOT, 'src/components/SharedLinks.tsx'), 'utf8')
  assert.match(shared, /\['artifacts\.updated',\s*'network\.updated'\]/, 'useQuery 必须同时订阅 artifacts.updated 与 network.updated')
  assert.match(shared, /disabled=\{disabled\}[^\n]*stop|disabled=\{disabled\}\s+onClick=\{\(\) => void stop/, '停止分享保持可用')
})

// ───────────────────────── R2-29：查看器真实异步 hashchange 竞态桩 ─────────────────────────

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
type FakeParent = { children: FakeElement[]; replaceChild(next: FakeElement, old: FakeElement): void }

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
  closed: boolean
  stage: string
  createdAtEvent: number
  reply(body: unknown): void
  forceReply(body: unknown): void
}
type ViewerHarness = {
  elements: Record<string, FakeElement>
  frame(): FakeElement
  historyCalls: Array<{ url: string; connectionsAtCall: number }>
  connections: ViewerConnection[]
  events: string[]
  navigate(fragment: string): { oldURL: string; newURL: string }
  dispatchHash(newURL: string, oldURL?: string): void
}

function fragment(token: string): string {
  return new URLSearchParams({ relay: RELAY, host_id: ANNUAL_HOST, core_pub: ANNUAL_CORE_PUB, token }).toString()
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
  const baseHref = `https://site.example${VIEWER_PATH}${VIEWER_SEARCH}`
  const location = {
    href: `${baseHref}#${initialFragment}`,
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
    private tx: any = null
    private record: ViewerConnection
    private wsClosed = false

    constructor(url: string) {
      events.push('ws.new')
      const record: ViewerConnection = {
        url, hello: null, closed: false, stage: 'msg1', createdAtEvent: events.length - 1,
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
      this.onmessage?.({ data: new Uint8Array(bytes).buffer })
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
        this.record.hello = JSON.parse(dec.decode(payload))
        this.record.stage = 'ready'
        const [tx] = this.server!.split()
        this.tx = tx
      }
    }

    close(code = 1000) {
      if (this.wsClosed) return
      this.wsClosed = true
      events.push('ws.close')
      this.record.closed = true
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

  const navigate = (nextFragment: string) => {
    const oldURL = location.href
    const newURL = `${baseHref}#${nextFragment}`
    location.href = newURL
    location.pathname = VIEWER_PATH
    location.search = VIEWER_SEARCH
    location.hash = `#${nextFragment}`
    return { oldURL, newURL }
  }
  return {
    elements,
    frame: () => parent.children[0],
    historyCalls,
    connections,
    events,
    navigate,
    dispatchHash(newURL: string, oldURL = '') {
      for (const fn of [...(listeners.hashchange ?? [])]) fn({ type: 'hashchange', oldURL, newURL })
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

test('R2-29 查看器真实异步事件顺序：同轮先 B 后 C，事件 newURL 各自有效，旧事件不清空 C，最终只加载 C', async (t) => {
  const mark = viewer.elements['status-mark']
  const title = viewer.elements['status-title']
  const frame = () => viewer.frame()
  const failStates: string[] = []
  const recordState = () => { if (mark.dataset.state === 'error') failStates.push(title.textContent) }

  await t.test('初始 A 载入就绪', async () => {
    await waitUntil(() => viewer.connections.length === 1 && !!viewer.connections[0].hello)
    assert.deepEqual(viewer.connections[0].hello, { type: 'hello', mode: 'annual_view', token: TOKEN_A })
    viewer.connections[0].reply({ type: 'annual_view', html: '<html lang="zh"><head></head><body>REPORT-A</body></html>' })
    await waitUntil(() => mark.dataset.state === 'ready')
    assert.match(frame().srcdoc, /REPORT-A/)
  })

  await t.test('location 已到 C 时先派发 B 的旧 hashchange：不清空地址栏、不建 B 连接、不误报无效', async () => {
    const beforeConnections = viewer.connections.length
    const beforeHistory = viewer.historyCalls.length
    const b = viewer.navigate(fragment(TOKEN_B))
    const c = viewer.navigate(fragment(TOKEN_C)) // 同轮第二次切换：location 已经是 C
    const hashBefore = g.location.hash
    assert.equal(hashBefore, `#${fragment(TOKEN_C)}`)
    viewer.dispatchHash(b.newURL, b.oldURL) // 浏览器先派发 B 的事件（此时地址栏已是 C）
    recordState()
    assert.equal(g.location.hash, hashBefore, '旧事件不得清掉新地址的 fragment')
    assert.equal(viewer.connections.length, beforeConnections, '被更新导航取代的 B 不应建连')
    assert.equal(viewer.historyCalls.length, beforeHistory, '旧事件不应用 replaceState 清 C')
    assert.notEqual(title.textContent, '链接无效或不完整')
    viewer.dispatchHash(c.newURL, c.oldURL)
    recordState()
    assert.equal(g.location.hash, '', 'C 处理时清掉 bearer fragment')
    assert.equal(viewer.historyCalls.length, beforeHistory + 1)
    assert.equal(viewer.connections.length, beforeConnections + 1)
    await waitUntil(() => !!viewer.connections.at(-1)!.hello)
    assert.deepEqual(viewer.connections.at(-1)!.hello, { type: 'hello', mode: 'annual_view', token: TOKEN_C })
  })

  await t.test('C 授权后展示 C；旧 A/B 迟到帧不能覆盖', async () => {
    const connC = viewer.connections.at(-1)!
    viewer.connections[0].forceReply({ type: 'annual_view', html: '<html><body>LATE-A</body></html>' })
    connC.reply({ type: 'annual_view', html: '<html lang="en"><head></head><body>REPORT-C</body></html>' })
    await waitUntil(() => mark.dataset.state === 'ready')
    assert.match(frame().srcdoc, /REPORT-C/)
    assert.doesNotMatch(frame().srcdoc, /REPORT-A|LATE-A/)
    assert.deepEqual(failStates, [], '整个 B→C 切链过程不得出现无效链接')
  })

  await t.test('正常顺序 A→B→C 每次切换生效；B→无效显示无效并清旧报告', async () => {
    // 当前已 ready C；正常切到 B（事件与 location 同步）→ ready B → 正常切到 D。
    const b = viewer.navigate(fragment(TOKEN_B))
    viewer.dispatchHash(b.newURL, b.oldURL)
    await waitUntil(() => viewer.connections.length === 3 && !!viewer.connections[2].hello)
    viewer.connections[2].reply({ type: 'annual_view', html: '<html lang="zh"><head></head><body>PAGE-B</body></html>' })
    await waitUntil(() => mark.dataset.state === 'ready')
    assert.match(frame().srcdoc, /PAGE-B/)
    const d = viewer.navigate(fragment(TOKEN_D))
    viewer.dispatchHash(d.newURL, d.oldURL)
    await waitUntil(() => viewer.connections.length === 4 && !!viewer.connections[3].hello)
    viewer.connections[3].reply({ type: 'annual_view', html: '<html lang="en"><head></head><body>PAGE-D</body></html>' })
    await waitUntil(() => mark.dataset.state === 'ready')
    assert.match(frame().srcdoc, /PAGE-D/)

    // B→无效：清旧报告、不出连接、错误为无效。
    const bad = viewer.navigate('relay=not-valid')
    viewer.dispatchHash(bad.newURL, bad.oldURL)
    assert.equal(viewer.connections.length, 4)
    assert.equal(mark.dataset.state, 'error')
    assert.equal(title.textContent, '链接无效或不完整')
    assert.equal(frame().srcdoc, '')
    assert.equal(frame().hidden, true)
    viewer.connections[3].forceReply({ type: 'annual_view', html: '<html><body>LATE-D</body></html>' })
    assert.equal(frame().srcdoc, '')
    assert.equal(mark.dataset.state, 'error')
  })

  await t.test('同 URL 重试与旧连接异步：错误后重试 E，旧事件/旧响应不覆盖 E', async () => {
    const e = viewer.navigate(fragment(TOKEN_E))
    viewer.dispatchHash(e.newURL, e.oldURL)
    await waitUntil(() => viewer.connections.length === 5 && !!viewer.connections[4].hello)
    assert.deepEqual(viewer.connections[4].hello, { type: 'hello', mode: 'annual_view', token: TOKEN_E })
    const badConn = viewer.connections[4]
    badConn.reply({ type: 'error', error: { code: 'not_found' } })
    await waitUntil(() => mark.dataset.state === 'error' && badConn.closed)
    assert.equal(viewer.elements.retry.hidden, false)
    viewer.elements.retry.click()
    await waitUntil(() => viewer.connections.length === 6 && !!viewer.connections[5].hello)
    const retryConn = viewer.connections[5]
    assert.deepEqual(retryConn.hello, { type: 'hello', mode: 'annual_view', token: TOKEN_E })
    badConn.forceReply({ type: 'annual_view', html: '<html><body>LATE-BAD</body></html>' })
    retryConn.reply({ type: 'annual_view', html: '<html lang="zh"><head></head><body>RETRY-E</body></html>' })
    await waitUntil(() => mark.dataset.state === 'ready')
    assert.match(frame().srcdoc, /RETRY-E/)
    assert.doesNotMatch(frame().srcdoc, /LATE-BAD/)
    retryConn.forceReply({ type: 'annual_view', html: '<html><body>SECOND-E</body></html>' })
    assert.doesNotMatch(frame().srcdoc, /SECOND-E/)
  })
})
