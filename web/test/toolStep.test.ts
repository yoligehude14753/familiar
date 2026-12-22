// 干什么：多步任务的工具步活动行（lib/toolStep + ChatStore 回放）：Core 先发 message_done(status=tool_calls) 再发 tool_started，正文写完后活动行仍在；
//         回合结束 / 出错 / 取消 / Core 确认空闲 / 重连后空闲 / 点停止一定收起，停止失败原样还原；chat.history 恢复不出现假的进行中。
// 怎么跑（web/ 下）：npx rolldown test/toolStep.test.ts --file /tmp/toolStep.test.mjs --platform node && node --test /tmp/toolStep.test.mjs
// 需要：web/node_modules；不连 Core，用假 client 喂事件。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ChatStore } from '../src/lib/chat'
import { live, runningTool, settle, stepShown, stepStarted, stopTools } from '../src/lib/toolStep'
import type { Message } from '../src/lib/types'

function make(handle: (method: string, params: any) => any = () => ({})) {
  let fn: (e: any) => void = () => {}
  const c: any = { on: (f: any) => { fn = f }, request: async (m: string, p: any) => handle(m, p), session: { node_id: 'n' } }
  const store = new ChatStore(c)
  return { store, ev: (event: string, payload: any) => fn({ event, payload, ts_ms: Date.now() }) }
}

const msg = (store: ChatStore, id: string) => store.get('main').messages.find((m) => m.message_id === id)!

/** 一轮：用户消息 → 第一步正文「我去查一下」+ 工具 browser.search 开跑（Core 的顺序） */
function stepRunning(ev: (e: string, p: any) => void, text = '我去查一下') {
  ev('_connected', { active_streams: [], status: [] })
  ev('delta.message_start', { session_id: 'main', message_id: 'u1', role: 'user', text: '帮我查查' })
  ev('agent.status', { session_id: 'main', activity: 'working', background: 0 })
  ev('delta.message_start', { session_id: 'main', message_id: 'a1', role: 'assistant' })
  ev('delta.message_done', { session_id: 'main', message_id: 'a1', status: 'tool_calls', text })
  ev('delta.tool_started', { session_id: 'main', message_id: 'a1', tool_call_id: 't1', name: 'browser.search', args: {} })
}

test('message_done(tool_calls) 之后工具在跑：活动行还在，不出流式光标', () => {
  const { store, ev } = make()
  stepRunning(ev)
  const m = msg(store, 'a1')
  assert.equal(m.streaming, false)
  assert.equal(m.stepping, true)
  assert.equal(runningTool(m)?.name, 'browser.search')
  ev('delta.tool_completed', { session_id: 'main', message_id: 'a1', tool_call_id: 't1', status: 'ok' })
  assert.equal(runningTool(msg(store, 'a1')), undefined)
})

test('没有正文的工具步：工具跑着时仍显示（只剩活动行）', () => {
  const { store, ev } = make()
  stepRunning(ev, '')
  const m = msg(store, 'a1')
  assert.equal(m.text, '')
  assert.equal(stepShown(m), true)
  assert.equal(runningTool(m)?.name, 'browser.search')
  ev('delta.tool_completed', { session_id: 'main', message_id: 'a1', tool_call_id: 't1', status: 'ok' })
  assert.equal(stepShown(msg(store, 'a1')), false)
})

test('message_done(complete) 不进工具步', () => {
  const { store, ev } = make()
  ev('delta.message_start', { session_id: 'main', message_id: 'a1', role: 'assistant' })
  ev('delta.message_done', { session_id: 'main', message_id: 'a1', status: 'complete', text: '好的' })
  assert.equal(live(msg(store, 'a1')), false)
})

test('下一步开始：前一步的工具步收起，漏掉的 tool_completed 记成 ok', () => {
  const { store, ev } = make()
  stepRunning(ev)
  ev('delta.message_start', { session_id: 'main', message_id: 'a2', role: 'assistant' })
  const a1 = msg(store, 'a1')
  assert.equal(a1.stepping, false)
  assert.equal(a1.tools![0].status, 'ok')
  assert.equal(runningTool(a1), undefined)
  assert.equal(msg(store, 'a2').streaming, true)
})

for (const status of ['done', 'error', 'cancelled', 'max_steps']) {
  test(`turn_done(${status}) 收起工具步`, () => {
    const { store, ev } = make()
    stepRunning(ev)
    ev('delta.turn_done', { session_id: 'main', status })
    const m = msg(store, 'a1')
    assert.equal(live(m), false)
    assert.equal(runningTool(m), undefined)
    assert.equal(stepShown(m), false)
  })
}

test('Core 确认空闲（agent.status idle）收起工具步', () => {
  const { store, ev } = make()
  stepRunning(ev)
  ev('agent.status', { session_id: 'main', activity: 'idle', background: 0 })
  assert.equal(runningTool(msg(store, 'a1')), undefined)
  assert.equal(store.busy('main'), 'idle')
})

test('重连：hello_ok 快照空闲就收起，仍在忙就留着', () => {
  const idle = make()
  stepRunning(idle.ev)
  idle.ev('_connected', { active_streams: [], status: [] })
  assert.equal(live(msg(idle.store, 'a1')), false)
  const busy = make()
  stepRunning(busy.ev)
  busy.ev('_connected', { active_streams: [], status: [{ session_id: 'main', activity: 'working', background: 0 }] })
  assert.equal(runningTool(msg(busy.store, 'a1'))?.name, 'browser.search')
})

/** message_done 之后按持久历史校准：Core 此时的历史里已有这一步 */
const stepHistory = { messages: [
  { message_id: 'u1', role: 'user', text: '帮我查查', presentations: [], created_at: 1 },
  { message_id: 'a1', role: 'assistant', text: '我去查一下', presentations: [], created_at: 2 },
] }

test('点停止：工具步立刻收起，正文已写完的不标「已停止」', async () => {
  const { store, ev } = make((method) => (method === 'chat.history' ? stepHistory : {}))
  stepRunning(ev)
  await store.cancel('main')
  const m = msg(store, 'a1')
  assert.equal(live(m), false)
  assert.equal(runningTool(m), undefined)
  assert.notEqual(m.status, 'interrupted')
  assert.equal(store.busy('main'), 'idle')
})

test('停止没停下来：工具步和仍在跑的工具原样还原', async () => {
  const { store, ev } = make((method) => { if (method === 'chat.cancel') throw new Error('timeout'); return method === 'chat.history' ? stepHistory : {} })
  stepRunning(ev)
  await store.cancel('main')
  const m = msg(store, 'a1')
  assert.equal(m.streaming, false)
  assert.equal(m.stepping, true)
  assert.equal(runningTool(m)?.name, 'browser.search')
  assert.equal(store.get('main').stopFailed, true)
})

test('chat.history 恢复：历史里的工具即使标着 running 也不出活动行', async () => {
  const history = [
    { message_id: 'u1', role: 'user', text: '帮我查查', presentations: [], created_at: 1 },
    { message_id: 'a1', role: 'assistant', text: '我去查一下', presentations: [], created_at: 2, tools: [{ tool_call_id: 't1', name: 'browser.search', status: 'running' }] },
  ]
  const { store } = make((method) => (method === 'chat.history' ? { messages: history } : {}))
  await store.load('main')
  const m = msg(store, 'a1')
  assert.equal(live(m), false)
  assert.equal(runningTool(m), undefined)
  assert.equal(stepShown(m), false)
})

test('回合进行中重拉历史：本地工具步留着（没正文的步历史里没有也不丢），回合结束照常收起', async () => {
  const history = [
    { message_id: 'u1', role: 'user', text: '帮我查查', presentations: [], created_at: 1 },
    { message_id: 'a1', role: 'assistant', text: '我去查一下', presentations: [], created_at: 2, tools: [{ tool_call_id: 'a1:0', name: 'browser.search', status: 'ok' }] },
  ]
  const { store, ev } = make((method) => (method === 'chat.history' ? { messages: history } : {}))
  stepRunning(ev)
  ev('delta.message_start', { session_id: 'main', message_id: 'a2', role: 'assistant' })
  ev('delta.message_done', { session_id: 'main', message_id: 'a2', status: 'tool_calls' })
  ev('delta.tool_started', { session_id: 'main', message_id: 'a2', tool_call_id: 't2', name: 'browser.browse', args: {} })
  await store.load('main')
  assert.equal(runningTool(msg(store, 'a2'))?.name, 'browser.browse')
  assert.equal(live(msg(store, 'a1')), false)
  ev('delta.turn_done', { session_id: 'main', status: 'done' })
  assert.equal(store.get('main').messages.some(live), false)
})

test('纯函数：settle / stepStarted 不动无关消息', () => {
  const base: Message = { message_id: 'x', role: 'assistant', text: 'a', presentations: [], created_at: 1 }
  assert.equal(settle(base), base)
  const s: Message = { ...base, message_id: 's', stepping: true, tools: [{ tool_call_id: 't', name: 'pam.read', status: 'running' }] }
  assert.deepEqual(stepStarted([s], 's'), [s])
  assert.equal(stepStarted([s], 'other')[0].stepping, false)
  assert.equal(runningTool({ ...s, tools: [{ tool_call_id: 't', name: 'pam.nothing_to_do', status: 'running' }] }), undefined)
})

test('停止键只停这一轮：带手机任务卡的 phone.use 不记成「没拿到结果」，别的在跑的工具照旧 cancelled（R3-01）', () => {
  const m = {
    message_id: 'a1', role: 'assistant', content: '', presentations: [], stepping: true,
    tools: [
      { tool_call_id: 't1', name: 'phone.use', status: 'running', phone: { run_id: 'prun_1', title: '淘宝 · 看物流', state: 'working', started_ms: 1 } },
      { tool_call_id: 't2', name: 'browser.search', status: 'running' },
    ],
  } as unknown as Message
  const s = stopTools(m)
  assert.deepEqual(s.tools!.map((t) => t.status), ['running', 'cancelled'])
  assert.equal(s.tools![0].summary, undefined)
  const only = { ...m, tools: [m.tools![0]] } as Message
  assert.equal(stopTools(only), only)
})
