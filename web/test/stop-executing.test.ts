// 干什么：运行中心「正在停止」（runs.stop 回的 executing）：点了停止、Core 说 executing=true（取消已提交、执行体还在退出）时，
//   那一行先写「正在停止」；收到这次运行的 run_finished（或下次拉取已经是终态）才变终态；executing=false / 老 Core 不给这个字段也照旧收得住。
// 怎么跑（web/ 下）：npx rolldown test/stop-executing.test.ts --file /tmp/stop-executing.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/stop-executing.test.mjs
// 需要：web/node_modules；不连 Core（状态机单测 + 一行接线检查）。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { isRunFinal, isStopping, markStopping, stopStillRunning, unmarkStopping, type StopMarks } from '../src/lib/jobs'

test('点了停止、executing=true：那一行一直写「正在停止」，拉到终态才变', () => {
  let m: StopMarks = {}
  assert.equal(isStopping(m, 'run_1', 'running'), false) // 没点之前就是「正在运行」
  m = markStopping(m, 'run_1')
  // runs.stop 回 {status:"cancelled", run_id, executing:true}：取消已提交、执行体还在退出
  assert.equal(stopStillRunning({ executing: true }), true)
  assert.equal(isStopping(m, 'run_1', 'running'), true)
  // 收到 run_finished 后重拉，那一行已经是 cancelled：按终态画，「正在停止」收掉
  assert.equal(isRunFinal('cancelled'), true)
  assert.equal(isStopping(m, 'run_1', 'cancelled'), false)
  assert.equal(isStopping(m, 'run_1', 'succeeded'), false)
})

test('executing=false：执行体已经退出，不用等；老 Core 不给这个字段就照旧等 run_finished', () => {
  assert.equal(stopStillRunning({ executing: false }), false)
  assert.equal(stopStillRunning({}), true)
  assert.equal(stopStillRunning(null), true)
  const done = unmarkStopping({ run_1: true }, 'run_1')
  assert.deepEqual(done, {})
  assert.equal(isStopping(done, 'run_1', 'running'), false)
})

test('按 run_id 各记各的：重复点不重建、收一件不动别的、没标记过的原样返回', () => {
  const a = markStopping({}, 'run_1')
  assert.equal(markStopping(a, 'run_1'), a)
  const b = markStopping(a, 'run_2')
  assert.deepEqual(Object.keys(b).sort(), ['run_1', 'run_2'])
  assert.deepEqual(unmarkStopping(b, 'run_1'), { run_2: true })
  assert.equal(unmarkStopping(b, 'run_x'), b)
  assert.equal(isStopping(b, 'run_2', 'queued'), true) // 排队中被撤也一样：没到终态就还写「正在停止」
})

test('接线：TaskTracking 的运行记录调 runs.stop{kind:"scheduled"}，按 isStopping 写「正在停止」', () => {
  const src = readFileSync(resolve('src/pages/TaskTracking.tsx'), 'utf8')
  assert.match(src, /'runs\.stop', \{ kind: 'scheduled', key: r\.run_id \}/)
  assert.match(src, /executing\?: boolean/) // 回复里的 executing 认得出来
  assert.match(src, /isStopping\(stopping, r\.run_id, r\.status\)/)
  assert.match(src, /tr\('正在停止'\)/)
  // 终态才不给「停止」按钮
  assert.match(src, /\{!isRunFinal\(r\.status\) && <button[\s\S]{0,160}?stopRun\(r\)/)
})
