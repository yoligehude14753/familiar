// 文件下载状态（media-file-packages MF-11 / MF-13）：macOS 壳里文件卡、附件卡、压缩包成员行的“打开 / 存到下载 / 在 Finder 中显示 / 分享”
// 都交原生 file.open（FileOpen.swift，URLSession 带进度下到缓存），原生回推 pamNative.fileEvent({key, state, percent?, reason?, path?})；
// 卡片按 key 订阅，第二行显示“正在下载 n%”、失败原因 + 重试、“已存到“下载” · 在 Finder 中显示”。普通浏览器没有原生壳：只有 <a download>，进度交浏览器。
// 用法：fetchFile(httpUrl, key, path, name, then, anchor?, headers?)；useFetch(key) 取状态；failText(reason)
// B8：令牌**不再拼进地址**。httpUrl 给的是不带令牌的地址（片段里那份给页面内 JS 用），真正取文件靠 `headers`
// （Authorization: Bearer）或壳自己的本机凭据（X-Pam-Local）——所以这里把 headers 一起交给原生，浏览器这条路就地 fetch 成 blob。
import { useSyncExternalStore } from 'react'
import { getTicketSource, nativeCall, nativePost, shellCan } from './bridge'
import { isRelay, stripToken, type CoreClient } from './client'
import { t } from './i18n'
import { isRelayUrl } from './net'
import { hasTunnel, tunnelFetch } from './tunnel'

export type Then = 'open' | 'save' | 'reveal' | 'share' | 'quicklook'
export type Reason = 'auth' | 'gone' | 'size' | 'network' | 'noapp' | 'other'
/** 原生下载 / 拖出的鉴权头：可以直接给一份，也可以给 getter 在每次尝试（含重试）时现取新的会话头。 */
export type HeaderSource = Record<string, string> | (() => Record<string, string>)
export type FetchState =
  | { state: 'running'; percent: number }
  | { state: 'failed'; reason: Reason; retry: () => void }
  | { state: 'saved'; path: string }

const states = new Map<string, FetchState>()
const subs = new Set<() => void>()
const emit = () => subs.forEach((f) => f())
function set(key: string, v: FetchState | null) { if (v) states.set(key, v); else states.delete(key); emit() }
export function fetchStateOf(key: string): FetchState | undefined { return states.get(key) }
function resolveHeaders(headers?: HeaderSource): Record<string, string> | undefined {
  const raw = typeof headers === 'function' ? headers() : headers
  if (!raw) return undefined
  const out: Record<string, string> = {}
  for (const [k, v] of Object.entries(raw)) if (typeof v === 'string' && v) out[k] = v
  return Object.keys(out).length ? out : undefined
}

/** 壳声明了文件能力（Mac 壳自带）才交原生；Windows 壳和浏览器一样走浏览器下载，菜单不出现 Finder / 快速查看 */
export const nativeFiles = () => shellCan('files')

/** 没有原生文件能力时（浏览器、Windows/Linux 原生壳）的下载：<a download>，进度交浏览器。
 *  B8/P0-1：任何地址都不带 bearer token（会进历史记录 / Referer / 代理日志）。
 *  传 CoreClient 时经 httpFetchAuth / 原生 transport.http 取回字节再 blob 下载（原生壳里即使没有 files 能力也不会 401）；
 *  老调用点传 httpUrl 函数时沿用 Authorization 头 fetch / 中继隧道，兜底地址也先去掉令牌。 */
export type BrowserDownloadSource = ((p: string) => string) | Pick<CoreClient, 'httpUrl' | 'httpFetchAuth' | 'ticketSrc'>
export async function browserDownload(source: BrowserDownloadSource, url: string, name: string, headers?: HeaderSource) {
  const client = typeof source === 'function' ? null : source
  const httpUrl = typeof source === 'function' ? source : source.httpUrl.bind(source)
  const target = stripToken(/^https?:/.test(url) ? url : httpUrl(url))
  const hit = () => {
    const a = document.createElement('a')
    a.download = name
    a.rel = 'noopener'
    document.body.appendChild(a)
    return a
  }
  const viaBlob = (blob: Blob) => {
    const a = hit()
    const href = URL.createObjectURL(blob)
    a.href = href
    try { a.click() } finally { a.remove(); setTimeout(() => URL.revokeObjectURL(href), 60_000) }
  }
  const clickHref = (href: string) => {
    const clean = stripToken(href)
    if (/[?#&]access_token=/.test(clean)) return
    const a = hit()
    a.href = clean
    try { a.click() } finally { a.remove() }
  }
  const h = resolveHeaders(headers)
  // CoreClient path: authenticated fetch (native transport.http in native shells, tunnel in relay mode).
  if (client && url.startsWith('/')) {
    try {
      const r = await client.httpFetchAuth(url, h ? { headers: h } : {})
      if (r.ok) { viaBlob(await r.blob()); return }
    } catch { /* fall through to ticketed/tokenless fallback */ }
    try {
      const ticketUrl = stripToken(await client.ticketSrc(url, { fresh: true }))
      if (ticketUrl && !/[?#&]access_token=/.test(ticketUrl)) { clickHref(ticketUrl); return }
    } catch { /* fall through */ }
    clickHref(target)
    return
  }
  // 中继不转普通 HTTP（落到 https://relay.../h/<id>/v1/... 只会 404）：经当前 Noise 隧道按相对路径取回 Blob 再交给 <a download>
  if (hasTunnel() && (isRelay(target) || isRelayUrl(target))) {
    const path = (() => {
      if (url.startsWith('/')) return url
      try {
        const u = new URL(target)
        const m = /^\/h\/[A-Za-z0-9_-]{8,}(?=\/|$)/.exec(u.pathname)
        return (m ? u.pathname.slice(m[0].length) || '/' : u.pathname) + u.search
      } catch { return url }
    })()
    try {
      const r = await tunnelFetch(path, { headers: h })
      if (r.ok) { viaBlob(await r.blob()); return }
    } catch { /* 取不到不跳回会 404 的中继地址 */ }
    return
  }
  if (h) {
    try {
      const r = await fetch(target, { headers: h, cache: 'no-store' })
      if (r.ok) { viaBlob(await r.blob()); return }
    } catch { /* 取不到就走下面的兜底 */ }
  }
  clickHref(target)
}

/** Strip credentials from any fallback URL (relative or absolute). */
function tokenlessUrl(httpUrl: (p: string) => string, path: string): string {
  const u = stripToken(httpUrl(path))
  return /[?#&]access_token=/.test(u) ? stripToken(u) : u
}

/** 失败原因的文案（三端同一套，§4）；noapp 要类型名 */
export function failText(r: Reason, type = '') {
  switch (r) {
    case 'network': return t('连接断开，没下载下来')
    case 'gone': return t('这个文件已经删了或被移走了')
    case 'size': return t('下载不完整')
    case 'noapp': return t('这台 Mac 上没有能打开 {0} 的应用', type || t('这种文件'))
    default: return t('下载失败')
  }
}

export type Result = { ok: boolean; reason?: Reason; path?: string }

/** Native file.open must receive a short-lived ticketed URL, never a URL carrying a bearer token. */
async function ticketedUrl(path: string, fresh: boolean): Promise<string | null> {
  const src = getTicketSource()
  if (!src) return null
  try {
    const u = await src(path, fresh ? { fresh: true } : undefined)
    if (typeof u !== 'string' || !u) return null
    // Never accept a URL that still leaks an access_token in query or fragment.
    if (/[?#&]access_token=/.test(u)) return null
    return u
  } catch { return null }
}

/** 交原生下载并 then；auth 失败等一下按新令牌重试一次（免登录会换令牌，artifacts-preview D9）。
 *  path 是 Core 相对地址（/v1/artifacts/{id}/file、/v1/files/{id}、…/member?path=）；优先用短期票据地址，无票据来源时回退 httpUrl。 */
export async function fetchFile(httpUrl: (p: string) => string, key: string, path: string, name: string, then: Then, anchor?: DOMRect | null, headers?: HeaderSource, authRetried = false): Promise<Result> {
  if (states.get(key)?.state === 'running') return { ok: false, reason: 'other' }
  set(key, { state: 'running', percent: 0 })
  // 每次尝试都重新解析 headers：令牌刷新后，auth 重试与失败后的手动重试都要拿到新头。
  const h = resolveHeaders(headers)
  const ticket = await ticketedUrl(path, authRetried)
  const url = ticket ?? tokenlessUrl(httpUrl, path)
  const r = await nativeCall<Result>({ type: 'file.open', mode: then, url, name, key,
    ...(h ? { headers: h } : {}), // B8：令牌走头，不进地址（壳认 headers 就用，不认时靠自己的 X-Pam-Local）
    anchor: anchor ? { x: anchor.left, y: anchor.top, w: anchor.width, h: anchor.height } : null })
  if (r?.ok) {
    set(key, then === 'save' && r.path ? { state: 'saved', path: r.path } : null)
    return r
  }
  const reason: Reason = r?.reason ?? 'other'
  if (reason === 'auth' && !authRetried) {
    set(key, null)
    await new Promise((res) => setTimeout(res, 1500)) // 令牌过期时 WS 那边会换新令牌（refreshAuth），等一下用新令牌再取一次
    return fetchFile(httpUrl, key, path, name, then, anchor, headers, true)
  }
  set(key, { state: 'failed', reason, retry: () => { void fetchFile(httpUrl, key, path, name, then, anchor, headers) } })
  return { ok: false, reason }
}

/** macOS 壳里把文件卡拖到 Finder / 桌面（原生 NSFilePromiseProvider，松手后才下载）：给 draggable 元素的 onDragStart 用。
 *  Ticket resolution is prewarmed before the drag starts; the dragstart handler itself posts synchronously
 *  (never awaits inside the gesture) and never falls back to a bearer-token URL. */
export function dragOut(httpUrl: (p: string) => string, key: string, path: string, name: string, headers?: HeaderSource) {
  let cached: string | null = null
  const prewarm = () => {
    if (!getTicketSource()) return
    void ticketedUrl(path, false).then((ticket) => {
      if (ticket && !/[?#&]access_token=/.test(ticket)) cached = ticket
    })
  }
  prewarm()
  const post = (url: string) => {
    const h = resolveHeaders(headers)
    nativePost({ type: 'file.drag', url, name, key, ...(h ? { headers: h } : {}) })
  }
  return (e: React.DragEvent) => {
    e.preventDefault()
    if (cached && !/[?#&]access_token=/.test(cached)) { post(cached); return }
    // Synchronous tokenless fallback: headers are resolved at dragstart, URL never carries a bearer token.
    post(tokenlessUrl(httpUrl, path))
  }
}

/** Core 删了这些附件（files.deleted）：Mac 壳把缓存里的副本一起删（缓存目录名 = FileCard fileKey，以 file_id 开头） */
export function evictFiles(ids: string[]) {
  const keep = ids.filter((x) => /^[A-Za-z0-9_-]{1,64}$/.test(x))
  if (keep.length && nativeFiles()) nativePost({ type: 'file.evict', ids: keep })
}

/** “在 Finder 中显示”已存好的文件 */
export function revealSaved(path: string) { void nativeCall({ type: 'file.reveal', path }) }

/** 原生按 50 ms 节流推进度（只有进度，结果走 fetchFile 的回复） */
;(window as any).pamNative = Object.assign((window as any).pamNative || {}, {
  fileEvent(e: { key?: string; percent?: number }) {
    if (!e?.key || states.get(e.key)?.state !== 'running') return
    set(e.key, { state: 'running', percent: Math.max(0, Math.min(100, Math.round(e.percent ?? 0))) })
  },
})

export function useFetch(key: string): FetchState | undefined {
  return useSyncExternalStore((f) => { subs.add(f); return () => { subs.delete(f) } }, () => states.get(key))
}
