// 长任务进度（Core 事件 job.progress，docs/archive/network-optimization.md §3.2）与动态预取（§3.3）。
// trackJobs(client) 在 CoreClient 构造时挂上：按 job_id 记每次运行的最新一条进度，useJob(workflow) 取该 workflow 下在跑的那条；done / failed 4 s 后收起，5 分钟没更新也收起（Core 重启等丢了结尾）。
// 预取：连上 / 回到前台 / feed.updated 时后台拉 feed.list 放进 useQuery 缓存，打开动态页直接出内容
import { useSyncExternalStore } from 'react'
import type { CoreClient } from './client'
import { flight } from './queryFlight'

export interface JobProgress {
  job_id: string; workflow: string; stage: string; label: string; done: number; total: number
  eta_ms: number | null; elapsed_ms: number; status: 'running' | 'done' | 'failed'; error?: string; at: number
}

const jobs = new Map<string, JobProgress>()
const subs = new Set<() => void>()
let snap: Record<string, JobProgress> = {}
const publish = () => { snap = Object.fromEntries(jobs); subs.forEach((s) => s()) }

// useQuery 的跨页缓存（method+params -> data）：切页 / 预取后先显示缓存，再后台刷新
export const queryCache = new Map<string, unknown>()
export const cacheKey = (method: string, pkey: string) => method + ' ' + pkey

const tracked = new WeakSet<CoreClient>()

export function trackJobs(c: CoreClient) {
  if (tracked.has(c)) return
  tracked.add(c)
  const prefetch = () => flight.fetch(cacheKey('feed.list', '{}'), () => c.request('feed.list', {}), true).then((d) => queryCache.set(cacheKey('feed.list', '{}'), d)).catch(() => {})
  c.on((e) => {
    if (e.event === '_connected') { jobs.clear(); publish(); prefetch() }
    if (e.event === 'feed.updated' && e.payload?.change === 'edition_created') prefetch()
    if (e.event !== 'job.progress') return
    // 按 job_id 存：同一 workflow 两次并发时各记各的，进度条不会被另一次覆盖得倒退
    const p = { ...(e.payload as JobProgress), at: Date.now() }
    jobs.set(p.job_id, p)
    publish()
    if (p.status !== 'running') setTimeout(() => { if (jobs.get(p.job_id)?.status !== 'running') { jobs.delete(p.job_id); publish() } }, 4000)
  })
  setInterval(() => {
    let changed = false
    for (const [k, j] of jobs) if (Date.now() - j.at > 300_000) { jobs.delete(k); changed = true }
    if (changed) publish()
  }, 30_000)
}

/** 定时运行的终态词（CONTRACT「运行状态词」，tasks.runs 的 status）：只有这几个算结束，queued / running 都还在做 */
export const isRunFinal = (status: string | null | undefined) => status === 'succeeded' || status === 'failed' || status === 'cancelled'

/** 「正在停止」（runs.stop 回的 executing）：取消已经提交，但执行体还在退出（取消 ≠ 退出）。按 run_id 记这一格：
 *  回了 executing=true 就留着，那一行写「正在停止」；回了 executing=false（已经退出了）、或收到这次运行的 tasks.updated run_finished、
 *  或下次拉取时那一行已经是终态，就清掉、按终态显示（isStopping）。纯函数，TaskTracking.tsx 用、test/stop-executing.test.ts 单测 */
export type StopMarks = Record<string, true>
export const markStopping = (m: StopMarks, runId: string): StopMarks => (m[runId] ? m : { ...m, [runId]: true })
export function unmarkStopping(m: StopMarks, runId: string): StopMarks {
  if (!m[runId]) return m
  const next = { ...m }
  delete next[runId]
  return next
}
/** 这一行现在是不是还在停：标记着，并且这次拉到的状态还不是终态（下次拉取已经是 cancelled / succeeded / failed 就不再写「正在停止」） */
export const isStopping = (m: StopMarks, runId: string, status: string | null | undefined): boolean => !!m[runId] && !isRunFinal(status)
/** runs.stop 的回复：executing=false = 执行体已经退出，不用再等；true 或老 Core 没给这个字段 → 留着等 run_finished / 下次拉取 */
export const stopStillRunning = (res: { executing?: boolean } | null | undefined): boolean => res?.executing !== false

/** 某个 workflow 下要显示的那一条：在跑的优先，其次最近更新的；没有返回 undefined */
export function latestOf(all: Record<string, JobProgress>, workflow: string): JobProgress | undefined {
  const rank = (j: JobProgress) => [j.status === 'running' ? 1 : 0, j.at] as const
  let best: JobProgress | undefined
  for (const candidate of Object.values(all)) {
    if (candidate.workflow !== workflow) continue
    if (!best) { best = candidate; continue }
    const [candidateRunning, candidateAt] = rank(candidate)
    const [bestRunning, bestAt] = rank(best)
    if (candidateRunning > bestRunning || (candidateRunning === bestRunning && candidateAt > bestAt)) best = candidate
  }
  return best
}

/** 某个 workflow（feed / ideas / browser）当前的进度；没有进行中的任务返回 undefined */
export function useJob(workflow: string): JobProgress | undefined {
  return latestOf(useSyncExternalStore((s) => { subs.add(s); return () => { subs.delete(s) } }, () => snap), workflow)
}
