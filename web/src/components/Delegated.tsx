// 「交办的事」（T-021，Figma A14–A19：输入框上方灰底圆角一块，组头「N 件事在后台做 ^」，每行两行字 + 右边「停止」）。
// 子任务、后台命令、工作流、浏览器任务、手机任务每样一行；点行只读看过程（子任务的对话、命令的输出在弹层里看，工作流 / 浏览器 / 手机开各自的页和卡），
// 「停止」只停这一件（runs.stop）。没有派出去的事时整块不出。列表规则在 lib/delegated
import { useState } from 'react'
import { go, useCore, useQuery } from '../lib/core'
import { t as tr } from '../lib/i18n'
import { userMessage } from '../lib/errors'
import { askingLine, canSupplement, headLine, itemLine, itemName, opensInline, progressLine, supplementDraft, type DelegatedItem } from '../lib/delegated'
import type { Message } from '../lib/types'
import { Icon } from './Icon'
import { openViewer } from './Browser'
import { Dialog, toast } from './ui'
import { usePoll } from '../lib/poll'

const EVENTS = ['agent.status', 'subagents.updated', 'workflows.updated', 'tasks.updated', 'delta.turn_done', 'delta.tool_started', 'delta.tool_completed']

export function Delegated({ sessionId, onJump, onSupplement }: { sessionId: string | null; onJump: (mid: string) => void; onSupplement?: (item: DelegatedItem) => void }) {
  const c = useCore()
  const q = useQuery<{ items: DelegatedItem[] }>('chat.delegated', sessionId ? { session_id: sessionId } : {}, EVENTS)
  const items = q.data?.items ?? []
  const [open, setOpen] = useState(true)
  const [now, setNow] = useState(Date.now())
  const [stopping, setStopping] = useState<Set<string>>(new Set())
  const [view, setView] = useState<DelegatedItem | null>(null)
  const refetch = q.refetch
  // 有在做的事时每 5 秒刷新一次（已做多久、状态，浏览器 / 手机任务的进展没有统一事件）
  usePoll(() => { setNow(Date.now()); return refetch() }, 5000, items.length > 0)
  if (!items.length) return null
  const stop = async (x: DelegatedItem) => {
    const id = x.kind + ':' + x.key
    setStopping((s) => new Set(s).add(id))
    try {
      const { status } = await c.request<{ status: string }>('runs.stop', { kind: x.kind, key: x.key })
      if (status === 'stopping') {
        q.setData((d) => d && { items: d.items.map((y) => y.kind === x.kind && y.key === x.key ? { ...y, state: status } : y) })
      }
    }
    catch (e) { toast(userMessage(e), { tone: 'bad' }) }
    finally { setStopping((s) => { const n = new Set(s); n.delete(id); return n }); void refetch() }
  }
  const show = (x: DelegatedItem) => {
    if (opensInline(x.kind)) return setView(x)
    if (x.kind === 'workflow' && x.view.run_id) return go('workflow_run', { r: x.view.run_id })
    if (x.kind === 'browser' && x.view.task_id) return openViewer(x.view.task_id)
    if (x.kind === 'phone' && x.view.message_id) return onJump(x.view.message_id)
  }
  const supplement = (x: DelegatedItem) => {
    if (onSupplement) { onSupplement(x); return }
    window.dispatchEvent(new CustomEvent('pam:focus-composer', { detail: { prefill: supplementDraft(x), target: { kind: x.kind, key: x.key } } }))
  }
  return (
    <section className="dlg-box" aria-label={tr('交办的事')}>
      <button className="dlg-head t-caption" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="grow">{headLine(items.length)}</span>
        <span className={open ? 'ws-chev open' : 'ws-chev'} aria-hidden><Icon name="expand" size={12} /></span>
      </button>
      {open && <ul className="dlg-rows">
        {items.map((x) => {
          const id = x.kind + ':' + x.key
          return (
            <li key={id} className="dlg-row">
              <button className="dlg-main" onClick={() => show(x)}>
                <span className="t-body dlg-name">{itemName(x)}
                  {canSupplement(x) && <span className="chip dlg-cap">{tr('可补充')}</span>}
                </span>
                <span className="t-caption dlg-sub">{[itemLine(x, now), x.kind === 'subagent' && (x.state === 'queued' || x.progress === 'running') ? '' : progressLine(x)].filter(Boolean).join(' · ')}</span>
                {x.asking && askingLine(x.asking) && <span className="t-caption dlg-ask" role="status">{askingLine(x.asking)}</span>}
              </button>
              {canSupplement(x) && <button className="btn sm" disabled={stopping.has(id)} onClick={() => supplement(x)}>{tr('补充')}</button>}
              <button className="btn sm" disabled={stopping.has(id) || x.state === 'stopping'} onClick={() => void stop(x)}>{stopping.has(id) ? tr('正在停…') : tr('停止')}</button>
            </li>
          )
        })}
      </ul>}
      {view && <DelegatedView item={view} onClose={() => setView(null)} />}
    </section>
  )
}

/** 只读看一件事做到哪了：子任务的对话（正文 + 每步一句），后台命令 / 年报后台任务的实时进展输出 */
function DelegatedView({ item, onClose }: { item: DelegatedItem; onClose: () => void }) {
  const q = useQuery<{ kind: string; status: string; messages?: Message[]; output?: string }>('chat.delegated.view', { kind: item.kind, key: item.key },
    ['subagents.updated', 'agent.status', 'tasks.updated'])
  usePoll(() => q.refetch(), 3000, item.kind === 'command' || item.kind === 'annual_report')
  const d = q.data
  return (
    <Dialog title={itemName(item)} onClose={onClose} wide>
      {!d ? <p className="t-caption muted">{q.error || tr('加载中…')}</p>
        : (d.kind === 'command' || d.kind === 'annual_report') ? <pre className="dlg-out">{d.output || tr('还没有输出')}</pre>
        : <div className="dlg-msgs">
          {(d.messages ?? []).filter((m) => m.role === 'assistant').map((m) => (
            <div key={m.message_id} className="dlg-msg">
              {(m.tools ?? []).filter((x) => x.label).map((x) => <div key={x.tool_call_id} className="t-caption muted">{x.label}</div>)}
              {m.text && <div className="t-body">{m.text}</div>}
            </div>
          ))}
          {!(d.messages ?? []).some((m) => m.role === 'assistant') && <p className="t-caption muted">{tr('刚开始，还没有进展')}</p>}
        </div>}
    </Dialog>
  )
}
