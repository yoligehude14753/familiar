import { NoiseSocket } from './lib/noise'
import { lang } from './lib/i18n'
import { annualReportNoiseUrl, parseAnnualReportViewerFragment } from './lib/annualReportViewerProtocol'

type LinkData = NonNullable<ReturnType<typeof parseAnnualReportViewerFragment>>

const statusMark = document.querySelector<HTMLElement>('#status-mark')!
const statusTitle = document.querySelector<HTMLElement>('#status-title')!
const statusDetail = document.querySelector<HTMLElement>('#status-detail')!
const retryButton = document.querySelector<HTMLButtonElement>('#retry')!
const downloadApp = document.querySelector<HTMLAnchorElement>('#download-app')!
let reportFrame = document.querySelector<HTMLIFrameElement>('#report-frame')!
const connectTimeoutMs = 18_000
const copy = lang === 'en' ? {
  pageTitle: 'Annual report',
  eyebrow: 'Familiar · Annual report',
  home: 'Go to Familiar',
  prev: 'Previous page',
  next: 'Next page',
  loading: 'Connecting securely…',
  loadingDetail: 'The report is read over an encrypted connection. The link fragment has been removed from the address bar.',
  ready: 'Report loaded securely',
  readyDetail: 'The report is displayed in an isolated viewer.',
  downloadReadyDetail: 'The image is ready. Touch and hold or right-click the image in the report to save the full image.',
  invalid: 'This link is invalid or incomplete',
  invalidDetail: 'Check that you received the complete annual report link.',
  unavailable: 'The report is temporarily unavailable',
  unavailableDetail: 'The person who shared it may be offline, or the link may have expired. You can try again later.',
  retry: 'Retry',
} : {
  pageTitle: '年度报告',
  eyebrow: 'Familiar · 年度报告',
  home: '返回首页',
  prev: '上一页',
  next: '下一页',
  loading: '正在安全连接…',
  loadingDetail: '报告通过加密连接读取，链接片段已从地址栏移除。',
  ready: '报告已安全载入',
  readyDetail: '报告内容在隔离视图中显示。',
  downloadReadyDetail: '图片已生成。请在报告中长按或右键图片，保存原图。',
  invalid: '链接无效或不完整',
  invalidDetail: '请确认收到的是完整年报链接。',
  unavailable: '暂时无法读取报告',
  unavailableDetail: '分享者可能暂时离线，或链接已失效。你可以稍后重试。',
  retry: '重试',
}

document.title = `Familiar · ${copy.pageTitle}`
document.querySelector<HTMLElement>('#page-eyebrow')!.textContent = copy.eyebrow
document.querySelector<HTMLElement>('#page-title')!.textContent = copy.pageTitle
const footer = document.querySelector<HTMLElement>('#page-footer')!
const home = document.createElement('a')
home.href = '/'
home.style.cssText = 'display:inline-flex;align-items:center;min-height:44px;padding:0 16px;border-radius:10px;background:#532b13;color:#fff;font-size:14px;font-weight:600;text-decoration:none'
home.textContent = copy.home
footer.replaceChildren(home)

const navigation = document.createElement('nav')
const previous = document.createElement('button')
const counter = document.createElement('span')
const next = document.createElement('button')
previous.textContent = '←'
next.textContent = '→'
previous.ariaLabel = previous.title = copy.prev
next.ariaLabel = next.title = copy.next
counter.ariaLive = 'polite'
navigation.style.cssText = 'display:inline-flex;align-items:center;gap:12px;margin:0 0 18px 12px'
navigation.append(previous, counter, next)
downloadApp.after(navigation)

let page = 1
function showPage(data: Record<string, unknown>) {
  const { screen, total } = data
  if (typeof screen !== 'number' || !Number.isInteger(screen) || typeof total !== 'number'
      || !Number.isInteger(total) || total < 2 || screen < 1 || screen > total) return
  page = screen
  previous.disabled = screen === 1
  next.disabled = screen === total
  counter.textContent = [screen, total].join(' / ')
  navigation.style.display = 'inline-flex'
}
function turn(delta: number) {
  if (loadedGeneration !== generation) return
  reportFrame.contentWindow?.postMessage({ pam: 'annual-report-screen', screen: page + delta }, '*')
}
previous.addEventListener('click', () => turn(-1))
next.addEventListener('click', () => turn(1))

function readLinkAndClearFragment(): LinkData | null {
  const fragment = window.location.hash.slice(1)
  // Remove bearer data before validating or starting any network activity.
  window.history.replaceState(null, document.title, `${window.location.pathname}${window.location.search}`)
  return parseAnnualReportViewerFragment(fragment)
}

function showState(state: 'loading' | 'ready' | 'error', title: string, detail: string, retry = false) {
  statusMark.dataset.state = state
  statusTitle.textContent = title
  statusDetail.textContent = detail
  retryButton.hidden = !retry
  footer.hidden = state !== 'error' || retry
}

function reportDocument(html: string): string {
  // The generated five-screen report paints its content with an inline script.
  // Keep the trusted local template intact and confine it to an opaque-origin frame.
  const policy = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src data: blob:; font-src data:; media-src data: blob:; connect-src \'none\'; frame-src \'none\'; base-uri \'none\'; object-src \'none\'; form-action \'none\'"><meta name="referrer" content="no-referrer">'
  const head = /<head(?:\s[^>]*)?>/i.exec(html)
  if (head && head.index !== undefined) {
    const insertAt = head.index + head[0].length
    return `${html.slice(0, insertAt)}${policy}${html.slice(insertAt)}`
  }
  const doctype = /^(<!doctype[^>]*>\s*)/i.exec(html)
  if (doctype) return `${doctype[0]}${policy}${html.slice(doctype[0].length)}`
  return `<!doctype html><html><head>${policy}</head><body>${html}</body></html>`
}

function setDownloadAppLanguage(html: string) {
  const match = /<html\b[^>]*\blang=["']([^"']+)["']/i.exec(html)
  const english = /^en(?:-|$)/i.test(match?.[1] || '')
  const target = new URL('/download', location.origin)
  target.searchParams.set('lang', english ? 'en' : 'zh')
  downloadApp.href = target.toString()
  downloadApp.textContent = english ? 'Download Familiar' : '下载 Familiar'
  downloadApp.hidden = false
}

let linkData = readLinkAndClearFragment()
let activeSocket: NoiseSocket | null = null
let activeTimer: number | null = null
let generation = 0
let loadedGeneration = 0

// 报告在隔离 iframe 里自己展示「长按/右键保存原图」面板；外层页面只更新状态，
// 不把 dataUrl 转成 blob 再用 <a download> 合成下载（契约禁止合成下载）。
function showDownloadReady(data: unknown) {
  if (typeof data !== 'object' || data === null) return
  const message = data as Record<string, unknown>
  if (message.pam !== 'annual-report-png' || message.ratio !== '9:16') return
  showState('ready', copy.ready, copy.downloadReadyDetail)
}

function clearActiveTimer() {
  if (activeTimer !== null) {
    window.clearTimeout(activeTimer)
    activeTimer = null
  }
}

function closeActiveSocket() {
  const socket = activeSocket
  activeSocket = null
  clearActiveTimer()
  socket?.close()
}

/** 换片段时释放旧报告：优先替换 iframe 节点，断掉旧 contentWindow 的消息来源；无 DOM 父节点时退回清空 srcdoc。 */
function resetReportFrame() {
  navigation.style.display = 'none'
  loadedGeneration = 0
  let fresh: HTMLIFrameElement | null = null
  if (typeof reportFrame.cloneNode === 'function' && reportFrame.parentNode) {
    fresh = reportFrame.cloneNode(false) as HTMLIFrameElement
    fresh.removeAttribute('srcdoc')
    fresh.hidden = true
  }
  if (fresh && reportFrame.parentNode) {
    reportFrame.replaceWith(fresh)
    reportFrame = fresh
  } else {
    reportFrame.srcdoc = ''
    reportFrame.hidden = true
  }
  downloadApp.hidden = true
  if (typeof downloadApp.removeAttribute === 'function') downloadApp.removeAttribute('href')
  else downloadApp.href = ''
  downloadApp.textContent = ''
}

function fail(gen: number, socket: NoiseSocket | null) {
  if (gen !== generation) return
  if (socket && activeSocket !== socket) return
  if (activeSocket === socket) activeSocket = null
  clearActiveTimer()
  socket?.close()
  loadedGeneration = 0
  reportFrame.srcdoc = ''
  reportFrame.hidden = true
  showState('error', copy.unavailable, copy.unavailableDetail, Boolean(linkData))
}

function loadReport(gen: number, html: string, socket: NoiseSocket) {
  if (gen !== generation || activeSocket !== socket) return
  if (!html || html.length > 8 * 1024 * 1024) {
    fail(gen, socket)
    return
  }
  activeSocket = null
  clearActiveTimer()
  socket.close()
  loadedGeneration = gen
  setDownloadAppLanguage(html)
  reportFrame.srcdoc = reportDocument(html)
  reportFrame.hidden = false
  showState('ready', copy.ready, copy.readyDetail)
}

function connect() {
  const gen = generation
  const link = linkData
  if (!link) {
    showState('error', copy.invalid, copy.invalidDetail)
    return
  }
  const url = annualReportNoiseUrl(link.relay, link.hostId)
  if (!url) {
    linkData = null
    showState('error', copy.invalid, copy.invalidDetail)
    return
  }

  let socket: NoiseSocket
  try {
    socket = new NoiseSocket(url, link.corePub)
  } catch {
    fail(gen, null)
    return
  }
  activeSocket = socket
  let settled = false
  const timer = window.setTimeout(() => {
    if (gen !== generation || activeSocket !== socket || settled) return
    settled = true
    activeTimer = null
    fail(gen, socket)
  }, connectTimeoutMs)
  activeTimer = timer

  socket.onopen = () => {
    if (gen !== generation || activeSocket !== socket || settled) return
    socket.send(JSON.stringify({ type: 'hello', mode: 'annual_view', token: link.token }))
  }
  socket.onmessage = ({ data }) => {
    if (gen !== generation || activeSocket !== socket || settled) return
    let message: unknown
    try { message = JSON.parse(data) } catch { settled = true; clearActiveTimer(); fail(gen, socket); return }
    if (typeof message !== 'object' || message === null) {
      settled = true; clearActiveTimer(); fail(gen, socket); return
    }
    const frame = message as Record<string, unknown>
    if (frame.type === 'annual_view' && typeof frame.html === 'string') {
      settled = true
      clearActiveTimer()
      loadReport(gen, frame.html, socket)
      return
    }
    settled = true
    clearActiveTimer()
    fail(gen, socket)
  }
  socket.onerror = () => {
    if (gen !== generation || activeSocket !== socket || settled) return
    settled = true
    clearActiveTimer()
    fail(gen, socket)
  }
  socket.onclose = () => {
    if (gen !== generation || activeSocket !== socket || settled) return
    settled = true
    clearActiveTimer()
    fail(gen, socket)
  }
}

/**
 * 每次 hashchange（以及同链接重试）都走这一条：先清 bearer fragment、关闭旧连接、释放旧 iframe/下载入口并重置状态，
 * 再解析新参数、开启新代次。generation 让旧连接的晚到帧/错误/计时器都无法覆盖当前报告。
 */
function loadFromFragment(prepared?: { link: LinkData | null }) {
  let fragment: string | null = null
  ++generation
  if (!prepared) {
    fragment = window.location.hash.slice(1)
    window.history.replaceState(null, document.title, `${window.location.pathname}${window.location.search}`)
  }
  closeActiveSocket()
  resetReportFrame()
  showState('loading', copy.loading, copy.loadingDetail)
  linkData = prepared ? prepared.link : parseAnnualReportViewerFragment(fragment ?? '')
  connect()
}

retryButton.textContent = copy.retry
retryButton.addEventListener('click', () => loadFromFragment({ link: linkData }))
window.addEventListener('message', (event: MessageEvent<unknown>) => {
  if (event.source !== reportFrame.contentWindow) return
  if (loadedGeneration !== generation) return
  const data = event.data as Record<string, unknown> | null
  if (data?.pam === 'annual-report-page') showPage(data)
  else showDownloadReady(data)
})
window.addEventListener('hashchange', (event: HashChangeEvent) => {
  // 浏览器把多次导航的事件排队后依次派发：event.newURL 才是这次事件的导航目标。
  // 若地址栏已经是更新的 C，旧的 B 事件不能再读当前 hash、清地址栏或关闭 C 的连接。
  const newURL = typeof event.newURL === 'string' ? event.newURL : ''
  if (newURL && typeof window.location.href === 'string' && newURL !== window.location.href) return
  loadFromFragment()
})
loadFromFragment({ link: linkData })
