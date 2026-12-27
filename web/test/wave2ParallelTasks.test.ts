// 干什么：W2-T6 的并行任务可见性与补充指示——子任务 / 浏览器 / 手机任务的补充状态、可补充徽标 / 进展 / 提问，以及 Wave 1 截图里的重复报错收口。
// 怎么跑（web/ 下）：bash test/run_all.sh wave2ParallelTasks
// 需要：web/node_modules；不连 Core。
import './focus-stub'
import './env-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { steerNote } from '../src/lib/steer'
import { askingLine, canSupplement, itemLine, itemName, progressLine, supplementDraft, type DelegatedItem } from '../src/lib/delegated'
import { toolsHintText } from '../src/components/NoModelEntry'
import { RecoveryPanel, dedupeStatusLine } from '../src/components/ModelRecovery'
import { CoreCtx } from '../src/lib/core'
import { recoverModels } from '../src/lib/modelRecovery'

test('补充指示：subagent 和手机 / 浏览器任务一样按任务送达说话（待送达 / 已送达 / 任务已停）', () => {
  const target = { kind: 'subagent' as const, id: 'ag1' }
  assert.equal(steerNote({ target, as: 'steer', state: 'queued' }), '待送达')
  assert.equal(steerNote({ target, as: 'steer', state: 'delivered' }), '已送达')
  assert.equal(steerNote({ target, as: 'steer', state: 'cancelled' }), '任务已停，没送达')
  assert.equal(steerNote({ target, as: 'steer', state: 'rejected' }), '没送达')
  assert.equal(steerNote({ target, as: 'steer', state: 'queued_for_next_turn' }), '留给下一件')
  // 当前这一轮仍按「插入」说
  assert.equal(steerNote({ target: { kind: 'turn', id: 't1' }, as: 'steer', state: 'queued' }), '将插入当前这一轮')
  assert.equal(steerNote({ target: { kind: 'turn', id: 't1' }, as: 'steer', state: 'delivered' }), '已插入')
})

test('并行任务字段：steerable / progress / asking / device_id 只在真实数据存在时出现', () => {
  const item: DelegatedItem = {
    kind: 'subagent', key: 'ag1', title: '查天气', state: 'running', started_at: 1,
    steerable: true, progress: '正在搜第 2 个网页',
    asking: { ask_id: 'a1', question: '要查北京还是上海？', options: ['北京', '上海'] },
    device_id: 'mac-1',
  }
  assert.equal(canSupplement(item), true)
  assert.equal(canSupplement({ steerable: false }), false)
  assert.equal(canSupplement({}), false)
  assert.equal(progressLine(item), '正在搜第 2 个网页')
  assert.equal(progressLine({ progress: '  ' }), '')
  assert.equal(progressLine({}), '')
  assert.equal(askingLine(item.asking), '在等你回答：要查北京还是上海？（北京 / 上海）')
  assert.equal(askingLine({ ask_id: 'a2', question: '继续吗？', options: [] }), '在等你回答：继续吗？')
  assert.equal(askingLine(null), '')
  assert.equal(askingLine({ ask_id: 'a3', question: '  ', options: ['A'] }), '')
  assert.equal(itemName(item), '子任务 · 查天气')
  assert.equal(itemLine(item, 1 + 30_000), '刚开始 · 在做')
})

test('Delegated 组件按能力画「可补充」、进展和在等你回答的问题', () => {
  const src = readFileSync('src/components/Delegated.tsx', 'utf8')
  assert.match(src, /canSupplement\(x\)[\s\S]{0,80}?chip[\s\S]{0,80}?可补充/)
  assert.match(src, /progressLine\(x\)/)
  assert.match(src, /askingLine\(x\.asking\)/)
  assert.match(src, /runs\.stop/)
  assert.doesNotMatch(src, /task\.steer|chat\.steer/)
})

test('Delegated：可补充是可点按钮，聚焦 / 预填输入框并指向具体任务（不发明新 RPC）', () => {
  const item: DelegatedItem = { kind: 'subagent', key: 'ag1', title: '查天气', state: 'running', view: {}, steerable: true }
  const draft = supplementDraft(item)
  assert.ok(draft.includes('子任务 · 查天气'), draft)
  assert.ok(draft.includes('subagent:ag1'), draft)
  const src = readFileSync('src/components/Delegated.tsx', 'utf8')
  assert.match(src, /onSupplement\?: \(item: DelegatedItem\) => void/)
  assert.match(src, /canSupplement\(x\) && <button/)
  assert.match(src, /supplement\(x\)/)
  assert.match(src, /tr\('补充'\)/)
  assert.match(src, /pam:focus-composer/)
  assert.match(src, /supplementDraft\(x\)/)
  assert.doesNotMatch(src, /task\.steer|chat\.steer/)
  const chat = readFileSync('src/pages/Chat.tsx', 'utf8')
  assert.match(chat, /onSupplement=\{\(x\) => window\.dispatchEvent\(new CustomEvent\('pam:focus-composer'/)
  assert.match(chat, /draftKey: store\.key\(sid\)/)
  assert.match(chat, /supplementDraft\(x\)/)
})

test('Wave 1 截图收口：工具能力失败提示不在行里重复近似句', () => {
  const coreReason = '这个模型没有按要求调用工具（不支持原生 tools）：Familiar 的很多功能用不了，不能作为主力模型；请换一个支持工具调用的模型。'
  const next = '请换一个支持工具调用的模型或引擎，再接入。'
  // Core 已经给出「换一个支持工具调用的模型」：不再追加近义句
  assert.equal(toolsHintText(coreReason), coreReason)
  // 已经拼过一遍下一步句：去掉重复
  assert.equal(toolsHintText(`${coreReason} ${next}`), coreReason)
  // 只有泛泛的「不支持工具调用」：补一次下一步
  assert.equal(toolsHintText('这个模型不支持工具调用'), `这个模型不支持工具调用 ${next}`)
  // 与工具能力无关的报错原样返回
  assert.equal(toolsHintText('key 不对或已失效'), 'key 不对或已失效')
  assert.equal(toolsHintText(''), '')
})

test('Wave 1 截图收口：恢复面板失败原因只显示一次（不在按钮上下重复）', () => {
  const error = '这个模型没有按要求调用工具（不支持原生 tools）：Familiar 的很多功能用不了，不能作为主力模型；请换一个支持工具调用的模型。'
  const view = {
    usable: false, chat_state: 'blocked', chat_reason: 'all_sources_unavailable', order_rev: 1,
    recovery: { version: 2, state: 'failed', error },
    sources: [{ id: 's1', kind: 'user', name: 'VLLM', enabled: true, availability: 'offline' }],
  }
  const core: any = { info: { state: 'connected' }, request: async () => ({}) }
  const html = renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, h(RecoveryPanel, { view })))
  assert.equal(html.split(error).length - 1, 1, `失败原因应只出现一次：${html}`)
  assert.match(html, /重试检查/)
})

test('恢复面板：状态行与顶部 detail 相同（忽略空白差异）时不再重复渲染', () => {
  const error = '这个模型没有按要求调用工具（不支持原生 tools）：Familiar 的很多功能用不了，不能作为主力模型；请换一个支持工具调用的模型。'
  assert.equal(dedupeStatusLine(error, error), '')
  assert.equal(dedupeStatusLine(`  ${error}\n`, error), '')
  assert.equal(dedupeStatusLine('第一行   第二行', '第一行 第二行'), '')
  assert.equal(dedupeStatusLine('', error), '')
  assert.equal(dedupeStatusLine(null, error), '')
  assert.equal(dedupeStatusLine('另一个错误', error), '另一个错误')
  assert.equal(dedupeStatusLine('有原因', ''), '有原因')
  const src = readFileSync('src/components/ModelRecovery.tsx', 'utf8')
  assert.match(src, /const rawStatusLine = outcome\?\.message/)
  assert.match(src, /dedupeStatusLine\(rawStatusLine, summary\.detail\)/)
})

test('Wave 1 截图收口：models.recover 失败回包已经给出换模型建议时不再叠一句近似提示', async () => {
  const coreReason = '这个模型没有按要求调用工具（不支持原生 tools）：Familiar 的很多功能用不了，不能作为主力模型；请换一个支持工具调用的模型。'
  const next = '请换一个支持工具调用的模型或引擎，再接入。'
  const client: any = { request: async () => ({ ok: false, state: 'failed', reason_code: 'tools_unsupported', error: coreReason }) }
  const failed = await recoverModels(client, { action: 'verify_and_use', source_id: 's1' })
  assert.equal(failed.kind, 'failed')
  assert.equal(failed.message, coreReason)
  assert.ok(!failed.message.includes(next))
  const plain: any = { request: async () => ({ ok: false, state: 'failed', reason_code: 'tools_unsupported', error: '这个模型不支持工具调用' }) }
  const failure = await recoverModels(plain, { action: 'verify_and_use', source_id: 's1' })
  assert.equal(failure.message, `这个模型不支持工具调用 ${next}`)
})
