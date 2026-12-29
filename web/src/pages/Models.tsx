// 设置 › 模型（R24，launch-plan §4.3；Figma「产品化 · 设置外壳与权限」M1–M3）：交互照 Cherry Studio「模型服务」+ LobeChat 服务商页。
// 模型按使用顺序排列，可拖动或从操作菜单移动。点行进编辑；「添加模型来源」选服务商预设，
// 填地址、密钥、模型名，保存前真实测试，失败时仅展示 Core 已分类的原因。
// key 只发一次，之后只显示末四位（Core 不返回 key）。路由：#/settings?p=model、&s=<id>|new。属于 model_sources 模块。
// 共享算力（share_receive 模块，Figma「11 共享算力」S0/R1–R3）：服务商第一项「共享算力」，填算力链接 → models.share_redeem 预览对方名字和额度
// → 「加入使用顺序」models.share_add；列表行显示今天剩余 / 到期，额度用完、被踢等打标。&code=FAMILIAR-… 预填算力链接（聊天页剪贴板提示进来）。
// 底部「分享」分组进 #/settings?p=share（ShareCompute.tsx，compute_share 模块）。
// 「自动查找」分组（docs/design/onboarding.md §3.1，lib/engineSetup.ts）：查找模型引擎（models.discover）列出本机和局域网里的，点「接上」登记；「让 mili 帮我配」。旧 Core 不显示。
import './personal-settings.css'
import { useEffect, useRef, useState, type DragEvent, type KeyboardEvent } from 'react'
import { go, refreshModelsList, replaceRoute, useCore, useQuery, useRoute } from '../lib/core'
import { cacheKey, queryCache } from '../lib/jobs'
import { flight } from '../lib/queryFlight'
import { LIST_PARAMS } from '../lib/sources'
import { router } from '../lib/router'
import { Icon } from '../components/Icon'
import { BrandMark } from '../components/BrandMark'
import { brandIdForPreset, modelSourceBrand } from '../lib/brandMarks'
import { Dialog, ErrorState, Menu, Switch, toast } from '../components/ui'
import { userMessage } from '../lib/errors'
import { t, lang } from '../lib/i18n'
import { useModules } from '../lib/modules'
import { afterShareLine, badCodeFormat, deviceName, dismissCode, findCode, fmtAmount, fmtDate, fmtTokens, modeLabel, pasteCode, prettyId, shortCode, type ShareMode } from '../lib/shareCode'
import { shareStatus, shareStatusLine, type ShareListing } from '../lib/shareCode'
import { ShareCard, cardLine } from '../components/ShareCard'
import { ShareRelayCard } from '../components/ShareRelay'
import { ADD_TIMEOUT_MS, addFailure, shareFailText } from '../lib/shareFail'
import { copyNow } from '../lib/clipboard'
import { MAX_INFLIGHT_MAX, MAX_INFLIGHT_MIN, PAID_POLICY_LABEL, draftSourceName, filterUpstreamModels, formatModelDraft, freeComputeEntry, looksLocalBaseUrl, parseMaxInflight, parseModelDraft, pickPreset, toggleDraftModel, type FreeCompute, type PaidPolicy, type UpstreamModel } from '../lib/modelSource'
import { ASK_TEXT, capLabel, heldLine, todayLine, type BgPaid } from '../lib/bgPaid'
import { capOptions } from '../lib/goalLoop'
import { ENGINE_IDS, ENGINE_LABEL, engineMark, type EngineCheckId, type EngineState } from '../lib/engineChecks'
import { ENGINE_MS, autosetupLine, hasEngineSetup, installEngineRows, installInFocus, localEngineToConnect, modelMessage, localActionSourceIds, machineLine, noEngineSetup, searchingLine, showInstall, showUnavailable, sortEngines, unavailableLine, type AutosetupState, type DiscoverResult, type EnginePlan } from '../lib/engineSetup'
import { EngineInstall, EngineList } from '../components/NoModelEntry'
import { RecoveryPanel, SourceRowActions, useHealthExpiry } from '../components/ModelRecovery'
import { emptyPlatform, modelStatus } from '../lib/modelStatus'
import {
  availabilityOf, availabilityText, availabilityTone, hasRecoveryContract,
  reasonText, recoveryRevision, sourceIsActive, sourceIsPreferred, verifyAndUse as runVerifyAndUse, type ModelRecoveryState, type ModelRecoveryView,
} from '../lib/modelRecovery'
import { thinkingRow, visionRow, type ThinkingPref, type VisionPref } from '../lib/modelPrefs'
import { CONC_TITLE, RESET_AUTO, SOURCE_CAP_TITLE, concDownLine, concMeasuredLine, derivedRows, type Conc, type ConcView } from '../lib/concurrency'
import type { QuotaWindow } from '../lib/quota'

export type Check = { id: 'reply' | 'tools' | 'json_schema' | 'vision' | EngineCheckId; ok: boolean; ms: number; detail?: string; error?: string | null; error_kind?: string | null; error_detail?: string | null; required?: boolean
  state?: EngineState | 'skipped' } // state：引擎自检四项才有（lib/engineChecks）
export type ShareState = 'daily_limit' | 'device_daily_limit' | 'total_limit' | 'owner_offline' | 'owner_limit' | 'relay_down' | 'invalid_token' | 'revoked' | 'kicked' | 'expired'
export type Source = {
  id: string; kind: 'platform' | 'user' | 'share'; name: string; model: string; enabled: boolean; cooling: boolean; in_use: boolean
  preset?: string; base_url?: string; key_hint?: string; has_key?: boolean; unreadable?: boolean; checks?: Check[]; structured?: string; providers?: string[]; reachable?: boolean
  today_left?: number | null; today_cap?: number | null; expires_at?: number | null; state?: ShareState | null; state_code?: ShareState | 'owner_quota_short' | null; state_msg?: string; limits?: Record<string, number | null>
  usage?: { today?: number; total?: number }; device_usage?: { today?: number }; owner_online?: boolean | null; mode?: ShareMode | null; paid?: boolean; official?: boolean
  thinking?: ThinkingPref; vision?: VisionPref; concurrency?: Conc; bg_share?: boolean
  cool_why?: CoolWhy | null; rev?: number // cool_why：这条为什么在冷却（key 不对 / 没权限 / 额度用完 / 限流）；rev：这条的版本，编辑保存时带上
  availability?: string; reason_code?: string | null; health?: string; configured?: boolean; credential_state?: string | null
  retry_at?: number | null; can_test?: boolean; can_tune?: boolean; actions?: string[]; where?: string; local?: boolean
  /** W2-T4：本地自有来源绑定的并发资源；share / paid 为 null */
  resource?: { resource_id: string; max_inflight: number; auto?: boolean } | null
  /** W2-T4：可确认只走本地免费推理（不因 own 或 localhost 就当成免费） */
  unlimited_eligible?: boolean
}
type CoolWhy = 'auth' | 'forbidden' | 'quota' | 'rate'
export type Preset = { id: string; name: string; name_en?: string; base_url: string; model: string; key_url: string }
type View = { sources: Source[]; in_use: string | null; presets: Preset[]; share?: { available: boolean; enabled?: boolean; relay?: string; my_id?: string }
  paid_fallback?: { policy: PaidPolicy }; bg_paid?: BgPaid; free_compute?: FreeCompute; usable?: boolean; autosetup?: AutosetupState; concurrency?: ConcView; order_rev?: number }
  & ModelRecoveryView & { sources: Source[]; chat_state?: string; chat_reason?: string | null; preferred_id?: string | null; last_served_id?: string | null; active_id?: string | null; needs_paid_confirmation?: boolean; recovery?: ModelRecoveryState | null; quota?: QuotaWindow[] }
// 预览（add=false）给 pending_id / replaces；share_add 之后补上 id、added
type Redeem = { ok: true; id?: string; added?: boolean; pending_id?: string; replaces?: string | null; mode: ShareMode | null; label: string; models: string[]; limits: Record<string, number | null>; usage: { today?: number; total?: number }; today_left: number | null; owner_online?: boolean; replaced?: boolean }
  | { ok: false; code: string; error: string }
type TestResult = { ok: boolean; checks: Check[]; error?: string | null; error_kind?: string | null; error_detail?: string | null; saved?: boolean; needs_confirm?: 'plain_http'; ask_bg_paid?: boolean }
type UpstreamResult = { ok: boolean; models: UpstreamModel[]; count?: number; truncated?: boolean; needs_confirm?: 'plain_http'; error?: string | null; error_kind?: string | null; error_detail?: string | null }
type MultiRow = { model: string; state: 'run' | 'ok' | 'bad'; result?: TestResult; reason?: string }
const batchFailText = (r: TestResult | Check) => modelMessage(r.error) || reasonText(r.error_kind || '') || t('模型测试失败')
const modelCountLabel = (n: number) => (n === 1 ? t('{0} 个模型@@one', n) : t('{0} 个模型', n))
const savedSourcesLabel = (n: number) => (n === 1 ? t('已保存 {0} 个模型来源@@one', n) : t('已保存 {0} 个模型来源', n))

const TEST_MS = 300_000 // 三项真实请求 + 引擎自检四项（quick），每项最多 90 s（Core 侧 total_timeout）
const FULL_MS = 600_000 // 完整测试：生成到上限、长输入实测上下文，每项最多 180 s
const CHECK_LABEL: Record<'reply' | 'tools' | 'json_schema' | 'vision', string> = { reply: t('普通回复'), tools: t('工具调用'), json_schema: t('按格式输出'), vision: t('看图') }
// 不是必过项、没过时的说明：按格式输出改用工具交结果；看不了图时聊天里的图先交给能看图的来源转成文字，没有就只送文字
const CHECK_WARN: Record<'json_schema' | 'vision', string> = { json_schema: t('不支持，后台改用工具交结果'), vision: t('看不了图，带的图会先转成文字，没有能看图的来源就只送文字') }
const presetName = (p: Preset) => (lang === 'en' && p.name_en ? p.name_en : t(p.name))
// 共享来源写「<署名> 送的 token」：Core 存的 name 是中继给的署名，没署名时是「共享算力」；官方免费算力照原名
const srcName = (s: Source) => (s.kind === 'platform' ? t('平台模型') : s.kind === 'share' && !s.official ? shareFrom(s.name) : s.name)
const shareFrom = (n: string) => (!n || n === '共享算力' || n === 'Shared compute' ? t('一位朋友送的额度') : t('{0} 送的额度', n))
const EN = lang === 'en'
const DEAD = new Set(['invalid_token', 'revoked', 'kicked', 'expired'])
const STATE_CHIP: Record<string, string> = { daily_limit: t('今日额度已用完'), device_daily_limit: t('今日额度已用完'), total_limit: t('额度已用完'), owner_offline: t('对方不在线'), owner_limit: t('对方正忙'), relay_down: t('通道暂时用不了'),
  invalid_token: t('需重新输入算力链接'), revoked: t('对方已停止分享'), kicked: t('已被移出'), expired: t('已过期') }
/** owner_limit 有两种：这份分享剩的不够这次请求（S12，Core 给 state_code = owner_quota_short）/ 分享方那边并发满；不读 state_msg 里的中文 */
const stateChip = (s: Source) => s.state_code === 'owner_quota_short' ? t('剩余额度不够这次请求') : STATE_CHIP[s.state || '']
const COOL_CHIP: Record<CoolWhy, string> = { auth: t('key 不对或已失效'), forbidden: t('模型来源拒绝了'), quota: t('额度用完'), rate: t('被限流') }
const coolChip = (s: Source) => (s.cool_why && COOL_CHIP[s.cool_why]) || t('暂时连不上')
const conflict = (e: unknown) => !!e && typeof e === 'object' && (e as { code?: string }).code === 'conflict'
const SHARE = 'share' // 服务商选项里的「共享算力」（不是 Core 的预设）
/** WP-2（修 6.2）：服务商选项里的「本地算力」——也不是 Core 的预设，点进去联动 models.engine_plan（能装就装）与 models.discover（一键接上） */
const LOCAL = 'local'
// 平台模型的组成以 Core models.list 的 model / providers 为准，不在端上写机器名
function platformSub(s: Source): string {
  if (emptyPlatform(s)) return EN ? 'Add a model source for the Agent Computer.' : '请为 Agent Computer 添加模型来源。'
  const n = s.providers?.length ?? 0
  return [s.model, n > 1 ? t('{0} 个服务互为备用', n) : t('不花你的付费额度')].filter(Boolean).join(' · ')
}
/** 旧版来源可能只含额度和用量。沿用 Agent Computer 对账户与单设备两项上限取小值的规则。 */
export function shareTodayCap(s: Source): number | null {
  const caps = [s.today_cap, s.limits?.daily_tokens, s.limits?.per_device_daily_tokens].filter((n): n is number => n != null && n > 0)
  return caps.length ? Math.min(...caps) : null
}
export function shareTodayLeft(s: Source): number | null {
  if (s.today_left != null) return Math.max(0, s.today_left)
  const daily = s.limits?.daily_tokens
  const device = s.limits?.per_device_daily_tokens
  const remaining: number[] = []
  if (daily && s.usage?.today != null) remaining.push(daily - s.usage.today)
  if (device && s.device_usage?.today != null) remaining.push(device - s.device_usage.today)
  if (!daily && !device && s.today_cap && s.usage?.today != null) remaining.push(s.today_cap - s.usage.today)
  if ((daily && s.usage?.today == null) || (device && s.device_usage?.today == null)) return null
  return remaining.length ? Math.max(0, Math.min(...remaining)) : null
}
function shareSub(s: Source): string {
  if (s.state === 'daily_limit' || s.state === 'device_daily_limit') return t('明天 00:00 恢复 · 这期间自动用下一个')
  if (s.state) return modelMessage(s.state_msg) || stateChip(s)
  // PRD D4：今天 / 累计 / 剩余；席位、无限写「不限量」
  const lim = s.limits || {}
  // 有每天上限就写成「今天 41K / 50K」：只写剩下的总量时，接收方看不出每天还有一道限（S31）
  const todayCap = shareTodayCap(s)
  const accountCap = lim.daily_tokens || (!lim.per_device_daily_tokens && todayCap)
  const today = accountCap ? t('今天 {0} / {1}', fmtTokens(s.usage?.today ?? 0, EN), fmtTokens(accountCap, EN)) : t('今天 {0}', fmtTokens(s.usage?.today ?? 0, EN))
  const used = [today, t('累计 {0}', fmtTokens(s.usage?.total ?? 0, EN))]
  const todayLeft = shareTodayLeft(s)
  const left = lim.total_tokens ? t('剩 {0}', fmtTokens(Math.max(0, lim.total_tokens - (s.usage?.total ?? 0)), EN))
    : todayCap ? (todayLeft != null ? t('今天剩 {0}', fmtTokens(todayLeft, EN)) : '') : s.mode === 'seat' ? t('{0} 个并发 · 不限量', lim.concurrency ?? 1) : s.mode === 'unlimited' ? t('不限量') : ''
  const exp = s.expires_at ? t('{0} 到期', fmtDate(s.expires_at).slice(0, 5)) : ''
  return [...used, left, exp].filter(Boolean).join(' · ')
}

function backFromSource(id: string) {
  // 测试、保存可能耗时几分钟，用户已经离开时不再替他导航。
  const { page, q } = router.getLocation()
  if (page === 'settings' && q?.p === 'model' && q.s === id) router.back({ page: 'settings', q: { p: 'model' } })
}

// models.set 已带回 Core 排好的来源。先淘汰保存前发出的请求，再补拉仅 models.list 返回的后台设置。
export function applyModelSave(result: TestResult & Partial<View>, list: { setData: (data: View) => void; refetch: () => void }) {
  if (!result.saved) return
  const key = cacheKey('models.list', '{}')
  flight.forget(key)
  const sourcesKey = cacheKey('sources.list', JSON.stringify(LIST_PARAMS))
  flight.forget(sourcesKey)
  queryCache.delete(sourcesKey)
  if (Array.isArray(result.sources)) {
    const next = { ...queryCache.get(key) as View, ...result, sources: result.sources }
    queryCache.set(key, next)
    list.setData(next)
  }
  void list.refetch()
}

export function Models() {
  const { q } = useRoute()
  const s = q.get('s')
  const v = useQuery<View>('models.list', {}, ['models.updated'])
  useHealthExpiry(() => void v.refetch(), v.data)
  if (s && s !== 'new' && v.data?.sources.find((x) => x.id === s)?.kind === 'share') return <ShareDetail key={s} id={s} view={v.data} onChanged={() => void v.refetch()} />
  if (s && !v.data) return <div className="page-inner settings model-settings">
    <Head title={t('模型')} to={() => backFromSource(s)} />
    {v.error ? <ErrorState text={v.error} onRetry={v.refetch} /> : <p role="status" className="t-caption">{t('加载中…')}</p>}
  </div>
  if (s) return <Edit key={s} id={s} view={v.data} code={q.get('code')} onSaved={(r) => applyModelSave(r, v)} onChanged={() => void v.refetch()} />
  return <List v={v} />
}

function Head({ title, to }: { title: string; to: () => void }) {
  return (
    <div className="cn-head">
      <button className="set-back" aria-label={t('返回')} title={t('返回')} onClick={to}><Icon name="back" /></button>
      <h1 className="t-card-title">{title}</h1>
      <span aria-hidden />
    </div>
  )
}

/** 旧版结果的诊断字段包含上游原文，卡片只显示一条按类型生成的说明。 */
export function ErrRow({ result }: { result: TestResult | Check }) {
  const msg = result.error_kind ? batchFailText(result) : t('模型测试失败')
  return <div role="alert" className="set-row t-body mdl-err-title">{msg}</div>
}

function CheckMark({ state }: { state: 'ok' | 'bad' | 'warn' | 'skip' | 'run' }) {
  const status = state === 'ok' ? t('成功') : state === 'bad' ? t('失败') : state === 'warn' ? t('不可用') : ''
  return <span className={`mdl-mark ${state}`}>
    {status && <><Icon name={state === 'ok' ? 'check' : state === 'bad' ? 'close' : 'warn'} size={18} /><span className="sr-only">{status}</span></>}
  </span>
}

function List({ v }: { v: { data?: View | null; error?: string | null; loading: boolean; refetch: () => void } }) {
  const c = useCore()
  const modelsOff = useModules().model_sources?.enabled === false
  const [reorder, setReorder] = useState<{ view: typeof v.data; rows: Source[] } | null>(null)
  const rows = reorder && reorder.view === v.data ? reorder.rows : v.data?.sources ?? []
  const [drag, setDrag] = useState<number | null>(null)
  const [found, setFound] = useState<DiscoverResult | null>(null)
  const disc = useQuery<DiscoverResult>('models.discover', {}, ['models.updated'])
  const localIds = localActionSourceIds(disc.data)
  const reloadAll = () => { void v.refetch(); void disc.refetch() }
  const save = async (order: Source[], disabled?: string[]) => {
    try {
      await c.request('models.order', { order: order.map((x) => x.id), ...(disabled ? { disabled } : {}), ...(v.data?.order_rev != null ? { rev: v.data.order_rev } : {}) })
      reloadAll()
    } catch (e) { toast(userMessage(e), { tone: 'bad' }); setReorder(null); if (conflict(e)) reloadAll() }
  }
  const move = (from: number, to: number) => {
    if (to < 0 || to >= rows.length || from === to) return
    const next = [...rows]; const [x] = next.splice(from, 1); next.splice(to, 0, x); setReorder({ view: v.data, rows: next }); void save(next)
  }
  const toggle = (s: Source) => {
    const disabled = rows.filter((x) => (x.id === s.id ? x.enabled : !x.enabled)).map((x) => x.id)
    void save(rows, disabled)
  }
  const onKey = (i: number) => (e: KeyboardEvent) => {
    if (!(e.target instanceof Element && e.target.matches('.mdl-handle[aria-expanded=false]'))) return
    if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return
    e.preventDefault(); e.stopPropagation()
    move(i, i + (e.key === 'ArrowUp' ? -1 : 1))
  }
  const dnd = (i: number) => ({
    draggable: true,
    onDragStart: (e: DragEvent) => { setDrag(i); e.dataTransfer.effectAllowed = 'move' },
    onDragOver: (e: DragEvent) => { e.preventDefault() },
    onDrop: (e: DragEvent) => { e.preventDefault(); if (drag != null) move(drag, i); setDrag(null) },
    onDragEnd: () => setDrag(null),
  })
  return (
    <div className="page-inner settings model-settings">
      <Head title={t('模型')} to={() => router.back({ page: 'settings' })} />
      {modelsOff ? <ModelsOff /> : !v.data && v.error ? <ErrorState text={v.error} onRetry={v.refetch} /> : (
        <>
          {v.data && <RecoveryPanel view={v.data} onChanged={reloadAll} onPoll={() => void v.refetch()} localIds={localIds} visibleEngines={found?.engines} />}
          {v.data && !hasRecoveryContract(v.data) && <StatusBanner rows={rows} />}
          <FreeComputeRow fc={v.data?.free_compute} />
          <h2 className="t-section">{t('使用顺序')}</h2>
          <div className="list-rows sq set-group" role="list">
            {!v.data && <div className="set-row dev-row"><span className="skel" style={{ width: '60%' }} /></div>}
            {rows.map((s, i) => {
              const av = availabilityOf(s)
              const newContract = hasRecoveryContract(v.data)
              const active = v.data ? sourceIsActive(v.data, s) : false
              const preferred = v.data ? sourceIsPreferred(v.data, s) : false
              const statusTone = availabilityTone(av)
              const statusWord = av === 'ready' ? t('已验证可用') : availabilityText(s)
              const showStatusChip = newContract && s.enabled !== false && av !== 'ready' && av !== 'disabled' && !!statusWord
              const stateChipOld = s.kind === 'share' && s.state ? <span className={`chip ${DEAD.has(s.state) ? 'bad' : 'warn'}`}>{stateChip(s)}</span> : null
              const coolingChipOld = s.cooling && !s.state && (!active || s.cool_why) ? <span className={`chip ${s.cool_why === 'auth' || s.cool_why === 'quota' ? 'bad' : 'warn'}`}>{coolChip(s)}</span> : null
              return (
              <div key={s.id} role="listitem" className={`set-row dev-row mdl-row ${drag === i ? 'dragging' : ''}`} {...dnd(i)}>
                {rows.length > 1 && <div onKeyDownCapture={onKey(i)}>
                  <Menu btnClass="icon-btn mdl-handle" icon="grip" label={t('调整 {0} 的顺序（上下方向键）', srcName(s))} items={[
                    i > 0 && { label: t('上移一位'), onSelect: () => move(i, i - 1) },
                    i + 1 < rows.length && { label: t('下移一位'), onSelect: () => move(i, i + 1) },
                  ]} />
                </div>}
                <button className="grow mdl-main" onClick={() => s.kind !== 'platform' && go('settings', { p: 'model', s: s.id })} tabIndex={s.kind === 'platform' ? -1 : 0} aria-disabled={s.kind === 'platform' || undefined}>
                  <BrandMark kind="model" brandId={modelSourceBrand(s)} size={26} className="mdl-brand" />
                  <span className="dev-text">
                    <span className="t-body mdl-title">{srcName(s)}
                      {s.kind === 'share' && <span className="chip">{s.official ? t('官方') : modeLabel(s.mode, t) || t('共享算力')}</span>}
                      {s.kind === 'user' && s.paid && <span className="chip">{t('付费')}</span>}
                      {newContract ? <>
                        {active && <span className="chip ok">{t('正在使用')}</span>}
                        {preferred && !active && s.enabled !== false && <span className="chip">{t('首选')}</span>}
                        {s.enabled === false && <span className="chip">{t('已停用')}</span>}
                        {showStatusChip && <span className={`chip${statusTone ? ' ' + statusTone : ''}`}>{statusWord}</span>}
                        {av === 'ready' && !active && !preferred && <span className="chip ok">{statusWord}</span>}
                      </> : <>
                        {active && <span className="chip ok">{t('正在使用')}</span>}
                        {s.enabled === false && <span className="chip">{t('已停用')}</span>}
                        {stateChipOld}
                        {coolingChipOld}
                        {s.unreadable && <span className="chip bad">{s.kind === 'share' ? t('需重新输入算力链接') : t('需重新填 key')}</span>}
                      </>}
                    </span>
                    <span className="t-caption dev-sub">{s.kind === 'platform' ? platformSub(s) : s.kind === 'share' ? shareSub(s) : `${s.model}${s.key_hint ? ` · key ••••${s.key_hint}` : ''}`}</span>
                    {newContract && !showStatusChip && av !== 'ready' && av !== 'disabled' && statusWord && <span className="t-caption dev-muted">{statusWord}</span>}
                  </span>
                </button>
                {v.data && <SourceRowActions view={v.data} source={s} localIds={localIds} onChanged={reloadAll} />}
                <Switch on={s.enabled} label={t('启用 {0}', srcName(s))} onChange={() => toggle(s)} />
                <span className="set-chev" aria-hidden style={s.kind === 'platform' ? { visibility: 'hidden' } : undefined}><Icon name="chev" /></span>
              </div>
              )
            })}
          </div>
          <ConcMain view={v.data} rows={rows} />
          <PaidPolicyRow policy={v.data?.paid_fallback?.policy} />
          {rows.some((x) => x.kind === 'user' && x.paid) && <BgPaidRow v={v.data?.bg_paid} />}
          <div className="list-rows sq set-group">
            <button className="set-row" onClick={() => go('settings', { p: 'model', s: 'new' })}>
              <Icon name="plus" size={24} /><span className="grow t-body mdl-add">{t('添加模型来源')}</span>
            </button>
          </div>
          <AutoFind view={v.data} onChanged={reloadAll} found={found} setFound={setFound} />
          <ShareEntry />
        </>
      )}
    </div>
  )
}

/** 删完没有能用的来源了：说一声，聊天会回不了话（列表页顶的提示条接着说怎么办） */
function noneLeft(v?: View | null) {
  if (v && v.usable === false) toast(t('现在没有能用的模型来源，mili 回不了话。打开一个已有的或添加一个。'), { tone: 'bad' })
}

/** 「用自己的模型」模块关着：入口不消失，说清现在怎么样，给一步打开 */
function ModelsOff() {
  const c = useCore()
  const [busy, setBusy] = useState(false)
  const on = async () => {
    setBusy(true)
    try { await c.request('modules.set', { id: 'model_sources', enabled: true }) } catch (e) { toast(userMessage(e), { tone: 'bad' }) } finally { setBusy(false) }
  }
  return (
    <div className="mdl-status bad" role="status">
      <span className="t-body"><Icon name="warn" size={16} /> {t('「用自己的模型」关着：你填的 API key 和朋友分享的算力现在都不用。')}</span>
      <div className="row"><button className="btn sm" disabled={busy} onClick={() => void on()}>{t('打开')}</button></div>
    </div>
  )
}

/** 出问题时的说明与一步修复；一切正常不出现 */
function StatusBanner({ rows }: { rows: Source[] }) {
  const st = modelStatus(rows, srcName, (s) => stateChip(s) || '')
  if (!st) return null
  return (
    <div className={`mdl-status ${st.tone}`} role="status">
      <span className="t-body"><Icon name="warn" size={16} /> {st.text}</span>
      {st.fix && <div className="row"><button className="btn sm" onClick={() => go('settings', { p: 'model', s: st.fix!.to })}>{st.fix.label}</button></div>}
    </div>
  )
}

function Edit({ id, view, code, onChanged, onSaved }: { onSaved: (r: TestResult & Partial<View>) => void; id: string; view?: View | null; code?: string | null; onChanged?: () => void }) {
  const c = useCore()
  const isNew = id === 'new'
  const cur = view?.sources.find((x) => x.id === id && x.kind === 'user')
  const presets = view?.presets ?? []
  const shareOn = !!(view?.share?.enabled ?? view?.share?.available) // 模块开着就给「共享算力」，没配中继时页里引导去设
  const [preset, setPreset] = useState('custom')
  const [name, setName] = useState('')
  const [url, setUrl] = useState('')
  const [key, setKey] = useState('')
  const [model, setModel] = useState('')
  const [resourceId, setResourceId] = useState('')
  const [maxInflight, setMaxInflight] = useState('')
  const [res, setRes] = useState<TestResult | null>(null)
  const [busy, setBusy] = useState<'test' | 'full' | 'save' | 'remove' | 'fetch' | null>(null)
  const [askRemove, setAskRemove] = useState(false)
  const [inited, setInited] = useState(false)
  const [upstreamModels, setUpstreamModels] = useState<UpstreamModel[]>([])
  const [upstreamQuery, setUpstreamQuery] = useState('')
  const [upstreamError, setUpstreamError] = useState('')
  const [upstreamNotice, setUpstreamNotice] = useState('')
  const upstreamSeq = useRef(0)
  const [batch, setBatch] = useState<MultiRow[] | null>(null)
  const [batchKind, setBatchKind] = useState<'test' | 'save'>('test')
  /** 最后一个 API 服务商预设（WP-2 复审 P1-b）：「本地算力」不是 API 预设，切过去再切回来时不能拿它当基准，
   *  否则上一家的默认地址会被当成「用户手填的」，出现「界面选 DeepSeek、提交 OpenAI 地址」。 */
  const lastApi = useRef('')
  useEffect(() => {
    if (inited || !view) return
    if (cur) { setPreset(cur.preset || 'custom'); lastApi.current = cur.preset || ''; setName(cur.name); setUrl(cur.base_url || ''); setModel(cur.model); setResourceId(cur.resource?.resource_id || ''); setMaxInflight(cur.resource && cur.resource.auto === false ? String(cur.resource.max_inflight) : ''); setRes(cur.checks?.length ? { ok: cur.checks.every((x) => x.ok || x.required === false), checks: cur.checks } : null) }
    else if (isNew && (shareOn || code)) setPreset(SHARE)
    else if (isNew) { const p = presets.find((x) => x.id === 'openai') ?? presets[0]; if (p) pick(p) }
    setInited(true)
  }, [view]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (view && !isNew && !cur) replaceRoute('settings', { p: 'model' }) }, [view, cur, isNew])
  function resetUpstream() {
    upstreamSeq.current += 1
    setUpstreamModels([])
    setUpstreamQuery('')
    setUpstreamError('')
    setUpstreamNotice('')
  }
  function pick(p: Preset) {
    // 地址、模型还是**上一个 API 服务商**预设的默认值（没手改过）就换成新预设的；自定义的默认值是空。
    // 停在「本地算力」时基准是上次那个 API 服务商（lastApi），不是 'local' 自己（见 lib/modelSource.pickPreset）
    const next = pickPreset({ preset, lastApi: lastApi.current, url, model }, p, (id) => presets.find((x) => x.id === id), LOCAL)
    setPreset(next.preset); lastApi.current = next.lastApi; setRes(null); setBatch(null); resetUpstream()
    if (next.url !== url) setUrl(next.url)
    if (next.model !== model) setModel(next.model)
  }
  const pre = presets.find((x) => x.id === preset)
  const presetFallback = pre && pre.id !== 'custom' ? presetName(pre) : ''
  const draftModels = isNew ? parseModelDraft(model) : (model.trim() ? [model.trim()] : [])
  const draftCount = draftModels.length
  const multi = isNew && draftCount > 1
  const multiDraft = isNew && (preset === 'custom' || draftCount > 1 || upstreamModels.length > 1)
  // 带口令直达但共享入口已关闭，仍要能用 Tab 进入可见的来源列表。
  // WP-2：「本地算力」也是同一排里的一个单选（没有 Core 预设，所以不能落回 presets[0]，否则 Tab 会跳过它）
  const tabPreset = preset === LOCAL ? LOCAL : preset === SHARE && shareOn ? SHARE : pre?.id ?? (shareOn ? SHARE : presets[0]?.id)
  const needKey = isNew && preset !== 'custom'
  // 已存的 key 只发往存它时的地址：改了地址就要重填（Core 也会拒）
  const moved = !isNew && !!cur?.has_key && url.trim().replace(/\/+$/, '') !== (cur.base_url || '')
  const hostMoved = moved && !key.trim()
  const modelOk = isNew ? draftCount > 0 : !!model.trim()
  // 本地自有来源才绑定 ModelResource：新建看地址是否本机 / 局域网；已存来源认 Core 给的 resource / local / 非付费标记
  const localOwn = isNew
    ? preset !== SHARE && preset !== LOCAL && looksLocalBaseUrl(url)
    : cur?.kind === 'user' && (!!cur.resource || cur.local === true || cur.paid === false || looksLocalBaseUrl(cur.base_url))
  const parsedMaxInflight = parseMaxInflight(maxInflight)
  const resourceIdTrim = resourceId.trim()
  const maxInflightInvalid = maxInflight.trim() !== '' && parsedMaxInflight == null
  const ready = !!url.trim() && modelOk && !maxInflightInvalid && (!(needKey || moved) || !!key.trim())
  const [plainAsk, setPlainAsk] = useState<{ msg: string; run: () => void } | null>(null)
  const cancelPlainAsk = () => {
    setPlainAsk(null)
    setBatch((rows) => {
      if (!rows) return null
      const finished = rows.filter((row) => row.state !== 'run')
      return finished.length ? finished : null
    })
  }
  const [bgAsk, setBgAsk] = useState(false) // 只有付费 key、第一次配好：问一次后台也用不用（models.set 回 ask_bg_paid）
  const answerBg = async (on: boolean) => {
    try { await c.request('models.bg_paid.set', { on }) } catch (e) { toast(userMessage(e), { tone: 'bad' }) }
    setBgAsk(false); backFromSource(id)
  }
  const params = (plain = false, modelId = isNew ? (draftModels[0] ?? '') : model.trim(), sourceName?: string) => ({ ...(isNew ? {} : { id, ...(cur?.rev != null ? { rev: cur.rev } : {}) }), preset, name: sourceName !== undefined ? sourceName : (name.trim() || undefined), base_url: url.trim(), model: modelId, ...(key.trim() ? { key: key.trim() } : {}), ...(localOwn && resourceIdTrim ? { resource_id: resourceIdTrim } : {}), ...(localOwn ? { max_inflight: parsedMaxInflight } : {}), ...(plain ? { plain_ok: true } : {}) })
  const fetchUpstream = async (plain = false) => {
    if (!url.trim() || busy || hostMoved) return
    const seq = ++upstreamSeq.current
    setBusy('fetch'); setUpstreamError(''); setUpstreamNotice(''); setUpstreamQuery(''); setUpstreamModels([])
    try {
      const r = await c.request<UpstreamResult>('models.upstream_models', {
        ...(isNew ? {} : { id }),
        base_url: url.trim(),
        ...(key.trim() ? { key: key.trim() } : {}),
        ...(plain ? { plain_ok: true } : {}),
      }, 60_000)
      if (seq !== upstreamSeq.current) return
      if (r.needs_confirm === 'plain_http' && !plain) {
        setPlainAsk({ msg: r.error || '', run: () => { void fetchUpstream(true) } })
        return
      }
      if (!r.ok) {
        setUpstreamError(modelMessage(r.error) || reasonText(r.error_kind || '') || (EN ? 'Could not get the model list.' : '无法获取模型列表。'))
        return
      }
      const seen = new Set<string>()
      const list: UpstreamModel[] = []
      for (const raw of Array.isArray(r.models) ? r.models : []) {
        const mid = typeof raw?.id === 'string' ? raw.id.trim() : ''
        if (!mid || seen.has(mid)) continue
        seen.add(mid)
        list.push({ ...raw, id: mid })
      }
      setUpstreamModels(list)
      if (list.length === 0) { setUpstreamError(EN ? 'No models are available from this source.' : '这个来源没有返回可用模型。'); return }
      if (list.length === 1) {
        setModel(formatModelDraft([list[0].id])); setRes(null); setBatch(null)
        setUpstreamNotice(t('已拉取 1 个模型'))
      } else {
        setUpstreamNotice(r.truncated ? (EN ? 'Showing the first ' + list.length + ' models.' : '仅显示前 ' + list.length + ' 个模型。') : (EN ? 'Select the models to add.' : '请选择要添加的模型。'))
      }
    } catch (e) {
      if (seq === upstreamSeq.current) setUpstreamError(userMessage(e))
    } finally {
      setBusy((b) => (b === 'fetch' ? null : b))
    }
  }
  const runMultiTest = async (level: 'quick' | 'full', plain = false) => {
    const ids = parseModelDraft(model)
    if (ids.length <= 1) return
    setBusy(level === 'full' ? 'full' : 'test'); setRes(null); setBatchKind('test')
    setBatch(ids.map((m) => ({ model: m, state: 'run' as const })))
    const done: MultiRow[] = []
    try {
      for (const mid of ids) {
        let row: MultiRow
        try {
          const r = await c.request<TestResult>('models.test', { ...params(plain, mid), level }, level === 'full' ? FULL_MS : TEST_MS)
          if (r.needs_confirm === 'plain_http' && !plain) {
            setPlainAsk({ msg: r.error || '', run: () => { void runMultiTest(level, true) } })
            return
          }
          row = r.ok ? { model: mid, state: 'ok', result: r } : { model: mid, state: 'bad', result: r, reason: batchFailText(r) }
        } catch (e) { row = { model: mid, state: 'bad', reason: userMessage(e) } }
        done.push(row)
        setBatch([...done, ...ids.slice(done.length).map((m) => ({ model: m, state: 'run' as const }))])
      }
    } finally { setBusy(null) }
  }
  const test = async (level: 'quick' | 'full' = 'quick', plain = false) => {
    if (multi) { await runMultiTest(level, plain); return }
    setBusy(level === 'full' ? 'full' : 'test'); setRes(null); setBatch(null)
    try {
      const r = await c.request<TestResult>('models.test', { ...params(plain), level }, level === 'full' ? FULL_MS : TEST_MS)
      if (r.needs_confirm === 'plain_http') setPlainAsk({ msg: r.error || '', run: () => test(level, true) })
      else setRes(r)
    } catch (e) { toast(userMessage(e), { tone: 'bad' }) } finally { setBusy(null) }
  }
  const runMultiSave = async (ids: string[], plain = false, priorSaved = 0, total = ids.length, priorAskBg = false) => {
    if (!ids.length) {
      toast(savedSourcesLabel(priorSaved), { tone: 'ok' })
      if (priorAskBg) setBgAsk(true); else backFromSource(id)
      return
    }
    setBusy('save'); setRes(null); setBatchKind('save')
    setBatch(ids.map((m) => ({ model: m, state: 'run' as const })))
    const done: MultiRow[] = []
    let askBg = priorAskBg
    try {
      for (let i = 0; i < ids.length; i++) {
        const mid = ids[i]
        let row: MultiRow
        try {
          const r = await c.request<TestResult & Partial<View>>('models.set', params(plain, mid, draftSourceName(name, mid, total, presetFallback || undefined)), TEST_MS)
          if (r.needs_confirm === 'plain_http' && !plain) {
            const saved = done.filter((x) => x.state === 'ok').map((x) => x.model)
            const failed = done.filter((x) => x.state !== 'ok').map((x) => x.model)
            if (saved.length) {
              const drop = new Set(saved)
              setModel((prev) => formatModelDraft(parseModelDraft(prev).filter((x) => !drop.has(x))))
            }
            setPlainAsk({ msg: r.error || '', run: () => { void runMultiSave([...failed, ...ids.slice(i)], true, priorSaved + saved.length, total, askBg) } })
            return
          }
          onSaved(r)
          if (r.saved && r.ask_bg_paid) askBg = true
          row = r.saved ? { model: mid, state: 'ok', result: r } : { model: mid, state: 'bad', result: r, reason: batchFailText(r) }
        } catch (e) { row = { model: mid, state: 'bad', reason: userMessage(e) } }
        done.push(row)
        setBatch([...done, ...ids.slice(i + 1).map((m) => ({ model: m, state: 'run' as const }))])
      }
      const saved = done.filter((x) => x.state === 'ok')
      const failed = done.filter((x) => x.state !== 'ok')
      const totalSaved = priorSaved + saved.length
      if (!failed.length) {
        toast(savedSourcesLabel(totalSaved), { tone: 'ok' })
        if (askBg) setBgAsk(true); else backFromSource(id)
        return
      }
      setModel(formatModelDraft(failed.map((x) => x.model)))
      if (totalSaved > 0) toast(totalSaved === 1
        ? t('已保存 {0} 个模型来源，{1} 个未保存，失败原因见下方@@one', totalSaved, failed.length)
        : t('已保存 {0} 个模型来源，{1} 个未保存，失败原因见下方', totalSaved, failed.length), { tone: 'bad' })
      else toast(failed.length === 1
        ? t('{0} 个模型都没有保存成功，失败原因见下方@@one', failed.length)
        : t('{0} 个模型都没有保存成功，失败原因见下方', failed.length), { tone: 'bad' })
    } finally { setBusy(null) }
  }
  const save = async (plain = false) => {
    if (multi) { await runMultiSave(parseModelDraft(model), plain); return }
    setBusy('save'); setRes(null); setBatch(null)
    try {
      const r = await c.request<TestResult & Partial<View>>('models.set', params(plain), TEST_MS)
      if (r.needs_confirm === 'plain_http') { setPlainAsk({ msg: r.error || '', run: () => save(true) }); return }
      setRes(r)
      if (r.saved) { onSaved(r); toast(t('已保存'), { tone: 'ok' }); if (r.ask_bg_paid) setBgAsk(true); else backFromSource(id) }
    } catch (e) { toast(userMessage(e), { tone: 'bad' }) } finally { setBusy(null) }
  }
  const remove = async () => {
    setBusy('remove')
    try { noneLeft(await c.request<View>('models.remove', { id })); backFromSource(id) } catch (e) { toast(userMessage(e), { tone: 'bad' }); setBusy(null) }
  }
  const filteredUpstream = filterUpstreamModels(upstreamModels, upstreamQuery)
  const selectedUpstream = upstreamModels.filter((m) => draftModels.includes(m.id)).length
  const clearSelected = () => {
    const ids = new Set(upstreamModels.map((m) => m.id))
    setModel(formatModelDraft(draftModels.filter((m) => !ids.has(m))))
    setRes(null); setBatch(null)
  }
  const onDraft = (next: string) => { setModel(next); setRes(null); setBatch(null) }
  return (
    <div className="page-inner settings model-settings">
      <Head title={isNew ? t('添加模型来源') : cur?.name ?? ''} to={() => backFromSource(id)} />
      {isNew && (shareOn || presets.length > 0 || hasEngineSetup(view)) && (
        <>
          <h2 className="t-section">{t('模型来源')}</h2>
          <div className="mdl-presets" role="radiogroup" aria-label={t('模型来源')} onKeyDown={(e) => {
            const dir = e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : e.key === 'ArrowRight' || e.key === 'ArrowDown' ? 1 : 0
            if (!dir) return
            const options = [...e.currentTarget.querySelectorAll<HTMLButtonElement>('button:not(:disabled)')]
            const index = options.indexOf(e.target as HTMLButtonElement)
            if (index < 0) return
            e.preventDefault()
            const next = options[(index + dir + options.length) % options.length]
            next.focus(); next.click()
          }}>
            {shareOn && <button role="radio" disabled={!!busy} tabIndex={tabPreset === SHARE ? 0 : -1} aria-checked={preset === SHARE} className={`mdl-preset ${preset === SHARE ? 'on' : ''}`} onClick={() => { setPreset(SHARE); setRes(null); setBatch(null); resetUpstream() }}>{t('共享算力')}</button>}
            {presets.map((p) => (
              <button key={p.id} role="radio" disabled={!!busy} tabIndex={tabPreset === p.id ? 0 : -1} aria-checked={preset === p.id} className={`mdl-preset ${preset === p.id ? 'on' : ''}`} onClick={() => pick(p)}>
                <BrandMark kind="model" brandId={brandIdForPreset(p.id)} size={18} className="mdl-preset-brand" />{presetName(p)}
              </button>
            ))}
            {/* WP-2（修 6.2）：API 服务商后面紧接着「本地算力」——查找 Agent Computer 和局域网内的模型。
                旧 Core 没有 models.autosetup / engine_plan 这套能力时不画（画了也接不上）。 */}
            {hasEngineSetup(view) && (
              <button role="radio" disabled={!!busy} tabIndex={tabPreset === LOCAL ? 0 : -1} aria-checked={preset === LOCAL}
                className={`mdl-preset ${preset === LOCAL ? 'on' : ''}`} onClick={() => { setPreset(LOCAL); setRes(null); setBatch(null); resetUpstream() }}>{t('本地算力')}</button>
            )}
          </div>
        </>
      )}
      {isNew && preset === SHARE ? <ShareRedeem code={code} myId={view?.share?.my_id} view={view} ready={!!view?.share?.available} />
        : isNew && preset === LOCAL ? <LocalEngine onDone={() => backFromSource(id)} view={view} onChanged={onChanged} />
        : <>
      <div className="stack mdl-form">
        <label className="mdl-field"><span className="t-caption">{t('名称')}</span>
          <input readOnly={!!busy} className="input sq" value={name} maxLength={40} placeholder={pre && pre.id !== 'custom' ? presetName(pre) : draftModels.length ? draftModels.join(' · ') : t('可不填')} onChange={(e) => setName(e.target.value)} /></label>
        <label className="mdl-field"><span className="t-caption">{t('服务地址')}</span>
          <input readOnly={!!busy} className="input sq" value={url} inputMode="url" spellCheck={false} placeholder="https://…/v1" onChange={(e) => { setUrl(e.target.value); setRes(null); setBatch(null); resetUpstream() }} /></label>
        <label className="mdl-field"><span className="t-caption">{t('密钥')}</span>
          <input readOnly={!!busy} className="input sq" type="password" autoComplete="off" spellCheck={false} value={key}
            placeholder={moved ? t('改了地址要重新填 key') : cur?.key_hint ? t('已保存 ••••{0}，不改就留空', cur.key_hint) : 'sk-…'} onChange={(e) => { setKey(e.target.value); setRes(null) }} /></label>
        {pre?.key_url && <a className="t-caption mdl-keylink" href={pre.key_url} target="_blank" rel="noreferrer">{t('去 {0} 获取 key', presetName(pre))}</a>}
        <div className="mdl-models">
          <div className="mdl-models-head">
            <span className="t-caption mdl-models-label">{multiDraft ? t('模型列表') : t('模型')}</span>
            <div className="mdl-models-actions">
              {isNew && multiDraft && <span className="chip mdl-model-count">{modelCountLabel(draftCount)}</span>}
              <button type="button" className="btn sm mdl-upstream-btn" disabled={!url.trim() || !!busy || hostMoved}
                title={hostMoved ? t('改了地址要重新填 key 后才能获取模型') : undefined} onClick={() => void fetchUpstream()}>
                {busy === 'fetch' ? t('获取中…') : EN ? 'Get models' : '获取模型列表'}
              </button>
            </div>
          </div>
          {multiDraft
            ? <textarea readOnly={!!busy} className="input sq mdl-model-draft" rows={Math.min(6, Math.max(1, draftCount))} value={model} spellCheck={false}
                aria-label={t('模型列表')} placeholder="model-id" onChange={(e) => onDraft(e.target.value)} />
            : <input readOnly={!!busy} className="input sq" value={model} spellCheck={false} aria-label={t('模型')} placeholder="model-id" onChange={(e) => onDraft(e.target.value)} />}
          {multiDraft && <p className="t-caption mdl-models-help">{EN ? 'Enter one model name per line or select from the list.' : '每行填写一个模型名，也可以从列表中选择。'}</p>}
          {upstreamNotice && <p className="t-caption mdl-upstream-note" role="status">{upstreamNotice}</p>}
          {upstreamError && <p className="t-caption mdl-models-err" role="alert">{upstreamError}</p>}
          {upstreamModels.length > 1 && (
            <div className="mdl-upstream">
              <div className="mdl-upstream-head">
                <span className="t-body mdl-upstream-title">{t('模型列表')}</span>
                {multiDraft && selectedUpstream > 0 && <button type="button" className="link-btn t-caption" disabled={!!busy} onClick={clearSelected}>{t('清空已选')}</button>}
              </div>
              <input readOnly={!!busy} className="input sq mdl-upstream-search" type="search" value={upstreamQuery} spellCheck={false}
                placeholder={t('搜索模型')} aria-label={t('搜索模型')} onChange={(e) => setUpstreamQuery(e.target.value)} />
              {filteredUpstream.length === 0 ? <p className="t-caption mdl-upstream-empty">{t('没有匹配的模型')}</p> : (
                <ul className="mdl-upstream-list">
                  {filteredUpstream.map((m) => {
                    const checked = multiDraft ? draftModels.includes(m.id) : model.trim() === m.id
                    const meta = [m.name && m.name !== m.id ? m.name : '', m.owned_by || ''].filter(Boolean).join(' · ')
                    return (
                      <li key={m.id}>
                        <label className="mdl-upstream-item">
                          <input type={multiDraft ? 'checkbox' : 'radio'} name={multiDraft ? undefined : `mdl-upstream-${id}`} checked={checked} disabled={!!busy}
                            onChange={() => {
                              if (multiDraft) onDraft(toggleDraftModel(model, m.id))
                              else if (!checked) onDraft(m.id)
                            }} />
                          <span className="mdl-upstream-text">
                            <span className="t-body mdl-upstream-id">{m.id}</span>
                            {meta && <span className="t-caption mdl-upstream-meta">{meta}</span>}
                          </span>
                        </label>
                      </li>
                    )
                  })}
                </ul>
              )}
            </div>
          )}
        </div>
        {localOwn && (
          <label className="mdl-field"><span className="t-caption">{t('该来源并发上限（可选）')}</span>
            <input readOnly={!!busy} className="input sq" value={maxInflight} inputMode="numeric"
              placeholder={cur?.resource?.auto ? t('自动（当前 {0} 个）', cur.resource.max_inflight) : t('自动（跟随模型并发）')}
              onChange={(e) => setMaxInflight(e.target.value)} />
            {maxInflightInvalid && <span className="t-caption mdl-models-err" role="alert">{t('填 1 到 4096 之间的整数，留空按自动')}</span>}
          </label>
        )}
      </div>
      {!isNew && cur && <PrefRows s={cur} />}
      {!isNew && cur?.concurrency && <ConcRows s={cur} v={view?.concurrency?.main === cur.id ? view.concurrency : undefined} showResource={false} />}
      {!multi && (busy === 'test' || busy === 'full' || busy === 'save' || res) && (
        <>
          <h2 className="t-section">{t('测试结果')}</h2>
          <div className="list-rows sq set-group">
            {(['reply', 'tools', 'json_schema', 'vision'] as const).map((k) => {
              const ck = res?.checks.find((x) => x.id === k)
              const st = !res ? 'run' : !ck || ck.state === 'skipped' ? 'skip' : ck.ok ? 'ok' : ck.required === false ? 'warn' : 'bad'
              return (
                <div key={k} className="set-row dev-row mdl-check">
                  <CheckMark state={st} />
                  <span className="grow t-body">{CHECK_LABEL[k]}{st === 'warn' && k !== 'reply' && k !== 'tools' && <span className="t-caption dev-sub"> {CHECK_WARN[k]}</span>}</span>
                  <span className="t-caption">{st === 'run' ? t('测试中…') : st === 'skip' ? t('未测') : `${(ck!.ms / 1000).toFixed(1)} s`}</span>
                </div>
              )
            })}
          </div>
          {res && !res.ok && res.error && (
            <div className="list-rows sq set-group mdl-err">
              <ErrRow result={res} />
            </div>
          )}
          {(busy === 'test' || busy === 'full' || res?.checks.some((x) => ENGINE_IDS.includes(x.id as EngineCheckId))) && <EngineRows res={busy === 'save' ? null : res} />}
        </>
      )}
      {batch && batch.length > 0 && (
        <>
          <h2 className="t-section">{batchKind === 'save' ? t('保存结果') : t('测试结果')}</h2>
          <div className="list-rows sq set-group">
            {batch.map((row) => (
              <div key={row.model} className="set-row dev-row mdl-check">
                <CheckMark state={row.state} />
                <span className="grow dev-text">
                  <span className="t-body mdl-upstream-id">{row.model}</span>
                  {row.state === 'bad' && row.reason && <span className="t-caption mdl-err-title">{row.reason}</span>}
                </span>
                <span className="t-caption">{row.state === 'run' ? (batchKind === 'save' ? t('保存中…') : t('测试中…')) : batchKind === 'save' ? (row.state === 'ok' ? t('已保存') : t('失败')) : (row.state === 'ok' ? t('通过') : t('失败'))}</span>
              </div>
            ))}
          </div>
        </>
      )}
      <div className="row mdl-actions">
        <button className="btn" disabled={!ready || !!busy} onClick={() => test()}>{busy === 'test' ? t('测试中…') : t('测试')}</button>
        <button className="btn" disabled={!ready || !!busy} onClick={() => test('full')} title={t('生成到输出上限、用长输入实测上下文，要几十秒到几分钟')}>{busy === 'full' ? t('测试中…') : t('完整测试')}</button>
        <button className="btn primary" disabled={!ready || !!busy} onClick={() => save()}>{busy === 'save' ? t('测试中…') : t('测试并保存')}</button>
      </div>
      </>}
      {bgAsk && (
        <Dialog title={t('后台也用付费 key')} onClose={() => void answerBg(false)}>
          <p className="t-body">{ASK_TEXT()}</p>
          <div className="row dev-actions">
            <button className="btn" onClick={() => void answerBg(false)}>{t('只在我说话时用')}</button>
            <button className="btn primary" onClick={() => void answerBg(true)}>{t('后台也用')}</button>
          </div>
        </Dialog>
      )}
      {plainAsk && (
        <Dialog title={t('这个地址不加密')} onClose={cancelPlainAsk}>
          <p className="t-body">{plainAsk.msg}</p>
          <div className="row dev-actions">
            <button className="btn" onClick={cancelPlainAsk}>{t('取消')}</button>
            <button className="btn danger" onClick={() => { const run = plainAsk.run; setPlainAsk(null); run() }}>{t('仍要使用')}</button>
          </div>
        </Dialog>
      )}
      {!isNew && cur && (
        <div className="list-rows sq set-group">
          <button className="set-row" disabled={!!busy} onClick={() => setAskRemove(true)}><span className="grow t-body mdl-remove">{t('删除这个来源')}</span></button>
        </div>
      )}
      {askRemove && (
        <Dialog title={t('删除 {0}？', cur?.name ?? '')} onClose={() => setAskRemove(false)}>
          <p className="t-body">{t('保存在服务器上的 key 会一起删掉。')}</p>
          <div className="row dev-actions">
            <button className="btn" onClick={() => setAskRemove(false)}>{t('取消')}</button>
            <button className="btn danger" disabled={busy === 'remove'} onClick={remove}>{t('删除')}</button>
          </div>
        </Dialog>
      )}
    </div>
  )
}

/** 「思考模式」「识图」两个开关（design-trace）：存进这个来源，立即生效，不用再测试保存；旧 Core 不带这两项时不画 */
function PrefRows({ s }: { s: Source }) {
  const c = useCore()
  const [busy, setBusy] = useState(false)
  const th = thinkingRow(s.thinking)
  const vi = visionRow(s.vision)
  if (!th && !vi) return null
  const set = async (p: { thinking?: boolean; vision?: boolean | null }) => {
    setBusy(true)
    try { await c.request('models.prefs.set', { id: s.id, ...p }) } catch (x) { toast(userMessage(x), { tone: 'bad' }) } finally { setBusy(false) }
  }
  return (
    <div className="list-rows sq set-group">
      {th && <label className={'set-row dev-row' + (th.disabled ? ' off' : '')}>
        <span className="grow dev-text"><span className="t-body">{t('思考模式')}</span><span className="t-caption dev-sub">{th.sub}</span></span>
        <Switch on={th.checked} disabled={busy || th.disabled} label={t('思考模式')} onChange={() => void set({ thinking: !th.checked })} />
      </label>}
      {vi && <label className="set-row dev-row">
        <span className="grow dev-text"><span className="t-body">{t('识图')}</span><span className="t-caption dev-sub">{vi.sub}</span>
          {vi.manual && <button className="link-btn t-caption mdl-auto" disabled={busy} onClick={(e) => { e.preventDefault(); void set({ vision: null }) }}>{t('改回自动判断')}</button>}</span>
        <Switch on={vi.checked} disabled={busy} label={t('识图')} onChange={() => void set({ vision: !vi.checked })} />
      </label>}
    </div>
  )
}

/** 朋友分享的算力：后台（主动消息、定时任务、整理记忆…）默认不用，这里打开才用（models.prefs.set bg_share）；旧 Core 不带 bg_share 字段时不画 */
function BgShareRow({ s }: { s: Source }) {
  const c = useCore()
  const [busy, setBusy] = useState(false)
  if (s.bg_share === undefined) return null
  const set = async (v: boolean) => {
    setBusy(true)
    try { await c.request('models.prefs.set', { id: s.id, bg_share: v }) } catch (x) { toast(userMessage(x), { tone: 'bad' }) } finally { setBusy(false) }
  }
  return (
    <div className="list-rows sq set-group">
      <label className="set-row dev-row">
        <span className="grow dev-text"><span className="t-body">{t('后台也用这个算力')}</span>
          <span className="t-caption dev-sub">{t('默认只在你聊天和交代的事里用朋友的算力；主动消息、定时任务、整理记忆这些后台的活不用。打开后它们也会用。')}</span></span>
        <Switch on={s.bg_share} disabled={busy} label={t('后台也用这个算力')} onChange={() => void set(!s.bg_share)} />
      </label>
    </div>
  )
}

/** 列表页：聊天顺序里第一个自己的后端。旧 Core、只用付费 / 朋友分享时不画。 */
function ConcMain({ view, rows }: { view?: View | null; rows: Source[] }) {
  const main = view?.concurrency?.main
  const s = main ? rows.find((x) => x.id === main) : undefined
  if (!s?.concurrency || !view?.concurrency) return null
  return <ConcRows s={s} v={view.concurrency} name={srcName(s)} />
}

/** 当前模型并发数立即生效。主模型还显示后台任务和朋友共享请求的上限。 */
export function ConcRows({ s, v, name, showResource = true }: { s: Source; v?: ConcView; name?: string; showResource?: boolean }) {
  const c = useCore()
  const [busy, setBusy] = useState(false)
  const k = s.concurrency
  if (!k) return null
  const put = async (p: Record<string, number | null>) => {
    setBusy(true)
    try { await c.request('models.prefs.set', { id: s.id, ...p }); return true }
    catch (x) { toast(userMessage(x), { tone: 'bad' }); return false }
    finally { setBusy(false) }
  }
  // 输入完整数字后再提交。只有来源上限有硬上界，其余上限由模型决定。
  const limit = (field: string, label: string, value: number | null, placeholder?: string) => {
    const source = field === 'max_inflight'
    return <input key={`${s.id}:${field}:${value}`} className="input sq" style={{ width: '6em' }}
      type="number" min={source ? MAX_INFLIGHT_MIN : 1} max={source ? MAX_INFLIGHT_MAX : undefined} step={1}
      defaultValue={value ?? ''} placeholder={placeholder} disabled={busy} aria-label={label}
      onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); e.currentTarget.blur() } }}
      onBlur={async e => {
        const input = e.currentTarget
        if (!input.validity.valid) {
          toast(input.validationMessage, { tone: 'bad' })
          input.value = input.defaultValue
          return
        }
        const n = input.value === '' ? null : input.valueAsNumber
        if (n === null) input.value = input.defaultValue
        if (n !== value && !await put({ [field]: n })) input.value = input.defaultValue
      }} />
  }
  const down = concDownLine(k)
  const meas = concMeasuredLine(k)
  const rowsView: ConcView | undefined = v ? { ...v, total: v.total ?? (k.now > 0 ? k.now : k.set) } : undefined
  return (
    <>
      {name && <h2 className="t-section">{name}</h2>}
      <div className="list-rows sq set-group">
        <div className="set-row dev-row">
          <div className="grow dev-text"><span className="t-body">{CONC_TITLE}</span>
            {meas && <details className="t-caption"><summary>{t('详情')}</summary>{meas}</details>}
            {k.value != null && <button className="link-btn t-caption mdl-auto" disabled={busy} onClick={(e) => { e.preventDefault(); void put({ concurrency: null }) }}>{t('改回默认')}</button>}
            {down && <span className="t-caption lp-warn" role="status">{down}</span>}</div>
          {limit('concurrency', CONC_TITLE, k.value ?? k.set)}
        </div>
        {showResource && s.resource && (
          <div className="set-row dev-row">
            <span className="grow dev-text">
              <span className="t-body">{SOURCE_CAP_TITLE}</span>
              {s.resource.auto ? <span className="t-caption dev-sub">{t('自动')}</span>
                : <button className="link-btn t-caption mdl-auto" disabled={busy} onClick={() => void put({ max_inflight: null })}>{RESET_AUTO}</button>}
            </span>
            {limit('max_inflight', SOURCE_CAP_TITLE, s.resource.max_inflight)}
          </div>
        )}
        {rowsView && derivedRows(rowsView).map((r) => (
          <div key={r.key} className="set-row dev-row">
            <span className="grow dev-text"><span className="t-body">{r.label}</span>
              {r.fixed && r.editable && <button className="link-btn t-caption mdl-auto" disabled={busy}
                aria-label={`${RESET_AUTO} · ${r.label}`} onClick={() => void put({ [r.key]: null })}>{RESET_AUTO}</button>}
            </span>
            {r.editable
              ? limit(r.key, r.label, r.n, r.value)
              : <span className="t-body">{r.value}</span>}
          </div>
        ))}
      </div>
    </>
  )
}

/** 「自动查找」：Core 探本机和局域网里的引擎（models.discover），列出来点「接上」/「启动并使用」/「验证并使用」。
 *  「让 mili 帮我配/恢复」始终调用 Core 原生 models.recover({action:"inspect"})，不依赖任何可用聊天模型，
 *  不切聊天、不发 chat.stream、不写主聊天草稿。 */
function AutoFind({ view, onChanged, found, setFound }: {
  view?: View | null; onChanged?: () => void; found: DiscoverResult | null; setFound: (d: DiscoverResult) => void
}) {
  const c = useCore()
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const recState = view?.recovery?.state || ''
  const recSig = `${recState}|${view?.recovery?.operation_id || ''}|${view?.order_rev ?? ''}`
  const lastRecSig = useRef('')
  const hasFound = !!found
  useEffect(() => {
    if (!hasFound) { lastRecSig.current = recSig; return }
    // 恢复操作阶段推进只刷新 models.list，不反复全量 discover / 扫局域网；终态再刷新引擎列表。
    if (recState === 'running') { lastRecSig.current = recSig; return }
    if (lastRecSig.current && lastRecSig.current !== recSig) {
      let live = true
      c.request<DiscoverResult>('models.discover', { lan: true }, ENGINE_MS)
        .then((d) => { if (live) { setFound(d); setErr('') } })
        .catch((e) => { if (live && !noEngineSetup(e)) setErr(userMessage(e)) })
      lastRecSig.current = recSig
      return () => { live = false }
    }
    lastRecSig.current = recSig
  }, [recSig, recState, hasFound, c])
  if (!hasEngineSetup(view)) return null
  const reload = () => {
    onChanged?.()
    if (!found) return
    c.request<DiscoverResult>('models.discover', { lan: true }, ENGINE_MS)
      .then((d) => { setFound(d); setErr('') })
      .catch((e) => { if (!noEngineSetup(e)) setErr(userMessage(e)) })
  }
  const find = async () => {
    setBusy(true); setErr('')
    try {
      setFound(await c.request<DiscoverResult>('models.discover', { lan: true }, ENGINE_MS))
    } catch (e) {
      if (noEngineSetup(e)) setErr(t('当前服务器版本不支持查找模型引擎，请更新 Familiar。'))
      else setErr(userMessage(e))
      toast(noEngineSetup(e) ? t('当前服务器版本不支持查找模型引擎，请更新 Familiar。') : userMessage(e), { tone: 'bad' })
    } finally { setBusy(false) }
  }
  const engines = found ? sortEngines(found.engines) : []
  const findSub = busy ? searchingLine(true) : err || (!found ? (EN ? 'Search the Agent Computer and local network' : '查找 Agent Computer 和局域网里的引擎') : engines.length ? t('找到 {0} 个', engines.length) : autosetupLine({ status: 'none' }, true))
  const machine = machineLine(found?.machine)
  return (
    <>
      <h2 className="t-section">{t('自动查找')}</h2>
      <div className="list-rows sq set-group">
        <button className="set-row dev-row" disabled={busy} onClick={() => void find()}>
          <Icon name="search" size={24} /><span className="grow dev-text"><span className="t-body mdl-add">{t('查找模型引擎')}</span><span className="t-caption dev-sub">{findSub}</span></span>
        </button>
        <EngineList engines={engines} view={view} onAdopted={reload} onStarted={reload} onChanged={reload} />
      </div>
      {machine && <p className="t-caption dev-muted mdl-hint">{t('Agent Computer')} · {machine}</p>}
    </>
  )
}

/** 引擎自检四项（Core models.test 第 4–7 项）：不是必过项，不通过只提醒；每项下面一句 Core 给的原因 */
export function EngineRows({ res }: { res: TestResult | null }) {
  return (
    <>
      <h2 className="t-section">{t('引擎自检')}</h2>
      <div className="list-rows sq set-group">
        {ENGINE_IDS.map((k) => {
          const ck = res?.checks.find((x) => x.id === k)
          const detail = modelMessage(ck?.detail)
          const m = ck ? engineMark(ck.state, ck.ok) : { cls: 'skip' as const, word: res ? t('未测') : t('测试中…') }
          return (
            <div key={k} className="set-row dev-row mdl-check">
              <CheckMark state={ck ? m.cls : res ? 'skip' : 'run'} />
              <span className="grow dev-text">
                <span className="t-body">{k === 'cancel' ? (EN ? 'Cancel a tool request' : '取消工具请求') : ENGINE_LABEL[k]}</span>
                {detail && <span className="t-caption dev-sub">{detail}</span>}
              </span>
              <span className="t-caption">{m.word || (ck && ck.ms ? `${(ck.ms / 1000).toFixed(1)} s` : '')}</span>
            </div>
          )
        })}
      </div>
    </>
  )
}

/** 列表底部「分享」分组：compute_share 模块（分享方 Core）开着才显示 */
/** 官方免费算力（CONTRACT models.free_compute）：开关开着「一键使用」走算力链接兑换同一条路；关着（默认）整行不画 */
function FreeComputeRow({ fc }: { fc?: FreeCompute }) {
  const c = useCore()
  const [busy, setBusy] = useState(false)
  const e = freeComputeEntry(fc)
  if (!fc || !e) return null
  const use = async () => {
    setBusy(true)
    try {
      const r = await c.request<{ ok: boolean; error?: string }>('models.free_compute.use', {}, 30_000)
      if (r.ok) toast(t('已加入使用顺序第一位，可以直接聊天'))
      else toast(modelMessage(r.error) || t('没有成功，请稍后再试'), { tone: 'bad' })
    } catch (x) { toast(userMessage(x), { tone: 'bad' }) } finally { setBusy(false) }
  }
  return (
    <div className="list-rows sq set-group">
      <div className="set-row dev-row">
        <span className="grow dev-text"><span className="t-body">{fc.name || t('官方免费算力')}</span><span className="t-caption dev-sub">{e.sub}</span></span>
        <button className="btn sm" disabled={e.disabled || busy} onClick={() => void use()}>{busy ? t('正在加入…') : e.label}</button>
      </div>
    </div>
  )
}

/** 主力（平台 / 共享 / 本机局域网模型）不可用时，排在后面的付费 key 怎么办（CONTRACT「付费来源闸门」）；聊天里答过一次的也在这里改 */
function PaidPolicyRow({ policy }: { policy?: PaidPolicy }) {
  const c = useCore()
  if (!policy) return null
  const set = async (p: PaidPolicy) => {
    try { await c.request('models.paid_fallback.set', { policy: p }) } catch (x) { toast(userMessage(x), { tone: 'bad' }) }
  }
  return (
    <div className="list-rows sq set-group">
      <label className="set-row dev-row">
        <span className="grow dev-text"><span className="t-body">{t('主力不可用时')}</span><span className="t-caption dev-sub">{t('要不要改用你自己的付费 key')}</span></span>
        <select className="input sq" style={{ width: 'auto', padding: '2px 8px' }} value={policy} onChange={(x) => void set(x.target.value as PaidPolicy)}>
          {(Object.keys(PAID_POLICY_LABEL) as PaidPolicy[]).map((k) => <option key={k} value={k}>{PAID_POLICY_LABEL[k]}</option>)}
        </select>
      </label>
    </div>
  )
}

/** 后台也用付费 key（T-066）：默认关；开着时给每日上限（同「后台在做什么」那一行）和今天已用多少（约多少钱） */
function BgPaidRow({ v }: { v?: BgPaid }) {
  const c = useCore()
  const [busy, setBusy] = useState(false)
  if (!v) return null
  const set = async (p: { on?: boolean; cap?: number | null }) => {
    setBusy(true)
    try { await c.request('models.bg_paid.set', p) } catch (x) { toast(userMessage(x), { tone: 'bad' }) } finally { setBusy(false) }
  }
  const held = heldLine(v)
  return (
    <div className="list-rows sq set-group">
      <label className="set-row dev-row">
        <span className="grow dev-text"><span className="t-body">{t('后台也用付费 key')}</span>
          <span className="t-caption dev-sub">{t('定时任务、记忆整理这类后台的事也用你的付费 key，按 key 计费')}</span></span>
        <Switch on={v.on} disabled={busy} label={t('后台也用付费 key')} onChange={() => void set({ on: !v.on })} />
      </label>
      {v.on && <label className="set-row dev-row">
        <span className="grow dev-text"><span className="t-body">{t('每日上限')}</span><span className="t-caption dev-sub">{todayLine(v)}</span>
          {held && <span className="t-caption lp-warn">{held}</span>}</span>
        <select className="input sq" style={{ width: 'auto', padding: '2px 8px' }} value={v.cap} disabled={busy}
          onChange={(x) => { const n = Number(x.target.value); void set({ cap: n === v.cap_default ? null : n }) }}>
          {capOptions(v.cap).map((n) => <option key={n} value={n}>{capLabel(n, v)}</option>)}
        </select>
      </label>}
    </div>
  )
}

function ShareEntry() {
  const mods = useModules()
  return mods.compute_share?.enabled === true ? <ShareEntryRow /> : null // 表里没有 = 旧 Core / 分享方模块没合入：不显示
}
function ShareEntryRow() {
  const v = useQuery<ShareListing>('share.list', {}, ['share.updated'])
  const sub = v.data ? shareStatusLine(shareStatus(v.data), t, (n) => fmtAmount(n, t)) : ''
  return (
    <>
      <h2 className="t-section">{t('分享')}</h2>
      <div className="list-rows sq set-group">
        <button className="set-row dev-row" onClick={() => go('settings', { p: 'share' })}>
          <Icon name="share" size={24} /><span className="grow dev-text"><span className="t-body">{t('分享我的算力')}</span><span className="t-caption dev-sub">{sub}</span></span>
          <span className="set-chev"><Icon name="chev" /></span>
        </button>
      </div>
    </>
  )
}

/** 「+ 添加模型来源」→「本地算力」：只问一次安装计划并把它递給 EngineInstall（不再内部重复请求）；
 *  discover 找本机和局域网的引擎，交给 EngineList 按 Core actions 执行接上/启动并使用/验证并使用。 */
function LocalEngine({ onDone, view, onChanged }: { onDone: () => void; view?: View | null; onChanged?: () => void }) {
  const c = useCore()
  const [plan, setPlan] = useState<EnginePlan | null>(null)
  const [planErr, setPlanErr] = useState('')
  const [found, setFound] = useState<DiscoverResult | null>(null)
  const [foundErr, setFoundErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [tick, setTick] = useState(0)
  const recState = view?.recovery?.state || ''
  const recSig = `${recState}|${view?.recovery?.operation_id || ''}|${view?.order_rev ?? ''}`
  const lastRecSig = useRef('')
  const hasFound = !!found
  // 首次仅查 Agent Computer。显式点击查找才扫描局域网。
  const local = useQuery<DiscoverResult>('models.discover', {}, ['models.updated'])
  const discovered = found ?? local.data
  useEffect(() => {
    let live = true
    setPlanErr('')
    c.request<EnginePlan>('models.engine_plan', {}, 60_000)
      .then((p) => { if (live) setPlan(p) })
      .catch((e) => { if (live) { setPlan(null); setPlanErr(userMessage(e)) } })
    return () => { live = false }
  }, [c, tick])
  useEffect(() => {
    if (!hasFound) { lastRecSig.current = recSig; return }
    if (recState === 'running') { lastRecSig.current = recSig; return }
    if (lastRecSig.current && lastRecSig.current !== recSig) {
      let live = true
      c.request<DiscoverResult>('models.discover', { lan: true }, ENGINE_MS)
        .then((d) => { if (live) { setFound(d); setFoundErr('') } })
        .catch((e) => { if (live && !noEngineSetup(e)) setFoundErr(userMessage(e)) })
      lastRecSig.current = recSig
      return () => { live = false }
    }
    lastRecSig.current = recSig
  }, [recSig, recState, hasFound, c])
  const find = async () => {
    setBusy(true); setFoundErr('')
    try { setFound(await c.request<DiscoverResult>('models.discover', { lan: true }, ENGINE_MS)) }
    catch (e) {
      const msg = noEngineSetup(e) ? t('当前服务器版本不支持查找模型引擎，请更新 Familiar。') : userMessage(e)
      setFoundErr(msg); toast(msg, { tone: 'bad' })
    } finally { setBusy(false) }
  }
  const reload = () => { onChanged?.(); setTick((n) => n + 1); if (found) void find() }
  const installable = showInstall(plan)
  const installing = installInFocus(plan, view)
  const engines = installEngineRows(discovered?.engines ?? [], installing)
  const localIds = localActionSourceIds(discovered)
  const connect = !installing && localEngineToConnect(engines, view)
  const why = plan && !installable && !showUnavailable(plan) ? unavailableLine(plan) : ''
  return (
    <>
      <RecoveryPanel view={view} onChanged={reload} onDone={onDone} onPoll={refreshModelsList} localIds={localIds}
        visibleEngines={engines} installFocused={installing}
        onDiscoverResult={(list) => setFound((prev) => ({ engines: list as DiscoverResult['engines'], machine: prev?.machine ?? {}, scanned_lan: prev?.scanned_lan ?? false, ms: prev?.ms ?? 0 }))} />
      <div className="list-rows sq set-group">
        {!connect && (!discovered && !local.error && !installing
          ? <div className="set-row dev-row" role="status">{searchingLine(false)}</div>
          : planErr
          ? <div className="set-row dev-row" role="alert"><Icon name="warn" size={24} /><span className="grow dev-text"><span className="t-body">{t('读不到本机安装条件')}</span><span className="t-caption mdl-err-title">{planErr}</span></span><button className="btn sm" onClick={() => setTick((n) => n + 1)}>{t('重试')}</button></div>
          : plan ? <EngineInstall known={plan} view={view} onDone={onDone} onChanged={reload} />
            : <div className="set-row dev-row" role="status"><span className="t-caption dev-sub">{EN ? 'Checking installation requirements on the Agent Computer…' : '正在检查 Agent Computer 的安装条件…'}</span></div>)}
        {!connect && (discovered || local.error) && why && (
          <div className="set-row dev-row">
            <Icon name="cpu" size={24} />
            <span className="grow dev-text"><span className="t-body">{EN ? 'The Agent Computer cannot install this engine' : 'Agent Computer 无法安装这个引擎'}</span><span className="t-caption dev-sub">{why}</span></span>
          </div>
        )}
        <button className="set-row dev-row" disabled={busy} onClick={() => void find()}>
          <Icon name="search" size={24} />
          <span className="grow dev-text"><span className="t-body mdl-add">{EN ? 'Search the Agent Computer and local network' : '查找 Agent Computer 和局域网里的引擎'}</span>
            <span className="t-caption dev-sub">{busy ? searchingLine(true) : found ? (engines.length ? t('找到 {0} 个', engines.length) : autosetupLine({ status: 'none' }, true)) : ''}</span></span>
        </button>
        {foundErr && <div className="set-row dev-row" role="alert"><Icon name="warn" size={24} /><span className="grow dev-text"><span className="t-caption mdl-err-title">{foundErr}</span></span><button className="btn sm" onClick={() => void find()}>{t('重试')}</button></div>}
        <EngineList engines={engines} view={view} onAdopted={onDone} onStarted={onDone} onChanged={reload} />
      </div>
      <div className="row mdl-actions">
        <button className="btn" onClick={onDone}>{t('返回模型列表')}</button>
      </div>
    </>
  )
}

/** V-R2 / V-R3：填算力链接 → 兑换（成功直接排到使用顺序第一位）→「10B token 已到账」卡 [开始用] [设为默认]；下面是「我的分享号」 */
function ShareRedeem({ code: preset, myId, view, ready }: { code?: string | null; myId?: string; view?: View | null; ready: boolean }) {
  const c = useCore()
  const [code, setCode] = useState(preset || '')
  const [busy, setBusy] = useState<'paste' | 'redeem' | 'add' | 'default' | null>(null)
  const [res, setRes] = useState<Redeem | null>(null)
  // 「bad_code」有两个来源：本地格式校验（框下说要长什么样）和通道回的（本地认得出这个格式，说明对不上的是通道那一版）。
  // 记下这次是不是通道回的，别让通道的问题被说成「你抄错了」（BUG-09）
  const [badFromRpc, setBadFromRpc] = useState(false)
  const norm = findCode(code)
  const redeem = async () => {
    if (!norm) return
    setBusy('redeem'); setRes(null); setBadFromRpc(false)
    try {
      setRes(await c.request<Redeem>('models.share_redeem', { code: norm, name: deviceName() }, 30_000))
      // 请求本身没回来（等太久、断线、旧 Core 报错）也写在框里、按钮变「再试一次」：以前只弹一下提示，按钮转一圈恢复原样，看不出差哪一步
    } catch (e) { const code = (e as { code?: string })?.code || 'internal'; setBadFromRpc(code === 'bad_code'); setRes({ ok: false, code, error: code === 'timeout' ? t('等了 30 秒没等到结果') : userMessage(e) }) } finally { setBusy(null) }
  }
  // 粘贴兑换先只预览对方的分享，点「加入使用顺序」才生效：和 Android、剪贴板 / 链接的「接受算力分享」一样只确认这一次（S20）
  const add = async () => {
    if (!res?.ok || !res.pending_id || !norm) return
    setBusy('add')
    try {
      const v = await c.request<{ id: string }>('models.share_add', { pending_id: res.pending_id }, ADD_TIMEOUT_MS)
      dismissCode(norm)
      setRes({ ...res, id: v.id, added: true, replaced: !!res.replaces })
      toast(t('已加入使用顺序'), { tone: 'ok' })
    } catch (e) {
      // 按原因说话（超时 / 连不上 / 时间不准 / 算力链接不能用…），预览还留着就再点一次；预览放太久过期了就回到「重新兑换」
      const f = addFailure(e)
      if (f.code === 'preview_expired') setRes(null)
      toast(f.kind ? shareFailText(f.kind).title : f.raw || userMessage(e), { tone: 'bad' })
    } finally { setBusy(null) }
  }
  // 设为默认 = 只用这一份：别的来源都停用（列表里随时可以再打开）
  const makeDefault = async () => {
    if (!res?.ok || !res.id || !view) return
    setBusy('default')
    try {
      await c.request('models.order', { disabled: view.sources.filter((x) => x.id !== res.id).map((x) => x.id) })
      toast(t('已设为默认，只用这份算力'), { tone: 'ok' }); go('chat')
    } catch (e) { toast(userMessage(e), { tone: 'bad' }); setBusy(null) }
  }
  const paste = async () => {
    setBusy('paste')
    try {
      const x = await pasteCode()
      if (x) { setCode(x); setRes(null); setBadFromRpc(false) } else toast(t('剪贴板里没有算力链接'), { tone: 'bad' })
    } finally { setBusy(null) }
  }
  const lim = res?.ok ? res.limits || {} : {}
  const line = res?.ok ? cardLine(res.mode, { total: lim.total_tokens || null, daily: lim.daily_tokens || null, until: lim.expires_at ? fmtDate(lim.expires_at).slice(0, 5) : null, seats: lim.concurrency }) : ''
  return (
    <>
      {!ready && <ShareRelayCard need />}
      <div className="stack mdl-form">
        <label className="card sq shr-field"><span className="grow dev-text"><span className="t-caption dev-sub">{t('算力链接')}</span>
          <input className="shr-bare shr-code" readOnly={!!busy} value={code} spellCheck={false} autoCapitalize="characters" placeholder="FAMILIAR-XXXX-XXXX-XXXX-XXXX"
            onChange={(e) => { setCode(e.target.value); setRes(null); setBadFromRpc(false) }}
            onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing && ready && norm && !busy && !res?.ok) void redeem() }} /></span>
          <button type="button" className="link-btn" disabled={!!busy} onClick={paste}>{t('粘贴')}</button></label>
        {/* 格式不对时兑换键在本地就灰了，走不到 Core 的 bad_code：直接在框下说算力链接长什么样（空着不提示，同 Android） */}
        {badCodeFormat(code) && <p className="t-caption mdl-err-title" role="alert">{SHARE_HINT.bad_code}</p>}
        {/* 「兑换」紧跟算力链接框：以前排在「我的分享号」和下面那个通道地址框之后，视线被通道框带走（BUG-05） */}
        {!res?.ok && <div className="row mdl-actions">
          <button className="btn primary" disabled={!ready || !norm || !!busy} onClick={redeem}>{busy === 'redeem' ? t('兑换中…') : res ? t('再试一次') : t('兑换')}</button>
        </div>}
      </div>
      {res?.ok ? <>
        <ShareCard kind="ok" pending={!res.added} mode={res.mode} who={res.label} total={lim.total_tokens || null} daily={lim.daily_tokens || null} line={line} code={norm ? shortCode(norm) : ''} noCodeCopy used={t('今天已用 {0}', fmtTokens(res.usage?.today ?? 0, EN))}
          after={afterShareLine(view?.sources ?? [], view?.paid_fallback?.policy, t, res.id ?? res.replaces)} />
        {res.added ? <>
          <p className="t-caption dev-muted mdl-hint">{res.replaced ? t('这个分享已经在使用顺序里，已原位替换。') : t('已排在使用顺序第一位。「设为默认」= 只用这一份，不再按顺序切换。')}</p>
          <div className="row mdl-actions">
            <button className="btn" disabled={!!busy} onClick={makeDefault}>{t('设为默认')}</button>
            <button className="btn primary" disabled={!!busy} onClick={() => go('chat')}>{t('开始用')}</button>
          </div>
        </> : <>
          <p className="t-caption dev-muted mdl-hint">{res.replaces ? t('这个分享已经在使用顺序里，加入后替换原来那条。') : t('加入后排在使用顺序第一位。')}</p>
          <div className="row mdl-actions">
            <button className="btn" disabled={!!busy} onClick={() => setRes(null)}>{t('取消')}</button>
            <button className="btn primary" disabled={!!busy} onClick={add}>{busy === 'add' ? t('加入中…') : t('加入使用顺序')}</button>
          </div>
        </>}
      </> : <>
        {res && !res.ok && (
          <div className="list-rows sq set-group mdl-err">
            <div className="set-row dev-text"><span className={res.code === 'pending' ? 't-body' : 't-body mdl-err-title'}>{res.code === 'pending' ? modelMessage(res.error) : t('兑换失败：{0}', modelMessage(res.error) || t('没有成功，请稍后再试'))}</span>
              <span className="t-caption dev-sub">{shareHint(res, badFromRpc)}</span></div>
          </div>
        )}
        {myId && <>
          <h2 className="t-section">{t('我的分享号')}</h2>
          <div className="list-rows sq set-group">
            <div className="set-row dev-row"><span className="grow dev-text"><span className="t-body shr-code shr-strong">{prettyId(myId)}</span>
              <span className="t-caption dev-sub">{t('对方要「指定的人」分享给你时，把这个发给他。只代表这台设备，换设备要重新发。')}</span></span>
              <button className="link-btn" onClick={() => copyNow(prettyId(myId)).then(() => toast(t('已复制'), { tone: 'ok' })).catch(() => toast(t('复制失败'), { tone: 'bad' }))}>{t('复制')}</button></div>
          </div>
        </>}
        {ready && <ShareRelayCard />}
      </>}
    </>
  )
}
const SHARE_HINT: Record<string, string> = {
  wrong_code: t('检查算力链接有没有抄错。'),
  revoked: t('请对方重新生成一个算力链接。'), expired: t('请对方重新生成一个算力链接。'), kicked: t('需要对方重新分享给你。'),
  owner_offline: EN ? 'Try again when the owner is online.' : '等对方上线后再试。', rate_limited: t('试错次数太多，等一会儿再试。'), bad_code: t('算力链接形如 FAMILIAR-XXXX-XXXX-XXXX-XXXX。'),
  timeout: EN ? 'Check the Agent Computer’s network connection and try again.' : '请检查 Agent Computer 的网络后重试。',
  disconnected: t('这里和 Familiar 的连接断了，连上后点「再试一次」。'), offline: t('这里和 Familiar 的连接断了，连上后点「再试一次」。'),
}
/** 通道回的 `bad_code`：本地 `badCodeFormat` 认得出这个算力链接，说明对不上的是通道那一版的格式（旧通道不剥 FAMILIAR- 前缀），
 *  不是用户抄错——此时再说「形如 FAMILIAR-XXXX-…」等于让他去改一个本来就对的算力链接（BUG-09） */
const SHARE_HINT_BAD_CODE_RPC = t('通道和当前版本的算力链接格式对不上，请检查通道地址或稍后再试。')
/** 兑换失败时框下那句：`bad_code` 按来源分两档（本地校验 / 通道回的），其余码照 SHARE_HINT */
function shareHint(r: Redeem, fromRpc: boolean): string {
  if (r.ok) return ''
  if (r.code !== 'bad_code') return SHARE_HINT[r.code] ?? ''
  return fromRpc ? SHARE_HINT_BAD_CODE_RPC : SHARE_HINT.bad_code
}

function KV({ k, v }: { k: string; v: string }) {
  return <div className="set-row dev-row"><span className="grow t-body">{k}</span><span className="t-caption">{v}</span></div>
}

/** 已加的共享来源：看额度、测试、重新输算力链接、删除 */
function ShareDetail({ id, view, onChanged }: { id: string; view: View; onChanged?: () => void }) {
  const c = useCore()
  const s = view.sources.find((x) => x.id === id)!
  const [busy, setBusy] = useState<'test' | 'refresh' | 'remove' | 'use' | null>(null)
  const [res, setRes] = useState<TestResult | null>(null)
  const [askRemove, setAskRemove] = useState(false)
  const dead = !!s.state && DEAD.has(s.state)
  const lim = s.limits || {}
  const test = async () => {
    setBusy('test'); setRes(null)
    try { setRes(await c.request<TestResult>('models.test', { id }, TEST_MS)) } catch (e) { toast(userMessage(e), { tone: 'bad' }) } finally { setBusy(null) }
  }
  const refresh = async () => {
    setBusy('refresh')
    try { await c.request('models.share_quota', { id }) } catch (e) { toast(userMessage(e), { tone: 'bad' }) } finally { setBusy(null) }
  }
  const remove = async () => {
    setBusy('remove')
    try { noneLeft(await c.request<View>('models.remove', { id })); backFromSource(id) } catch (e) { toast(userMessage(e), { tone: 'bad' }); setBusy(null) }
  }
  const use = async () => {
    setBusy('use')
    const out = await runVerifyAndUse(c, id, recoveryRevision(view))
    if (out.kind === 'success') toast(out.message, { tone: 'ok' })
    else if (out.kind === 'running' || out.kind === 'awaiting') toast(out.message)
    else toast(out.message, { tone: 'bad' })
    setBusy(null); onChanged?.()
  }
  const todayCap = shareTodayCap(s)
  const todayLeft = shareTodayLeft(s)
  const ck = res?.checks[0]
  return (
    <div className="page-inner settings model-settings">
      <Head title={srcName(s)} to={() => backFromSource(id)} />
      {s.state && (
        <div className="list-rows sq set-group mdl-err">
          <div className="set-row dev-text"><span className={`t-body ${dead ? 'mdl-err-title' : ''}`}>{stateChip(s)}</span><span className="t-caption dev-sub">{shareSub(s)}</span></div>
        </div>
      )}
      <h2 className="t-section">{t('对方的分享')}</h2>
      <div className="list-rows sq set-group">
        <KV k={t('模型')} v={s.model || t('对方的默认模型')} />
        {/* 纯数字比分直接拼模板，不走 t()：'a / b' 是语言无关的排版，不需要也不该占一条译文（spec §5.1.1，F-11） */}
        {(!todayCap || todayLeft != null) && <KV k={t('今天剩余')} v={todayCap ? `${fmtTokens(todayLeft, EN)} / ${fmtAmount(todayCap, t, EN)}` : t('不限')} />}
        {lim.total_tokens ? <KV k={t('总额度')} v={t('已用 {0} / {1}', fmtTokens(s.usage?.total ?? 0, EN), fmtAmount(lim.total_tokens, t, EN))} /> : null}
        <KV k={t('有效期')} v={s.expires_at ? t('到 {0}', fmtDate(s.expires_at)) : t('长期')} />
        {lim.concurrency ? <KV k={t('同时对话')} v={t('最多 {0} 个', lim.concurrency)} /> : null}
        {s.owner_online != null && <KV k={t('对方')} v={s.owner_online ? t('在线') : t('不在线')} />}
      </div>
      {!s.official && !dead && <BgShareRow s={s} />}
      {ck && (
        <div className="list-rows sq set-group">
          <div className="set-row dev-row mdl-check"><CheckMark state={ck.ok ? 'ok' : 'bad'} />
            <span className="grow t-body">{CHECK_LABEL.reply}</span><span className="t-caption">{`${(ck.ms / 1000).toFixed(1)} s`}</span></div>
          {!ck.ok && ck.error && <ErrRow result={ck} />}
        </div>
      )}
      <div className="row mdl-actions">
        {hasRecoveryContract(view) && (s.actions || []).includes('verify_and_use') && (
          <button className="btn primary" disabled={!!busy} onClick={() => void use()}>
            {busy === 'use' ? t('正在验证…') : s.id === view.active_id ? t('重新验证') : t('验证并使用')}
          </button>
        )}
        {s.state === 'invalid_token' ? <button className="btn primary" onClick={() => go('settings', { p: 'model', s: 'new' })}>{t('重新输入算力链接')}</button>
          : dead ? <p className="t-caption dev-muted">{t('这个算力链接已经不能再用。想继续用对方的算力，请对方重新分享一个算力链接。')}</p> : <>
          <button className="btn" disabled={!!busy} onClick={refresh}>{busy === 'refresh' ? t('刷新中…') : t('刷新额度')}</button>
          <button className="btn primary" disabled={!!busy} onClick={test}>{busy === 'test' ? t('测试中…') : t('测试')}</button>
        </>}
      </div>
      <div className="list-rows sq set-group">
        <button className="set-row" disabled={!!busy} onClick={() => setAskRemove(true)}><span className="grow t-body mdl-remove">{t('删除这个来源')}</span></button>
      </div>
      {askRemove && (
        <Dialog title={t('删除 {0}？', s.name)} onClose={() => setAskRemove(false)}>
          <p className="t-body">{dead ? t('这个来源已经不能用了，删掉后不再出现在使用顺序里。') : t('会退出这个分享，对方那边会显示你已退出，名额空出来给别人。想再用要重新输入算力链接。')}</p>
          <div className="row dev-actions">
            <button className="btn" onClick={() => setAskRemove(false)}>{t('取消')}</button>
            <button className="btn danger" disabled={busy === 'remove'} onClick={remove}>{t('删除')}</button>
          </div>
        </Dialog>
      )}
    </div>
  )
}
