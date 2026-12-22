// 干什么：MVP A1 三项的 web 显示——来源行「来自 X · 模型 · 付费」（只在消息菜单里；回复下面只在换了来源时说一句）、被拦在付费来源前的「换 / 不换」、官方免费算力入口开时一点即用、关时不展示；store 回放 message_done / turn_done。
// 怎么跑（web/ 下）：npx rolldown test/modelSource.test.ts --file /tmp/modelSource.test.mjs --platform node && node --test /tmp/modelSource.test.mjs
// 需要：web/node_modules；不连 Core，用假 client 喂事件。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ChatStore } from '../src/lib/chat'
import { fallbackNote, freeComputeEntry, paidAskButtons, paidAskOf, sourceLine, sourceOf, turnErrorRestore, visionTip } from '../src/lib/modelSource'
import { capLabel, heldLine, money, todayLine } from '../src/lib/bgPaid'

function make() {
  let fn: (e: any) => void = () => {}
  const c: any = { on: (f: any) => { fn = f }, request: async () => ({}), session: { node_id: 'n' } }
  const store = new ChatStore(c)
  return { store, ev: (event: string, payload: any) => fn({ event, payload, ts_ms: Date.now() }) }
}

test('来源行：名字、模型、付费；平台组写平台模型', () => {
  assert.equal(sourceLine({ id: 'b', kind: 'user', name: 'DeepSeek', paid: true, model: 'deepseek-chat' }), '来自 DeepSeek · deepseek-chat · 付费')
  assert.equal(sourceLine({ id: 'platform', kind: 'platform', name: 'x', paid: false }), '来自 平台模型')
  assert.equal(sourceLine({ id: 's', kind: 'share', name: '官方免费算力', official: true, model: 'qwen3' }), '来自 官方免费算力')
  assert.equal(sourceOf({ model_source: 'x' }), undefined)
  assert.deepEqual(sourceOf({ model_source: { id: 'a', kind: 'user', name: 'A' }, model: 'm-a' }), { id: 'a', kind: 'user', name: 'A', model: 'm-a' })
})

test('N14：平台模型那条不露内部模型 id（message_done 的 model 也不带出来）', () => {
  const s = sourceOf({ model_source: { id: 'platform', kind: 'platform', name: 'platform' }, model: 'qwen3.8-flash-next-gyro-gyro-s' })!
  assert.equal(sourceLine(s), '来自 平台模型')
  assert.equal(sourceLine({ ...s, paid: true }), '来自 平台模型 · 付费')
})

test('message_done 带 model_source：记到这条回复上', () => {
  const { store, ev } = make()
  ev('delta.message_start', { session_id: 'main', message_id: 'a1', role: 'assistant' })
  ev('delta.message_done', { session_id: 'main', message_id: 'a1', status: 'complete', model: 'm-a', model_source: { id: 'a', kind: 'user', name: '来源A', paid: false } })
  const m = store.get('main').messages.find((x) => x.message_id === 'a1')!
  assert.equal(sourceLine(m.model_source!), '来自 来源A · m-a')
})

test('朋友的共享没用上：回复上说明为什么换了来源（Core 给的说明优先）', () => {
  const { store, ev } = make()
  ev('delta.message_start', { session_id: 'main', message_id: 'a2', role: 'assistant' })
  ev('delta.message_done', { session_id: 'main', message_id: 'a2', status: 'complete', model_source: { id: 'platform', kind: 'platform', name: '平台模型',
    instead_of: { id: 's', name: '老王', code: 'daily_limit', note: '共享来源「老王」今天的额度用完了，这条改用「平台模型」回答' } } })
  const m = store.get('main').messages.find((x) => x.message_id === 'a2')!
  assert.equal(fallbackNote(m.model_source!), '共享来源「老王」今天的额度用完了，这条改用「平台模型」回答')
  assert.equal(fallbackNote({ id: 'platform', kind: 'platform', name: 'x', instead_of: { id: 's', name: '老王' } }), '共享来源「老王」暂时用不了，这条改用「平台模型」回答')
  assert.equal(fallbackNote({ id: 'a', kind: 'user', name: 'A' }), '')
})

test('turn_done paid_fallback_needs_ok：失败说明带「换 / 不换」', () => {
  const { store, ev } = make()
  ev('delta.message_start', { session_id: 'main', message_id: 'u1', role: 'user', text: '你好' })
  ev('delta.turn_done', { session_id: 'main', status: 'error', error: 'LLMError', error_kind: 'paid_fallback_needs_ok', error_message: '主力模型「来源A」现在用不了…',
    paid_ask: { source: { id: 'b', name: '来源B' }, primary: { id: 'a', name: '来源A' } } })
  const note = store.get('main').note!
  assert.equal(note.kind, 'failed')
  assert.equal(note.paid_ask?.source.id, 'b')
  assert.deepEqual(paidAskButtons(note.paid_ask!), { allow: '换成「来源B」', never: '不换' })
  assert.equal(paidAskOf({ source: { id: 'b', name: '' } }), undefined)
})

test('官方免费算力：开着一点即用，已加入不再点；关着（默认）整行不展示', () => {
  assert.equal(freeComputeEntry({ state: 'on', name: '官方免费算力', id: null, in_order: false })?.disabled, false)
  assert.equal(freeComputeEntry({ state: 'on', name: '官方免费算力', id: null, in_order: false })?.label, '一键使用')
  assert.equal(freeComputeEntry({ state: 'on', name: '官方免费算力', id: 's1', in_order: true })?.disabled, true)
  // 用户 11-10 21:27 定：本阶段不开放、不展示——关着或 models.list 不带这个字段时不画这一行，也没有「即将开放」
  assert.equal(freeComputeEntry({ state: 'off' }), null)
  assert.equal(freeComputeEntry(undefined), null)
})

test('回复下面只在没用上本该用的来源时说一句：正常用主力来源什么都不显示', () => {
  for (const s of [
    { id: 'platform', kind: 'platform', name: '平台模型' },
    { id: 'b', kind: 'user', name: 'DeepSeek', paid: true, model: 'deepseek-chat' },
    { id: 's', kind: 'share', name: '老王' },
    { id: 's', kind: 'share', name: '老王', instead_of: { id: 'x', name: '' } }, // 没有名字的 instead_of 不算
  ]) assert.equal(fallbackNote(s), '')
})

test('发图前：先用的模型看不了图、也没有别的来源能转述才提示只送文字', () => {
  const tip = visionTip({ sees: false, describer: null })
  assert.ok(tip.length > 0)
  for (const word of ['模型', '文字', '设置']) assert.ok(tip.includes(word), tip)
  assert.equal(visionTip({ sees: false, describer: 'qwen-vl' }), '') // 有来源先转成文字，不打扰
  assert.equal(visionTip({ sees: null, describer: null }), '') // 来源没说：照常送图
  assert.equal(visionTip({ sees: true, describer: null }), '')
  assert.equal(visionTip(null), '')
})

test('刷新后上一轮的失败说明和「换 / 不换」照样挂出来（G-D26-21）', async () => {
  const ask = { source: { id: 'b', name: 'DeepSeek' }, primary: { id: 's', name: '老王' } }
  const te = { kind: 'paid_fallback_needs_ok', message: '朋友的共享失效了', detail: 'kicked', paid_ask: ask }
  const u = { message_id: 'u1', role: 'user', text: '你好', turn_error: te }
  // 一个字都没写出来：会话下挂 failed 提示
  const r = turnErrorRestore([u])
  assert.deepEqual(r.note, { kind: 'failed', after: 'u1', reason: '朋友的共享失效了', detail: 'kicked', paid_ask: ask })
  // 留下半截：说明挂在那条上
  const half = turnErrorRestore([u, { message_id: 'a1', role: 'assistant', text: '我先', status: 'failed' }])
  assert.equal(half.note, undefined)
  assert.equal(half.messages[1].fail_reason, '朋友的共享失效了')
  assert.deepEqual(half.messages[1].paid_ask, ask)
  // 之后已经正常答了（重试过）、或更早一轮的：不管
  assert.equal(turnErrorRestore([u, { message_id: 'a2', role: 'assistant', text: '好的' }]).note, undefined)
  assert.equal(turnErrorRestore([u, { message_id: 'a2', role: 'assistant', text: '好的' }, { message_id: 'u2', role: 'user', text: '再问' }]).note, undefined)
  // 用户选过「不换」：Core 不再带 paid_ask，只剩说明
  assert.equal(turnErrorRestore([{ ...u, turn_error: { message: '朋友的共享失效了' } }]).note?.paid_ask, undefined)
  // store：chat.history 重拉后 note 回来
  let fn: (e: any) => void = () => {}
  const c: any = { on: (f: any) => { fn = f }, request: async () => ({ messages: [{ ...u, presentations: [], created_at: 1 }] }), session: { node_id: 'n' } }
  const store = new ChatStore(c)
  void fn
  await store.load(null)
  const s = store.get(null)
  assert.equal(s.note?.kind, 'failed')
  assert.deepEqual(s.note?.paid_ask, ask)
})

test('后台也用付费 key：今天用量、约多少钱、上限、到了上限的说明', () => {
  const v = { on: true, asked: true, cap: 2_000_000, cap_default: 2_000_000, today: 123_000, cost: { amount: 0.25, currency: 'CNY' }, cap_cost: { amount: 4.8, currency: 'CNY' }, held: null }
  assert.equal(money(v.cost), '约 ¥0.25')
  assert.equal(money(null), '')
  assert.equal(todayLine(v), '今天已用 12.3 万 额度（约 ¥0.25）')
  assert.equal(todayLine({ ...v, cost: null }), '今天已用 12.3 万 额度') // 认不出价就不写钱数
  assert.equal(capLabel(2_000_000, v), '200 万 额度（约 ¥4.80）（默认）')
  assert.equal(capLabel(5_000_000, v), '500 万 额度')
  assert.equal(capLabel(0, v), '不限')
  assert.equal(heldLine(v), '')
  assert.equal(heldLine({ ...v, held: 'cap' }), '今天后台花到你定的上限了，我明天接着做。')
  assert.equal(heldLine({ ...v, on: false, held: 'off' }), '')
})
