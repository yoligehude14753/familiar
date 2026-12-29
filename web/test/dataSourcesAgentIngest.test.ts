// 干什么：检验设置 › 数据源的工具读取开关、列表计数和旧 Core 兼容。
// 怎么跑（web/ 下）：bash test/run_all.sh dataSourcesAgentIngest
// 需要：web/node_modules；服务端渲染，不连 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { AgentIngestRow, DataSources, agentIngestRow, forgetScopeText, groupDataSourceRows, localizeProgressText, localizedSource, needsIngestStatus, sourceGroupKey, type IngestStatus } from '../src/pages/DataSources'
import type { Source } from '../src/lib/sources'
import { CoreCtx } from '../src/lib/core'
import type { CoreClient } from '../src/lib/client'
import { cacheKey, queryCache } from '../src/lib/jobs'
import { en } from '../src/i18n/en'

const src = (p: string) => readFileSync(join(process.cwd(), 'src', p), 'utf8')  // 从 web/ 下跑
const N = (n: number) => `N${n}`
const agent = (over: Partial<NonNullable<IngestStatus['agents']>[number]> = {}) => ({ agent: 'claude_code', name: 'Claude Code', enabled: true, found: [], files: 0, observations: {}, ...over })

test('一个工具都没开（新装、还没读到状态）：关着，写清只看会话文件、不装东西', () => {
  assert.deepEqual(agentIngestRow(null, N), { on: false, text: '只看它们自己写在硬盘上的会话文件，不装任何东西，也不改动内容。' })
  assert.deepEqual(agentIngestRow({ agents: [] }, N), { on: false, text: '只看它们自己写在硬盘上的会话文件，不装任何东西，也不改动内容。' })
  assert.equal(agentIngestRow({ agents: [agent({ enabled: false }), agent({ agent: 'codex', enabled: false })] }, N).on, false)
})

test('有工具在读：开着，小字写读几个工具、读到多少条（关掉的工具不算）', () => {
  const on = agentIngestRow({ local: true, agents: [
    agent({ observations: { session: 3, message: 2 } }),
    agent({ agent: 'codex', name: 'Codex', observations: { session: 1 } }),
    agent({ agent: 'cursor', name: 'Cursor', enabled: false, observations: { session: 9 } }),
  ] }, N)
  assert.deepEqual(on, { on: true, text: '正在读 2 个 AI 助手的会话 · 已读到 N6 条' })
  // 还没读到内容：不写「已读到 0 条」
  assert.deepEqual(agentIngestRow({ agents: [agent()] }, N), { on: true, text: '正在读 1 个 AI 助手的会话' })
})

test('列表给出逻辑工具摘要后仅用它的总数，零条有效，关闭的工具和旧的分项计数不重复算', () => {
  const status = { agents: [
    agent({ observation_count: 7, observations: { message: 6 } }),
    agent({ agent: 'cursor', observation_count: 0, observations: { session: 20 } }),
    agent({ agent: 'codex', enabled: false, observation_count: 5 }),
  ] }
  assert.deepEqual(agentIngestRow(status, N), { on: true, text: '正在读 2 个 AI 助手的会话 · 已读到 N7 条' })
})

test('仅旧列表缺字段时请求完整状态，初次加载、导览和明确不可用时都不启动第二份查询', () => {
  assert.equal(needsIngestStatus(null, false), false)
  assert.equal(needsIngestStatus({ sources: [] }, true), false)
  assert.equal(needsIngestStatus({ sources: [], agent_ingest: null }, false), false)
  assert.equal(needsIngestStatus({ sources: [], agent_ingest: { agents: [] } }, false), false)
  assert.equal(needsIngestStatus({ sources: [] }, false), true)
})

test('新 Core 单次请求带摘要；旧 Core 宽松接受参数后按缺字段补拉状态，不做拒参重试', () => {
  const ds = src('pages/DataSources.tsx')
  assert.ok(src('lib/sources.ts').includes('const LIST_PARAMS = { include_agent_ingest: true }'))
  assert.match(ds, /useQuery<SourcesPage>\('sources\.list', LIST_PARAMS, \[\], !demo\)/)
  assert.match(ds, /useEvents\(SOURCES_UPDATED, .*getRefresh\(\)\.notify\(\)/)
  assert.ok(ds.includes('createSourcesRefresh'))
  assert.ok(!ds.includes('fetchSourcesPage'))
  assert.ok(!ds.includes('bad_request'))
  assert.ok(!src('lib/core.tsx').includes('fetcher'))
  // 旧 Core 忽略未知参数、响应缺 agent_ingest 时才补拉；新 Core 给 null 也视为明确不可用。
  assert.equal(needsIngestStatus({ sources: [] }, false), true)
  assert.equal(needsIngestStatus({ sources: [], agent_ingest: null }, false), false)
})

test('没有物理来源时仍显示列表里的权威开关，不让旧状态缓存覆盖摘要或复活已禁用模块', () => {
  const core = { info: { state: 'connected' } } as unknown as CoreClient
  const list = cacheKey('sources.list', '{"include_agent_ingest":true}')
  const status = cacheKey('agents.ingest.status', '{}')
  const render = () => renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, h(DataSources)))
  try {
    queryCache.set(status, { agents: [agent({ observations: { message: 81 } })] })
    queryCache.set(list, { sources: [], agent_ingest: { agents: [agent({ observation_count: 9 })] } })
    assert.match(render(), /已读到 9 条/)
    queryCache.set(list, { sources: [], agent_ingest: null })
    const disabled = render()
    assert.doesNotMatch(disabled, /已读到 81 条/)
    assert.match(disabled, /disabled=""/)
    queryCache.set(list, { sources: [] })
    assert.match(render(), /已读到 81 条/)
  } finally {
    queryCache.delete(list)
    queryCache.delete(status)
  }
})

test('渲染出来就是一行开关：名字带「只读扫描」，关着时 aria-checked=false；状态还没读到就点不动', () => {
  const off = renderToStaticMarkup(h(AgentIngestRow, { status: { agents: [agent({ enabled: false })] }, onChange: () => {} }))
  assert.ok(off.includes('读其他 AI 助手的会话（只读扫描）'))
  assert.equal((off.match(/role="switch"/g) ?? []).length, 1)
  assert.equal((off.match(/aria-checked="false"/g) ?? []).length, 1)
  assert.ok(!off.includes('disabled=""'))
  const on = renderToStaticMarkup(h(AgentIngestRow, { status: { agents: [agent()] }, onChange: () => {} }))
  assert.equal((on.match(/aria-checked="true"/g) ?? []).length, 1)
  const loading = renderToStaticMarkup(h(AgentIngestRow, { status: null, onChange: () => {} }))
  assert.ok(loading.includes('disabled=""'))  // 没读到状态：灰着，不给按了没反应的假控件
})

test('数据源页：开关常驻，只有旧 Core 订阅额外状态，写回失败后同样重新读取', () => {
  const ds = src('pages/DataSources.tsx')
  assert.ok(ds.includes("'agents.ingest.status', {}, [], legacy"))
  assert.match(ds, /finally\s*{\s*await refreshNow\(\)\s*setIngestBusy\(false\)/)
  assert.ok(ds.includes('control_only: true'))
  assert.ok(ds.includes("'agents.ingest.enable'") && ds.includes("'agents.ingest.set'"))
  assert.ok(ds.includes('agents: \'all\''))   // 打开 = 全部工具，hooks 不传（只读扫描，不装回调）
  // 常驻：没有来源（新装一条都没有）也渲染，位置在「还没有数据源」那句空态之前
  const row = ds.indexOf('<AgentIngestRow')
  assert.ok(row > 0 && row < ds.indexOf('还没有数据源'))
})

test('同一 agent.workbuddy 由 Mac 和 Windows 同时上报：platform 被最后同步设备改写也不跳动，固定归到 AI 工具会话组', () => {
  const devices = [
    { device_id: 'mac1', name: 'MacBook', platform: 'macos', observations: 3, read_enabled: true },
    { device_id: 'win1', name: 'll', platform: 'windows', observations: 5, read_enabled: true },
  ]
  const workbuddy = (platform: string, devs = devices): Source => ({
    source: 'agent.workbuddy', platform, origin: 'agent_runtime:agent.workbuddy', label: 'WorkBuddy 会话',
    state: 'idle', permission: 'not_required', read_enabled: true, last_synced_at: null,
    items_count: 0, observations: 8, pending: 0, error: null, progress: null, devices: devs,
  })
  // Core 的 source.platform 可能因最后同步的是 Mac 还是 Windows 而变；devices 里的平台不变，分组就必须一样。
  assert.equal(sourceGroupKey(workbuddy('macos')), 'agents')
  assert.equal(sourceGroupKey(workbuddy('windows')), 'agents')
  const fromMac = groupDataSourceRows([workbuddy('macos')])
  const fromWin = groupDataSourceRows([workbuddy('windows', [...devices].reverse())])
  assert.deepEqual(fromMac.map((g) => [g.key, g.label, g.items.map((x) => x.source)]), [['agents', 'AI 工具会话', ['agent.workbuddy']]])
  assert.deepEqual(fromWin.map((g) => [g.key, g.label, g.items.map((x) => x.source)]), fromMac.map((g) => [g.key, g.label, g.items.map((x) => x.source)]))
  // 单平台 AI 助手仍按那台设备的平台分组；没设备时退回 Core 给的 platform；非 agent 来源不受影响。
  const macOnly = { ...workbuddy('macos', [devices[0]]) }
  assert.equal(sourceGroupKey(macOnly), 'macos')
  assert.equal(sourceGroupKey(workbuddy('', [{ ...devices[0], platform: 'windows' }])), 'windows')
  assert.equal(sourceGroupKey({ ...workbuddy('macos'), source: 'mac.fs' }), 'macos')
})

test('数据源页渲染：跨端 WorkBuddy 只在 AI 工具会话组，设备行标出各自平台（ll · Windows 电脑）', () => {
  const core = { info: { state: 'connected' } } as unknown as CoreClient
  const list = cacheKey('sources.list', '{"include_agent_ingest":true}')
  const source = (platform: string): Source => ({
    source: 'agent.workbuddy', platform, origin: 'agent_runtime:agent.workbuddy', label: 'WorkBuddy 会话',
    state: 'idle', permission: 'not_required', read_enabled: true, last_synced_at: null,
    items_count: 0, observations: 8, pending: 0, error: null, progress: null,
    devices: [
      { device_id: 'mac1', name: 'MacBook', platform: 'macos', observations: 3, read_enabled: true },
      { device_id: 'win1', name: 'll', platform: 'windows', observations: 5, read_enabled: true },
    ],
  })
  const render = () => renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, h(DataSources)))
  try {
    for (const platform of ['macos', 'windows']) {
      queryCache.set(list, { sources: [source(platform)], agent_ingest: { agents: [agent({ agent: 'workbuddy', name: 'WorkBuddy', observation_count: 8 })] } })
      const html = render()
      assert.deepEqual([...html.matchAll(/<h2 class="t-section">([^<]*)<\/h2>/g)].map((m) => m[1]), ['AI 工具会话'])
      assert.ok(html.includes('WorkBuddy 会话'))
      assert.ok(html.includes('MacBook · Mac'))
      assert.ok(html.includes('ll · Windows 电脑'))
    }
  } finally {
    queryCache.delete(list)
  }
})

test('WorkBuddy 和 OpenClaw 同名无时间的登记保留独立开关，短标识不受顺序影响', () => {
  const core = { info: { state: 'connected' } } as unknown as CoreClient
  const list = cacheKey('sources.list', '{"include_agent_ingest":true}')
  const devices = ['win-alpha-1abc', 'win-bravo-2abc', 'win-charlie-3abc'].map((device_id, i) => ({
    device_id, name: 'LL', platform: 'windows', observations: 0, last_at: null, read_enabled: i !== 1,
  }))
  function render(source: string, rows = devices) {
    queryCache.set(list, { sources: [{ source, label: '会话', platform: 'windows', state: 'idle', read_enabled: true,
      devices: rows.map(d => ({ ...d, progress_text: source === 'agent.workbuddy' ? '已读 89 个会话' : '已读 5 个会话' })) }], agent_ingest: null })
    return renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, h(DataSources)))
  }
  try {
    for (const source of ['agent.workbuddy', 'agent.openclaw']) {
      for (const rows of [devices, [...devices].reverse()]) {
        const html = render(source, rows)
        assert.equal((html.match(/class="set-row ds-row ds-device"/g) ?? []).length, 3)
        for (const d of rows) {
          const label = 'LL · #' + d.device_id.slice(-4)
          assert.ok(html.includes(label + ' · Windows 电脑'))
          assert.ok(html.includes('aria-label="读取：' + label + ' 上的会话"'))
          assert.ok(!html.includes(d.device_id))
        }
        assert.doesNotMatch(html, /更新于/)
      }
      const unnamed = devices.map(d => ({ ...d, name: '', device_id: d.device_id + 'same' }))
      const collisions = render(source, unnamed)
      assert.deepEqual([...collisions.matchAll(/未命名设备 · #(\d+) · Windows 电脑/g)].map(m => m[1]), ['1', '2', '3'])
    }
    assert.doesNotMatch(render('agent.codex'), /LL · #/)
  } finally {
    queryCache.delete(list)
  }
})

test('同名设备行显示各自更新时间，整源删除确认明确设备数和内容总数', () => {
  const core = { info: { state: 'connected' } } as unknown as CoreClient
  const list = cacheKey('sources.list', '{"include_agent_ingest":true}')
  const devices = [
    { device_id: 'phone-new', name: 'Xiaomi 2312DRA50C', platform: 'android', observations: 14, last_at: 1_767_225_600, read_enabled: true },
    { device_id: 'phone-old-1', name: 'Xiaomi 2312DRA50C', platform: 'android', observations: 103, last_at: 1_764_633_600, read_enabled: true },
    { device_id: 'phone-old-2', name: 'Xiaomi 2312DRA50C', platform: 'android', observations: 92, last_at: 1_762_041_600, read_enabled: true },
    { device_id: 'phone-hook-only', name: '旧设备', platform: 'android', observations: 0, last_at: null, read_enabled: false },
  ]
  const source: Source = {
    source: 'android.notifications', platform: 'android', origin: 'device:android.notifications', label: '手机通知',
    state: 'idle', permission: 'granted', read_enabled: true, last_synced_at: null,
    items_count: 209, observations: 209, pending: 0, error: null, progress: null, devices,
  }
  const render = () => renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, h(DataSources)))
  try {
    queryCache.set(list, { sources: [source], agent_ingest: null })
    const html = render()
    assert.equal((html.match(/Xiaomi 2312DRA50C · 手机/g) ?? []).length, 3)
    assert.equal((html.match(/更新于/g) ?? []).length, 3)
  } finally {
    queryCache.delete(list)
  }

  const scope = forgetScopeText(source, String)
  assert.equal(scope, '将删除这个来源在 3 台设备上读到的 209 条内容，以及只从这里得出的记忆。删了找不回来。在别处也看到过的记忆会留着。删除后仍会继续读取新内容。')
  assert.doesNotMatch(scope, /请先关掉|「读取」/)
  assert.equal(forgetScopeText({ ...source, devices: [], read_enabled: false }, String),
    '将删除从这个来源读到的 209 条内容，以及只从这里得出的记忆。删了找不回来。在别处也看到过的记忆会留着。')
  assert.doesNotMatch(forgetScopeText({ ...source, devices: devices.map((d) => ({ ...d, read_enabled: false })) }, String), /继续读取新内容/)
})

test('英文 locale：分组 / 平台标签 / 删除提示都有英文资源，英文标点不泄露全角', () => {
  assert.equal(en['AI 工具会话'], 'AI tool sessions')
  assert.equal(en['Windows 电脑'], 'Windows PC')
  assert.equal(en['这台电脑上的 Familiar'], 'Familiar on this computer')
  assert.equal(en['手机'], 'Phone')
  assert.equal(en['。@@sep'], '. ')
  assert.equal(en['（'], ' (')
  assert.equal(en['）'], ')')
  const keys = [
    'AI 工具会话', 'Windows 电脑', '这台电脑上的 Familiar', '手机', '已删除',
    '另有 {0} 条在别处也看到过，留着了', '已删除，连同只从这里得出的 {0} 条记忆',
  ]
  for (const k of keys) assert.doesNotMatch(en[k], /[\u4e00-\u9fff]/, k)
  const ds = src('pages/DataSources.tsx')
  assert.ok(ds.includes("macos: 'Mac'"), 'Mac 是中英共用字面量')
  assert.ok(ds.includes("t('AI 工具会话')") && ds.includes("t('Windows 电脑')"), '分组与平台标签走 t()')
  assert.ok(ds.includes("t('。@@sep')"), '删除提示按语言选英文句点分隔')
})

test('英文进度单复数：Read 1 sessions 按 @@one 变 Read 1 session，复数保持 Read {0} sessions', () => {
  const fmt = (key: string, n: string) => (en[key] ?? key).replace('{0}', n)
  assert.equal(en['{0} 个会话@@one'], '{0} session')
  assert.equal(en['{0} 个会话'], '{0} sessions')
  assert.equal(localizeProgressText('Read 1 sessions, back to Jan 2, 2026', 'en', fmt), 'Read 1 session, back to Jan 2, 2026')
  assert.equal(localizeProgressText('Reading from newest to oldest: 1 sessions so far, back to Jan 2, 2026', 'en', fmt),
    'Reading from newest to oldest: 1 session so far, back to Jan 2, 2026')
  assert.equal(localizeProgressText('Read 2 sessions, back to Jan 2, 2026', 'en', fmt), 'Read 2 sessions, back to Jan 2, 2026')
  assert.equal(localizeProgressText('Read 1,204 sessions, back to Jan 2, 2026', 'en', fmt), 'Read 1,204 sessions, back to Jan 2, 2026')
  assert.equal(localizeProgressText('Read 1,001 sessions, back to Jan 2, 2026', 'en', fmt), 'Read 1,001 sessions, back to Jan 2, 2026')
  assert.equal(localizeProgressText('已读 1 个会话，最早到 2026年1月2日', 'zh', fmt), '已读 1 个会话，最早到 2026年1月2日')
  // 来源行与每台设备行都走同一套单复数修正
  const src = (text: string): Source => ({
    source: 'agent.codex', platform: 'macos', state: 'idle', permission: 'not_required', read_enabled: true, last_synced_at: null,
    progress_text: text, observations: 1, pending: 0, error: null, progress: null,
    devices: [
      { device_id: 'm1', name: 'MacBook', observations: 1, read_enabled: true, progress_text: 'Read 1 sessions, back to Jan 2, 2026' },
      { device_id: 'm2', name: 'iMac', observations: 3, read_enabled: true, progress_text: 'Read 3 sessions, back to Jan 2, 2026' },
    ],
  })
  const fixed = localizedSource(src('Read 1 sessions, back to Jan 2, 2026'), 'en', fmt)
  assert.equal(fixed.progress_text, 'Read 1 session, back to Jan 2, 2026')
  assert.deepEqual(fixed.devices?.map((d) => d.progress_text), ['Read 1 session, back to Jan 2, 2026', 'Read 3 sessions, back to Jan 2, 2026'])
  assert.equal(localizedSource(src('Read 1 sessions'), 'zh', fmt).progress_text, 'Read 1 sessions')
})
