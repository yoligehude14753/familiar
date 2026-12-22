// 任务理解（docs/design/intent.md、CONTRACT「任务理解」）：输入框上方那条「正在按这个理解做…」的数据和改动计算。
// 不依赖 React，web/test/brief.test.ts 覆盖。
export type Assumption = { item: string; default: string }
export type Brief = {
  kind: 'dev' | 'research' | 'create' | 'ops' | 'other'
  goal: string
  deliverables: string[]
  acceptance: string[]
  constraints: string[]
  assumptions: Assumption[]
  question?: string | null
  revision: number
  updated_at: number
  by: 'familiar' | 'user'
}

export type BriefEdit = { goal: string; defaults: string[]; note: string }

export const editOf = (b: Brief): BriefEdit => ({ goal: b.goal, defaults: b.assumptions.map((a) => a.default), note: '' })

/** 改过的才带上（brief.revise 只合并带来的字段）；什么都没改返回 null，「重新来」按钮不可点 */
export function revisePatch(b: Brief, e: BriefEdit): Record<string, unknown> | null {
  const p: Record<string, unknown> = {}
  const goal = e.goal.trim()
  if (goal && goal !== b.goal) p.goal = goal
  const asm = b.assumptions.map((a, i) => ({ item: a.item, default: (e.defaults[i] ?? a.default).trim() || a.default }))
  if (asm.some((a, i) => a.default !== b.assumptions[i].default)) p.assumptions = asm
  const note = e.note.trim()
  if (note) p.note = note
  return Object.keys(p).length ? p : null
}
