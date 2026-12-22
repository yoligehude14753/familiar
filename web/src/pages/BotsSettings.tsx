// 设置 › Bot（collab §3.2，bots 模块）：#/settings?p=bots 列表（主 Bot 置顶标「主 Bot」、新建、已归档的 Bot）；?b=<bot_id> 编辑页；?b=new 新建；?b=archived 已归档列表。
// 主 Bot 不能改名、不能归档（改名走记忆页 IDENTITY）；name_taken →「已经有叫这个名字的 Bot 了」。页底「合并显示」是本机偏好（抽屉 Bot 与群聊并成一区）。
// 布局照 Figma「8b Bot 与群聊」S1–S3：页头右边是「保存 / 创建」，头像「更换头像」上传图片，工具是常用命名空间的开关
import './personal-settings.css'
import { useEffect, useState, type ReactNode } from 'react'
import { go, replaceRoute, useCore } from '../lib/core'
import { router } from '../lib/router'
import { openMemory } from '../lib/memoryNav'
import { t } from '../lib/i18n'
import { useBots, type Bot } from '../lib/bots'
import { useModule, useModulesKnown } from '../lib/modules'
import { AvatarPicker, BotAvatar } from '../components/BotAvatar'
import { Icon } from '../components/Icon'
import { PageState, Switch, toast } from '../components/ui'

const backToSettings = () => router.back({ page: 'settings' })
const backToBots = () => router.back({ page: 'settings', q: { p: 'bots' } })

function Head({ title, back, children, action }: { title: string; back: () => void; children: ReactNode; action?: ReactNode }) {
  return (
    <div className="page-inner settings">
      <div className="cn-head">
        <button className="set-back" aria-label={t('返回')} title={t('返回')} onClick={back}><Icon name="back" /></button>
        <h1 className="t-card-title">{title}</h1>
        {action ?? <span aria-hidden />}
      </div>
      {children}
    </div>
  )
}

const errText = (e: unknown) => {
  const code = (e as { code?: string })?.code
  return code === 'name_taken' ? t('已经有叫这个名字的 Bot 了') : code === 'main_bot' ? t('主 Bot 不能归档') : t('没保存上，稍后再试')
}

export function BotsSettings({ id }: { id: string | null }) {
  const on = useModule('bots')
  const bots = useBots(true)
  const known = useModulesKnown()
  if (!on && !known) return <Head title={t('Bot')} back={backToSettings}><PageState kind="connecting" title={t('加载中…')} /></Head> // 模块表未知：不先说「没打开」
  if (!on) return <Head title={t('Bot')} back={backToSettings}><p className="t-body">{t('多 Bot 功能没有打开')}</p></Head>
  if (id === 'new') return <NewBot />
  const list = bots.data ?? []
  const live = list.filter((b) => !b.archived)
  const archived = list.filter((b) => b.archived)
  if (id === 'archived') return (
    <Head title={t('已归档的 Bot')} back={backToBots}>
      <div className="list-rows sq set-group">{archived.map((b) => <BotItem key={b.bot_id} b={b} />)}</div>
      {bots.data && !archived.length && <p className="t-body">{t('没有已归档的 Bot')}</p>}
    </Head>
  )
  if (id) {
    const b = list.find((x) => x.bot_id === id)
    return b ? <EditBot key={b.bot_id} b={b} onSaved={bots.refetch} /> : <Head title={t('Bot')} back={backToBots}>{bots.data && <p className="t-body">{t('找不到这个 Bot')}</p>}</Head>
  }
  return (
    <Head title={t('Bot')} back={backToSettings}>
      <div className="list-rows sq set-group">
        {live.map((b) => <BotItem key={b.bot_id} b={b} />)}
        <button className="set-row" onClick={() => go('settings', { p: 'bots', b: 'new' })}>
          <Icon name="plus" /><span className="grow t-body">{t('新建 Bot')}</span>
        </button>
      </div>
      {archived.length > 0 && (
        <div className="list-rows sq set-group">
          <button className="set-row" onClick={() => go('settings', { p: 'bots', b: 'archived' })}>
            <Icon name="archive" /><span className="grow t-body">{t('已归档的 Bot')}</span>
            <span className="t-caption">{archived.length}</span><span className="set-chev"><Icon name="chev" /></span>
          </button>
        </div>
      )}
    </Head>
  )
}

function BotItem({ b }: { b: Bot }) {
  const summary = b.label || b.purpose
  return (
    <button className="set-row bs-row" onClick={() => go('settings', { p: 'bots', b: b.bot_id })}>
      <BotAvatar botId={b.bot_id} name={b.name} avatar={b.avatar} size="md" />
      <span className="grow bs-text">
        <span className="t-body ellipsis">{b.name}{b.is_main && <span className="t-caption bs-tag">{t('主 Bot')}</span>}</span>
        {summary && <span className="t-caption ellipsis" title={summary}>{summary}</span>}
      </span>
      <span className="set-chev"><Icon name="chev" /></span>
    </button>
  )
}

function NewBot() {
  const c = useCore()
  const [name, setName] = useState('')
  const [purpose, setPurpose] = useState('')
  const [label, setLabel] = useState('')
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const create = async () => {
    if (!name.trim() || busy) return
    setBusy(true); setErr(null)
    try {
      const r = await c.request<{ bot: Bot }>('bots.create', { name: name.trim(), ...(purpose.trim() ? { purpose: purpose.trim() } : {}), ...(label.trim() ? { label: label.trim() } : {}) })
      toast(t('已新建 Bot「{0}」', r.bot.name))
      replaceRoute('settings', { p: 'bots', b: r.bot.bot_id })
    } catch (e) { setErr(errText(e)) } finally { setBusy(false) }
  }
  return (
    <Head title={t('新建 Bot')} back={backToBots}
      action={<button className="btn primary sm" disabled={!name.trim() || busy || err === t('已经有叫这个名字的 Bot 了')} form="new-bot" type="submit" aria-busy={busy}>{t('创建')}</button>}>
      <form id="new-bot" className="bs-form" onSubmit={(e) => { e.preventDefault(); void create() }}>
        <label className="gi-field"><span className="t-caption gi-label">{t('名字')}</span>
          <input className="input t-body" autoFocus value={name} maxLength={40} onChange={(e) => { setName(e.target.value); setErr(null) }} placeholder={t('比如：研究员')} />
          {err && <span className="t-caption gi-err" role="alert">{err === t('已经有叫这个名字的 Bot 了') ? t('已经有叫「{0}」的 Bot 了', name.trim()) : err}</span>}</label>
        <label className="gi-field"><span className="t-caption gi-label">{t('它做什么（可不填）')}</span>
          <textarea className="textarea t-body" rows={3} value={purpose} maxLength={300} onChange={(e) => setPurpose(e.target.value)} placeholder={t('比如：帮我整理每月开销')} /></label>
        <label className="gi-field"><span className="t-caption gi-label">{t('标签（可不填）')}</span>
          <input className="input t-body" value={label} maxLength={40} onChange={(e) => setLabel(e.target.value)} placeholder={t('比如：调研、写作、记账')} /></label>
        <p className="t-caption">{t('所有 Bot 共用你的个人资料。')}</p>
      </form>
    </Head>
  )
}

/** 工具开关：常用命名空间（tools.toml 的 namespace）；都不勾 = 同主 Bot（全部工具） */
const TOOL_NS: [string, string][] = [['pam', t('文件与命令')], ['browser', t('浏览器')], ['artifact', t('产物')], ['cron', t('定时任务')], ['user_goal', t('目标')], ['subagent', t('子任务')]]

function Toggle({ on, label, onChange }: { on: boolean; label: string; onChange: (v: boolean) => void }) {
  return (
    <div className="bs-toggle">
      <span className="t-body grow">{label}</span>
      <Switch on={on} label={label} onChange={onChange} />
    </div>
  )
}

function EditBot({ b, onSaved }: { b: Bot; onSaved: () => void }) {
  const c = useCore()
  const [f, setF] = useState({ name: b.name, purpose: b.purpose ?? '', label: b.label ?? '', model: b.model ?? '' })
  const [tools, setTools] = useState<string[]>(b.tools ?? [])
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => setErr(null), [f, tools])
  const set = (k: keyof typeof f) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => setF({ ...f, [k]: e.target.value })
  const extra = (b.tools ?? []).filter((x) => !TOOL_NS.some(([n]) => n === x)) // 以前填过的其他命名空间：保留
  const changes = () => {
    const p: Record<string, unknown> = {}
    if (!b.is_main && f.name.trim() !== b.name) p.name = f.name.trim()
    if (!b.is_main && f.purpose.trim() !== (b.purpose ?? '')) p.purpose = f.purpose.trim()
    if (f.label.trim() !== (b.label ?? '')) p.label = f.label.trim()
    if (f.model.trim() !== (b.model ?? '')) p.model = f.model.trim() || null
    if ([...tools].sort().join(',') !== [...(b.tools ?? [])].sort().join(',')) p.tools = tools
    return p
  }
  const dirty = Object.keys(changes()).length > 0
  const save = async () => {
    const p = changes()
    if (busy || !Object.keys(p).length) return
    setBusy(true); setErr(null)
    try { await c.request('bots.update', { bot_id: b.bot_id, ...p }); toast(t('已保存')); onSaved() } catch (e) { setErr(errText(e)) } finally { setBusy(false) }
  }
  const setAvatar = async (avatar: string) => { await c.request('bots.update', { bot_id: b.bot_id, avatar }); onSaved() }
  const toggleArchive = async () => {
    setBusy(true); setErr(null)
    try { await c.request(b.archived ? 'bots.unarchive' : 'bots.archive', { bot_id: b.bot_id }); toast(b.archived ? t('已恢复') : t('已归档，数据都还在')); onSaved() } catch (e) { setErr(errText(e)) } finally { setBusy(false) }
  }
  return (
    <Head title={b.name} back={() => router.back({ page: 'settings', q: b.archived ? { p: 'bots', b: 'archived' } : { p: 'bots' } })}
      action={<button className="btn primary sm" disabled={busy || !dirty || (!b.is_main && !f.name.trim())} onClick={save}>{t('保存')}</button>}>
      <div className="bs-form">
        <div className="bs-hero"><AvatarPicker botId={b.bot_id} name={f.name || b.name} avatar={b.avatar} onChange={setAvatar} />{b.is_main && <span className="t-caption bs-tag">{t('主 Bot')}</span>}</div>
        {b.is_main ? <button className="gi-row t-body" onClick={() => openMemory('settings', undefined, { f: 'identity' })}>
          <Icon name="user" /><span className="grow">{t('身份')}</span><Icon name="chev" size={16} />
        </button> : <label className="gi-field"><span className="t-caption gi-label">{t('名字')}</span>
          <input className="input t-body" value={f.name} maxLength={40} onChange={set('name')} /></label>}
        {!b.is_main && <label className="gi-field"><span className="t-caption gi-label">{t('它做什么')}</span>
          <textarea className="textarea t-body" rows={3} value={f.purpose} maxLength={300} onChange={set('purpose')} /></label>}
        <label className="gi-field"><span className="t-caption gi-label">{t('标签')}</span>
          <input className="input t-body" value={f.label} maxLength={40} onChange={set('label')} placeholder={t('比如：调研、写作、记账')} /></label>
        <label className="gi-field"><span className="t-caption gi-label">{t('模型')}</span>
          <input className="input t-body" value={f.model} maxLength={120} onChange={set('model')} placeholder={t('同主 Bot')} /></label>
        <div className="gi-field"><span className="t-caption gi-label">{t('工具')}</span>
          <Toggle on={!tools.length} label={t('同主 Bot（全部工具）')} onChange={(v) => setTools(v ? [] : ['pam'])} />
          {TOOL_NS.map(([n, label]) => <Toggle key={n} on={tools.includes(n)} label={label} onChange={(v) => setTools(v ? [...tools, n] : tools.filter((x) => x !== n))} />)}
          {extra.length > 0 && <details className="t-caption"><summary>{t('详情')}</summary>{t('另外还允许：{0}', extra.join(', '))}</details>}
        </div>
        {err && <p className="t-caption gi-err" role="alert">{err}</p>}
        <hr className="sb-sep" />
        {!b.archived && <button className="gi-row t-body" onClick={() => go('chat', { s: b.session_id })}><Icon name="chat" />{t('打开单聊')}</button>}
        {!b.is_main && <button className="gi-row t-body" disabled={busy} onClick={toggleArchive}><Icon name={b.archived ? 'unarchive' : 'archive'} />{b.archived ? t('恢复这个 Bot') : t('归档这个 Bot')}</button>}
      </div>
    </Head>
  )
}
