// 检查追踪行与详情共用的留意清单副标题。
// 在 web/ 下运行 bash test/run_all.sh taskTracking。
// 需要 web/node_modules，使用 React 服务端渲染，不连接 Core。
import './focus-stub'
import './env-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { TaskRow, taskSubtitle, runTime, watchText } from '../src/pages/TaskTracking'
import type { Task } from '../src/lib/types'

const watch: Task = {
  job_id: 'heartbeat-check', name: '留意清单', is_heartbeat: true, enabled: true,
  state: 'active', checklist_count: 2, schedule_key: 'interval@30m',
}

test('留意清单行的可读文本保留中点及两侧空格', () => {
  const html = renderToStaticMarkup(h(TaskRow, {
    t: watch, hl: false, subs: true, onOpen() {}, onToggle() {},
  }))
  assert.ok(html.includes('2 项 · 每 30 分钟'), html)
})

test('清单详情的间隔单位与数值分开，暂停时保留状态', () => {
  assert.equal(taskSubtitle(watch), '2 项 · 每 30 分钟')
  assert.equal(taskSubtitle({ ...watch, checklist_count: 1, schedule_key: 'interval@2h' }), '1 项 · 每 2 小时')
  assert.equal(taskSubtitle({ ...watch, state: 'paused', enabled: false }), '已暂停')
})

test('旧清单逐条改成面向用户的说法，自定义内容不丢失', () => {
  const old = 'USER.md 里写着他在意的事，有没有直接影响他的大变化（只看对他有影响的，不是每天的新闻）。'
  assert.equal(watchText(old), '留意你最近在意的事，只有发生直接影响你的重大变化时才提醒你。')
  assert.equal(watchText('提醒我取快递'), '提醒我取快递')
  assert.equal(watchText('跟进客户，看看他是不是还想续约'), '跟进客户，看看他是不是还想续约')
  assert.equal(watchText('参照 SUPERUSER.md 里的说明'), '参照 SUPERUSER.md 里的说明')
  assert.equal(watchText('参照 HEARTBEAT.md 中的时间'), '参照 留意清单 中的时间')
  assert.equal(watchText('For things USER.md says they care about: has anything changed in a way that directly affects them (only what affects them, not daily news).'),
    'Watch the things you care about and only flag major changes that affect you directly.')
})

test('同一计划分钟的两次运行分别显示真实完成秒数，运行中显示开始时间', () => {
  const scheduled_for = new Date(2026, 11, 18, 20).getTime()
  const run = { scheduled_for, started_at: scheduled_for + 2000 }
  assert.match(runTime({ ...run, finished_at: scheduled_for + 7000 }), /20:00:07$/)
  assert.match(runTime({ ...run, finished_at: scheduled_for + 44000 }), /20:00:44$/)
  assert.match(runTime(run), /20:00:02$/)
  assert.match(runTime({ scheduled_for }), /20:00$/)
})
