// 主窗口只展示包内首页和无团队说明页。连接目标不能成为页面地址。
// 运行 `node --test test/entry-route.test.mjs` 前先在 windows 执行 `npm run build`。
// 仅依赖 URL 解析和包内页面常量，不查磁盘、不探测网络。
import { GROUP_DISABLED_URL } from './features'
import { APP_ORIGIN, FIRST_OPEN_URL } from './host'
import { entryUrl, isFirstOpen, isRelayUrl, pageEntryUrl } from './entry'
import { sameOrigin } from './navigation'
import { isLocalCoreUrl as isLocal } from './local-core'

export function isShellDocument(url: string): boolean {
  try {
    const u = new URL(url)
    if (u.username || u.password || `${u.protocol}//${u.host}` !== APP_ORIGIN) return false
    const document = APP_ORIGIN + u.pathname
    return document === FIRST_OPEN_URL || document === GROUP_DISABLED_URL
  } catch { return false }
}

export function bundledPage(target: string): string {
  return isShellDocument(target) ? target : FIRST_OPEN_URL
}

// ---- 窗口入口状态机（纯逻辑，测试直接调）：启动挑哪个入口、加载失败往哪走 ----
// 两个状态事实：本机核在不在（LocalCore.installed，retired.json 在就是不在）、入口指向谁（entry.json / 会话地址）。
// 两个事件：启动（挑第一个要加载的入口）、加载失败（did-fail-load 之后往哪走）。
// 真正要加载进窗口的页面始终经 bundledPage 收口到包内页面；这里只负责把「连接目标」选对，
// 不把中继或已退休的本机核地址当成可加载网页。

export type RouteKind = 'dev' | 'first-open' | 'local' | 'relay' | 'remote'
export type RouteReason =
  | 'env' // 开发覆盖（PAM_WEB_URL）
  | 'first-open' // 包内分流页
  | 'local' // 这台电脑上的本机核
  | 'entry' // 用户选的入口（entry.json）
  | 'session' // 旧会话里记着的地址
  | 'bootstrap' // 出厂入口（只对加入过它的电脑生效）
  | 'local-retired' // 本机核退休了、入口还指着它，也没有可用会话 → 分流页
  | 'local-retired-repair' // 同上，但会话里有非中继远端地址 → 直接去远端；或会话是中继 → 包内前端连中继
  | 'relay' // 有效目标只有中继地址（中继只转 Noise WS，不是可加载网页）→ 包内前端，由它经 Noise WS 连中继

export interface Route { kind: RouteKind; url: string; reason: RouteReason }

export interface StartOptions { env?: string; entry?: string | null; sessionBase?: unknown; bootstrap?: readonly string[] }

/** 启动时要的事实：入口 / 会话 / 出厂入口 / 开发覆盖 / 本机核在不在 */
export interface RouteFacts extends StartOptions { installed: boolean }

/** 启动时的活核快路径（P9）：只改「本该去分流页」这一种；kind='relay' 不能被劫持回本机核。 */
export function preferLiveLocal(route: Route, facts: { installed: boolean; live: boolean; url: string }): { route: Route; fast: boolean } {
  if (route.kind === 'first-open' && facts.installed && facts.live) {
    return { route: { kind: 'local', url: facts.url, reason: 'local' }, fast: true }
  }
  return { route, fast: false }
}

export function startUrl(o: StartOptions): string {
  const env = pageEntryUrl(o.env)
  if (env) return env
  const chosenFirstOpen = typeof o.entry === 'string' && isFirstOpen(o.entry) && !pageEntryUrl(o.sessionBase)
  if (chosenFirstOpen) return FIRST_OPEN_URL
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

export function trustedBootstrap(bootstrap: readonly string[], own: readonly unknown[]): string[] {
  const mine = new Set(own.map(entryUrl).filter((u): u is string => !!u))
  return bootstrap.some((u) => { const e = entryUrl(u); return !!e && mine.has(e) }) ? [...bootstrap] : []
}

/** 本机核退休了但入口还指着它：这条是唯一出口，两个事件共用（启动、加载失败） */
export function retiredRoute(facts: { sessionBase?: unknown }): Route {
  const remote = entryUrl(facts.sessionBase)
  if (remote && isRelayUrl(remote)) return { kind: 'relay', url: FIRST_OPEN_URL, reason: 'local-retired-repair' }
  return remote && !isLocal(remote)
    ? { kind: 'remote', url: remote, reason: 'local-retired-repair' }
    : { kind: 'first-open', url: FIRST_OPEN_URL, reason: 'local-retired' }
}

/** 有效目标是不是「只有中继地址」：entry 是中继，或 sessionBase 是中继且没有非中继 entry（含 entry 是分流页 / 空） */
function relayOnly(facts: RouteFacts): boolean {
  if (isRelayUrl(facts.entry)) return true
  const entry = entryUrl(facts.entry)
  const session = entryUrl(facts.sessionBase)
  if (isRelayUrl(session) && !(entry && !isRelayUrl(entry))) return true
  if (!entry && !session && isRelayUrl(facts.bootstrap?.[0])) return true
  return false
}

/** 这个地址是哪一项输入给的（只用来写日志，不参与判断） */
function reasonFor(facts: RouteFacts, base: string): RouteReason {
  if (entryUrl(facts.env) === base) return 'env'
  if (isFirstOpen(base)) return 'first-open'
  if (entryUrl(facts.entry) === base) return 'entry'
  if (entryUrl(facts.sessionBase) === base) return 'session'
  return 'bootstrap'
}

/** 启动时窗口第一个要加载的入口（main.ts createWindow） */
export function resolveStart(facts: RouteFacts): Route {
  const dev = pageEntryUrl(facts.env)
  if (dev) return { kind: 'dev', url: dev, reason: 'env' }
  const base = startUrl(facts)
  if (isRelayUrl(base)) return { kind: 'relay', url: FIRST_OPEN_URL, reason: 'relay' }
  if (isFirstOpen(base)) {
    return relayOnly(facts)
      ? { kind: 'relay', url: FIRST_OPEN_URL, reason: 'relay' }
      : { kind: 'first-open', url: base, reason: 'first-open' }
  }
  if (isLocal(base)) return facts.installed ? { kind: 'local', url: base, reason: 'local' } : retiredRoute(facts)
  const reason = reasonFor(facts, base)
  return { kind: 'remote', url: base, reason }
}

/** 每次真正 load 之前过一遍（main.ts load）：中继 / 退休本机核地址改写成包内页面。 */
export function resolveTarget(target: string, facts: { installed: boolean; sessionBase?: unknown }): Route {
  if (isRelayUrl(target)) return { kind: 'relay', url: FIRST_OPEN_URL, reason: 'relay' }
  if (isFirstOpen(target)) return { kind: 'first-open', url: target, reason: 'first-open' }
  if (isLocal(target)) return facts.installed ? { kind: 'local', url: target, reason: 'local' } : retiredRoute(facts)
  return { kind: 'remote', url: target, reason: 'entry' }
}

export interface FailureFacts {
  /** did-fail-load 报的地址 */
  url: string
  installed: boolean
  /** 现在轮换用的候选入口 */
  candidates: readonly string[]
  /** 正在切入口（entry-switch.ts）：这次失败归它处理 */
  switching?: boolean
  sessionBase?: unknown
  /** 开发覆盖（PAM_WEB_URL）：它连不上就只重试它自己，不改地址 */
  env?: string
}

export type FailureAction =
  | { action: 'ignore'; why: 'own-page' | 'switching' }
  | { action: 'divert'; url: string; reason: RouteReason }
  | { action: 'rotate'; url: string }

/** 主页面加载失败之后往哪走（main.ts did-fail-load） */
export function resolveLoadFailure(f: FailureFacts): FailureAction {
  if (isFirstOpen(f.url)) return { action: 'ignore', why: 'own-page' }
  if (f.switching) return { action: 'ignore', why: 'switching' }
  const dev = entryUrl(f.env)
  if (dev && sameOrigin(f.url, dev)) return { action: 'rotate', url: dev }
  if (isLocal(f.url) && !f.installed) {
    const r = retiredRoute(f)
    return { action: 'divert', url: r.url, reason: r.reason }
  }
  const usable = f.candidates.filter((c) => (f.installed || !isLocal(c)) && !isRelayUrl(c))
  if (!usable.length) {
    const r = retiredRoute(f)
    return { action: 'divert', url: r.url, reason: r.reason }
  }
  const i = usable.findIndex((c) => sameOrigin(c, f.url))
  return { action: 'rotate', url: usable[(i + 1) % usable.length] }
}
