// 定时任务追踪（specs/tasks-tracking.md）：目标页「追踪」里的任务行与留意清单行、任务详情（运行记录 / 立即运行 / 停止 / 编辑 / 删除 / 启用开关）、
// 主聊天里任务结果消息上方的小标签与「查看运行记录」。
// 停止这次运行走 runs.stop{kind:"scheduled", key:run_id}：回 executing=true 表示取消已提交、执行体还在退出，那一行先写「正在停止」，
// 收到这次运行的 tasks.updated run_finished（或下次拉取已经是终态）才变终态（lib/jobs 的 isStopping）。
// 用法：const ui = useTaskUi(tasksQuery); 行用 <TaskRow t onOpen onToggle />，弹窗放 {ui.dialogs}；聊天里 <TaskLabel m />（旧 Core 不给 label 时的兜底；有 label 的画 components/MsgLabel）。深链 #/goals?job=<id>&run=<run_id>
import { useEffect, useRef, useState } from 'react'
import { go, replaceRoute, useConn, useCore, useEvents, useRoute } from '../lib/core'
import { CoreError, type CoreClient } from '../lib/client'
import { MAIN } from '../lib/chat'
import { router } from '../lib/router'
import { displayTitle } from '../lib/labelText'
import { schedule, when } from '../lib/format'
import { toDate } from '../lib/clock'
import type { Message, Task, TaskRun } from '../lib/types'
import { Icon } from '../components/Icon'
import { Dialog, Switch, toast } from '../components/ui'
import { t as tr } from '../lib/i18n'
import { grantLabel } from './Permissions'
import { deleteTask, restoreTask } from '../lib/taskDelete'
import { DeleteDoing } from '../components/SessionActions'
import { isRunFinal, isStopping, markStopping, stopStillRunning, unmarkStopping, type StopMarks } from '../lib/jobs'
import { jobRunText, runTriggerText } from '../lib/goalLoop'

export const taskName = (t: Pick<Task, 'name' | 'is_heartbeat'>) => t.is_heartbeat ? tr('留意清单') : (displayTitle(t.name) || tr('未命名任务'))

/** 旧版工作区的清单可能同时含有默认提示和用户自己加的事项。 */
export function watchText(item: string): string {
  const zh = /[\u4e00-\u9fff]/.test(item)
  if (/^(?:USER\.md、MEMORY\.md 和最近几天的日记|Dates and plans in the next two days mentioned in USER\.md)/.test(item)) {
    item = item.replace('看他是不是', '看你是不是').replace('does he still', 'do you still')
  }
  return item
    .replace(/\x60?\bUSER\.md\x60?\s*里写着他在意的事，有没有直接影响他的大变化(?:（只看对他有影响的，不是每天的新闻）)?/gi, '留意你最近在意的事，只有发生直接影响你的重大变化时才提醒你')
    .replace(/(?:For things USER\.md says they care about|Things USER\.md says he cares about): [^(]+\(only what affects (?:them|him), not (?:the )?daily news\)/g, 'Watch the things you care about and only flag major changes that affect you directly')
    .replace(/^For their active goals:/, 'For your active goals:')
    .replace(/\x60?\bUSER\.md\b\x60?/gi, zh ? '你的资料' : 'your profile')
    .replace(/\x60?\bHEARTBEAT\.md\b\x60?/gi, zh ? '留意清单' : 'your watch list')
    .replace(/\x60?\bMEMORY\.md\b\x60?/gi, zh ? '记忆' : 'your memories')
}

/** 已结束的记录显示实际结束时间，执行中显示开始时间，尚未执行才用计划时间。 */
export function runTime(run: Pick<TaskRun, 'started_at' | 'finished_at' | 'scheduled_for'>): string {
  const at = run.finished_at ?? run.started_at
  const date = toDate(at)
  if (!date) return when(run.scheduled_for)
  return when(at) + ':' + String(date.getSeconds()).padStart(2, '0')
}

/** 行副标题（B3/B4）：运行中 / 已结束 / 已暂停（自动暂停分“还会试运行”和“已停止试运行”）/ 留意清单 / 一次性 / {频率} · 下次 {时间} */
export function taskSubtitle(t: Task) {
  if (t.state === 'running') return tr('正在运行…')
  if (t.finished_reason === 'condition_met') return tr('已完成（条件达成）')
  if (t.finished_reason === 'deadline') return tr('已结束（到截止时间）')
  if (t.finished_reason === 'goal_done') return tr('已结束（目标结束了）')
  if (t.state === 'done') return tr('已运行完成，不会再运行')
  if (t.state === 'paused' || t.enabled === false) {
    if (t.paused_reason !== 'failures') return tr('已暂停')
    // 自动暂停（G2）：next_run_at = 下次试运行时间；为空 = 不再试运行，要用户自己打开开关
    return t.next_run_at ? tr('这件事我连着几次没做成，先停了，{0} 再试', when(t.next_run_at)) : tr('这件事我连着几次没做成，先停了，打开开关就接着做')
  }
  if (t.is_heartbeat) {
    const frequency = schedule(t.schedule_key).replace(/(\d)(秒钟?|分钟|小时|天)$/, '$1 $2')
    return t.checklist_count === 1 ? tr('{0} 项 · {1}@@task1', 1, frequency) : tr('{0} 项 · {1}@@task', t.checklist_count ?? 0, frequency)
  }
  if (t.schedule_key.startsWith('runonce@')) return schedule(t.schedule_key)
  return t.next_run_at ? tr('{0} · 下次 {1}', schedule(t.schedule_key), when(t.next_run_at)) : schedule(t.schedule_key)
}

/** 结束条件一行（C4）：「到 {条件} 结束」/「{时间} 前结束」，已结束或没有条件时为空 */
export function taskEndLine(t: Task) {
  if (t.finished_reason || t.state === 'done' || (!t.done_when && !t.until_at)) return ''
  if (t.done_when && t.until_at) return tr('{0}时结束，最晚 {1}', t.done_when, when(t.until_at))
  return t.done_when ? tr('{0}时结束', t.done_when) : tr('{0} 前结束', when(t.until_at!))
}

// 旧 Core 把原因直接写进 status。统一成现行终态，避免已结束的记录仍提供「停止」。
function normalizeRun(r: TaskRun): TaskRun {
  // stale-status-ok: 只读归一化旧 Core 写进 status 的原因词，归一成现行终态 failed + reason_code
  if (r.status === 'timeout') return { ...r, status: 'failed', reason_code: 'timeout' }
  // stale-status-ok: 同上，succeeded + reason_code 才是现行终态写法
  if (r.status === 'nothing_to_do') return { ...r, status: 'succeeded', reason_code: 'nothing_to_do' }
  return r
}
// 运行状态 / 触发方式统一走 lib/goalLoop（C6/C7）：这里不再各存一份标签表。

/** 按错误码给固定文案（F2），不显示 Core 原文 */
const errText = (e: unknown) => {
  const code = e instanceof CoreError ? e.code : ''
  return code === 'not_found' ? tr('这个定时任务已经删除了') : code === 'busy' ? tr('已经在运行了') : code === 'bad_request' ? tr('这个任务不能删除') : tr('操作没成功，再试一次')
}

const switchLabel = (t: Task) => (t.enabled !== false ? tr('暂停 {0}', taskName(t)) : tr('恢复 {0}', taskName(t)))

// ---------- 追踪里的一行（B1） ----------
export function TaskRow({ t, hl, subs, onOpen, onToggle }: { t: Task; hl: boolean; subs: boolean; onOpen: () => void; onToggle: (v: boolean) => void }) {
  const off = t.enabled === false
  const subtitle = subs ? taskSubtitle(t) : ''
  return (
    <div className={`goal-row task-row ${hl ? 'hl' : ''} ${off ? 'off' : ''}`}>
      <button className="goal-main" onClick={onOpen}>
        <span className="goal-lead goal-task-ic" aria-hidden="true"><Icon name={t.is_heartbeat ? 'eye' : 'clock'} /></span>
        <span className="goal-text">
          <span className="t-card-title goal-title task-title">{taskName(t)}</span>
          {subs && <span className="t-caption goal-sub task-sub">
            {t.is_heartbeat ? subtitle : subtitle.split(' · ').map((part, index) => <span key={index}>{part}</span>)}
          </span>}
        </span>
      </button>
      {t.state !== 'done' && <Switch on={!off} label={switchLabel(t)} onChange={onToggle} />}
    </div>
  )
}

// ---------- 立即运行结束的提示（C2）：挂在 Core 客户端上，不跟页面走，切到聊天或别的 tab 也会提示 ----------
const watching = new Map<string, string>() // 自己点了「立即运行」的 run_id → job_id
const hooked = new WeakSet<object>()
function runDone(status: string, messageId?: string | null) {
  if (status === 'failed') toast(tr('运行失败'), { tone: 'bad' })
  else if (status === 'succeeded') toast(tr('已运行完成'), messageId ? { tone: 'ok', action: { label: tr('查看消息'), run: () => go('chat', { m: messageId }) } } : { tone: 'ok' })
}
/** 查一次这次运行现在的状态：到了终态才提示并停止监听，queued / running 继续等结束事件 */
function settleRun(c: CoreClient, rid: string, jid: string) {
  c.request<{ runs: TaskRun[] }>('tasks.runs', { job_id: jid, limit: 20 }).then((d) => {
    const x = d.runs.find((y) => y.run_id === rid)
    if (!x) { watching.delete(rid); return }
    const { status } = normalizeRun(x)
    if (isRunFinal(status) && watching.delete(rid)) runDone(status, x.message_id)
  }).catch((err) => { if (err instanceof CoreError && err.code === 'not_found') watching.delete(rid) })
}
function watchRun(c: CoreClient, rid: string, jid: string) {
  watching.set(rid, jid)
  if (hooked.has(c)) return
  hooked.add(c)
  c.on((e) => {
    const p: any = e.payload || {}
    if (e.event === 'tasks.updated' && p.change === 'run_finished' && watching.has(p.run_id)) {
      // 旧 Core 的结束事件可能不带 status：不猜成功，按 tasks.runs 查一次
      const { status } = normalizeRun(p)
      if (isRunFinal(status)) { watching.delete(p.run_id); runDone(status, p.message_id) } else settleRun(c, p.run_id, watching.get(p.run_id)!)
    }
    // 断线期间错过的结束事件：重连后按 tasks.runs 补一次
    if (e.event === '_connected') for (const [r, j] of [...watching]) settleRun(c, r, j)
  })
}

// ---------- 状态与操作 ----------
type TaskGrant = { grant_id: string; tool: string; effect: 'allow' | 'deny'; scope_kind: string; scope_value: string | null; lifetime: 'durable' }
type TasksQuery = { data: { tasks: Task[] } | null; refetch: () => void; setData: (f: (d: { tasks: Task[] } | null) => { tasks: Task[] } | null) => void }

/** 目标页用：开关（乐观更新、失败回滚）、立即运行（以 Core 推送为准）、详情弹窗与删除确认、?job= 深链 */
export function useTaskUi(q: TasksQuery) {
  const c = useCore()
  const { q: route } = useRoute()
  const job = route.get('job'), runHl = route.get('run')
  const [open, setOpen] = useState<string | null>(null)
  const [confirmDel, setConfirmDel] = useState<Task | null>(null)
  const deletions = useRef<{ pending: number; before: Task[] }>({ pending: 0, before: [] })
  const tasks = q.data?.tasks ?? []
  useEffect(() => { if (job) setOpen(job) }, [job])
  useEffect(() => { if (job) document.getElementById('task-' + job)?.scrollIntoView({ block: 'center' }) }, [job, tasks.length])

  const patch = (jid: string, p: Partial<Task>) => q.setData((d) => d && { tasks: d.tasks.map((x) => (x.job_id === jid ? { ...x, ...p } : x)) })
  const toggle = async (t: Task, on: boolean) => {
    const before = { enabled: t.enabled, state: t.state }
    patch(t.job_id, { enabled: on, state: t.state === 'running' ? 'running' : on ? 'active' : 'paused' })
    try {
      const r = await c.request<{ task: Task }>('tasks.update', { job_id: t.job_id, enabled: on })
      patch(t.job_id, r.task)
    } catch (e) {
      patch(t.job_id, before)
      toast(e instanceof CoreError && e.code === 'not_found' ? errText(e) : tr('没改成，再试一次'), { tone: 'bad' })
      if (e instanceof CoreError && e.code === 'not_found') q.refetch()
    }
  }
  const runNow = async (t: Task) => {
    patch(t.job_id, { state: 'running' })
    try {
      const r = await c.request<{ run_id: string }>('tasks.run', { job_id: t.job_id })
      watchRun(c, r.run_id, t.job_id)
    } catch (e) {
      q.refetch()
      toast(errText(e), { tone: e instanceof CoreError && e.code === 'busy' ? undefined : 'bad' })
    }
  }
  const close = () => {
    setOpen(null)
    // 切页也会关闭详情。只有仍在原任务时，才从地址移除它的参数。
    const current = router.getLocation()
    if (job && current.page === 'goals' && current.q?.job === job) {
      const rest = new URLSearchParams(route)
      rest.delete('job'); rest.delete('run')
      replaceRoute('goals', Object.fromEntries(rest))
    }
  }
  const edit = (t: Task) => {
    close()
    sessionStorage.setItem('pam.draft.' + MAIN, t.is_heartbeat ? tr('修改我的留意清单：') : tr('修改我的定时任务「{0}」：', taskName(t)))
    go('chat'); setTimeout(() => window.dispatchEvent(new Event('pam:focus-composer')), 80)
  }
  const del = (t: Task) => {
    setConfirmDel(null)
    const batch = deletions.current
    if (!batch.pending) batch.before = tasks
    batch.pending++
    const before = batch.before
    const removed = tasks.find((x) => x.job_id === t.job_id)
    return deleteTask(c, t, {
      remove: () => q.setData((d) => d && { ...d, tasks: d.tasks.filter((x) => x.job_id !== t.job_id) }),
      restore: () => q.setData((d) => d && { ...d, tasks: restoreTask(d.tasks, removed, before) }),
      toast,
    }).finally(() => { if (!--batch.pending) batch.before = [] })
  }

  const cur = open ? tasks.find((x) => x.job_id === open) : undefined
  const dialogs = (
    <>
      {open && <TaskDialog key={open} jobId={open} fallback={cur} hlRun={open === job ? runHl : null} onClose={close}
        onToggle={toggle} onRun={runNow} onEdit={edit} onDelete={(t) => { close(); setConfirmDel(t) }} />}
      {confirmDel && (
        <Dialog title={tr('删除这个定时任务？')} onClose={() => setConfirmDel(null)}>
          <p className="t-body">{tr('删除后无法恢复，「{0}」不会再运行。已经发到聊天里的结果会保留。', taskName(confirmDel))}</p>
          <DeleteDoing method="tasks.delete_preview" params={{ job_id: confirmDel.job_id }} />
          <div className="row" style={{ justifyContent: 'flex-end' }}>
            <button className="btn" onClick={() => setConfirmDel(null)}>{tr('取消')}</button>
            <button className="btn danger" onClick={() => del(confirmDel)}>{tr('删除')}</button>
          </div>
        </Dialog>
      )}
    </>
  )
  return { open: (t: Task) => setOpen(t.job_id), toggle, highlight: job, dialogs }
}

// ---------- 任务详情（C1–C12）：标题 + 副标题 + 开关；立即运行 / 编辑 / 删除；留意的事项；运行记录 ----------
function TaskDialog({ jobId, fallback, hlRun, onClose, onToggle, onRun, onEdit, onDelete }: {
  jobId: string; fallback?: Task; hlRun: string | null; onClose: () => void
  onToggle: (t: Task, on: boolean) => Promise<void>; onRun: (t: Task) => Promise<void>; onEdit: (t: Task) => void; onDelete: (t: Task) => void
}) {
  const c = useCore()
  const [data, setData] = useState<{ task: Task; runs: TaskRun[]; grants?: TaskGrant[] } | null>(null)
  const [err, setErr] = useState(false)
  const [loading, setLoading] = useState(true)
  // 点了停止、执行体还在退出的那几次运行（runs.stop 的 executing）：这一行先写「正在停止」，收口后清掉
  const [stopping, setStopping] = useState<StopMarks>({})
  const gone = useRef(false)
  const load = () => {
    setLoading(true)
    return c.request<{ task: Task; runs: TaskRun[]; grants?: TaskGrant[] }>('tasks.runs', { job_id: jobId, limit: 100 })
      .then((d) => { setData({ ...d, runs: d.runs.map(normalizeRun) }); setErr(false) })
      .catch((e) => {
        if (e instanceof CoreError && e.code === 'not_found') { if (!gone.current) { gone.current = true; toast(tr('这个定时任务已经删除了')); onClose() } }
        else setErr(true)
      })
      .finally(() => setLoading(false))
  }
  const conn = useConn()
  const online = conn.state === 'connected' || conn.state === 'local'
  useEffect(() => { if (online) load() }, [jobId, online]) // 重连后重拉一次：断线期间错过的运行状态（F3）
  // run_finished 到了就重拉：拉回来的是终态（cancelled 等），「正在停止」按 isStopping 自动收掉；
  // 这里不先清标记——标记清得比数据早，那一行会闪一下「正在运行」
  useEvents(['tasks.updated'], (e) => { const p: any = e.payload || {}; if (!p.job_id || p.job_id === jobId) load() })
  useEffect(() => { if (hlRun && data) document.getElementById('run-' + hlRun)?.scrollIntoView({ block: 'center' }) }, [hlRun, !!data])

  /** 停止这一次运行（runs.stop{kind:"scheduled"}）：executing=true = 取消已提交、执行体还在退出 → 那一行写「正在停止」，
   *  等这次运行的 run_finished（或下次拉取已是终态）再收掉；executing=false = 已经退出，拉到终态之后再收标记（不然会闪一下「正在运行」） */
  const stopRun = async (r: TaskRun) => {
    setStopping((m) => markStopping(m, r.run_id))
    try {
      const res = await c.request<{ status?: string; run_id?: string; executing?: boolean; queued?: boolean }>('runs.stop', { kind: 'scheduled', key: r.run_id })
      if (stopStillRunning(res)) { void load(); return }
      await load()
      setStopping((m) => unmarkStopping(m, r.run_id))
    } catch (e) {
      setStopping((m) => unmarkStopping(m, r.run_id))
      if (e instanceof CoreError && e.code === 'not_found') { toast(tr('这次运行已经结束了')); load() }
      else toast(errText(e), { tone: 'bad' })
    }
  }
  const revoke = async (g: TaskGrant) => {
    setData((d) => d && { ...d, grants: (d.grants ?? []).filter((x) => x.grant_id !== g.grant_id) })
    try { await c.request('grants.revoke', { grant_id: g.grant_id }) }
    catch (e) { if (!(e instanceof CoreError && e.code === 'not_found')) { toast(tr('操作没成功，再试一次'), { tone: 'bad' }); load() } }
  }
  // 列表里的乐观状态（开关、刚点的立即运行）优先于这里上次拉到的
  const t: Task | undefined = data ? { ...data.task, ...(fallback ? { enabled: fallback.enabled, state: fallback.state } : {}) } : fallback
  if (!t) return <Dialog title={tr('定时任务')} onClose={onClose}>{err ? <LoadErr onRetry={load} /> : <RunSkeleton />}</Dialog>
  const running = t.state === 'running'
  const runs = data?.runs ?? []
  return (
    <Dialog title={taskName(t)} onClose={onClose}>
      <div className="task-detail">
        <div className="task-head">
          <p className="t-body muted grow task-head-sub">{taskSubtitle(t)}</p>
          {t.state !== 'done' && <Switch on={t.enabled !== false} label={switchLabel(t)} onChange={(v) => onToggle(t, v)} />}
        </div>
        {taskEndLine(t) && <p className="task-condition">{taskEndLine(t)}</p>}
        <div className="row task-actions">
          {t.state !== 'done' && <button className="btn sm" disabled={running} onClick={() => onRun(t)}>{running ? <><span className="spin xs" aria-hidden="true" />{tr('正在运行…')}</> : <><Icon name="play" size={14} />{tr('立即运行')}</>}</button>}
          <button className="btn sm" onClick={() => onEdit(t)}><Icon name="edit" size={14} />{tr('编辑')}</button>
          {!t.is_heartbeat && <button className="btn sm danger-text" onClick={() => onDelete(t)}><Icon name="trash" size={14} />{tr('删除')}</button>}
        </div>
        {t.is_heartbeat && (
          <section aria-labelledby="task-watch">
            <h3 id="task-watch" className="t-section">{tr('留意的事项')}</h3>
            <ul className="task-checklist">{(data?.task.checklist ?? []).map((x, i) => <li key={i} className="t-body">{watchText(x)}</li>)}</ul>
          </section>
        )}
        {!!data?.grants?.length && (
          <section aria-labelledby="task-grants">
            <h3 id="task-grants" className="t-section">{tr('这个任务记住的选择')}</h3>
            <ul className="task-checklist task-grants">
              {data.grants.map((g) => (
                <li key={g.grant_id} className="row">
                  <span className="t-body grow">{grantLabel({ ...g, scope_type: null })}</span>
                  <button type="button" className="link-btn t-caption" onClick={() => revoke(g)}>{tr('撤销@@grant')}</button>
                </li>
              ))}
            </ul>
          </section>
        )}
        <section aria-labelledby="task-runs">
          <h3 id="task-runs" className="t-section">{tr('运行记录')}</h3>
          {loading && !data ? <RunSkeleton /> : err && !data ? <LoadErr onRetry={load} /> : runs.length === 0 ? <p className="t-body muted task-note">{tr('还没有运行过')}</p> : (
            <ul className="task-runs">
              {runs.map((r) => {
                const [label, tone] = jobRunText(r.status, null, r.reason_code)
                const trig = runTriggerText(r.trigger, r.attempt)
                // 停止已提交、执行体还在退出：这一行先写「正在停止」；收到 run_finished 才变终态
                const halting = isStopping(stopping, r.run_id, r.status)
                return (
                  <li key={r.run_id} id={'run-' + r.run_id} className={`task-run ${hlRun === r.run_id ? 'hl' : ''}`}>
                    <span className={`chip ${halting ? 'accent' : tone}`} aria-live="polite">
                      {(halting || r.status === 'running') && <span className="spin xs" aria-hidden="true" />}{halting ? tr('正在停止') : label}</span>
                    <span className="t-body grow">{runTime(r)}{trig && <span className="muted"> · {trig}</span>}</span>
                    {!isRunFinal(r.status) && <button className="link-btn t-caption" disabled={halting} onClick={() => void stopRun(r)}>{tr('停止')}</button>}
                    {r.message_id && !t.is_heartbeat && <button className="link-btn t-caption" onClick={() => { onClose(); go('chat', { s: r.session_id || undefined, m: r.message_id! }) }}>{tr('查看消息')}<Icon name="chev" size={12} /></button>}
                  </li>
                )
              })}
            </ul>
          )}
        </section>
      </div>
    </Dialog>
  )
}

function RunSkeleton() {
  return <ul className="task-runs" aria-hidden="true">{[0, 1].map((k) => <li key={k} className="task-run"><i className="skel" style={{ width: '30%' }} /><i className="skel" style={{ width: '50%' }} /></li>)}</ul>
}
function LoadErr({ onRetry }: { onRetry: () => void }) {
  return <p className="t-body muted task-note" role="alert">{tr('运行记录没加载出来')} <button type="button" className="link-btn" onClick={onRetry}>{tr('重试@@task')}</button></p>
}

// ---------- 主聊天：任务结果消息上方的小标签（D3/D4） ----------
/** 一行 caption：时钟 + “定时任务”，右边「查看运行记录」；不显示任务名（F02：测试/内部任务名不进聊天，#177）。任务已删除（tasks.runs 回 not_found）时点链接提示已删除 */
export function TaskLabel({ m }: { m: Message }) {
  const c = useCore()
  // 任务还在不在以 tasks.runs 为准（任务名为空串时也能打开），删了就留在聊天里提示，不跳走
  const open = () => c.request('tasks.runs', { job_id: m.task_id!, limit: 1 })
    .then(() => go('goals', { job: m.task_id!, run: m.run_id || undefined }))
    .catch((e) => toast(e instanceof CoreError && e.code === 'not_found' ? tr('这个定时任务已经删除了') : tr('操作没成功，再试一次'), e instanceof CoreError && e.code === 'not_found' ? undefined : { tone: 'bad' }))
  return (
    <div className="task-label t-caption">
      <Icon name="clock" size={14} />
      <span className="task-label-name">{tr('定时任务')}</span>
      <button type="button" className="task-label-link" onClick={open}>{tr('查看运行记录')}</button>
    </div>
  )
}

