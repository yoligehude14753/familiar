// 日记：卡片就是动态页的 FeedCard。列表按月分组，一篇一张卡——哪天、标题、一句话，触底自动加载；全文在点开后的详情里。
// 详情原位显示，列表保持挂载，返回时恢复原来的阅读位置。
// 路由 #/diaries、#/diaries?d=YYYY-MM-DD；数据 diaries.list / diaries.get（proto/CONTRACT.md）；卡片上的字怎么取见 lib/diaryPage.ts
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { go, useCore, useQuery, useRoute } from '../lib/core'
import { md } from '../lib/format'
import type { Diary } from '../lib/types'
import { diaryLongDay, diaryMonths, stripComments } from '../lib/diaryPage'
import { t } from '../lib/i18n'
import { ErrorState, PageState } from '../components/ui'
import { FeedCard } from '../components/FeedCard'
import { Icon } from '../components/Icon'

import { router } from '../lib/router'
import './memory.css'

const PAGE = 30
type Page = { diaries: Diary[]; next_cursor: string; has_more: boolean; total: number }

/** 列表分页：首屏 + 触底追加 */
function useDiaries() {
  const c = useCore()
  const first = useQuery<Page>('diaries.list', { limit: PAGE }, ['diaries.updated'])
  const [more, setMore] = useState<Page[]>([])
  const [loadingMore, setLoadingMore] = useState(false)
  const [moreError, setMoreError] = useState(false)
  useEffect(() => { setMore([]); setMoreError(false) }, [first.data])
  const pages = first.data ? [first.data, ...more] : []
  const last = pages[pages.length - 1]
  const loadMore = useCallback(async () => {
    if (!last?.has_more || loadingMore) return
    setLoadingMore(true); setMoreError(false)
    try { const p = await c.request<Page>('diaries.list', { limit: PAGE, cursor: last.next_cursor }); setMore((m) => [...m, p]) }
    catch { setMoreError(true) }
    finally { setLoadingMore(false) }
  }, [c, last, loadingMore])
  return { entries: pages.flatMap((p) => p.diaries), hasMore: !!last?.has_more, loading: first.loading && !first.data, error: first.error, loadingMore, moreError, loadMore, refetch: first.refetch }
}

export function Diaries() {
  const { q } = useRoute()
  const open = q.get('d')
  const list = useDiaries()
  const previous = useRef<string | null>(null)
  useLayoutEffect(() => {
    if (!open && previous.current) {
      document.getElementById('dy-' + previous.current)?.querySelector('button')?.focus({ preventScroll: true })
    }
    previous.current = open
  }, [open])
  return (
    <div className="dpane">
      <div className="dlayer" inert={!!open}>
        <div className="dscroll"><div className="page-inner dy-page"><DiaryList {...list} /></div></div>
      </div>
      {open && <div className="dlayer" key={open}>
        <div className="dscroll"><div className="page-inner settings cn dy-detail">
          <DiaryDetail date={open} cached={list.entries.find((d) => d.date === open)} listLoading={list.loading} />
        </div></div>
      </div>}
    </div>
  )
}

function DiaryList({ entries, hasMore, loading, error, loadingMore, moreError, loadMore, refetch }: ReturnType<typeof useDiaries>) {
  const months = useMemo(() => diaryMonths(entries), [entries])
  const sentinel = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const el = sentinel.current
    if (!el || !hasMore || moreError || typeof IntersectionObserver === 'undefined') return
    const io = new IntersectionObserver((e) => { if (e[0]?.isIntersecting && !loadingMore) loadMore() }, { rootMargin: '300px' })
    io.observe(el); return () => io.disconnect()
  }, [hasMore, loadingMore, moreError, loadMore])
  if (loading) return <RouteLoading />
  if (error && !entries.length) return <ErrorState page onRetry={refetch} />
  return (
    <>
      <div className="feed-head"><h1 className="t-page-title grow">{t('日记')}</h1></div>
      {months.length === 0 ? <PageState kind="info" graceMs={0} title={t('还没有日记')} /> : months.map(({ month, cards }) => (
        <section key={month} className="dy-month" aria-label={month}>
          <h2 className="t-group-title dy-month-h">{month}</h2>
          <div className="units">{cards.map((c) => (
            <FeedCard key={c.date} id={`dy-${c.date}`} title={c.title} summary={c.summary} tags={c.title === diaryLongDay(c.date) ? [] : [{ label: c.day }]} onOpen={() => go('diaries', { d: c.date })} />
          ))}</div>
        </section>
      ))}
      {hasMore && <div ref={sentinel} className="units dy-more" aria-label={t('正在加载更多日记')}>
        {(moreError || typeof IntersectionObserver === 'undefined') && <button className="btn" disabled={loadingMore} onClick={loadMore}>{moreError ? t('重试') : t('显示更多')}</button>}
        {loadingMore && [0, 1].map((i) => <div key={i} aria-hidden className="card sq skel-card dy-skel"><i className="skel" style={{ width: '30%' }} /><i className="skel h" style={{ width: '70%' }} /><i className="skel" style={{ width: '90%' }} /></div>)}
      </div>}
    </>
  )
}

function DiaryDetail({ date, cached, listLoading }: { date: string; cached?: Diary; listLoading: boolean }) {
  // 列表没翻到这天（或直链进来）时再按 date 单取
  const c = useCore()
  const [q, setQ] = useState<{ date: string; diary: Diary | null } | null>(null)
  useEffect(() => {
    if (cached || listLoading) return
    let live = true
    c.request<{ diary: Diary }>('diaries.get', { date }).then((r) => r.diary, () => null).then((diary) => { if (live) setQ({ date, diary }) })
    return () => { live = false }
  }, [c, date, cached, listLoading])
  const d = cached ?? (q?.date === date ? q.diary : null)
  const fetching = !cached && q?.date !== date
  const back = () => router.back({ page: 'diaries' })
  const title = d?.title?.trim()
  return (
    <>
      <div className="cn-head">
        <button autoFocus className="set-back" aria-label={t('返回')} title={t('返回')} onClick={back}><Icon name="back" /></button>
        <h1 className="t-card-title">{t('日记')}</h1>
        <span aria-hidden />
      </div>
      {d ?
        <article className="card sq dy-article">
          {/* 有标题：日期小字 + 标题；没有标题：日期就是标题 */}
          {title && <div className="t-caption dy-article-day">{diaryLongDay(d.date)}</div>}
          <h2 className="dy-article-title">{title || diaryLongDay(d.date)}</h2>
          <div className="md dy-article-md" dangerouslySetInnerHTML={{ __html: md(stripComments(d.diary)) }} />
        </article>
        : (listLoading || fetching) ? <RouteLoading /> :
        <PageState kind="info" graceMs={0} title={t('这篇日记无法使用')} text={t('它可能已被移除，或你已没有访问权限。')} action={t('返回日记')} onAction={back} />}
    </>
  )
}

/** 日记整页加载：共用整页居中态（soul idle + 三点，300ms 宽限） */
function RouteLoading() {
  return <PageState kind="connecting" title={t('加载中…')} />
}
