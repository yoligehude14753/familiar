// useQuery 的请求调度（纯函数，不引 React）：同 key 并发请求只发一次、刚成功过的请求在新鲜窗口内不重发、事件到达时让相关 key 立刻过期。
// 为什么要有：切页即卸载重挂，每个页面挂上就发一遍 RPC；core.status 同一时刻 4 个组件各发一次、identity.get 每张审批卡 2 个（页面切换与加载审计 G9-01 / G9-03）。
// 规则：
//   · 进页（挂载）取数：key 在 FRESH_MS 内成功过 → 不发请求，直接用缓存；有同 key 请求在途 → 复用它。
//   · 事件 / 手动刷新（force）：只复用在这个 key 最近一次过期「之后」才发出的在途请求（同一事件让多个组件同时重拉，只发一次）；
//     过期之前发出的请求拿到的是变更前的数据，不复用（r2 S28-F1）。先后用一个递增序号比，不用时间窗口，同一毫秒里也分得清。
//   · 事件到达时，登记过这个事件的 key 立刻过期（别的页面没挂着时错过的事件，下次进页就会重拉）；重新连上（_connected）全部过期。
export const FRESH_MS = 15_000

export interface QueryFlight {
  /** 这个 key 刚成功过、还在新鲜窗口内（挂载取数可以直接用缓存） */
  fresh(key: string, ms?: number): boolean
  /** 发请求（或复用在途的）；fetcher 只在真的要发时调用 */
  fetch<T>(key: string, fetcher: () => Promise<T>, force?: boolean): Promise<T>
  /** 同 fetch，但返回带代次令牌的结果：调用方写缓存/更新订阅前必须用 isCurrent 复核。 */
  fetchResult<T>(key: string, fetcher: () => Promise<T>, force?: boolean): Promise<{ data: T; token: number }>
  /** 该令牌是否仍是这个 key 最新、且未被失效的最新请求。 */
  isCurrent(key: string, token: number): boolean
  /** 没经过 fetch 也拿到了最新数据（预取、手动写缓存）：记一次成功时间 */
  touch(key: string): void
  /** 登记：这个 key 依赖这些事件，事件到了就过期 */
  watch(key: string, events: string[]): void
  /** 明确忘掉一个 key（删除缓存 / 资格切换）：新鲜窗口与旧在途请求都不得复用 */
  forget(key: string): void
  invalidate(event: string): void
  invalidateAll(): void
  /** 测试用：在途请求数 */
  pending(): number
}

export function createQueryFlight(now: () => number = Date.now): QueryFlight {
  const inflight = new Map<string, { p: Promise<{ data: unknown; token: number }>; seq: number }>()
  const okAt = new Map<string, number>()
  const byEvent = new Map<string, Set<string>>()
  const latest = new Map<string, number>()
  let seq = 0 // 每发一个请求、每过期一次都加一：比先后用
  const staleAt = new Map<string, number>() // key 最近一次过期时的序号
  let allStaleAt = 0 // 最近一次全部过期（重连）时的序号
  const staleSince = (key: string) => Math.max(staleAt.get(key) ?? 0, allStaleAt)
  const isCurrent = (key: string, token: number) => latest.get(key) === token && token > staleSince(key)
  const api: QueryFlight = {
    fresh: (key, ms = FRESH_MS) => { const t = okAt.get(key); return t !== undefined && now() - t < ms },
    fetchResult<T>(key: string, fetcher: () => Promise<T>, force = false): Promise<{ data: T; token: number }> {
      const cur = inflight.get(key)
      // 在途请求一旦被失效 / forget（cur.seq <= staleSince），不管 force 与否都不能再复用：
      // 否则调用方会拿到失效请求的结果，随后被 acceptQueryResult 丢弃，状态就卡死在「没数据、没在取」。
      if (cur && cur.seq > staleSince(key)) return cur.p as Promise<{ data: T; token: number }>
      const mine = ++seq
      latest.set(key, mine)
      const p: Promise<{ data: T; token: number }> = fetcher().then((d) => {
        if (mine > staleSince(key)) okAt.set(key, now())
        return { data: d, token: mine }
      }).catch((e) => {
        // 让调用方在失败时也能判断这是哪个代次，旧请求失败不能把新页面的状态改成 error。
        try { if (e && (typeof e === 'object' || typeof e === 'function')) (e as { __queryToken?: number }).__queryToken = mine } catch { /* frozen error: leave untouched */ }
        throw e
      }).finally(() => { if (inflight.get(key)?.p === p) inflight.delete(key) })
      inflight.set(key, { p: p as Promise<{ data: unknown; token: number }>, seq: mine })
      return p
    },
    fetch<T>(key: string, fetcher: () => Promise<T>, force = false): Promise<T> {
      return api.fetchResult<T>(key, fetcher, force).then((r) => r.data)
    },
    isCurrent,
    touch: (key) => { okAt.set(key, now()) },
    watch(key, events) { for (const e of events) { let s = byEvent.get(e); if (!s) byEvent.set(e, (s = new Set())); s.add(key) } },
    forget(key) { okAt.delete(key); latest.delete(key); staleAt.set(key, ++seq) },
    invalidate(event) { const keys = byEvent.get(event); if (!keys?.size) return; const at = ++seq; for (const k of keys) { okAt.delete(k); latest.delete(k); staleAt.set(k, at) } },
    invalidateAll() { okAt.clear(); latest.clear(); allStaleAt = ++seq },
    pending: () => inflight.size,
  }
  return api
}

/** 回前台：藏了超过这么久（浏览器会限流后台页的定时器和连接）才让缓存过期并重拉；短切走不重拉（G9-09） */
export const RESUME_MS = 60_000
/** 回前台判定：hide() 记下藏起来的时刻，show() 返回这次是不是藏得够久、该刷新 */
export function createResumeGate(now: () => number = Date.now, ms: number = RESUME_MS) {
  let hiddenAt: number | null = null
  return {
    hide() { if (hiddenAt === null) hiddenAt = now() },
    show(): boolean { const at = hiddenAt; hiddenAt = null; return at !== null && now() - at >= ms },
  }
}

/** 全局一份（useQuery、预取共用） */
export const flight = createQueryFlight()
