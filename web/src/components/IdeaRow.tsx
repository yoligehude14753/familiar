// 点子行（specs/ideas-cards.md R1–R6、R20）：表情图标 + 加粗主张（≤2 行）+ 灰字依据（≤4 行）+ 一行“来源 · 日期”或构建状态。
// 点子页列表和聊天里的点子卡共用；行上没有按钮、分数、lane、状态 chip、过期时间。
import { useId, type ReactNode } from 'react'
import { t as tr } from '../lib/i18n'

export type IdeaSource = 'chat' | 'goal' | 'feed' | 'web'
export interface IdeaRowData {
  idea_id: string; icon?: string; title: string; summary?: string
  labels?: { source?: IdeaSource | string | null; date?: string }
  build_status?: string
}

const SOURCE: Record<string, string> = { chat: tr('聊天@@source'), goal: tr('目标@@source'), feed: tr('动态@@source'), web: tr('网页@@source') }

/** R5/R6：构建中、失败时换成状态说明；否则“来源 · 日期”，都没有就不显示 */
export function ideaMeta(i: IdeaRowData): string {
  if (i.build_status === 'in_progress') return tr('正在做…')
  if (i.build_status === 'failed') return tr('没做成，打开看看原因')
  return [SOURCE[i.labels?.source ?? ''] ?? '', i.labels?.date ?? ''].filter(Boolean).join(' · ')
}

export function IdeaRowBody({ i, children }: { i: IdeaRowData; children?: ReactNode }) {
  const meta = ideaMeta(i)
  return (
    <>
      <span className="idea-icon" aria-hidden="true">{i.icon || '💡'}</span>
      <span className="idea-text">
        <span className="t-card-title idea-title">{i.title}</span>
        {i.summary && <span className="t-body idea-summary">{i.summary}</span>}
        {meta && <span className="t-caption idea-meta">{meta}</span>}
        {children}
      </span>
    </>
  )
}

/** R20 点击说明“查看详情”：aria-description 不是 ARIA 1.2 正式属性，WKWebView/VoiceOver 不一定念，
 *  改用 aria-describedby 指向一段隐藏文字（hidden 元素仍可被 describedby 引用） */
export function useIdeaHint(): { describedBy: string; hint: ReactNode } {
  const id = useId()
  return { describedBy: id, hint: <span id={id} hidden>{tr('查看详情')}</span> }
}

/** 列表里的一行：整行是一个按钮，读屏只念标题、灰字、来源·日期，点击说明“查看详情” */
export function IdeaRow({ i, onOpen }: { i: IdeaRowData; onOpen: () => void }) {
  const h = useIdeaHint()
  return (
    <>
      <button type="button" className="idea-row" onClick={onOpen} aria-describedby={h.describedBy}>
        <IdeaRowBody i={i} />
      </button>
      {h.hint}
    </>
  )
}
