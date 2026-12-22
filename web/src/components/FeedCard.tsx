// 动态卡片外壳（动态页、无限流、做好的结果同步到动态的卡共用）：一行标签（放不下的整个藏起来，不截断）→ 可选配图 → 标题（最多 2 行）→ 一句结论 → 来源一行 → 底栏（操作槽）。
// 详情承载要点、来源列表与推荐原因。卡片只显示与标题不同的摘要。
import { useLayoutEffect, useRef, type CSSProperties, type MouseEvent, type ReactNode, type Ref } from 'react'
import { Icon } from './Icon'
import { t } from '../lib/i18n'

export type CardTagTone = 'accent' | 'warn' | 'ai' | 'neutral'
export interface CardTag { label: string; tone?: CardTagTone; icon?: string; title?: string }

export interface FeedCardProps {
  /** 标题元素 id（定位、aria-labelledby 用） */
  id: string
  title: string
  summary: string
  tags?: CardTag[]
  unread?: boolean
  media?: ReactNode
  /** 来源一行，例如「3 个来源 · 36kr.com、你的记忆」；没有就不画 */
  source?: string
  onOpen?: () => void
  footer?: ReactNode
  /** 卡片下面跟着的浮层、回执等（不参与卡片布局） */
  children?: ReactNode
  className?: string
  style?: CSSProperties
  cardRef?: Ref<HTMLElement>
}

// 卡片空白处点开详情；点到按钮、链接、表情浮层等自己会处理的元素不算
const interactive = (el: EventTarget | null) => el instanceof Element && !!el.closest('button,a,input,textarea,select,[role="dialog"],[role="menu"],.floating')

export function FeedCard({ id, title, summary, tags = [], unread, media, source, onOpen, footer, children, className = '', style, cardRef }: FeedCardProps) {
  const click = (e: MouseEvent) => { if (onOpen && !interactive(e.target) && !getSelection()?.toString()) onOpen() }
  // 标签从不截断：一行放不下的那个和它后面的整个藏起来（详情里全部显示），不会出现「AI codi…」这种半个词
  const tagsRef = useRef<HTMLDivElement>(null)
  const tagKey = tags.map((g) => g.label).join('\u0000')
  useLayoutEffect(() => {
    const row = tagsRef.current
    if (!row) return
    const fit = () => {
      const chips = [...row.querySelectorAll<HTMLElement>('.chip')]
      chips.forEach((c) => { c.hidden = false })
      const right = row.getBoundingClientRect().right + 0.5
      let cut = false
      for (const c of chips) { if (cut || c.getBoundingClientRect().right > right) { c.hidden = true; cut = true } }
    }
    fit()
    const ro = new ResizeObserver(fit)
    ro.observe(row)
    return () => ro.disconnect()
  }, [tagKey, unread])
  return (
    <article ref={cardRef} className={`card sq unit fcard ${unread ? '' : 'seen'} ${onOpen ? 'openable' : ''} ${className}`} style={style} aria-labelledby={title ? id : undefined} onClick={click}>
      {(unread || tags.length > 0) && <div ref={tagsRef} className="fcard-tags">
        {unread && <span className="dot info" aria-label={t('未读')} />}
        {tags.map((g, i) => (
          <span key={i} className={`chip ${g.tone ?? 'neutral'}`} title={g.title ?? g.label}>
            {g.icon && <Icon name={g.icon} size={12} />}<span className="chip-t">{g.label}</span>
          </span>
        ))}
      </div>}
      {media}
      {title && <h3 id={id} className="fcard-title">{onOpen ? <button className="fcard-open" onClick={onOpen}>{title}</button> : title}</h3>}
      {summary && summary.trim() !== title.trim() && <p className="fcard-sum">{summary}</p>}
      {source && <div className="fcard-src">{source}</div>}
      {footer && <footer>{footer}</footer>}
      {children}
    </article>
  )
}
