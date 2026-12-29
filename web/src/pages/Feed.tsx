// 动态：按日期分组的卡片，点开看全文、来源和推荐原因。截止日期随标签展示。
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { userMessage } from '../lib/errors'
import { go, replaceRoute, useCore, useEvents, useIdentity, useQuery, useRoute } from '../lib/core'
import { dayLabel, md } from '../lib/format'
import type { Edition, FeedDay, FeedUnit } from '../lib/types'
import { Icon } from '../components/Icon'
import { Dialog, ErrorState, Loading, Menu, Skeleton, toast, transition, useAction } from '../components/ui'
import { lang, t } from '../lib/i18n'
import { useJob } from '../lib/jobs'
import { InstallPhoneHint } from '../components/InstallHint'
import { Floating, rectOf, type Rect } from '../components/MessageActions'
import { FullPicker, QuickReactions } from '../components/ReactionPicker'
import { nextReaction } from '../lib/reactions'
import { useModule } from '../lib/modules'
import { FeedMedia } from '../components/FeedMedia'
import { StreamPrefsPanel } from '../components/StreamPrefs'
import { FeedCard, type CardTag } from '../components/FeedCard'
import { hasCardLayer, stripCites, unitSummary, unitTags } from '../lib/feedCard'
import { displaySource, displayTitle } from '../lib/labelText'
import './feed-goals.css'
import './feed.css'
import { FeedOutputActions } from '../components/FeedOutputActions'

/** 截止时间：Core 给 ISO 日期（2026-11-15）时和「12月31日」同一种写法，别的（自由文字）原样 */
const actByText = (s: string) => {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s.trim())
  return m ? new Date(+m[1], +m[2] - 1, +m[3]).toLocaleDateString(lang === 'en' ? 'en-US' : 'zh-CN', { month: 'long', day: 'numeric' }) : s
}

export function Feed() {
  const c = useCore()
  const q = useQuery<{ editions: Edition[]; days: FeedDay[]; generating?: boolean }>('feed.list', {}, ['feed.updated'])
  const [generating, setGenerating] = useState(false)
  const [editPrompt, setEditPrompt] = useState(false)
  const { busy, run } = useAction()
  const stream = useModule('feed_stream')

  // Core：feed.updated {change: edition_created …}；mock 另带 status: generating/ready
  useEvents(['feed.updated'], (e) => {
    const p = e.payload || {}
    if (p.status === 'generating') setGenerating(true)
    else if (p.status === 'ready' || p.change === 'edition_created') setGenerating(false)
  })

  const regenerate = () => run('regen', async () => {
    setGenerating(true)
    try { await c.request('feed.regenerate', {}, 240_000); await q.refetch(); toast(t('新一期动态已生成'), { tone: 'ok' }) } finally { setGenerating(false) }
  })

  // 按日期分组（今天、昨天……），同一天的几期合成一组，不分早报 / 午报 / 晚报
  const byId = new Map((q.data?.editions ?? []).map((e) => [e.edition_id, e]))
  const days = (q.data?.days ?? []).map(({ day, edition_ids }) => ({ day, editions: edition_ids.flatMap((id) => byId.get(id) ?? []) }))
  const job = useJob('feed') // job.progress：分阶段进度（定时生成也会推）
  const anyGenerating = generating || (job?.status === 'running') || !!q.data?.generating || q.data?.editions.some((e) => e.status === 'generating')

  // 定位到某条动态（H-04）：搜索结果、主动推送的「那条动态」卡都走 #/feed?unit=…；列表出来后滚到正中、整条闪 2 秒（同聊天定位 #201）
  const { q: route } = useRoute()
  const want = route.get('unit')
  useEffect(() => {
    if (!want || !q.data) return
    const el = document.getElementById('ut-' + want)?.closest('article') as HTMLElement | null
    replaceRoute('feed') // 只定位一次；之后刷新、返回不再反复跳
    if (!el) { toast(t('找不到这条动态了')); return }
    el.scrollIntoView({ block: 'center', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' })
    el.classList.remove('unit-hl'); void el.offsetWidth; el.classList.add('unit-hl')
    window.setTimeout(() => el.classList.remove('unit-hl'), 2000) // 不随 effect 清理：上面 replaceRoute 会让 want 变空、effect 立刻重跑
  }, [want, q.data])

  return (
    <div className="page-inner feed-page">
      <div className="feed-head">
        <h1 className="t-page-title grow">{t('动态')}</h1>
        <button className="btn sm feed-edit" aria-label={t('编辑动态指令')} title={t('编辑动态指令')} onClick={() => setEditPrompt(true)}><Icon name="edit" size={16} /><span>{t('编辑动态指令')}</span></button>
        <button className="btn sm primary feed-refresh" disabled={busy === 'regen' || !!anyGenerating} onClick={regenerate} aria-busy={!!anyGenerating}>
          <span className={anyGenerating ? 'spin-ic' : ''}><Icon name="refresh" size={16} /></span>
          <span className="feed-refresh-label" role="status"><span aria-hidden={!!anyGenerating}>{t('刷新')}</span>
            <span aria-hidden={!anyGenerating}>{job?.status === 'running' ? job.label : t('生成中…')}</span>
          </span>
        </button>
      </div>
      <InstallPhoneHint className="feed-hint" />
      {(q.loading && !q.data) || (anyGenerating && !days.length && !stream && !q.error) ? <Skeleton n={4} grid="units" /> : q.error ? <ErrorState page onRetry={q.refetch} /> :
        days.length === 0 ? (!stream && !anyGenerating && <Onboard onPrompt={() => setEditPrompt(true)} onRetry={regenerate} failed={job?.status === 'failed'} />) :
        days.map(({ day, editions: eds }) => (
          <section key={day} className="edition" aria-label={dayLabel(day)}>
            <div className="edition-head"><h2>{dayLabel(day)}</h2></div>
            <div className="units">
              {eds.flatMap((e) => e.units.map((u) => <Unit key={u.unit_id} u={u} onChange={(nu) => q.setData((d) => d && ({ ...d, editions: d.editions.map((x) => x.edition_id !== e.edition_id ? x : { ...x, units: x.units.map((y) => y.unit_id === nu.unit_id ? nu : y) }) }))}
                onRemove={() => q.setData((d) => d && ({ ...d, editions: d.editions.map((x) => x.edition_id !== e.edition_id ? x : { ...x, units: x.units.filter((y) => y.unit_id !== u.unit_id) }) }))} />))}
            </div>
          </section>
        ))}
      {/* 有无限流的数据就画，不看今天有没有期刊期（空库也一样；和 Android FeedScreen.kt 对齐，台账 A3） */}
      {stream && !(q.loading && !q.data) && !q.error && <Stream hasEditions={days.length > 0}
        empty={!anyGenerating && <Onboard onPrompt={() => setEditPrompt(true)} onRetry={regenerate} failed={job?.status === 'failed'} />} />}
      {editPrompt && <PromptEditor onClose={() => setEditPrompt(false)} />}
    </div>
  )
}

// 无限流（照 Muse「Enable infinite scroll」）：期刊下面接着刷搜集卡（feedstream.next）。离底 800 px 要下一批；
// Core 正在采（busy）3 s 后再要，暂时没有（exhausted）60 s 后再要，Core 备好新一批（feed.updated stream_ready）立刻再要
type StreamState = 'idle' | 'loading' | 'busy' | 'exhausted' | 'error'
function Stream({ hasEditions, empty }: { hasEditions: boolean; empty: ReactNode }) {
  const c = useCore()
  const [units, setUnits] = useState<FeedUnit[]>([])
  const [state, setState] = useState<StreamState>('idle')
  const foot = useRef<HTMLDivElement>(null)
  const fetching = useRef(false)
  const cur = useRef({ units, state })
  cur.current = { units, state }
  const load = useCallback(async () => {
    if (fetching.current) return
    fetching.current = true
    setState('loading')
    try {
      const r = await c.request<{ units: FeedUnit[]; done: null | 'busy' | 'exhausted' }>('feedstream.next', { have: cur.current.units.map((u) => u.unit_id) }, 120_000)
      const have = new Set(cur.current.units.map((u) => u.unit_id))
      const fresh = r.units.filter((u) => !have.has(u.unit_id))
      setUnits((us) => [...us, ...fresh])
      setState(fresh.length ? 'idle' : r.done === 'busy' ? 'busy' : 'exhausted')
    } catch { setState('error') } finally { fetching.current = false }
  }, [c])
  const near = () => { const el = foot.current; return !!el && el.getBoundingClientRect().top < innerHeight + 800 }
  useEffect(() => {
    const el = foot.current
    if (!el) return
    const io = new IntersectionObserver(([en]) => { if (en.isIntersecting && cur.current.state === 'idle') load() }, { rootMargin: '800px 0px' })
    io.observe(el)
    return () => io.disconnect()
  }, [load])
  useEffect(() => {
    if (state === 'idle' && near()) load() // 一批不够填满屏幕：接着要
    if (state !== 'busy' && state !== 'exhausted') return
    const id = window.setTimeout(() => setState('idle'), state === 'busy' ? 3000 : 60_000)
    return () => clearTimeout(id)
  }, [state, units.length, load])
  useEvents(['feed.updated'], (e) => {
    if (e.payload?.change === 'stream_ready' && (cur.current.state === 'busy' || cur.current.state === 'exhausted')) setState('idle')
    if (e.payload?.change === 'unit_deleted') setUnits((us) => us.filter((x) => x.unit_id !== e.payload.unit_id)) // 别的设备删的
  })
  // 排序与调整面板（feedstream.prefs.*）：分隔条右侧「调整」点开，内联展开在分隔条下面；偏好只影响之后的批次
  const [prefsOpen, setPrefsOpen] = useState(false)
  const tuneBtn = useRef<HTMLButtonElement>(null)
  const closePrefs = useCallback(() => { setPrefsOpen(false); tuneBtn.current?.focus() }, []) // Esc 关掉后焦点回到「调整」
  return (
    <section className="stream" aria-label={t('更多动态')}>
      <div className="stream-sep">
        {hasEditions && <span>{t('更多动态')}</span>}
        <button ref={tuneBtn} className={`link-btn xs stream-tune${prefsOpen ? ' on' : ''}`} aria-expanded={prefsOpen} aria-controls="stream-prefs" onClick={() => setPrefsOpen(!prefsOpen)}><Icon name="settings" size={14} />{t('调整')}</button>
      </div>
      {prefsOpen && <div id="stream-prefs"><StreamPrefsPanel onClose={closePrefs} /></div>}
      <div className="units">
        {units.map((u) => <Unit key={u.unit_id} u={u} onChange={(nu) => setUnits((us) => us.map((x) => (x.unit_id === nu.unit_id ? nu : x)))}
          onRemove={() => setUnits((us) => us.filter((x) => x.unit_id !== u.unit_id))} />)}
      </div>
      <div ref={foot} className="stream-foot small muted" aria-live="polite">
        {state === 'loading' && (units.length ? <span className="spin sm" aria-label={t('加载中')} /> : <Skeleton n={2} lines={2} grid="units" />)}
        {state === 'busy' && <p>{t('正在找更多内容…')}</p>}
        {state === 'exhausted' && (hasEditions || units.length > 0 ? <p>{t('暂时没有更多动态')}</p> : empty)}
        {state === 'error' && <button className="btn sm" onClick={() => setState('idle')}><Icon name="retry" size={14} />{t('没加载出来，重试')}</button>}
      </div>
    </section>
  )
}

// 空态：不需要点「生成一期」——Core 的 feed_beat 每分钟看一次、没有就自动开写（feed.list 只读，generating 只反映当前状态），这里只在没在写时出现
function Onboard({ onPrompt, onRetry, failed }: { onPrompt: () => void; onRetry: () => void; failed: boolean }) {
  return (
    <div className="onboard card sq">
      <span className="empty-ic"><Icon name="feed" /></span>
      <h2>{failed ? t('这一期没写出来') : t('还没有动态')}</h2>
      <div className="row">
        {failed && <button className="btn primary sm" onClick={onRetry}><Icon name="retry" size={16} />{t('重试')}</button>}
        <button className={`btn sm${failed ? '' : ' primary'}`} onClick={onPrompt}><Icon name="edit" size={16} />{t('编辑动态指令')}</button>
      </div>
    </div>
  )
}

// 旧 Core 给 like/love/dislike：按表情显示
const feedEmoji = (r?: string | null): string | null => (r ? ({ like: '👍', love: '❤️', dislike: '👎' } as Record<string, string>)[r] ?? r : null)

// 停留可见（≥60% 可见 1.5 s）的单元合批上报 seen：800 ms 内到的合成一次请求
let seenQueue: string[] = []
let seenTimer: number | undefined
const reportSeen = (c: ReturnType<typeof useCore>, id: string) => {
  if (!seenQueue.includes(id)) seenQueue.push(id)
  clearTimeout(seenTimer)
  seenTimer = window.setTimeout(() => { const ids = seenQueue; seenQueue = []; c.request('feed.units.seen', { unit_ids: ids, dwell_ms: 1500 }).catch(() => { seenQueue.push(...ids) }) }, 800)
}

// 做好的结果同步来的那条（origin=output）卡上要不要打「做好的结果」标签：等用户定，先不显示
const SHOW_OUTPUT_TAG = false

export function Unit({ u, onChange, onRemove }: { u: FeedUnit; onChange: (u: FeedUnit) => void; onRemove: () => void }) {
  const c = useCore()
  const ref = useRef<HTMLElement>(null)
  const [detail, setDetail] = useState(false)
  const [pop, setPop] = useState<string | null>(null)
  const { busy, run } = useAction()
  useEffect(() => {
    if (u.seen || !ref.current) return
    let t: number | undefined
    const io = new IntersectionObserver(([en]) => {
      clearTimeout(t)
      if (en.intersectionRatio >= 0.6) t = window.setTimeout(() => { io.disconnect(); reportSeen(c, u.unit_id) }, 1500)
    }, { threshold: 0.6 })
    io.observe(ref.current)
    return () => { io.disconnect(); clearTimeout(t) }
  }, [u.unit_id, u.seen, c])

  // 卡片表情（与聊天消息同一套，照 Telegram 频道帖子下的表情反应）：点完 Core 用模型解读这个表情，回一句回执显示在卡底（feed.reaction_read）
  const [picker, setPicker] = useState<{ kind: 'quick' | 'full'; at: Rect } | null>(null)
  const [receipt, setReceipt] = useState<string | null>(null)
  const cur = feedEmoji(u.reaction)
  const reactionSeq = useRef(0)
  const react = (picked: string) => {
    const seq = ++reactionSeq.current
    setPicker(null)
    const next = nextReaction(cur, picked)
    const before = u.reaction
    onChange({ ...u, reaction: next })
    setPop(next); setTimeout(() => setPop(null), 400)
    setReceipt(null)
    c.request<{ reaction: string | null; reading?: { receipt?: string } }>('feed.unit.reaction', { unit_id: u.unit_id, reaction: next }, 20_000)
      .then((r) => { if (reactionSeq.current === seq && r?.reading?.receipt) { setReceipt(r.reading.receipt); window.setTimeout(() => setReceipt((x) => (x === r.reading!.receipt ? null : x)), 6000) } })
      .catch((e) => { if (reactionSeq.current !== seq) return; onChange({ ...u, reaction: before }); toast(userMessage(e), { tone: 'bad' }) })
  }
  const discuss = () => run('d', async () => {
    const r = await c.request<{ session_id: string }>('feed.unit.discuss', { unit_id: u.unit_id })
    setDetail(false)
    transition(() => go('chat', { s: r.session_id }))
  })
  const lead = displayTitle(unitSummary(u))
  const title = displayTitle(stripCites(u.title)) || lead || t('动态')
  const [summary = ''] = detailPoints(title, '', [lead])
  const points = detailPoints(title, lead, u.points ?? []).filter((point) => phrase(point) !== phrase(summary))
  const source = (u.source_names ?? []).map(displaySource).filter(Boolean).join(' · ')
  const tags: CardTag[] = [
    ...(u.act_by ? [{ label: t('{0} 前', actByText(u.act_by)), tone: 'warn' as const, icon: 'clock' }] : []),
    ...(SHOW_OUTPUT_TAG && u.origin === 'output' ? [{ label: t('做好的结果'), tone: 'neutral' as const }] : []),
    ...[...new Set(unitTags(u).map((tag) => displayTitle(stripCites(tag))).filter(Boolean))].map((label) => ({ label })),
    ...(u.origin === 'gen' ? [{ label: t('AI 生成'), tone: 'ai' as const, icon: 'sparkle' }] : []),
  ]
  const reactBtns = (
    <>
      {cur && <button className={`react-chip ${pop === cur ? 'pop' : ''}`} aria-pressed="true" onClick={() => react(cur)} aria-label={t('取消心情{0}', cur)} title={t('取消心情{0}', cur)}>{cur}</button>}
      <button className="icon-btn react" aria-label={t('留下心情')} title={t('留下心情')} aria-haspopup="dialog" aria-expanded={!!picker}
        onClick={(ev) => setPicker(picker ? null : { kind: 'quick', at: rectOf((ev.currentTarget as HTMLElement).getBoundingClientRect()) })}><Icon name="emoji" /></button>
    </>
  )
  // 删除（feed.unit.delete）：同聊天里删卡片，⋯ 菜单最后一项、先确认、不带撤销；老 Core 不带 deletable 就不出
  const [asking, setAsking] = useState(false)
  const remove = () => run('del', async () => {
    setAsking(false)
    try { await c.request('feed.unit.delete', { unit_id: u.unit_id }); setDetail(false); onRemove() } catch { toast(t('没能删除，稍后再试'), { tone: 'bad' }) }
  })
  const moreMenu = u.deletable && <Menu fixed label={t('更多')} items={[{ label: t('删除'), danger: true, onSelect: () => setAsking(true) }]} />
  const discussBtn = <button className="btn sm" aria-label={t('讨论')} disabled={busy === 'd'} onClick={discuss}>{busy === 'd' ? <span className="spin sm" /> : <Icon name="discuss" size={14} />}{t('讨论')}</button>
  return (
    <>
      <FeedCard cardRef={ref} id={'ut-' + u.unit_id} title={title} summary={summary} tags={tags} unread={!u.seen} source={source}
        media={u.attachment && <FeedMedia a={u.attachment} title={title} url={u.sources?.[0]?.url} />}
        onOpen={() => setDetail(true)}
        footer={<>{reactBtns}<FeedOutputActions u={u} /><span className="fcard-end">{discussBtn}{moreMenu}</span></>}>
        {points.length > 0 && <ul className="feed-points">{points.map((point) => <li key={point}>{point}</li>)}</ul>}
        {receipt && <div className="react-receipt" role="status"><span>{cur} {receipt}</span><button className="link-btn xs" onClick={() => { setReceipt(null); if (cur) react(cur) }}>{t('撤销')}</button></div>}
        {picker?.kind === 'quick' && <Floating at={picker.at} side="top" align="start" onClose={() => setPicker(null)} className="pill">
          <QuickReactions current={cur} onPick={react} onMore={(r) => setPicker({ kind: 'full', at: rectOf(r) })} /></Floating>}
        {picker?.kind === 'full' && <Floating at={picker.at} side="top" align="start" onClose={() => setPicker(null)} className="pop"><FullPicker current={cur} onPick={react} /></Floating>}
      </FeedCard>
      {detail && <UnitDetail u={u} title={title} summary={summary} points={points} tags={tags} onClose={() => setDetail(false)} footer={<>{reactBtns}<FeedOutputActions u={u} /><span className="fcard-end">{discussBtn}{moreMenu}</span></>} />}
      {asking && <DeleteUnit output={!!u.card} busy={busy === 'del'} onClose={() => setAsking(false)} onConfirm={remove} />}
    </>
  )
}

/** 删除确认（同聊天 MessageActions 的 DeleteConfirm）：做好的结果那条说明产物和原消息还在 */
function DeleteUnit({ output, busy, onClose, onConfirm }: { output: boolean; busy: boolean; onClose: () => void; onConfirm: () => void }) {
  const { name } = useIdentity()
  return (
    <Dialog title={t('删除这条动态？')} onClose={onClose}>
      <p className="t-body">{output ? t('只从动态里删掉这一条，做好的文件和聊天里的那条消息都还在。') : t('所有设备上都不再显示，{0} 也不会再把它写回来。', name)}</p>
      <div className="row" style={{ justifyContent: 'flex-end' }}>
        <button className="btn" onClick={onClose}>{t('取消')}</button>
        <button className="btn danger" disabled={busy} onClick={onConfirm}>{t('删除')}</button>
      </div>
    </Dialog>
  )
}

const phrase = (s: string) => s.replace(/[。.;；、]+$/, '').trimEnd()

/** 要点以完整标题或结论起头时，只略去分隔符前的原句，留下后面的新信息。 */
export function detailPoints(title: string, summary: string, points: string[]) {
  const headings = [title, summary].map(phrase).filter(Boolean).sort((a, b) => b.length - a.length)
  const seen = new Set(headings)
  const out: string[] = []
  for (const raw of points) {
    let point = displayTitle(stripCites(raw))
    if (seen.has(phrase(point))) continue
    for (const heading of headings) {
      if (!point.startsWith(heading)) continue
      const tail = point.slice(heading.length)
      if (!/^(?:[，：；。]|[,:;.]\s)/.test(tail)) continue
      point = tail.slice(1).trim()
      break
    }
    const key = phrase(point)
    if (!key || seen.has(key)) continue
    seen.add(key)
    out.push(point)
  }
  return out
}

// 搜集卡的正文由摘要和要点拼成，不重复排一遍。期刊有独立正文，旧帖直接读全文。
export function UnitDetail({ u, title, summary, points, tags, footer, onClose }: { u: FeedUnit; title: string; summary: string; points: string[]; tags: CardTag[]; footer: ReactNode; onClose: () => void }) {
  const host = (url: string) => { try { return new URL(url, location.href).hostname.replace(/^www\./, '') } catch { return url } }
  const layered = hasCardLayer(u)
  const body = stripCites(u.body)
  const why = displaySource(stripCites(u.why_did_i_see_this))
  const sources = (u.sources ?? []).map((s) => ({ ...s, title: displaySource(stripCites(s.title)) })).filter((s) => s.title || s.url)
  return (
    <Dialog title={title} onClose={onClose} variant="unit-detail">
      {tags.length > 0 && <div className="fcard-tags wrap">{tags.map((g, i) => <span key={i} className={`chip ${g.tone ?? 'neutral'}`}>{g.icon && <Icon name={g.icon} size={12} />}<span className="chip-t">{g.title ?? g.label}</span></span>)}</div>}
      {u.attachment && <FeedMedia a={u.attachment} title={title} url={u.sources?.[0]?.url} />}
      {layered && <>
        {summary && <p className="ud-lead">{summary}</p>}
        {points.length > 0 && <ul className="ud-points">{points.map((x, i) => <li key={i}>{x}</li>)}</ul>}
      </>}
      {body && (!layered || (u.origin !== 'harvest' && ![title, summary, u.summary].some((text) => phrase(body) === phrase(text || '')))) &&
        <div className="ud-body md" dangerouslySetInnerHTML={{ __html: md(body) }} />}
      {(sources.length > 0 || why) && (
        <details className="ud-sec" open>
          <summary>{sources.length ? t('来源') : t('详情')}</summary>
          {sources.length > 0 && <ul className="ud-src">
            {sources.map((s, i) => <li key={i}>{s.url
              ? <a href={s.url} target="_blank" rel="noopener noreferrer"><span className="ud-src-t">{s.title || host(s.url)}</span>{s.title && s.title !== host(s.url) && <span className="ud-src-h">{host(s.url)}</span>}<Icon name="ext" size={16} /></a>
              : <span className="ud-src-plain"><span className="ud-src-t">{s.title}</span></span>}</li>)}
          </ul>}
          {why && <p className="ud-why">{why}</p>}
        </details>
      )}
      <footer className="ud-foot">{footer}</footer>
    </Dialog>
  )
}

function PromptEditor({ onClose }: { onClose: () => void }) {
  const c = useCore()
  const q = useQuery<{ prompts: { name: string; prompt: string }[] }>('feed.prompt.get')
  const [drafts, setDrafts] = useState<Record<string, string>>({})
  const [newPrompt, setNewPrompt] = useState('')
  const { busy, run } = useAction()
  const prompts = q.data?.prompts ?? []
  const changed = prompts.length ? prompts.some((p) => drafts[p.name] != null && drafts[p.name] !== p.prompt) : !!newPrompt.trim()
  const save = () => run('save', async () => {
    if (prompts.length === 0) await c.request('feed.prompt.update', { prompt: newPrompt })
    for (const p of prompts) if (drafts[p.name] != null && drafts[p.name] !== p.prompt) await c.request('feed.prompt.update', { name: p.name, prompt: drafts[p.name] })
    void q.refetch()
    onClose()
  }, t('动态指令已保存'))
  return (
    <Dialog title={t('动态指令')} onClose={onClose}>
      {q.loading && !q.data ? <Loading /> : q.error && !q.data ? <ErrorState compact onRetry={q.refetch} /> : prompts.length === 0
        ? <textarea autoFocus aria-label={t('动态指令')} className="textarea sq" value={newPrompt} onChange={(e) => setNewPrompt(e.target.value)} placeholder={t('例如：每日科技新闻、晨间简报……')} />
        : prompts.map((p) => (
          <div key={p.name} style={{ marginBottom: 12 }}>
            {prompts.length > 1 && <label className="label">{p.name}</label>}
            <textarea aria-label={prompts.length > 1 ? p.name : t('动态指令')} className="textarea sq" value={drafts[p.name] ?? p.prompt} onChange={(e) => setDrafts({ ...drafts, [p.name]: e.target.value })} />
          </div>
        ))}
      <Mentions />
      <div className="row" style={{ justifyContent: 'flex-end', marginTop: 12 }}>
        <button className="btn" onClick={onClose}>{t('取消')}</button>
        <button className="btn primary" disabled={!q.data || !changed || busy === 'save'} onClick={save}>{t('保存')}</button>
      </div>
    </Dialog>
  )
}

// 「你在聊天里说过」（照 Threads「Your Algo」已应用偏好列表）：Core 从主聊天里提取的偏好，每条可删；原话只在这里给自己看
type Mention = { mention_id: string; kind: 'interest' | 'avoid' | 'temporary' | 'watch'; what: string; quote: string; until: number | null }
function Mentions() {
  const c = useCore()
  const q = useQuery<{ mentions: Mention[] }>('feed.mentions.list', {}, ['feed.updated'])
  const [gone, setGone] = useState<Set<string>>(new Set())
  const label = { interest: t('多看'), avoid: t('少看'), temporary: t('这阵子'), watch: t('盯着') }
  const left = (ms: number | null) => (ms ? t('还剩 {0} 天', Math.max(1, Math.ceil((ms - Date.now()) / 86_400_000))) : '')
  const del = (m: Mention) => {
    setGone((g) => new Set(g).add(m.mention_id))
    c.request('feed.mentions.delete', { mention_id: m.mention_id }).catch((e) => { setGone((g) => { const n = new Set(g); n.delete(m.mention_id); return n }); toast(userMessage(e), { tone: 'bad' }) })
  }
  const list = (q.data?.mentions ?? []).filter((m) => !gone.has(m.mention_id))
  if (q.data && !list.length) return null
  return (
    <section className="mentions" aria-label={t('你在聊天里说过')}>
      <h3 className="t-section">{t('你在聊天里说过')}</h3>
      {q.loading && !q.data ? <Skeleton n={2} lines={1} /> : q.error && !q.data ? <ErrorState compact onRetry={q.refetch} /> : <ul className="mention-list">{list.map((m) => (
          <li key={m.mention_id}>
            <div className="grow">
              <div className="row"><span className="chip accent">{label[m.kind]}</span><span className="m-what">{m.what}</span>{m.until && <span className="xs tertiary">{left(m.until)}</span>}</div>
              {m.quote && m.quote !== m.what && <div className="xs tertiary m-quote">{t('「{0}」', m.quote)}</div>}
            </div>
            <button className="icon-btn" aria-label={t('删掉这条：{0}', m.what)} title={t('删掉')} onClick={() => del(m)}><Icon name="close" size={16} /></button>
          </li>))}</ul>}
    </section>
  )
}
