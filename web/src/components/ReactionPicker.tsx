// 心情选择器（B:react-ui RU-E1 RU-E2）
// QuickReactions：快捷 6 个 + 「+」；FullPicker：分类页签 + 每类 sticky 小标题 + 8 列网格，无搜索、无最近使用（Muse 都没有）
import { useContext, useEffect, useRef, useState } from 'react'
import { t } from '../lib/i18n'
import { CATEGORY_NAMES, EMOJI_CATEGORIES, TrayCtx, quickName } from '../lib/reactions'
import { Icon } from './Icon'

export function QuickReactions({ current, onPick, onMore, focusMore }: { current: string | null; onPick: (e: string) => void; onMore?: (anchor: DOMRect) => void; focusMore?: boolean }) {
  const { tray } = useContext(TrayCtx)
  const more = useRef<HTMLButtonElement>(null)
  useEffect(() => { if (focusMore) more.current?.focus() }, [focusMore]) // 完整选择器 Esc 关闭后焦点回到「+」（RU-E2-1）
  return (
    <div className="quick-reacts" role="group" aria-label={t('快捷心情')}>
      {tray.map((e) => (
        <button key={e} type="button" className="qr-btn" aria-pressed={current === e} aria-label={quickName(e)} title={quickName(e)} onClick={() => onPick(e)}>{e}</button>
      ))}
      {onMore && <button ref={more} type="button" className="qr-btn qr-more" aria-label={t('更多心情')} title={t('更多心情')} onClick={(ev) => onMore((ev.currentTarget as HTMLElement).getBoundingClientRect())}><Icon name="plus" size={18} /></button>}
    </div>
  )
}

export function FullPicker({ current, onPick }: { current: string | null; onPick: (e: string) => void }) {
  const body = useRef<HTMLDivElement>(null)
  const [cat, setCat] = useState(EMOJI_CATEGORIES[0].id)
  const lock = useRef(0) // 点页签平滑滚动期间不跟着滚动改高亮
  useEffect(() => { body.current?.querySelector<HTMLElement>('.ep-cell')?.focus() }, [])
  const onScroll = () => {
    if (Date.now() < lock.current) return
    const el = body.current; if (!el) return
    let id = EMOJI_CATEGORIES[0].id
    for (const s of el.querySelectorAll<HTMLElement>('section[data-cat]')) if (s.offsetTop - el.offsetTop <= el.scrollTop + 8) id = s.dataset.cat!
    setCat(id)
  }
  const go = (id: string) => {
    const el = body.current; const s = el?.querySelector<HTMLElement>(`section[data-cat="${id}"]`); if (!el || !s) return
    setCat(id); lock.current = Date.now() + 500
    el.scrollTo({ top: s.offsetTop - el.offsetTop, behavior: 'smooth' })
  }
  return (
    <div className="emoji-picker" role="dialog" aria-label={t('更多心情')}>
      <div className="ep-tabs" role="tablist">
        {EMOJI_CATEGORIES.map((c) => (
          <button key={c.id} type="button" role="tab" aria-selected={cat === c.id} aria-label={CATEGORY_NAMES[c.id]} title={CATEGORY_NAMES[c.id]} onClick={() => go(c.id)}>{c.icon}</button>
        ))}
      </div>
      <div className="ep-body" ref={body} onScroll={onScroll}>
        {EMOJI_CATEGORIES.map((c) => (
          <section key={c.id} data-cat={c.id} aria-label={CATEGORY_NAMES[c.id]}>
            <h3 className="ep-head t-caption">{CATEGORY_NAMES[c.id]}</h3>
            <div className="ep-grid">
              {c.emojis.map((e) => (
                <button key={e} type="button" className={`ep-cell ${current === e ? 'sel' : ''}`} aria-pressed={current === e} aria-label={t('留下心情{0}', e)} onClick={() => onPick(e)}>{e}</button>
              ))}
            </div>
          </section>
        ))}
      </div>
    </div>
  )
}
