// 工作流的聊天卡（Figma「9 工作流」W1–W6）：运行卡 workflow_run（运行中 / 完成 / 失败 / 已停止 / 等待确认）和工作流审批卡（approval card.kind=workflow）。
// 运行卡的 state 由 Core 推（delta.presentation update），这里只渲染；「查看」进运行详情，「停止」workflows.stop，「重跑」resume fresh，「续跑」resume。
import { useState } from 'react'
import { Icon } from './Icon'
import { toast } from './ui'
import { go, useCore } from '../lib/core'
import { router } from '../lib/router'
import { t } from '../lib/i18n'
import { userMessage } from '../lib/errors'
import { md } from '../lib/format'
import { statusText, stopReason } from '../lib/workflows'
import type { Approval, Presentation } from '../lib/types'

export function WorkflowRunCard({ p }: { p: Presentation }) {
  const c = useCore()
  const d = p.data || {}
  const s: any = p.state || {}
  const st: string = s.status || 'queued'
  const [busy, setBusy] = useState(false)
  const act = async (method: string, params: Record<string, unknown>) => {
    const origin = router.getLocation()
    setBusy(true)
    try {
      const r = await c.request<{ run_id?: string }>(method, params)
      if (r?.run_id && router.getLocation() === origin) go('workflow_run', { r: r.run_id })
    } catch (e: any) {
      toast(e?.code === 'conflict' ? t('这次运行还没结束，先停止再续跑') : userMessage(e, t('没能完成，稍后再试')), { tone: 'bad' })
    } finally { setBusy(false) }
  }
  const active = st === 'queued' || st === 'running'
  const total = s.agents_total || 0, done = s.agents_done || 0
  // Core 会把非文本结果序列化后截短成摘要。保留普通文本，结构化结果在详情里取。
  const summary = typeof s.summary === 'string' && !/^\s*(?:\{|\[\s*["{])/.test(s.summary) ? s.summary : ''
  return (
    <div className="pcard sq wf-card">
      <div className="wf-card-head">
        <Icon name="list" size={20} />
        <span className="t-card-title grow ellipsis">{d.title || d.name}</span>
        <span className={'t-caption wf-st ' + st}>{statusText(st, st === 'queued')}</span>
      </div>
      {st === 'running' ? (
        <>
          <p className="t-caption">{s.phase ? t('{0} · {1}/{2} 个子任务', s.phase, done, total) : t('{0}/{1} 个子任务', done, total)}</p>
          <div className="wf-bar" role="progressbar" aria-valuemin={0} aria-valuemax={total || 1} aria-valuenow={done}><i style={{ width: total ? `${Math.round(100 * done / total)}%` : '0' }} /></div>
        </>
      ) : (
        st === 'succeeded' && summary
          ? <div className="t-body wf-card-body md" dangerouslySetInnerHTML={{ __html: md(summary) }} />
          : st === 'cancelled' && <p className="t-caption wf-card-body">{stopReason(s.stop_reason)}</p>
      )}
      <div className="wf-acts">
        <button className="btn" onClick={() => go('workflow_run', { r: d.run_id })}>{t('查看')}</button>
        {active ? <button className="btn danger" disabled={busy} onClick={() => act('workflows.stop', { run_id: d.run_id })}>{t('停止')}</button>
          : st === 'succeeded' ? <button className="btn" disabled={busy} onClick={() => act('workflows.resume', { run_id: d.run_id, fresh: true })}>{t('重跑')}</button>
            : <button className="btn" disabled={busy} onClick={() => act('workflows.resume', { run_id: d.run_id })}>{t('续跑')}</button>}
      </div>
    </div>
  )
}

/** 审批卡：要运行工作流「X」吗？名字、描述、阶段、预计 agent 数、参数；「运行」「取消」，已存工作流第二次起多「始终允许这个工作流」 */
import { grantOptions, optionOf } from '../lib/approvalOptions'

export function WorkflowApproval({ a, onDecide }: { a: Approval; onDecide: (decision: string, scope?: string) => Promise<void> }) {
  const c: any = a.card
  const [busy, setBusy] = useState<string | null>(null)
  const pending = a.status === 'pending'
  const decide = async (d: string, scope?: string) => {
    setBusy(d)
    try { await onDecide(d, scope) } catch (e: any) { if (e?.code !== 'not_pending') toast(t('没能提交，请再试一次'), { tone: 'bad' }) } finally { setBusy(null) }
  }
  const args = Object.entries(c.args || {})
  const status = a.status === 'approved' ? (a.decision === 'allow_always' ? t('已允许，以后这个工作流直接运行') : t('已允许运行'))
    : a.status === 'timed_out' ? t('确认超时') : t('已取消')
  return (
    <section className={'approval sq wf-approval' + (pending ? '' : ' decided')} aria-label={t('要运行工作流「{0}」吗？', c.title || c.name)}>
      <h3 className="t-card-title">{t('要运行工作流「{0}」吗？', c.title || c.name)}</h3>
      {c.description && <p className="t-caption">{c.description}</p>}
      <dl className="wf-kv">
        {c.phases?.length > 0 && <><dt className="t-caption">{t('阶段')}</dt><dd className="t-body">{c.phases.map((p: any) => p.title).join(' → ')}</dd></>}
        <dt className="t-caption">{t('预计')}</dt>
        <dd className="t-body">{c.agents_estimate == null ? t('不确定（上限 {0}）', c.max_agents) : t('{0} 个子任务（上限 {1}）', c.agents_estimate, c.max_agents)}</dd>
        {args.length > 0 && <><dt className="t-caption">{t('参数')}</dt><dd className="t-body">{args.map(([k, v]) => `${k} = ${Array.isArray(v) ? v.join(', ') : typeof v === 'string' ? v : JSON.stringify(v)}`).join(t('；'))}</dd></>}
      </dl>
      {pending ? (
        <>
          <p className="t-caption">{t('会在后台派多个子任务，用量比一次回复多。')}</p>
          <div className="wf-stack">
            {optionOf(a, 'allow_once') && <button className="btn primary" disabled={!!busy} onClick={() => decide('allow_once')}>{optionOf(a, 'allow_once')!.label}</button>}
            {grantOptions(a).map((g) => <button key={g.id} className="btn" disabled={!!busy} onClick={() => decide('allow_always', g.scope)}>{g.label}</button>)}
            {optionOf(a, 'deny') && <button className="btn" disabled={!!busy} onClick={() => decide('deny')}>{optionOf(a, 'deny')!.label}</button>}
          </div>
        </>
      ) : <p className="t-caption wf-decided"><Icon name={a.status === 'approved' ? 'check' : 'close'} size={16} />{status}</p>}
    </section>
  )
}
