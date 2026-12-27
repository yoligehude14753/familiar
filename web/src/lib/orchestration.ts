// 「无限模式」单一开关：edition.unrestricted 与 orchestration.unlimited 是同一个持久开关（CONTRACT edition.* / orchestration.*）。
// 打开后主管可以在本机免费模型、已配对设备和外部 Agent 之间自动派发，并自动处理网页人机验证、在手机上替你打开系统授权；
// 绝不会悄悄消耗付费 API key，也不会改现有付费授权、设备授权或并发上限。界面在 pages/Permissions.tsx（UnrestrictedRow）。
import { t as tr } from './i18n'

export type OrchestrationState = {
  unlimited: boolean
  overridden?: boolean
}

type Translate = (key: string, ...args: (string | number)[]) => string

/** Core 给了明确的布尔值才让用户拨开关（旧 Core 没有这个方法时整行不显示）。 */
export function canToggleOrchestration(s: OrchestrationState | null | undefined): boolean {
  return !!s && typeof s.unlimited === 'boolean'
}

/** 给设置页的一行说明：把统一开关的跨设备 / 跨 Agent 编排、人机验证与系统授权，以及付费保护说清楚。 */
export function orchestrationSummary(s: OrchestrationState | null | undefined, t: Translate = tr): string {
  if (!s) return ''
  return s.unlimited
    ? t('已开启：允许在本机免费模型、已配对设备和外部 Agent 之间自主编排（跨设备 / 跨 Agent），并自动处理网页人机验证、在手机上替你打开系统授权；绝不会悄悄消耗付费 API key，付费授权和设备授权保持不变。')
    : t('已关闭：不会自动跨设备 / 跨 Agent 派发任务，人机验证和系统授权都由你自己处理；绝不会悄悄消耗付费 API key。')
}
