// 「忘掉 X」预览卡和记忆页「不再记的话题」的说法（T-097，原型 R2 72-forget / 72-memory，C01–C15、C28–C33）。
// 卡的 data / state 见 proto/CONTRACT.md「遗忘预览卡」；组件在 components/ForgetCard.tsx、pages/Memory.tsx。单测 test/forgetCard.test.ts
import { t } from './i18n'

export type ForgetItem = { text: string; sensitive?: boolean; at?: number }
export type ForgetCategory = { key: 'memory' | 'chat' | 'material'; count: number; items: ForgetItem[] }
export type ForgetData = {
  plan_id: string; topic: string; status: 'pending' | 'not_found' | 'too_broad'
  categories: ForgetCategory[]; followups?: boolean; block?: boolean; expires_at?: number
}
export type ForgetState = { status?: 'forgetting' | 'forgotten' | 'residue' | 'cancelled' | 'expired' | 'failed'; node_id?: string; cold_until?: number | null }
/** 卡现在是哪一屏：pending 待确认（过了 expires_at 也按 expired 画，点了 Core 会回 expired） */
export type ForgetPhase = 'pending' | 'not_found' | 'too_broad' | 'forgetting' | 'forgotten' | 'residue' | 'cancelled' | 'expired' | 'failed'

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
/** 11月3日 / Nov 3；不是今年的带年份 */
export function mdDay(ms: number, now = Date.now()): string {
  const d = new Date(ms)
  return d.getFullYear() === new Date(now).getFullYear()
    ? t('{0}月{1}日@@md', d.getMonth() + 1, d.getDate(), MONTHS[d.getMonth()])
    : t('{0}年{1}月{2}日@@ymd', d.getFullYear(), d.getMonth() + 1, d.getDate(), MONTHS[d.getMonth()])
}

export function phase(d: ForgetData, st: ForgetState | null | undefined, now = Date.now()): ForgetPhase {
  if (d.status !== 'pending') return d.status
  if (st?.status) return st.status
  return d.expires_at && now > d.expires_at ? 'expired' : 'pending'
}

/** 一类的名字和条数：记忆条目 3 条 / 聊天原话 5 条 / 读到的材料 12 份 */
export function catLabel(c: Pick<ForgetCategory, 'key' | 'count'>): string {
  if (c.key === 'memory') return t('记忆条目 {0} 条', c.count)
  if (c.key === 'chat') return t('聊天原话 {0} 条', c.count)
  return t('读到的材料 {0} 份', c.count)
}

/** 预览那一句：只列有的类（C02） */
export const summary = (cats: ForgetCategory[]) => cats.filter((c) => c.count > 0).map(catLabel).join(t('；')) + t('。')
/** 忘掉之后的结果句（C10）：条数是预览时的，Core 清掉后卡上不再留原文 */
export const forgottenLine = (cats: ForgetCategory[]) => t('已忘掉：{0}。', cats.filter((c) => c.count > 0).map(catLabel).join(t('、')))
export const coldLine = (ms: number) => t('每日冷备最晚 {0} 后不再保留。', mdDay(ms))
export const blockLine = (topic: string, done: boolean) => (done ? t('已经忘掉，以后也不再记关于「{0}」的。', topic) : t('以后也不再记关于「{0}」的。', topic))

/** 展开后每一行：记忆条目是那一句；聊天原话「…」· 日期；材料只写类别 · 日期，不露正文 */
export function itemLine(key: ForgetCategory['key'], it: ForgetItem): string {
  const at = it.at ? mdDay(it.at) : ''
  if (key === 'memory') return it.text
  if (key === 'chat') return [t('「{0}」', it.text), at].filter(Boolean).join(' · ')
  return [it.text, at].filter(Boolean).join(' · ')
}

/** 卡上的状态行：没找到 / 太宽 / 忘掉中 / 结果 / 取消 / 过期 / 失败（C04–C13） */
export function statusLine(p: ForgetPhase, topic: string): string {
  switch (p) {
    case 'not_found': return t('没找到和「{0}」有关的内容。', topic)
    case 'too_broad': return t('你具体想忘掉哪一件事？说清话题或一段经历，我再找相关内容。')
    case 'forgetting': return t('正在忘掉…')
    case 'residue': return t('已清理部分内容，还有地方提到它。')
    case 'cancelled': return t('没有忘')
    case 'expired': return t('已过期，要忘掉的话，请重新说一次。')
    case 'failed': return t('没忘成，再试一次')
    default: return ''
  }
}

/** 结果是别的设备点出来的（C15）：state.node_id 不是本机 */
export const elsewhere = (st: ForgetState | null | undefined, me: string) => !!st?.node_id && !!me && st.node_id !== me

// ---- 记忆页「不再记的话题」（C28–C33）
export type BlockedTopic = { label: string; terms: string[]; at: number | null }
/** 换工作 · 11月12日说的；早先只记了说法的没有日期 */
export const topicLine = (x: BlockedTopic) => (x.at ? t('{0} · {1}说的', x.label, mdDay(x.at)) : x.label)
export const unblockedToast = (label: string) => t('已解除「{0}」，以后又会记了。已经忘掉的不会回来。', label)
