// 本机引擎从发现、启动到安装失败的界面回归。
// 在 web 目录运行 npx vitest run test/localEngineR9.spec.ts。
// 依赖 React 服务端渲染与项目的浏览器环境桩，不连接用户的模型。
import './focus-stub'
import './env-stub'
import './dom-stub'
import './purify-stub'
import { expect, test } from 'vitest'
import { createElement as h, type ReactElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { CoreCtx } from '../src/lib/core'
import { EngineRows, ErrRow, shareTodayCap, shareTodayLeft, type Source } from '../src/pages/Models'
import { EngineInstall, EngineList } from '../src/components/NoModelEntry'
import { RecoveryPanel } from '../src/components/ModelRecovery'
import {
  engineStatus, localEngineToConnect, failureView, installEngineRows, installInFocus, installMessage, installPlanLine,
  type Engine, type EnginePlan, type InstallProgress,
} from '../src/lib/engineSetup'
import type { ModelRecoveryView } from '../src/lib/modelRecovery'

const core: any = { info: { state: 'connected' }, request: async () => ({}) }
const render = (child: ReactElement) => renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, child))
const stopped: Engine = {
  kind: 'llamacpp', name: 'llama.cpp', host: '127.0.0.1', where: 'local', engine_id: 'local-1',
  state: 'stopped', model: null, models: [], registered: false, source_id: null, n_ctx: null,
  base_url: '', note: '已安装，未启动', actions: ['start_and_use'], start_error: '上一次启动失败',
}
const plan: EnginePlan = {
  ok: true, model: 'qwen-iq3s', label: 'Qwen3.8-Flash-Next IQ3_S',
  download_gb: 94, minutes: 102, disk_need_gb: 99, vram_gb: 32, vram_used_gb: 30.2,
  vram_free_gb: 1.2, vram_need_gb: 9.1, text: '装 Strata 和 Qwen3.8-Flash-Next IQ3_S，下载约 94 GB。',
}
const view: ModelRecoveryView = { chat_state: 'blocked', order_rev: 4, sources: [], recovery: { version: 2, state: 'idle' } }
const panel = (v: ModelRecoveryView, rows: Engine[] = [], installFocused = false) =>
  render(h(RecoveryPanel, { view: v, visibleEngines: rows, installFocused }))
const engines = (v: ModelRecoveryView, rows: Engine[]) => render(h(EngineList, { engines: rows, view: v }))
const card = (v: ModelRecoveryView, known: EnginePlan) => render(h(EngineInstall, { known, view: v, onDone() {} }))

test.each([['starting', '正在启动引擎'], ['verifying', '正在验证模型']])('发现快照落后时只显示一次 %s', (stage, label) => {
  const v = { ...view, recovery: { version: 2, operation_id: 'o', action: 'start_and_use', state: 'running', stage, engine_id: 'local-1' } }
  const html = panel(v, [stopped]) + engines(v, [stopped])
  expect(html.split(label)).toHaveLength(2)
  expect(html).not.toMatch(/已安装，未启动|启动并使用|上一次启动失败|正在等待服务器|正在处理/)
  expect(panel(v, [{ ...stopped, engine_id: 'other' }]).split(label)).toHaveLength(2)
  expect(engines(v, [{ ...stopped, engine_id: 'other' }])).toContain('已安装，未启动')
})

test('来源已就绪但引擎已停止时，显示启动按钮，不标为正在使用', () => {
  const v = { ...view, chat_state: 'ready', active_id: 's1', sources: [{ id: 's1', model: 'Qwen', availability: 'ready' }],
    recovery: { version: 2, operation_id: 'o', state: 'ready', engine_id: 'local-1', source_id: 's1', recommended_action: 'none' } }
  const row = engines(v, [stopped])
  expect(row).toContain('已安装，未启动')
  expect(row).toMatch(/<button\b(?![^>]*\bdisabled\b)[^>]*>启动并使用<\/button>/)
  expect(row).not.toMatch(/正在使用|chip ok/)
  expect(panel(v, [stopped]) + row).not.toContain('让 mili 帮我配模型')
  expect(panel({ ...v, needs_paid_confirmation: true })).toContain('不改用付费来源')
  expect(panel({ ...v, active_id: null, chat_state: 'blocked' })).toContain('让 mili 帮我配模型')
})

test('资源不足与过时的显存警告都不能覆盖下载量、磁盘和显存的实际含义', () => {
  for (const busy of [plan, { ...plan, vram_busy: true, vram_warning: '需 94 GB 显存', text: '需 94 GB 显存' }]) {
    const html = card(view, busy)
    for (const value of ['下载约 94 GB', '磁盘需 99 GB', '空闲 1.2 GB', '预计需 9.1 GB', '显存当前被占用', '102 分钟']) expect(html).toContain(value)
    expect(html.split(plan.label!)).toHaveLength(2)
    expect(html).not.toMatch(/硬件够用|94 GB 显存/)
  }
  expect(installPlanLine({ ...plan, vram_free_gb: 9.1 })).toBe(plan.text)
  expect(installMessage('开始下载模型 Qwen3.8-Flash-Next IQ3_S')).toContain('IQ3_S')
})

test.each(['running', 'cancelled', 'retry', 'network'])('安装接管后清除旧确认和无型号选项 %s', (state) => {
  const running = state === 'running' || state === 'retry'
  const actual: InstallProgress = { step: 'terminal', state: running ? 'running' : 'failed', stage: 'download',
    text: '正在获取引擎版本清单和安装包', fail_code: running ? null : state === 'network' ? 'network' : 'cancelled',
    error: running ? null : '获取引擎版本清单超时。', fail_text: '请检查网络连接后重试。' }
  const known = { ...plan, progress: actual }
  const v = { ...view, recovery: { version: 2, state: 'awaiting_confirmation', stage: 'awaiting_confirmation',
    choices: [{ action: 'start_and_use', engine_id: 'local-1' }] } }
  const focus = installInFocus(known, v)
  const rows = installEngineRows([stopped], focus)
  const html = panel(v, rows, focus) + engines(v, rows) + card(v, known)
  expect(html).not.toMatch(/检查完成|确认下一步|启动并使用|已安装，未启动|确认安装并使用/)
  expect(html).toContain(running ? '取消安装' : '重试安装')
  if (state === 'cancelled') expect(html.split('已取消安装')).toHaveLength(2)
  if (state === 'network') {
    expect(html.split('获取引擎版本清单超时')).toHaveLength(2)
    expect(html.split('请检查网络连接后重试')).toHaveLength(2)
    expect(card({ ...v, recovery: { version: 2, state: 'running', action: 'install_and_use' } }, known)).toContain('安装没成功')
  }
})

test('旧安装记录不会带出变量、地址、重复错误或错误的脚本归因', () => {
  const error = '安装脚本卡住，改 STRATA_FEED=https://example.invalid/releases/download 后重试'
  const progress: InstallProgress = { state: 'failed', step: 'terminal', fail_code: 'network', text: error, error, fail_text: '请检查网络连接后重试。' }
  const v = { ...view, recovery: { version: 2, state: 'failed', stage: 'installing', action: 'install_and_use', error } }
  const html = panel(v) + card(v, { ...plan, progress })
  expect(html).not.toMatch(/STRATA_FEED|脚本卡住|https?:|example.invalid|查看详情/)
  expect(failureView({ ...progress, error: progress.fail_text }).detail).toBeNull()
  expect(failureView({ ...progress, error: 'https://example.invalid', fail_text: '改 STRATA_DATA_DIR' })).toEqual({ line: '下载没完成。', detail: null })
})

test('安装后的多型号选择仍能显示，不被历史失败记录遮住', () => {
  const v = { ...view, recovery: { version: 2, state: 'failed', action: 'install_and_use', stage: 'verifying',
    choices: [{ action: 'verify_and_use', engine_id: 'local-1', model: 'Qwen' }] } }
  const focus = installInFocus({ ...plan, progress: { state: 'failed', step: 'model', text: '' } }, v)
  expect(focus).toBe(false)
  expect(panel(v, [], focus)).toContain('验证并使用 · Qwen')
})

test('无法安装引擎时标明受影响的 Agent Computer', () => {
  const html = card(view, { ok: false, fail_code: 'os_version', reason: '系统版本太低' })
  expect(html).toContain('Agent Computer 无法安装这个引擎')
  expect(html).toContain('系统版本太低')
})

test('Mac 内存低于实测档位时保留选择，隐藏命令行用法', () => {
  const mac: EnginePlan = { ok: false, platform: 'macos-arm64', mem_gb: 24, fail_code: 'memory_untested',
    reason: '这台 Mac 有 24 GB 统一内存', fail_text: '命令行：install_engine.sh --allow-untested' }
  const html = card(view, mac)
  expect(html).toContain('24 GB')
  expect(html).toContain('仍然安装')
  expect(html).not.toMatch(/装不了|install_engine|allow-untested/)
  const failed = { ...view, recovery: { version: 2, state: 'failed', stage: 'planning', action: 'install_and_use', reason_code: 'disk' } }
  const after = panel(failed, [], installInFocus(mac, failed)) + card(failed, mac)
  expect(after).not.toContain('恢复没有成功')
  expect(after.split('磁盘空间不够')).toHaveLength(2)
})

const runningVllm: Engine = { ...stopped, name: 'vLLM', kind: 'vllm', engine_id: 'e:vllm:127.0.0.1:8000',
  state: 'running', model: 'mistral-5-nano', models: ['mistral-5-nano'], start_error: null, chat_capable: true,
  base_url: 'http://127.0.0.1:8000/v1', actions: ['verify_and_use'] }

test('空库优先接入运行中的本机模型，保留多型号和付费确认', () => {
  const empty = { ...view, chat_reason: 'no_source' }
  const rows = installEngineRows([stopped, runningVllm], false)
  expect(localEngineToConnect(rows, empty)).toBe(runningVllm)
  expect(panel(empty, rows)).toBe('')
  const html = engines(empty, rows)
  expect(html).toContain('mistral-5-nano')
  expect(html).toMatch(/class="btn primary sm"[^>]*>接入并使用/)
  expect(html.indexOf('接入并使用')).toBeLessThan(html.indexOf('启动并使用'))
  expect(panel(empty, [{ ...runningVllm, models: ['A', 'B'] }])).toContain('选择其他型号')
  expect(panel({ ...empty, needs_paid_confirmation: true }, rows)).toContain('不改用付费来源')
  for (const row of [{ ...runningVllm, where: 'lan' as const }, stopped, { ...runningVllm, chat_capable: false },
    { ...runningVllm, actions: [] }, { ...runningVllm, engine_id: undefined }]) {
    expect(localEngineToConnect([row], empty)).toBeUndefined()
  }
  expect(engineStatus({ ...runningVllm, state: 'internal_pending' as Engine['state'] }).label).toBe('暂时无法确认引擎状态')
})

test('旧版密钥错误只有一行可读提示，自检不显示异常、路径或配置项', () => {
  const error = 'API key 不对或已失效，请检查后重新填写。'
  const raw = 'LLMError: 所有模型/provider 均失败：HTTP 401: {"error":"Incorrect API key provided: sk-example"}'
  const html = render(h(ErrRow, { result: { ok: false, checks: [], error_kind: 'auth', error, error_detail: raw } }))
  expect(html.split(error)).toHaveLength(2)
  expect(html).not.toMatch(/LLMError|HTTP|Incorrect|sk-example|provider/)
  for (const detail of [raw, 'Expecting value: line 1 column 1 (char 0)', 'Incorrect API key provided: sk-example',
    '让 Ollama 卸载模型没成功（ConnectError）', '引擎不接受 max_tokens=128', 'PAM_CONTEXT_TIER', '/Users/demo/a.log']) {
    const checks = [{ id: 'context' as const, ok: false, ms: 4, detail }]
    expect(render(h(EngineRows, { res: { ok: false, checks } }))).not.toContain(detail)
    expect(render(h(ErrRow, { result: { ok: false, error_kind: 'auth', checks: [], error: detail } }))).not.toContain(detail)
  }
})

test('旧共享记录缺少剩余额度时分别计算账号和设备限额，保留真实零值', () => {
  const s: Source = { id: 'share', kind: 'share', enabled: true, in_use: false, cooling: false, model: '', name: 'A',
    today_cap: 1000, usage: { today: 400 } }
  expect(shareTodayLeft(s)).toBe(600)
  expect(shareTodayLeft({ ...s, today_left: 0 })).toBe(0)
  expect(shareTodayLeft({ ...s, usage: { today: 1001 } })).toBe(0)
  expect(shareTodayLeft({ ...s, usage: {} })).toBeNull()
  const both = { ...s, today_cap: null, limits: { daily_tokens: 5000, per_device_daily_tokens: 1000 },
    usage: { today: 2000 }, device_usage: { today: 500 } }
  expect(shareTodayCap(both)).toBe(1000)
  expect(shareTodayLeft(both)).toBe(500)
})
