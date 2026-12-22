// 灵感库列表（Figma「10c 灵感选项卡」，分区与卡片照 Today 灵感弹层）：常驻搜索框 + 按分类分区（分区标题 + 卡片），按内容宽度自动分列。数据由调用方从 Core inspiration.list 取。
// 搜索结果就是筛过的同一批卡片，每张都能一步「直接用」（onUse）；startingId = 正在准备「直接用」的那一张
import { useRef, useState, type RefObject } from 'react'
import { InspirationCard, type InspirationCardData } from './inspiration/InspirationCard'
import { MARKET_CATEGORIES, categoryLabel, matchesInspiration } from '../lib/inspiration'
import { Empty, ErrorState, Loading } from './ui'
import { Icon } from './Icon'
import { t } from '../lib/i18n'
import { useEscapeConsumer } from '../lib/useLayer'
import './inspiration-browser.css'

/** 分区按 MARKET_CATEGORIES 的顺序，Core 新加的分类排在后面 */
function sectionsOf(cards: InspirationCardData[]) {
  const order = [...MARKET_CATEGORIES as readonly string[], ...cards.map(c => c.category).filter(c => !(MARKET_CATEGORIES as readonly string[]).includes(c))]
  return [...new Set(order)].map(category => ({ category, items: cards.filter(c => c.category === category) })).filter(s => s.items.length)
}

export function InspirationSearch({ value, onChange, label, inputRef }: { value: string; onChange: (value: string) => void; label: string; inputRef?: RefObject<HTMLInputElement | null> }) {
  const localInput = useRef<HTMLInputElement>(null)
  const input = inputRef ?? localInput
  const clear = () => { onChange(''); input.current?.focus() }
  useEscapeConsumer(!!value, () => {
    if (!input.current || document.activeElement !== input.current) return false
    clear()
    return true
  })
  return <div className="insp-search" role="search" onClick={e => { if (e.target === e.currentTarget) input.current?.focus() }}>
    <Icon name="search" size={20} />
    <input ref={input} type="search" aria-label={label} placeholder={label} value={value} onChange={e => onChange(e.target.value)} />
    {value && <button type="button" className="icon-btn insp-clear" aria-label={t('清除搜索')} onClick={clear}><Icon name="close" size={16} /></button>}
  </div>
}

export function InspirationBrowser({ entries, loading, error, onRetry, onDetail, onUse, onDemo, startingId, search: query, onSearchChange }: {
  entries: InspirationCardData[]; loading: boolean; error?: string | null
  onRetry: () => void; onDetail: (id: string) => void; onUse: (id: string) => void; onDemo: (id: string) => void; startingId?: string | null
  search?: string; onSearchChange?: (value: string) => void
}) {
  const [localSearch, setLocalSearch] = useState('')
  const input = useRef<HTMLInputElement>(null)
  const search = query ?? localSearch
  const setSearch = onSearchChange ?? setLocalSearch
  const shown = entries.filter(e => matchesInspiration(e, search, ''))
  return <div className="insp-browser">
    <InspirationSearch inputRef={input} value={search} onChange={setSearch} label={t('搜索灵感')} />
    {error ? <ErrorState text={error} onRetry={onRetry} />
      : loading ? <Loading />
      : !entries.length ? <Empty text={t('还没有可用的灵感。')} />
      : shown.length ? sectionsOf(shown).map(s => <section key={s.category} className="insp-section" aria-labelledby={`insp-sec-${s.category}`}>
          <h2 className="insp-section-title" id={`insp-sec-${s.category}`}>{categoryLabel(s.category)}</h2>
          <div className="insp-grid">{s.items.map(entry => <InspirationCard key={entry.id} entry={entry} onDetail={() => onDetail(entry.id)} onUse={() => onUse(entry.id)} onDemo={() => onDemo(entry.id)} starting={startingId === entry.id} useDisabled={!!startingId} />)}</div>
        </section>)
      : <Empty text={t('没有找到匹配的灵感。')}><button className="btn ghost" onClick={() => { setSearch(''); input.current?.focus() }}>{t('清除搜索')}</button></Empty>}
  </div>
}
