// 目标详情「自动推进」节（design §6.16）：proactive.plan.get 的计划形状与每一步的状态字。多步的事 Core 自己转成目标接着做，端上只显示进度。
import { t as tr } from './i18n'

export type PlanStatus = 'running' | 'done' | 'stopped'
export type StepStatus = 'pending' | 'running' | 'done' | 'skipped' | 'failed' | 'stopped'
export type PlanSummary = { plan_id: string; goal_id: string; status: PlanStatus; done: number; total: number }
/** 目标详情用的完整计划（proactive.plan.get） */
export type Plan = PlanSummary & {
  session_id?: string | null; next_title?: string | null; created_at?: number; updated_at?: number
  steps: { title: string; status: StepStatus; work_id?: string | null; sub_goal_id?: string | null; artifact_id?: string | null }[]
}

/** 目标详情「自动推进」每一步的状态字 */
export const stepNote = (s: StepStatus) =>
  s === 'done' ? tr('已完成') : s === 'running' ? tr('正在做') : s === 'failed' ? tr('没做成') : s === 'skipped' ? tr('没做') : s === 'stopped' ? tr('已停止') : tr('待做')
