// 处理过就收成一行的卡 / 项（主动卡、旧主动产出卡、手机任务里批过的审批卡）：整行可点、行尾展开箭头，
// 展开看回原文、当时怎么定的和结果，再点收起。用户处理过的东西不能变得看不到。
import { useState, type ReactNode } from 'react'
import { Icon } from './Icon'
import { t as tr } from '../lib/i18n'

export function DoneRow({ title, note, lines = [], extra, children }: { title: ReactNode; note?: string; lines?: string[]; extra?: ReactNode; children?: ReactNode }) {
  const [open, setOpen] = useState(false)
  const body = lines.filter(Boolean)
  return (
    <div className="pw-done-wrap">
      <div className="pw-done">
        <button type="button" className="pw-done-toggle" aria-expanded={open} title={open ? tr('收起') : tr('点开看原文')} onClick={() => setOpen(!open)}>
          <span className="grow" style={{ minWidth: 0 }}><span className="pc-item-title">{title}</span>{note && <span className="pc-extra">{note}</span>}</span>
          <span className={open ? 'pw-chev open' : 'pw-chev'} aria-hidden><Icon name="expand" size={16} /></span>
        </button>
        {extra}
      </div>
      {open && (body.length > 0 || children) && (
        <div className="pw-done-body">
          {body.length > 0 && <div className="pw-lines pw-done-lines">{body.map((l, i) => <span key={i} className="pw-line">{l}</span>)}</div>}
          {children}
        </div>
      )}
    </div>
  )
}
