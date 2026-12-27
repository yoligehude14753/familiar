// 干什么：W2-T6 的无限模式与额度 / 负载显示纯逻辑——orchestration 摘要 / 开关资格、quota 百分比 / 重置 / 状态 / 负载汇总，以及 QuotaPanel 渲染。
// 怎么跑（web/ 下）：bash test/run_all.sh wave2OrchestrationQuota
// 需要：web/node_modules；不连 Core。
import './focus-stub'
import './env-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { readFileSync } from 'node:fs'
import { canToggleOrchestration, orchestrationSummary, type OrchestrationState } from '../src/lib/orchestration'
import {
  loadSummary, loadSummaryText, quotaConcText, quotaKindLabel, quotaPercentText, quotaResetText,
  quotaStateLabel, quotaUsageText, type QuotaLoad, type QuotaWindow,
} from '../src/lib/quota'
import { QuotaPanel } from '../src/components/QuotaPanel'
import { reconcileWorkerSelection } from '../src/lib/projectWorkerPolicy'

test('无限模式：只有 Core 给明确布尔值才能拨开关', () => {
  assert.equal(canToggleOrchestration(null), false)
  assert.equal(canToggleOrchestration(undefined), false)
  assert.equal(canToggleOrchestration({ unlimited: true }), true)
  assert.equal(canToggleOrchestration({ unlimited: false, overridden: true }), true)
  assert.equal(canToggleOrchestration({} as OrchestrationState), false)
})

test('无限模式说明：明确是跨设备 / 跨 Agent，且不会悄悄烧付费 API key', () => {
  const on = orchestrationSummary({ unlimited: true }, (k, ...a) => k.replace(/\{(\d+)\}/g, (_, i) => String(a[+i])))
  const off = orchestrationSummary({ unlimited: false })
  assert.match(on, /跨设备|已配对设备/)
  assert.match(on, /跨 Agent|外部 Agent/)
  assert.match(on, /人机验证/)
  assert.match(on, /系统授权/)
  assert.match(on, /付费 API key/)
  assert.match(on, /不会悄悄|绝不会悄悄/)
  assert.match(off, /已关闭/)
  assert.match(off, /不会自动/)
  assert.match(off, /付费 API key/)
  assert.equal(orchestrationSummary(null), '')
})

test('无限模式：权限页合并成单一开关，走 edition.set 并订阅两个事件', () => {
  const src = readFileSync('src/pages/Permissions.tsx', 'utf8')
  assert.match(src, /export function UnrestrictedRow\(\)/)
  assert.ok(!src.includes('<OrchestrationUnlimitedRow'))
  assert.match(src, /core\.request<EditionState>\('edition\.set', \{ unrestricted: enabled \}\)/)
  assert.match(src, /useEvents\(\['edition\.updated', 'orchestration\.updated'\]/)
  assert.ok(!src.includes("'orchestration.set'"))
})

const baseWindow: QuotaWindow = {
  id: 'src:local', kind: 'model', name: '本机 qwen', state: 'ok',
  remaining_pct: 72.4, limit_tokens: 1000, used_tokens: 276, max_concurrency: 4, active: 1,
}

test('额度窗口：剩余比例、状态词、并发 / 用量摘要', () => {
  assert.equal(quotaPercentText(baseWindow), '72%')
  assert.equal(quotaPercentText({ ...baseWindow, remaining_pct: 120 }), '100%')
  assert.equal(quotaPercentText({ ...baseWindow, remaining_pct: -8 }), '0%')
  assert.equal(quotaPercentText({ ...baseWindow, remaining_pct: null }), '未知')
  assert.equal(quotaPercentText({ ...baseWindow, state: 'unlimited', remaining_pct: null }), '不限')
  assert.equal(quotaPercentText(null), '未知')
  assert.equal(quotaStateLabel({ ...baseWindow, state: 'ok' }), '正常')
  assert.equal(quotaStateLabel({ ...baseWindow, state: 'cooling' }), '冷却中')
  assert.equal(quotaStateLabel({ ...baseWindow, state: 'limited' }), '额度受限')
  assert.equal(quotaStateLabel({ ...baseWindow, state: 'offline' }), '离线')
  assert.equal(quotaStateLabel({ ...baseWindow, state: 'unlimited' }), '不限量')
  assert.equal(quotaStateLabel({ ...baseWindow, state: 'unknown' }), '未知')
  assert.equal(quotaStateLabel({ ...baseWindow, state: 'weird_state' }), 'weird_state')
  assert.equal(quotaStateLabel(null), '未知')
  assert.equal(quotaConcText(baseWindow), '并发 1/4')
  assert.equal(quotaConcText({ ...baseWindow, max_concurrency: 0 }), '')
  assert.equal(quotaUsageText(baseWindow), '已用 276 / 1000 token')
  assert.equal(quotaUsageText({ ...baseWindow, limit_tokens: 0 }), '')
  assert.equal(quotaKindLabel('model'), '模型额度')
  assert.equal(quotaKindLabel('device'), '设备额度')
  assert.equal(quotaKindLabel('agent'), 'Agent 额度')
  assert.equal(quotaKindLabel('other'), '其他额度')
})

test('额度重置时间：分钟 / 小时 / 天倒计时、绝对日期、冷却优先、已过期', () => {
  const now = Date.UTC(2026, 11, 26, 12, 0, 0)
  const w = (p: Partial<QuotaWindow>): QuotaWindow => ({ ...baseWindow, ...p })
  assert.equal(quotaResetText(w({ resets_at: now + 5 * 60_000 }), now), '5 分钟后恢复')
  assert.equal(quotaResetText(w({ resets_at: now + 2 * 3600_000 }), now), '2 小时后恢复')
  assert.equal(quotaResetText(w({ resets_at: now + 3 * 86400_000 }), now), '3 天后恢复')
  assert.equal(quotaResetText(w({ resets_at: now + 10 * 86400_000 }), now), '2027-01-05 恢复')
  assert.equal(quotaResetText(w({ state: 'cooling', cooldown_until: now + 60_000, resets_at: now + 3600_000 }), now), '1 分钟后恢复')
  assert.equal(quotaResetText(w({ resets_at: now - 1 }), now), '即将恢复')
  assert.equal(quotaResetText(w({ resets_at: 0 }), now), '')
  assert.equal(quotaResetText(w({ resets_at: Math.floor((now + 10 * 60_000) / 1000) }), now), '10 分钟后恢复')
  assert.equal(quotaResetText(null, now), '')
})

test('负载汇总：合计 active / max / available / queued，缺 available 时按上限减活跃', () => {
  const rows: QuotaLoad[] = [
    { resource_id: 'r1', max_concurrency: 4, active: 2, queued: 1, available: 2 },
    { resource_id: 'r2', max_concurrency: 2, active: 1, queued: 3 },
    { resource_id: 'r3', physical_max: 1, active: 5, queued: 0 },
  ]
  assert.deepEqual(loadSummary(rows), { active: 8, max: 7, available: 3, queued: 4 })
  assert.deepEqual(loadSummary([]), { active: 0, max: 0, available: 0, queued: 0 })
  assert.deepEqual(loadSummary(null), { active: 0, max: 0, available: 0, queued: 0 })
  assert.equal(loadSummaryText({ active: 3, max: 8, available: 5, queued: 2 }), '活跃 3 / 上限 8 / 可用 5 / 排队 2')
})

test('负载汇总：同一 resource_id 的多个模型别名不重复计上限 / 可用，活跃和排队按别名合计', () => {
  const aliases: QuotaLoad[] = [
    { resource_id: 'engine:gpu0', physical_max: 8, max_concurrency: 4, active: 2, queued: 1, available: 3 },
    { resource_id: 'engine:gpu0', physical_max: 8, max_concurrency: 4, active: 1, queued: 2, available: 3 },
    { resource_id: 'engine:gpu1', physical_max: 0, max_concurrency: 2, active: 1, queued: 0 },
  ]
  assert.deepEqual(loadSummary(aliases), { active: 4, max: 6, available: 2, queued: 3 })
  // physical_max 与 max_concurrency 都 > 0 取 min；活跃超过上限时可用为 0
  assert.deepEqual(loadSummary([{ resource_id: 'engine:gpu0', physical_max: 8, max_concurrency: 3, active: 5, queued: 0, available: 9 }]),
    { active: 5, max: 3, available: 0, queued: 0 })
  // 没有 resource_id 的行不能合并 / 互相覆盖，各自保留自己的上限和可用
  const noResource: QuotaLoad[] = [
    { max_concurrency: 2, active: 1 },
    { max_concurrency: 3, active: 1 },
    { resource_id: '   ', max_concurrency: 4, active: 2 },
  ]
  assert.deepEqual(loadSummary(noResource), { active: 4, max: 9, available: 5, queued: 0 })
})

test('Models：本地自有来源可编辑 resource_id、清空 max_inflight 显式发 null 恢复自动', () => {
  const src = readFileSync('src/pages/Models.tsx', 'utf8')
  assert.match(src, /setResourceId\(cur\.resource\?\.resource_id \|\| ''\)/)
  assert.match(src, /const resourceIdTrim = resourceId\.trim\(\)/)
  assert.match(src, /\.\.\.\(localOwn && resourceIdTrim \? \{ resource_id: resourceIdTrim \} : \{\}\)/)
  assert.match(src, /\.\.\.\(localOwn \? \{ max_inflight: parsedMaxInflight \} : \{\}\)/)
  const at = src.indexOf('mdl-resource-id')
  const input = at >= 0 ? src.slice(src.lastIndexOf('<input', at), src.indexOf('/>', at) + 2) : ''
  assert.ok(input, '缺少 mdl-resource-id 输入框')
  assert.match(input, /aria-label=\{t\('物理资源 ID'\)\}/)
  assert.match(input, /value=\{resourceId\}/)
  assert.match(input, /onChange=\{\(e\) => setResourceId\(e\.target\.value\)\}/)
  assert.doesNotMatch(input, /\breadOnly\b(?!=\{!!busy\})/)
})

test('项目 Worker 授权：旧版未映射 / 已不在候选里的 ID 保存时清掉，不再提交给 Core', () => {
  const mapped = { node_id: 'mac-1', display_name: 'Sunny', online: true, capabilities: ['agent.computer.dsh'], mapped: true }
  const capOnly = { node_id: 'mac-2', display_name: 'Office', online: true, capabilities: ['agent.computer.dsh', 'agent.computer.dsh.project:prj_1'] }
  const unmapped = { node_id: 'mac-3', display_name: 'Laptop', online: true, capabilities: ['agent.computer.dsh'], mapped: false }
  const nonDsh = { node_id: 'mac-4', display_name: 'Phone', online: true, capabilities: [] }
  const got = reconcileWorkerSelection(['mac-1', 'mac-2', 'mac-3', 'mac-4', 'ghost', 'mac-1'], [mapped, capOnly, unmapped, nonDsh], 'prj_1')
  assert.deepEqual(got.selected, ['mac-1', 'mac-2'])
  assert.deepEqual(got.legacy, ['ghost', 'mac-3', 'mac-4'])
  assert.deepEqual(reconcileWorkerSelection(['mac-2'], [capOnly], 'prj_other'), { selected: [], legacy: ['mac-2'] })
  const src = readFileSync('src/pages/ProjectSettings.tsx', 'utf8')
  assert.match(src, /reconcileWorkerSelection\(selected, cur\?\.candidates, pid\)/)
  assert.match(src, /setProjectWorkerNodes\([^;]*reconciled\.selected/)
  assert.match(src, /legacySelected/)
})

test('QuotaPanel：渲染模型 / 设备 / Agent 额度和并发负载；空快照不渲染', () => {
  const snapshot = {
    schema: 'capability-manifest/v2',
    quota: [
      baseWindow,
      { id: 'dev:1', kind: 'device', name: 'MacBook', state: 'ok', remaining_pct: null, max_concurrency: 2, active: 1 },
      { id: 'agent:1', kind: 'agent', name: '研究子任务', state: 'limited', remaining_pct: 25, resets_at: Date.UTC(2026, 11, 26, 13, 0, 0) },
    ],
    load: [{ resource_id: 'engine:local', max_concurrency: 4, active: 1, queued: 2, available: 3 }],
  }
  const html = renderToStaticMarkup(h(QuotaPanel, { snapshot, now: Date.UTC(2026, 11, 26, 12, 0, 0) }))
  for (const piece of ['算力与额度', '活跃 1 / 上限 4 / 可用 3 / 排队 2', '模型额度', '本机 qwen', '设备额度', 'MacBook', 'Agent 额度', '研究子任务', '72%', '1 小时后恢复', '额度受限']) {
    assert.ok(html.includes(piece), `缺少 ${piece}：${html}`)
  }
  assert.equal(renderToStaticMarkup(h(QuotaPanel, { snapshot: { schema: 'capability-manifest/v2', quota: [], load: [] } })), '')
  assert.equal(renderToStaticMarkup(h(QuotaPanel, { snapshot: null })), '')
  // 不认识的未来 schema 不硬画
  assert.equal(renderToStaticMarkup(h(QuotaPanel, { snapshot: { schema: 'capability-manifest/v3', quota: [baseWindow], load: [] } })), '')
})
