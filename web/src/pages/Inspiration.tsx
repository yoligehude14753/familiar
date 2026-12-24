// 灵感整页（Figma「10c 灵感选项卡」；11-12 用户定：不占侧栏 / 底栏，从主聊天悬浮按钮、深链、点子详情进，左上返回键回进来之前那一页）：#/inspiration 整页列表（常驻搜索、按分类分区的卡片），
// ?i=<id> 详情二级页（返回键 + 居中标题，同点子详情）。公开预览 #/inspiration-public 是未登录的整页版本，登录后带 intent 回到 #/inspiration。
// 「直接用」在列表卡片（含搜索结果）和详情页是同一个动作（11-11 用户定：想用就能直接用，不用先进二级页）：开一个旁聊、带着这条灵感发出第一条
// 「看演示」播放录屏；开发者模式的「运行演示」用示例材料真的跑一遍，默认关。验收（inspiration.demo.verify）不在端上，只走制作灵感包的工具。
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { userMessage } from '../lib/errors'
import { createPortal } from 'react-dom'
import { useCore, useQuery, useRoute, useConn, useEvents, go, replaceRoute } from '../lib/core'
import { router } from '../lib/router'
import { DRAFT } from '../lib/chat'
import { useChatStore } from '../App'
import { startSide } from './Chat'
import { closeInspiration, closeInspirationDetail, openInspirationDetail, openVisibility, restoreInspirationScroll, startInspiration } from '../lib/inspirationNav'
import { InspirationVisibility } from './InspirationVisibility'
import { canOfferRunDemo, categoryLabel, inspirationCard, inspirationMark, inspirationPreview, inspirationUseText, isActiveRun, newRunRequestId, resumableRun, runRequestKey, showRunDemo, type CatalogEntry, type CatalogResult, type DetailResult, type Fixture, type InspirationRunData, type Prepared, type Readiness } from '../lib/inspiration'
import { InspirationBrowser } from '../components/InspirationBrowser'
import { DemoPreview, type DemoMedia } from '../components/inspiration/DemoPreview'
import { InspirationRun, type RunView } from '../components/InspirationRun'
import { Dialog, ErrorState, Loading, toast } from '../components/ui'
import { Icon } from '../components/Icon'
import { locale, t } from '../lib/i18n'
import { openArtifact } from '../lib/artifactNav'
import { usePoll } from '../lib/poll'

const emptyRun = (title: string, phase: RunView['phase']): RunView => ({ title, phase, materials: [], restrictions: [], blockers: [], outputs: [] })
const materials = (f?: Fixture | null) => (f?.files ?? []).map(m => ({ name: m.path.split('/').pop() ?? m.path, description: [m.source, m.license].filter(Boolean).join(' · ') }))
function mapRun(run: InspirationRunData, entry: CatalogEntry, fixture?: Fixture | null): RunView {
  const phases: Record<InspirationRunData['status'], RunView['phase']> = { queued: 'running', running: 'running', needs_user: 'intervention', succeeded: 'succeeded', failed: 'failed', cancelled: 'cancelled' }
  return { title: entry.name, phase: run.blockers.length ? 'blocked' : phases[run.status], materials: materials(fixture), prompt: fixture?.prompt, restrictions: fixture?.restrictions ?? [], blockers: run.blockers.map(b => ({ label: b.message, detail: b.setup })), cost: fixture?.cost_note, error: run.error ? t('任务未能完成，请在任务聊天中查看原因。') : undefined, outputs: run.outputs.map(o => ({ name: o.title, onOpen: () => openArtifact(o.artifact_id, { title: o.title }) })), canCancel: !!run.session_id && isActiveRun(run), canContinue: !!run.session_id }
}

type DemoState = { entry: CatalogEntry; fixture?: Fixture | null; run: InspirationRunData | null; view: RunView }
type PreviewState = ReturnType<typeof inspirationPreview>
// 快速切换录屏或进入详情时，较早的请求不能在新页面上弹出。
function useRecordingPreview(focusId: string | null, setPreview: (value: PreviewState) => void, read: (id: string) => Promise<DetailResult>) {
  const latest = useRef(0)
  useLayoutEffect(() => () => { ++latest.current }, [focusId])
  return async (id: string) => {
    const version = ++latest.current
    try {
      const preview = inspirationPreview(await read(id))
      if (version !== latest.current) return
      if (preview) setPreview(preview)
      else toast(t('实际运行录屏待补'))
    } catch (e) { if (version === latest.current) toast(userMessage(e), { tone: 'bad' }) }
  }
}

/** ?p=visibility 是「显示哪些」子页（原在 设置 › 管理），其余是列表 / 详情 */
export function Inspiration() {
  const { q } = useRoute()
  const [search, setSearch] = useState('')
  return q.get('p') === 'visibility' ? <InspirationVisibility /> : <InspirationPage search={search} setSearch={setSearch} />
}

function InspirationPage({ search, setSearch }: { search: string; setSearch: (value: string) => void }) {
  const core = useCore()
  const store = useChatStore()
  const conn = useConn()
  const { q } = useRoute()
  const catalogId = q.get('i')
  const intent = q.get('intent')
  const catalog = useQuery<CatalogResult>('inspiration.list', {}, ['inspiration.updated'])
  const [detail, setDetail] = useState<DetailResult | null>(null)
  const [detailError, setDetailError] = useState<string | null>(null)
  const [demo, setDemo] = useState<DemoState | null>(null)
  const [demoReady, setDemoReady] = useState<{ id: string; ready: boolean } | null>(null) // 详情里的就绪检查：通过才出「运行演示」
  const [busyId, setBusyId] = useState<string | null>(null)
  const [startingId, setStartingId] = useState<string | null>(null) // 哪一条的「直接用」正在准备：那颗按钮转圈
  const mutating = useRef(false)
  const loadVersion = useRef(0)
  const demoVersion = useRef(0)
  const handledIntent = useRef('')
  const [preview, setPreview] = useState<PreviewState>(null)
  useEffect(() => { const close = () => setPreview(null); window.addEventListener('pam:demo-preview', close); return () => window.removeEventListener('pam:demo-preview', close) }, [])
  const online = conn.state === 'connected' || conn.state === 'local'
  const loadDetail = useCallback(async (id: string) => {
    const version = ++loadVersion.current
    setDetailError(null); setDetail(d => d?.entry.id === id ? d : null)
    try {
      const d = await core.request<DetailResult>('inspiration.get', { catalog_id: id })
      if (version !== loadVersion.current) return d
      setDetail(d)
      return d
    } catch (e) { if (version === loadVersion.current) setDetailError(userMessage(e)); return null }
  }, [core])
  useEffect(() => {
    if (online && catalogId) loadDetail(catalogId)
    else { ++loadVersion.current; setDetail(null); setDetailError(null) }
    return () => { ++loadVersion.current }
  }, [catalogId, online, loadDetail])
  const busy = async (entry: CatalogEntry, f: () => Promise<void>) => {
    if (mutating.current) return
    mutating.current = true; setBusyId(entry.id)
    try { await f() } catch (e) { toast(userMessage(e), { tone: 'bad' }) }
    finally { mutating.current = false; setBusyId(null) }
  }
  const mutate = (entry: CatalogEntry, method: string, params: Record<string, unknown> = {}) => busy(entry, async () => {
    await core.request(method, { catalog_id: entry.id, ...params })
    await catalog.refetch()
    if (catalogId === entry.id) await loadDetail(entry.id)
    toast(method === 'inspiration.add' ? t('已加入我的灵感') : t('灵感状态已保存'))
  })
  // 「移除」：去掉添加记录，没改过的技能文件一起删；改过的留在技能里（Core inspiration.remove）。可再添加，不弹确认
  const remove = (entry: CatalogEntry) => busy(entry, async () => {
    const origin = router.getLocation()
    const r = await core.request<{ kept_files?: boolean }>('inspiration.remove', { catalog_id: entry.id })
    await catalog.refetch()
    if (router.getLocation() === origin) {
      if (entry.delisted) closeInspirationDetail()
      else if (catalogId === entry.id) await loadDetail(entry.id)
    }
    toast(r.kept_files ? t('已移除。你改过的技能文件留在了技能里') : t('已移除'))
  })
  const startUse = (entry: CatalogEntry) => busy(entry, async () => {
    setStartingId(entry.id)
    try { await startInspiration(core, entry, DRAFT, inspirationUseText(entry.name), (text, ids) => startSide(store, text, [], ids)) }
    finally { setStartingId(null) }
  })
  const prepare = async (entry: CatalogEntry, fresh = false) => {
    if (mutating.current) return
    const version = ++demoVersion.current
    mutating.current = true; setBusyId(entry.id)
    setDemo({ entry, run: null, view: emptyRun(entry.name, 'preparing') })
    try {
      const current = await core.request<DetailResult>('inspiration.get', { catalog_id: entry.id })
      if (version !== demoVersion.current) return
      const activeRun = resumableRun(current.runs)
      if (activeRun) {
        setDemo({ entry, fixture: current.fixture, run: activeRun, view: mapRun(activeRun, entry, current.fixture) })
        return
      }
      if (fresh) sessionStorage.removeItem(runRequestKey(core.session.owner_id, entry))
      const p = await core.request<Prepared>('inspiration.demo.prepare', { catalog_id: entry.id })
      if (version !== demoVersion.current) return
      const blockers = p.readiness.blockers.map(b => ({ label: b.message, detail: b.setup }))
      const ready = p.readiness.ready && !!p.fixture
      if (!ready && !blockers.length) blockers.push({ label: t('示例材料尚未就绪'), detail: undefined })
      const view: RunView = { ...emptyRun(entry.name, ready ? 'preparing' : 'blocked'), materials: materials(p.fixture), prompt: p.fixture?.prompt, restrictions: p.fixture?.restrictions ?? [], blockers, cost: p.fixture?.cost_note }
      setDemo({ entry, fixture: p.fixture, run: null, view })
      if (!ready) return
      // 用户点运行就是同意：材料就绪后直接开始，不再停在确认页。同一次尝试复用幂等键，响应丢了重来也不会跑两遍
      const key = runRequestKey(core.session.owner_id, entry)
      let requestId = sessionStorage.getItem(key)
      if (!requestId) { requestId = newRunRequestId(); sessionStorage.setItem(key, requestId) }
      const { run } = await core.request<{ run: InspirationRunData; reused: boolean }>('inspiration.demo.run', { catalog_id: entry.id, request_id: requestId })
      if (version === demoVersion.current) setDemo({ entry, fixture: p.fixture, run, view: mapRun(run, entry, p.fixture) })
    } catch (e) { if (version === demoVersion.current) setDemo({ entry, run: null, view: { ...emptyRun(entry.name, 'failed'), error: userMessage(e) } }) }
    finally { mutating.current = false; setBusyId(null) }
  }
  const show = useRecordingPreview(catalogId, setPreview, id => core.request<DetailResult>('inspiration.get', { catalog_id: id }))
  // 登录后带回的意图：看录屏和运行演示分别判断，不互相替代。
  useEffect(() => {
    if (!intent) { handledIntent.current = ''; return }
    if (!detail || detail.entry.id !== catalogId) return
    const key = `${catalogId}:${intent}`
    if (handledIntent.current === key) return
    handledIntent.current = key
    replaceRoute('inspiration', { i: catalogId ?? undefined })
    if (intent === 'add') mutate(detail.entry, 'inspiration.add')
    else if (intent === 'use') startUse(detail.entry)
    else if (intent === 'run' && canOfferRunDemo(detail.entry)) prepare(detail.entry, true)
    else if (intent === 'show') setPreview(inspirationPreview(detail))
  }, [detail, intent, catalogId])
  const runId = demo?.run?.run_id
  const active = demo?.run && isActiveRun(demo.run)
  const refreshRun = useCallback(async () => {
    if (!runId) return
    try {
      const { run } = await core.request<{ run: InspirationRunData }>('inspiration.demo.get', { run_id: runId })
      setDemo(d => d?.run?.run_id === runId ? { ...d, run, view: mapRun(run, d.entry, d.fixture) } : d)
    } catch (e) { setDemo(d => d?.run?.run_id === runId ? { ...d, view: { ...d.view, error: userMessage(e) } } : d) }
  }, [core, runId])
  useEffect(() => { if (active && online) void refreshRun() }, [active, online, refreshRun]) // 换了任务 / 回到这一页：先问一次
  usePoll(refreshRun, 3000, !!active && online)
  useEvents(['inspiration.run_updated', 'artifacts.updated', 'approval.decided'], e => {
    if (runId && (e.event !== 'inspiration.run_updated' || (e.payload as { run_id?: string })?.run_id === runId)) refreshRun()
  })
  const cancel = async () => {
    if (!demo?.run?.session_id || mutating.current) return
    mutating.current = true; setBusyId(demo.entry.id)
    try { await core.request('chat.cancel', { session_id: demo.run.session_id }); await refreshRun() }
    catch (e) { toast(userMessage(e), { tone: 'bad' }) }
    finally { mutating.current = false; setBusyId(null) }
  }
  // 设置里的「运行演示」开关改了：详情里的 actions.run_demo 立刻跟着变（Core 发 inspiration.updated{change:'demo_run'}）；关掉时运行面板一起收起
  useEvents(['inspiration.updated'], e => {
    if ((e.payload as { change?: string })?.change !== 'demo_run') return
    if (catalogId) void loadDetail(catalogId)
  })
  const canRun = detail?.entry.id === catalogId && canOfferRunDemo(detail?.entry)
  useEffect(() => {
    if (!canRun || !catalogId || !online) { setDemoReady(null); return }
    let alive = true
    core.request<Readiness>('inspiration.readiness', { catalog_id: catalogId })
      .then(r => { if (alive) setDemoReady({ id: catalogId, ready: r.ready }) })
      .catch(() => { if (alive) setDemoReady({ id: catalogId, ready: false }) })
    return () => { alive = false }
  }, [canRun, catalogId, online, core])
  useEffect(() => { if (!canRun && demo) { ++demoVersion.current; setDemo(null) } }, [canRun])
  const entryById = (id: string) => catalog.data?.entries.find(e => e.id === id)
  const withEntry = (f: (e: CatalogEntry) => void) => (id: string) => { const entry = entryById(id); if (entry) f(entry) }
  useLayoutEffect(() => { if (catalogId) { const el = document.getElementById('page'); if (el) el.scrollTop = 0 } }, [catalogId])
  useLayoutEffect(() => { if (!catalogId && catalog.data) restoreInspirationScroll() }, [catalogId, catalog.data])
  // 演示预览、运行面板是弹层，挂到 body：.page 有 view-transition-name / 进场动画，自成层叠上下文，留在里面会被顶部栏盖住
  const overlays = createPortal(<>
    {preview && <DemoPreview name={preview.name} media={preview.media} onClose={() => setPreview(null)} />}
    {demo && <InspirationRun view={demo.view} busy={!!busyId} onClose={() => { ++demoVersion.current; setDemo(null) }} onRefresh={() => prepare(demo.entry, !!demo.run && !isActiveRun(demo.run))} onCancel={cancel} onChat={() => { if (demo.run?.session_id) go('chat', { s: demo.run.session_id }) }} />}
  </>, document.body)
  if (catalogId) {
    const ready = detail?.entry.id === catalogId
    const recording = ready ? inspirationPreview(detail) : null
    return <div className="page-inner insp-detail-page">
      <header className="cn-head content-col">
        <button className="set-back" onClick={closeInspirationDetail} aria-label={t('返回')} title={t('返回')}><Icon name="back" /></button>
        <h1 className="t-card-title ellipsis" title={detail?.entry.name}>{ready ? detail.entry.name : t('灵感详情')}</h1>
        <span aria-hidden="true" />
      </header>
      <div className="content-col insp-detail-body">
        {detailError ? <ErrorState text={detailError} onRetry={() => loadDetail(catalogId)} /> : !ready ? <Loading /> : <>
          <DetailContent detail={detail} media={recording?.media} busy={!!busyId} starting={startingId === detail.entry.id} onUse={() => startUse(detail.entry)} onDemo={() => setPreview(recording)} onRun={showRunDemo(detail.entry, demoReady?.id === catalogId ? demoReady.ready : undefined) ? () => prepare(detail.entry) : undefined} onRemove={detail.entry.adoption ? () => remove(detail.entry) : undefined} />
          {canRun && detail.runs.length > 0 && <div className="insp-detail-runs">{detail.runs.map(run => <button className="link-btn t-caption" key={run.run_id} onClick={() => setDemo({ entry: detail.entry, fixture: detail.fixture, run, view: mapRun(run, detail.entry, detail.fixture) })}>{t('查看运行记录')} · {new Date(run.created_at).toLocaleString(locale)}</button>)}</div>}
        </>}
      </div>
      {overlays}
    </div>
  }
  return <div className="page-inner insp-list-page">
    <div className="content-col insp-page">
      <div className="cn-head">
        <button className="set-back" onClick={closeInspiration} aria-label={t('返回')} title={t('返回')}><Icon name="back" /></button>
        <h1 className="t-card-title">{t('灵感')}</h1>
        <button className="icon-btn" onClick={openVisibility} aria-label={t('显示哪些灵感')} title={t('显示哪些灵感')}><Icon name="eye" /></button>
      </div>
      <InspirationBrowser entries={(catalog.data?.entries ?? []).map(inspirationCard)} loading={catalog.loading && !catalog.data} error={catalog.error} onRetry={catalog.refetch} onDetail={openInspirationDetail} onUse={withEntry(startUse)} onDemo={show} startingId={startingId} search={search} onSearchChange={setSearch} />
    </div>
    {overlays}
  </div>
}

/** 详情的名称由页头或弹窗标题展示。历史示意录屏保留标记，运行演示仅在示例材料就绪时可用。
 * 「直接用」会顺带添加/启用这条灵感（readyForChat），所以不再单独放添加、停用；需要准备的东西压成一行灰字，缺的由 Familiar 在开出来的旁聊里说 */
function DetailContent({ detail, media, busy, starting, onUse, onDemo, onRun, onRemove }: { detail: DetailResult; media?: DemoMedia; busy: boolean; starting?: boolean; onUse: () => void; onDemo: () => void; onRun?: () => void; onRemove?: () => void }) {
  const e = detail.entry
  const illustrative = detail.media?.recording_kind === 'illustrative'
  const iconUrl = e.media?.icon || e.media?.poster
  const needs = (detail.prerequisites ?? []).filter(p => p.required).map(p => p.description)
  return <article className="insp-detail">
    {media && <figure className="insp-detail-media">
      {media.kind === 'gif' ? <img src={media.url} alt={t('{0} · 演示录屏', e.name)} /> : <video src={media.url} muted playsInline autoPlay loop />}
      {illustrative && <figcaption className="chip">{t('示意')}</figcaption>}
    </figure>}
    <div className="insp-detail-head">
      {iconUrl ? <img className="insp-card-icon" src={iconUrl} alt="" /> : <span className="insp-card-icon insp-card-icon-fallback" aria-hidden="true"><Icon name="inspiration" size={24} /></span>}
      <div>
        <p className="t-body insp-detail-desc">{e.intro || e.summary}</p>
        <div className="t-caption insp-detail-meta">{[categoryLabel(e.market_category), inspirationMark(e)].filter(Boolean).join(' · ')}</div>
      </div>
    </div>
    {needs.length > 0 && <p className="t-caption insp-detail-need">{t('需要：{0}', needs.join(t('；')))}</p>}
    {e.delisted ? <p className="t-caption insp-detail-need">{t('这条灵感已从灵感库下架。你加过的这份照常能用，不想要了可以移除。')}</p>
      : e.adoption?.modified && <p className="t-caption insp-detail-need">{t('这条灵感的技能文件改过，灵感库出新版时不会自动升级，照改过的用。')}</p>}
    <div className="insp-detail-actions">
      <button className="btn primary" disabled={busy} aria-busy={starting || undefined} onClick={onUse}>{starting && <span className="spin xs" aria-hidden="true" />}{t('直接用')}</button>
      {media && <button className="btn" disabled={busy} onClick={onDemo}><Icon name="play" size={16} />{t('看演示')}</button>}
      {onRun && <button className="btn" disabled={busy} onClick={onRun}>{t('运行演示')}</button>}
      {onRemove && <button className="btn ghost" disabled={busy} onClick={onRemove}>{t('移除')}</button>}
    </div>
  </article>
}

export function PublicInspiration({ onLogin }: { onLogin: (intent: string, id: string) => void }) {
  const [entries, setEntries] = useState<CatalogEntry[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const focusId = useRoute().q.get('i')
  const [detail, setDetail] = useState<DetailResult | null>(null)
  const [detailError, setDetailError] = useState<string | null>(null)
  const [preview, setPreview] = useState<PreviewState>(null)
  const readDetail = useCallback(async (id: string, signal?: AbortSignal): Promise<DetailResult> => {
    const response = await fetch(`/v1/inspiration/catalog/${encodeURIComponent(id)}`, { credentials: 'omit', signal })
    if (!response.ok) throw new Error(t('公开灵感暂时无法读取'))
    return { ...await response.json(), runs: [] }
  }, [])
  useEffect(() => {
    setDetail(null); setDetailError(null)
    if (!focusId) return
    const controller = new AbortController()
    readDetail(focusId, controller.signal).then(setDetail).catch(() => { if (!controller.signal.aborted) setDetailError(t('公开灵感暂时无法读取')) })
    return () => controller.abort()
  }, [focusId, readDetail])
  const show = useRecordingPreview(focusId, setPreview, readDetail)
  const load = useCallback(() => {
    setLoading(true)
    fetch('/v1/inspiration/catalog', { credentials: 'omit' }).then(async r => { if (!r.ok) throw new Error(t('公开灵感暂时无法读取')); return r.json() as Promise<CatalogResult> }).then(r => { setEntries(r.entries); setError(null) }).catch(() => setError(t('公开灵感暂时无法读取'))).finally(() => setLoading(false))
  }, [])
  useEffect(load, [load])
  const recording = detail && detail.entry.id === focusId ? inspirationPreview(detail) : null
  const closeDetail = () => {
    // 切页也会触发浮层关闭，不能把「直接用」的登录跳转改回公开列表。
    const current = router.getLocation()
    if (current.page === 'inspiration-public' && current.q?.i === focusId) replaceRoute('inspiration-public')
  }
  return <div className="inspiration-public">
    <div className="inspiration-public-brand"><strong className="grow">Familiar</strong><span className="chip">{t('公开预览 · 登录后继续')}</span><button className="btn primary sm" onClick={() => onLogin('browse', '')}>{t('登录 Familiar')}</button></div>
    <div className="inspiration-public-body"><h1 className="t-page-title">{t('灵感')}</h1>
      <InspirationBrowser entries={entries.map(inspirationCard)} loading={loading} error={error} onRetry={load} onDetail={id => go('inspiration-public', { i: id })} onUse={id => onLogin('use', id)} onDemo={show} />
    </div>
    {focusId && <Dialog title={detail?.entry.name ?? t('灵感详情')} onClose={closeDetail} wide variant="insp-detail-dialog">{detailError ? <ErrorState text={detailError} /> : detail ? <DetailContent detail={detail} media={recording?.media} busy={false} onUse={() => onLogin('use', detail.entry.id)} onDemo={() => setPreview(recording)} /> : <Loading />}</Dialog>}
    {preview && <DemoPreview name={preview.name} media={preview.media} onClose={() => setPreview(null)} />}
  </div>
}
