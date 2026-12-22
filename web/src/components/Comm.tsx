// 跨会话通信 session_comm（docs/design/collab.md §2.6，Figma「7 跨会话通信」）：来源条、会话间消息组、信息面板「关联会话」。
// 用法：useCommEnabled() 判断开关；MessageView 里 <CommOrigin m />；Thread 里连续的跨会话消息包进 <CommGroup>；<LinkedSessions sid />。
// 开关：useModule('session_comm')（docs/design/modules.md「客户端」）；关着时退化成「来自 X：」前缀，ⓘ 不出现。
import { useEffect, useState, type ReactNode } from 'react'
import { go, useCore } from '../lib/core'
import type { CoreClient } from '../lib/client'
import { t as tr } from '../lib/i18n'
import { useModule } from '../lib/modules'
import { MAIN } from '../lib/chat'
import type { Message } from '../lib/types'
import { Icon } from './Icon'
import { Dialog, toast } from './ui'

export type CommMeta = { delivery_id?: string; from_session?: string; from_title?: string; from_address?: string; hop?: number; summary?: string; idle_of?: string }
export const commOf = (m: Message): CommMeta | null => (m.role === 'user' && m.meta?.comm && (m.origin === 'comm' || m.origin === 'comm_idle' || m.origin === 'workflow_done') ? m.meta.comm : null)
export const isIdle = (m: Message) => m.origin === 'comm_idle' && !!commOf(m)
/** 模块关着时的退化：正文前的文字前缀「来自 X：」 */
export const commPrefix = (m: Message) => { const c = commOf(m); return c && !isIdle(m) ? tr('来自 {0}：', c.from_title || tr('另一个会话')) : '' } // 空闲通知本身就写了谁，不再加

/** 模块开关：统一走 lib/modules（hello_ok.modules / modules.updated），不自己探测 */
export const useCommEnabled = () => useModule('session_comm')

async function openFrom(c: CoreClient, sid?: string) {
  if (!sid) return
  try {
    await c.request('sessions.get', { session_id: sid })
    go('chat', sid === 'main' ? {} : { s: sid })
  } catch {
    toast(tr('这个会话已经删除了'), { tone: 'bad' })
  }
}

/** 来源条：「来自 <标题> ›」，点了跳到发送方会话 */
export function CommOrigin({ m }: { m: Message }) {
  const c = useCore()
  const meta = commOf(m)
  if (!meta || isIdle(m)) return null
  return (
    <button className="comm-origin t-caption" onClick={() => openFrom(c, meta.from_session)} aria-label={tr('来自 {0}，打开这个会话', meta.from_title || '')}>
      <Icon name="side" size={16} /><span className="ellipsis">{tr('来自 {0}', meta.from_title || tr('另一个会话'))}</span><Icon name="chev" size={16} />
    </button>
  )
}

/** 空闲通知：组里只占一行「<标题> 已完成」 */
export function CommIdleLine({ m }: { m: Message }) {
  const meta = commOf(m)
  return <div className="msg assistant comm-idle t-caption"><Icon name="check" size={16} /><span>{tr('{0} 已完成', meta?.from_title || tr('另一个会话'))}</span></div>
}

/** 连续 2 条以上的跨会话消息折叠成一组（照 Grok Bot agent-comm-group） */
export function CommGroup({ count, children }: { count: number; children: ReactNode }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="comm-group">
      <button className="comm-group-head" aria-expanded={open} onClick={() => setOpen(!open)}>
        <Icon name="side" size={20} /><span className="grow">{tr('{0} 条会话间消息', count)}</span>
        <span className={open ? 'flip' : ''}><Icon name="down" size={20} /></span>
      </button>
      {open && <div className="comm-group-body">{children}</div>}
    </div>
  )
}

type Linked = { session_id: string; title: string; kind: string; address: string; archived: boolean; last_at: number; count: number }
const kindLabel = (k: string) => ({ main: tr('主要聊天'), side: tr('旁聊'), discuss: tr('动态讨论'), idea: tr('点子'), goal: tr('目标'), subagent: tr('子任务') } as Record<string, string>)[k] || tr('会话')

/** 会话信息面板「关联会话」：comm.linked；模块关着或没有就不显示 */
export function LinkedSessions({ sid }: { sid: string }) {
  const c = useCore()
  const on = useCommEnabled()
  const [rows, setRows] = useState<Linked[] | null>(null)
  useEffect(() => {
    if (!on) { setRows(null); return }
    c.request<{ sessions: Linked[] }>('comm.linked', { session_id: sid }).then((r) => setRows(r.sessions || [])).catch(() => setRows(null))
  }, [c, sid, on])
  if (!on || !rows?.length) return null
  return (
    <section className="comm-linked" aria-label={tr('关联会话')}>
      <h2 className="t-section">{tr('关联会话')}</h2>
      {rows.map((r) => (
        <button key={r.session_id} className="comm-linked-row" onClick={() => openFrom(c, r.session_id)}>
          <Icon name={r.kind === 'goal' ? 'goal' : r.kind === 'idea' ? 'idea' : r.kind === 'main' ? 'chat' : 'side'} />
          <span className="grow">
            <span className="t-card-title ellipsis">{r.title}</span>
            <span className="t-caption">{tr('{0} · {1} 条', kindLabel(r.kind), r.count)}</span>
          </span>
          <Icon name="chev" />
        </button>
      ))}
    </section>
  )
}

/** 聊天页右上 ⓘ：会话信息面板（这一期只有「关联会话」，模块关着时按钮也不出现） */
export function CommInfoButton({ sid: key }: { sid: string }) {
  const sid = key === MAIN ? 'main' : key // 主聊天在本地用占位键 __main__，Core 里是 main
  const on = useCommEnabled()
  const [open, setOpen] = useState(false)
  useEffect(() => setOpen(false), [sid])
  if (!on) return null
  return (
    <span className="comm-info">
      <button className="icon-btn" aria-label={tr('会话信息')} title={tr('会话信息')} aria-expanded={open} onClick={() => setOpen(!open)}><Icon name="info" /></button>
      {open && (
        <div className="comm-info-panel" role="dialog" aria-label={tr('会话信息')}>
          <LinkedSessions sid={sid} />
          <EmptyLinked sid={sid} />
        </div>
      )}
    </span>
  )
}

/** 手机主聊天：⋯ 里的「会话信息」打开同样的内容 */
export function CommInfoDialog({ sid: key, onClose }: { sid: string; onClose: () => void }) {
  const sid = key === MAIN ? 'main' : key
  return (
    <Dialog title={tr('会话信息')} onClose={onClose}>
      <LinkedSessions sid={sid} />
      <EmptyLinked sid={sid} />
    </Dialog>
  )
}

function EmptyLinked({ sid }: { sid: string }) {
  const c = useCore()
  const [none, setNone] = useState(false)
  useEffect(() => { c.request<{ sessions: unknown[] }>('comm.linked', { session_id: sid }).then((r) => setNone(!r.sessions?.length)).catch(() => setNone(true)) }, [c, sid])
  return none ? <div className="t-caption comm-linked-empty">{tr('还没有和别的会话互发过消息')}</div> : null
}
