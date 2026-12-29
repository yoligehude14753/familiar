// 干什么：Wave 1-C 本地模型接入 UX——五种引擎名、新版精确 verify_and_use 接入与进度、tools 能力失败的可操作提示、
//   启动引擎带 engine_id；状态机从 running 进度走到 ready/failed 终态，绝不停在「正在接上…」。
// 怎么跑（web/ 下）：bash test/run_all.sh wave1cModelConnect
import './focus-stub'
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { CoreCtx } from '../src/lib/core'
import { EngineList, engineVerifyRequest, startEngine } from '../src/components/NoModelEntry'
import { RecoveryPanel } from '../src/components/ModelRecovery'
import { engineConnectMode, engineLabel, type Engine } from '../src/lib/engineSetup'
import {
  pendingRecoveryOutcome, reasonText, recoverModels, recoverySummary, targetVerifyRequest,
} from '../src/lib/modelRecovery'

const eng = (o: Partial<Engine> = {}): Engine => ({
  kind: 'ollama', name: 'Ollama', base_url: 'http://127.0.0.1:11434/v1', where: 'local', host: '127.0.0.1', state: 'running',
  models: ['qwen3'], model: 'qwen3', registered: false, source_id: null, n_ctx: null, note: '', ...o,
})
const core: any = { info: { state: 'connected' }, request: async () => ({}) }
const render = (list: Engine[], view: any) => renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, h(EngineList, { engines: list, view })))
const renderPanel = (view: any) => renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, h(RecoveryPanel, { view })))
const preciseView = {
  usable: false, chat_state: 'blocked', order_rev: 3, active_id: null, preferred_id: null,
  recovery: { version: 2, state: 'idle', recommended_action: 'inspect_local' }, sources: [],
} as any

test('五种本地引擎显示名：Strata / llama.cpp / Ollama / vLLM / SGLang', () => {
  const kinds: [string, string][] = [['strata', 'Strata'], ['llamacpp', 'llama.cpp'], ['ollama', 'Ollama'], ['vllm', 'vLLM'], ['sglang', 'SGLang']]
  for (const [kind, label] of kinds) {
    assert.equal(engineLabel(eng({ kind, name: '', where: 'local' })), `${label} · 本机`)
    assert.equal(engineLabel(eng({ kind, name: label, where: 'lan', host: '192.168.1.9' })), `${label} · 192.168.1.9`)
  }
})

test('连接动作：新版精确恢复下运行中引擎走 verify_and_use（即使 actions 仍是兼容的 adopt），旧 Core 保留 adopt', () => {
  const running = eng({ kind: 'vllm', name: 'vLLM', engine_id: 'e1', chat_capable: true, actions: ['adopt'], model: 'qwen3' })
  assert.equal(engineConnectMode(running, preciseView), 'verify_and_use')
  const lan = eng({ ...running, where: 'lan', host: '192.168.1.9', base_url: 'http://192.168.1.9:8000/v1' })
  assert.equal(engineConnectMode(lan, preciseView), 'adopt', '局域网引擎保持显式 adopt，不能走只认本机实例的 verify_and_use')
  assert.equal(engineConnectMode(running, { usable: false, sources: [] }), 'adopt', '旧 Core 没有精确恢复契约才走兼容 adopt')
  assert.equal(engineConnectMode({ ...running, actions: ['verify_and_use'] }, preciseView), 'verify_and_use')
  assert.equal(engineConnectMode({ ...running, state: 'stopped', actions: ['start_and_use'], chat_capable: null }, preciseView), 'start_and_use')
  assert.equal(engineConnectMode({ ...running, state: 'stopped', actions: ['start'] }, preciseView), 'start')
  assert.equal(engineConnectMode({ ...running, actions: ['wait'] }, preciseView), null)
  assert.equal(engineConnectMode({ ...running, actions: undefined, state: 'stopped', auto_start: true }, preciseView), 'start')
})

test('运行中引擎点接入：渲染「接入并使用」并走 verify_and_use 请求形状', () => {
  const running = eng({ kind: 'vllm', name: 'vLLM', engine_id: 'e1', chat_capable: true, actions: ['adopt'], model: 'qwen3', base_url: 'http://127.0.0.1:8000/v1' })
  const html = render([running], preciseView)
  assert.ok(html.includes('接入并使用'), html)
  assert.ok(!html.includes('>接上</button>'), '新版不再显示同步 models.adopt 的「接上」按钮')
  const lan = eng({ ...running, where: 'lan', host: '192.168.1.9', base_url: 'http://192.168.1.9:8000/v1' })
  assert.equal(engineConnectMode(lan, preciseView), 'adopt', '局域网引擎保持显式 adopt，不走只认本机实例的 verify_and_use')
  const lanHtml = render([lan], preciseView)
  assert.ok(lanHtml.includes('接入并使用'), lanHtml)
  assert.ok(!lanHtml.includes('>接上</button>'), '按钮文案统一为「接入并使用」')
  assert.deepEqual(targetVerifyRequest({ engineId: 'e1', model: 'qwen3', rev: 3 }), { action: 'verify_and_use', engine_id: 'e1', model: 'qwen3', rev: 3 })
})

test('恢复操作进行中显示实时阶段（不是「正在接上…」）；server 终态后不再等待', () => {
  const running = eng({ kind: 'vllm', name: 'vLLM', engine_id: 'e1', chat_capable: true, actions: ['adopt'], model: 'qwen3' })
  const view = { ...preciseView, recovery: { version: 2, state: 'running', stage: 'saving', operation_id: 'op1', engine_id: 'e1', recommended_action: 'wait' } }
  const html = render([running], view)
  assert.ok(html.includes('正在保存并接入来源'), html)
  assert.ok(!html.includes('正在接上…'), html)
  const pending = { operationId: 'op1', action: 'verify_and_use', engineId: 'e1' }
  const runningOut = pendingRecoveryOutcome(view, pending)!
  assert.equal(runningOut.waiting, true)
  assert.equal(runningOut.kind, 'running')

  const readyView = { ...preciseView, chat_state: 'ready', recovery: { version: 2, state: 'ready', stage: 'done', operation_id: 'op1', engine_id: 'e1', recommended_action: 'none' } }
  const readyOut = pendingRecoveryOutcome(readyView, pending)!
  assert.equal(readyOut.waiting, false)
  assert.equal(readyOut.kind, 'ready')
  assert.equal(readyOut.done, true)
  assert.equal(readyOut.clear, true)

  const failedView = { ...preciseView, recovery: { version: 2, state: 'failed', stage: 'verifying', operation_id: 'op1', engine_id: 'e1', reason_code: 'verify_failed', recommended_action: 'retry' } }
  const failedOut = pendingRecoveryOutcome(failedView, pending)!
  assert.equal(failedOut.waiting, false, '终态不锁「等待中」')
  assert.equal(failedOut.clear, true)
  assert.equal(failedOut.kind, 'failed')
})

test('models.recover 返回 tools 能力失败：说明模型缺少工具调用并给出换模型 / 引擎的下一步', async () => {
  const base = '这个模型没有按要求调用工具，Familiar 的很多功能用不了'
  const c: any = {
    request: async () => ({
      ok: false, state: 'failed', stage: 'verifying', reason_code: 'unsupported',
      test: { ok: false, error: base, checks: [{ id: 'tools', ok: false, required: true, error: base }] },
    }),
  }
  const out = await recoverModels(c, { action: 'verify_and_use', engine_id: 'e1', model: 'qwen3', rev: 1 })
  assert.equal(out.kind, 'failed')
  assert.equal(out.ok, false)
  assert.match(out.message, /工具调用/)
  assert.match(out.message, /换一个/)
  assert.match(out.message, /模型或引擎/)
  assert.match(reasonText('unsupported'), /工具调用/)

  const outcome = pendingRecoveryOutcome(
    { chat_state: 'blocked', recovery: { version: 2, state: 'failed', stage: 'verifying', operation_id: 'op1', reason_code: 'unsupported' } },
    { operationId: 'op1', action: 'verify_and_use', engineId: 'e1' },
  )!
  assert.equal(outcome.kind, 'failed')
  assert.equal(outcome.waiting, false, 'tools 失败是终态，绝不停在连接中')
  assert.match(outcome.message, /工具调用/)
  assert.match(outcome.message, /换一个/)
  const sum = recoverySummary({ chat_state: 'blocked', recovery: { version: 2, state: 'failed', reason_code: 'unsupported' } } as any)!
  assert.match(sum.detail, /工具调用/)
  assert.match(sum.detail, /换一个/)
})

test('tools_unsupported：reason_code 与 recovery.error 都给出可执行的工具调用说明，不退回通用失败文案', () => {
  assert.match(reasonText('tools_unsupported'), /工具调用/)
  assert.match(reasonText('tools_unsupported'), /不能作为主力模型/)
  assert.match(reasonText('tools_unsupported'), /换一个支持工具调用的模型或引擎/)

  const coreErr = '这个模型没有按要求调用工具（不支持原生 tools）：Familiar 的很多功能用不了，不能作为主力模型；请换一个支持工具调用的模型。'
  const baseView = {
    usable: false, chat_state: 'blocked', order_rev: 5, sources: [],
    recovery: { version: 2, state: 'failed', stage: 'verifying', operation_id: 'op1', recommended_action: 'retry', reason_code: 'tools_unsupported' },
  } as any
  const withErr = { ...baseView, recovery: { ...baseView.recovery, error: coreErr } }

  const outWithErr = pendingRecoveryOutcome(withErr, { operationId: 'op1', action: 'verify_and_use' })!
  assert.equal(outWithErr.kind, 'failed')
  assert.equal(outWithErr.message, coreErr)
  assert.equal(recoverySummary(withErr)!.detail, coreErr)
  const htmlWithErr = renderPanel(withErr)
  assert.ok(htmlWithErr.includes('工具调用'), htmlWithErr)
  assert.ok(htmlWithErr.includes('不能作为主力模型'), htmlWithErr)
  assert.ok(!htmlWithErr.includes('恢复没有成功，请查看原因后重试。'), '有 Core 的可执行原因时不能退回通用失败文案')

  const outNoErr = pendingRecoveryOutcome(baseView, { operationId: 'op1', action: 'verify_and_use' })!
  assert.equal(outNoErr.kind, 'failed')
  assert.match(outNoErr.message, /工具调用/)
  assert.match(outNoErr.message, /不能作为主力模型/)
  assert.match(outNoErr.message, /换一个支持工具调用的模型或引擎/)
  const sumNoErr = recoverySummary(baseView)!
  assert.match(sumNoErr.detail, /工具调用/)
  assert.match(sumNoErr.detail, /不能作为主力模型/)
  const htmlNoErr = renderPanel(baseView)
  assert.ok(htmlNoErr.includes('工具调用'), htmlNoErr)
  assert.ok(htmlNoErr.includes('不能作为主力模型'), htmlNoErr)
  assert.ok(!htmlNoErr.includes('恢复没有成功，请查看原因后重试。'), 'tools_unsupported 不能显示通用失败文案')
})

test('已登记局域网来源验证只报 source_id，不带本机 engine_id；未登记局域网保持 adopt', () => {
  const lanRegistered = eng({
    where: 'lan', host: '192.168.1.9', base_url: 'http://192.168.1.9:8000/v1',
    engine_id: 'e:lan:vllm:192.168.1.9:8000', source_id: 's_lan', model: 'qwen3',
    registered: true, chat_capable: true, actions: ['verify_and_use'],
  })
  assert.equal(engineConnectMode(lanRegistered, preciseView), 'verify_and_use')
  const req = engineVerifyRequest(lanRegistered, preciseView)!
  assert.deepEqual(req, { action: 'verify_and_use', source_id: 's_lan', rev: 3 })
  assert.equal('engine_id' in req, false, '已登记局域网来源验证不能带只认本机实例的 engine_id')
  assert.ok(render([lanRegistered], preciseView).includes('验证并使用'))

  const local = eng({ kind: 'vllm', name: 'vLLM', engine_id: 'e_local', chat_capable: true, actions: ['adopt'], model: 'qwen3' })
  assert.deepEqual(engineVerifyRequest(local, preciseView), { action: 'verify_and_use', engine_id: 'e_local', model: 'qwen3', rev: 3 })

  const lanUnregistered = eng({
    where: 'lan', host: '192.168.1.9', base_url: 'http://192.168.1.9:8000/v1',
    engine_id: 'e:lan:vllm:192.168.1.9:8000', source_id: null, model: 'qwen3',
    registered: false, chat_capable: true, actions: ['adopt'],
  })
  assert.equal(engineConnectMode(lanUnregistered, preciseView), 'adopt', '未登记局域网引擎保持 models.adopt')
})

test('启动引擎：新版精确恢复带 engine_id；旧 Core / 无精确恢复 / 没有 engine_id 只报 kind', async () => {
  const calls: unknown[][] = []
  const c: any = { request: async (m: string, p: unknown, t: number) => { calls.push([m, p, t]); return { ok: true, starting: true } } }
  const e = eng({ kind: 'vllm', name: 'vLLM', state: 'stopped', engine_id: 'e_9', models: [], model: null, actions: ['start'] })
  assert.equal(await startEngine(c, e, preciseView), '')
  assert.deepEqual(calls.at(-1), ['models.engine_start', { kind: 'vllm', engine_id: 'e_9' }, 120_000])
  const oldView = { usable: false, chat_state: 'blocked', recovery: { version: 1, state: 'idle' }, sources: [] } as any
  assert.equal(await startEngine(c, e, oldView), '')
  assert.deepEqual(calls.at(-1), ['models.engine_start', { kind: 'vllm' }, 120_000], '旧 Core 严格 schema 不收 engine_id')
  assert.equal(await startEngine(c, e), '')
  assert.deepEqual(calls.at(-1), ['models.engine_start', { kind: 'vllm' }, 120_000])
  const preciseFlag = { usable: false, chat_state: 'blocked', recovery: { version: 1, state: 'idle', precise_targets: true }, sources: [] } as any
  assert.equal(await startEngine(c, e, preciseFlag), '')
  assert.deepEqual(calls.at(-1), ['models.engine_start', { kind: 'vllm', engine_id: 'e_9' }, 120_000], 'precise_targets 也代表 Core 认识 engine_id')
  const old = eng({ kind: 'ollama', state: 'stopped', models: [], model: null })
  assert.equal(await startEngine(c, old, preciseView), '')
  assert.deepEqual(calls.at(-1), ['models.engine_start', { kind: 'ollama' }, 120_000])
})
