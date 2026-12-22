// 聊天消息分组和卡片排列共用的可见性判断。
// 在仓库根运行 web/test/run_all.sh discovery。
// 依赖 Core 消息及当前对话的手机任务索引，不修改原始消息。
import { cardItems } from './discovery'
import { stripTokens } from './format'
import { paidAskOf } from './modelSource'
import { optionInPhoneCard, phoneToolsOf } from './phoneCard'
import { stepShown } from './toolStep'
import type { Message, Presentation } from './types'
import { optionFreeInput, optionRows } from './widgetCards'

/** 已经嵌入手机任务的选项只在手机卡内显示，空卡不占外壳、间距和徽标位置。 */
export function shownPresentation(p: Presentation, phone: Map<string, string>): boolean {
  if (p.kind === 'proactive_card') return cardItems(p.data).length > 0
  if (p.kind === 'option') return !optionInPhoneCard(p, phone) && (optionFreeInput(p.data) || optionRows(p.data).length > 0)
  // generic_list 同 Android ChatLogic.hasCardContent：没有标题也没有条目就是空卡，不画外壳（两端同一口径）
  if (p.kind === 'generic_list') return !!String(p.data?.title ?? '').trim() || (Array.isArray(p.data?.items) && p.data.items.length > 0)
  return true
}

export function shownMsg(m: Message, phone: Map<string, string>): boolean {
  if (m.role === 'user' || m.streaming || m.error || stepShown(m)) return true
  if (m.role === 'assistant' ? m.status || paidAskOf(m.paid_ask) || stripTokens(m.text) : m.text) return true
  return m.presentations.some(p => shownPresentation(p, phone)) || phoneToolsOf(m, phone).length > 0
}
