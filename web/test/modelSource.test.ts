// 干什么：MVP A1 三项的 web 显示——来源行「来自 X · 模型 · 付费」（只在消息菜单里；回复下面只在换了来源时说一句）、被拦在付费来源前的「换 / 不换」、官方免费算力入口开时一点即用、关时不展示；store 回放 message_done / turn_done。
// 怎么跑（web/ 下）：npx rolldown test/modelSource.test.ts --file /tmp/modelSource.test.mjs --platform node && node --test /tmp/modelSource.test.mjs
// 需要：web/node_modules；不连 Core，用假 client 喂事件。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ChatStore } from '../src/lib/chat'
import { draftSourceName, fallbackNote, filterUpstreamModels, formatModelDraft, freeComputeEntry, looksLocalBaseUrl, paidAskButtons, paidAskOf, parseMaxInflight, parseModelDraft, sourceLine, sourceOf, toggleDraftModel, turnErrorRestore, visionTip, type UpstreamModel } from '../src/lib/modelSource'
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

test('草稿解析：换行 / 中英文逗号拆分、去首尾空白、去重保序', () => {
  assert.deepEqual(parseModelDraft(''), [])
  assert.deepEqual(parseModelDraft('   \n\n , ， \t '), [])
  assert.deepEqual(parseModelDraft('gpt-4o'), ['gpt-4o'])
  assert.deepEqual(parseModelDraft(' gpt-4o \n deepseek-chat, qwen-max，glm-4\r\n gpt-4o ,, '), ['gpt-4o', 'deepseek-chat', 'qwen-max', 'glm-4'])
  // 只按换行 / 逗号拆，模型 ID 中间的字符原样保留
  assert.deepEqual(parseModelDraft(' vendor/model:v1 , vendor/model:v2 '), ['vendor/model:v1', 'vendor/model:v2'])
})

test('草稿格式化：1 个单行，多个每行一个；空项与重复项清理', () => {
  assert.equal(formatModelDraft([]), '')
  assert.equal(formatModelDraft(['gpt-4o']), 'gpt-4o')
  assert.equal(formatModelDraft([' gpt-4o ']), 'gpt-4o')
  assert.equal(formatModelDraft(['a', 'b', 'c']), 'a\nb\nc')
  assert.equal(formatModelDraft(['a', '', ' b ', 'a']), 'a\nb')
})

test('勾选 / 取消勾选上游模型：保序去重，不破坏用户手动补充的其他模型', () => {
  // 空草稿勾选第一个
  assert.equal(toggleDraftModel('', 'gpt-4o'), 'gpt-4o')
  // 依次追加
  assert.equal(toggleDraftModel('gpt-4o', 'deepseek-chat'), 'gpt-4o\ndeepseek-chat')
  // 取消中间一个，其余顺序不变
  assert.equal(toggleDraftModel('gpt-4o\ndeepseek-chat\nqwen-max', 'deepseek-chat'), 'gpt-4o\nqwen-max')
  // 手填模型（逗号分隔、小写）与上游勾选混合：手填的留在原位，勾选追加在后面
  const manual = 'my-local-model, gpt-4o'
  const added = toggleDraftModel(manual, 'deepseek-chat')
  assert.deepEqual(parseModelDraft(added), ['my-local-model', 'gpt-4o', 'deepseek-chat'])
  // 再取消上游模型，手填的两个都还在
  assert.equal(toggleDraftModel(added, 'gpt-4o'), 'my-local-model\ndeepseek-chat')
  // 同一个模型勾两次回到原样；空模型 ID 不改变草稿
  assert.equal(toggleDraftModel(toggleDraftModel('a,b', 'c'), 'c'), 'a\nb')
  assert.equal(toggleDraftModel('a,b', '   '), 'a\nb')
})

test('上游模型筛选：按 id / owned_by / name 大小写不敏感，空查询返回全部', () => {
  const models: UpstreamModel[] = [
    { id: 'gpt-4o', owned_by: 'openai', name: 'GPT-4o' },
    { id: 'deepseek-chat', owned_by: 'DeepSeek', name: 'DeepSeek Chat' },
    { id: 'qwen-max', owned_by: 'Alibaba' },
    { id: 'local-model' },
  ]
  assert.deepEqual(filterUpstreamModels(models, '').map((x) => x.id), models.map((x) => x.id))
  assert.deepEqual(filterUpstreamModels(models, '   ').map((x) => x.id), models.map((x) => x.id))
  assert.deepEqual(filterUpstreamModels(models, 'GPT').map((x) => x.id), ['gpt-4o'])
  assert.deepEqual(filterUpstreamModels(models, 'openai').map((x) => x.id), ['gpt-4o'])
  assert.deepEqual(filterUpstreamModels(models, 'deepseek chat').map((x) => x.id), ['deepseek-chat'])
  assert.deepEqual(filterUpstreamModels(models, 'ALIBABA').map((x) => x.id), ['qwen-max'])
  assert.deepEqual(filterUpstreamModels(models, 'local').map((x) => x.id), ['local-model'])
  assert.deepEqual(filterUpstreamModels(models, '  qwen  ').map((x) => x.id), ['qwen-max'])
  assert.deepEqual(filterUpstreamModels(models, 'nothing'), [])
  const copy = filterUpstreamModels(models, '')
  assert.notEqual(copy, models, '返回新数组，不让调用方改到原缓存')
})

test('来源命名：单模型沿用原规则；多模型填名称拼「名称 · 模型ID」、未填用模型 ID、截断 40 字', () => {
  // 单模型：名称 > 预设名 > 模型 ID
  assert.equal(draftSourceName(' My Source ', 'gpt-4o', 1, 'OpenAI'), 'My Source')
  assert.equal(draftSourceName('', 'gpt-4o', 1, 'OpenAI'), 'OpenAI')
  assert.equal(draftSourceName('   ', 'gpt-4o', 1), 'gpt-4o')
  // 多模型：填了名称拼起来；没填名称忽略预设名，直接用模型 ID
  assert.equal(draftSourceName('My API', 'gpt-4o', 2, 'OpenAI'), 'My API · gpt-4o')
  assert.equal(draftSourceName('My API', 'deepseek-chat', 3, 'OpenAI'), 'My API · deepseek-chat')
  assert.equal(draftSourceName('  ', 'gpt-4o', 2, 'OpenAI'), 'gpt-4o')
  assert.equal(draftSourceName('', 'gpt-4o', 8), 'gpt-4o')
  // 截断到 40 字（中文 / 英文都按字符）
  const long = draftSourceName('来'.repeat(50), 'gpt-4o-mini', 2)
  assert.equal(long.length, 40)
  assert.ok(long.startsWith('来'.repeat(10)))
  assert.equal(draftSourceName('', 'm'.repeat(60), 2).length, 40)
  assert.equal(draftSourceName('n'.repeat(60), 'm', 1).length, 40)
})

test('ModelResource UI 辅助：可选 max_inflight 收 1–4096 整数，空 / 越界 / 小数按未填', () => {
  assert.equal(parseMaxInflight(''), null)
  assert.equal(parseMaxInflight('   '), null)
  assert.equal(parseMaxInflight(null), null)
  assert.equal(parseMaxInflight(undefined), null)
  assert.equal(parseMaxInflight('1'), 1)
  assert.equal(parseMaxInflight('64'), 64)
  assert.equal(parseMaxInflight(8), 8)
  assert.equal(parseMaxInflight('0'), null)
  assert.equal(parseMaxInflight('65'), 65)
  assert.equal(parseMaxInflight('4096'), 4096)
  assert.equal(parseMaxInflight('4097'), null)
  assert.equal(parseMaxInflight('2.5'), null)
  assert.equal(parseMaxInflight('abc'), null)
  assert.equal(parseMaxInflight(-3), null)
})

test('本地自有来源识别：本机 / 局域网 / tailnet / .local 地址才给物理并发入口', () => {
  for (const url of [
    'http://localhost:11434/v1', 'http://127.0.0.1:8000/v1', 'http://[::1]:8080/v1',
    'http://192.168.1.9:1234/v1', 'http://10.0.0.5:8000/v1', 'http://172.20.3.4:8000/v1',
    'http://100.100.1.2:8000/v1', 'http://mymac.local:11434/v1',
  ]) assert.equal(looksLocalBaseUrl(url), true, url)
  for (const url of ['https://api.openai.com/v1', 'https://api.deepseek.com', '', null, 'not a url']) {
    assert.equal(looksLocalBaseUrl(url), false, String(url))
  }
})
