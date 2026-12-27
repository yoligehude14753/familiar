// 包内页面和 Core 网络入口分别解析。深链只传递一次性载荷，不让页面跟随链接来源跳转。
import * as path from 'node:path'
import { isWebJoinLink } from './deep-link'
import { GROUP_DISABLED_URL, GROUP_ENABLED } from './features'
import { originOf } from './navigation'
import { APP_ORIGIN, FIRST_OPEN_URL } from './host'
export { APP_ORIGIN, FIRST_OPEN_URL } from './host'

/** 网页和自家 scheme 的加入链接都由包内前端兑换。 */
export function joinStartUrl(link: string | null | undefined): string | null {
  if (typeof link !== 'string') return null
  const t = link.trim()
  if (!t) return null
  if (isWebJoinLink(t)) return FIRST_OPEN_URL
  return /^[a-z][a-z0-9+.-]*:\/\/join\/?#[A-Za-z0-9_-]+=*$/i.test(t) ? FIRST_OPEN_URL : null
}

/** 用 #join= 触发包内前端的冷启动或 hashchange 兑换。 */
export function joinLoadUrl(link: string | null | undefined): string | null {
  const target = joinStartUrl(link)
  if (!target) return null
  const text = String(link).trim()
  const h = text.indexOf('#')
  const hash = h >= 0 ? text.slice(h + 1) : ''
  // 自家 scheme 的 hash 是裸载荷（familiar://join#<payload>）；网页写法带 join= 前缀（https://…#join=<payload>）
  const payload = hash.replace(/^join=/i, '')
  return payload ? `${FIRST_OPEN_URL}#join=${payload}` : FIRST_OPEN_URL
}

/** 已登录时又收到 familiar://join 加入链接：不换账户，弹一句（同 Mac「这台电脑已经连接了 Familiar」） */
export function joinedAlreadyText(locale: string | undefined): { message: string; detail: string } {
  return /^en/i.test(locale ?? '')
    ? { message: 'This computer is already connected to Familiar', detail: 'Join links add a new device. Open this link on a device that is not signed in.' }
    : { message: '这台电脑已经连接了 Familiar', detail: '加入链接用于添加新设备，请在还未登录的设备上打开。' }
}

/** 团队邀请（`<scheme>://invite#<token>`，core/src/pam/team/invite.py 生成）→ 窗口要加载的地址。
 *  **与 joinLoadUrl 是两条路**：join 是设备配对（加入一台 Core），两种构建完全一样；invite 是加入一个团队，纯 Group 功能。
 *  无团队档（GROUP_ENABLED=false）：只给包内说明页，地址里不带 token —— 不兑换、不写失败日志、不弹原生对话框、不进重试。
 *  有团队档：壳不接管（返回 null），邀请的兑换在页面 pages/JoinTeam.tsx 里，壳的行为与以前一样（只记一行类别日志）。 */
export function teamInviteLoadUrl(link: string | null | undefined, group: boolean = GROUP_ENABLED): string | null {
  if (typeof link !== 'string') return null
  if (!/^[a-z][a-z0-9+.-]*:\/\/invite\/?#[\w-]+$/i.test(link.trim())) return null
  return group ? null : GROUP_DISABLED_URL
}

/** 用户填 / 选的入口 → Core 网络地址（只收 http(s)，去掉 query / hash，路径以 / 结尾）；不合格返回 null */
export function entryUrl(base: unknown): string | null {
  if (typeof base !== 'string') return null
  const text = base.trim()
  const withScheme = /^[a-z][a-z0-9+.-]*:/i.test(text) ? text : `https://${text}`
  try {
    const u = new URL(withScheme)
    if ((u.protocol !== 'http:' && u.protocol !== 'https:') || !u.hostname || u.username || u.password) return null
    const p = u.pathname.endsWith('/') ? u.pathname : `${u.pathname}/`
    return `${u.origin}${p}`
  } catch {
    return null
  }
}

/** 中继入口的形态：http(s)://<host>/h/<16 位 base32 host_id>(/…)，同 web/src/lib/net.ts 与 macOS EntryHealth.isRelay。
 *  中继只转 Noise WS（以及带 CORS 的 health 等接口），不托管网页；所以它可以是会话的 base（连接用），但绝不是窗口能加载的页面入口。 */
const RELAY_PATH = /^\/h\/[a-z2-7]{16}(?:\/|$)/i
export function isRelayUrl(url: unknown): boolean {
  if (typeof url !== 'string') return false
  const text = url.trim()
  if (!text) return false
  const withScheme = /^[a-z][a-z0-9+.-]*:/i.test(text) ? text : `https://${text}`
  try {
    const u = new URL(withScheme)
    if ((u.protocol !== 'http:' && u.protocol !== 'https:') || !u.hostname || u.username || u.password) return false
    return RELAY_PATH.test(u.pathname)
  } catch {
    return false
  }
}

/** 可直接探测并登录的 Core 地址。Relay 只走 Noise WS */
export function pageEntryUrl(base: unknown): string | null {
  const url = entryUrl(base)
  return url && !isRelayUrl(url) ? url : null
}

/** 分流页填的入口先探一下再换过去（同 macOS FirstOpen.probeTimeout：https 5 s，其余 3 s）：只接收 Familiar Core 的 health JSON（有 core_id），普通网页不能作为入口。
 *  中继地址直接拒绝（不能再把窗口导去中继网页；经中继加入远端 Core 走 entry-switch 的包内前端 + Noise WS 长连接）。 */
export async function probeEntry(url: string, fetchFn: (u: string, init: { signal: AbortSignal; cache: 'no-store' }) => Promise<{ ok: boolean; json(): Promise<unknown> }> = fetch): Promise<boolean> {
  if (isRelayUrl(url)) return false
  const ac = new AbortController()
  const h = setTimeout(() => ac.abort(), url.startsWith('https:') ? 5000 : 3000)
  try {
    const response = await fetchFn(`${url}v1/health`, { signal: ac.signal, cache: 'no-store' })
    if (!response.ok) return false
    const data = await response.json() as { ok?: boolean; core_id?: unknown }
    return data?.ok === true && typeof data.core_id === 'string'
  } catch { return false } finally { clearTimeout(h) }
}

export function isFirstOpen(url: string): boolean {
  return originOf(url) === APP_ORIGIN
}

/** 窗口要加载的地址（main.ts 的 load 用）：同一包内页（app://familiar）之间换地址时，若只改 hash
 *  （如 index.html → index.html#own / #/settings → index.html），Chromium 会做 same-document hash 导航，
 *  不重载文档、不重跑 preload 的 nativeInit，window.__PAM_NATIVE__ 的 firstOpen / session 停在旧值。
 *  因此给同源包内页的目标地址加一个查询串 `_r=<nonce>`，让 Chromium 跳过 same-document 导航、强制重载文档。
 *  `appFile()` 只看 `u.pathname`，前端路由只看 `location.hash`；`_r` 只影响这次加载，不写入任何配置。
 *  热启动的深链 `#join=` 必须保留原样走同文档 hashchange（见 web/src/main.tsx redeemHashJoin），不加 `_r`。
 *  非 app://familiar、跨域切换或含 `#join=` 的地址原样返回。 */
export function appReloadUrl(currentUrl: string, targetUrl: string, nonce: number = Date.now()): string {
  if (!isFirstOpen(currentUrl) || !isFirstOpen(targetUrl) || /#join=/i.test(targetUrl)) return targetUrl
  try {
    const u = new URL(targetUrl)
    u.searchParams.set('_r', String(nonce))
    return u.toString()
  } catch {
    return targetUrl
  }
}

/** app://familiar/<路径> → 包内 web 目录里的文件；越界或不是本 host 返回 null；没有扩展名的路径都给 index.html（前端是 hash 路由） */
export function appFile(webDir: string, url: string, sep: path.PlatformPath = path): string | null {
  let u: URL
  try { u = new URL(url) } catch { return null }
  if (originOf(url) !== APP_ORIGIN) return null
  let rel: string
  try { rel = decodeURIComponent(u.pathname).replace(/^\/+/, '') } catch { return null }
  if (!rel || !sep.extname(rel)) rel = 'index.html'
  const root = sep.resolve(webDir)
  const file = sep.resolve(root, rel)
  return file.startsWith(root + sep.sep) ? file : null
}
