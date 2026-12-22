// 干什么：长任务进度按 job_id 存、按 workflow 取在跑的那条（S11-F3）；定时运行只认终态词收尾（S11-F1 / S11-F2）。
// 怎么跑（web/ 下）：npx rolldown test/jobs.test.ts --file /tmp/jobs.test.mjs --platform node && node --test /tmp/jobs.test.mjs
// 需要：web/node_modules；纯函数，不连 Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { isRunFinal, latestOf, type JobProgress } from '../src/lib/jobs'

const job = (job_id: string, done: number, status: JobProgress['status'], at: number): JobProgress =>
  ({ job_id, workflow: 'feed', stage: 'draft', label: '撰写', done, total: 7, eta_ms: null, elapsed_ms: 0, status, at })

test('progress_keyed_by_job_id：同 workflow 两次交错，各自 done 不倒退', () => {
  const store: Record<string, JobProgress> = {}
  const events = [job('a', 1, 'running', 1), job('b', 1, 'running', 2), job('a', 3, 'running', 3), job('b', 2, 'running', 4), job('a', 4, 'running', 5)]
  const seen: Record<string, number[]> = { a: [], b: [] }
  for (const e of events) { store[e.job_id] = e; seen[e.job_id].push(store[e.job_id].done) }
  for (const xs of Object.values(seen)) assert.deepEqual(xs, [...xs].sort((x, y) => x - y))
  assert.equal(store.a.done, 4)
  assert.equal(store.b.done, 2)
})

test('latestOf：在跑的优先，其次最近更新；别的 workflow 不算', () => {
  const all = { a: job('a', 7, 'done', 9), b: job('b', 2, 'running', 4), c: { ...job('c', 1, 'running', 10), workflow: 'ideas' } }
  assert.equal(latestOf(all, 'feed')?.job_id, 'b')
  assert.equal(latestOf({ a: job('a', 7, 'done', 9), b: job('b', 3, 'failed', 12) }, 'feed')?.job_id, 'b')
  assert.equal(latestOf(all, 'browser'), undefined)
})

test('reconnect_queued_keeps_watching：queued / running / 缺 status 都不算结束', () => {
  for (const s of ['queued', 'running', undefined, null, '']) assert.equal(isRunFinal(s as string | undefined), false, String(s))
  for (const s of ['succeeded', 'failed', 'cancelled']) assert.equal(isRunFinal(s), true, s)
})
