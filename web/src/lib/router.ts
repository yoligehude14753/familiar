// UI 架构根治 R2：唯一导航原语（spec §3；契约 docs/ui-remediation/CONTRACT.md §3）。
// 干什么：hash 与 RouteLocation 的互转、本会话历史深度（__familiarIdx）追踪、统一返回 back(fallback)、页面离开守卫、popstate/hashchange 去重通知。
// 为什么不直接改 location.hash（core.tsx:143-150 的 go / replaceRoute）：直接赋值带不上自定义 history.state，算不出「本会话内还有几层」，
// 页面返回就只能写死父页（F-04：主栏进设置子页返回错页 / F-05：功能详情返回丢失 / F-06：高级区折叠），UI 返回和浏览器返回还会互相把栈打乱（F-09）。
// 用法：页面返回 router.back(defaultBack(route))；跳转 router.push / router.replace；有未保存修改的页面 registerLeaveGuard；
// 浮层按路由关闭订阅 onRouteChange（lib/useLayer.ts，不要直接 import router 里的内部状态）。
// 约定：本文件不 import 任何项目内模块（避免环），也不在模块顶层碰 window —— node 里能直接 import，单测用假 history/location。
/**
 * 页面标识（spec 里的 PageId）：chat / settings / admin / workflow_run / …。
 * 仓库里没有集中式 PageId 联合类型（页面表在 App.tsx 的 PAGE_MODULE 与 lib/tabOrder.ts 的 ALL_NAV），
 * 这里先按 string 收，第二批接 go / useRoute 时不需要改调用方；将来补生成式联合类型也只收紧这一个别名。
 */
export type PageId = string

/** 一个路由位置：一级页 + 查询参数（undefined 的值不写进 hash） */
export interface RouteLocation {
  page: PageId
  q?: Record<string, string | undefined>
}

/** 写进 history.state 的字段：会话 id 隔离不同标签页 / 外部来源，idx 是本会话内的历史深度 */
interface FamiliarHistoryState {
  __familiarSessionId: string
  __familiarIdx: number
  [key: string]: unknown
}

/** 返回 false 时停在当前页，用户确认后调用 retry 重试原来的导航。 */
type LeaveGuard = (retry: () => void) => boolean

export interface RouterAPI {
  /** 正向跳转：压入新历史记录，__familiarIdx + 1；地址与当前完全一样时什么都不做（不留死记录） */
  push(page: PageId, q?: Record<string, string | undefined>): void
  /** 原地替换：不增加历史深度，用于重定向、展开态同步、兜底返回 */
  replace(page: PageId, q?: Record<string, string | undefined>): void
  /** 统一返回：任一 LeaveGuard 返回 false 就中止；本会话还有来源历史走 history.back()，否则 replace(fallback) */
  back(fallback: RouteLocation): void
  /** 注册当前页离开守卫（如 Memory 编辑器有脏数据时弹「放弃修改？」）；返回退订函数 */
  registerLeaveGuard(guard: LeaveGuard): () => void
  /** 查询能不能安全回到应用内上一页（同 session 且 idx > 0），false 时不能 history.back()，否则会跳出站点 */
  canGoBack(): boolean
  /** 当前路由。路由不变时返回同一个对象（useSyncExternalStore 的 getSnapshot 要求引用稳定），别就地改它 */
  getLocation(): RouteLocation
  /** 订阅路由变化（React 侧用）；返回退订函数 */
  subscribe(fn: () => void): () => void
  /** 拆掉 popstate / hashchange 监听并清空订阅（单例用不到；单测里避免假事件目标越攒越多） */
  destroy(): void
}

export interface RouterHistory {
  readonly state: unknown
  pushState(state: unknown, title: string, url?: string | null): void
  replaceState(state: unknown, title: string, url?: string | null): void
  back(): void
  go(delta: number): void
}

export interface RouterLocation {
  readonly hash: string
  readonly href?: string
}

export interface RouterStorage {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
}

/** 注入的宿主能力：node 测试传假对象；浏览器单例传 window.history / window.location / window.sessionStorage */
export interface RouterDeps {
  history: RouterHistory
  location: RouterLocation
  sessionStorage: RouterStorage
  /** popstate / hashchange 的事件来源；缺省用 window，node 里没有就 null（不装监听，照样能 push/replace） */
  events?: EventTarget | null
}

/** sessionStorage 里存当前标签页 sessionId 的键；每个标签页各一份（sessionStorage 本来就不跨标签） */
export const ROUTER_SESSION_KEY = 'pam.router.session'

/** 路由变化监听器：prevKey / nextKey 都是 routeKey（canonical，可直接比较相等去重） */
export type RouteListener = (prevKey: string, nextKey: string) => void

/** 页名规整：去掉 '#/' 前缀、空页当 chat（和 core.tsx 的 parse 同一套宽容度） */
const normPage = (p: string): string => (p || '').replace(/^#/, '').replace(/^\/+/, '').trim() || 'chat'

/** q -> URLSearchParams：丢掉 undefined / null（'#/settings'，不写成 '#/settings?p='） */
function queryOf(q?: Record<string, string | undefined>): URLSearchParams {
  const usp = new URLSearchParams()
  for (const [k, v] of Object.entries(q ?? {})) if (v != null) usp.append(k, String(v))
  return usp
}

/** RouteLocation -> 浏览器地址（'#/settings?p=advanced'）：q 值按 URLSearchParams 编码（中文 / 空格安全往返） */
export function buildHash(loc: RouteLocation): string {
  const qs = queryOf(loc.q).toString()
  return '#/' + normPage(loc.page) + (qs ? '?' + qs : '')
}

/** 浏览器地址 -> RouteLocation：'#/chat'、'chat'、'#/' 都认；q 恒为对象（没有参数是 {}），重复 key 以后一个为准 */
export function parseHash(hash: string): RouteLocation {
  // 加入链接由 takeHashJoinLink 消费。它擦除地址时不会再次触发导航，路由应直接指向加入后的聊天页。
  if (/[#&]join=[A-Za-z0-9_-]/.test(hash)) return { page: 'chat', q: {} }
  const raw = (hash || '').replace(/^#/, '')
  const i = raw.indexOf('?')
  const q: Record<string, string | undefined> = {}
  if (i >= 0) new URLSearchParams(raw.slice(i + 1)).forEach((v, k) => { q[k] = v })
  return { page: normPage(i < 0 ? raw : raw.slice(0, i)), q }
}

/** 路由身份键（'settings?p=advanced'）：参数按 key 排序后重新编码，同一位置的键唯一，用来给通知去重 */
export function routeKey(loc: RouteLocation): string {
  const keys = Object.keys(loc.q ?? {}).filter((k) => loc.q?.[k] != null).sort()
  const usp = new URLSearchParams()
  for (const k of keys) usp.append(k, String(loc.q![k]))
  const qs = usp.toString()
  return normPage(loc.page) + (qs ? '?' + qs : '')
}

/**
 * 静态兜底父页（只在没有来源历史时用：书签 / 新标签直达 / 外部链接跳进来）。
 * settings?p=developer → settings?p=about；import-memory / legal → settings?p=data-controls；其它设置子页 → settings；
 * admin?p=feature|experiments → admin?p=advanced；admin?p=advanced → settings；workflow_run → workflows；其余一级页 → chat。
 */
export function defaultBack(loc: RouteLocation): RouteLocation {
  const page = normPage(loc.page)
  const p = loc.q?.p
  if (page === 'settings') {
    if (!p) return { page: 'chat' } // 设置根页是一级页
    if (p === 'devices' && loc.q?.d) return { page: 'settings', q: { p: 'devices' } }
    if (p === 'model' && loc.q?.s) return { page: 'settings', q: { p: 'model' } }
    if (p === 'developer') return { page: 'settings', q: { p: 'about' } }
    if (p === 'import-memory' || p === 'legal') return { page: 'settings', q: { p: 'data-controls' } }
    return { page: 'settings' } // 其余设置子页（含未知 ?p=：NotFound 页的返回键）
  }
  if (page === 'admin') {
    if (p === 'feature' || p === 'experiments') return { page: 'admin', q: { p: 'advanced' } }
    if (p === 'advanced') return { page: 'settings' }
    return { page: 'chat' } // 管理页本身是一级页
  }
  if (page === 'devices' && loc.q?.d) return { page: 'devices' }
  if (page === 'workflow_run') return { page: 'workflows' } // 运行详情挂在工作流页下
  if (page === 'goals' && (loc.q?.v || loc.q?.grp || loc.q?.g)) return { page: 'goals' }
  if (page === 'diaries' && loc.q?.d) return { page: 'diaries' }
  return { page: 'chat' }
}

const routeListeners = new Set<RouteListener>()

/** 订阅路由变化（prevKey, nextKey）：浮层按路由关闭用它，别在业务组件里另装 hashchange。返回退订函数 */
export function onRouteChange(fn: RouteListener): () => void {
  routeListeners.add(fn)
  return () => { routeListeners.delete(fn) }
}

function emitRouteChange(prevKey: string, nextKey: string): void {
  // 复制一份再遍历：监听器里退订 / 新订阅不影响这一轮
  for (const fn of [...routeListeners]) {
    try { fn(prevKey, nextKey) } catch { /* 一个监听器炸了不能挡住别人，更不能挡住导航 */ }
  }
}

/** 本标签页的 sessionId：sessionStorage 里有就复用（刷新后仍在同一会话，返回键还能回来源页），没有就生成并存下 */
function readSession(store: RouterStorage): string {
  try {
    const had = store.getItem(ROUTER_SESSION_KEY)
    if (had) return had
    const id = newSessionId()
    store.setItem(ROUTER_SESSION_KEY, id)
    return id
  } catch {
    return newSessionId() // 隐私模式 / 沙箱 iframe 里读写会抛：这一次用临时 id，只是刷新后算新会话
  }
}

function newSessionId(): string {
  const c = (globalThis as { crypto?: { randomUUID?: () => string } }).crypto
  if (c?.randomUUID) return c.randomUUID()
  return 's-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10)
}

const stateOf = (history: RouterHistory): Partial<FamiliarHistoryState> => {
  const s = history.state as Partial<FamiliarHistoryState> | null | undefined
  return s && typeof s === 'object' ? s : {}
}

/**
 * 造一个可注入的导航器：所有浏览器能力都从 deps 进来（history / location / sessionStorage / 事件目标），
 * 本函数在 node 里也能跑；同一份实现给浏览器单例和单测共用，避免测试与线上两套语义。
 */
export function createRouter(deps: RouterDeps): RouterAPI {
  const { history, location } = deps
  const sessionId = readSession(deps.sessionStorage)
  const subs = new Set<() => void>()
  const guards = new Set<LeaveGuard>()
  const canLeave = (retry: () => void) => {
    for (const guard of [...guards]) {
      try { if (!guard(retry)) return false } catch { /* 单个守卫异常不能锁死导航 */ }
    }
    return true
  }
  const events: EventTarget | null = deps.events ?? (typeof window === 'undefined' ? null : window)

  // 刷新 / 回到本页时，state 已经是本会话的深度就沿用（浏览器返回键仍能一层层退回去）；否则当作新入口 idx 0
  const initState = stateOf(history)
  const initIdx = initState.__familiarSessionId === sessionId && typeof initState.__familiarIdx === 'number' ? initState.__familiarIdx : 0
  history.replaceState({ ...initState, __familiarSessionId: sessionId, __familiarIdx: initIdx } satisfies FamiliarHistoryState, '', location.hash || undefined)

  let cur: RouteLocation = parseHash(location.hash)
  let curKey = routeKey(cur)
  let curIdx = initIdx
  let revertingPop = false

  /** 本会话内的历史深度：不同 session（外部网页 / 别的标签页写进来的 state）一律算 0 */
  const depth = (): number => {
    const s = stateOf(history)
    return s.__familiarSessionId === sessionId && typeof s.__familiarIdx === 'number' && s.__familiarIdx > 0 ? s.__familiarIdx : 0
  }

  const notify = (prevKey: string, nextKey: string): void => {
    // 先让 React 侧（useSyncExternalStore）换页，再通知浮层按路由关闭：关层时读到的是已经切好的新路由
    for (const fn of [...subs]) {
      try { fn() } catch { /* 一个订阅者炸了不能挡住别人 */ }
    }
    emitRouteChange(prevKey, nextKey)
  }

  /** 从地址栏读一次：key 没变就不通知（popstate 和 hashchange 会为同一次返回各来一发） */
  const sync = (hash: string): void => {
    const next = parseHash(hash)
    const nextKey = routeKey(next)
    if (nextKey === curKey) return
    const prevKey = curKey
    cur = next
    curKey = nextKey
    notify(prevKey, nextKey)
  }

  /** 写历史：push 加一层，replace 原地换；state 带上本会话 id 与新的深度 */
  const write = (mode: 'push' | 'replace', page: PageId, q: Record<string, string | undefined> | undefined, idx: number): void => {
    const hash = buildHash({ page, q })
    const key = routeKey({ page, q })
    if (key === curKey) return // 同一位置不重复压栈：否则返回键要白按一次（F-09 的同类问题）
    if (!canLeave(() => write(mode, page, q, idx))) return
    const next: FamiliarHistoryState = { ...stateOf(history), __familiarSessionId: sessionId, __familiarIdx: idx }
    const oldURL = location.href
    if (mode === 'push') history.pushState(next, '', hash)
    else history.replaceState(next, '', hash)
    curIdx = idx
    sync(hash) // pushState / replaceState 自己不派发 popstate，这里补通知
    // pushState 不会触发 hashchange。仍使用此事件的预览页需要完整的前后地址。
    if (events) events.dispatchEvent(typeof HashChangeEvent === 'function'
      ? new HashChangeEvent('hashchange', { oldURL, newURL: location.href }) : new Event('hashchange'))
  }

  // 浏览器会先移动历史指针再通知页面。拦截时退回原记录，确认后重走相同的步数。
  const onNav = (): void => {
    // 地址栏直接改 hash 会新增一条没有 state 的记录。首次到达就补上深度，
    // 否则从编辑页后退到它时会把「后退」误判成「前进」，再多退一页。
    if (history.state == null) {
      history.replaceState({ __familiarSessionId: sessionId, __familiarIdx: curIdx + 1 } satisfies FamiliarHistoryState, '')
    }
    if (routeKey(parseHash(location.hash)) === curKey) {
      curIdx = depth()
      revertingPop = false
      return
    }
    if (revertingPop) return // 同一次导航紧接着发出的 hashchange
    const delta = depth() - curIdx
    if (guards.size && delta && !canLeave(() => history.go(delta))) {
      revertingPop = true
      history.go(-delta)
      return
    }
    curIdx = depth()
    sync(location.hash)
  }
  if (events) {
    events.addEventListener('popstate', onNav)
    events.addEventListener('hashchange', onNav)
  }

  const canGoBack = (): boolean => depth() > 0

  return {
    push(page, q) {
      write('push', page, q, depth() + 1)
    },
    replace(page, q) {
      write('replace', page, q, depth()) // 保持深度：重定向不能多出一层历史
    },
    back(fallback) {
      if (canGoBack()) {
        if (canLeave(() => history.back())) history.back()
        return
      }
      write('replace', fallback.page, fallback.q, depth()) // 直达深链：兜底到静态父页，不留空栈
    },
    registerLeaveGuard(guard) {
      guards.add(guard)
      return () => { guards.delete(guard) }
    },
    canGoBack,
    getLocation() {
      return cur
    },
    subscribe(fn) {
      subs.add(fn)
      return () => { subs.delete(fn) }
    },
    destroy() {
      if (events) {
        events.removeEventListener('popstate', onNav)
        events.removeEventListener('hashchange', onNav)
      }
      subs.clear()
      guards.clear()
    },
  }
}

/** 没有 window 时（node 单测 / SSR）的宿主：内存历史栈，行为和浏览器一致，只是不写地址栏 */
function memoryDeps(): RouterDeps {
  let entries: { state: unknown; url: string }[] = [{ state: null, url: '#/chat' }]
  let at = 0
  const target = new EventTarget()
  const store = new Map<string, string>()
  const go = () => {
    target.dispatchEvent(new Event('popstate'))
    target.dispatchEvent(new Event('hashchange'))
  }
  return {
    history: {
      get state() { return entries[at].state },
      pushState(state, _title, url) {
        entries = entries.slice(0, at + 1)
        entries.push({ state, url: url ?? entries[at].url })
        at = entries.length - 1
      },
      replaceState(state, _title, url) {
        entries[at] = { state, url: url ?? entries[at].url }
      },
      back() {
        if (at > 0) { at -= 1; go() }
      },
      go(delta: number) {
        const next = Math.min(entries.length - 1, Math.max(0, at + delta))
        if (next !== at) { at = next; go() }
      },
    },
    location: { get hash() { return entries[at].url } },
    sessionStorage: {
      getItem: (k) => store.get(k) ?? null,
      setItem: (k, v) => { store.set(k, v) },
    },
    events: target,
  }
}

/** 浏览器宿主：隐私模式 / 沙箱 iframe 里读 sessionStorage 会抛，读不到就退化成内存实现 */
function browserDeps(): RouterDeps | null {
  if (typeof window === 'undefined') return null
  const w = window
  if (!w.history || typeof w.history.pushState !== 'function') return null
  if (!w.location || typeof w.location.hash !== 'string') return null
  let store: RouterStorage
  try {
    w.sessionStorage.getItem(ROUTER_SESSION_KEY) // 探一下：能读才用它
    store = w.sessionStorage
  } catch {
    const mem = new Map<string, string>()
    store = { getItem: (k) => mem.get(k) ?? null, setItem: (k, v) => { mem.set(k, v) } }
  }
  return { history: w.history, location: w.location, sessionStorage: store, events: w }
}

let singleton: RouterAPI | null = null
/** 懒建：第一次用的时候才碰 window（单测 / SSR 里 import 本模块不会因为缺浏览器 API 报错） */
const nav = (): RouterAPI => (singleton ??= createRouter(browserDeps() ?? memoryDeps()))

/** 全应用唯一的导航器（浏览器 history 栈 + 本标签页 session）。业务侧只用这个，不要自己 createRouter */
export const router: RouterAPI = {
  push: (page, q) => nav().push(page, q),
  replace: (page, q) => nav().replace(page, q),
  back: (fallback) => nav().back(fallback),
  registerLeaveGuard: (guard) => nav().registerLeaveGuard(guard),
  canGoBack: () => nav().canGoBack(),
  getLocation: () => nav().getLocation(),
  subscribe: (fn) => nav().subscribe(fn),
  destroy: () => nav().destroy(),
}
