// 目标详情「设为子目标」的候选上级：Core 算好（goals.parent_candidates：不含自己、子孙、现在的上级），端上打开选择器时才取。单测 test/parentCandidates.test.ts
export type ParentCandidate = { goal_id: string; title: string; status?: string; parent_id?: string | null }

export async function loadParentCandidates(request: (method: string, params: Record<string, unknown>) => Promise<unknown>, goalId: string): Promise<ParentCandidate[]> {
  const r = (await request('goals.parent_candidates', { goal_id: goalId })) as { goals?: ParentCandidate[] }
  return r.goals ?? []
}
