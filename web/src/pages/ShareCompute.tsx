// 设置 › 模型 › 分享我的算力（Figma「11 共享算力」v2 V-A1–A6，compute_share 模块 = 分享方 Core）。
// 目标态只有一条机制：**一次性算力链接**。share.create 默认 max_members = 1（兑完就满）、默认 30 天到期（可选 expires_at: null 长期有效），
// 返回 share_url = 官方算力页 <站点>/s#<code>。这里只做三件事：生成、展示 / 复制那条链接、撤销或再生成一条。
// 物理删除（§2.2）：本机 localStorage 里那份链接明文缓存、裸口令复制 UI、孤儿口令校验（末四位对不上就不许复制）、多人 / 席位选择器。
// 链接明文只在生成这一次从 Core 回来：换页不落盘（内存里留到刷新为止），刷新后要看就只能「再生成一条新链接」。
// 路由 #/settings?p=share[&s=new | &s=<share_id>]。
import { useState } from 'react'
import { go, useCore, useQuery, useRoute } from '../lib/core'
import { Icon } from '../components/Icon'
import { Dialog, ModuleOff, toast } from '../components/ui'
import { ShareCard, cardLine } from '../components/ShareCard'
import { ShareRelayCard } from '../components/ShareRelay'
import { userMessage } from '../lib/errors'
import { t } from '../lib/i18n'
import { useModules } from '../lib/modules'
import { copyNow } from '../lib/clipboard'
import { avatarChar, fmtAmount, fmtDate, fmtMB, fmtTokens, memberName, modeLabel, shareStateHint, shareStateText, shareStatus, toTokens, UNITS, type ShareMode, type ShareStatus } from '../lib/shareCode'

/** 分享列表里的一份（Core share.list / share.create 的形状；链接明文不在这里） */
type Limits = { daily_tokens?: number | null; total_tokens?: number | null; expires_at?: number | null; max_members?: number | null; concurrency?: number | null }
type Recent = { window_s?: number; active_peak?: number; active_avg?: number; queued?: number }
type Share = { share_id: string; label: string; display_name?: string; from_name?: string; status: 'active' | 'revoked' | 'expired'; limits: Limits; created_at?: number
  mode?: ShareMode; today_tokens?: number; total_tokens?: number; members?: number; active_requests?: number; code_hint?: string }
type Member = { member_id: string; name?: string; device?: string; platform?: string; joined_at?: number; today_tokens?: number; total_tokens?: number; kicked_at?: number | null; left_at?: number | null; active?: boolean }
type Host = { max_shared_concurrency?: number | null; active_requests?: number; waiting_requests?: number; recent?: Recent; model_ready?: boolean }
type Listing = { shares: Share[]; relay?: { configured: boolean; connected: boolean }; status?: ShareStatus; host?: Host }

const DAY = 86400
const tk = (n: number | null | undefined) => fmtTokens(n ?? 0)
const tkn = (n: number | null | undefined) => t('{0} 额度', tk(n))
const day = (sec?: number | null) => (sec ? fmtDate(sec).slice(0, 5) : '')
const stampName = (sec?: number | null) => t('分享·{0}', fmtDate(sec ?? Math.floor(Date.now() / 1000)))
const shareName = (s: { label?: string; display_name?: string; created_at?: number }) => s.label || s.display_name || (s.created_at ? stampName(s.created_at) : t('分享'))
const amount = (n: number) => fmtAmount(n, t)
const winMin = (r?: Recent) => Math.max(1, Math.round((r?.window_s ?? 300) / 60))
const avgOf = (r?: Recent) => String(Math.round((r?.active_avg ?? 0) * 10) / 10)
const noModel = () => t('Agent Computer 还没有可分享的模型，请先连接模型。')
const solo = () => t('你的模型同时只能处理 1 个请求，我先留给你自己用，朋友现在兑换了也用不上。到「设置 › 模型」把「同时能处理几个请求」调到 2 以上，我就分一半给朋友。')

/** 这次会话里生成过的链接明文（share_id → https://…/s#…）：只在内存里，刷新就没了——不落 localStorage（那份本机缓存已物理删除） */
const FRESH_URLS = new Map<string, string>()

export function ShareCompute() {
  const mods = useModules()
  if (mods.compute_share?.enabled !== true) return <ModuleOff />
  return <SharePage />
}

function Head({ title, back }: { title: string; back: () => void }) {
  return (
    <div className="cn-head">
      <button className="set-back" aria-label={t('返回')} title={t('返回')} onClick={back}><Icon name="back" /></button>
      <h1 className="t-card-title">{title}</h1>
      <span aria-hidden />
    </div>
  )
}

function SharePage() {
  const { q } = useRoute()
  const v = useQuery<Listing>('share.list', {}, ['share.updated'])
  const s = q.get('s')
  if (s === 'new') return <Create host={v.data?.host} />
  const one = s ? v.data?.shares.find((x) => x.share_id === s) : null
  if (s && one) return <Detail share={one} />
  return (
    <div className="page-inner settings">
      <Head title={t('分享我的算力')} back={() => go('settings', { p: 'model' })} />
      {!v.data && v.error ? <p className="t-body dev-muted">{v.error}</p> : !v.data ? <div className="list-rows sq set-group"><div className="set-row"><span className="skel" style={{ width: '60%' }} /></div></div>
        : <List v={v.data} />}
    </div>
  )
}

function shareMode(s: Share) {
  return s.mode ?? (s.limits?.total_tokens != null || s.limits?.daily_tokens != null ? 'quota' : null)
}

function expiry(s: Share) {
  return s.limits?.expires_at ? t('{0} 到期', day(s.limits.expires_at))
    : s.status === 'expired' ? t('已过期') : t('长期有效')
}

function Chips({ s }: { s: Share }) {
  return <>
    {shareMode(s) && <span className="chip">{modeLabel(shareMode(s), t)}</span>}
    {s.status === 'active' && (s.active_requests ?? 0) > 0 && <span className="chip ok">{t('正在用 {0} 个', s.active_requests)}</span>}
    {s.status === 'expired' && !!s.limits?.expires_at && <span className="chip warn">{t('已过期')}</span>}
    {s.status === 'revoked' && <span className="chip">{t('已停止')}</span>}
  </>
}

function shareLine(s: Share): string {
  const tail = (s.code_hint || '').slice(-4)
  const lim = s.limits || {}
  const parts: string[] = [tail ? t('末四位 {0}', tail) : '']
  if (s.status === 'expired') return [...parts, expiry(s)].filter(Boolean).join(' · ')
  parts.push(expiry(s))
  if (shareMode(s) === 'quota' && lim.total_tokens != null) parts.push(t('累计 {0} / {1}', tk(s.total_tokens), tkn(lim.total_tokens)))
  parts.push(t('今天 {0}', tkn(s.today_tokens)))
  return parts.filter(Boolean).join(' · ')
}

function hostLine(h?: Host): string {
  const r = h?.recent
  const parts: string[] = [t('分出去的请求正在跑 {0} 个', h?.active_requests ?? 0)]
  if (r?.active_peak != null) parts.push(t('最近 {0} 分钟最多 {1} 个，平均 {2} 个', winMin(r), r.active_peak, avgOf(r)))
  if ((h?.waiting_requests ?? 0) > 0) parts.push(t('{0} 个在排队', h?.waiting_requests))
  return parts.join(' · ')
}

function List({ v }: { v: Listing }) {
  const cap = v.host?.max_shared_concurrency
  const st = shareStatus(v).state
  const hint = shareStateHint(st, t)
  const shares = [...v.shares].sort((a, b) => Number(a.status !== 'active') - Number(b.status !== 'active'))
  return (
    <>
      <div className="list-rows sq set-group">
        <div className="set-row dev-row"><span className="grow t-body shr-strong">{t('共享请求并发上限')}</span>
          <span className="t-caption">{cap === 0 ? t('不分') : cap ? t('{0} 个请求', cap) : t('不限')}</span></div>
        <div className="set-row dev-row"><span className="grow dev-text"><span className="t-body">{t('现在')}</span>
          <span className="t-caption dev-sub">{hostLine(v.host)}</span></span>
          {st !== 'no_relay' && <span className={st === 'active' ? 'chip ok' : st === 'idle' ? 'chip' : 'chip warn'}>{shareStateText(st, t)}</span>}</div>
      </div>
      {cap === 0 && <p className="t-caption dev-muted mdl-hint">{solo()}</p>}
      {v.host?.model_ready === false && <p className="t-caption mdl-err-title mdl-hint" role="alert">{noModel()}</p>}
      {!!hint && <p className={st === 'idle' ? 't-caption dev-muted mdl-hint' : 't-caption mdl-err-title mdl-hint'}>{hint}</p>}
      {shares.length > 0 && <>
        <h2 className="t-section">{t('我的算力链接（{0}）', shares.length)}</h2>
        <div className="list-rows sq set-group">
          {shares.map((s) => (
            <button key={s.share_id} className="set-row dev-row" onClick={() => go('settings', { p: 'share', s: s.share_id })}>
              <span className="grow dev-text"><span className={`t-body mdl-title ${s.status === 'active' ? '' : 'dev-muted'}`}>{shareName(s)}<Chips s={s} /></span>
                <span className="t-caption dev-sub">{shareLine(s)}</span></span>
              <span className="set-chev"><Icon name="chev" /></span>
            </button>
          ))}
        </div>
      </>}
      <div className="list-rows sq set-group">
        <button className="set-row" onClick={() => go('settings', { p: 'share', s: 'new' })}><Icon name="plus" size={24} /><span className="grow t-body mdl-add">{t('生成一条算力链接')}</span></button>
      </div>
      <p className="t-caption dev-muted mdl-hint">{t('算力链接让对方使用你的模型。添加自己的设备请到「设置 › 设备」。')}</p>
      <ShareRelayCard />
    </>
  )
}

const PRESETS = [10_000_000, 100_000_000, 10_000_000_000] // 10M / 100M / 10B，默认 10M（= Core 不填时的默认总量）；另可自定义
const MODES: [ShareMode, string][] = [['quota', t('按额度分')], ['unlimited', t('不限量')]]
const MODE_DESC: Record<string, string> = { quota: t('输入（含缓存命中）和输出均按 1:1 扣减额度，用完即停。'), seat: t('送一个并发：同一时刻最多 1 个请求在跑，不限量。'),
  unlimited: t('不计额度，只限同时跑几个请求，随时可以收回。') }

/** 新建：只有两件事要选——给多少额度、多久到期（默认 30 天，可选长期）。人数固定 1（一次性链接），没有范围 / 席位 / 名单。 */
function Create({ host }: { host?: Host }) {
  const c = useCore()
  const [mode, setMode] = useState<ShareMode>('quota')
  const [preset, setPreset] = useState<number>(PRESETS[0])
  const [num, setNum] = useState('1')
  const [unit, setUnit] = useState<keyof typeof UNITS>('M')
  const [label, setLabel] = useState('')
  const [forever, setForever] = useState(false)
  const [busy, setBusy] = useState(false)
  const total = mode !== 'quota' ? null : preset ? preset : toTokens(num, unit)
  const ok = mode !== 'quota' || !!total
  const create = async () => {
    setBusy(true)
    // 到期：默认不传（Core 给 30 天）；选了长期就显式 null（不过期）
    const limits: Limits = { ...(mode === 'quota' ? { total_tokens: total } : {}), ...(forever ? { expires_at: null } : {}) }
    try {
      const r = await c.request<Share & { share_url?: string }>('share.create', { mode, label: label.trim() || stampName(), limits })
      if (r.share_url) FRESH_URLS.set(r.share_id, r.share_url)
      go('settings', { p: 'share', s: r.share_id })
    } catch (e) { toast(userMessage(e), { tone: 'bad' }); setBusy(false) }
  }
  return (
    <div className="page-inner settings">
      <Head title={t('生成一条算力链接')} back={() => go('settings', { p: 'share' })} />
      <div className="seg shr-seg" role="tablist" aria-label={t('分享方式')}>
        {MODES.map(([m, s]) => <button key={m} role="tab" aria-selected={mode === m} onClick={() => setMode(m)}>{s}</button>)}
      </div>
      <p className="t-caption dev-muted mdl-hint">{MODE_DESC[mode]}</p>
      {host?.max_shared_concurrency === 0 && <p className="t-caption mdl-err-title mdl-hint" role="alert">{solo()}</p>}
      {mode === 'quota' && <>
        <h2 className="t-section">{t('总量')}</h2>
        <div className="row mdl-presets" role="radiogroup" aria-label={t('总量')}>
          {PRESETS.map((n) => <button key={n} role="radio" aria-checked={preset === n} className={`mdl-preset ${preset === n ? 'on' : ''}`} onClick={() => setPreset(n)}>{fmtMB(n)}</button>)}
          <button role="radio" aria-checked={preset === 0} className={`mdl-preset ${preset === 0 ? 'on' : ''}`} onClick={() => setPreset(0)}>{t('自定义')}</button>
        </div>
        {preset === 0 && (
          <label className="card sq shr-field"><span className="grow dev-text"><span className="t-caption dev-sub">{t('自定义总量')}</span>
            <input className="shr-bare shr-strong" inputMode="decimal" value={num} onChange={(e) => setNum(e.target.value)} /></span>
            <span className="seg" role="radiogroup" aria-label={t('单位')}>{(Object.keys(UNITS) as (keyof typeof UNITS)[]).map((u) => <button key={u} type="button" role="radio" aria-checked={unit === u} aria-selected={unit === u} onClick={() => setUnit(u)}>{u}</button>)}</span></label>
        )}
        {!!total && preset === 0 && <p className="t-caption dev-muted mdl-hint">{t('= {0} 额度', tk(total))}</p>}
      </>}
      <h2 className="t-section">{t('有效期')}</h2>
      <div className="list-rows sq set-group" role="radiogroup" aria-label={t('有效期')}>
        <button role="radio" aria-checked={!forever} className="set-row dev-row" onClick={() => setForever(false)}>
          <span className="grow t-body">{t('30 天')}</span></button>
        <button role="radio" aria-checked={forever} className="set-row dev-row" onClick={() => setForever(true)}>
          <span className="grow t-body">{t('长期有效')}</span></button>
      </div>
      <h2 className="t-section">{t('备注名')}</h2>
      <div className="list-rows sq set-group">
        <label className="set-row dev-row"><span className="grow dev-text" style={{ minWidth: 'max-content' }}><span className="t-body">{t('给谁用')}</span><span className="t-caption dev-sub">{t('仅你可见')}</span></span>
          <input className="input sq shr-pw" value={label} maxLength={40} placeholder={stampName()} onChange={(e) => setLabel(e.target.value)} /></label>
      </div>
      <p className="t-caption dev-muted mdl-hint">{t('每条链接仅限一台设备兑换。')}</p>
      {host?.model_ready === false && <p className="t-caption mdl-err-title mdl-hint" role="alert">{noModel()}</p>}
      <div className="row mdl-actions"><button className="btn primary" disabled={busy || !ok || host?.model_ready === false} onClick={create}>{busy ? t('生成中…') : t('生成算力链接')}</button></div>
    </div>
  )
}

const copy = (text: string, ok: string) => copyNow(text).then(() => toast(ok, { tone: 'ok' })).catch(() => toast(t('复制失败'), { tone: 'bad' }))

/** 一条链接的样子：整条 https://…/s#… 直接复制走（不再单独露出口令本体，也不再往本机存一份） */
function LinkBlock({ url }: { url: string }) {
  return (
    <div className="card sq set-group shr-card">
      <span className="t-caption dev-sub">{t('算力链接')}</span>
      <span className="shr-bigcode" style={{ wordBreak: 'break-all' }}>{url}</span>
      <div className="shr-actions">
        <button className="btn primary" onClick={() => void copy(url, t('已复制算力链接'))}><Icon name="copy" size={16} />{t('复制链接')}</button>
      </div>
      <span className="t-caption dev-muted">{t('这条链接只能由一人兑换。')}</span>
    </div>
  )
}

function Detail({ share: s }: { share: Share }) {
  const c = useCore()
  const u = useQuery<Share & { member_usage: Member[] }>('share.usage', { share_id: s.share_id }, ['share.updated'])
  const [ask, setAsk] = useState<{ kind: 'revoke' } | { kind: 'delete' } | { kind: 'kick'; m: Member } | null>(null)
  const [busy, setBusy] = useState(false)
  const [text, setText] = useState<string | null>(null)
  const lim = { ...s.limits, ...u.data?.limits }
  const now = { ...s, ...u.data, limits: lim }
  const mode = shareMode(now)
  const active = now.status === 'active'
  const url = FRESH_URLS.get(s.share_id) ?? null
  const members = (u.data?.member_usage ?? []).filter((m) => !m.kicked_at && !m.left_at)
  const daily = lim.total_tokens == null && lim.daily_tokens != null
  const limit = lim.total_tokens ?? lim.daily_tokens
  const used = daily ? now.today_tokens : now.total_tokens
  const third: [string, string] = [daily ? t('今天剩余') : t('剩余'),
    mode === 'seat' || mode === 'unlimited' ? t('无限额度')
      : limit != null ? tkn(Math.max(0, limit - (used ?? 0))) : t('额度未提供')]
  const stats: [string, string][] = [[t('今天'), tkn(now.today_tokens)], [t('累计'), tkn(now.total_tokens)], ...(active ? [third] : [])]
  const update = async (limits: Limits) => {
    try { await c.request('share.update', { share_id: s.share_id, limits }); toast(t('已修改'), { tone: 'ok' }) } catch (e) { toast(userMessage(e), { tone: 'bad' }) }
  }
  const doIt = async () => {
    if (!ask) return
    setBusy(true)
    try {
      if (ask.kind === 'revoke') await c.request('share.revoke', { share_id: s.share_id })
      else if (ask.kind === 'delete') {
        await c.request('share.delete', { share_id: s.share_id })
        FRESH_URLS.delete(s.share_id)
        toast(t('已删除'), { tone: 'ok' })
        go('settings', { p: 'share' })
      } else await c.request('share.kick', { share_id: s.share_id, member_id: ask.m.member_id })
      if (ask.kind !== 'delete') toast(ask.kind === 'revoke' ? t('已停止分享') : t('已移出{0}', memberName(ask.m, t)), { tone: 'ok' })
      setAsk(null)
    } catch (e) { toast(userMessage(e), { tone: 'bad' }) } finally { setBusy(false) }
  }
  const card = { kind: 'card' as const, mode, who: s.from_name || s.display_name || '', total: lim.total_tokens ?? null, daily: lim.daily_tokens ?? null,
    line: cardLine(mode, { total: lim.total_tokens ?? null, daily: lim.daily_tokens ?? null, until: lim.expires_at ? day(lim.expires_at) : null, seats: lim.concurrency }), code: url ?? '' }
  return (
    <div className="page-inner settings">
      <Head title={shareName(s)} back={() => go('settings', { p: 'share' })} />
      <div className="list-rows sq set-group">
        <div className="set-row dev-row"><span className="grow dev-text"><span className="t-body mdl-title"><Chips s={now} /></span>
          <span className="t-caption dev-sub">{[s.code_hint ? t('末四位 {0}', s.code_hint.slice(-4)) : '', expiry(now)].filter(Boolean).join(' · ')}</span></span></div>
        <div className="set-row shr-stats">
          {stats.map(([k, v]) => <span key={k} className="dev-text"><span className="t-caption dev-sub">{k}</span><span className="shr-stat">{v}</span></span>)}
        </div>
      </div>
      {active && url && <LinkBlock url={url} />}
      {active && !url && (
        <div className="list-rows sq set-group"><div className="set-row"><span className="t-caption dev-muted">
          {t('链接仅在生成时显示。新建链接不影响已有分享。')}</span></div></div>
      )}
      {active && url && <ShareCard {...card} />}
      <h2 className="t-section">{t('额度')}</h2>
      <div className="list-rows sq set-group">
        <Row k={t('方式')} v={modeLabel(mode, t) || t('未设置')} />
        {mode === 'quota' && <Row k={daily ? t('每日额度') : t('总量')} v={limit != null ? amount(limit) : t('额度未提供')} />}
        <Row k={t('到期')} v={lim.expires_at ? t('到 {0}', fmtDate(lim.expires_at)) : expiry(now)} />
        <Row k={t('同时几个请求')} v={lim.concurrency ? String(lim.concurrency) : t('不限')} />
      </div>
      {active && (
        <div className="row mdl-actions">
          <button className="btn" onClick={() => setText('label')}>{t('改备注名')}</button>
          <button className="btn" onClick={() => void update({ expires_at: lim.expires_at ? null : Math.floor(Date.now() / 1000) + 30 * DAY })}>{lim.expires_at ? t('改成长期有效') : t('改成 30 天后到期')}</button>
        </div>
      )}
      <h2 className="t-section">{t('接收方（{0}）', members.length)}</h2>
      <div className="list-rows sq set-group">
        {!members.length && <div className="set-row"><span className="t-caption dev-muted">{!active ? t('这条链接已停止，不能再兑换。') : t('暂无兑换记录')}</span></div>}
        {members.map((m) => (
          <div key={m.member_id} className="set-row dev-row shr-member">
            <span className="shr-avatar" aria-hidden>{avatarChar(memberName(m, t))}</span>
            <span className="grow dev-text"><span className="t-body mdl-title">{memberName(m, t)}{m.active && <span className="chip ok">{t('正在用')}</span>}</span>
              <span className="t-caption dev-sub">{[m.joined_at ? t('{0} 兑换', day(m.joined_at)) : '', t('今天 {0}', tk(m.today_tokens)), t('累计 {0}', tk(m.total_tokens))].filter(Boolean).join(' · ')}</span></span>
            {active && <button className="shr-kick t-body" onClick={() => setAsk({ kind: 'kick', m })}>{t('移出')}</button>}
          </div>
        ))}
      </div>
      {active && (
        <div className="list-rows sq set-group">
          <button className="set-row dev-row" onClick={() => setAsk({ kind: 'revoke' })}><span className="grow dev-text"><span className="t-body mdl-remove">{t('停止分享')}</span>
            <span className="t-caption dev-sub">{t('停止后链接立即失效。')}</span></span></button>
        </div>
      )}
      {!active && (
        <div className="list-rows sq set-group">
          <button className="set-row dev-row" onClick={() => setAsk({ kind: 'delete' })}><span className="grow dev-text"><span className="t-body mdl-remove">{t('删除这份分享')}</span>
            <span className="t-caption dev-sub">{t('从列表里去掉，接收方和用量记录一起删掉。')}</span></span></button>
        </div>
      )}
      <div className="list-rows sq set-group">
        <button className="set-row" onClick={() => go('settings', { p: 'share', s: 'new' })}><Icon name="plus" size={24} /><span className="grow t-body mdl-add">{t('再生成一条新链接')}</span></button>
      </div>
      {text && <RenameDialog value={s.label || ''} onClose={() => setText(null)} onSave={async (v) => {
        try { await c.request('share.update', { share_id: s.share_id, label: v }); toast(t('已修改'), { tone: 'ok' }); setText(null) } catch (e) { toast(userMessage(e), { tone: 'bad' }) }
      }} />}
      {ask && (
        <Dialog title={ask.kind === 'revoke' ? t('停止分享？') : ask.kind === 'delete' ? t('删除这份分享？') : t('移出{0}？', memberName(ask.m, t))} onClose={() => setAsk(null)}>
          <p className="t-body">{ask.kind === 'revoke' ? t('所有人将立即失去访问权限。要再次分享，请生成新链接。') : ask.kind === 'delete' ? t('删除后列表里不再有这份分享，用量记录也一起删掉，不能恢复。') : t('「{0}」马上不能再用你的算力，也不能再用这条链接兑换。', memberName(ask.m, t))}</p>
          <div className="row dev-actions">
            <button className="btn" onClick={() => setAsk(null)}>{t('取消')}</button>
            <button className="btn danger" disabled={busy} onClick={doIt}>{ask.kind === 'revoke' ? t('停止分享') : ask.kind === 'delete' ? t('删除') : t('移出')}</button>
          </div>
        </Dialog>
      )}
    </div>
  )
}

function RenameDialog({ value, onClose, onSave }: { value: string; onClose: () => void; onSave: (v: string) => void }) {
  const [v, setV] = useState(value)
  return (
    <Dialog title={t('备注名')} onClose={onClose}>
      <form onSubmit={(e) => { e.preventDefault(); onSave(v.trim()) }}>
        <input className="input sq t-body" autoFocus value={v} maxLength={40} placeholder={t('比如：小王')} onChange={(e) => setV(e.target.value)} />
        <p className="t-caption dev-muted">{t('仅你可见')}</p>
        <div className="row dev-actions">
          <button type="button" className="btn" onClick={onClose}>{t('取消')}</button>
          <button type="submit" className="btn primary">{t('保存')}</button>
        </div>
      </form>
    </Dialog>
  )
}

function Row({ k, v }: { k: string; v: string }) {
  return <div className="set-row dev-row"><span className="grow t-body">{k}</span><span className="t-caption">{v}</span></div>
}
