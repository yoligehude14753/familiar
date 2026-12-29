// 设置 › 服务（D9 + D10）：卡片市场 #/settings?p=connectors（带 ?id= 时直接摊开那一张）。
// 按「联网搜索」「出行查价」「抓取与效率」三组排卡片；每张卡只露四样：图标 + 名称、一句话简介、认证标签（免 Key / OAuth / API Key）、状态点 + 状态一句话。
// 点卡片在卡里摊开配置：免 Key 的一键开关（Fli / RouteAnyDay 默认就是开着的，所以进来即已连接）、
// OAuth 走浏览器授权（壳里 mcp.oauth.login → connectors.login_save，远程服务的续期由 Core 自己做）、
// API Key 给「去哪拿 Key」直达外链 + 表单 +「测试并保存」（connectors.configure(id, values, test:true)）+「断开」。
// 搜索卡的 Key 由 Core 落进 familiar.env（一次填卡喂饱聊天 web_search / 动态 / 配图 / Research / Goals），前端只发一次 configure，不自己拼文件。
// Grok Search 在本机脚本接管时（Core 标 readonly）只显示只读已连接态：那条路不走这张卡，给了开关也没用。
// 用户可见文案统一叫「服务」：路由、文件名叫 Connectors 可以，旧的中文名词一律不上界面。
import './personal-settings.css'
import { useMemo, useRef, useState, type ReactNode } from 'react'
import { go, useCore, useQuery } from '../lib/core'
import type { CoreClient } from '../lib/client'
import { router } from '../lib/router'
import { cacheKey, queryCache } from '../lib/jobs'
import type { Connector as BaseConnector, ConnectorStatus } from '../lib/types'
import type { LoginStatus, McpLoginResult } from '../lib/types'
import { Icon } from '../components/Icon'
import { Switch, toast } from '../components/ui'
import { lang, t } from '../lib/i18n'
import { useModule } from '../lib/modules'
import { useEscapeConsumer } from '../lib/useLayer'
import { issueLine } from '../lib/connectorIssue'
import { nativeCall, shellCan } from '../lib/bridge'
import { brandLogo } from '../lib/brandLogos'

/** Core 目录（mcp_catalog.json，C10）在这条目上多给的字段：分类、认证方式、要填的字段、「去哪拿 Key」。
 *  契约与 Android（A05）同名：category / auth / fields[{key,label{zh,en},placeholder{zh,en}?,secret?}] / key_guide{zh,en,url} / managed_by。
 *  label 与 placeholder 都是本地化字典条目（{zh,en}），渲染前一律过 loc()；直接塞进 JSX 会变成 [object Object]。 */
export type Localized = { zh?: string; en?: string }
export type ServiceField = { key: string; label?: Localized | string; placeholder?: Localized | string; secret?: boolean; optional?: boolean }
export type KeyGuide = Localized & { url: string }
export type Service = BaseConnector & {
  category?: 'search' | 'travel' | 'workspace'
  kind?: 'search_provider' | 'mcp'
  fields?: ServiceField[]
  key_guide?: KeyGuide
  /** 本机脚本接管（配置了 PAM_SEARCH_SCRIPT 的 Grok Search）：只读已连接态，不渲染表单、不给断开 */
  managed_by?: 'local_script'
}

/** 目录里的中英文案按当前构建语言取（t() 只管代码里写死的那一条，Core 给的是两个键） */
export function loc(x?: Localized | string): string {
  if (typeof x === 'string') return x
  if (!x) return ''
  return (lang === 'zh' ? x.zh : x.en) ?? x.zh ?? ''
}

/** Core 给的 icon 是图标集里的概念名（清单条目自带，见 core/src/pam/data/mcp_catalog.json）：
 *  有品牌 logo 的服务先用 logo（lib/brandLogos.ts，打包进 App）；其余按概念名用自己的线性图标，认不出回插头。 */
const ICONS: Record<string, string> = {
  mail: 'letter', calendar: 'calendar', connector: 'plug',
  discuss: 'discuss', file: 'file', list: 'list', table: 'table', warn: 'warn',
  wallet: 'dollar', palette: 'palette', code: 'code', globe: 'globe', clock: 'clock', sparkle: 'sparkle', search: 'search',
  plane: 'plane', key: 'key',
}
const iconOf = (c: Service) => ICONS[c.icon] ?? 'plug'

/** 认证标签：用户只关心「要不要 Key、要不要去浏览器点同意」 */
export type AuthKind = 'none' | 'oauth' | 'api_key'
const AUTH_TAG: Record<AuthKind, string> = { none: t('免 Key'), oauth: t('OAuth'), api_key: t('API Key') }
export function authKind(c: Service): AuthKind {
  if (c.auth === 'none' || c.auth === 'oauth' || c.auth === 'api_key') return c.auth
  return c.capabilities?.login || c.login ? 'oauth' : 'none'
}
export const authTag = (c: Service) => AUTH_TAG[authKind(c)]

/** 三组固定顺序。老 Core 一条 category 都没有时整页不分组（一张平铺的网格），别硬按猜的分类摆位置 */
export type ServiceGroupKey = 'search' | 'travel' | 'workspace'
export const SERVICE_GROUPS: { key: ServiceGroupKey; title: string; note: string }[] = [
  { key: 'search', title: t('联网搜索'), note: t('我上网查东西时用哪一个；填一次，聊天、动态、配图都跟着用') },
  { key: 'travel', title: t('出行查价'), note: t('查航班、比价；不用 Key，打开就能用') },
  { key: 'workspace', title: t('抓取与效率'), note: t('抓网页、读写文档和日常工具') },
]
export function groupOf(c: Service): ServiceGroupKey {
  if (c.category === 'search' || c.category === 'travel' || c.category === 'workspace') return c.category
  return c.kind === 'search_provider' ? 'search' : 'workspace'
}
export type ServiceGroup = { key: ServiceGroupKey | 'all'; title: string; note: string; services: Service[] }
/** 分组渲染：空组不占位置（一组都没有时整页给空态）；没有分类的老 Core 走一条 title 为空的平铺组 */
export function groupServices(list: Service[]): ServiceGroup[] {
  if (!list.some((c) => c.category)) return list.length ? [{ key: 'all', title: '', note: '', services: list }] : []
  return SERVICE_GROUPS
    .map((group) => ({ key: group.key, title: group.title, note: group.note, services: list.filter((c) => groupOf(c) === group.key) }))
    .filter((g) => g.services.length > 0)
}

const STATUS: Record<ConnectorStatus, { dot: string; text: string }> = {
  connected: { dot: 'ok', text: t('已连接') },
  disconnected: { dot: '', text: t('未连接') },
  not_configured: { dot: 'warn', text: t('未设置') },
}
/** 状态点 + 状态一句话：Core 报了起不来的原因就用那句（比「未连接」有用） */
export function statusOf(c: Service): { dot: string; text: string } {
  const st = STATUS[c.status] ?? STATUS.disconnected
  const issue = issueLine(c.issues)
  return issue ? { dot: st.dot, text: issue } : st
}

/** 本机脚本接管的（Grok Search）：只读已连接态 */
export const isManaged = (c: Service) => c.managed_by === 'local_script'

function Head({ title, back }: { title: string; back: () => void }) {
  return (
    <div className="cn-head">
      <button className="set-back" aria-label={t('返回')} title={t('返回')} onClick={back}><Icon name="back" /></button>
      <h1 className="t-card-title">{title}</h1>
      <span aria-hidden />
    </div>
  )
}

function Tile({ c }: { c: Service }) {
  const logo = brandLogo(c.id)
  if (logo) {
    return (
      <span className={`cn-tile cn-brand ${logo.needsLightBackdrop ? 'cn-brand-light' : ''}`} aria-hidden>
        <img src={logo.src} alt="" width={20} height={20} />
      </span>
    )
  }
  return <span className="cn-tile" aria-hidden><Icon name={iconOf(c)} size={20} /></span>
}

/** 连接 / 断开后把新状态写进 connectors.list 的缓存，返回列表时不先闪旧状态 */
function patchListCache(r: Service) {
  const k = cacheKey('connectors.list', '{}')
  const d = queryCache.get(k) as { connectors: Service[] } | undefined
  if (d) queryCache.set(k, { connectors: d.connectors.map((x) => (x.id === r.id ? { ...x, ...r } : x)) })
}

/** 一张服务卡：图标 + 名称、一句话简介、认证标签、状态点。点哪里都摊开配置（标题那个按钮管键盘和读屏）。
 *  标题按钮和卡片根容器都挂 onExpand，所以按钮里必须 stopPropagation：不然一次点击冒泡成两次 toggle，净效果等于没展开。 */
export function ServiceCard({ c, open, onExpand, children }: { c: Service; open: boolean; onExpand: () => void; children?: ReactNode }) {
  const st = statusOf(c)
  return (
    <div className="card sq unit fcard openable" onClick={onExpand}>
      <div className="row">
        <Tile c={c} />
        <div className="grow">
          <h3 className="fcard-title">
            <button type="button" className="fcard-open" aria-expanded={open}
              onClick={(e) => { e.stopPropagation(); onExpand() }}>{c.name}</button>
          </h3>
        </div>
        <i className={`dot ${st.dot}`} aria-hidden />
      </div>
      <p className="t-body" style={{ margin: 0, overflowWrap: 'anywhere' }}>{c.summary}</p>
      <div className="row wrap">
        <span className="chip">{authTag(c)}</span>
        {isManaged(c) && <span className="chip accent">{t('由 Agent Computer 管理')}</span>}
        <span className="t-caption" role="status">{st.text}</span>
      </div>
      {open && <div className="row wrap" style={{ alignItems: 'flex-start' }} onClick={(e) => e.stopPropagation()}>{children}</div>}
    </div>
  )
}

export function Connectors({ id }: { id: string | null }) {
  const browserOn = useModule('browser') // 浏览器模块关着：不显示「内置 › 浏览器」
  const core = useCore()
  const q = useQuery<{ connectors: Service[] }>('connectors.list')
  const [search, setSearch] = useState('')
  const [open, setOpen] = useState<string | null>(id)
  const searchBox = useRef<HTMLInputElement>(null)
  const all = q.data?.connectors ?? []
  const searchable = all.length >= 8 // 服务少于这么多项时一屏看得完，不放搜索框
  const clearSearch = () => { setSearch(''); searchBox.current?.focus() }
  useEscapeConsumer(searchable && !!search, (e) => {
    if (e.isComposing || e.keyCode === 229 || document.activeElement !== searchBox.current) return false
    clearSearch()
    return true
  })
  const key = searchable ? search.trim().toLowerCase() : ''
  const shown = useMemo(() => (key ? all.filter((c) => [c.name, c.summary, ...(c.aliases ?? [])].join('\n').toLowerCase().includes(key)) : all), [all, key])
  const groups = useMemo(() => groupServices(shown), [shown])
  const patch = (r: Service) => {
    patchListCache(r)
    q.setData((d) => d && ({ connectors: d.connectors.map((x) => (x.id === r.id ? { ...x, ...r } : x)) }))
  }
  const toggle = (c: Service) => setOpen((cur) => (cur === c.id ? null : c.id))
  return (
    <div className="page-inner settings cn">
      <Head title={t('服务')} back={() => router.back({ page: 'settings' })} />
      {searchable && <div className="search-box cn-search">
        <span className="search-ic" aria-hidden><Icon name="search" size={20} /></span>
        <input ref={searchBox} className="input sq" type="search" placeholder={t('搜索服务')} aria-label={t('搜索服务')} value={search} onChange={(e) => setSearch(e.target.value)} />
        {search && <button className="cn-clear" aria-label={t('清空搜索')} title={t('清空搜索')} onClick={clearSearch}><Icon name="close" size={14} /></button>}
      </div>}
      {!q.data && q.loading ? (
        <div className="units" aria-hidden>{[0, 1, 2].map((i) => <div key={i} className="card sq unit fcard"><i className="skel" style={{ width: '40%' }} /><i className="skel" style={{ width: i ? '70%' : '88%' }} /></div>)}</div>
      ) : !q.data && q.error ? (
        <div className="cn-state" role="alert"><div className="t-body">{t('服务加载失败')}</div><button className="btn sm" onClick={() => q.refetch()}>{t('重试')}</button></div>
      ) : !all.length ? (
        <div className="cn-state"><span className="t-caption">{t('还没有服务')}</span></div>
      ) : !shown.length ? (
        <div className="cn-state"><div className="t-body">{t('没有找到服务')}</div><button className="btn sm" onClick={clearSearch}>{t('清除搜索')}</button></div>
      ) : groups.map((g) => (
        <div key={g.key}>
          {g.title && <h2 className="t-section">{g.title}</h2>}
          {g.note && <p className="t-caption cn-summary">{g.note}</p>}
          <div className="units" style={{ alignItems: 'start' }}>
            {g.services.map((c) => (
              <ServiceCard key={c.id} c={c} open={open === c.id} onExpand={() => toggle(c)}>
                <ServiceConfig c={c} core={core} onUpdate={patch} onRefresh={() => void q.refetch()} />
              </ServiceCard>
            ))}
          </div>
        </div>
      ))}
      {/* browser-ui BU-20：浏览器列表页的常驻入口；搜索时不显示，只在列表加载成功且不为空时出现 */}
      {!key && q.data && all.length > 0 && browserOn && (
        <>
          <h2 className="t-section">{t('内置')}</h2>
          <div className="list-rows sq set-group">
            <div className="cn-row">
              <button className="cn-main" onClick={() => go('browser', { from: 'app' })}>
                <span className="cn-tile" aria-hidden><Icon name="globe" /></span>
                <span className="grow t-body cn-name">{t('浏览器')}</span>
                <span className="set-chev"><Icon name="chev" /></span>
              </button>
            </div>
          </div>
        </>
      )}
    </div>
  )
}

/** 摊开后的配置区：按认证方式给不同的东西，一整块只管这一张卡 */
function ServiceConfig({ c, core, onUpdate, onRefresh }: { c: Service; core: CoreClient; onUpdate: (r: Service) => void; onRefresh: () => void }) {
  const auth = authKind(c)
  const on = c.status === 'connected'
  const [busy, setBusy] = useState(false)
  const [authorizing, setAuthorizing] = useState(false)
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null)
  const switchTo = async (next: boolean) => {
    setBusy(true); setNote(null)
    try {
      const r = await core.request<{ connector: Service }>(next ? 'connectors.connect' : 'connectors.disconnect', { id: c.id })
      onUpdate(r.connector)
    } catch {
      toast(next ? t('没能连接，请稍后再试') : t('没能断开连接，请稍后再试'), { tone: 'bad' })
    } finally { setBusy(false) }
  }
  /** 退出登录：清掉存的令牌并停服务（换个账号时才用得上） */
  const logout = async () => {
    setBusy(true); setNote(null)
    try {
      const r = await core.request<{ connector: Service }>('connectors.logout', { id: c.id }, 30_000)
      onUpdate(r.connector)
    } catch { toast(t('没能退出登录，请稍后再试'), { tone: 'bad' }) } finally { setBusy(false) }
  }
  const login = async () => {
    setNote(null); setAuthorizing(true)
    // 授权回来的服务条目由 login_save 一并给；内置一键登录（飞书）不给，就重拉一次列表拿新状态
    await runLoginFlow(core, c, (s, why) => { if (s === 'failed' && why) setNote({ ok: false, text: why }) },
      (r) => { if (r) onUpdate(r); else onRefresh() })
    setAuthorizing(false)
  }
  // 本机脚本接管的：说明一句就走，不给开关（改了也不生效）
  if (isManaged(c)) return <span className="t-caption">{t('请在 Agent Computer 上修改搜索设置。')}</span>
  if (auth === 'none') {
    return (
      <>
        <div className="row grow">
          <span className="grow t-caption">{busy ? t('正在切换…') : t('免 Key，打开就能用')}</span>
          <Switch on={on} disabled={busy} label={t('打开 {0}', c.name)} onChange={(v) => void switchTo(v)} />
        </div>
        {note && <span className={'t-caption ' + (note.ok ? '' : 'cn-issue')} role="status">{note.text}</span>}
      </>
    )
  }
  if (auth === 'oauth') {
    return (
      <>
        <span className="grow t-caption" role="status">{authorizing ? t('在浏览器里完成授权，这里会自动连上…') : on ? t('已经连上了；换个账号就重新授权。') : t('点下面的按钮，在浏览器里同意后这里会自动连上。')}</span>
        <button className="btn sm" disabled={busy || authorizing} onClick={() => void login()}>
          {authorizing ? t('去浏览器授权…') : on ? t('重新授权') : t('在浏览器里授权')}
        </button>
        {on && <button className="btn sm ghost" disabled={busy || authorizing} onClick={() => void switchTo(false)}>{t('断开')}</button>}
        {on && c.logged_in && <button className="btn sm ghost" disabled={busy || authorizing} onClick={() => void logout()}>{t('退出登录')}</button>}
        {note && <span className={'t-caption ' + (note.ok ? '' : 'cn-issue')} role="status">{note.text}</span>}
      </>
    )
  }
  return <KeyForm c={c} core={core} onUpdate={onUpdate} />
}

/** 探活结果（connectors.configure 回的 check.status，取值同 connectors.get 的 check）说成人话 */
const CHECK_NOTE: Record<string, string> = {
  connected: t('已保存，现在就能用'),
  reauth_required: t('这个 Key 被拒绝了，换一个再试'),
  unreachable: t('连不上这个服务，检查一下网络或地址'),
  not_configured: t('还没填全，检查一下再保存'),
  unconfirmed: t('已保存，但还没能确认连得上'),
  error: t('没能确认，请稍后再试'),
}

/** API Key 卡：去哪拿 → 填（按 Core 给的 fields 动态渲染，不写死字段名）→ 测试并保存（探活后写进 familiar.env）→ 断开 */
function KeyForm({ c, core, onUpdate }: { c: Service; core: CoreClient; onUpdate: (r: Service) => void }) {
  const fields: ServiceField[] = c.fields?.length ? c.fields : [{ key: 'api_key', label: t('API Key'), secret: true }]
  const guide = loc(c.key_guide) // 文案与服务地址解耦：有文案就显示，url 非空才多一个外链（清单里可以只给文案）
  const [vals, setVals] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null)
  const on = c.status === 'connected'
  const ready = fields.filter((f) => !f.optional).every((f) => (vals[f.key] ?? '').trim())
  const save = async () => {
    setBusy(true); setNote(null)
    try {
      const values = Object.fromEntries(fields.map((f) => [f.key, (vals[f.key] ?? '').trim()]))
      const r = await core.request<{ connector?: Service; check?: { status?: string } }>('connectors.configure', { id: c.id, values, test: true }, 30_000)
      if (r.connector) onUpdate(r.connector)
      // 探活没过（连不上 / Key 被拒）：说人话，不把 Core 的原话（英文）摊到界面上
      const st = r.check?.status ?? 'unconfirmed' // 回包没带 check（老 Core）：只说「已保存」，不谎称确认连得上
      setNote({ ok: st === 'connected', text: CHECK_NOTE[st] ?? CHECK_NOTE.unconfirmed })
      if (st === 'connected') setVals({})
    } catch {
      setNote({ ok: false, text: t('没能保存，请稍后再试') })
    } finally { setBusy(false) }
  }
  const off = async () => {
    setBusy(true); setNote(null)
    try {
      const r = await core.request<{ connector: Service }>('connectors.disconnect', { id: c.id })
      onUpdate(r.connector)
    } catch { toast(t('没能断开连接，请稍后再试'), { tone: 'bad' }) } finally { setBusy(false) }
  }
  return (
    <>
      {fields.map((f) => {
        const hint = loc(f.placeholder)
        return (
          <label key={f.key} className="t-caption" style={{ flexBasis: '100%', minWidth: 0 }}>
            {loc(f.label) || f.key}
            <input className="input sq t-body" type={f.secret ? 'password' : 'text'} value={vals[f.key] ?? ''} disabled={busy}
              aria-label={loc(f.label) || f.key} placeholder={hint || undefined}
              autoComplete="off" autoCapitalize="off" spellCheck={false} style={{ width: '100%' }}
              onChange={(e) => setVals((v) => ({ ...v, [f.key]: e.target.value }))} />
          </label>
        )
      })}
      {guide && <p className="t-caption" style={{ flexBasis: '100%', margin: 0 }}>{guide}</p>}
      {c.key_guide?.url && (
        <a className="link-btn" href={c.key_guide.url} target="_blank" rel="noopener noreferrer">
          {t('去哪拿 Key')}<Icon name="ext" size={16} />
        </a>
      )}
      <div className="row grow" style={{ justifyContent: 'flex-end' }}>
        {on && <button className="btn sm ghost" disabled={busy} onClick={() => void off()}>{t('断开')}</button>}
        <button className="btn sm primary" disabled={busy || !ready} onClick={() => void save()}>{busy ? t('正在测试…') : t('测试并保存')}</button>
      </div>
      {note && <span className={'t-caption ' + (note.ok ? '' : 'cn-issue')} role="status" style={{ flexBasis: '100%' }}>{note.text}</span>}
    </>
  )
}

/** 壳里登录失败的原因（McpOAuthLogin.swift 的 reason）换成一句人话 */
const LOGIN_FAIL: Record<string, string> = {
  registration: t('这个服务不接受自动注册的应用'),
  unsupported: t('这个服务不支持一键登录'),
  unreachable: t('连不上这个服务'),
  denied: t('在浏览器里没有同意授权'),
  timeout: t('在浏览器里等太久，请重试'),
}

/** 内置服务（飞书）的一键连接：Core 照 lark-cli 的建应用协议，先让用户在浏览器里确认建应用，再确认一次权限；
    令牌换好后由 Core 保管（后面续期也在 Core）。前端只做三件事：开始、把要打开的地址交给壳、每 2 秒推进一步。 */
async function runBuiltInLogin(core: CoreClient, c: Service,
                               onState: (s: 'pending' | LoginStatus, reason?: string) => void, onDone: (r?: Service) => void): Promise<void> {
  onState('pending')
  const opened = new Set<string>()
  const openOnce = async (url?: string) => {
    if (!url || opened.has(url)) return
    opened.add(url)
    const openedByShell = await nativeCall({ type: 'url.open', url }).then(() => true).catch(() => false)
    if (!openedByShell) window.open(url, '_blank', 'noopener')
  }
  let step: { state?: string; open_url?: string } = {}
  try {
    step = await core.request<{ state?: string; open_url?: string }>('connectors.login_begin', { id: c.id }, 60_000)
  } catch {
    onState('failed', t('暂时没能开始登录，请稍后再试'))
    return
  }
  await openOnce(step.open_url)
  for (let i = 0; i < 150; i++) {
    await new Promise((resolve) => setTimeout(resolve, 2000))
    try {
      step = await core.request<{ state?: string; open_url?: string }>('connectors.login_poll', {}, 60_000)
    } catch {
      onState('failed', t('登录没有进行下去，请重试'))
      return
    }
    await openOnce(step.open_url)
    if (step.state === 'done') { onState('done'); onDone(); return }
    if (step.state === 'denied') { onState('failed', t('在浏览器里没有同意授权')); return }
    if (step.state === 'expired') { onState('failed', t('授权链接过期了，请重试')); return }
    if (step.state === 'idle') { onState('failed', t('这次登录没有进行下去，请重试')); return }
  }
  onState('failed', t('在浏览器里等太久，请重试'))
}

/** 一次浏览器授权的完整过程：壳在本机 127.0.0.1 临时监听 /callback、拉起系统浏览器、换到令牌（mcp.oauth.login），
    页面把结果原样交 Core 保管（connectors.login_save），之后的续期由 Core 自己做。
    浏览器里（没有壳）收不到本机回调，只提示到 Familiar App 里登录。 */
async function runLoginFlow(core: CoreClient, c: Service,
                            onState: (s: 'pending' | LoginStatus, reason?: string) => void, onDone: (r?: Service) => void): Promise<void> {
  if (c.login) { await runBuiltInLogin(core, c, onState, onDone); return }
  if (!shellCan('mcp_oauth')) { onState('failed', t('请在 Familiar App 里登录这个服务')); return }
  if (!c.url) { onState('failed', t('暂时没能登录，请稍后再试')); return }
  onState('pending')
  let result: McpLoginResult | null
  try {
    result = await nativeCall<McpLoginResult>({ type: 'mcp.oauth.login', server_url: c.url })
  } catch {
    onState('failed', t('这次没能登录，请重试'))
    return
  }
  if (!result?.ok || !result.login) {
    onState('failed', LOGIN_FAIL[result?.reason ?? ''] ?? t('这次没能登录，请重试'))
    return
  }
  let saved: Service | undefined
  try {
    saved = (await core.request<{ connector: Service }>('connectors.login_save', { id: c.id, login: result.login }, 70_000)).connector
  } catch {
    onState('failed', t('授权完成了，但没能交给 Familiar 保存，请重试'))
    return
  }
  onState('done')
  onDone(saved)
}
