// 目标页按项目分组（CONTRACT goals.list 的 under / groups，docs/design/work-graph.md）：归得出项目的目标按整条链分成几段，
// 归不出的原样留着（不放进「其它」一类的组）。纯函数，不连 Core。
export type GroupRef = { node_id: string; name: string }
/** goals.list 的 groups：现有的全部项目；path 是从最上面到它自己的名字，mine = 名字是用户定的 */
export type GoalGroup = { node_id: string; name: string; what?: string; path: string[]; mine?: boolean }
export type ProjectSection<G> = { key: string; chain: GroupRef[]; goals: G[] }

export const chainText = (chain: { name: string }[] | string[]) => chain.map((n) => (typeof n === 'string' ? n : n.name)).join(' › ')

/** 按整条链分段：同一条链的目标在一段里（段内保持传进来的顺序），同一件大事下面的几段挨着；没有 under 的留在 rest 里、顺序不变 */
export function splitByProject<G extends { under?: GroupRef[] | null }>(goals: G[]): { sections: ProjectSection<G>[]; rest: G[] } {
  const by = new Map<string, ProjectSection<G>>()
  const rest: G[] = []
  for (const g of goals) {
    const chain = (g.under ?? []).filter((n) => n && n.node_id && n.name)
    if (!chain.length) { rest.push(g); continue }
    const key = chain.map((n) => n.node_id).join('/')
    const s = by.get(key) ?? { key, chain, goals: [] }
    s.goals.push(g); by.set(key, s)
  }
  const names = (s: ProjectSection<G>) => s.chain.map((n) => n.name)
  const sections = [...by.values()].sort((a, b) => {
    const x = names(a), y = names(b)
    for (let i = 0; i < Math.min(x.length, y.length); i++) { const c = x[i].localeCompare(y[i]); if (c) return c }
    return x.length - y.length || a.key.localeCompare(b.key)
  })
  return { sections, rest }
}

/** 链上第 i 层在目标页是哪一组：从最上面到它的 node_id 连起来（同 ProjectSection.key 的写法）；链里挂着的目标（没有 node_id）不算 */
export const groupKey = (chain: { node_id?: string }[], i: number) => chain.slice(0, i + 1).map((n) => n.node_id).filter(Boolean).join('/')

/** 目标页上对应这个 key 的那一组：正好是它，或者它下面的第一组（这一层自己没有直接挂着的目标时）；没有返回 undefined */
export const sectionFor = <S extends { key: string }>(sections: S[], key: string | null | undefined): S | undefined =>
  key ? sections.find((s) => s.key === key) ?? sections.find((s) => s.key.startsWith(key + '/')) : undefined

/** 「放到哪个项目」对话框里选中的那一项 → goals.group.move 的参数；新项目没填名字返回 null（不发请求） */
export function moveParams(goalId: string, pick: string, newName: string): { goal_id: string; node_id?: string; name?: string } | null {
  if (pick === NEW_GROUP) { const name = newName.trim(); return name ? { goal_id: goalId, name } : null }
  return pick ? { goal_id: goalId, node_id: pick } : { goal_id: goalId }
}
export const NEW_GROUP = '+new'
