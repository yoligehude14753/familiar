// v0.6.4.2 D2：额度 / 并发负载面板真实数据流、fg_reserve 展示、中文状态映射与空状态。
import './focus-stub'
import './env-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import {
  loadSummary, loadSummaryText, quotaStateLabel, type QuotaLoad, type QuotaWindow,
} from '../src/lib/quota'
import { QuotaPanel } from '../src/components/QuotaPanel'

const modelWindow: QuotaWindow = {
  id: 'src:local', kind: 'model', name: '本机模型', state: 'ok',
  remaining_pct: 80, max_concurrency: 4, active: 1, fg_reserve: 1,
}

test('quotaStateLabel：全量中文映射，未识别状态不回显英文状态码', () => {
  const expected: Record<string, string> = {
    ok: '正常', cooling: '冷却中', limited: '额度受限', offline: '离线', unlimited: '不限量',
    running: '运行中', queued: '排队中', active: '在线', sleeping: '休眠', reconnecting: '重连中',
    unknown: '状态暂不可用', weird_state: '状态暂不可用',
  }
  for (const [state, label] of Object.entries(expected)) {
    assert.equal(quotaStateLabel({ ...modelWindow, state }), label)
  }
  assert.equal(quotaStateLabel(null), '状态暂不可用')
  assert.equal(quotaStateLabel({ ...modelWindow, state: 'raw_english_code' }).includes('raw_english_code'), false)
})

test('loadSummary：直接使用服务端权威 available（不再 max-active 覆写）并累计 fg_reserve', () => {
  const rows: QuotaLoad[] = [
    { resource_id: 'engine:local', max_concurrency: 4, active: 1, queued: 2, available: 2, fg_reserve: 1 },
    { resource_id: 'engine:remote', max_concurrency: 2, active: 1, queued: 0, available: 0, fg_reserve: 0 },
  ]
  assert.deepEqual(loadSummary(rows), {
    active: 2, max: 6, available: 2, queued: 2, fg_reserve: 1,
  })
  const text = loadSummaryText(loadSummary(rows))
  assert.ok(text.includes('可用 2'), text)
  assert.ok(text.includes('前台预留 1'), text)
})

test('QuotaPanel：无资源时显示明确空状态和无限模式开关状态', () => {
  const html = renderToStaticMarkup(h(QuotaPanel, {
    snapshot: { schema: 'capability-manifest/v2', orchestration_unlimited: false, quota: [], load: [] },
  }))
  assert.ok(html.includes('算力与额度'), html)
  assert.ok(html.includes('无限模式：关闭'), html)
  assert.ok(html.includes('暂无可用算力资源'), html)
})

test('QuotaPanel：无限模式开启、前台预留、真实设备与 Agent 行；不泄露内部 id，不显示未识别英文状态', () => {
  const snapshot = {
    schema: 'capability-manifest/v2',
    orchestration_unlimited: true,
    quota: [
      modelWindow,
      { id: 'node-internal-123', kind: 'device', name: 'node-internal-123', state: 'active',
        max_concurrency: 2, active: 1, available: 1 },
      { id: 'sub-internal-456', kind: 'agent', name: 'sub-internal-456', state: 'queued',
        max_concurrency: 0, active: 0, available: 0 },
      { id: 'mystery-789', kind: 'model', name: '神秘来源', state: 'weird_state' },
    ],
    load: [{ resource_id: 'engine:local', max_concurrency: 4, active: 1, queued: 0, available: 2, fg_reserve: 1 }],
  }
  const html = renderToStaticMarkup(h(QuotaPanel, { snapshot, now: Date.UTC(2026, 11, 26, 12, 0, 0) }))
  assert.ok(html.includes('无限模式：开启'), html)
  assert.ok(html.includes('前台预留 1'), html)
  assert.ok(html.includes('活跃 1 / 上限 4 / 可用 2 / 排队 0'), html)
  assert.ok(html.includes('设备 1'), html)
  assert.ok(html.includes('Agent 任务 1'), html)
  assert.ok(html.includes('排队中'), html)
  assert.ok(html.includes('状态暂不可用'), html)
  for (const leaked of ['node-internal-123', 'sub-internal-456', 'weird_state']) {
    assert.equal(html.includes(leaked), false, `不应显示内部标识或英文状态：${leaked} -> ${html}`)
  }
})
