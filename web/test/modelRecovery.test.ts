// RC6 统一模型恢复（lib/modelRecovery.ts）：只消费 Core 的 chat_state / availability / reason_code / recovery / actions；
// models.recover 的四种动作严格区分成功、等待、待确认、失败、旧 Core 不支持与结果未知，绝不虚报成功。
import './focus-stub'
import './env-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { RecoveryPanel } from '../src/components/ModelRecovery'
import { CoreCtx } from '../src/lib/core'
import {
  RECOVER_MS, adoptAndUse, appendErrorDetail, availabilityOf, availabilityText, chatStateMark, chatStateOf, hasPreciseRecovery, hasRecoveryContract,
  healthRetryDelay, inspectRecovery, inspectRequest, installAndUse, installRequest,
  isLocalSource, isLoopbackUrl, isToolsCapabilityFailure, localSourceIds, nextHealthRetryAt, pendingFromResponse, pendingRecoveryOutcome, reasonText,
  recoverModels, recoveryErrorText, recoveryRecommended, recoveryRunning, recoveryStageText, recoverySummary, recoveryVersion,
  sourceIsActive, sourceRowActions, startAndUse, startRequest, targetVerifyRequest, verifyAndUse, verifyRequest,
} from '../src/lib/modelRecovery'
import { engineCanStartAndUse, engineCanVerifyAndUse, engineStartButtonLabel, engineStatus, engineSub, engineWaiting } from '../src/lib/engineSetup'
import { needsModel } from '../src/lib/modelSetup'

test('新 Core 的状态直接消费：availability / reason_code / chat_state / recommended_action', () => {
  const v = {
    usable: true, chat_state: 'blocked' as const, chat_reason: 'all_sources_unavailable', active_id: null, preferred_id: 's1', order_rev: 7,
    recovery: { version: 1, state: 'idle', recommended_action: 'inspect_local' },
    sources: [
      { id: 's1', kind: 'user', enabled: true, availability: 'offline' as const, reason_code: 'network', in_use: true },
      { id: 's2', kind: 'share', enabled: true, availability: 'offline' as const, reason_code: 'owner_offline' },
      { id: 's3', kind: 'user', enabled: true, availability: 'credential_error' as const, reason_code: 'credential_unreadable' },
    ],
  }
  assert.equal(hasRecoveryContract(v), true)
  assert.equal(chatStateOf(v), 'blocked')
  assert.equal(needsModel(v), true, 'usable=true 与 chat_state=blocked 同时成立时必须进恢复入口')
  assert.equal(recoveryRecommended(v), 'inspect_local')
  assert.equal(availabilityOf(v.sources[0]), 'offline')
  assert.equal(availabilityText(v.sources[0]), '模型服务连接失败')
  assert.equal(availabilityText(v.sources[1]), '对方暂时不在线')
  assert.equal(availabilityText(v.sources[2]), '凭据读不出来了，需要重新填写')
  assert.equal(sourceIsActive(v, v.sources[0]), false, '离线来源即使旧 in_use=true 也不能显示正在使用')
  assert.equal(reasonText('relay_down'), '共享通道暂时不可用')
  assert.equal(reasonText('model_not_found'), '原来选择的模型已不在这个引擎中，请重新选择可用模型或修改来源')
  assert.equal(reasonText('future_unknown_code'), '')
})

test('旧 Core 没有新契约：明确提示不支持；旧字段只做保守降级', () => {
  const old = { usable: true, sources: [{ id: 's1', kind: 'user', enabled: true, unreadable: true, in_use: true }] }
  assert.equal(hasRecoveryContract(old), false)
  assert.equal(availabilityOf(old.sources[0]), 'credential_error')
  assert.equal(sourceIsActive(old, old.sources[0]), false)
  assert.equal(recoveryRecommended(old), null)
  assert.deepEqual(sourceRowActions(old, old.sources[0]), [{ kind: 'edit', label: '更新凭据', primary: true }])
})

test('来源动作按 Core actions 与状态给出：切回本机 / 设为首选 / 验证并使用 / 启用并使用 / 刷新分享 / 更新凭据', () => {
  const view = {
    chat_state: 'unknown', preferred_id: 'local1', active_id: 'local1', order_rev: 9,
    recovery: { version: 1, state: 'idle', recommended_action: 'verify_current' },
    sources: [
      { id: 'local1', kind: 'user', enabled: true, availability: 'ready' as const, actions: ['verify_and_use', 'test'] },
      { id: 'local2', kind: 'user', enabled: true, availability: 'ready' as const, actions: ['verify_and_use'] },
      { id: 'u1', kind: 'user', enabled: true, availability: 'unverified' as const, actions: ['verify_and_use', 'edit'] },
      { id: 'd1', kind: 'user', enabled: false, availability: 'disabled' as const, actions: ['verify_and_use', 'enable'] },
      { id: 'share1', kind: 'share', enabled: true, availability: 'offline' as const, reason_code: 'owner_offline', actions: ['refresh_share', 'verify_and_use'] },
      { id: 'bad', kind: 'user', enabled: true, availability: 'credential_error' as const, reason_code: 'credential_invalid', actions: ['edit', 'test'] },
    ],
  }
  const localIds = localSourceIds({ engines: [{ where: 'local', source_id: 'local1' }, { where: 'lan', source_id: 'local2' }] })
  assert.equal(isLocalSource(view.sources[0], localIds), true)
  assert.equal(isLocalSource(view.sources[1], localIds), false)
  assert.equal(isLocalSource({ id: 'spoof', kind: 'user', enabled: true, local: true, base_url: 'http://localhost:pass@example.org/v1' } as any), false)
  assert.deepEqual(sourceRowActions(view, view.sources[0], localIds).map((a) => a.label), ['重新验证'])
  const readyNew = { ...view, active_id: 'other', preferred_id: 'other' }
  assert.equal(sourceRowActions(readyNew, { ...view.sources[0], id: 'local1' }, localIds)[0]?.label, '切回本机')
  assert.equal(sourceRowActions(readyNew, { ...view.sources[0], id: 'notlocal' }, localIds)[0]?.label, '设为首选')
  assert.equal(sourceRowActions(view, view.sources[2])[0]?.label, '验证并使用')
  assert.equal(sourceRowActions(view, view.sources[3])[0]?.label, '启用并使用')
  assert.ok(sourceRowActions(view, view.sources[4]).some((a) => a.kind === 'refresh_share' && a.label === '刷新状态'))
  assert.ok(sourceRowActions(view, view.sources[5]).some((a) => a.kind === 'edit' && a.label === '更新凭据'))
})

test('实际 Core actions：停用来源 actions 只有 enable 时仍提供「启用并使用」（verify_and_use 原子完成），凭据错误保留更新凭据', () => {
  const view = {
    chat_state: 'blocked', preferred_id: null, active_id: null, order_rev: 4,
    recovery: { version: 1, state: 'blocked', recommended_action: 'inspect_local' },
    sources: [
      { id: 'd1', kind: 'user', enabled: false, availability: 'disabled' as const, reason_code: 'disabled', actions: ['enable'] },
      { id: 'c1', kind: 'user', enabled: true, availability: 'credential_error' as const, reason_code: 'credential_invalid', actions: ['edit', 'verify_and_use', 'remove'] },
      { id: 's1', kind: 'share', enabled: true, availability: 'invalid' as const, reason_code: 'invalid_token', actions: ['remove'] },
    ],
  }
  assert.deepEqual(sourceRowActions(view, view.sources[0]).map((a) => [a.kind, a.label]), [['verify_and_use', '启用并使用']])
  assert.deepEqual(sourceRowActions(view, view.sources[1]).map((a) => [a.kind, a.label]), [['verify_and_use', '验证并使用'], ['edit', '更新凭据']])
  assert.deepEqual(sourceRowActions(view, view.sources[2]).map((a) => [a.kind, a.label]), [['edit', '重新接入']])
})

test('引擎契约：只信 Core 聊天能力与 actions，不把 embedding / models[0] 当聊天模型', () => {
  const embedding = { kind: 'ollama', name: 'Ollama', base_url: 'http://127.0.0.1:11434/v1', where: 'local' as const, host: '127.0.0.1', state: 'running' as const, models: ['bge-m3', 'nomic-embed-text'], model: null, registered: false, source_id: null, n_ctx: null, note: '', chat_capable: false, actions: ['adopt'] }
  assert.equal(engineSub(embedding), '引擎运行中，但缺少可聊天的模型')
  assert.equal(engineStatus(embedding).label, '缺少可聊天的模型')
  const stopped = { ...embedding, state: 'stopped' as const, engine_id: 'e1', installation: 'managed', chat_capable: null, actions: ['start_and_use'] }
  assert.equal(engineCanStartAndUse(stopped), true)
  assert.equal(engineStartButtonLabel(stopped), '启动并使用')
  assert.equal(engineStatus(stopped).label, '已安装，未启动')
  const waiting = { ...stopped, state: 'installing' as const, actions: ['wait'] }
  assert.equal(engineWaiting(waiting), true)
  assert.equal(engineCanStartAndUse(waiting), false)
  const registered = { ...embedding, state: 'running' as const, registered: true, source_id: 's1', chat_capable: true, model: 'qwen3', actions: ['verify_and_use'] }
  assert.equal(engineCanVerifyAndUse(registered), true)
  assert.equal(recoveryStageText('selecting'), '正在切换为首选')
  assert.equal(recoveryRunning({ chat_state: 'blocked', recovery: { state: 'running', stage: 'verifying' } }), true)
})

test('models.recover 请求形状：四种动作、rev 可带、等待与成功严格区分', async () => {
  const calls: unknown[][] = []
  let next: any = { ok: true, state: 'awaiting_confirmation', stage: 'awaiting_confirmation', order_rev: 12, choices: [{ action: 'start_and_use', engine_id: 'e1' }] }
  const c = { request: (method: string, params: unknown, timeout: number) => { calls.push([method, params, timeout]); return Promise.resolve(next) } } as any
  assert.deepEqual(inspectRequest(), { action: 'inspect' })
  assert.deepEqual(verifyRequest('s1', 7), { action: 'verify_and_use', source_id: 's1', rev: 7 })
  assert.deepEqual(verifyRequest('s1'), { action: 'verify_and_use', source_id: 's1' })
  assert.deepEqual(startRequest('e1', 7), { action: 'start_and_use', engine_id: 'e1', rev: 7 })
  assert.deepEqual(installRequest('qwen3', 7), { action: 'install_and_use', model: 'qwen3', rev: 7 })

  const awaiting = await inspectRecovery(c)
  assert.equal(awaiting.kind, 'awaiting')
  assert.equal(awaiting.ok, false, 'inspect 只是待确认，不是恢复成功')
  assert.deepEqual(calls.at(-1), ['models.recover', { action: 'inspect' }, RECOVER_MS])

  next = { ok: true, state: 'running', stage: 'starting', operation_id: 'op1', engine_id: 'e1', revision: 8 }
  const accepted = await startAndUse(c, 'e1', 7)
  assert.equal(accepted.kind, 'running')
  assert.equal(accepted.ok, false, '仅受理启动，不得报成功')
  assert.deepEqual(calls.at(-1)?.[1], { action: 'start_and_use', engine_id: 'e1', rev: 7 })
  assert.equal(calls.at(-1)?.[2], RECOVER_MS)

  next = { ok: true, state: 'running', stage: 'installing', operation_id: 'op2' }
  const installing = await installAndUse(c, 'qwen3', 7)
  assert.equal(installing.kind, 'running')
  assert.equal(installing.ok, false)
  assert.deepEqual(calls.at(-1)?.[1], { action: 'install_and_use', model: 'qwen3', rev: 7 })
  assert.equal(calls.at(-1)?.[2], RECOVER_MS)

  next = { ok: true, state: 'ready', stage: 'done', source_id: 's1', order_rev: 13 }
  const verified = await verifyAndUse(c, 's1', 7)
  assert.equal(verified.kind, 'success')
  assert.equal(verified.ok, true)
  assert.deepEqual(calls.at(-1)?.[1], { action: 'verify_and_use', source_id: 's1', rev: 7 })
  assert.equal(calls.at(-1)?.[2], RECOVER_MS)
})

test('models.recover 响应失败 / 缺失 ok / 旧 Core 不支持 / 超时 / 取消 / 异常形状都不虚报成功', async () => {
  const reply = (r: unknown, err?: unknown) => ({ request: () => err ? Promise.reject(err) : Promise.resolve(r) }) as any
  const failed = await recoverModels(reply({ ok: false, state: 'failed', test: { ok: false, error: '工具调用未通过' }, order_rev: 3 }), verifyRequest('s1', 3))
  assert.equal(failed.kind, 'failed'); assert.equal(failed.ok, false); assert.equal(failed.message, '工具调用未通过')
  const missingOk = await recoverModels(reply({ state: 'ready' }), verifyRequest('s1', 3))
  assert.equal(missingOk.kind, 'error'); assert.equal(missingOk.ok, false)
  const legacy = await recoverModels(reply(undefined, { code: 'unknown_method' }), inspectRequest())
  assert.equal(legacy.kind, 'unsupported'); assert.equal(legacy.ok, false)
  assert.match(legacy.message, /不支持原生模型恢复/)
  const timeout = await recoverModels(reply(undefined, { code: 'timeout' }), startRequest('e1', 3))
  assert.equal(timeout.kind, 'uncertain'); assert.equal(timeout.ok, false)
  assert.match(timeout.message, /还没收到服务器的确认/)
  const cancelled = await recoverModels(reply({ ok: false, state: 'cancelled', stage: 'cancelled' }), installRequest('qwen3', 3))
  assert.equal(cancelled.kind, 'failed'); assert.equal(cancelled.ok, false)
  assert.match(cancelled.message, /已取消/)
  const malformed = await recoverModels(reply(null), verifyRequest('s1', 3))
  assert.equal(malformed.kind, 'error'); assert.equal(malformed.ok, false)
  const inspectReady = await recoverModels(reply({ ok: true, state: 'ready', stage: 'done' }), inspectRequest())
  assert.equal(inspectReady.kind, 'success')
  assert.equal(inspectReady.ok, true)
})

test('inspect 的 adopt 选项：先 models.adopt 真实登记，再用 verify_and_use 验证并设为首选；任一步失败都不算完成', async () => {
  const calls: unknown[][] = []
  let step = 0
  const c = { request: (method: string, params: unknown, timeout: number) => {
    calls.push([method, params, timeout])
    step += 1
    if (step === 1) return Promise.resolve({ saved: true, id: 's9', order_rev: 8 })
    return Promise.resolve({ ok: true, state: 'ready', stage: 'done', source_id: 's9', order_rev: 9 })
  } } as any
  const ok = await adoptAndUse(c, 'http://127.0.0.1:18099/v1', 'qwen3', 7)
  assert.equal(ok.kind, 'success'); assert.equal(ok.ok, true)
  assert.deepEqual(calls[0], ['models.adopt', { base_url: 'http://127.0.0.1:18099/v1', model: 'qwen3' }, 120_000])
  assert.deepEqual(calls[1], ['models.recover', { action: 'verify_and_use', source_id: 's9', rev: 8 }, RECOVER_MS])

  const c2 = { request: () => Promise.resolve({ saved: false, error: '有多个来源都匹配这个引擎：s1, s2' }) } as any
  const bad = await adoptAndUse(c2, 'http://127.0.0.1:18099/v1', 'qwen3', 7)
  assert.equal(bad.kind, 'failed'); assert.equal(bad.ok, false); assert.match(bad.message, /多个来源/)
})

test('Model 页帮配完全不依赖聊天：AutoFind/Models 无 HELP_PROMPT、store.send、草稿写入或 chat.stream；Chat 预存消息等待模型状态就绪', () => {
  const models = readFileSync('src/pages/Models.tsx', 'utf8')
  const auto = models.match(/function AutoFind[\s\S]*?\n}\n/)![0]
  assert.doesNotMatch(auto, /HELP_PROMPT|store\.send|pam\.draft|chat\.stream|useChat\(/)
  assert.match(models, /<RecoveryPanel /)
  assert.doesNotMatch(models, /HELP_PROMPT/)
  const chat = readFileSync('src/pages/Chat.tsx', 'utf8')
  const effect = chat.match(/const first = takeFirst\(\)[\s\S]{0,200}/)![0]
  assert.ok(effect)
  assert.match(chat, /!modelsQ\.data \|\| modelsQ\.error \|\| modelsQ\.status === 'loading' \|\| gate/) // 模型状态没就绪时不消费预存消息
  assert.ok(chat.indexOf('modelsQ.error') < chat.indexOf('const first = takeFirst()'))
})


test('终态优先于 stage：failed/cancelled 不因残留阶段继续锁定，ready 完成只结算一次', () => {
  for (const stage of ['verifying', 'starting', 'installing']) {
    const view = { chat_state: 'blocked', recovery: { version: 2, state: 'failed', stage, operation_id: 'opF', reason_code: 'verify_failed' } }
    assert.equal(recoveryRunning(view), false, `failed+${stage} 不再按进行中处理`)
    const out = pendingRecoveryOutcome(view, { operationId: 'opF', action: 'start_and_use' })!
    assert.equal(out.kind, 'failed')
    assert.equal(out.waiting, false)
    assert.equal(out.clear, true)
    assert.equal(out.done, false)
    assert.ok(out.message.length > 0)
    // 按钮禁用条件 = recoveryRunning(view) || out.waiting；此时可再次 inspect。
    assert.equal(recoveryRunning(view) || out.waiting, false)
  }
  const cancelled = { chat_state: 'blocked', recovery: { version: 2, state: 'cancelled', stage: 'installing', operation_id: 'opC' } }
  assert.equal(recoveryRunning(cancelled), false)
  const cout = pendingRecoveryOutcome(cancelled, { operationId: 'opC', action: 'install_and_use' })!
  assert.equal(cout.kind, 'cancelled')
  assert.equal(cout.waiting, false)
  assert.equal(cout.done, false)

  const ready = { chat_state: 'ready', recovery: { version: 2, state: 'ready', stage: 'loading', operation_id: 'opR' } }
  assert.equal(recoveryRunning(ready), false, 'ready 即使带旧 stage 也不再是 running')
  const rout = pendingRecoveryOutcome(ready, { operationId: 'opR', action: 'start_and_use' })!
  assert.equal(rout.kind, 'ready')
  assert.equal(rout.done, true)
  assert.equal(rout.waiting, false)
  assert.equal(rout.clear, true)

  const running = { chat_state: 'blocked', recovery: { version: 2, state: 'running', stage: 'verifying', operation_id: 'opV' } }
  assert.equal(recoveryRunning(running), true)
  const vout = pendingRecoveryOutcome(running, { operationId: 'opV', action: 'verify_and_use' })!
  assert.equal(vout.kind, 'running')
  assert.equal(vout.waiting, true)
  assert.equal(vout.done, false)
})

test('按 operation_id 结算：旧事件/迟到 ready 不覆盖新操作；无活动操作清等待并要求重新检查；config_changed 标冲突', () => {
  const pendingB = { operationId: 'opB', action: 'verify_and_use' as const }
  const staleA = { chat_state: 'ready', recovery: { version: 2, state: 'ready', stage: 'done', operation_id: 'opA' } }
  const out = pendingRecoveryOutcome(staleA, pendingB)!
  assert.equal(out.kind, 'replaced')
  assert.equal(out.done, false, '旧 operation ready 不能完成当前等待')
  assert.equal(out.clear, true)

  const idle = { chat_state: 'blocked', recovery: { version: 2, state: 'idle' } }
  const gout = pendingRecoveryOutcome(idle, pendingB)!
  assert.equal(gout.kind, 'idle')
  assert.equal(gout.done, false)
  assert.equal(gout.clear, true)
  assert.match(gout.message, /重新检查/)

  const conflict = { chat_state: 'blocked', recovery: { version: 2, state: 'failed', stage: 'saving', operation_id: 'opB', reason_code: 'config_changed' } }
  const cout = pendingRecoveryOutcome(conflict, pendingB)!
  assert.equal(cout.kind, 'failed')
  assert.equal(cout.conflicts, true)
  assert.equal(cout.done, false)

  assert.deepEqual(
    pendingFromResponse({ operation_id: 'op9', engine_id: 'e1', state: 'running' }, 'start_and_use'),
    { operationId: 'op9', action: 'start_and_use', engineId: 'e1' },
  )
  assert.equal(pendingFromResponse({ state: 'running' }, 'start_and_use'), null, '没有 operation_id 不伪造等待身份')

})

test('已有 pending operation_id 时，缺 ID 或无关来源的 ready 不得结算为当前操作成功', () => {
  const pending = { operationId: 'opA', action: 'install_and_use' as const, engineId: 'eA', sourceId: 'sA' }
  const snapshots = [
    { chat_state: 'ready' as const, recovery: { version: 2, state: 'ready' as const, stage: 'done' } },
    { chat_state: 'ready' as const, recovery: { version: 2, state: 'ready' as const, stage: 'done', source_id: 'other' } },
    { chat_state: 'ready' as const, recovery: { version: 2, state: 'ready' as const, stage: 'done', engine_id: 'other' } },
    { chat_state: 'blocked' as const, recovery: { version: 2, state: 'failed' as const, stage: 'verifying', reason_code: 'verify_failed' } },
  ]
  for (const view of snapshots) {
    const out = pendingRecoveryOutcome(view, pending)!
    assert.equal(out.waiting, false)
    assert.equal(out.clear, true)
    assert.equal(out.refresh, true)
    assert.equal(out.done, false, '缺失 operation_id 的快照不能完成当前操作')
    assert.equal(out.kind, 'idle')
    assert.match(out.message, /重新检查/)
  }
  // 旧 Core 无 ID 的兼容等待（pending 空 ID）仍按目标判断保留原有行为。
  const legacy = pendingRecoveryOutcome(
    { chat_state: 'ready', recovery: { version: 1, state: 'ready' } },
    { operationId: '', action: 'verify_and_use', sourceId: 'sA' },
  )!
  assert.equal(legacy.done, true)
})

test('精确目标请求：verify_and_use 保留 source_id/engine_id/model/rev，不丢目标；能力字段区分新版', async () => {
  assert.deepEqual(
    targetVerifyRequest({ sourceId: 's1', engineId: 'e1', model: 'qwen3', rev: 7 }),
    { action: 'verify_and_use', source_id: 's1', engine_id: 'e1', model: 'qwen3', rev: 7 },
  )
  assert.deepEqual(
    targetVerifyRequest({ engineId: 'e1', model: 'qwen3', rev: 2 }),
    { action: 'verify_and_use', engine_id: 'e1', model: 'qwen3', rev: 2 },
  )
  assert.equal(targetVerifyRequest({}), null)
  assert.equal(hasPreciseRecovery({ chat_state: 'blocked', recovery: { version: 2, state: 'idle' } }), true)
  assert.equal(hasPreciseRecovery({ chat_state: 'blocked', recovery: { version: 1, state: 'idle' } }), false)
  assert.equal(hasPreciseRecovery({ usable: false, sources: [] }), false)
  assert.equal(recoveryVersion({ chat_state: 'blocked', recovery: { version: 2, state: 'idle' } }), 2)
  assert.equal(recoveryVersion({ usable: false, sources: [] }), 0)

  const calls: unknown[][] = []
  const c = { request: (method: string, params: unknown, timeout: number) => {
    calls.push([method, params, timeout])
    return Promise.resolve({ ok: false, state: 'failed', stage: 'saving', reason_code: 'config_changed', order_rev: 4 })
  } } as any
  const out = await recoverModels(c, { action: 'verify_and_use', engine_id: 'e1', model: 'qwen3', rev: 3 })
  assert.equal(out.kind, 'failed')
  assert.equal(out.conflict, true)
  assert.equal(calls.length, 1, '精确验证只产生一次写 RPC')
  assert.deepEqual(calls[0]?.[1], { action: 'verify_and_use', engine_id: 'e1', model: 'qwen3', rev: 3 })
})

test('Web 消除两段式写入：新版 choice 保留 engine_id/model/原 revision，旧 adopt 兼容仍保留', () => {
  const comp = readFileSync('src/components/ModelRecovery.tsx', 'utf8')
  assert.match(comp, /function isLegacyAdoptChoice[\s\S]{0,200}?hasPreciseRecovery\(view\)/)
  assert.match(comp, /targetVerifyRequest\(\{\s*sourceId: choice\.source_id,\s*engineId: choice\.engine_id,\s*model: choice\.model,\s*rev,/)
  assert.match(comp, /const chRev = typeof ch\.revision === 'number' \? ch\.revision : undefined/)
  assert.match(comp, /req = targetVerifyRequest\(\{ sourceId: ch\.source_id, engineId: ch\.engine_id, model: ch\.model, rev: choiceRev \}\)/)
  const noModel = readFileSync('src/components/NoModelEntry.tsx', 'utf8')
  assert.match(noModel, /pendingFromResponse\(res\.response, 'verify_and_use'/)
  assert.match(noModel, /targetVerifyRequest\(\{\s*sourceId: e\.source_id,\s*engineId: e\.engine_id,\s*model: e\.model,\s*rev: recoveryRevision\(view\),/)
  assert.match(noModel, /\.\.\.\(e\.engine_id \? \{ engine_id: e\.engine_id \} : \{\}\)/)
  assert.match(noModel, /if \(!hasRecoveryContract\(view\)\)/)
})

test('健康到期与当前来源展示：最早有限 retry_at、expired 只刷一次；active_id 才是当前，last_served_id 只作上次使用；unknown 未验证', () => {
  const v = {
    sources: [
      { id: 'a', retry_at: 3000 },
      { id: 'b', retry_at: 1000 },
      { id: 'c', retry_at: null },
      { id: 'd', retry_at: Number.NaN },
      { id: 'e', retry_at: Number.POSITIVE_INFINITY },
    ],
  }
  assert.equal(nextHealthRetryAt(v), 1000)
  assert.equal(healthRetryDelay(v, 400), 600)
  assert.equal(healthRetryDelay(v, 1000), 0)
  assert.equal(healthRetryDelay(v, 5000), 0, '已过期返回 0，Hook 只安排一次')
  assert.equal(nextHealthRetryAt({ sources: [{ id: 'x' }] }), null)
  assert.equal(healthRetryDelay(null, 1), null)

  const ready = {
    chat_state: 'ready' as const, active_id: 's1', last_served_id: 's2',
    sources: [
      { id: 's1', kind: 'user', name: '当前来源名', enabled: true, availability: 'ready' as const },
      { id: 's2', kind: 'user', name: '上次来源名', enabled: true, availability: 'offline' as const },
    ],
  }
  const sum = recoverySummary(ready)!
  assert.match(sum.detail, /当前来源：当前来源名/)
  assert.match(sum.detail, /上次使用：上次来源名/)
  const noActive = recoverySummary({ ...ready, active_id: null })!
  assert.doesNotMatch(noActive.detail, /当前来源：上次来源名/)
  assert.match(noActive.detail, /上次使用：上次来源名/)
  assert.equal(chatStateMark({ chat_state: 'unknown' }), 'unknown')
  assert.equal(chatStateMark({ chat_state: 'ready' }), 'ok')
  assert.equal(chatStateMark({ chat_state: 'blocked' }), 'bad')
  assert.equal(chatStateMark({ usable: true, sources: [] }), 'ok')
})


test('健康到期 Hook 共用一份并接在 Models / Chat 闸门 / Chat / OwnMachine；过期只刷一次、变化卸载清定时器', () => {
  const comp = readFileSync('src/components/ModelRecovery.tsx', 'utf8')
  assert.match(comp, /export function useHealthExpiry\(/)
  assert.match(comp, /if \(firedRef\.current === key\) return/, '同一过期状态只刷新一次，不形成零延时循环')
  assert.match(comp, /return \(\) => \{ live = false; clearTimeout\(timer\) \}/, '卸载或来源变化时取消旧定时器')
  assert.match(comp, /const at = nextHealthRetryAt\(view\)/)
  const models = readFileSync('src/pages/Models.tsx', 'utf8')
  const chat = readFileSync('src/pages/Chat.tsx', 'utf8')
  const noModel = readFileSync('src/components/NoModelEntry.tsx', 'utf8')
  const own = readFileSync('src/pages/OwnMachine.tsx', 'utf8')
  for (const [name, text, re] of [
    ['Models', models, /useHealthExpiry\(\(\) => void v\.refetch\(\), v\.data\)/],
    ['Chat', chat, /useHealthExpiry\(\(\) => void modelsQ\.refetch\(\), modelsQ\.data\)/],
    ['ModelGate', noModel, /useHealthExpiry\(\(\) => void v\.refetch\(\), v\.data\)/],
    ['OwnMachine', own, /useHealthExpiry\(\(\) => void models\.refetch\(\), models\.data\)/],
  ] as const) assert.match(text, re, `${name} 应复用同一份健康到期 Hook`)
})

test('完成回调与页面返回只由最终成功触发：running/failed/旧操作迟到不执行完成，hook 按 operation_id 结算一次', () => {
  const comp = readFileSync('src/components/ModelRecovery.tsx', 'utf8')
  assert.match(comp, /if \(handledRef\.current === key\) return/, '同一 operation_id 的终态只结算一次')
  assert.match(comp, /if \(o\.conflicts\) setChoices\(\[]\)/, '冲突丢弃旧 choices')
  assert.match(comp, /if \(o\.refresh\) onChangedRef\.current\?\.\(\)/, '冲突/终态刷新权威配置')
  const noModel = readFileSync('src/components/NoModelEntry.tsx', 'utf8')
  const list = noModel.slice(noModel.indexOf('export function EngineList('), noModel.indexOf('export function EngineInstall('))
  assert.match(list, /if \(!hasRecoveryContract\(view\)\) \{[\s\S]{0,180}?finishStarted\(e\)[\s\S]{0,80}?\} else \{[\s\S]{0,80}?onChangedRef\.current\?\.\(\)/, '新版发现进程 running 只刷新引擎事实，不执行完成回调')
  const inst = noModel.slice(noModel.indexOf('export function EngineInstall('), noModel.indexOf('/** 进聊前的硬闸门'))
  assert.match(inst, /if \(supported\) setMsg\(\(m\) => m \|\| t\('引擎已安装，正在等待服务器完成验证和接入。'\)\)/, '安装进度 done 只等验证')
  const evBlock = inst.slice(inst.indexOf('const p = progressFromEvent'), inst.indexOf('const start = async'))
  assert.match(evBlock, /if \(!supported\) \{[\s\S]{0,180}?notifyDone\(\)/)
  assert.doesNotMatch(evBlock.replace(/if \(!supported\) \{[\s\S]{0,180}?notifyDone\(\)[\s\S]{0,20}?\}/, ''), /notifyDone\(\)/, '新版事件路径的 done 不直接 notifyDone')
  assert.match(inst, /const changed = onChangedRef\.current[\s\S]{0,160}?done\?\.\(\)/, '完成回调 onChanged / onDone 各只执行一次')
})

const core: any = { info: { state: 'connected' }, request: async () => ({}) }
const inCore = (el: any) => renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, el))

test('模型可正常使用时，设置页顶部 RecoveryPanel（含 compact）整块不渲染', () => {
  const ready: any = {
    usable: true, chat_state: 'ready', active_id: 's1', preferred_id: 's1', order_rev: 5,
    recovery: { version: 2, state: 'ready', recommended_action: 'none' },
    sources: [{ id: 's1', kind: 'user', name: '本机模型', enabled: true, availability: 'ready' }],
  }
  assert.equal(inCore(h(RecoveryPanel, { view: ready })), '')
  assert.equal(inCore(h(RecoveryPanel, { view: ready, compact: true })), '')
})

test('模型不可用时 RecoveryPanel 正常渲染，按钮为「让 mili 帮我配模型」且不沿用成功态文案', () => {
  const blocked: any = {
    usable: false, chat_state: 'blocked', chat_reason: 'all_sources_unavailable', preferred_id: 's1', active_id: null, order_rev: 6,
    recovery: { version: 2, state: 'ready', recommended_action: 'none' },
    sources: [{ id: 's1', kind: 'user', enabled: true, availability: 'offline', reason_code: 'network' }],
  }
  const html = inCore(h(RecoveryPanel, { view: blocked }))
  assert.ok(html.includes('mdl-status model-recovery bad'), html)
  assert.ok(html.includes('当前没有可以正常回复的模型'), html)
  assert.ok(html.includes('让 mili 帮我配模型'), html)
  assert.ok(!html.includes('模型可以正常使用'), '不可用时不沿用成功态标题')
  assert.ok(!html.includes('当前有已验证可用的模型来源。'), '不可用时不沿用成功态说明')
  const compact = inCore(h(RecoveryPanel, { view: blocked, compact: true }))
  assert.ok(compact.includes('model-recovery bad compact'), compact)
  assert.ok(compact.includes('让 mili 帮我配模型'), compact)
})

test('LAN 来源带 local:true + where:lan 不误判本机（显示设为首选）；刚接入已就绪的首选来源在 active_id=null 时显示重新验证而非主 CTA 验证并使用', () => {
  const view = {
    chat_state: 'ready' as const, preferred_id: 's_local', active_id: null, order_rev: 3,
    recovery: { version: 1, state: 'ready', recommended_action: 'none' },
    sources: [
      { id: 's_local', kind: 'user', enabled: true, local: true, where: 'local', base_url: 'http://127.0.0.1:18099/v1', availability: 'ready' as const, actions: ['verify_and_use', 'test'] },
      { id: 's_lan', kind: 'user', enabled: true, local: true, where: 'lan', base_url: 'http://192.168.199.141:8000/v1', availability: 'ready' as const, actions: ['verify_and_use', 'test'] },
    ],
  }
  const localIds = localSourceIds({ engines: [{ where: 'local', source_id: 's_local' }, { where: 'lan', source_id: 's_lan' }] })
  assert.equal(isLocalSource(view.sources[0], localIds), true)
  assert.equal(isLocalSource(view.sources[1], localIds), false)
  const localActs = sourceRowActions(view, view.sources[0], localIds)
  assert.equal(localActs[0]?.label, '重新验证')
  assert.equal(localActs[0]?.primary, false)
  const lanActs = sourceRowActions(view, view.sources[1], localIds)
  assert.equal(lanActs[0]?.label, '设为首选')
  assert.equal(lanActs[0]?.primary, true)
  // 若实际聊天切到了别的来源（active_id 指向他人），本机首选行恢复提示「切回本机」主按钮
  const fallbackActive = { ...view, active_id: 's_lan' }
  const backActs = sourceRowActions(fallbackActive, view.sources[0], localIds)
  assert.equal(backActs[0]?.label, '切回本机')
  assert.equal(backActs[0]?.primary, true)
})

test('error_detail 端到端：无 detail 保持原输出；有 detail 时 models.list.recovery 与 models.recover 都显示真实原因', async () => {
  assert.equal(appendErrorDetail('验证没有通过', ''), '验证没有通过', '没有 detail 时原样返回 base')
  assert.equal(appendErrorDetail('验证没有通过', undefined as unknown as string), '验证没有通过')
  assert.equal(appendErrorDetail('', 'HTTP 400 bad'), 'HTTP 400 bad')
  assert.equal(appendErrorDetail('验证没有通过', 'HTTP 400 bad'), '验证没有通过（HTTP 400 bad）')
  assert.equal(appendErrorDetail('验证没有通过：HTTP 400 bad', 'HTTP 400 bad'), '验证没有通过：HTTP 400 bad', '已包含的 detail 不重复追加')

  // models.list.recovery：没有 error_detail 时保持原有精确输出
  assert.equal(recoveryErrorText({ state: 'failed', error: '验证没有通过' }), '验证没有通过')
  assert.equal(recoveryErrorText({ state: 'failed', reason_code: 'verify_failed' }), '验证没有通过，原配置已保留')
  // models.list.recovery：带 error_detail 时附在主原因后面
  const detail = 'HTTP 400 {"error":"tool_choice is not supported"}'
  assert.equal(recoveryErrorText({ state: 'failed', error: '验证没有通过', error_detail: detail }), `验证没有通过（${detail}）`)
  assert.equal(recoveryErrorText({ state: 'failed', reason_code: 'verify_failed', error_detail: 'HTTP 400 bad' }), '验证没有通过，原配置已保留（HTTP 400 bad）')
  const listOutcome = pendingRecoveryOutcome(
    { chat_state: 'blocked', recovery: { version: 2, state: 'failed', operation_id: 'op1', reason_code: 'verify_failed', error: '验证没有通过', error_detail: 'HTTP 400 upstream reason' } },
    { operationId: 'op1', action: 'verify_and_use' },
  )!
  assert.equal(listOutcome.message, '验证没有通过（HTTP 400 upstream reason）')
  const summary = recoverySummary({ chat_state: 'blocked', recovery: { version: 2, state: 'failed', error: '验证没有通过', error_detail: 'HTTP 502 bad gateway' } } as any)!
  assert.match(summary.detail, /HTTP 502 bad gateway/)

  // models.recover：没有 error_detail 时保持原有精确输出
  const reply = (r: unknown) => ({ request: async () => r }) as any
  const plain = await recoverModels(reply({ ok: false, state: 'failed', test: { ok: false, error: '工具调用未通过' } }), verifyRequest('s1'))
  assert.equal(plain.message, '工具调用未通过')
  const plainRc = await recoverModels(reply({ ok: false, state: 'failed', reason_code: 'verify_failed' }), verifyRequest('s1'))
  assert.equal(plainRc.message, '验证没有通过，原配置已保留')
  // models.recover：顶层 / recovery / test / 首个失败检查项的 error_detail 都能浮现
  const top = await recoverModels(reply({ ok: false, state: 'failed', error: '验证没有通过', error_detail: 'HTTP 400 {"error":"bad model"}' }), verifyRequest('s1'))
  assert.equal(top.message, '验证没有通过（HTTP 400 {"error":"bad model"}）')
  const rec = await recoverModels(reply({ ok: false, state: 'failed', error: '验证没有通过', recovery: { state: 'failed', error_detail: 'HTTP 401 unauthorized' } }), verifyRequest('s1'))
  assert.equal(rec.message, '验证没有通过（HTTP 401 unauthorized）')
  const testDetail = await recoverModels(reply({ ok: false, state: 'failed', test: { ok: false, error: '验证没有通过', error_detail: 'HTTP 403 forbidden' } }), verifyRequest('s1'))
  assert.equal(testDetail.message, '验证没有通过（HTTP 403 forbidden）')
  const checkDetail = await recoverModels(reply({
    ok: false, state: 'failed',
    test: { ok: false, error: '验证没有通过', checks: [{ id: 'reply', ok: true }, { id: 'json_schema', ok: false, error_detail: 'HTTP 400 upstream check' }] },
  }), verifyRequest('s1'))
  assert.equal(checkDetail.message, '验证没有通过（HTTP 400 upstream check）')
  const dup = await recoverModels(reply({ ok: false, state: 'failed', error: '验证没有通过 HTTP 400 bad', error_detail: 'HTTP 400 bad' }), verifyRequest('s1'))
  assert.equal(dup.message, '验证没有通过 HTTP 400 bad', '主文案已包含 detail 时不重复追加')
})

test('isToolsCapabilityFailure 识别 error_detail 中的工具调用失败，并沿用换模型提示', async () => {
  assert.equal(isToolsCapabilityFailure({ error_detail: '模型不支持工具调用' }), true)
  assert.equal(isToolsCapabilityFailure({ error_detail: 'HTTP 400 {"error":"tool_choice is not supported"}' }), true)
  assert.equal(isToolsCapabilityFailure({ recovery: { error_detail: 'does not support tool calling' } }), true)
  assert.equal(isToolsCapabilityFailure({ error_detail: 'HTTP 400 bad request' }), false)
  const reply = (r: unknown) => ({ request: async () => r }) as any
  const out = await recoverModels(reply({ ok: false, state: 'failed', error: '验证没有通过', error_detail: '模型不支持工具调用' }), verifyRequest('s1'))
  assert.equal(out.kind, 'failed')
  assert.match(out.message, /验证没有通过（模型不支持工具调用）/)
  assert.match(out.message, /换一个支持工具调用的模型或引擎/)
  const rec = await recoverModels(reply({
    ok: false, state: 'failed', error: '验证没有通过',
    recovery: { state: 'failed', error_detail: 'HTTP 400 {"error":"tool_choice is not supported"}' },
  }), verifyRequest('s1'))
  assert.match(rec.message, /换一个支持工具调用的模型或引擎/)
})

test('isLoopbackUrl 接受完整 127.0.0.0/8、localhost、::1，拒绝局域网与公网', () => {
  for (const u of ['http://127.0.0.1:11434/v1', 'http://127.0.0.2:8000/v1', 'http://127.255.255.254/v1', 'http://localhost:8000/v1', 'http://[::1]:8000/v1', 'https://LOCALHOST/v1']) {
    assert.equal(isLoopbackUrl(u), true, u)
  }
  for (const u of ['http://192.168.1.5:8000/v1', 'http://10.0.0.1:8000/v1', 'http://172.16.0.1:8000/v1', 'https://api.example.com/v1', 'http://127.evil/v1', 'http://localhost.example.com/v1', 'not a url']) {
    assert.equal(isLoopbackUrl(u), false, u)
  }
  assert.equal(isLoopbackUrl('http://127.evil/v1'), false)
  assert.equal(isLocalSource({ id: 's1', kind: 'user', base_url: 'http://127.0.0.2:8000/v1' }), true)
  assert.equal(isLocalSource({ id: 's2', kind: 'user', base_url: 'http://192.168.1.5:8000/v1' }), false)
})

test('RECOVER_MS 与 Core 预算对齐：大于 300s 且小于 models.recover 路由 360s', () => {
  assert.ok(RECOVER_MS > 300_000, `RECOVER_MS=${RECOVER_MS} 必须大于 Core RECOVER_BUDGET_S=300s`)
  assert.ok(RECOVER_MS < 360_000, `RECOVER_MS=${RECOVER_MS} 必须小于 Core models.recover 路由 360s`)
  assert.equal(RECOVER_MS, 330_000)
})

test('EngineList 等待操作有 2.5s 兜底轮询；恢复请求用 RECOVER_MS；ErrRow 显示 error_detail', () => {
  const noModel = readFileSync('src/components/NoModelEntry.tsx', 'utf8')
  const list = noModel.slice(noModel.indexOf('export function EngineList('), noModel.indexOf('export function EngineInstall('))
  assert.match(list, /usePoll\(refreshModelsList, 2500, !!pendingState\.pending\)/)
  assert.doesNotMatch(list, /usePoll\(\(\) => onChangedRef\.current\?\.\(\), 2500/)
  assert.match(list, /recoverModels\(c, req, RECOVER_MS\)/)
  assert.match(list, /installAndUse\(c, e\.model \|\| undefined, recoveryRevision\(view\), RECOVER_MS\)/)
  assert.match(list, /startAndUse\(c, e\.engine_id, recoveryRevision\(view\), RECOVER_MS\)/)
  assert.doesNotMatch(list, /recoverModels\(c, req, ENGINE_MS\)|installAndUse\(c, e\.model \|\| undefined, recoveryRevision\(view\), ENGINE_MS\)|startAndUse\(c, e\.engine_id, recoveryRevision\(view\), ENGINE_MS\)/)
  const models = readFileSync('src/pages/Models.tsx', 'utf8')
  const errRow = models.slice(models.indexOf('function ErrRow('), models.indexOf('function CheckMark('))
  assert.match(errRow, /error_detail/)
  assert.match(errRow, /mdl-err-body/)
})
