// 「交办的事」（T-021，CONTRACT chat.delegated / runs.stop / chat.delegated.view）：输入框上方的列表，每样派出去的事一行
// （种类 · 标题 / 已做多久 · 状态），点开只读看过程，能单停。停止键只停这一轮，不连带这里的。
import { t } from './i18n'

export type DelegatedKind = 'subagent' | 'command' | 'workflow' | 'browser' | 'phone' | 'annual_report'
export interface DelegatedItem {
  kind: DelegatedKind | string; key: string; title: string; started_at?: number | null
  state: 'running' | 'queued' | 'needs_user' | 'paused' | string
  view: { session_id?: string; proc_id?: string; run_id?: string; task_id?: string; message_id?: string; job_id?: string }
}

const KIND: Record<string, string> = {
  subagent: t('子任务'), command: t('后台命令'), workflow: t('工作流'), browser: t('浏览器任务'), phone: t('手机任务'), annual_report: t('年度总结'),
}

/** 第一行：「子任务 · 查一下天气」 */
export const itemName = (x: Pick<DelegatedItem, 'kind' | 'title'>) => [KIND[x.kind] ?? x.kind, x.title].filter(Boolean).join(' · ')

/** 状态：排着的不写第几个（用户 11-12 定：「排着，前面的做完就开始」） */
export function stateText(state: string): string {
  if (state === 'queued') return t('排着，前面的做完就开始')
  if (state === 'needs_user') return t('等你处理')
  if (state === 'paused') return t('已暂停')
  return t('在做')
}

/** 已做多久：不到 1 分钟「刚开始」，不到 1 小时「已做 N 分钟」，再长「已做 H 小时 M 分」 */
export function elapsed(started?: number | null, now = Date.now()): string {
  if (!started) return ''
  const m = Math.floor(Math.max(0, now - started) / 60_000)
  if (m < 1) return t('刚开始')
  if (m < 60) return t('已做 {0} 分钟', m)
  return t('已做 {0} 小时 {1} 分', Math.floor(m / 60), m % 60)
}

/** 第二行：「已做 2 分钟 · 在做」；排着的只写状态 */
export const itemLine = (x: Pick<DelegatedItem, 'state' | 'started_at'>, now = Date.now()) =>
  [x.state === 'queued' ? '' : elapsed(x.started_at, now), stateText(x.state)].filter(Boolean).join(' · ')

/** 点开怎么看：子任务、后台命令和年报后台任务在弹层里只读看（chat.delegated.view），其余开各自的页 / 卡 */
export const opensInline = (kind: string) => kind === 'subagent' || kind === 'command' || kind === 'annual_report'

/** 组头：「2 件事在后台做」 */
export const headLine = (n: number) => (n === 1 ? t('1 件事在后台做') : t('{0} 件事在后台做', n))
