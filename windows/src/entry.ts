// 窗口显示哪个入口：开发用 PAM_WEB_URL；否则用户选过的入口（entry.json）；再否则旧版存下的会话地址；再否则出厂入口（build-info.json 的 bootstrap，
// 同 macOS PamBootstrap）；都没有就是包内 web 的首次打开分流页（app://familiar，FirstOpen.tsx）。从兜底页退回分流页时 entry.json 记的是分流页本身。
// 收到加入链接 / 算力链接时，joinStartUrl 决定窗口接着加载哪一个地址（同 macOS FirstOpen.parseJoin 的两种写法）。纯函数，测试直接调。
// 中继入口 <relay>/h/<host_id> 只转 Noise WS，不托管网页（GET 404），绝不是窗口可加载的网页入口：所有入口判定都先过 isRelayUrl / pageEntryUrl。
import * as path from 'node:path'
import { isWebJoinLink } from './deep-link'
import { GROUP_DISABLED_URL, GROUP_ENABLED } from './features'
import { originOf } from './navigation'
import type { Route } from './entry-route'

export const APP_ORIGIN = 'app://familiar'
export const FIRST_OPEN_URL = `${APP_ORIGIN}/index.html`

/** 启动时的活核快路径（P9）：本机默认端口上已经有一只健康的本机核在答话（登录自启的看护通常已经把它起好了），
 *  就别再绕道分流页让用户点一次「在这台电脑上运行」——直接把窗口交给它，少一次 origin 切换、少一次闪跳。
 *
 *  只改「本该去分流页」这一种：用户选的入口、开发覆盖（PAM_WEB_URL）、退休后的分流页一律不动（那是明确的意图）。
 *  route.reason 的枚举在 entry-route.ts（W02 / W07 也读那张表），这里不新增值，只回报 fast 给日志用。 */
export function preferLiveLocal(route: Route, facts: { installed: boolean; live: boolean; url: string }): { route: Route; fast: boolean } {
  // 只有真正的「首次打开分流页」才走活核快路径；kind='relay'（包内前端连中继）是明确的远端会话，不能被劫持回本机核 127.0.0.1:18820
  if (route.kind === 'first-open' && facts.installed && facts.live) {
    return { route: { kind: 'local', url: facts.url, reason: 'local' }, fast: true }
  }
  return { route, fast: false }
}

/** 加入链接的两种写法里窗口该加载什么：网页入口（https://…#join=…）直接加载它 —— 页面自己擦 hash、Noise 兑换、种 cookie；
 *  自家 scheme（familiar://join#…）交给包内分流页。不是加入链接返回 null。
 *  两种情况都不写进 entry.json：URL 里带着一次性配对令牌，记下来只会留在磁盘上（main.ts 用 load 而不是 navigate）。 */
export function joinStartUrl(link: string | null | undefined): string | null {
  if (typeof link !== 'string') return null
  const t = link.trim()
  if (!t) return null
  if (isWebJoinLink(t)) {
    // 中继网页没有可加载的页面（只转 Noise WS / health，GET 404）：网页形态的中继加入链接也必须
    // 交给包内分流页（载荷由 joinLoadUrl 放进 hash），绝不直接返回 https://<relay>/h/<id>#join=…
    return isRelayUrl(t) ? FIRST_OPEN_URL : t
  }
  return /^[a-z][a-z0-9+.-]*:\/\/join\/?#[A-Za-z0-9_-]+=*$/i.test(t) ? FIRST_OPEN_URL : null
}

/** 加入链接 → 窗口实际要加载的地址（main.ts 的 receiveLink 用它）：网页入口原样；自家 scheme 交给包内分流页，
 *  载荷放进 hash：app://familiar/index.html#join=<载荷>，和 H5 的 https://<入口>#join=… 同一个形状（web lib/join.ts 的 RE 认它，
 *  页面自己擦掉地址栏里的 hash 再兑换）。
 *  以前自家 scheme 只往窗口里发一条 pam-join-link 事件：web 没有监听者，冷启动时窗口甚至还没建，链接等于没人接。 */
export function joinLoadUrl(link: string | null | undefined): string | null {
  const target = joinStartUrl(link)
  if (!target) return null
  if (target !== FIRST_OPEN_URL) return target
  const text = String(link)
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

/** 用户填 / 选的入口 → 窗口要加载的地址（只收 http(s)，去掉 query / hash，路径以 / 结尾）；不合格返回 null */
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

/** 入口地址里能被窗口加载的那一种：等于 entryUrl(base)，但中继地址返回 null（中继只转 Noise WS，不是可加载的网页入口） */
export function pageEntryUrl(base: unknown): string | null {
  const url = entryUrl(base)
  return url && !isRelayUrl(url) ? url : null
}

export interface StartOptions { env?: string; entry?: string | null; sessionBase?: unknown; bootstrap?: readonly string[] }

export function startUrl(o: StartOptions): string {
  // 开发覆盖（PAM_WEB_URL）仍是第一个候选；但它同样不能把窗口导去中继网页
  const env = pageEntryUrl(o.env)
  if (env) return env
  // 用户从确认页「换一个入口」回到过分流页、之后还没登上任何可用入口：下次打开还是分流页，不再落回出厂入口的确认页
  const chosenFirstOpen = typeof o.entry === 'string' && isFirstOpen(o.entry) && !pageEntryUrl(o.sessionBase)
  if (chosenFirstOpen) return FIRST_OPEN_URL
  // 入口 / 会话 / 出厂入口都严禁返回中继 URL：中继不是网页入口，落到包内分流页（entry-route 标成 kind='relay'）
  if (isRelayUrl(o.entry)) return FIRST_OPEN_URL
  const entry = pageEntryUrl(o.entry)
  if (entry) return entry
  if (isRelayUrl(o.sessionBase)) return FIRST_OPEN_URL
  const session = pageEntryUrl(o.sessionBase)
  if (session) return session
  const boot = pageEntryUrl(o.bootstrap?.[0])
  if (boot) return boot
  return FIRST_OPEN_URL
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

/** 入口连不上时依次换着试的地址：起始入口在前，出厂入口接在后面（去重）；开发覆盖只试它自己，分流页不轮换 */
export function fallbackUrls(o: StartOptions): string[] {
  const start = startUrl(o)
  if (isFirstOpen(start) || pageEntryUrl(o.env)) return [start]
  const out = [start]
  for (const u of o.bootstrap ?? []) {
    const e = pageEntryUrl(u)
    if (e && !out.includes(e)) out.push(e)
  }
  return out
}

/** 出厂入口只对自己连过那台 Core 的电脑生效（选过的入口或会话地址里有它）：安装包会被转给别人，新装的电脑一律从分流页开始，只能走配对进别人的 Core */
export function trustedBootstrap(bootstrap: readonly string[], own: readonly unknown[]): string[] {
  const mine = new Set(own.map(entryUrl).filter((u): u is string => !!u))
  return bootstrap.some((u) => { const e = entryUrl(u); return !!e && mine.has(e) }) ? [...bootstrap] : []
}

export function isFirstOpen(url: string): boolean {
  return originOf(url) === APP_ORIGIN
}

/** 窗口要加载的地址（main.ts 的 load 用）：同一包内页（app://familiar）之间换地址时，若只改 hash
 *  （如 index.html → index.html#own / #/settings → index.html），Chromium 会做 same-document hash 导航，
 *  不重载文档、不重跑 preload 的 nativeInit，window.__PAM_NATIVE__ 的 firstOpen / session 停在旧值。
 *  因此给同源包内页的目标地址加一个查询串 `_r=<nonce>`，让 Chromium 跳过 same-document 导航、强制重载文档。
 *  `appFile()` 只看 `u.pathname`，前端路由只看 `location.hash`；`_r` 只影响这次加载，调用方仍应把原始干净的
 *  `url` 交给 setHostUrl / saveEntry（不把 `_r` 持久化进 entry.json）。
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
