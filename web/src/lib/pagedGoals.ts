// 目标列表分页取的 hook（纯逻辑在 goalPages.ts）：首屏第一页先画，其余页在后台接着取到取完。
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useCore, useQuery } from './core'
import { loadRest, pageParams, type GoalsPage, type Req } from './goalPages'

/** 像 useQuery，但数据是「第一页 + 后台补齐的后面几页」合起来的完整列表；groups 取第一页的 */
export function usePagedGoals<G, Gr = unknown>(filter: Record<string, unknown>, refetchOn: string[] = []) {
  const q = useQuery<GoalsPage<G, Gr>>('goals.list', pageParams(filter), refetchOn)
  const [more, setMore] = useState<{ base: GoalsPage<G, Gr> | null; rows: G[] }>({ base: null, rows: [] })
  const fkey = JSON.stringify(filter)
  const core = useCoreRequest()
  useEffect(() => {
    const first = q.data
    if (!first) return
    let alive = true
    setMore({ base: first, rows: [] })
    if (first.next_cursor) loadRest<G>(core, JSON.parse(fkey), first, (rows) => { if (alive) setMore((m) => (m.base === first ? { base: first, rows: [...m.rows, ...rows] } : m)) }, () => alive).catch(() => {})
    return () => { alive = false }
  }, [q.data, fkey, core])
  const data = useMemo(() => (q.data ? { ...q.data, goals: more.base === q.data ? [...q.data.goals, ...more.rows] : q.data.goals } : null), [q.data, more])
  const dataRef = useRef(data); dataRef.current = data
  const setData = useCallback((v: GoalsPage<G, Gr> | null | ((d: GoalsPage<G, Gr> | null) => GoalsPage<G, Gr> | null)) => {
    const next = typeof v === 'function' ? v(dataRef.current) : v
    q.setData(next && { ...next, next_cursor: null }) // 本地改过的列表当成取完了，不再接着取
  }, [q.setData]) // eslint-disable-line react-hooks/exhaustive-deps
  return { data, error: q.error, loading: q.loading, refetch: q.refetch, setData }
}

function useCoreRequest(): Req {
  const c = useCore()
  return useMemo<Req>(() => (m, p) => c.request(m, p), [c])
}
