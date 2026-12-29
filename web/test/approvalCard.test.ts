// 干什么：定时审批卡只在待批时显示按建卡时刻算出的「下一次」，终态保留决定结果但不冒充未来计划。
// 怎么跑：web/test/run_all.sh approvalCard
// 需要：web/node_modules；服务端渲染，不连 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { ApprovalCard } from '../src/components/ApprovalCard'
import { HISTORIC_PREFIXES } from '../src/lib/codes.generated'
import { CoreCtx } from '../src/lib/core'

const OLD = HISTORIC_PREFIXES[0][0] + HISTORIC_PREFIXES[0].slice(1).toLowerCase()
const OLD_RE = new RegExp(OLD)

const card = {
  kind: 'send', channel: 'connector', recipient: 'Familiar', headline: '暂停定时任务「服务检查」', category: '定时任务',
  body: 'BODY_SHOULD_NOT_REAPPEAR · 下一次：今天 09:00',
  fields: [
    { label: '要做什么', value: '确认服务是否恢复' },
    { label: '下一次', value: '今天 09:00' },
    { label: 'Next run', value: 'today at 09:00' },
  ],
}

const render = (status: string, shown = card) => renderToStaticMarkup(h(CoreCtx.Provider, { value: { info: { state: 'connected' } } as any },
  h(ApprovalCard, { a: { approval_id: `a-${status}`, kind: 'send', status, card: shown } as any, onDecide: async () => {} })))

test('待批卡显示下一次运行时间', () => {
  const html = render('pending')
  assert.match(html, /<dt>下一次<\/dt><dd class="ap-text">今天 09:00<\/dd>/)
  assert.match(html, /<dt>Next run<\/dt><dd class="ap-text">today at 09:00<\/dd>/)
})

test('过期和已结算卡隐藏旧的下一次运行时间且不回退显示 body', () => {
  for (const [status, result] of [['timed_out', '已过期'], ['approved', '已批准'], ['denied', '已拒绝']] as const) {
    const html = render(status)
    assert.doesNotMatch(html, /<dt>(?:下一次|Next run)<\/dt>/, status)
    assert.doesNotMatch(html, /BODY_SHOULD_NOT_REAPPEAR/, status)
    assert.match(html, new RegExp(result), status)
    assert.match(html, /确认服务是否恢复/, status)
  }
})

test('非定时审批的同名字段保留', () => {
  const html = render('approved', { ...card, category: '服务操作', headline: '查看下一班服务', fields: [{ label: 'Next run', value: '下一班 09:00' }] })
  assert.match(html, /<dt>Next run<\/dt><dd class="ap-text">下一班 09:00<\/dd>/)
})

test('历史定时卡清理旧跟进指令及路径在前的 tail 说明，空字段不再显示原始正文', () => {
  const prompt = `这是 ${OLD} 自己建的跟进：只去看「批次」跑完没有，没有就调用 nothing_to_do，不发消息。不写提醒、问候、汇总。 在他 Mac（笔记本，device_id=mac-1234）上看 /tmp/quick33.log：tail 看最后几行，数一下进度 [17/33] rc=0 …`
  const old = { ...card, headline: '设一个定时任务「跟进 33 项批次」', body: prompt, fields: [{ label: '要做什么', value: prompt }] }
  for (const status of ['timed_out', 'pending', 'approved', 'denied']) {
    const html = render(status, old)
    assert.match(html, /跟进 33 项批次/)
    assert.doesNotMatch(html, new RegExp(`要做什么|${OLD}|nothing_to_do|device_id|mac-1234|\\/tmp|\\.log|tail|rc=0|正文`))
  }
  assert.equal(old.fields[0].value, prompt)
})

test('定时卡与 Core 一致保留可读内容、品牌边界和英文 tail latency', () => {
  const html = render('pending', { ...card, headline: `设一个定时任务「${OLD} 服务检查」`, fields: [
    { label: '要做什么', value: `在 device_id=mac-a 上检查服务。\n执行 tail -n 100 /tmp/service.log。\n让 ${OLD} 确认服务是否恢复。` },
    { label: '为什么设', value: `为了帮你盯着目标「${OLD} 服务」。` },
    { label: '什么时候停', value: `${OLD} 确认服务恢复` },
  ] })
  assert.match(html, /「Familiar 服务检查」/)
  assert.match(html, />检查服务。 让 Familiar 确认服务是否恢复。<\/dd>/)
  assert.match(html, /目标「Familiar 服务」/)
  assert.match(html, /Familiar 确认服务恢复/)
  assert.doesNotMatch(html, new RegExp(`${OLD}|device_id|tail|\\.log`))
  const english = render('timed_out', { ...card, category: 'Scheduled task', headline: `Ask ${OLD}. Then keep ${OLD}.example.`, fields: [
    { label: 'What it does', value: 'Check device_id=mac-a. Tell me when it recovers. Track tail latency.' },
    { label: 'Why', value: `/Applications/${OLD}.app CompuServe ${OLD}` },
  ] })
  assert.match(english, new RegExp(`Ask Familiar\\. Then keep ${OLD}\\.example\\.`))
  assert.match(english, />Tell me when it recovers\. Track tail latency\.<\/dd>/)
  assert.match(english, new RegExp(`\\/Applications\\/${OLD}\\.app CompuServe Familiar`))
})

test('其他审批原样展示待确认的命令和标识', () => {
  const value = `${OLD} device_id=mac-a tail -n 10 /tmp/service.log`
  const html = render('pending', { ...card, category: '服务操作', headline: OLD, fields: [{ label: '要做什么', value }] })
  assert.ok(html.includes(value))
  assert.ok(html.includes(`服务操作 · ${OLD}`))
})

test('保留日志备份、性能指标和停止条件，去掉路径和返回码写法', () => {
  const html = render('pending', { ...card, fields: [
    { label: '要做什么', value: '每周把 /tmp/service.log 备份到本地。' },
    { label: 'What it does', value: 'Track the metric: tail latency.' },
    { label: '什么时候停', value: '达成「日志出现 [33/33] 全部跑完，或读到某项 rc 非 0 并已告诉他」就自动停止；2026年12月8日 周二 23:00 之后不再运行。' },
  ] })
  assert.match(html, /每周把 日志 备份到本地。/)
  assert.match(html, /Track the metric: tail latency\./)
  assert.match(html, /全部 33 项跑完，或有一项执行失败且已通知你/)
  assert.match(html, /2026年12月8日 周二 23:00 之后不再运行/)
  assert.doesNotMatch(html, /\/tmp\/|\.log|rc 非 0/)
})
