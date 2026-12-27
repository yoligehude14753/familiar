// 聊天中的执行过程。正在进行时显示当前动作，结束后同一入口显示步数和用时。
// 时间线只呈现动作、结果状态和来源。原始工具回包与思考正文留在消息数据里。
import { useId, useState } from 'react'
import { Icon } from './Icon'
import { toolActivity } from './Cards'
import { t as tr } from '../lib/i18n'
import type { ToolCall } from '../lib/types'
import { hostOf, webStep } from '../lib/webSteps'
import { collapsedLine, publicTarget, stepAction, stepOutcome, stepState, toolsOf, type TraceItem } from '../lib/trace'
import { ContextInspector } from './ContextInspector'
import './trace.css'

export function StatusLine({ text }: { text: string }) {
  return <span className="trace-status" role="status"><span className="spin xs" aria-hidden="true" /><span>{text}</span></span>
}

/** 没收到 turn.status 时，沿用工具活动表，不直接使用可能含参数的标签。 */
export const stepLabel = (t: ToolCall) => /^(?:cron|tasks)\b/.test(t.name) ? stepAction(t) : toolActivity(t.name)

export function Process({ items, live, status, end, sid, mid }: { items: TraceItem[]; live: boolean; status?: string | null; end?: 'interrupted' | 'failed' | null; sid?: string; mid?: string | null }) {
  const [open, setOpen] = useState(false)
  const id = useId()
  const tools = toolsOf(items)
  const current = live && status
  const label = current || collapsedLine(items, end)
  if (!tools.length) {
    if (current) return (
      <div className="trace">
        <StatusLine text={current} />
        <ContextInspector sessionId={sid} messageId={mid} />
      </div>
    )
    if (label && !live) return (
      <div className="trace">
        <span className="trace-duration">{label}</span>
        <ContextInspector sessionId={sid} messageId={mid} />
      </div>
    )
    if (status) return (
      <div className="trace">
        <StatusLine text={status} />
        <ContextInspector sessionId={sid} messageId={mid} />
      </div>
    )
    return (sid || mid) && !live ? <div className="trace"><ContextInspector sessionId={sid} messageId={mid} /></div> : null
  }
  return (
    <div className={'trace' + (open ? ' open' : '')}>
      <button type="button" className="trace-fold" aria-controls={open ? id : undefined} aria-expanded={open} onClick={() => setOpen(!open)}>
        {current ? <StatusLine text={current} /> : <span className="trace-summary">
          {label.split(' · ').map((part, index) => <span key={index}>{index > 0 && ' · '}{part}</span>)}
        </span>}
        <Icon name={open ? 'expand' : 'chev'} size={16} />
      </button>
      {open && <>
        <ol id={id} className="trace-list">
          {tools.map(t => <Step key={t.tool_call_id} tool={t} />)}
        </ol>
        <ContextInspector sessionId={sid} messageId={mid} />
      </>}
    </div>
  )
}

function Step({ tool }: { tool: ToolCall }) {
  const state = stepState(tool)
  const web = webStep(tool)
  const sources = web?.url ? [{ title: web.title, url: web.url }] : web?.sources
  const outcome = stepOutcome(tool)
  return (
    <li className={'trace-step ' + state}>
      <span className="trace-ic" aria-hidden="true">
        {state === 'running' ? <span className="spin xs" /> : <Icon name={state === 'ok' ? 'check' : 'warn'} size={16} />}
      </span>
      <div className="trace-label">
        {stepAction(tool)}
        {outcome && <span className="trace-outcome"> · {outcome}</span>}
        {state === 'running' && <span className="sr-only">{tr('进行中')}</span>}
        {!!sources?.length && <ul className="trace-sources">
          {sources.map(({ url, title }) => <li key={url}>
            <a href={url} target="_blank" rel="noopener noreferrer">{publicTarget(title) || hostOf(url) || tr('网页')}<Icon name="ext" size={16} /></a>
          </li>)}
        </ul>}
      </div>
    </li>
  )
}
