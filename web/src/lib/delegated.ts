// 「交办的事」（T-021，CONTRACT chat.delegated / runs.stop / chat.delegated.view）：输入框上方的列表，每样派出去的事一行
// （种类 · 标题 / 已做多久 · 状态），点开只读看过程，能单停。停止键只停这一轮，不连带这里的。
import { t } from './i18n'

export type DelegatedKind = 'subagent' | 'command' | 'workflow' | 'browser' | 'phone' | 'annual_report'
export interface DelegatedItem {
  kind: DelegatedKind | string; key: string; title: string; started_at?: number | null
  state: 'running' | 'queued' | 'stopping' | 'needs_user' | 'paused' | string
  view: { session_id?: string; proc_id?: string; run_id?: string; task_id?: string; message_id?: string; job_id?: string }
  /** W2-T1：这件在途的事当前能不能补充指示（和 task_steer.targets 一致） */
  steerable?: boolean
  /** 当前做到哪了（子任务 / 浏览器 / 手机任务给的一句话） */
  progress?: string
  /** 在等用户回答的问题（手机 / 浏览器任务）；没有为 null */
  asking?: { ask_id: string; question: string; options: string[] } | null
  /** 这件在跑在哪台设备上（本机为空） */
  device_id?: string | null
}

const KIND: Record<string, string> = {
  subagent: t('子任务'), command: t('后台命令'), workflow: t('工作流'), browser: t('浏览器任务'), phone: t('手机任务'), annual_report: t('年度总结'),
}

/** 第一行：「子任务 · 查一下天气」 */
export const itemName = (x: Pick<DelegatedItem, 'kind' | 'title'>) => [KIND[x.kind] ?? x.kind, x.title].filter(Boolean).join(' · ')

/** 状态：排着的不写第几个（用户 11-12 定：「排着，前面的做完就开始」） */
export function stateText(state: string): string {
  if (state === 'queued') return t('排着，前面的做完就开始')
  if (state === 'stopping') return t('正在停止')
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

/** 有「可补充」能力才给能力徽标：只有 Core 明确给 steerable === true 才算，不按 kind 猜。 */
export const canSupplement = (x: Pick<DelegatedItem, 'steerable'>) => x.steerable === true

/** 点「补充」时填进输入框的引子：带任务名和 kind:key，主模型按在途任务清单认得是哪一件（不发明新 RPC）。 */
export function supplementDraft(x: Pick<DelegatedItem, 'kind' | 'key' | 'title'>): string {
  return t('给「{0}」（{1}:{2}）补充：', itemName(x), x.kind, x.key)
}

/** 进展一句话（空串不画） */
export const progressLine = (x: Pick<DelegatedItem, 'progress'>) =>
  typeof x.progress === 'string' ? x.progress.trim() : ''

/** 在等你回答的问题和选项（空 / null 不画） */
export function askingLine(a: DelegatedItem['asking']): string {
  if (!a || typeof a.question !== 'string' || !a.question.trim()) return ''
  const opts = Array.isArray(a.options) ? a.options.filter((v): v is string => typeof v === 'string' && !!v.trim()) : []
  return opts.length
    ? t('在等你回答：{0}（{1}）', a.question.trim(), opts.join(' / '))
    : t('在等你回答：{0}', a.question.trim())
}
