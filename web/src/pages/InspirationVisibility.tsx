// 灵感 › 显示哪些（#/inspiration?p=visibility，灵感列表页右上角进；原先平铺在 设置 › 管理 里）：按分类折叠，每类一行「名字 · 显示 x / y」，点开才列这一类的条目和开关。
// 关掉的灵感不在灵感库和推荐里出现，已经添加的照常能用；改动立即写 Core（inspiration.visibility.set，Core kv，跨端）。筛选时有命中的分类自动展开。
import { useMemo, useState } from 'react'
import { useCore, useQuery } from '../lib/core'
import { t } from '../lib/i18n'
import { Icon } from '../components/Icon'
import { ErrorState, Switch, toast } from '../components/ui'
import { InspirationSearch } from '../components/InspirationBrowser'
import { closeVisibility } from '../lib/inspirationNav'
import { visibilityGroups, type VisEntry } from '../lib/inspirationVisibility'
import { categoryLabel } from '../lib/inspiration'

export function InspirationVisibility() {
  const c = useCore()
  const q = useQuery<{ entries: VisEntry[] }>('inspiration.list', { include_hidden: true }, ['inspiration.updated'])
  const [filter, setFilter] = useState('')
  const [open, setOpen] = useState<Set<string>>(new Set())
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set())
  const filtering = !!filter.trim()
  const [pending, setPending] = useState<string[] | null>(null) // 本地先改，等回包
  const entries = q.data?.entries ?? []
  const hidden = pending ?? entries.filter((e) => e.hidden).map((e) => e.id)
  const save = async (next: string[]) => {
    setPending(next)
    try { await c.request('inspiration.visibility.set', { hidden: next }); await q.refetch() }
    catch { toast(t('没改成，稍后再试'), { tone: 'bad' }) }
    finally { setPending(null) }
  }
  const groups = useMemo(() => visibilityGroups(entries, filter, t('其他')), [entries, filter])
  const ids = groups.flatMap((g) => g.entries.map((e) => e.id))
  const flip = (cat: string) => (filtering ? setCollapsed : setOpen)((s) => { const n = new Set(s); if (n.has(cat)) n.delete(cat); else n.add(cat); return n })
  return (
    <div className="page-inner settings admin">
      <div className="cn-head">
        <button className="set-back" aria-label={t('返回')} title={t('返回')} onClick={closeVisibility}><Icon name="back" /></button>
        <h1 className="t-card-title">{t('显示哪些灵感')}</h1>
        <span aria-hidden />
      </div>
      {q.error && !q.data ? <ErrorState text={q.error} onRetry={q.refetch} /> : !q.data ? <p className="t-caption admin-note">{t('加载中…')}</p> : <>
        <div className="admin-insp-bar">
          <InspirationSearch value={filter} label={t('筛选灵感')} onChange={value => { setFilter(value); setCollapsed(new Set()) }} />
          <span className="t-caption sna-desc" aria-live="polite">{t('显示 {0} / {1}', ids.filter(id => !hidden.includes(id)).length, ids.length)}</span>
          <button className="btn sm" disabled={pending != null || !ids.some(id => hidden.includes(id))} onClick={() => void save(hidden.filter((h) => !ids.includes(h)))}>{t('全部显示')}</button>
          <button className="btn sm" disabled={pending != null || !ids.some(id => !hidden.includes(id))} onClick={() => void save([...new Set([...hidden, ...ids])])}>{t('全部隐藏')}</button>
        </div>
        <div className="list-rows sq set-group insp-visibility" aria-busy={pending != null}>
          {groups.map((g) => {
            const expanded = filtering ? !collapsed.has(g.category) : open.has(g.category)
            const shown = g.entries.filter((e) => !hidden.includes(e.id)).length
            return (
              <section key={g.category} className="insp-vis-cat">
                <button className="set-row insp-vis-head" aria-expanded={expanded} onClick={() => flip(g.category)}>
                  <span className="grow t-body">{categoryLabel(g.category)}</span>
                  <span className="set-val">{t('显示 {0} / {1}', shown, g.entries.length)}</span>
                  <span className={'set-chev' + (expanded ? ' open' : '')}><Icon name="chev" /></span>
                </button>
                {expanded && g.entries.map((e) => {
                  const on = !hidden.includes(e.id)
                  return (
                    <div key={e.id} className={'set-row sna-row insp-vis-row' + (on ? '' : ' sna-off')}>
                      <span className="grow">
                        <span className="t-body">{e.name}</span>
                        {!!e.adoption && <span className="t-caption sna-desc">{t('已添加')}</span>}
                      </span>
                      <Switch on={on} label={e.name} disabled={pending != null} onChange={(v) => void save(v ? hidden.filter((h) => h !== e.id) : [...hidden, e.id])} />
                    </div>
                  )
                })}
              </section>
            )
          })}
        </div>
        {!groups.length && <p className="t-caption admin-note">{t('没有匹配的灵感')}</p>}
      </>}
    </div>
  )
}
