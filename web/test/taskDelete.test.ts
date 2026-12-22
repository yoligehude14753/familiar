// 干什么：B2-5 回归——确认删除后立即移行并提示；失败恢复、not_found 算成功，连续删除不覆盖其他状态。
// 怎么跑（仓库根）：web/test/run_all.sh taskDelete
// 需要：web/node_modules；不连 Core，用假 client。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { CoreError } from '../src/lib/client'
import { deleteTask, restoreTask } from '../src/lib/taskDelete'

function rig(reply: () => Promise<unknown>) {
  const log: string[] = []
  const c = { request: async (m: string, p: any) => { log.push(`rpc ${m} ${p.job_id}`); return reply() } } as any
  const notices: { text: string; tone?: 'ok' | 'bad'; ms?: number }[] = []
  const ui = {
    remove: () => { log.push('remove') },
    restore: () => { log.push('restore') },
    toast: (text: string, o?: { tone?: 'ok' | 'bad'; ms?: number }) => { log.push(`toast ${text} ${o?.tone ?? ''}`); notices.push({ text, ...o }) },
  }
  return { c, ui, log, notices }
}

function deferred() {
  let resolve!: (value: unknown) => void, reject!: (error: unknown) => void
  const promise = new Promise<unknown>((ok, fail) => { resolve = ok; reject = fail })
  return { promise, resolve, reject }
}

test('确认后先去掉行、提示已删除 4 秒，再等 RPC', async () => {
  const reply = deferred()
  const r = rig(() => reply.promise)
  const p = deleteTask(r.c, { job_id: 'job_1' }, r.ui)
  assert.deepEqual(r.log, ['remove', 'toast 已删除 ok', 'rpc tasks.delete job_1'])
  assert.deepEqual(r.notices, [{ text: '已删除', tone: 'ok', ms: 4000 }])
  reply.resolve({})
  assert.equal(await p, true)
  assert.deepEqual(r.log.slice(3), [])
})

for (const [error, text] of [
  [new CoreError('internal'), '操作没成功，再试一次'],
  [new CoreError('busy'), '这个任务还在跑、没停下来，稍后再删'],
  [new CoreError('bad_request'), '这个任务不能删除'],
  [new Error('network'), '操作没成功，再试一次'],
] as const) test(`删除失败：${error instanceof CoreError ? error.code : 'network'} 恢复行并报错`, async () => {
  const r = rig(() => Promise.reject(error))
  assert.equal(await deleteTask(r.c, { job_id: 'job_2' }, r.ui), false)
  assert.deepEqual(r.log.slice(3), ['restore', `toast ${text} bad`])
})

test('not_found：已经删掉了，算成功，不恢复也不重复提示', async () => {
  const r = rig(() => Promise.reject(new CoreError('not_found')))
  assert.equal(await deleteTask(r.c, { job_id: 'job_3' }, r.ui), true)
  assert.deepEqual(r.log, ['remove', 'toast 已删除 ok', 'rpc tasks.delete job_3'])
})

const a = { job_id: 'a', enabled: true }
const b = { job_id: 'b', enabled: true }
const c = { job_id: 'c', enabled: true }

test('恢复仅插入失败行，保留其他行更新、新增和原位置', () => {
  const changed = { ...c, enabled: false }, added = { job_id: 'new', enabled: true }
  const current = [a, changed, added]
  assert.deepEqual(restoreTask(current, b, [a, b, c]), [a, b, changed, added])
  assert.deepEqual(current, [a, changed, added])
})

test('任务已被刷新恢复时不重复，也不覆盖它的新状态', () => {
  const current = [a, { ...b, enabled: false }, c]
  assert.equal(restoreTask(current, b, [a, b, c]), current)
})

test('当前列表为空仍能恢复失败行', () => {
  assert.deepEqual(restoreTask([], b, [a, b, c]), [b])
})

test('详情中的已完成任务不在列表时，失败不插入追踪列表', () => {
  const tasks = [a, c]
  const removed = tasks.find((x) => x.job_id === b.job_id)
  assert.equal(restoreTask(tasks, removed, tasks), tasks)
})

function concurrentDeletes(reverseDeletion = false) {
  let tasks = [a, b, c]
  const before = tasks
  const start = (task: typeof a) => {
    const reply = deferred(), r = rig(() => reply.promise)
    const result = deleteTask(r.c, task, {
      ...r.ui,
      remove: () => { tasks = tasks.filter((x) => x.job_id !== task.job_id) },
      restore: () => { tasks = restoreTask(tasks, task, before) },
    })
    return { ...reply, result }
  }
  const first = start(reverseDeletion ? b : a), second = start(reverseDeletion ? a : b)
  const changed = { ...c, enabled: false }, added = { job_id: 'new', enabled: true }
  tasks = [changed, added]
  return { first, second, changed, added, current: () => tasks }
}

test('连续删除：后一个成功、前一个失败，不复活已删行或覆盖其他状态', async () => {
  const r = concurrentDeletes()
  r.second.resolve({})
  assert.equal(await r.second.result, true)
  r.first.reject(new Error('offline'))
  assert.equal(await r.first.result, false)
  assert.deepEqual(r.current(), [a, r.changed, r.added])
})

test('连续删除：前一个失败时，后一个待定行保持移除', async () => {
  const r = concurrentDeletes()
  r.first.reject(new Error('offline'))
  assert.equal(await r.first.result, false)
  assert.deepEqual(r.current(), [a, r.changed, r.added])
  r.second.resolve({})
  assert.equal(await r.second.result, true)
  assert.deepEqual(r.current(), [a, r.changed, r.added])
})

for (const reverseDeletion of [false, true]) for (const reverse of [false, true]) test(`连续删除都失败：${reverseDeletion ? 'B、A' : 'A、B'} 删除、${reverse ? '逆序' : '顺序'}响应保留全部行与其他状态`, async () => {
  const r = concurrentDeletes(reverseDeletion)
  const replies = reverse ? [r.second, r.first] : [r.first, r.second]
  for (const reply of replies) {
    reply.reject(new Error('offline'))
    assert.equal(await reply.result, false)
  }
  assert.deepEqual(r.current(), [a, b, r.changed, r.added])
})
