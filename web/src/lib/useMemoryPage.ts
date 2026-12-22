// 记忆页的数据：像 useQuery('memory.page')，但只取用得到的部分——首屏一个请求（画像 + 第一节 + 变化 / 撤回 / 未收录行），
// 其余节 ensure(key) 时再取，more(key) 翻下一页；memory.updated 来了只重拉已经取过的节。
// 刷新只认最后一次（单调 refreshGen），回来晚了的旧响应不覆盖新状态；已经翻到的条数由 reloadState 按游标补齐，节不会因为刷新变短。纯逻辑在 memoryPaging.ts
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useConn, useCore, useEvents } from './core'
import { SEC_KEYS, firstOfSection, nextPage, reloadState, type Blocks, type PageGroup, type SecKey, type SecState } from './memoryPaging'

export function useMemoryPage<C extends { claim_id: string }, G extends PageGroup, P, R, H, U>(refetchOn: string[]) {
  const c = useCore()
  const conn = useConn()
  const online = conn.state === 'connected' || conn.state === 'local'
  const [blocks, setBlocks] = useState<Blocks<P, R, H, U> | null>(null)
  const [secs, setSecs] = useState<Partial<Record<SecKey, SecState<C, G>>>>({})
  const [error, setError] = useState(false)
  const [loading, setLoading] = useState(true)
  const ref = useRef(secs); ref.current = secs
  const flight = useRef(new Map<string, Promise<void>>())
  /** 刷新的序号，只增不减：只认最后一次发出的刷新，回来晚了的旧响应丢掉（两次刷新交错时页面不会先空一下再填回来） */
  const refreshGen = useRef(0)
  const req = useCallback((m: string, p: Record<string, unknown>) => c.request<any>(m, p), [c])
  const put = (key: SecKey, s: SecState<C, G>) => { ref.current = { ...ref.current, [key]: s }; setSecs(ref.current) }

  const refresh = useCallback(async () => {
    const gen = ++refreshGen.current
    setLoading(true)
    try {
      const { sections, blocks } = await reloadState<C, G, P, R, H, U>(req, ref.current)
      if (gen !== refreshGen.current) return   // 期间又刷新过一次：这份旧结果不覆盖新的
      const next = { ...ref.current, ...sections }  // 刷新期间 ensure 取到的节留着，不跟着一起清掉
      ref.current = next; setSecs(next)
      setBlocks(blocks)
      setError(false)
    } catch { if (gen === refreshGen.current) setError(true) } finally { if (gen === refreshGen.current) setLoading(false) }
  }, [req])
  useEffect(() => { if (online) void refresh() }, [online, refresh])
  useEvents(refetchOn.length ? refetchOn : ['_none'], () => { void refresh() })

  /** 这一节还没取过就取第一页 */
  const ensure = useCallback((key: SecKey): Promise<void> => {
    if (ref.current[key]) return Promise.resolve()
    const hit = flight.current.get(key)
    if (hit) return hit
    const p = firstOfSection<C, G>(req, key).then((s) => { if (s && !ref.current[key]) put(key, s) }).catch(() => {}).finally(() => { flight.current.delete(key) })
    flight.current.set(key, p)
    return p
  }, [req])
  /** 这一节再取下一页 */
  const more = useCallback((key: SecKey): Promise<void> => {
    const have = ref.current[key]
    if (!have?.next) return Promise.resolve()
    const k = 'more:' + key
    const hit = flight.current.get(k)
    if (hit) return hit
    const p = nextPage<C, G>(req, key, have).then((s) => put(key, s)).catch(() => {}).finally(() => { flight.current.delete(k) })
    flight.current.set(k, p)
    return p
  }, [req])
  const ensureAll = useCallback(() => Promise.all(SEC_KEYS.map(ensure)).then(() => undefined), [ensure])
  /** 全部节翻到底（搜索时要在所有条目里找） */
  const ensureEverything = useCallback(async () => {
    await ensureAll()
    for (const k of SEC_KEYS) while (ref.current[k]?.next) { const n = ref.current[k]!.next; await more(k); if (ref.current[k]?.next === n) break }
  }, [ensureAll, more])
  /** 要定位的条目还没取到：先取各节第一页，还没有就一节节翻页，找到为止 */
  const ensureClaims = useCallback(async (ids: string[]) => {
    const have = () => { const s = new Set<string>(); for (const k of SEC_KEYS) ref.current[k]?.items.forEach((x) => s.add(x.claim_id)); return ids.every((i) => s.has(i)) }
    if (have()) return
    await ensureAll()
    for (const k of SEC_KEYS) while (!have() && ref.current[k]?.next) { const n = ref.current[k]!.next; await more(k); if (ref.current[k]?.next === n) break }
  }, [ensureAll, more])

  const data = useMemo(() => !blocks ? null : {
    ...blocks,
    sections: SEC_KEYS.filter((k) => secs[k]).map((k) => ({ key: k, items: secs[k]!.items, groups: secs[k]!.groups, total: secs[k]!.total, next: secs[k]!.next })),
  }, [blocks, secs])
  return { data, error, loading, refetch: refresh, ensure, more, ensureAll, ensureEverything, ensureClaims }
}
