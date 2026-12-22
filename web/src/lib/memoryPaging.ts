// 记忆页（memory.page）按需取的纯逻辑：首屏只取画像 + 第一节（连同最近的变化、撤回、未收录行，一个请求），其余节展开时再取，每节「更多」按 next_cursor 翻页。
// Core 一次最多回 MEM_PAGE_MAX 条，且 groups 只按这一页内的条目算：同一来源跨页出现时按 key 合成一组（mergeGroups），刷新时把已经翻到的条数按游标补齐（fillTo）。
// hook 在 lib/useMemoryPage.ts；单测 test/memoryPaging.test.ts
export const SEC_KEYS = ['recent', 'preference', 'fact', 'ongoing', 'boundary'] as const
export type SecKey = (typeof SEC_KEYS)[number]
export const MEM_PAGE = 50
export const MEM_PAGE_MAX = 500

/** 一节已经取到的部分：groups 是各页的组按 key 合成后的（同一来源跨页只留一组），items 新到旧按页接在一起 */
export type SecState<C, G> = { items: C[]; groups: G[]; total: number; next: string | null }
export type RawSection<C, G> = { key: SecKey; items: C[]; groups?: G[]; total?: number; next_cursor?: string | null }

/** Core memory.page 一组（同一材料来源的多条）：latest 是最新那条给人看的句子，claims 按新到旧。只有 key 是必有的 */
export type PageGroup = { key: string; from?: string; count?: number; latest?: string; at?: number | null; claims?: string[] }

/** 同一个 key 的两组合成一组：claims 并起来去重、条数按并起来的算，最新那句和出处取先看到的那份（上一页比这一页新）。
 *  跨页的组必须合成一组，否则同一来源会散成好几行、点开还互相重复 */
export function mergeGroups<G extends PageGroup>(a: G, b: G): G {
  const claims = [...new Set([...(a.claims ?? []), ...(b.claims ?? [])])]
  return { ...a, from: a.from || b.from, count: claims.length || Math.max(a.count ?? 0, b.count ?? 0), latest: a.latest || b.latest, at: a.at ?? b.at, claims } as G
}

const claimId = (x: unknown) => {
  const id = (x as { claim_id?: unknown } | null | undefined)?.claim_id
  return typeof id === 'string' ? id : ''
}
/** 这一页的条目接在后面：同一 claim_id 两页都回来（两次请求之间条目挪了位）只留先到的那一份 */
const dedupeTail = <C,>(have: C[], add: C[]): C[] => {
  const seen = new Set<string>()
  for (const x of have) { const id = claimId(x); if (id) seen.add(id) }
  return add.filter((x) => { const id = claimId(x); if (!id) return true; if (seen.has(id)) return false; seen.add(id); return true })
}
/** 各页的组按 key 并成一份：第一次出现的位置和顺序不变 */
const mergeList = <G extends PageGroup>(have: G[], add: G[]): G[] => {
  const out = [...have]
  const at = new Map(out.map((g, i) => [g.key, i] as const))
  for (const g of add) {
    const i = at.get(g.key)
    if (i === undefined) { at.set(g.key, out.length); out.push(g); continue }
    out[i] = mergeGroups(out[i], g)
  }
  return out
}

/** 首屏的请求：画像 + 第一节 + 变化 / 撤回 / 未收录行；limit 是第一节要取的条数（刷新时按已经翻到的条数取） */
export const firstParams = (limit: number = MEM_PAGE) => ({ sections: ['portrait', SEC_KEYS[0], 'changes', 'retracted', 'unclaimed'], limit: clampLimit(limit) })
/** 取一节：cursor 是上一页的 next_cursor；一次只翻一节 */
export const sectionParams = (key: SecKey, cursor?: string | null, limit: number = MEM_PAGE) => ({ sections: [key], limit: clampLimit(limit), ...(cursor ? { cursor } : {}) })
const clampLimit = (n: number) => Math.min(MEM_PAGE_MAX, Math.max(MEM_PAGE, n))

export const toState = <C, G>(s: RawSection<C, G>): SecState<C, G> => ({ items: s.items ?? [], groups: s.groups ?? [], total: s.total ?? (s.items ?? []).length, next: s.next_cursor ?? null })
/** 接下一页：条目按 claim_id 去重，组按 key 合成一组（跨页的同一来源不会散成两行） */
export const appendState = <C, G extends PageGroup>(have: SecState<C, G>, s: RawSection<C, G>): SecState<C, G> => ({
  items: [...have.items, ...dedupeTail(have.items, s.items ?? [])],
  groups: mergeList(have.groups, s.groups ?? []),
  total: s.total ?? have.total,
  next: s.next_cursor ?? null,
})

type Req = (method: string, params: Record<string, unknown>) => Promise<any>

/** 取一节的下一页（没有下一页就原样返回）；limit 不传就按一页 50 条，补齐时按还差多少取（上限仍是 MEM_PAGE_MAX） */
export async function nextPage<C, G extends PageGroup>(request: Req, key: SecKey, have: SecState<C, G>, limit?: number): Promise<SecState<C, G>> {
  if (!have.next) return have
  const r = await request('memory.page', sectionParams(key, have.next, limit))
  const s = (r.sections as RawSection<C, G>[] | undefined)?.find((x) => x.key === key)
  return s ? appendState(have, s) : have
}

/** 取一节的第一页 */
export async function firstOfSection<C, G extends PageGroup>(request: Req, key: SecKey, limit: number = MEM_PAGE): Promise<SecState<C, G> | null> {
  const r = await request('memory.page', sectionParams(key, null, limit))
  const s = (r.sections as RawSection<C, G>[] | undefined)?.find((x) => x.key === key)
  return s ? toState(s) : null
}

/** 把一节补到 want 条（刷新后把已经翻到、超出一次上限 500 条的部分按游标接着取回来，阅读位置不会因为剩下 500 条而跳回页首）。
 *  一次按还差多少取（不按一页 50 条慢慢爬）；Core 的 next_cursor 没往前走就停：游标停滞时再取也是同一页，不能在这里空转 */
export async function fillTo<C, G extends PageGroup>(request: Req, key: SecKey, have: SecState<C, G>, want: number): Promise<SecState<C, G>> {
  let s = have
  while (s.items.length < want && s.next) {
    const cursor = s.next
    s = await nextPage(request, key, s, want - s.items.length)
    if (s.next === cursor) break
  }
  return s
}

/** 首屏那几块（画像、总条数、每节总条数、撤回、最近的变化、未收录行） */
export type Blocks<P, R, H, U> = { portrait: P; count: number; totals: Record<SecKey, number>; retracted: R[]; changes: H[]; unclaimed: U | null }

/** 一次刷新的取数：画像 + 第一节（一个请求）+ 已经取过的其余节（各一个请求），每节按已经翻到的条数取，超出 500 条的由 fillTo 补齐。
 *  返回新的各节状态和首屏那几块；sections 里没有的节调用方保留原样（刷新期间 ensure 取到的、这次没重拉的都还在） */
export async function reloadState<C, G extends PageGroup, P, R, H, U>(request: Req, have: Partial<Record<SecKey, SecState<C, G>>>): Promise<{ sections: Partial<Record<SecKey, SecState<C, G>>>; blocks: Blocks<P, R, H, U> }> {
  const want = (k: SecKey) => have[k]?.items.length ?? 0
  const r = await request('memory.page', firstParams(want('recent')))
  const others = SEC_KEYS.filter((k) => k !== 'recent' && have[k])
  const rest = await Promise.all(others.map((k) => firstOfSection<C, G>(request, k, want(k))))
  const sections: Partial<Record<SecKey, SecState<C, G>>> = {}
  const first = (r.sections as RawSection<C, G>[] | undefined)?.find((x) => x.key === 'recent')
  if (first) sections.recent = await fillTo<C, G>(request, 'recent', toState(first), want('recent'))
  const filled = await Promise.all(others.map((k, i) => (rest[i] ? fillTo<C, G>(request, k, rest[i]!, want(k)) : null)))
  others.forEach((k, i) => { const s = filled[i]; if (s) sections[k] = s })
  return { sections, blocks: { portrait: r.portrait, count: r.count, totals: r.totals, retracted: r.retracted ?? [], changes: r.changes ?? [], unclaimed: r.unclaimed ?? null } }
}
