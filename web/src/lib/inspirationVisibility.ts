// 灵感「显示哪些」子页的分组（pages/InspirationVisibility.tsx）：按 market_category 分组，组按第一次出现的顺序，组内保持 Core 给的顺序；筛选按名字、说明、分类。测试：web/test/mainBar.test.ts
export type VisEntry = { id: string; name: string; summary: string; market_category: string; hidden?: boolean; adoption: unknown }
export type VisGroup = { category: string; entries: VisEntry[] }

export function visibilityGroups(entries: VisEntry[], filter: string, other: string): VisGroup[] {
  const f = filter.trim().toLowerCase()
  const m = new Map<string, VisEntry[]>()
  for (const e of entries) {
    if (f && !(e.name + e.summary + e.market_category).toLowerCase().includes(f)) continue
    const cat = e.market_category || other
    m.set(cat, [...(m.get(cat) ?? []), e])
  }
  return [...m].map(([category, list]) => ({ category, entries: list }))
}
