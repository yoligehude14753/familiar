// 任务理解条（docs/design/intent.md §4.4）：每个前台回合一行，按输入消息独立展开和编辑。
// brief.get 和 brief.updated 都是当前会话全部前台回合的快照。
// 点开看交付物 / 怎么算做完 / 约束 / 默认值（标「默认」）；「改一下」改目的、默认值或补一句 → brief.revise（先停这一轮再按新理解重来）。
import { useEffect, useRef, useState } from 'react'
import { useCore, useEvents } from '../lib/core'
import { briefsOf, editOf, revisePatch, type Brief, type BriefEdit, type BriefSnapshot } from '../lib/brief'
import { t as tr } from '../lib/i18n'
import { userMessage } from '../lib/errors'
import { Icon } from './Icon'
import { toast } from './ui'

type OnRevise = (patch: Record<string, unknown>, goal: string) => Promise<void>

export function BriefBar({ sessionId, isMine, online, onRevise }: {
  sessionId: string | null // 请求用：主聊天传 null
  isMine: (sid: string) => boolean // 事件里的 session_id 是不是这个会话（主聊天的真实 id 由 ChatStore.key 认）
  online: boolean
  onRevise: OnRevise
}) {
  const c = useCore()
  const [briefs, setBriefs] = useState<Brief[]>([])
  const seq = useRef(0)
  useEffect(() => { setBriefs([]) }, [sessionId])
  useEffect(() => {
    if (!online) return
    const request = ++seq.current
    c.request<BriefSnapshot>('brief.get', sessionId ? { session_id: sessionId } : {}).then((r) => {
      if (seq.current === request) setBriefs(briefsOf(r))
    }).catch(() => {})
    return () => { seq.current++ }
  }, [c, sessionId, online])
  useEvents(['brief.updated'], (e) => {
    const p = e.payload as BriefSnapshot & { session_id?: string }
    if (!p?.session_id || !isMine(p.session_id)) return
    seq.current++ // 后到的旧查询不能覆盖新事件
    setBriefs(briefsOf(p))
  })
  if (!briefs.length) return null
  return (
    <div className="brief-row" style={briefs.length > 1 ? { maxHeight: '40vh', overflowY: 'auto' } : undefined}>
      {briefs.map((brief, i) => <BriefItem key={brief.input_message_id} brief={brief} spaced={i > 0} onRevise={onRevise} />)}
    </div>
  )
}

function BriefItem({ brief, spaced, onRevise }: { brief: Brief; spaced: boolean; onRevise: OnRevise }) {
  const [open, setOpen] = useState(false)
  const [edit, setEdit] = useState<BriefEdit | null>(null)
  const [sending, setSending] = useState(false)
  const patch = edit ? revisePatch(brief, edit) : null
  const submit = async () => {
    if (!patch || sending) return
    setSending(true)
    try { await onRevise(patch, edit!.goal.trim() || brief.goal); setEdit(null); setOpen(false) }
    catch (e) { toast(userMessage(e), { tone: 'bad' }) }
    finally { setSending(false) }
  }
  const rows: [string, string[]][] = [[tr('要交付'), brief.deliverables], [tr('怎么算做完'), brief.acceptance], [tr('约束'), brief.constraints]]
  return (
      <div className={`brief-bar ${open ? 'open' : ''}`} style={spaced ? { marginTop: 6 } : undefined} role="status" aria-live="polite">
        <div className="brief-head">
          <button className="brief-toggle" onClick={() => { setOpen(!open); if (open) setEdit(null) }} aria-expanded={open} title={open ? tr('收起详情') : tr('展开详情')}>
            <span className="brief-main">
              <span className="brief-state shimmer-text">{brief.by === 'user' ? tr('正在按你改的做') : tr('正在按这个理解做')}</span>
              <span className="brief-goal t-body">{brief.goal}</span>
            </span>
            <Icon name="chev" size={14} />
          </button>
          {!edit && <button className="btn sm" onClick={() => { setOpen(true); setEdit(editOf(brief)) }}>{tr('改一下')}</button>}
        </div>
        {open && !edit && (
          <div className="brief-body t-caption">
            {rows.filter(([, v]) => v.length).map(([k, v]) => (
              <div key={k} className="brief-sec"><div className="brief-k">{k}</div><ul>{v.map((x, i) => <li key={i}>{x}</li>)}</ul></div>
            ))}
            {brief.assumptions.length > 0 && (
              <div className="brief-sec"><div className="brief-k">{tr('没说的，我先这么定')}</div>
                <ul>{brief.assumptions.map((a, i) => <li key={i}><span>{a.item}{tr('：')}{a.default}</span><span className="brief-default">{tr('默认')}</span></li>)}</ul>
              </div>
            )}
            {brief.question && <div className="brief-sec"><div className="brief-k">{tr('想跟你确认')}</div><div>{brief.question}</div></div>}
          </div>
        )}
        {edit && (
          <div className="brief-edit">
            <label className="brief-field"><span className="brief-k t-caption">{tr('目的')}</span>
              <input className="input" value={edit.goal} onChange={(e) => setEdit({ ...edit, goal: e.target.value })} autoFocus />
            </label>
            {brief.assumptions.map((a, i) => (
              <label key={i} className="brief-field"><span className="brief-k t-caption">{a.item}</span>
                <input className="input" value={edit.defaults[i] ?? ''} placeholder={a.default} onChange={(e) => { const d = [...edit.defaults]; d[i] = e.target.value; setEdit({ ...edit, defaults: d }) }} />
              </label>
            ))}
            <label className="brief-field"><span className="brief-k t-caption">{tr('还要补充')}</span>
              <textarea className="input" rows={2} value={edit.note} placeholder={tr('比如：别动现有接口')} onChange={(e) => setEdit({ ...edit, note: e.target.value })} />
            </label>
            <div className="brief-actions">
              <span className="t-caption muted grow">{tr('会先停下手上的，再按这个重新来')}</span>
              <button className="btn sm" onClick={() => setEdit(null)} disabled={sending}>{tr('取消')}</button>
              <button className="btn primary sm" onClick={submit} disabled={!patch || sending}>{sending ? tr('正在发…') : tr('按这个重新来')}</button>
            </div>
          </div>
        )}
      </div>
  )
}
