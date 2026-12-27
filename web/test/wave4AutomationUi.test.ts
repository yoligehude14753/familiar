// 干什么：W4-T3 自动化 UI 对齐——trigger / 运行状态文案统一走 lib/goalLoop，TaskTracking 不再保留第二份标签表。
// 怎么跑：web/test/run_all.sh wave4AutomationUi
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { jobRunText, runErrorText, runResult, runTriggerText, triggerText } from '../src/lib/goalLoop'

test('trigger 文案单一来源：进度圈 + 定时任务（重试 / 试运行 / 手动）', () => {
  assert.deepEqual(['start', 'schedule', 'wake', 'continue', 'retry', 'resume', 'manual'].map((x) => triggerText(x)),
    ['开始', '到了约定时间', '等的新内容来了', '接着上一圈', '上一圈出错后重试', '重启后接着做', '手动'])
  assert.equal(triggerText('dependency_probe'), '试运行')
  assert.equal(triggerText('whatever'), '')
  assert.equal(runTriggerText('manual'), '手动')
  assert.equal(runTriggerText('retry', 2), '第 1 次重试')
  assert.equal(runTriggerText('retry', 3), '第 2 次重试')
  assert.equal(runTriggerText('dependency_probe'), '试运行')
  assert.equal(runTriggerText('schedule'), '到了约定时间')
  assert.equal(runTriggerText('unknown'), '')
})

test('运行状态 / reason_code 经统一 helper 显示，不露内部键', () => {
  assert.deepEqual(jobRunText('succeeded'), ['成功', 'ok'])
  assert.deepEqual(jobRunText('failed'), ['失败', 'bad'])
  assert.deepEqual(jobRunText('failed', null, 'timeout'), ['超时', 'bad'])
  assert.deepEqual(jobRunText('succeeded', null, 'nothing_to_do'), ['无事可做', ''])
  assert.deepEqual(jobRunText('running'), ['正在运行', 'accent'])
  assert.deepEqual(jobRunText('queued'), ['排队中', ''])
  assert.deepEqual(jobRunText('cancelled'), ['已取消', ''])
  assert.deepEqual(jobRunText('weird-key'), ['未知', ''])
  assert.deepEqual(jobRunText('cancelled', 'paused'), ['已暂停后台', ''])
  // 进度圈结果词独立于任务词
  assert.deepEqual(runResult('succeeded', null, 'partial'), ['这一圈没做完，下一圈接着做', ''])
  assert.deepEqual(runResult('failed'), ['出错了', 'bad'])
})

test('运行出错原因走 runErrorText：内部码换人话，异常原文与未知码不上屏', () => {
  assert.equal(runErrorText(''), '')
  assert.equal(runErrorText(null), '')
  assert.equal(runErrorText('paused'), '已暂停后台')
  assert.equal(runErrorText('interrupted'), '重启打断了这一圈，稍后接着做')
  assert.equal(runErrorText('stopped'), '这一圈提前停下了')
  assert.equal(runErrorText('switched_off'), '功能被关了，这一圈提前停下')
  assert.equal(runErrorText('time_up'), '这一圈时间用完了，下一圈接着做')
  assert.equal(runErrorText('timeout'), '超时')
  const raw = 'ValueError: secret backend detail /tmp/db.sqlite'
  assert.equal(runErrorText(raw), '出了点问题')
  assert.ok(!runErrorText(raw).includes('ValueError') && !runErrorText(raw).includes('/tmp/'))
})

test('TaskTracking 复用共享文案 helper，并保留旧状态归一化标记', () => {
  const src = readFileSync('src/pages/TaskTracking.tsx', 'utf8')
  assert.match(src, /import \{[^}]*jobRunText[^}]*runTriggerText[^}]*\} from '\.\.\/lib\/goalLoop'/)
  assert.ok(!src.includes('const RUN:'), '不应再保留本地 RUN 标签表')
  assert.ok(!src.includes('const RUN_REASON:'), '不应再保留本地 RUN_REASON 标签表')
  assert.ok(!src.includes('const runStatus ='), '不应再保留本地 runStatus 映射')
  assert.ok(!src.includes('const trigger ='), '不应再保留本地 trigger 映射')
  assert.equal((src.match(/stale-status-ok/g) ?? []).length >= 2, true, '旧 status 归一化仍须带 stale-status-ok 标记')
  assert.ok(src.includes('jobRunText(r.status, null, r.reason_code)'))
  assert.ok(src.includes('runTriggerText(r.trigger, r.attempt)'))
})

test('自动化可见术语对齐：目标 / 持续推进 / 定时任务 / 运行记录', () => {
  const goalDetail = readFileSync('src/pages/GoalDetail.tsx', 'utf8')
  const goalLoop = readFileSync('src/components/GoalLoop.tsx', 'utf8')
  const goalLoopLib = readFileSync('src/lib/goalLoop.ts', 'utf8')
  const taskTracking = readFileSync('src/pages/TaskTracking.tsx', 'utf8')
  const en = readFileSync('src/i18n/en.ts', 'utf8')
  assert.ok(goalDetail.includes("tr('定时任务@@goal')"))
  assert.ok(goalDetail.includes("tr('分步计划')"))
  assert.ok(goalLoop.includes("tr('持续推进')"))
  assert.ok(!goalLoop.includes('l.reason && !['), '出错原因不再直接透出内部 reason 键')
  assert.ok(goalLoop.includes('runErrorText('), '出错原因经 runErrorText 清洗')
  assert.ok(!goalLoop.includes('{lr.note || lr.error}'), '最近一次运行不再直接渲染 error 原文')
  assert.ok(!goalLoop.includes('{r.note || r.error}'), '运行记录不再直接渲染 error 原文')
  assert.ok(!goalLoop.includes('自动推进'), '停止确认沿用「持续推进」')
  assert.ok(goalLoopLib.includes("tr('分步计划')"))
  assert.ok(!goalLoopLib.includes('自动推进'), '结束提示沿用「分步计划」')
  assert.ok(!en.includes("'自动推进':") && !en.includes("'自动推进计划':"), '旧术语的孤儿英文字典键已清理')
  assert.ok(taskTracking.includes("tr('运行记录')"))
  assert.ok(taskTracking.includes("tr('定时任务')"))
})
