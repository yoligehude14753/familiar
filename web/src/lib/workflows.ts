// 工作流模块（docs/design/collab.md §4，契约 proto/CONTRACT.md「工作流（workflows）」）：开关、类型、状态文案、时长格式。
// 开关走模块框架：useModule('workflows')（lib/modules.ts）。
import { t } from './i18n'
import { spanText } from './span'
import type { Approval } from './types'

export interface WfRun {
  run_id: string; session_id: string; name: string; title: string; description: string; saved: boolean
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'; phase: string | null; agents_done: number; agents_total: number
  agents_estimate: number | null; args: Record<string, unknown>; result: unknown; summary: string; error: string | null; stop_reason?: StopReason | null
  resumed_from: string | null; approval_id: string | null; created_at: number; started_at: number | null; ended_at: number | null; duration_ms: number | null
}
export interface WfStep {
  step_id: string; seq: number; phase: string | null; label: string; status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
  cached: boolean; session_id: string | null; output: unknown; error: string | null; duration_ms: number | null
}
export interface WfSaved {
  name: string; title: string; description: string; phases: { title: string }[]; args: { name: string; required: boolean; default?: unknown }[]
  agents_estimate: number | null; error: string | null; last_run: { run_id: string; status: WfRun['status']; at: number } | null
}
export interface WfDetail { run: WfRun; phases: { title: string; steps: WfStep[] }[]; steps: WfStep[]; log: string; approvals?: Approval[] }

export const statusText = (s: string, approval = false): string =>
  s === 'queued' ? (approval ? t('等待确认') : t('等待中@@wf'))
    : s === 'running' ? t('运行中') : s === 'succeeded' ? t('已完成') : s === 'failed' ? t('失败') : t('已停止')

export const dur = (ms: number | null | undefined): string => spanText(ms, { round: 'round', pad: false })

/** 停止原因的稳定码（Core view().stop_reason，CONTRACT「工作流」）；error 里的中文只作详情，端上不再按它匹配 */
export type StopReason = 'user_stop' | 'user_cancel' | 'approval_timeout' | 'module_off' | 'core_restart' | 'error' | 'other'

/** 停止原因换成界面文案：按 stop_reason 码取；码不认识 / 旧 Core 没给就显示 Core 的原文（没有原文给通用句） */
export function stopReason(code: string | null | undefined, detail: string | null = null): string {
  switch (code) {
    case 'user_stop': return t('你停止了这次运行。')
    case 'user_cancel': return t('你取消了这次运行。')
    case 'approval_timeout': return t('确认超时，没有运行。')
    case 'module_off': return t('工作流功能已关闭。')
    case 'core_restart': return t('Familiar 重启时中断了。')
    default: return detail || t('这次运行已停止。')
  }
}

/** 参数框里一项：先按 JSON 解析（列表、数字），不行就当文字 */
export function parseArg(v: string): unknown {
  const s = v.trim()
  try { return JSON.parse(s) } catch { return v }
}
