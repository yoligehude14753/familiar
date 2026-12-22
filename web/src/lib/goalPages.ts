// 目标列表分页取（goals.list）：首屏取第一页（view=lite、limit=50）先画，其余页在后台按 next_cursor 接着取到取完。
// 目标页按项目分组、有父子关系、能拖动排序，只有前 50 个时分组和父子是不完整的，所以取完后才和以前一样完整。单测 test/goalPages.test.ts
export const GOAL_PAGE = { view: 'lite', limit: 50 } as const

export type GoalsPage<G, Gr = unknown> = { goals: G[]; groups?: Gr[]; next_cursor?: string | null; total?: number }
export type Req = <T>(method: string, params: Record<string, unknown>) => Promise<T>

/** 列表请求的参数：筛选条件 + 轻量视图 + 每页条数 */
export const pageParams = (filter: Record<string, unknown> = {}, cursor?: string | null) => ({ ...filter, ...GOAL_PAGE, ...(cursor ? { cursor } : {}) })

/** 接着第一页往后取，每取到一页就 onPage 一次；live() 变 false（参数换了、组件卸载）就停；返回是否取完 */
export async function loadRest<G>(request: Req, filter: Record<string, unknown>, first: GoalsPage<G, unknown>, onPage: (rows: G[]) => void, live: () => boolean): Promise<boolean> {
  let cursor = first.next_cursor ?? null
  while (cursor && live()) {
    const r = await request<GoalsPage<G>>('goals.list', pageParams(filter, cursor))
    if (!live()) return false
    onPage(r.goals ?? [])
    cursor = r.next_cursor ?? null
  }
  return !cursor
}

