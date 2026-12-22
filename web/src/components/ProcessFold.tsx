// 聊天里一条消息有成片时，其余文件卡折叠成一行「过程文件 N 个」（docs/design/inline-video.md，分组规则在 lib/inlineVideo.ts splitProcess）；
// 点开才展开成原来的文件卡。外壳同主动卡折叠头（.pcard.sq + .pw-toggle）。
import { useState, type ReactNode } from 'react'
import { Icon } from './Icon'
import { t } from '../lib/i18n'

export function ProcessFold({ count, children }: { count: number; children: ReactNode }) {
  const [open, setOpen] = useState(false)
  return (
    <div className={`proc-fold${open ? ' open' : ''}`}>
      <button type="button" className="pcard sq proc-fold-head" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="grow t-body">{t('过程文件 {0} 个', count)}</span>
        <span className={open ? 'pw-chev open' : 'pw-chev'} aria-hidden><Icon name="expand" size={16} /></span>
      </button>
      {open && <div className="proc-fold-list">{children}</div>}
    </div>
  )
}
