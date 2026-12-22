// 工作流页（Figma「9 工作流」P2–P9，collab.md §4.5）：#/workflows 已存的工作流 + 运行记录；#/workflow_run?r=<run_id> 运行详情（按阶段的步骤、停止 / 续跑）；
// #/workflow_run?r=<run_id>&s=<session_id> 子 agent 会话（只读，chat.history）。数据：workflows.*，收到 workflows.updated 重拉。模块关着整页不出现（App.tsx）。
import { useState } from 'react'
import { router } from '../lib/router'
import { copyNow } from '../lib/clipboard'
import { isDevMode } from '../lib/devMode'
import './workflows.css'
import { go, useCore, useQuery, useRoute } from '../lib/core'
import { t } from '../lib/i18n'
import { md, when } from '../lib/format'
import { userMessage } from '../lib/errors'
import { Icon } from '../components/Icon'
import { ApprovalCard } from '../components/ApprovalCard'
import { Dialog, ErrorState, Menu, Skeleton, toast, transition } from '../components/ui'
import { dur, parseArg, statusText, stopReason, type WfDetail, type WfRun, type WfSaved, type WfStep } from '../lib/workflows'

const EV = ['workflows.updated', 'approval.requested', 'approval.decided']

function Head({ title, sub, onBack, children }: { title: string; sub?: string; onBack: () => void; children?: React.ReactNode }) {
  return (
    <div className="cn-head wf-head">
      <button className="set-back" onClick={onBack} aria-label={t('返回')} title={t('返回')}><Icon name="back" /></button>
      <div className="cn-title">
        <h1 className="t-card-title">{title}</h1>
        {sub && <p className="t-caption">{sub}</p>}
      </div>
      {children ?? <span aria-hidden />}
    </div>
  )
}
const Dot = ({ s, cached }: { s: string; cached?: boolean }) => <i className={'wf-dot ' + (cached ? 'cached' : s)} aria-hidden />

export function Workflows() {
  const route = useRoute()
  if (route.page === 'workflow_run' && route.q.get('r')) {
    const s = route.q.get('s')
    const runId = route.q.get('r')!
    return s ? <StepSession key={`${runId}:${s}`} runId={runId} sid={s} /> : <RunDetail key={runId} runId={runId} />
  }
  return <WorkflowList />
}

function WorkflowList() {
  const c = useCore()
  const saved = useQuery<{ workflows: WfSaved[] }>('workflows.list_saved', {}, EV)
  const runs = useQuery<{ runs: WfRun[] }>('workflows.runs', { limit: 50 }, EV)
  const [ask, setAsk] = useState<WfSaved | null>(null)
  const [starting, setStarting] = useState<string | null>(null)
  const start = async (w: WfSaved, args?: Record<string, unknown>) => {
    if (starting !== null) return
    const origin = router.getLocation()
    setStarting(w.name)
    try {
      const r = await c.request<{ run_id: string; status: string }>('workflows.start', { name: w.name, ...(args ? { args } : {}) })
      setAsk(null)
      if (router.getLocation() === origin) transition(() => go('workflow_run', { r: r.run_id }))
    } catch (e) { toast(userMessage(e, t('没能开始，稍后再试')), { tone: 'bad' }) }
    finally { setStarting(null) }
  }
  const remove = async (w: WfSaved) => {
    try { await c.request('workflows.delete_saved', { name: w.name }); saved.refetch() } catch (e) { toast(userMessage(e), { tone: 'bad' }) }
  }
  const failed = (saved.error && !saved.data) || (runs.error && !runs.data)
  return (
    <div className="page-inner">
      <div className="content-col wf-page">
        <Head title={t('工作流')} onBack={() => router.back({ page: 'chat' })} />
        {failed ? <ErrorState page onRetry={() => { saved.refetch(); runs.refetch() }} />
          : !saved.data || !runs.data ? <Skeleton n={3} lines={1} />
          : <>
            <h2 className="t-section">{t('已存的工作流')}</h2>
            {saved.data.workflows.length === 0 ? <div className="wf-empty t-body muted">{t('还没有存过工作流')}</div>
              : <div className="wf-list">{saved.data.workflows.map((w) => (
                <div key={w.name} className="wf-row sq">
                  <div className="grow">
                    <div className="t-card-title">{w.title || w.name}</div>
                    {w.description && w.description !== w.title && <div className="wf-description">{w.description}</div>}
                    {w.error ? <div className="t-caption bad">{t('不可用')}</div> : w.last_run && <div className="t-caption">{t('上次 {0} · {1}', when(w.last_run.at), statusText(w.last_run.status, true))}</div>}
                  </div>
                  <button className="btn sm" disabled={!!w.error || starting !== null} aria-busy={starting === w.name} onClick={() => (w.args.length ? setAsk(w) : start(w))}>{w.args.length ? t('运行…') : t('运行')}</button>
                  <Menu label={t('「{0}」的更多操作', w.title || w.name)} items={[{ label: t('删除'), danger: true, onSelect: () => remove(w) }]} />
                </div>
              ))}</div>}
            <h2 className="t-section">{t('运行记录')}</h2>
            {runs.data.runs.length === 0 ? <p className="t-body muted">{t('还没有运行过')}</p>
              : <div className="wf-list">{runs.data.runs.map((r) => (
                <button key={r.run_id} className="wf-row sq wf-run" onClick={() => transition(() => go('workflow_run', { r: r.run_id }))}>
                  <Dot s={r.status} />
                  <span className="grow">
                    <span className="t-body">{r.title}</span>
                    <span className={'t-caption' + (r.status === 'failed' ? ' bad' : '')}>{[statusText(r.status, !!r.approval_id && !r.started_at), when(r.created_at), r.ended_at && r.duration_ms != null ? t('用时 {0}', dur(r.duration_ms)) : ''].filter(Boolean).join(' · ')}</span>
                  </span>
                  <Icon name="chev" />
                </button>
              ))}</div>}
          </>}
      </div>
      {ask && <ArgsDialog w={ask} busy={starting !== null} onClose={() => setAsk(null)} onNext={(a) => start(ask, a)} />}
    </div>
  )
}

/** 参数框（P5）：脚本里 args["k"] 必填、args.get("k", 默认) 选填并预填默认值 */
function ArgsDialog({ w, busy, onClose, onNext }: { w: WfSaved; busy: boolean; onClose: () => void; onNext: (args: Record<string, unknown>) => void }) {
  const [vals, setVals] = useState<Record<string, string>>(() => Object.fromEntries(w.args.map((a) => [a.name, a.default == null ? '' : typeof a.default === 'string' ? a.default : JSON.stringify(a.default)])))
  const [miss, setMiss] = useState<string[]>([])
  const next = () => {
    const m = w.args.filter((a) => a.required && !vals[a.name]?.trim()).map((a) => a.name)
    setMiss(m)
    if (m.length) return
    onNext(Object.fromEntries(w.args.filter((a) => vals[a.name]?.trim()).map((a) => [a.name, parseArg(vals[a.name])])))
  }
  return (
    <Dialog title={t('运行「{0}」', w.title || w.name)} onClose={onClose}>
      {w.args.map((a) => (
        <label key={a.name} className="wf-field">
          <span className="t-caption">{a.required ? t('{0}（必填）', a.name) : a.name}</span>
          <input className={'t-body' + (miss.includes(a.name) ? ' bad' : '')} value={vals[a.name] ?? ''} disabled={busy} onChange={(e) => {
            setVals({ ...vals, [a.name]: e.target.value })
            if (e.target.value.trim()) setMiss(m => m.filter(name => name !== a.name))
          }} aria-invalid={miss.includes(a.name)} />
          {miss.includes(a.name) && <span className="t-caption bad">{t('缺少参数：{0}', a.name)}</span>}
        </label>
      ))}
      {w.args.some(a => Array.isArray(a.default)) && <p className="t-caption">{t('列表写成 ["A", "B"]；其他按原样当文字。')}</p>}
      <div className="wf-stack">
        <button className="btn primary" disabled={busy} aria-busy={busy} onClick={next}>{t('下一步')}</button>
        <button className="btn" onClick={onClose}>{t('取消')}</button>
      </div>
    </Dialog>
  )
}

/** 用户定义的表格、列表和文字保留层次，内部追踪字段不作为正文显示。 */
function ResultFields({ value }: { value: unknown }) {
  if (value == null) return null
  if (typeof value === 'string') return <div className="md" dangerouslySetInnerHTML={{ __html: md(value) }} />
  if (Array.isArray(value)) return <ul>{value.map((item, i) => <li key={i}><ResultFields value={item} /></li>)}</ul>
  if (typeof value !== 'object') return <>{String(value)}</>
  return <dl>{Object.entries(value).map(([key, field]) => {
    if (field == null || /^(?:(?:job|step|run|workflow_run|session|request|message|subagent|artifact)_id|system_prompt|tool_calls|trace_id)$/.test(key)) return null
    return <div key={key}><dt className="t-caption">{key}</dt><dd><ResultFields value={field} /></dd></div>
  })}</dl>
}

function WorkflowResult({ value }: { value: unknown }) {
  if (value == null || value === '') return null
  if (typeof value === 'string') return <div className="wf-result t-body md" dangerouslySetInnerHTML={{ __html: md(value) }} />
  return <section className="wf-result">
    <div className="row">
      <span className="t-card-title grow">{t('结果')}</span>
      <button className="btn sm" onClick={() => void copyNow(JSON.stringify(value, null, 2)).then(
        () => toast(t('已复制'), { tone: 'ok' }), () => toast(t('没能复制'), { tone: 'bad' }),
      )}><Icon name="copy" size={16} />{t('复制')}</button>
    </div>
    <div className="wf-result-fields t-body"><ResultFields value={value} /></div>
  </section>
}

function RunDetail({ runId }: { runId: string }) {
  const c = useCore()
  const q = useQuery<WfDetail>('workflows.run_detail', { run_id: runId }, EV)
  const [busy, setBusy] = useState(false)
  const act = async (method: string, extra: Record<string, unknown> = {}) => {
    const origin = router.getLocation()
    setBusy(true)
    try {
      const r = await c.request<{ run_id?: string }>(method, { run_id: runId, ...extra })
      if (router.getLocation() !== origin) return
      if (r?.run_id && r.run_id !== runId) transition(() => go('workflow_run', { r: r.run_id! }))
      else q.refetch()
    } catch (e: any) {
      toast(e?.code === 'conflict' ? t('这次运行还没结束，先停止再续跑') : method === 'workflows.stop' ? t('没能停止，稍后再试') : userMessage(e), { tone: 'bad' })
    } finally { setBusy(false) }
  }
  if (q.error && !q.data) return <div className="page-inner"><div className="content-col wf-page"><Head title={t('工作流')} onBack={() => router.back({ page: 'workflows' })} /><ErrorState page onRetry={q.refetch} /></div></div>
  if (!q.data) return <div className="page-inner"><div className="content-col wf-page"><Head title={t('工作流')} onBack={() => router.back({ page: 'workflows' })} /><Skeleton n={4} lines={0} /></div></div>
  const { run, phases, log } = q.data
  const active = run.status === 'queued' || run.status === 'running'
  const waiting = run.status === 'queued' && !run.started_at
  const sub = [statusText(run.status, waiting), t('{0}/{1} 个子任务', run.agents_done, run.agents_total), !active && run.duration_ms != null ? t('用时 {0}', dur(run.duration_ms)) : '',
    run.status === 'cancelled' ? stopReason(run.stop_reason) : ''].filter(Boolean).join(' · ')
  return (
    <div className="page-inner">
      <div className="content-col wf-page">
        <Head title={run.title} sub={sub} onBack={() => router.back({ page: 'workflows' })}>
          {active ? <button className="btn danger sm" disabled={busy} onClick={() => act('workflows.stop')}>{t('停止')}</button>
            : run.status !== 'succeeded' ? <button className="btn primary sm" disabled={busy} onClick={() => act('workflows.resume')}>{t('续跑')}</button>
              : <button className="btn sm" disabled={busy} onClick={() => act('workflows.resume', { fresh: true })}>{t('重跑')}</button>}
        </Head>
        {active && <div className="wf-bar"><i style={{ width: run.agents_total ? `${Math.round(100 * run.agents_done / run.agents_total)}%` : '0' }} /></div>}
        {/* 在等的卡（运行前确认、步骤要批准的动作）：和发起对话里的是同一张，这里也能直接批 */}
        {(q.data.approvals || []).map((a) => (
          <ApprovalCard key={a.approval_id} a={a} onDecide={async (d, body, scope, keep) => {
            await c.request('approval.decide', { approval_id: a.approval_id, decision: d, ...(body != null ? { body } : {}), ...(scope ? { scope } : {}), ...(keep ? { keep } : {}) })
            q.refetch()
          }} />
        ))}
        {run.status === 'succeeded' && <WorkflowResult value={run.result} />}
        {phases.map((g) => (
          <section key={g.title || '_'} className="wf-phase">
            {g.title && <h2 className="t-section">{g.title}</h2>}
            {g.steps.length === 0 ? <p className="t-caption">{active ? t('等待中@@wf') : t('没有开始')}</p>
              : g.steps.map((s) => <StepRow key={s.step_id} s={s} runId={runId} />)}
          </section>
        ))}
        {isDevMode() && (run.error || log.trim()) && <details className="wf-log"><summary className="t-section">{t('日志')}</summary><pre className="t-caption">{[run.error, log].filter(Boolean).join('\n')}</pre></details>}
      </div>
    </div>
  )
}

function StepRow({ s, runId }: { s: WfStep; runId: string }) {
  const right = s.cached ? t('沿用上次') : s.status === 'running' ? t('运行中 · {0}', dur(s.duration_ms)) : s.status === 'queued' ? t('等待中@@wf')
    : s.status === 'cancelled' ? t('已停止') : dur(s.duration_ms)
  const open = s.session_id ? () => transition(() => go('workflow_run', { r: runId, s: s.session_id! })) : undefined
  return (
    <button className={'wf-step sq' + (s.status === 'failed' ? ' bad' : '')} onClick={open} disabled={!open}>
      <Dot s={s.status} cached={s.cached} />
      <span className="grow">
        <span className="t-body">{s.label || t('未命名')}</span>
        {s.status === 'failed' && <span className="t-caption bad">{t('运行失败')}</span>}
      </span>
      <span className="t-caption">{right}</span>
      {open && <Icon name="chev" size={16} />}
    </button>
  )
}

/** 子 agent 会话（P9）：派给它的任务和它交回的结果，只能看 */
function StepSession({ runId, sid }: { runId: string; sid: string }) {
  const q = useQuery<{ messages: { message_id: string; role: string; text: string }[] }>('chat.history', { session_id: sid, limit: 100 }, ['workflows.updated'])
  const d = useQuery<WfDetail>('workflows.run_detail', { run_id: runId }, [])
  const step = d.data?.steps.find((s) => s.session_id === sid)
  return (
    <div className="page-inner">
      <div className="content-col wf-page">
        <Head title={step?.label || t('子任务')} sub={d.data ? [d.data.run.title, step?.phase].filter(Boolean).join(' · ') : undefined} onBack={() => router.back({ page: 'workflow_run', q: { r: runId } })} />
        {q.error && !q.data ? <ErrorState page onRetry={q.refetch} /> : !q.data ? <Skeleton n={2} lines={2} />
          : <div className="wf-chat">{q.data.messages.map((m) => (
            <div key={m.message_id} className={'bubble ' + (m.role === 'user' ? 'user' : 'assistant')}>
              <div className="md t-body" dangerouslySetInnerHTML={{ __html: md(m.role === 'user' ? m.text.replace(/^\[子任务\]\n/, '') : m.text) }} />
            </div>
          ))}</div>}
      </div>
    </div>
  )
}
