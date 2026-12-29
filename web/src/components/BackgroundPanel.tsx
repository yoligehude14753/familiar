// 「后台在做什么」（CONTRACT background.status / background.pause / background.budget / runs.status）：目标页 ⋯ 和「mili 自己在做的事」组头打开的弹层。
// 自上而下：总暂停开关（只停 mili 自己推进的活，定时任务和提醒照常）→ 用云端按量计费 key 时的每日上限（可改、可关）→ 正在做（runs.status：所有在跑 / 排队的事 + 模型排队，开着时每 3 秒刷新）→ 持续推进（你的目标 / mili 自己的）→ 内置后台作业（只读）。
// background.updated / goal.updated / tasks.updated 到了就重拉。
import { useState } from 'react'
import { createPortal } from 'react-dom'
import { go, useCore, useQuery } from '../lib/core'
import { when } from '../lib/format'
import { schedule } from '../lib/clock'
import { capOptions, haltedName, jobName, jobRunText, loopLine, loopOn, loopTone, failedText, gateLine, jobRowName, jobRowNote, jobStopParams, modelLine, sourceLine, tokens, handoffItemLine, handoffProjectRows, type BgStatus, type Handoff, type JobRow, type JobsUi, type RunsStatus } from '../lib/goalLoop'
import { t as tr } from '../lib/i18n'
import { capLabel, heldLine, todayLine } from '../lib/bgPaid'
import { Dialog, Loading, toast, transition } from './ui'
import { Switch } from './ui'
import { loopError } from './GoalLoop'
import { envKind, envLimit, envMeta, residueDone, residueLine } from '../lib/runtimeEnv'
import { usePoll } from '../lib/poll'
import { QuotaPanel, type CapabilitySnapshotView } from './QuotaPanel'

/** 运行中心的行（runs.status.jobs_ui，始终带，端上只读它）：行里的话、能做的操作都是 Core 写好的；生成卡片汇总一行、点开才是逐条。 */
function JobsRows({ ui, busy, onAct }: { ui: JobsUi; busy: string | null; onAct: (r: JobRow, id: string) => void }) {
  const [open, setOpen] = useState(false)
  const [menu, setMenu] = useState<string | null>(null)
  const item = (r: JobRow) => {
    // 状态文字由 Core 写（state_label），端上不再翻译；只有在跑的画转圈。旧 Core 没这个字段时不画标签，说明看 why
    const active = r.state === 'running' || r.state === 'starting'
    const note = jobRowNote(r)
    return <li key={r.job_id} className={`bg-row ${r.parent ? 'bg-child' : ''}`}>
      {active ? <span className="spin xs" aria-hidden="true" /> : r.state_label ? <span className="chip">{r.state_label}</span> : null}
      <span className="t-body grow">{jobRowName(r)}</span>
      {note ? <span className="t-caption muted" title={note}>{note}</span> : null}
      {r.actions.length > 0 && <button className="btn sm" aria-expanded={menu === r.job_id} aria-label={tr('更多操作')} onClick={() => setMenu(menu === r.job_id ? null : r.job_id)}>⋯</button>}
      {menu === r.job_id && <span className="bg-actions">
        {r.actions.map((a) => <button key={a.id} className="btn sm" disabled={busy === r.job_id} onClick={() => { setMenu(null); onAct(r, a.id) }}>{a.label}</button>)}
      </span>}
    </li>
  }
  const g = ui.card_gen
  if (!ui.rows.length && !g) return <p className="t-body muted goals-note">{tr('现在没有在跑的')}</p>
  return <ul className="goals-rows">
    {ui.rows.map(item)}
    {g && <li className="bg-card-gen">
      <button className="bg-row bg-sum" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="t-body grow">{g.label}</span>
        <span className="t-caption muted">{g.text}</span>
        <span aria-hidden="true">{open ? '▾' : '▸'}</span>
      </button>
      {open && <ul className="goals-rows bg-sub-rows">{g.items.map(item)}</ul>}
    </li>}
  </ul>
}

/** 「接过来的事」：从别的 AI 工具理出来、还没开做的事，和各项目的现状；每件候选能说「不用接」。 */
function HandoffSection({ h, onDrop }: { h: Handoff; onDrop: (id: string) => void }) {
  const [open, setOpen] = useState<'cand' | 'proj' | null>(null)
  const label = { goal: tr('这个项目要做的'), progress: tr('做到'), blocker: tr('卡在'), next: tr('下一步') }
  return <>
    <p className="t-caption muted bg-sub">{tr('从别的 AI 工具里理出来的事还有 {0} 件候选，前面的做完再接着做', h.candidates.length)}</p>
    {h.candidates.length > 0 && <button className="btn sm" aria-expanded={open === 'cand'} onClick={() => setOpen(open === 'cand' ? null : 'cand')}>{open === 'cand' ? tr('收起') : tr('看看是哪些')}</button>}
    {open === 'cand' && <ul className="goals-rows">
      {h.candidates.map((x) => <li key={x.cand_id} className="bg-row">
        <span className="t-body grow">{x.name}<span className="t-caption muted"> · {x.tool}{x.last_at ? ` · ${when(x.last_at)}` : ''}</span>
          {x.items.map((i, n) => <span key={n} className="t-caption muted" style={{ display: 'block' }}>{handoffItemLine(i)}</span>)}
          {x.count > x.items.length && <span className="t-caption muted" style={{ display: 'block' }}>{tr('还有 {0} 件', x.count - x.items.length)}</span>}
        </span>
        <button className="btn sm" onClick={() => onDrop(x.cand_id)}>{tr('不用接')}</button>
      </li>)}
    </ul>}
    {h.projects.length > 0 && <button className="btn sm" aria-expanded={open === 'proj'} onClick={() => setOpen(open === 'proj' ? null : 'proj')}>{open === 'proj' ? tr('收起') : tr('各项目现在的情况（{0} 个）', h.projects.length)}</button>}
    {open === 'proj' && <ul className="goals-rows">
      {h.projects.map((p, n) => <li key={n} className="bg-row">
        <span className="t-body grow">{p.name}<span className="t-caption muted"> · {p.tools.join(tr('、'))}{p.last_at ? ` · ${when(p.last_at)}` : ''}</span>
          {handoffProjectRows(p, label).map(([k, v]) => <span key={k} className="t-caption muted" style={{ display: 'block' }}>{k}{tr('：')}{v}</span>)}
          {p.open.length > 0 && <span className="t-caption muted" style={{ display: 'block' }}>{tr('还没做完')}{tr('：')}{p.open.join(tr('；'))}</span>}
        </span>
      </li>)}
    </ul>}
  </>
}

export function BackgroundPanel({ onClose }: { onClose: () => void }) {
  const c = useCore()
  const q = useQuery<BgStatus>('background.status', {}, ['background.updated', 'goal.updated', 'tasks.updated'])
  const rq = useQuery<RunsStatus>('runs.status', {}, ['background.updated', 'tasks.updated'])
  const refetchRuns = rq.refetch
  usePoll(refetchRuns, 3000)
  const [busy, setBusy] = useState(false)
  const d = q.data
  const model = rq.data ? [gateLine(rq.data.gate), sourceLine(rq.data.gate), modelLine(rq.data.model)].filter(Boolean).join(' · ') : ''
  const snapshot = (rq.data as (RunsStatus & { capability_snapshot?: CapabilitySnapshotView }) | null | undefined)?.capability_snapshot
  const failed = rq.data?.failed ?? []
  const envs = rq.data?.envs
  const setPaused = async (paused: boolean) => {
    if (busy) return
    setBusy(true)
    q.setData((x) => x && { ...x, paused })
    try { await c.request('background.pause', { paused }); q.refetch() }
    catch (e) { toast(loopError(e), { tone: 'bad' }); q.refetch() } finally { setBusy(false) }
  }
  const setCap = async (n: number) => {
    if (busy || !d?.budget) return
    setBusy(true)
    try { await c.request('background.budget', { cloud_daily_tokens: n === d.budget.cloud_default ? null : n }); q.refetch() }
    catch (e) { toast(loopError(e), { tone: 'bad' }); q.refetch() } finally { setBusy(false) }
  }
  const [stopping, setStopping] = useState<string | null>(null)
  const stopRun = async (kind: string, key: string) => {
    setStopping(`${kind}:${key}`)
    try { await c.request('runs.stop', { kind, key }) } catch (e) { toast(loopError(e), { tone: 'bad' }) } finally { setStopping(null); void refetchRuns() }
  }
  const actJob = async (r: JobRow, id: string) => {
    setStopping(r.job_id)
    try {
      if (id === 'cancel') await c.request('runs.stop', jobStopParams(r))
      else await c.request('runs.reorder', { pin: id, job_id: r.job_id })
    } catch (e) { toast(loopError(e), { tone: 'bad' }) } finally { setStopping(null); void refetchRuns() }
  }
  const cleanResidue = async () => {
    setStopping('residue')
    try { const r = await c.request<{ removed?: string[] }>('runtime.clean_residue', {}); toast(residueDone(r.removed?.length ?? 0)) }
    catch (e) { toast(loopError(e), { tone: 'bad' }) } finally { setStopping(null); void refetchRuns() }
  }
  const open = (id: string) => { onClose(); transition(() => go('goals', { g: id })) }
  const loops = (d?.loops ?? []).filter((x) => loopOn(x.loop))
  const familiar = loops.filter((x) => x.system || !!x.origin) // 从别的 AI 工具接过来的也是 mili 自己在做
  const mine = loops.filter((x) => !familiar.includes(x))
  const loopRows = (list: typeof loops) => (
    <ul className="goals-rows">
      {list.map((x) => <li key={x.goal_id}><button className="goal-row" onClick={() => open(x.goal_id)}>
        <span className="goal-text">
          <span className="t-body goal-title">{x.title}</span>
          <span className={`t-caption lp-mark ${loopTone(x.loop!)}`}>{loopLine(x.loop)}</span>
        </span>
      </button></li>)}
    </ul>
  )
  // 挂到 body：.page 有 view-transition-name，自成层叠上下文，留在里面会被侧栏和顶部栏盖住（同灵感页演示预览）
  return createPortal(
    <Dialog title={tr('后台在做什么')} onClose={onClose} wide>
      {q.loading && !d ? <Loading /> : q.error && !d ? (
        <p className="t-body muted goals-note" role="alert">{tr('暂时加载不出来')} <button type="button" className="link-btn" onClick={q.refetch}>{tr('重试')}</button></p>
      ) : d && <div className="bg-panel">
        <div className="bg-pause">
          <span className="goal-text">
            <span className="t-card-title">{tr('暂停后台')}</span>
            <span className="t-body muted">{tr('暂停后 mili 自己发起的活立即停下，恢复后接着做；你建的定时任务、提醒和你自己的目标照常。')}</span>
          </span>
          <Switch on={d.paused} label={d.paused ? tr('恢复后台') : tr('暂停后台')} onChange={setPaused} />
        </div>
        {d.paused && <p className="t-body lp-warn">{tr('后台已暂停：mili 自己的持续推进和下面的内置作业都不会动，恢复后接着做。')}</p>}
        {d.paused && !!d.halted?.length && <div className="bg-sub">
          <p className="t-caption muted">{tr('暂停时停下的')}</p>
          <ul className="lp-list">{d.halted.map((h, i) => <li key={i} className="t-body">{haltedName(h)}</li>)}</ul>
        </div>}
        {d.scope && <div className="bg-sub">
          <p className="t-caption muted">{tr('暂停时会停')}</p>
          <ul className="lp-list">{d.scope.stopped.map((x) => <li key={x} className="t-caption">{x}</li>)}</ul>
          <p className="t-caption muted">{tr('照常进行')}</p>
          <ul className="lp-list">{d.scope.kept.map((x) => <li key={x} className="t-caption">{x}</li>)}</ul>
        </div>}
        {!d.paused && d.foreground && <p className="t-caption muted">{tr('你正在用 Familiar，我先不开始新的后台活，等你忙完再接着做。')}</p>}
        {d.budget?.billing === 'cloud' && d.budget.bg_paid && !d.budget.bg_paid.on && <p className="t-caption muted">{tr('后台不用你的付费 key：要用的话到 设置 › 模型 打开「后台也用付费 key」。')}</p>}
        {(d.budget?.bg_paid ? d.budget.bg_paid.on : d.budget?.billing === 'cloud') && <div className="bg-pause" style={{ flexWrap: 'wrap', alignItems: 'flex-start' }}>
          <span className="goal-text" style={{ flex: '1 1 220px' }}>
            <span className="t-card-title">{tr('云端 key 每天最多用')}</span>
            <span className="t-body muted">{tr('只算你自己按量付费的云端 key。后台一天用到这么多，我就等到第二天再接着做。')}</span>
            <span className="t-caption muted">{d.budget!.bg_paid ? todayLine(d.budget!.bg_paid) : tr('今天已用 {0}', tokens(d.budget!.tokens_today))}</span>
            {heldLine(d.budget!.bg_paid) && <span className="t-caption lp-warn">{heldLine(d.budget!.bg_paid)}</span>}
          </span>
          <select className="shr-select t-body" aria-label={tr('云端 key 每天最多用')} style={{ maxWidth: '100%', flex: '1 1 auto', minWidth: 0 }} value={d.budget!.cloud_daily_tokens} disabled={busy}
            onChange={(e) => setCap(Number(e.target.value))}>
            {capOptions(d.budget!.cloud_daily_tokens).map((n) => <option key={n} value={n}>
              {d.budget!.bg_paid ? capLabel(n, d.budget!.bg_paid) : `${n ? tokens(n) : tr('不限@@cap')}${n === d.budget!.cloud_default ? tr('（默认）') : ''}`}</option>)}
          </select>
        </div>}

        <section className="bg-sec" aria-labelledby="bg-run">
          <h3 id="bg-run" className="t-section">{tr('正在做')}</h3>
          {model && <p className="t-caption muted bg-sub">{model}</p>}
          {rq.data?.jobs_ui ? <JobsRows ui={rq.data.jobs_ui} busy={stopping} onAct={(r, id) => void actJob(r, id)} /> : <p className="t-body muted goals-note">{tr('现在没有在跑的')}</p>}
        </section>

        <QuotaPanel snapshot={snapshot} />

        {envs && <section className="bg-sec" aria-labelledby="bg-env">
          <h3 id="bg-env" className="t-section">{tr('占着的环境')}</h3>
          {envs.rows.length ? <ul className="goals-rows">
            {envs.rows.map((r) => <li key={`${r.kind}:${r.rt_id ?? r.ref}`} className="bg-row">
              <span className="chip">{envKind(r.kind)}</span>
              <span className="t-body grow">{r.title && r.title !== envKind(r.kind) ? r.title : ''}</span>
              <span className="t-caption muted">{envMeta(r)}</span>
              {envLimit(r.limits) && <span className="t-caption lp-warn">{envLimit(r.limits)}</span>}
              {r.stoppable && r.run && <button className="btn sm" disabled={stopping === `${r.run.kind}:${r.run.key}`} onClick={() => void stopRun(r.run!.kind, r.run!.key)}>{tr('停止')}</button>}
            </li>)}
          </ul> : <p className="t-body muted goals-note">{tr('现在没有占着的环境')}</p>}
          {envs.residue.count > 0 && <p className="t-caption muted bg-sub">{residueLine(envs.residue.count)} <button className="btn sm" disabled={stopping === 'residue'} onClick={() => void cleanResidue()}>{tr('清理残留')}</button></p>}
        </section>}

        {failed.length > 0 && <section className="bg-sec" aria-labelledby="bg-failed">
          <h3 id="bg-failed" className="t-section">{tr('没处理成')}</h3>
          <p className="t-caption muted bg-sub">{tr('这些没办成，也不会再占着名额；有需要可以再跟我说一声。')}</p>
          <ul className="goals-rows">
            {failed.map((f) => <li key={`${f.kind}:${f.key}`} className="bg-row">
              <span className="t-body grow">{failedText(f)}</span>
              <span className="t-caption muted">{when(f.at)}</span>
            </li>)}
          </ul>
        </section>}

        <section className="bg-sec" aria-labelledby="bg-loops">
          <h3 id="bg-loops" className="t-section">{tr('持续推进')}</h3>
          {!loops.length && <p className="t-body muted goals-note">{tr('还没有开着的持续推进')}</p>}
          {mine.length > 0 && <><p className="t-caption muted bg-sub">{tr('你的目标')}</p>{loopRows(mine)}</>}
          {familiar.length > 0 && <><p className="t-caption muted bg-sub">{tr('mili 自己在做的事')}</p>{loopRows(familiar)}</>}
          {d.handoff && (d.handoff.candidates.length > 0 || d.handoff.projects.length > 0)
            ? <HandoffSection h={d.handoff} onDrop={(id) => { void c.request('background.candidate_drop', { cand_id: id }).then(() => q.refetch(), (e) => toast(loopError(e), { tone: 'bad' })) }} />
            : (d.candidates ?? 0) > 0 && <p className="t-caption muted bg-sub">{tr('从别的 AI 工具里理出来的事还有 {0} 件候选，前面的做完再接着做', d.candidates)}</p>}
        </section>

        <section className="bg-sec" aria-labelledby="bg-jobs">
          <h3 id="bg-jobs" className="t-section">{tr('内置后台作业')}</h3>
          <p className="t-caption muted bg-sub">{tr('Familiar 自带的整理和更新，这里只能看。')}</p>
          {d.jobs.length ? <ul className="goals-rows">
            {d.jobs.map((j) => {
              const txt = j.last_run ? jobRunText(j.last_run.status, j.last_run.error, j.last_run.reason_code)[0] : ''
              return <li key={j.job_id} className={`bg-job ${j.enabled === false ? 'off' : ''}`}>
                <span className="bg-job-head">
                  <span className="t-body grow">{jobName(j)}</span>
                  {j.enabled === false ? <span className="chip">{tr('已关闭')}</span> : j.bg_paused ? <span className="chip">{tr('已暂停后台')}</span> : j.running ? <span className="chip accent"><span className="spin xs" aria-hidden="true" />{tr('正在运行')}</span> : null}
                </span>
                <span className="t-caption muted">{[
                  schedule(j.schedule_key),
                  j.last_run ? tr('上次 {0}：{1}', when(j.last_run.at), txt) : tr('还没跑过'),
                  j.enabled !== false && j.next_run_at ? tr('下次 {0}', when(j.next_run_at)) : '',
                ].filter(Boolean).join(' · ')}</span>
              </li>
            })}
          </ul> : <p className="t-body muted goals-note">{tr('没有内置后台作业')}</p>}
        </section>
      </div>}
    </Dialog>,
    document.body,
  )
}
