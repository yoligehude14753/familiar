// 目标列表卡片与详情页的「看得懂」小件（推导规则在 lib/goalView.ts）：
// 列表一行的状态（GoalStateLine）、详情顶部的状态标签（StateChip）、一句话摘要（Blurb，2 行 + 展开）、
// 「差一步」短步骤卡（StepCards，细节折叠）、长描述折叠（FullText「查看全文」）。
import { useLayoutEffect, useRef, useState } from 'react'
import { Icon } from './Icon'
import { t as tr } from '../lib/i18n'
import type { Goal } from '../lib/types'
import { blurb, cardStatus, goalState, stateLabel, stateTone, STATE_ICON, type StepCard } from '../lib/goalView'
import { loopLine, loopOn, loopTone } from '../lib/goalLoop'

/** 列表行的状态一行：图标 + 状态（等你定 / 进行中 / 已完成；开着持续推进的写它的状态），后面可跟一句灰色摘要；整行一行，放不下就省略 */
export function GoalStateLine({ g, subs, meta }: { g: Goal; subs: boolean; meta?: string }) {
  const s = goalState(g)
  const l = g.loop
  const loop = s === 'doing' && loopOn(l)
  const tone = loop ? loopTone(l) : stateTone(g) === 'accent' ? '' : stateTone(g)
  const text = loop ? loopLine(l) : stateLabel(s)
  const note = meta || (subs ? blurb(g).text : '')
  return (
    <span className="t-caption goal-state">
      <span className={`lp-mark ${tone}`}>
        {loop && l.display?.state === 'running' ? <span className="spin xs" aria-hidden="true" /> : <Icon name={loop ? 'refresh' : STATE_ICON[s]} size={12} />}
        <span className="lp-mark-text goal-state-text">{text}</span>
      </span>
      {note && <span className="goal-state-note">{note}</span>}
    </span>
  )
}

/** 详情顶部的状态标签 */
export function StateChip({ g }: { g: Goal }) {
  const s = goalState(g)
  const tone = stateTone(g)
  return <span className={`chip gd-state ${tone}`}><Icon name={STATE_ICON[s]} size={14} />{stateLabel(s)}</span>
}

/** 一句话摘要：最多 2 行，放不下或还有更多进展时带「展开」 */
export function Blurb({ g }: { g: Goal }) {
  const { text, more } = blurb(g)
  const [open, setOpen] = useState(false)
  const [over, setOver] = useState(false)
  const ref = useRef<HTMLParagraphElement>(null)
  useLayoutEffect(() => {
    const el = ref.current
    if (!el || open) return
    const check = () => setOver(el.scrollHeight > el.clientHeight + 1)
    check()
    const ro = new ResizeObserver(check); ro.observe(el)
    return () => ro.disconnect()
  }, [text, open])
  if (!text) return null
  const can = over || !!more
  return (
    <div className="gd-blurb">
      <p ref={ref} className={`t-body muted gd-text ${open ? 'gd-wrap' : 'gd-clamp'}`}>{text}</p>
      {open && more && <p className="t-body gd-text gd-wrap">{more}</p>}
      {(can || open) && <button type="button" className="link-btn gd-more" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? tr('收起') : tr('展开')}</button>}
    </div>
  )
}

/** 「差一步」：每张卡 图标 + 一行短标题 + 状态，点开看细节 */
export function StepCards({ cards }: { cards: StepCard[] }) {
  const [openKey, setOpenKey] = useState<string | null>(null)
  if (!cards.length) return null
  return (
    <ul className="gd-cards">
      {cards.map((c) => {
        const open = openKey === c.key
        return (
          <li key={c.key} className="gd-card">
            <button type="button" className="gd-card-head" aria-expanded={open} onClick={() => setOpenKey(open ? null : c.key)}>
              <span className={`gd-card-ic ${c.tone}`} aria-hidden="true"><Icon name={c.icon} size={18} /></span>
              <span className="gd-card-main">
                <span className="t-card-title gd-card-title">{c.title}</span>
                <span className={`t-caption gd-card-status ${c.tone}`}>{cardStatus(c)}</span>
              </span>
              <span className={`pw-chev ${open ? 'open' : ''}`} aria-hidden="true"><Icon name="expand" size={16} /></span>
            </button>
            {open && <p className="t-body muted gd-card-detail">{c.detail}</p>}
          </li>
        )
      })}
    </ul>
  )
}

/** 原文太长的描述（和被缩短的完整标题）折叠成「查看全文」 */
export function FullText({ title, text }: { title?: string; text: string }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="gd-full">
      <button type="button" className="link-btn" aria-expanded={open} onClick={() => setOpen(!open)}>
        {tr('查看全文')}<span className={`pw-chev ${open ? 'open' : ''}`} aria-hidden="true"><Icon name="expand" size={14} /></span>
      </button>
      {open && <div className="gd-full-body">{title && <p className="t-card-title gd-wrap">{title}</p>}{text && <p className="t-body muted gd-wrap">{text}</p>}</div>}
    </div>
  )
}
