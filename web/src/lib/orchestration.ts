// 「无限模式」单一开关：edition.unrestricted 与 orchestration.unlimited 是同一个持久开关（CONTRACT edition.* / orchestration.*）。
// 设置页只说明这项能力做什么，不在开关旁重复状态。界面在 pages/Permissions.tsx（UnrestrictedRow）。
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

/** 给设置页的一行能力说明；开关本身已经表达开启状态。 */
export function orchestrationSummary(s: OrchestrationState | null | undefined, t: Translate = tr): string {
  if (!s) return ''
  return t('Familiar 可以把任务交给本机模型、已配对设备和外部助手，并处理网页验证和手机系统授权。')
}
