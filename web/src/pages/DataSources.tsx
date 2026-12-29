// 设置 › 数据源（docs/design/portrait.md §D.3）：按设备所在的平台分组，每个来源一行——名字、状态和读了多少、最近更新时间、读取开关、「删除读到的内容」（二次确认）；
// 同一来源在两台以上设备上时下面每台一行，各自的进度和开关（sources.set 带 device_id）。
// 关掉读取只是不再读新的，已经读到的内容还在；要删另点删除，会连同只从它得出的记忆一起删，删掉的不会再读回来。Core：sources.list / sources.set / sources.forget，收到 ingest.updated 重拉。
// 「读其他 AI 助手的会话（只读扫描）」是常驻的一行（BUG-48）：开关和计数来自 sources.list 的逻辑工具摘要，没有来源行也能设置。
// 纯函数（分组、状态和进度文案）在 lib/sources.ts。数据摄取模块关着时设置根页不出这一行，直接进来显示「此功能已关闭」（Settings.tsx）。
import { useEffect, useRef, useState } from 'react'
import { useCore, useEvents, useQuery } from '../lib/core'
import { Icon } from '../components/Icon'
import { BrandMark } from '../components/BrandMark'
import { useSourceSession } from '../components/FirstRunGuide'
import { Dialog, ErrorState, toast } from '../components/ui'
import { Switch } from '../components/ui'
import { lang, num, t } from '../lib/i18n'
import { toDate, when } from '../lib/format'
import { userMessage } from '../lib/errors'
import { LIST_PARAMS, SOURCES_UPDATED, createSourcesRefresh, deviceRows, groupSources, hasRead, imageSetting, sourceAgentBrand, sourceIcon, sourceStatus, type ImageSettings, type MediaTextSettings, type Source } from '../lib/sources'
import { cacheKey } from '../lib/jobs'
import { flight } from '../lib/queryFlight'
// 导览第 1 步固定展示四行只读会话，不依赖后台扫描进度。
import { demoAt, isTouring, useTour } from '../lib/onboarding'
import { TOUR_SOURCE_GROUP, TOUR_SOURCES, tourSource, tourUpdatedLine } from '../lib/tourPreview'

// 同一 AI 助手可能同时被 Mac 和 Windows 上报：Core 的 ingest_sources 只有一个 platform（最后同步的那台会改写它），
// 但 devices 里每台设备各自的 platform 是稳定的。跨平台时固定归到「AI 工具会话」组，单平台时按设备平台归组，
// 不再跟着 source.platform 在 Mac / Windows 两组之间来回跳。
const AGENT_GROUP = 'agents'
const PLATFORM_TEXT: Record<string, string> = { android: t('手机'), ios: 'iPhone', macos: 'Mac', windows: t('Windows 电脑'), core: t('这台电脑上的 Familiar') }
export function sourceGroupKey(s: Pick<Source, 'source' | 'platform' | 'devices'>): string {
  if (!s.source.startsWith('agent.')) return s.platform
  const platforms = [...new Set((s.devices ?? []).map((d) => d.platform).filter((p): p is string => !!p))]
  if (platforms.length > 1) return AGENT_GROUP
  return platforms[0] ?? s.platform
}
export function groupDataSourceRows(list: Source[]): { key: string; label: string; items: Source[] }[] {
  const keyed = list.map((s) => ({ s, platform: sourceGroupKey(s) }))
  return groupSources(keyed.map(({ platform }) => ({ platform }))).map((g) => ({
    key: g.key,
    label: g.key === AGENT_GROUP ? t('AI 工具会话') : g.label,
    items: keyed.filter((x) => x.platform === g.key).map((x) => x.s),
  }))
}

// 老主机可能只返回来源内部键，列表和删除确认使用同一个可读名称（导览预制行也走这里：label 就是预制标题）。
function sourceName(s: Source) {
  const label = s.label?.trim()
  if (label && label !== s.source) return label
  const kind = s.source.split('.').pop() ?? ''
  if (kind.endsWith('_history')) return t('浏览记录')
  const names: Record<string, string> = {
    sms: t('短信'), calendar: t('日历'), contacts: t('联系人'), location: t('位置'),
    photos: t('相册'), pictures: t('照片'), history: t('浏览记录'), mail: t('邮件'),
    notifications: t('通知'), fs: t('文件'), screenshots: t('截图和照片'),
  }
  return names[kind] || t('数据源')
}

/** 一个逻辑工具可以对应多个来源。开关由 Core 的读取策略决定，旧版按 kind 返回条数。 */
type IngestAgent = { agent: string; name?: string; enabled: boolean; found?: string[]; files?: number; observation_count?: number; observations?: Record<string, number>; progress_text?: string | null }
export type IngestStatus = { local?: boolean; agents?: IngestAgent[] }
type SourcesPage = { sources: Source[]; images?: ImageSettings; media_text?: MediaTextSettings; agent_ingest?: IngestStatus | null }

/** 列表尚未到达、模块不可用（null）和导览中都不请求旧接口。 */
export function needsIngestStatus(page: SourcesPage | null, demo: boolean) {
  return !demo && page !== null && page.agent_ingest === undefined
}

/** 这一行开没开、下面那行小字：有任何工具在读就算开着；条数是各工具读到的观察加起来的 */
/** Core 拼好的英文进度文案（"Read 1 sessions, back to …" / "Reading … 1 sessions so far"）把 1 个会话也写成复数；
 *  按仓库 @@one 规则把数量为 1 的那一处换成单数（其它数字保持 Read {0} sessions）。中文没有单复数，原样返回。 */
export function localizeProgressText(
  text: string | null | undefined,
  locale: string = lang,
  tr: (key: string, n: string) => string = t,
): string | null | undefined {
  if (locale !== 'en' || !text) return text
  return text.replace(/\b(\d[\d,]*) sessions\b/g, (_, n: string) => (n.replace(/,/g, '') === '1'
    ? tr('{0} 个会话@@one', n)
    : tr('{0} 个会话', n)))
}

/** 来源行（含每台设备行）显示的进度文案：英文把 Core 给的 1 sessions 说成 1 session，其余字段不动 */
export function localizedSource(s: Source, locale: string = lang, tr: (key: string, n: string) => string = t): Source {
  if (locale !== 'en') return s
  const progress_text = localizeProgressText(s.progress_text, locale, tr)
  const devices = s.devices?.map((d) => ({ ...d, progress_text: localizeProgressText(d.progress_text, locale, tr) }))
  if (progress_text === s.progress_text && !devices) return s
  return { ...s, progress_text, ...(devices ? { devices } : {}) }
}

export function agentIngestRow(s: IngestStatus | null | undefined, fmt: (n: number) => string = String): { on: boolean; text: string } {
  const on = (s?.agents ?? []).filter((a) => a.enabled)
  if (!on.length) return { on: false, text: t('只看它们自己写在硬盘上的会话文件，不装任何东西，也不改动内容。') }
  const n = on.reduce((sum, a) => sum + (a.observation_count ?? Object.values(a.observations ?? {}).reduce((x, y) => x + (Number(y) || 0), 0)), 0)
  return { on: true, text: n ? t('正在读 {0} 个 AI 助手的会话 · 已读到 {1} 条', on.length, fmt(n)) : t('正在读 {0} 个 AI 助手的会话', on.length) }
}

/** 整源删除会跨这个来源的全部设备；确认框先把实际范围说清楚。 */
export function forgetScopeText(s: Pick<Source, 'observations' | 'items_count' | 'devices' | 'read_enabled'>, fmt: (n: number) => string = String): string {
  const items = s.observations ?? s.items_count ?? 0
  const devices = s.devices?.filter((d) => d.observations > 0).length ?? 0
  const keepsReading = s.read_enabled && (!s.devices?.length || s.devices.some((d) => d.read_enabled))
  const scope = devices
    ? t('将删除这个来源在 {0} 台设备上读到的 {1} 条内容，以及只从这里得出的记忆。删了找不回来。', fmt(devices), fmt(items))
    : t('将删除从这个来源读到的 {0} 条内容，以及只从这里得出的记忆。删了找不回来。', fmt(items))
  return `${scope}${t('在别处也看到过的记忆会留着。')}${keepsReading ? t('删除后仍会继续读取新内容。') : ''}`
}

/** 常驻的一行：没有 agent.* 来源（新装默认关）也要在，才有地方打开；开 = agents.ingest.enable（只登记、不装 hook），关 = agents.ingest.set 把每个工具都关掉 */
export function AgentIngestRow({ status, busy, onChange }: { status?: IngestStatus | null; busy?: boolean; onChange: (v: boolean) => void }) {
  const row = agentIngestRow(status, num)
  const label = t('读其他 AI 助手的会话（只读扫描）')
  return (
    <div className="list-rows sq set-group ds-images">
      <div className="set-row ds-row">
        <Icon name="code" size={20} />
        <div className="grow ds-main">
          <span className="t-body ds-name">{label}</span>
          <span className="t-caption ds-sub">{row.text}</span>
        </div>
        {/* 还没读到状态（旧 Core / 没连上）时开关点不动：宁可灰着，也不给一个按了没反应的假控件 */}
        <Switch on={row.on} label={label} disabled={!!busy || !status} onChange={onChange} />
      </div>
    </div>
  )
}

export function DataSources() {
  const session = useSourceSession(useCore())
  const tour = useTour()
  const demo = demoAt(tour, 'data_sources')
  // 翻步先更新导览状态，再切路由。旧页面卸载前不能短暂挂载真实列表。
  if (!demo && (isTouring(tour) || session === null)) return null
  return <SourceList key={demo ? 'tour' : session} demo={demo} />
}

function SourceList({ demo }: { demo: boolean }) {
  const c = useCore()
  // 高频事件不再交给 useQuery 每次直接 run(true)：同一 key 的事件订阅改为尾部防抖 + 在途合并（createSourcesRefresh）。
  // 注意仍然用 flight.watch 登记事件让缓存过期，离开页面期间错过的事件下次进页会重拉。
  const q = useQuery<SourcesPage>('sources.list', LIST_PARAMS, [], !demo)
  const [forget, setForget] = useState<Source | null>(null)
  const [busy, setBusy] = useState(false)
  const [ingestBusy, setIngestBusy] = useState(false)
  const list = q.data?.sources ?? []
  const legacy = needsIngestStatus(q.data, demo)
  const oldStatus = useQuery<IngestStatus>('agents.ingest.status', {}, [], legacy)
  const ingest = legacy ? oldStatus.data : q.data?.agent_ingest
  const control = q.data?.agent_ingest === undefined ? {} : { control_only: true }
  const latest = useRef({ q, oldStatus, legacy })
  latest.current = { q, oldStatus, legacy }
  const alive = useRef(false)
  const refreshRef = useRef<ReturnType<typeof createSourcesRefresh> | null>(null)
  const runRefresh = () => Promise.all([
    latest.current.q.refetch(),
    latest.current.legacy ? latest.current.oldStatus.refetch() : Promise.resolve(),
  ]).then(() => {})
  const getRefresh = () => refreshRef.current ?? (refreshRef.current = createSourcesRefresh(runRefresh))
  const refreshNow = () => (alive.current ? getRefresh().refresh() : Promise.resolve())
  useEffect(() => {
    flight.watch(cacheKey('sources.list', JSON.stringify(LIST_PARAMS)), SOURCES_UPDATED)
    flight.watch(cacheKey('agents.ingest.status', '{}'), SOURCES_UPDATED)
    if (demo) return
    alive.current = true
    getRefresh()
    return () => {
      alive.current = false
      const s = refreshRef.current
      refreshRef.current = null
      s?.dispose()
    }
  }, [demo])
  useEvents(SOURCES_UPDATED, () => { if (!demo && alive.current) getRefresh().notify() })
  /** 手动操作触发的刷新立即执行，不等尾部防抖 */
  const refreshImmediate = () => { void refreshNow() }
  const setRead = async (s: Source, v: boolean) => {
    q.setData({ ...q.data, sources: list.map((x) => (x.source === s.source ? { ...x, read_enabled: v } : x)) })  // 先改界面，失败了重拉回来
    try { await c.request('sources.set', { source: s.source, read_enabled: v, ...control }) } catch (e) { toast(userMessage(e), { tone: 'bad' }); refreshImmediate() }
  }
  const setDeviceRead = async (s: Source, device: string, v: boolean) => {
    q.setData({ ...q.data, sources: list.map((x) => (x.source === s.source ? { ...x, devices: x.devices?.map((d) => (d.device_id === device ? { ...d, read_enabled: v } : d)) } : x)) })
    try { await c.request('sources.set', { source: s.source, device_id: device, read_enabled: v, ...control }) } catch (e) { toast(userMessage(e), { tone: 'bad' }); refreshImmediate() }
  }
  // 打开：enable 会打开读盘模块、登记这些工具的数据源行并打开它们（hooks 默认 false = 只读扫描，不往别人配置里装回调）；
  // 关掉时使用 Core 给的完整工具清单。轻量回执不含统计，成功或失败后都从列表重新确认。
  const setIngest = async (v: boolean) => {
    if (!ingest || ingestBusy) return
    setIngestBusy(true)
    try {
      if (v) await c.request('agents.ingest.enable', { agents: 'all', ...control })
      else await c.request('agents.ingest.set', { agents: Object.fromEntries((ingest.agents ?? []).map((a) => [a.agent, false])), ...control })
    } catch (e) { toast(userMessage(e), { tone: 'bad' }) } finally {
      await refreshNow()
      setIngestBusy(false)
    }
  }
  const runForget = async () => {
    if (!forget) return
    setBusy(true)
    try {
      const r = await c.request<{ claims?: number; kept_claims?: number }>('sources.forget', { source: forget.source })
      const kept = r?.kept_claims ? t('另有 {0} 条在别处也看到过，留着了', num(r.kept_claims)) : ''
      toast(r?.claims ? t('已删除，连同只从这里得出的 {0} 条记忆', num(r.claims)) + (kept ? t('。@@sep') + kept : '') : kept ? `${t('已删除')}${t('。@@sep')}${kept}` : t('已删除'), { tone: 'ok' })
    } catch (e) { toast(userMessage(e), { tone: 'bad' }) } finally { setBusy(false); setForget(null); refreshImmediate() }
  }
  return (
    <div className="stack ds">
      {demo ? (
        <section data-tour="ds-agents" aria-label={TOUR_SOURCE_GROUP}>
          <style>{`
            .ds [data-tour="ds-agents"] .ds-name { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; column-gap: 4px; }
            .ds [data-tour="ds-agents"] .ds-name .ds-sub { font-weight: normal; }
            @media (max-height: 740px) {
              .ds [data-tour="ds-agents"] .set-group > .ds-row { padding: 6px 10px; gap: 6px; min-height: 0; }
              .ds [data-tour="ds-agents"] .ds-main { gap: 1px; }
            }
          `}</style>
          <h2 className="t-section">{TOUR_SOURCE_GROUP}</h2>
          <div className="list-rows sq set-group">
            {TOUR_SOURCES.map((row) => (
              <SourceRow key={row.source} s={tourSource(row)} updatedText={tourUpdatedLine(row)} locked onRead={() => {}} onDeviceRead={() => {}} onForget={() => {}} />
            ))}
          </div>
        </section>
      ) : (<>
        <ImageRow images={q.data?.images} onDone={refreshImmediate} />
        {q.data?.media_text && <MediaTextRow on={q.data.media_text.on} onDone={refreshImmediate} />}
        {/* 常驻：sources.list 里还没有 agent.* 的行（新装默认关）时也在，用户才有地方打开 */}
        <AgentIngestRow status={ingest} busy={ingestBusy} onChange={(v) => void setIngest(v)} />
        {!q.data && q.error ? <ErrorState compact text={t('没能读到数据源，稍后再试')} onRetry={refreshImmediate} />
          : !q.data ? <div className="list-rows sq set-group" aria-hidden><div className="set-row"><i className="skel" style={{ width: '60%' }} /></div></div>
          : !list.length ? <p className="t-body mem-muted">{t('还没有数据源。在手机或电脑上打开 Familiar 后，能读的内容会出现在这里。')}</p>
          : groupDataSourceRows(list).map((g) => (
            <section key={g.key} aria-label={g.label === g.key ? t('其他设备') : g.label}>
              <h2 className="t-section">{g.label === g.key ? t('其他设备') : g.label}</h2>
              <div className="list-rows sq set-group">{g.items.map((s) => <SourceRow key={s.source} s={s} onRead={setRead} onDeviceRead={setDeviceRead} onForget={setForget} />)}</div>
            </section>
          ))}
      </>)}
      {forget && (
        <Dialog title={t('删除从「{0}」读到的内容？', sourceName(forget))} onClose={() => !busy && setForget(null)}>
          <p className="t-body" style={{ margin: '0 0 16px' }}>{forgetScopeText(forget, num)}</p>
          <div className="row" style={{ justifyContent: 'flex-end' }}>
            <button className="btn" onClick={() => setForget(null)} disabled={busy}>{t('取消')}</button>
            <button className="btn danger" onClick={runForget} disabled={busy}>{t('删除')}</button>
          </div>
        </Dialog>
      )}
    </div>
  )
}

/** 旧版设备时间是秒，来源时间是毫秒。同步时间和各设备最后入库时间按同一单位比较。 */
export function sourceUpdatedAt(s: Source) {
  if (!s.last_synced_at) return null
  return Math.max(toDate(s.last_synced_at)!.getTime(), ...(s.devices ?? []).map(d => toDate(d.last_at)?.getTime() ?? 0))
}

/** 一行：名字、状态与读了多少、最近更新时间、读取开关、「删除读到的内容」。
 *  locked（导览演示态）：禁用开关，隐藏删除操作。 */
function SourceRow({ s, onRead, onDeviceRead, onForget, updatedText, locked }: {
  s: Source; onRead: (s: Source, v: boolean) => void; onDeviceRead: (s: Source, device: string, v: boolean) => void; onForget: (s: Source) => void
  /** 演示态：这半句由 lib/tourPreview.ts 直接给（真实行由 when(last_synced_at) 算） */
  updatedText?: string
  locked?: boolean
}) {
  const shown = localizedSource(s)
  const name = sourceName(shown)
  const st = sourceStatus(shown, num)
  const updatedAt = sourceUpdatedAt(shown)
  const devices = new Map(shown.devices?.map(d => [d.device_id, d]))
  const devs = deviceRows(shown, num).map(d => {
    const device = devices.get(d.id)
    const platform = device?.platform ?? ''
    return { ...d, name: d.name === d.id ? t('未命名设备') : d.name, platform: PLATFORM_TEXT[platform] ?? platform, updatedAt: device?.last_at }
  })
  // 同一批会话能被多次登记的电脑读到，只有首次写入观察的设备有时间。各登记的开关仍独立。
  if (s.source === 'agent.workbuddy' || s.source === 'agent.openclaw') {
    const groups = new Map<string, typeof devs>()
    for (const d of devs) {
      if (d.updatedAt) continue
      const key = `${d.name}\0${d.platform}`
      if (!groups.has(key)) groups.set(key, [])
      groups.get(key)!.push(d)
    }
    for (const group of groups.values()) {
      if (group.length < 2) continue
      const suffixes = new Set(group.map(d => d.id.slice(-4)))
      group.sort((a, b) => a.id.localeCompare(b.id)).forEach((d, i) => {
        const suffix = suffixes.size === group.length && d.id.length > 4 ? d.id.slice(-4) : String(i + 1)
        d.name += ` · #${suffix}`
      })
    }
  }
  const agentBrand = sourceAgentBrand(s)
  return (<>
    <div className="set-row ds-row">
      {agentBrand ? <BrandMark kind="agent" brandId={agentBrand} size={24} className="ds-brand" /> : <Icon name={sourceIcon(s)} size={20} />}
      <div className="grow ds-main">
        <span className="t-body ds-name">{name}{updatedText && <span className="t-caption ds-sub">{updatedText}</span>}</span>
        <span className={`t-caption ds-sub ${st.tone === 'warn' ? 'warn' : ''}`}>{st.text}{updatedAt ? ` · ${t('更新于 {0}', when(updatedAt))}` : ''}</span>
        {(s.notes ?? []).map((n) => <span key={n} className="t-caption ds-sub warn">{n}</span>)}
        {!locked && (hasRead(s) || !!s.items_count) && <button className="link-btn t-caption ds-danger" disabled={locked} onClick={() => onForget(s)}>{t('删除读到的内容')}</button>}
      </div>
      <Switch on={s.read_enabled} label={t('读取：{0}@@source', name)} disabled={locked || s.state === 'unavailable'} onChange={(v) => onRead(s, v)} />
    </div>
    {s.read_enabled && devs.map((d) => (
      <div key={d.id} className="set-row ds-row ds-device">
        <div className="grow ds-main">
          <span className="t-body">{`${d.name}${d.platform ? ` · ${d.platform}` : ''}`}</span>
          <span className="t-caption ds-sub">{d.text}{d.updatedAt ? ` · ${t('更新于 {0}', when(d.updatedAt))}` : ''}</span>
        </div>
        {/* 设备行也要跟随来源锁定，防止键盘操作。 */}
        <Switch on={d.on} label={t('读取：{0} 上的{1}', d.name, name)} disabled={locked} onChange={(v) => onDeviceRead(s, d.id, v)} />
      </div>
    ))}
  </>)
}

/** 读图交给谁（docs/design/portrait.md §A.1）：云端模型能看图时默认直接读，这里只留一个开关（不再先问同意） */
function ImageRow({ images, onDone }: { images?: ImageSettings | null; onDone: () => void }) {
  const c = useCore()
  const [busy, setBusy] = useState(false)
  const row = imageSetting(images)
  if (!row) return null
  const choose = async (cloud: 'allow' | 'deny') => {
    setBusy(true)
    try { await c.request('sources.images.set', { cloud }) } catch (e) { toast(userMessage(e), { tone: 'bad' }) } finally { setBusy(false); onDone() }
  }
  return (
    <div className="list-rows sq set-group ds-images">
      <div className="set-row ds-row">
        <Icon name="image" size={20} />
        <div className="grow ds-main">
          <span className="t-body">{row.text}</span>
        </div>
        {row.toggle !== null && <Switch on={row.toggle} label={t('把图片交给模型服务来读')} disabled={busy} onChange={(v) => choose(v ? 'allow' : 'deny')} />}
      </div>
    </div>
  )
}

/** 录音和视频转成文字（docs/design/media-text.md）：关了设备不再送声音，Core 排着没转的也删掉 */
function MediaTextRow({ on, onDone }: { on: boolean; onDone: () => void }) {
  const c = useCore()
  const [busy, setBusy] = useState(false)
  const set = async (v: boolean) => {
    setBusy(true)
    try { await c.request('sources.media_text.set', { on: v }) } catch (e) { toast(userMessage(e), { tone: 'bad' }) } finally { setBusy(false); onDone() }
  }
  return (
    <div className="list-rows sq set-group ds-images">
      <div className="set-row ds-row">
        <Icon name="mic" size={20} />
        <div className="grow ds-main">
          <span className="t-body">{t('录音和视频转成文字')}</span>
          <span className="t-caption ds-sub">{t('我会在你不用的时候听一听新的录音和视频，记下里面说了什么，有值得提醒你的再告诉你。很长的只听开头一段，你一说话我就先停下。')}</span>
        </div>
        <Switch on={on} label={t('录音和视频转成文字')} disabled={busy} onChange={set} />
      </div>
    </div>
  )
}
