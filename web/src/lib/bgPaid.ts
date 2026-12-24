// 后台也用付费 key（T-066，CONTRACT models.bg_paid.get / set、background.status.budget.bg_paid）：设置 › 模型 里的开关和每日上限、
// 「后台在做什么」里同一个上限、只有付费 key 时第一次配好问一次。金额是 Core 按公开价估的「约」，认不出价时只写 token 数。
import { t as tr } from './i18n'
import { tokens } from './goalLoop'

export interface Money { amount: number; currency: string }
export interface BgPaid {
  on: boolean; asked: boolean; cap: number; cap_default: number; today: number
  cost?: Money | null; cap_cost?: Money | null
  /** off：开关没开（或还没问过）；cap：今天到了上限，停到明天 */
  held?: 'off' | 'cap' | null
}

/** 「约 ¥1.20」/「about $0.40」；没有金额返回空串 */
export function money(m?: Money | null): string {
  if (!m || typeof m.amount !== 'number' || !m.currency) return ''
  const sym = m.currency === 'CNY' ? '¥' : m.currency === 'USD' ? '$' : `${m.currency} `
  const n = m.amount >= 100 ? m.amount.toFixed(0) : m.amount.toFixed(2)
  return tr('约 {0}', `${sym}${n}`)
}

/** 「今天已用 12.3 万 token（约 ¥0.25）」；认不出价只写 token */
export function todayLine(v: BgPaid): string {
  const m = money(v.cost)
  return m ? tr('今天已用 {0}（{1}）', tokens(v.today), m) : tr('今天已用 {0}', tokens(v.today))
}

/** 每日上限选项上的文字：「200 万 token（约 ¥5.00）（默认）」；0 = 不限 */
export function capLabel(n: number, v: BgPaid): string {
  const m = n && n === v.cap ? money(v.cap_cost) : ''
  return `${n ? tokens(n) : tr('不限@@cap')}${m ? `${tr('（')}${m}${tr('）')}` : ''}${n === v.cap_default ? tr('（默认）') : ''}`
}

/** 到了上限时的一句（「后台在做什么」和设置里都用）；没到返回空串 */
export function heldLine(v?: BgPaid | null): string {
  return v?.on && v.held === 'cap' ? tr('今天后台花到你定的上限了，我明天接着做。') : ''
}

export const ASK_TEXT = () => tr('后台也用这把 key 吗？定时任务、记忆整理这类后台的事会按你的 key 计费，每天有上限。')
