// React 侧：CoreClient 上下文、事件订阅、请求 hook、hash 路由
import { SITE_URL } from './endpoints'
import { userError } from './errors'
import { createContext, useCallback, useContext, useEffect, useRef, useState, useSyncExternalStore, type Dispatch, type SetStateAction } from 'react'
import { setAssistantName, type CoreClient, type ConnInfo } from './client'
import type { EventFrame, Session } from './types'
import { cacheKey, queryCache } from './jobs'
import { createResumeGate, flight } from './queryFlight'
import { bootGet, bootSet } from './bootCache'
import { router, type RouteLocation } from './router'
import { FIRST_SCREEN_EVENTS } from './firstScreen'

const BOOT_SESSIONS_KEY = cacheKey('sessions.list', '{}')
const FIRST_SCREEN_KEY = cacheKey('home.first_screen', '{}')
const FIRST_SCREEN_CLEAR_EVENTS = new Set([...FIRST_SCREEN_EVENTS, '_connected'])

/** 清掉首屏推荐缓存与 15s 新鲜窗口：发消息 / 入队 / 清空 / 资格消费事件后，重新进入空主聊必须重拉。 */
export function invalidateFirstScreenCache(): void {
  queryCache.delete(FIRST_SCREEN_KEY)
  flight.forget(FIRST_SCREEN_KEY)
}

/** 只刷新 models.list 的订阅者：用于恢复操作等待期间的兜底轮询，不触发 models.discover / 局域网扫描。 */
const MODELS_LIST_REFRESH_EVENT = 'pam:models-list'
export function refreshModelsList(): void {
  const key = cacheKey('models.list', '{}')
  flight.forget(key)
  if (typeof window !== 'undefined') window.dispatchEvent(new Event(MODELS_LIST_REFRESH_EVENT))
}

/** 只有仍是该 key 最新且未失效的请求才能提交结果 / 写缓存；旧代次的成功、失败回包一律丢弃。 */
export function acceptQueryResult<T>(key: string, result: { data: T; token: number }): boolean {
  if (!flight.isCurrent(key, result.token)) return false
  queryCache.set(key, result.data)
  return true
}

/** 空操作（没有 Core 上下文时 useQuery 的 refetch / setData）：稳定引用，不每次新建函数。
 *  setData 的类型照 React 的来（既接受值也接受 updater），消费方一行都不用改。 */
const NOOP = () => {}
const NOOP_SET = ((_: unknown) => {}) as Dispatch<SetStateAction<unknown>>

export const CoreCtx = createContext<CoreClient | null>(null)
export const useCore = () => useContext(CoreCtx)!
/** 连上之前那几页（聊天前的确认页等）在 CoreCtx 外面：没有 client 时是 null。
 *  「没有 Core 上下文」是**合法状态**，不是异常：访客页（#/shared/<tok>）、无核页面、首帧都在 Provider 外面。
 *  这类调用点一律走 useCoreMaybe() + 下面的空态（NO_CORE_CONN / useQuery 的空返回），不去解引用 null——
 *  修前 useConn() 里 useState(c.info) 就是在这条路上炸的（P0：四个页面全被 error boundary 兜住）。回归闸见
 *  web/test/noCoreContext.test.ts。 */
export const useCoreMaybe = () => useContext(CoreCtx)

/** 没有 Core 上下文时的连接状态：中性值（不假装连上、也不说「连不上」） */
export const NO_CORE_CONN: ConnInfo = { state: 'idle' }

/** 连接状态；没有 Core 上下文时给中性值，绝不读 null.info / null.onState */
export function useConn(): ConnInfo {
  const c = useCoreMaybe()
  // 初值就有两种：有 client 用它的 info，没有就是中性值（不要在 useState 里解引用 null）
  const [info, set] = useState<ConnInfo>(() => (c ? c.info : NO_CORE_CONN))
  useEffect(() => {
    if (!c) return
    return c.onState((i) => set({ ...i }))
  }, [c])
  // c 还在、但状态还是那个中性占位（首帧 / 刚切到有 client）：这一帧直接用 client 的 info，不靠 effect 多跑一轮。
  // 直接返回 c.info 这个引用（和修前的初值一致）：不每帧新建对象，依赖它的 effect 不会被拖着重跑。
  if (!c) return NO_CORE_CONN
  return info === NO_CORE_CONN ? c.info : info
}

/** 订阅事件；names 为 '*' 时收全部。没有 Core 上下文时不订阅（本来也没有东西会来） */
export function useEvents(names: string[] | '*', fn: (e: EventFrame) => void) {
  const c = useCoreMaybe()
  const ref = useRef(fn)
  ref.current = fn
  const key = names === '*' ? '*' : names.join(',')
  useEffect(() => {
    if (!c) return
    return c.on((e) => { if (key === '*' || key.split(',').includes(e.event)) ref.current(e) })
  }, [c, key])
}

/** useQuery 的状态：loading = 还没有数据在取；refreshing = 有数据、后台刷新中（别再把页面换成骨架屏）；error = 取失败；ready = 有数据且空闲 */
export type QueryStatus = 'loading' | 'refreshing' | 'ready' | 'error'
export const queryStatus = (data: unknown, fetching: boolean, error: string | null): QueryStatus =>
  data == null ? (fetching ? 'loading' : 'error') : fetching ? 'refreshing' : 'ready'

const invalidating = new WeakSet<CoreClient>()
/** 每个连接挂一次：事件让登记过它的 key 过期，重新连上全部过期（断线期间可能错过事件） */
// 回前台：藏得久了（>RESUME_MS）让缓存过期，并通知挂着的 useQuery 重拉一次；短切不动（同 key 并发已合并，不会放大请求）
const resumeGate = createResumeGate()
if (typeof document !== 'undefined') {
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') resumeGate.hide()
    else if (resumeGate.show()) { flight.invalidateAll(); window.dispatchEvent(new Event(RESUME_EVENT)) }
  })
}
const RESUME_EVENT = 'pam:resume'
function watchInvalidation(c: CoreClient | null) {
  // 渲染时就会调到这里：服务端渲染和组件测试给的 core 只有部分字段、不能订阅事件，没有 on 就不登记
  if (typeof c?.on !== 'function' || invalidating.has(c)) return
  invalidating.add(c)
  c.on((e) => {
    if (FIRST_SCREEN_CLEAR_EVENTS.has(e.event)) invalidateFirstScreenCache()
    if (e.event === '_connected') flight.invalidateAll(); else flight.invalidate(e.event)
  })
}

/** 拉一次数据；连上 / 指定事件到达时自动重拉。enabled=false（如模块关着）时不发请求。
 *  进页取数在新鲜窗口（FRESH_MS）内不重发、同 key 并发只发一次（lib/queryFlight.ts）；参数变了，旧参数的响应不会盖掉新参数的结果
 *  没有 Core 上下文（访客页 / 无核页面）时给空态：不请求、不假装加载完、更不解引用 null（返回见函数末尾）。 */
export function useQuery<T>(method: string, params: Record<string, unknown> = {}, refetchOn: string[] = [], enabled = true) {
  const c = useCoreMaybe()
  // 在渲染时就登记（只登记一次）：要排在本组件 useEvents 的监听之前，事件到了先让 key 过期、再重拉，重拉才不会复用变更前发出的请求
  watchInvalidation(c)
  const conn = useConn()
  const pkey = JSON.stringify(params)
  const key = cacheKey(method, pkey)
  const boot = key === BOOT_SESSIONS_KEY
  // 先用缓存（预取 / 上次打开时的数据；会话列表冷启动时用本机存的，lib/bootCache）立即显示，再后台刷新（stale-while-revalidate）
  const [data, setData] = useState<T | null>(() => {
    const hit = queryCache.get(key) as T | undefined
    if (hit !== undefined) return hit
    const s = boot ? bootGet(c?.session?.owner_id, 'sessions') : null
    return s ? ({ sessions: s } as T) : null
  })
  const [error, setError] = useState<string | null>(null)
  const [fetching, setFetching] = useState(true)
  const cur = useRef(key)
  cur.current = key
  const runSeq = useRef(0)
  const runRef = useRef<(force?: boolean) => Promise<void>>(() => Promise.resolve())
  const events = refetchOn.join(',')
  const run = useCallback((force = true) => {
    if (!c) return Promise.resolve()   // 没有 Core：没有东西可请求（空态由末尾的返回给出）
    const mine = ++runSeq.current
    watchInvalidation(c)
    flight.watch(key, events ? events.split(',') : [])
    if (!force && flight.fresh(key) && queryCache.has(key)) { setData(queryCache.get(key) as T); setError(null); setFetching(false); return Promise.resolve() }
    setFetching(true)
    return flight.fetchResult<T>(key, () => c.request<T>(method, JSON.parse(pkey)), true)
      .then((r) => {
        if (mine !== runSeq.current) return // 已有更新的请求：由它提交状态
        if (!acceptQueryResult(key, r)) {
          // 这次回包在途中被失效（事件 / 重连 / forget）取代，本组件也没有更新的请求在接：立刻拉一次新的，
          // 绝不把「无数据 + 无错误 + 不在取」留成永久加载态。
          if (cur.current === key) void runRef.current(true)
          return
        }
        const d = r.data
        if (boot) bootSet(c.session?.owner_id, 'sessions', (d as { sessions?: Session[] })?.sessions ?? [])
        if (cur.current !== key) return // 参数已经换了：当前 key 的旧响应只进自己的缓存，不覆盖现在的结果
        setData(d); setError(null)
      })
      .catch((e) => {
        if (mine !== runSeq.current) return
        const token = e && typeof e === 'object' ? (e as { __queryToken?: number }).__queryToken : undefined
        if (cur.current === key && (token === undefined || flight.isCurrent(key, token))) setError(userError(e))
      }) // 只给用户文案（lib/errors.ts），原文在 CoreError.raw
      .finally(() => { if (mine === runSeq.current && cur.current === key) setFetching(false) })
  }, [c, method, pkey, key, boot, events])
  runRef.current = run
  const online = conn.state === 'connected' || conn.state === 'local'
  // 刚从掉线恢复：断线期间可能错过事件，不看新鲜窗口，一定重拉；进页挂载（一直在线）才用新鲜窗口
  const wasOnline = useRef(online)
  useEffect(() => {
    if (!online || !enabled) { wasOnline.current = online; return }
    const recovered = !wasOnline.current
    wasOnline.current = true
    void run(recovered ? true : false)
  }, [online, enabled, run])
  useEvents(refetchOn.length && enabled ? refetchOn : ['_none'], () => { void run(true) })
  useEffect(() => {
    if (!enabled) return
    const f = () => { if (online) void run(true) }
    window.addEventListener(RESUME_EVENT, f)
    return () => window.removeEventListener(RESUME_EVENT, f)
  }, [enabled, online, run])
  useEffect(() => {
    if (!enabled || method !== 'models.list') return
    const f = () => { if (online) void run(true) }
    window.addEventListener(MODELS_LIST_REFRESH_EVENT, f)
    return () => window.removeEventListener(MODELS_LIST_REFRESH_EVENT, f)
  }, [enabled, method, online, run])
  // 没有 Core 上下文：明确的空态 —— 没有数据、没有错误、不转圈（没有请求会来），也不会自己变成就绪。
  // 消费方拿到的形状和其它状态完全一样（data / error / loading / status / refetch / setData），不用改一行。
  if (!c) return { data: null, error: null, loading: false, status: 'loading' as QueryStatus,
    refetch: NOOP, setData: NOOP_SET as Dispatch<SetStateAction<T | null>> }
  const status = queryStatus(data, fetching, error)
  const refetch = useCallback(() => run(true), [run])
  return { data, error, loading: fetching, status, refetch, setData }
}

/** 助理身份（Core identity.get，IDENTITY.md 解析结果）；用户给助理改名后 identity.updated 触发重拉。未取到时名字用 mili */
export interface Identity { name: string; emoji: string | null; creature?: string | null; description?: string | null; vibe?: string | null; tagline?: string | null; avatar?: string | null }
export function useIdentity(): Identity & { label: string } {
  const { data } = useQuery<Identity>('identity.get', {}, ['identity.updated'])
  // 名字的唯一来源是 Core 的 identity.get（IDENTITY.md）。本机缓存只是离线兜底（A:shell SH-05），永不覆盖 Core。
  const core = (data?.name || '').trim()
  const cached = readIdentityCache(data ? core : undefined)
  if (core) writeIdentityCache({ name: core, emoji: data?.emoji ?? null })
  const id: Identity = data ? { ...data, name: core || 'mili' } : { name: cached?.name || 'mili', emoji: cached?.emoji ?? null }
  if (core) setAssistantName(core)
  return { ...id, label: identityLabel(id) }
}

/** 本机缓存身份（A:shell SH-05）：离线 / 冷启动时顶栏胶囊也有名字。只在 Core 明确给了非空名字时写，
 *  并记下「谁写的」两个归属标记：site（写它的那个构建配置的站点，endpoints.SITE_URL）与 core（写它的那个 Core，pam.lastcore）。
 *  两个都对得上才算本机这次安装的缓存——换档 / 换部署（site 变）、重装后连到另一个或重建过的 Core（core 变）、
 *  上一代安装写下的（两个字段都没有）一律不显示，第一次读到就删掉。逻辑单测：web/test/identityCache.test.ts */
export const IDENTITY_CACHE_KEY = 'pam.identity'
export interface CachedIdentity { name: string; emoji: string | null }
interface IdentityCacheRecord { confirmed?: boolean; name?: string; emoji?: string | null; site?: string; core?: string }

/** 这个页面上次连上的 Core（client.ts 在 hello_ok 里写 pam.lastcore）；没连过 = '' */
function lastCoreId(): string {
  try { return localStorage.getItem('pam.lastcore') || '' } catch { return '' }
}

/** 写缓存：Core 没给名字就不写（空名字不占离线兜底的位置，也不留旧名字） */
export function writeIdentityCache(id: { name?: string | null; emoji?: string | null }): void {
  const name = (id.name || '').trim()
  if (!name) return
  try {
    const rec: IdentityCacheRecord = { ...(name === 'Familiar' && { confirmed: true }), name, emoji: id.emoji ?? null, site: SITE_URL, core: lastCoreId() }
    localStorage.setItem(IDENTITY_CACHE_KEY, JSON.stringify(rec))
  } catch { /* 存不上就算了 */ }
}

/** 读缓存。coreName 是 Core 现在报的名字，三种情况分开处理：
 *  - undefined：还没有 Core 的答复（离线 / 冷启动）——缓存可以当离线兜底，但必须是同一站点、同一 Core 写的；
 *  - ''：Core 答复了却没有名字——不拿缓存顶（没核实过的东西不进顶栏）；
 *  - 有名字：缓存里的名字必须和 Core 一致，不一致说明是改名 / 换核之前写的，删掉、一切以 Core 为准。
 *  站点或 Core 对不上的（上一代安装、别的档、别的部署）直接删掉，返回 null。 */
export function readIdentityCache(coreName?: string): CachedIdentity | null {
  const drop = () => { try { localStorage.removeItem(IDENTITY_CACHE_KEY) } catch { /* 无痕模式 */ } return null }
  let v: IdentityCacheRecord | null = null
  try { v = JSON.parse(localStorage.getItem(IDENTITY_CACHE_KEY) || 'null') as IdentityCacheRecord | null } catch { return null }
  if (!v || typeof v !== 'object') return drop()
  const name = typeof v.name === 'string' ? v.name.trim() : ''
  const core = lastCoreId()
  const own = v.site === SITE_URL && !!core && v.core === core
  if (!own || !name || (name === 'Familiar' && !v.confirmed)) return drop()                                  // 别的安装 / 别的构建写的，或没名字：丢掉
  if (coreName === '') return null                                  // Core 说了但没有名字：不拿缓存顶，也不删
  if (coreName !== undefined && name !== coreName) return drop()    // Core 改名 / 换核：删掉，以 Core 为准
  return { name, emoji: typeof v.emoji === 'string' ? v.emoji : null }
}
/** 名字和签名 emoji 一起显示（P-EMO-1，自定待确认）：日记署名、通知标题。顶栏名字胶囊照 Muse 只显示名字（id.name） */
export const identityLabel = (id: { name: string; emoji?: string | null }) => (id.emoji ? `${id.emoji} ${id.name}` : id.name)

// ---- hash 路由：#/chat?s=…（R2：解析、订阅、写地址都交给 lib/router.ts，本文件不再自己拼 location.hash / 装 hashchange）
export type Route = { page: string; q: URLSearchParams }

/** RouteLocation -> Route 的缓存：router.getLocation() 在路由不变时返回同一个对象，靠它保证 getSnapshot 引用稳定（否则 React 会反复重渲染到死循环） */
const routeCache = new WeakMap<RouteLocation, Route>()

/** RouteLocation.q（普通对象）适配成 URLSearchParams：Route.q 的类型保持不变，13 处 .q.get(...) 调用点不用改 */
function toRoute(loc: RouteLocation): Route {
  const hit = routeCache.get(loc)
  if (hit) return hit
  const q = new URLSearchParams()
  for (const [k, v] of Object.entries(loc.q ?? {})) if (v != null) q.append(k, String(v))
  const route: Route = { page: loc.page, q }
  routeCache.set(loc, route)
  return route
}

/** 当前路由。订阅 lib/router（popstate / hashchange / push / replace / back 都会通知到这里），不再自己监听 hashchange。
 *  第三个参数是服务端渲染快照：不订阅、直接按当前 location 解析（页面里用到 useRoute 的组件做组件测试 / SSR 时必须有）。 */
export const useRoute = (): Route =>
  useSyncExternalStore(router.subscribe, () => toRoute(router.getLocation()), () => toRoute(router.getLocation()))

/** 同 go，但替换当前历史记录（新旁聊发出后草稿页换成真会话，返回键不回到草稿页，sidechat S-02） */
export function replaceRoute(page: string, q: Record<string, string | undefined> = {}) {
  router.replace(page, q)
}

/** 正向跳转：压一条历史（带 __familiarIdx），浏览器返回 / UI 返回才能逐层退回来源页（F-04 / F-05 / F-09） */
export function go(page: string, q: Record<string, string | undefined> = {}) {
  router.push(page, q)
}
