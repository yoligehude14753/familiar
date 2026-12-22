// 窗口入口的状态机（纯逻辑，测试直接调）：把「窗口该显示哪个入口」收成一张表，不再散落在 main.ts 的多个 if 里。
//
// 两个状态事实：本机核在不在（LocalCore.installed，retired.json 在就是不在）、入口指向谁（entry.json / 会话地址）。
// 两个事件：启动（挑第一个要加载的入口）、加载失败（did-fail-load 之后往哪走）。
//
// 真实故障（beta28 L2-llmin）：加入链接接上远端 Core 之后，入口没跟着会话走 —— entry.json 还留着
// http://127.0.0.1:18820/，而本机核按设计退休了（retired.json 在 → installed=false）。老代码两处各判一半：
// load() 里 `sameOrigin(url, SOLO_URL) && localCore.installed` 不成立就直接 loadURL(本机核)，did-fail-load 又把
// candidates 里的同一个死地址轮着重试 → 窗口永久停在「暂时连不上 Familiar，正在重试…」，日志每 3 秒一条
// ERR_CONNECTION_REFUSED，而会话其实是好的。
//
// 表（state × event → action）：
//   启动 / 本机核退休 / 入口指着本机核：
//     - 会话里有可用的远端地址 → 去那里（reason=local-retired-repair：那是真的入口，只是 entry.json 没跟上）
//     - 会话里也没有            → 回包内分流页（reason=local-retired），用户可以重新接上 / 换地址
//   启动 / 本机核还在 / 入口指着本机核 → 本机核入口（起看护、等 /v1/health）
//   加载失败 / 本机核退休     → 同上两条（divert），不再轮换回死地址
//   加载失败 / 其余           → 轮到下一个候选入口（rotate）；本机核退休时候选里的本机地址直接剔掉
//   加载失败 / 正在切入口     → ignore（entry-switch.ts 自己负责回滚，两边同时导航会把窗口拽来拽去）
//   加载失败 / 自己的页面     → ignore（app://familiar 永不轮换）
//   启动 / 加载失败 / 开发覆盖（PAM_WEB_URL）→ 只认它，别的规则一条都不套：开发时它可能正好指着本机核端口、
//     也可能连不上，但那都是开发者明确要的地址 —— 不许被改成分流页、也不许被换成「本机核已退休」的出口。
import { FIRST_OPEN_URL, entryUrl, isFirstOpen, startUrl, type StartOptions } from './entry'
import { sameOrigin } from './navigation'
import { SOLO_URL } from './local-core'

export type RouteKind = 'dev' | 'first-open' | 'local' | 'remote'
export type RouteReason =
  | 'env' // 开发覆盖（PAM_WEB_URL）
  | 'first-open' // 包内分流页
  | 'local' // 这台电脑上的本机核
  | 'entry' // 用户选的入口（entry.json）
  | 'session' // 旧会话里记着的地址
  | 'bootstrap' // 出厂入口（只对加入过它的电脑生效）
  | 'local-retired' // 本机核退休了、入口还指着它，也没有可用会话 → 分流页
  | 'local-retired-repair' // 同上，但会话里有远端地址 → 直接去远端

export interface Route { kind: RouteKind; url: string; reason: RouteReason }

/** 启动时要的事实：入口 / 会话 / 出厂入口 / 开发覆盖 / 本机核在不在 */
export interface RouteFacts extends StartOptions { installed: boolean }

const isLocal = (url: string | null): boolean => !!url && sameOrigin(url, SOLO_URL)

/** 本机核退休了但入口还指着它：这条是唯一出口，两个事件共用（启动、加载失败） */
export function retiredRoute(facts: { sessionBase?: unknown }): Route {
  const remote = entryUrl(facts.sessionBase)
  return remote && !isLocal(remote)
    ? { kind: 'remote', url: remote, reason: 'local-retired-repair' }
    : { kind: 'first-open', url: FIRST_OPEN_URL, reason: 'local-retired' }
}

/** 这个地址是哪一项输入给的（只用来写日志，不参与判断） */
function reasonFor(facts: RouteFacts, base: string): RouteReason {
  if (entryUrl(facts.env) === base) return 'env'
  if (isFirstOpen(base)) return 'first-open'
  if (entryUrl(facts.entry) === base) return 'entry'
  if (entryUrl(facts.sessionBase) === base) return 'session'
  return 'bootstrap'
}

/** 启动时窗口第一个要加载的入口（main.ts createWindow）。地址顺序仍由 entry.ts 的 startUrl 决定（唯一真源），
 *  这里只加一条状态规则：本机核退休了就不再加载本机核的地址 */
export function resolveStart(facts: RouteFacts): Route {
  // 开发覆盖优先：PAM_WEB_URL 是启动这次窗口的人明确要的地址（entry.ts 的 startUrl 里它也是第一个候选），
  // 这里把它提成状态机的第一条规则，后面的「本机核退休」不再改它
  const dev = entryUrl(facts.env)
  if (dev) return { kind: 'dev', url: dev, reason: 'env' }
  const base = startUrl(facts)
  if (isFirstOpen(base)) return { kind: 'first-open', url: base, reason: 'first-open' }
  if (isLocal(base)) return facts.installed ? { kind: 'local', url: base, reason: 'local' } : retiredRoute(facts)
  const reason = reasonFor(facts, base)
  return { kind: 'remote', url: base, reason }
}

/** 每次真正 load 之前过一遍（main.ts load）：调用方明确要的地址原样保留（分流页带 #join= / #own 的 hash 也不动），
 *  只有「本机核已退休」这一条会改地址。
 *  app://familiar 下的每一页都是「自己人」：包内分流页、无团队档的说明页（features.GROUP_DISABLED_URL）都算 first-open ——
 *  不当远端入口、不轮换、不重试（那时窗口里是一页本地 HTML，没有远端可指望）。 */
export function resolveTarget(target: string, facts: { installed: boolean; sessionBase?: unknown }): Route {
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
  // 包内页（app://familiar/…：分流页、无团队说明页）永不轮换：它永远打得开，轮换只会把窗口拽去别处
  if (isFirstOpen(f.url)) return { action: 'ignore', why: 'own-page' }
  if (f.switching) return { action: 'ignore', why: 'switching' }
  // 开发覆盖（PAM_WEB_URL）：就地重试它自己，不转分流页、不换成本机核 —— 开发者要看的就是那个地址连不上的样子
  const dev = entryUrl(f.env)
  if (dev && sameOrigin(f.url, dev)) return { action: 'rotate', url: dev }
  if (isLocal(f.url) && !f.installed) {
    const r = retiredRoute(f)
    return { action: 'divert', url: r.url, reason: r.reason }
  }
  // 本机核退休了：候选里的本机地址剔掉，否则轮换一圈又回到同一个死地址（就是那次无限重试）
  const usable = f.candidates.filter((c) => f.installed || !isLocal(c))
  if (!usable.length) {
    const r = retiredRoute(f)
    return { action: 'divert', url: r.url, reason: r.reason }
  }
  const i = usable.findIndex((c) => sameOrigin(c, f.url))
  return { action: 'rotate', url: usable[(i + 1) % usable.length] }
}
