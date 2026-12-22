// 目标页的页面层级：一级页 / 二级分栏页 / 目标详情，全部由路由参数决定；返回只作用于最上面那一层。
// 主动发现只有一个入口参数：#/goals?v=discovery（DISCOVERY_ROUTE）。
export const GOAL_VIEWS = ['tracking', 'goals', 'discovery', 'projects', 'handoff', 'system'] as const
export type GoalView = (typeof GOAL_VIEWS)[number]

export type GoalsPage = { kind: 'home' } | { kind: 'section'; view: GoalView } | { kind: 'detail'; goalId: string }

export const DISCOVERY_ROUTE: Record<string, string> = { v: 'discovery' }

const parseView = (raw: string | null): GoalView | null => ((GOAL_VIEWS as readonly string[]).includes(raw ?? '') ? (raw as GoalView) : null)

export function goalsPageOf(query: URLSearchParams): GoalsPage {
  const goalId = query.get('g')
  if (goalId) return { kind: 'detail', goalId }
  // 从聊天里的项目标签点过来（?grp=）直接进「项目」二级页
  const view = parseView(query.get('v')) ?? (query.get('grp') ? 'projects' : null)
  return view ? { kind: 'section', view } : { kind: 'home' }
}

/** 在这一页按返回去哪：二级页回一级页；一级页交还给浏览器 / 外层（null）。目标详情的返回由详情页自己处理（GoalDetail）。 */
export function goalsBackRoute(page: GoalsPage): Record<string, string> | null {
  return page.kind === 'section' ? {} : null
}
