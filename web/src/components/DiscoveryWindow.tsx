// 主动发现沿用目标列表读到的数据，按状态选择单列，建议中包含点子。
// 分类写回当前地址，查看产物或点子后返回时仍停在原分类。
import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { go, replaceRoute, useCore, useQuery, useRoute } from '../lib/core'
import { useModule } from '../lib/modules'
import { openArtifact } from '../lib/artifactNav'
import { openIdea } from '../lib/ideaNav'
import { copyNow } from '../lib/clipboard'
import { displayTitle } from '../lib/labelText'
import { Icon } from './Icon'
import { CardFrame } from './CardFrame'
import { Loading, toast } from './ui'
import { lang, t as tr } from '../lib/i18n'
import { usePendingDismiss } from '../lib/ideaDismiss'
import { GOAL_DISCOVERY_METHOD, goalDiscoveryItems, goalDiscoveryParams } from '../lib/goalLoop'
import type { Idea } from '../lib/types'
import { DISCOVERY_EVENTS, EXITS, FIX_PAGE, actRow, reviewCard, fromCard, dismissLater, discoveryCopy, mergeRows, openTarget, usePendingDiscovery, type ActResult, type ExitItem, type Row } from '../lib/discovery'

export function useDiscoveryRows() {
  const on = useModule('proactive')
  const ideasOn = useModule('ideas')
  const cards = useQuery<{ items: ExitItem[] }>('proactive.discover.list', {}, DISCOVERY_EVENTS, on)
  const ideas = useQuery<{ ideas: Idea[] }>('ideas.list', {}, ['ideas.updated'], on && ideasOn)
  const mine = usePendingDiscovery()
  const ideaHidden = usePendingDismiss() // 点子详情 ⋯ 忽略的撤销期内也先藏起来
  const refetch = () => { void cards.refetch(); if (ideasOn) void ideas.refetch() }
  const rows = mergeRows(cards.data?.items, ideasOn ? ideas.data?.ideas : [], new Set([...mine, ...[...ideaHidden].map((id) => 'idea:' + id)]))
  const count = on && rows ? EXITS.reduce((sum, exit) => sum + rows[exit].length, 0) : 0
  const loading = on && ((cards.loading && !cards.data) || (ideasOn && ideas.loading && !ideas.data))
  const failed = on && (!!cards.error || (ideasOn && !!ideas.error))
  return { on, rows, count, loading, failed, refetch }
}

export function DiscoveryWindow({ data }: { data: ReturnType<typeof useDiscoveryRows> }) {
  const { on, rows, loading, failed, refetch } = data
  const { q } = useRoute()
  const exits = EXITS.filter(e => rows?.[e].length)
  const active = exits.find(e => e === q.get('filter')) ?? exits[0]
  const titles = { done: lang === 'en' ? tr('完成') : tr('已完成'), one_step: lang === 'en' ? tr('去确认') : tr('差一步'), suggest: tr('建议') }
  return (
    <section id="discovery" className="goals-discovery" aria-label={tr('主动发现')}>
      {failed && <p className="goals-note muted" role="alert">{tr('加载失败')} <button type="button" className="link-btn" onClick={refetch}>{tr('重试')}</button></p>}
      {on && rows && active ? <>
        {exits.length > 1 && <div className="dw-filters" role="group" aria-label={tr('主动发现')}>
          {exits.map(e => <button type="button" key={e} className="dw-filter" data-exit={e} aria-pressed={e === active}
            onClick={() => replaceRoute('goals', { v: 'discovery', filter: e })}>
            {titles[e]}<span className="dw-count">{rows[e].length}</span>
          </button>)}
        </div>}
        <ul className="dw-list" aria-label={titles[active]}>
          {rows[active].map(r => <li key={r.key}><DiscoveryRow r={r} onChanged={refetch} /></li>)}
        </ul>
      </> : loading ? <Loading /> : !failed && <p className="t-body muted goals-note">{tr('还没有内容')}</p>}
    </section>
  )
}

/** 主按钮点下去之后端上要做的：打开产物 / 跳到接着做的会话 / 进设置页 / 说一声 */
export function followUp(r: Pick<Row, 'from' | 'id' | 'button' | 'file' | 'artifact_id'>, res: ActResult) {
  if (res.accepted === false) {
    toast(res.reason === 'stale_card' || res.reason === 'stale_attempt' || res.reason === 'needs_review' ? tr('卡片已更新，请查看当前状态') : tr('这件事已经有人处理了'))
    return
  }
  const a = r.button.action
  if (a === 'open') {
    const f = res.file || r.file
    const aid = f?.artifact_id || r.artifact_id
    if (aid) openArtifact(aid, { title: f?.title, ext: f?.ext })
  } else if ((a === 'confirm' || a === 'go') && res.session_id) go('chat', { s: res.session_id })
  else if (a === 'fix' && res.open) go('settings', { p: FIX_PAGE[res.open] || 'model' })
  else if (a === 'undo') toast(tr('已撤销'))
  else if (a === 'wrong') toast(tr('好，这条撤回了，以后不按它做'))
  else if (a === 'retry') toast(tr('好，重新处理这条，办完会告诉你'))
}

/** 〔打开〕先开：卡上带着产物就直接进预览页，不等 Core 回话（慢了、断了、这一项已经收掉了，文件都照样看得到）。返回是否已经开了 */
export function openFirst(r: Pick<Row, 'button' | 'file' | 'artifact_id'>): boolean {
  const t = openTarget(r)
  if (!t) return false
  openArtifact(t.id, { title: t.title, ext: t.ext })
  return true
}

export function actError(e: unknown) {
  const code = (e as { code?: string })?.code
  const message = {
    offline: tr('还没连上，暂时发不出去'),
    disconnected: tr('没收到回执。重新连接后，请先查看这张卡的状态。'),
    timeout: tr('没收到回执。重新连接后，请先查看这张卡的状态。'),
    not_found: tr('这一项已经不在了'),
    busy: tr('正在回复，等这条说完再点'),
    idea_unavailable: tr('这个点子现在不能开始'),
  } as Record<string, string>
  toast(message[code ?? ''] ?? tr('没成功，稍后再试'), { tone: 'bad' })
  return code
}

export function DiscoveryRow({ r, onChanged }: { r: Row; onChanged: () => void }) {
  const c = useCore()
  const [busy, setBusy] = useState(false)
  const [expanded, setExpanded] = useState(false)
  const article = useRef<HTMLElement>(null)
  const restoreStart = useRef(false)
  useLayoutEffect(() => {
    if (expanded || !restoreStart.current) return
    restoreStart.current = false
    const card = article.current
    const page = card?.closest<HTMLElement>('.page')
    if (!card || !page) return
    // 从长文底部收起时，仅将被吸顶栏挡住的卡片开头带回视口。
    const top = page.querySelector('.goals-head, .gd-nav')?.getBoundingClientRect().bottom ?? page.getBoundingClientRect().top
    const offset = card.getBoundingClientRect().top - top - 12
    if (offset < 0) page.scrollTop += offset
  }, [expanded])
  const idea = r.from === 'idea'
  const { title, body, source } = idea
    ? { title: displayTitle(r.did) || tr('点子'), body: r.seen === r.did ? '' : displayTitle(r.seen), source: r.why }
    : discoveryCopy(r)
  const titlePreview = Array.from(title).slice(0, 42).join('')
  const preview = Array.from(body).slice(0, 72).join('')
  const heading = !expanded && titlePreview !== title ? `${titlePreview}…` : title
  const clipped = preview !== body || titlePreview !== title
  const more = !!source || clipped
  const readFirst = clipped && !expanded && !idea && !r.review && (r.button.action === 'confirm' || r.button.action === 'go')
  const copy = () => copyNow([title, body, source].filter(Boolean).join('\n'))
    .then(() => toast(tr('已复制到剪贴板')), () => toast(tr('未能复制到剪贴板'), { tone: 'bad' }))
  const target = openTarget(r)
  const review = async () => { // 历史卡：Core 按现在的事实建第 1 版，列表重拉后按新版本显示，再由他点确认
    setBusy(true)
    try { await reviewCard(c, r.id); onChanged() } catch (e) { actError(e) } finally { setBusy(false) }
  }
  const primary = async () => {
    if (idea) { openIdea(r.id, { title, summary: body }); return }
    setBusy(true)
    const early = openFirst(r)
    try {
      const res = await actRow(c, r, true)
      if (!early) followUp(r, res)
      onChanged()
    } catch (e) {
      if (early) onChanged(); else if (actError(e) === 'not_found') onChanged()
    } finally { setBusy(false) }
  }
  // 条目套统一外壳（CardFrame）：右上角恒有「…」，「不再提醒」「删除」在里面（菜单项由 Core 的 menu 给），条目上不再摆按钮；点了以后条目怎么变等 Core 事件（列表自己重拉）
  return (
    <CardFrame menu={r.menu} local={[{ label: tr('复制'), onSelect: copy }]} onResult={() => onChanged()} className="dw-frame">
      <article className="dw-item" ref={article}>
        {heading && <h3 className="dw-title">{idea || target
          ? <button type="button" className="dw-open" disabled={busy} onClick={primary}>{heading}<Icon name="chev" size={16} /></button>
          : heading}</h3>}
        {body && <p className="dw-did">{!expanded && preview !== body ? `${preview}…` : body}</p>}
        {expanded && source && <p className="t-caption dw-meta">{source}</p>}
        {(more || r.button.label || r.dismiss) && <div className="dw-actions">
          {!readFirst && r.button.label && (r.review
            ? <button type="button" className="btn sm dw-primary" disabled={busy} aria-busy={busy} onClick={review}>{tr('查看最新内容')}</button>
            : <button type="button" className="btn sm dw-primary" disabled={busy} aria-busy={busy} onClick={primary}>{r.button.label}</button>)}
          {r.dismiss && <button type="button" className="btn ghost sm dw-dismiss" disabled={busy} onClick={() => dismissLater(c, r, onChanged)}>{r.dismiss}</button>}
          {more && <button type="button" className="dw-expand" aria-expanded={expanded} onClick={() => { restoreStart.current = expanded; setExpanded(!expanded) }}>
            {expanded ? tr('收起') : clipped ? tr('查看全文') : tr('详情')}<Icon name="expand" size={16} />
          </button>}
        </div>}
      </article>
    </CardFrame>
  )
}

/** 目标详情的「Familiar 主动做的」节：读 proactive.discover.list 的 goal_id 过滤，条目用上面窗口同一个 DiscoveryRow 渲染。没有内容时整组不出现。 */
export function GoalDiscovery({ goalId, wrap }: { goalId: string; wrap: (body: ReactNode) => ReactNode }) {
  const on = useModule('proactive')
  const q = useQuery<{ items: ExitItem[] }>(GOAL_DISCOVERY_METHOD, goalDiscoveryParams(goalId), DISCOVERY_EVENTS)
  const mine = usePendingDiscovery()
  const rows = goalDiscoveryItems(q.data?.items, mine).map(fromCard).filter((r): r is Row => !!r)
  if (!on || !rows.length) return null
  return wrap(<ul className="dw-list">{rows.map((r) => <li key={r.key}><DiscoveryRow r={r} onChanged={() => { void q.refetch() }} /></li>)}</ul>)
}
