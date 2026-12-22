// 聊天里各类卡套统一外壳的三个入口（Chat.tsx 用，单测也直接渲染它们）：presentations 卡（CardShell）、审批 / 付款 / 定时任务确认卡（ApprovalFrame）、手机任务卡（PhoneFrame）。
// 三者都是 CardFrame：恒有「…」，菜单项只来自 Core 声明的 menu（旧 Core 没给走 lib/cardMenu 的回退）。
import type { ReactNode } from 'react'
import { t as tr } from '../lib/i18n'
import { legacyApprovalMenu, legacyPhoneMenu, resolveMenu, uniqueMenu, type CardMenuItem } from '../lib/cardMenu'
import { quotePreview } from '../lib/reactions'
import type { Approval, Presentation } from '../lib/types'
import type { PhoneCardData } from '../lib/phoneCard'
import { CardFrame } from './CardFrame'
import { MessageShell, type MsgActs } from './MessageActions'

/** 聊天里每张 presentations 卡都套统一外壳 CardFrame（恒有「…」，右键 / 长按同一个菜单）：菜单项 menu 只来自 Core 声明（旧 Core 没给走 lib/cardMenu 回退）。
 *  心情 / 回复由气泡外壳（MessageShell）给；一键选项不进气泡外壳（点按即选），它的「…」里只有 Core 的项和一个「回复」。
 *  rail：这条消息的栏只出一次（正文气泡有就在正文上，没有才在第一张卡上）；after：心情徽标挂在这条消息的最后一项上 */
export function CardShell({ p, acts, menu, onQuote, rail, after, children }: { p: Presentation; acts: MsgActs; menu: CardMenuItem[]; onQuote: (text: string, pid?: string) => void; rail: boolean; after?: ReactNode; children: ReactNode }) {
  const d = p.data || {}
  const title = d.title || d.name || d.browserTask?.title || (p.kind === 'external_link' ? d.domain : '') || ''
  const reply = () => onQuote(quotePreview(title || tr('卡片')), p.presentation_id)
  if (p.kind === 'option') return <div className="react-anchor"><CardFrame className="option-frame" menu={menu} local={[{ label: tr('回复'), onSelect: reply }]}>{children}</CardFrame>{after}</div>
  return (
    <MessageShell rail={rail} after={after} a={{ ...acts, canCopy: false, canDelete: false, framed: p.kind !== 'file', menu: uniqueMenu(menu, acts.menu ?? []), onReply: reply }}>
      <CardFrame menu={menu} dots={p.kind !== 'file'}><div className="bubble card-host">{children}</div></CardFrame>
    </MessageShell>
  )
}

/** 审批卡（发送 / 付款 / 危险命令 / 频道权限 / 定时任务确认）的菜单：待批的 Core 不给删除项，已结束的才有 */
export const approvalMenu = (a: Approval): CardMenuItem[] => resolveMenu(a.menu, () => legacyApprovalMenu(a))
/** 审批卡外壳：只改「…」从哪来，按钮行为不动 */
export function ApprovalFrame({ a, children }: { a: Approval; children: ReactNode }) {
  return <CardFrame menu={approvalMenu(a)} className="apr-frame">{children}</CardFrame>
}

/** 手机任务卡：任务结束了才有删除项（Core 给；旧 Core 没有菜单） */
export function PhoneFrame({ data, children }: { data: PhoneCardData; children: ReactNode }) {
  return <CardFrame menu={resolveMenu(data.menu, legacyPhoneMenu)}>{children}</CardFrame>
}
