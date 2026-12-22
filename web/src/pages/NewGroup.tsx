// 新建群聊（collab §3.6，照 Grok chunk-new-chat-bar）：#/newgroup。顶部「发给：」收件人 chip（下拉已有 Bot，输新名字时最后一行「新建 Bot「x」」，
// 重名直接选已有的）、可选群名；输入框占位「发给群」。发送 = groups.create 成功后再 chat.stream 第一条，然后进群。
// 失败按码出文案（group_create_failed / group_rollback_failed / 超时或断线 = 没确认），草稿和成员都留着（sessionStorage）；第一条消息不发。
// 已归档的 Bot（照 Grok 的 Hidden Bots：还是那个 Bot，能被选中）：下拉里标「已归档」，选中后 chip 也标，下面一行「已归档。恢复后才能加进群」+「恢复」；没恢复「建群」不可点。
// 布局照 Figma「8b Bot 与群聊」N1–N3、E1–E3：标题行右边「建群」（少于 1 个 Bot 不可点，有草稿就一起发出），失败条和用量提示在输入框上方
import { useEffect, useRef, useState } from 'react'
import { useChat } from '../App'
import { go, replaceRoute, useConn, useCore } from '../lib/core'
import { t } from '../lib/i18n'
import { NEW_GROUP, dismissUsageNotice, usageNoticeSeen, useBots, type Bot, type Group } from '../lib/bots'
import { useModule } from '../lib/modules'
import { BotAvatar } from '../components/BotAvatar'
import { Icon } from '../components/Icon'
import { Composer } from './Chat'
import { ModuleOff, toast } from '../components/ui'

type Pick = { bot_id?: string; name: string; avatar?: string | null; archived?: boolean }
const KEY = 'pam.newgroup'
const load = (): { picks: Pick[]; name: string } => { try { return { picks: [], name: '', ...JSON.parse(sessionStorage.getItem(KEY) || '{}') } } catch { return { picks: [], name: '' } } }
const same = (a: string, b: string) => a.trim().toLowerCase() === b.trim().toLowerCase()

export function NewGroup() {
  const on = useModule('groups')
  const c = useCore()
  const conn = useConn()
  const store = useChat()
  const bots = useBots(true)
  const [picks, setPicks] = useState<Pick[]>(() => load().picks)
  const [gname, setGname] = useState(() => load().name)
  const [q, setQ] = useState('')
  const [sel, setSel] = useState(0)
  const [open, setOpen] = useState(false)
  const [fail, setFail] = useState<{ text: string; retry: boolean; last: string } | null>(null)
  const [sending, setSending] = useState(false)
  const [restoring, setRestoring] = useState<string | null>(null)
  const [usageSeen, setUsageSeen] = useState(usageNoticeSeen)
  const input = useRef<HTMLInputElement>(null)
  const online = conn.state === 'connected' || conn.state === 'local'
  useEffect(() => { sessionStorage.setItem(KEY, JSON.stringify({ picks, name: gname })) }, [picks, gname])
  useEffect(() => { setTimeout(() => input.current?.focus(), 50) }, [])

  const all = bots.data ?? [] // 含已归档的（照 Grok Hidden Bots）
  // chip 上的归档状态以 Core 为准：别处恢复 / 归档了，这里跟着变
  const live = (p: Pick) => (p.bot_id ? all.find((b) => b.bot_id === p.bot_id)?.archived ?? p.archived : false)
  const archivedPicks = picks.filter((p) => live(p))
  const chosen = (b: Bot) => picks.some((p) => p.bot_id === b.bot_id)
  // 已归档的只在输入名字时出现（默认列表保持干净），照 Grok 的 Hidden Bots 仍可选中
  const hits = all.filter((b) => !chosen(b) && (q.trim() ? b.name.toLowerCase().includes(q.trim().toLowerCase()) : !b.archived))
  const exact = all.find((b) => same(b.name, q))
  const canCreate = !!q.trim() && !exact && !picks.some((p) => same(p.name, q))
  const rows: ({ kind: 'bot'; b: Bot } | { kind: 'new'; name: string })[] = [...hits.map((b) => ({ kind: 'bot' as const, b })), ...(canCreate ? [{ kind: 'new' as const, name: q.trim().slice(0, 40) }] : [])]
  const add = (r: (typeof rows)[number]) => {
    // 名字和已有 Bot 重名：直接选已有的，不新建（§3.6）
    if (r.kind === 'bot') setPicks([...picks, { bot_id: r.b.bot_id, name: r.b.name, avatar: r.b.avatar, archived: r.b.archived }])
    else if (exact) { if (!chosen(exact)) setPicks([...picks, { bot_id: exact.bot_id, name: exact.name, avatar: exact.avatar, archived: exact.archived }]) }
    else setPicks([...picks, { name: r.name }])
    setQ(''); setSel(0); setFail(null); setOpen(false); input.current?.focus() // 选完先收起下拉（不挡住下面的归档提示），再输字又会展开
  }
  const onKey = (e: React.KeyboardEvent) => {
    if (e.nativeEvent.isComposing) return
    if (e.key === 'ArrowDown' && rows.length) { e.preventDefault(); setOpen(true); setSel((sel + 1) % rows.length) }
    else if (e.key === 'ArrowUp' && rows.length) { e.preventDefault(); setSel((sel - 1 + rows.length) % rows.length) }
    else if (e.key === 'Enter' && q.trim() && rows.length) { e.preventDefault(); add(rows[Math.min(sel, rows.length - 1)]) }
    else if (e.key === 'Backspace' && !q && picks.length) setPicks(picks.slice(0, -1))
    else if (e.key === 'Escape') setOpen(false)
  }

  const restore = async (p: Pick) => {
    if (!p.bot_id || restoring) return
    setRestoring(p.bot_id)
    try {
      await c.request('bots.unarchive', { bot_id: p.bot_id })
      setPicks((ps) => ps.map((x) => (x.bot_id === p.bot_id ? { ...x, archived: false } : x)))
      setFail(null); bots.refetch()
    } catch { toast(t('没恢复成，稍后再试'), { tone: 'bad' }) } finally { setRestoring(null) }
  }
  const send = async (text: string) => {
    if (!picks.length || sending || archivedPicks.length) throw new Error('empty') // text 为空 = 点了标题行的「建群」且没写第一条
    setSending(true); setFail(null)
    let g: Group
    try {
      const r = await c.request<{ group: Group }>('groups.create', {
        ...(gname.trim() ? { name: gname.trim() } : {}),
        member_bot_ids: picks.filter((p) => p.bot_id).map((p) => p.bot_id),
        new_bots: picks.filter((p) => !p.bot_id).map((p) => ({ name: p.name })),
      }, 30_000)
      g = r.group
    } catch (e) {
      const code = (e as { code?: string })?.code
      setSending(false)
      if (code === 'bot_archived') { // 列表还没刷到归档状态：把 Core 说的那个标上，显示同一行恢复提示
        const nm = /「(.+?)」/.exec((e as Error).message ?? '')?.[1]
        setPicks((ps) => ps.map((x) => (x.bot_id && (!nm || same(x.name, nm)) && all.find((b) => b.bot_id === x.bot_id)?.archived !== false ? { ...x, archived: true } : x)))
        bots.refetch()
      } else if (code === 'group_rollback_failed') setFail({ text: t('群聊没建成，有些新建的 Bot 没能删掉。草稿还在，先看看 Bot 列表再试。'), retry: false, last: text })
      else if (code === 'timeout' || code === 'disconnected' || code === 'offline') setFail({ text: t('没确认群聊是否建好，草稿还在，消息没发出。先看看群聊列表再新建。'), retry: false, last: text })
      else setFail({ text: t('群聊没建成。草稿和成员都还在，检查一下再试。'), retry: true, last: text })
      throw e // Composer 把文字放回输入框
    }
    sessionStorage.removeItem(KEY); sessionStorage.removeItem('pam.draft.' + NEW_GROUP)
    setSending(false)
    replaceRoute('chat', { s: g.session_id })
    if (text.trim()) await store.send(g.session_id, text).catch(() => {}) // 群已建好：第一条没发出就留在群里显示「没发出去 · 重发」
  }

  const draft = () => sessionStorage.getItem('pam.draft.' + NEW_GROUP) ?? ''
  if (!on) return <ModuleOff />
  return (
    <div className="chat new-group">
      <div className="side-title-row">
        <button className="icon-btn" onClick={() => go('chat')} aria-label={t('回到主要聊天')} title={t('回到主要聊天')}><Icon name="back" /></button>
        <h1 className="t-card-title ellipsis grow">{t('新建群聊')}</h1>
        <button className="btn primary sm" disabled={!picks.length || sending || !online || archivedPicks.length > 0} onClick={() => send(draft()).catch(() => {})}
          title={picks.length ? undefined : t('先选至少一个 Bot')}>{t('建群')}</button>
      </div>
      <div className="ng-bar">
        <div className="ng-to" onClick={() => input.current?.focus()}>
          <span className="t-body ng-label">{t('发给：')}</span>
          {picks.map((p, i) => (
            <span key={p.bot_id ?? 'new:' + p.name} className="ng-chip t-body">
              <span>{p.name}</span>{!p.bot_id && <span className="t-caption ng-new">{t('新')}</span>}
              {live(p) && <span className="t-caption ng-archived">{t('已归档')}</span>}
              <button className="icon-btn" onClick={(e) => { e.stopPropagation(); setPicks(picks.filter((_, j) => j !== i)) }} aria-label={t('移除 {0}', p.name)} title={t('移除 {0}', p.name)}><Icon name="close" size={14} /></button>
            </span>
          ))}
          <input ref={input} className="ng-input t-body grow" value={q} placeholder={picks.length ? '' : t('输入 Bot 名字')} aria-label={t('收件人')}
            role="combobox" aria-expanded={open && rows.length > 0} aria-controls="ng-menu"
            onChange={(e) => { setQ(e.target.value); setSel(0); setOpen(true) }} onFocus={() => { if (!picks.length) setOpen(true) }} onBlur={() => setTimeout(() => setOpen(false), 120)} onKeyDown={onKey} />
        </div>
        {open && rows.length > 0 && (
          <div className="ng-menu sq" role="listbox" id="ng-menu">
            {hits.length > 0 && <div className="t-caption mention-head">{t('Bot')}</div>}
            {rows.map((r, i) => (
              <button key={r.kind === 'bot' ? r.b.bot_id : 'new'} role="option" aria-selected={i === Math.min(sel, rows.length - 1)} tabIndex={-1} className={r.kind === 'new' ? 'ng-new-row' : ''}
                onMouseEnter={() => setSel(i)} onMouseDown={(e) => e.preventDefault()} onClick={() => add(r)}>
                {r.kind === 'bot'
                  ? <><BotAvatar botId={r.b.bot_id} name={r.b.name} avatar={r.b.avatar} size="md" /><span className="t-body">{r.b.name}</span>
                    {r.b.archived ? <span className="t-caption mention-label ng-archived">{t('已归档')}</span>
                      : (r.b.is_main || r.b.label) && <span className="t-caption mention-label">{r.b.is_main ? t('主 Bot') : r.b.label}</span>}</>
                  : <><Icon name="plus" /><span className="t-body ng-new">{t('新建 Bot「{0}」', r.name)}</span></>}
              </button>
            ))}
          </div>
        )}
        <label className="ng-name-row">
          <span className="t-body ng-label">{t('群名')}</span>
          <input className="ng-input t-body grow" value={gname} maxLength={60} onChange={(e) => setGname(e.target.value)} aria-label={t('群名（可不填）')}
            placeholder={picks.length ? joinNames(picks.map((p) => p.name)) : t('可不填，不填按成员名拼')} />
        </label>
        {archivedPicks.map((p) => (
          <div key={'arch:' + p.bot_id} className="ng-archived-row t-caption" role="status">
            <Icon name="info" size={16} /><span className="grow">{t('「{0}」已归档。恢复后才能加进群。', p.name)}</span>
            <button className="btn sm" disabled={!online || restoring === p.bot_id} onClick={() => restore(p)}>{t('恢复')}</button>
          </div>
        ))}
        {!picks.length && <p className="t-caption ng-hint">{t('少于 1 个 Bot 时「建群」不可点。输入一个新名字就能新建 Bot。')}</p>}
      </div>
      <div className="thread ng-body" />
      <div>
        {fail && (
          <div className="ng-fail t-body" role="alert">
            <Icon name="warn" size={18} />
            <div className="grow">
              <p>{fail.text}</p>
              {fail.retry && <button className="btn sm" disabled={!online || sending} onClick={() => send(fail.last).catch(() => {})}>{t('重试')}</button>}
            </div>
          </div>
        )}
        {!fail && picks.length > 0 && !usageSeen && (
          <div className="group-usage t-caption" role="note">
            <Icon name="info" size={18} /><span className="grow">{t('群聊里每条消息会由多个 Bot 处理，用量更多')}</span>
            <button className="icon-btn" onClick={() => { dismissUsageNotice(); setUsageSeen(true) }} aria-label={t('关闭群聊用量提示')} title={t('关闭群聊用量提示')}><Icon name="close" size={16} /></button>
          </div>
        )}
        <Composer draftKey={NEW_GROUP} streaming={false} disabled={!online || sending} onSend={send} onStop={() => {}} placeholder={t('发给群')} execMode={false}
          quote={null} name="" onClearQuote={() => {}} noSlash noAttach blockedReason={!picks.length ? t('先选至少一个 Bot') : archivedPicks.length ? t('先恢复已归档的 Bot') : undefined} />
      </div>
    </div>
  )
}

/** 不填群名时的默认名，和 Core 的 display_name 同规则：A、B 和 C（英文 A, B and C） */
export function joinNames(names: string[]): string {
  if (names.length <= 1) return names[0] ?? ''
  return t('{0} 和 {1}', names.slice(0, -1).join(t('、')), names[names.length - 1])
}
