// 验证真实 ChatStore 的 v2 订阅、重连、快照与持久终态协调。
// 运行：web/test/run_all.sh chatStreamV2
// 需要：web/node_modules；使用内存 RPC，不连接线上。
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ChatStore } from '../src/lib/chat'
import { CoreError } from '../src/lib/client'

const identity = { epoch: 'epoch-1', session_id: 'side-1', turn_id: 'turn-1', message_id: 'msg-1', generation: 'gen-1' }
const snapshot = (request_id: string, text = '', extra: any = {}) => ({ type: 'stream.snapshot', ...identity, request_id, state: 'streaming', channels: { text: { text, end: new TextEncoder().encode(text).length } }, ...extra })
const tick = () => new Promise((resolve) => setTimeout(resolve, 0))
function setup() {
  let listener: (e: any) => void = () => {}
  const pending: { params: any; resolve: (snapshot: any) => void; reject: (error: any) => void }[] = []
  const calls: { method: string; params: any }[] = []
  let history: any = { messages: [] }
  const client: any = { session: { node_id: 'node-1' }, on: (fn: any) => { listener = fn }, request: async (method: string, params: any) => {
    calls.push({ method, params })
    if (method === 'chat.stream.snapshot') return new Promise((resolve, reject) => pending.push({ params, resolve, reject }))
    if (method === 'chat.history') return history
    if (method === 'sessions.list') return { sessions: [] }
    if (method === 'approvals.list') return { approvals: [] }
    return {}
  } }
  const store = new ChatStore(client)
  const event = (event: string, payload: any) => listener({ type: 'event', event, payload, seq: 0, ts_ms: 1 })
  const start = () => event('delta.message_start', { ...identity, role: 'assistant' })
  const frame = (request: number, start: number, text: string, extra: any = {}) => event('stream.frame', { type: 'stream.frame', ...identity, request_id: pending[request].params.request_id, channel: 'text', start, end: start + new TextEncoder().encode(text).length, text, ...extra })
  const text = () => store.get(identity.session_id).messages.find((m) => m.message_id === identity.message_id)?.text
  return { store, pending, calls, event, start, frame, text, setHistory: (next: any) => { history = next } }
}

test('整条投递不订阅临时帧，终态正文直接可读', async () => {
  const t = setup()
  const message = { session_id: identity.session_id, message_id: identity.message_id, role: 'assistant' }
  t.event('delta.message_start', message)
  assert.equal(t.pending.length, 0)
  t.setHistory({ messages: [{ ...message, text: '周报已生成', presentations: [], created_at: 1 }] })
  t.event('delta.message_done', { ...message, status: 'complete', text: '周报已生成' })
  t.event('delta.turn_done', { session_id: identity.session_id, source: 'reply', status: 'done', turn_id: 'previous' })
  await tick()
  assert.equal(t.text(), '周报已生成')
  assert.equal(t.pending.length, 0)
  assert.equal(t.store.busy(identity.session_id), 'idle')
  assert.equal(t.store.get(identity.session_id).streaming, false)
})

test('订阅超时后重连仍能补领同一条消息', async () => {
  const t = setup()
  t.start()
  t.pending[0].reject(new CoreError('timeout'))
  await tick()
  t.event('_connected', { active_streams: [identity] })
  assert.equal(t.pending.length, 2)
  t.pending[1].resolve(snapshot(t.pending[1].params.request_id, '补回的正文'))
  await tick()
  assert.equal(t.text(), '补回的正文')
})

test('v2 快照等待期间到达的 UTF-8 帧在快照后应用，重复帧不重复追加', async () => {
  const t = setup(); t.start()
  assert.equal(t.pending.length, 1)
  t.frame(0, 3, '好')
  t.pending[0].resolve(snapshot(t.pending[0].params.request_id, '你'))
  await tick()
  assert.equal(t.text(), '你好')
  t.frame(0, 3, '好')
  assert.equal(t.text(), '你好')
  t.frame(0, 9, '!')
  assert.equal(t.pending.length, 2)
  t.pending[1].resolve(snapshot(t.pending[1].params.request_id, '你好呀!'))
  await tick()
  assert.equal(t.text(), '你好呀!')
})

test('断线重连更换订阅号，拒绝旧连接快照与帧', async () => {
  const t = setup(); t.start()
  t.event('_disconnected', {})
  t.event('_connected', { active_streams: [identity] })
  assert.equal(t.pending.length, 2)
  t.pending[1].resolve(snapshot(t.pending[1].params.request_id, '当前'))
  await tick()
  t.pending[0].resolve(snapshot(t.pending[0].params.request_id, '旧数据'))
  t.frame(0, 6, '旧帧')
  await tick()
  assert.equal(t.text(), '当前')
})

test('断线时漏掉终态，重连的空闲快照和历史不会重新订阅或点亮旧流', async () => {
  const t = setup(), { session_id, message_id } = identity
  t.store.setActive(session_id)
  t.event('agent.status', { session_id, activity: 'working', turn: { phase: 'writing', text: '正在写回复' } })
  t.start()
  t.event('_disconnected', {})
  t.setHistory({ messages: [{ message_id, role: 'assistant', text: '完整结果', presentations: [], created_at: 1 }] })
  t.event('_connected', { active_streams: [], status: [{ session_id, activity: 'idle' }] })
  await tick()
  assert.equal(t.pending.length, 1)
  t.pending[0].resolve(snapshot(t.pending[0].params.request_id, '过期的半句'))
  await tick()
  t.start() // 补推旧的 message_start，不能把已退役的流当成新回合
  assert.equal(t.pending.length, 1)
  assert.equal(t.text(), '完整结果')
  assert.equal(t.store.busy(session_id), 'idle')
  assert.equal(t.store.get(session_id).streaming, false)
  assert.equal(t.store.turnStatus(session_id), null)
})

for (const end of ['agent.status', 'delta.turn_done']) {
  test(end + ' 已结束但漏了 message_done，迟到的快照和临时帧不能复活该回合', async () => {
    const t = setup(), { session_id, turn_id } = identity
    t.event('agent.status', { session_id, activity: 'working' })
    t.start()
    t.event(end, end === 'agent.status' ? { session_id, activity: 'idle' } : { session_id, turn_id, origin: 'chat', status: 'done' })
    t.pending[0].resolve(snapshot(t.pending[0].params.request_id, '旧'))
    await tick()
    t.frame(0, 3, '帧')
    assert.equal(t.store.busy(session_id), 'idle')
    assert.equal(t.store.get(session_id).streaming, false)
    assert.equal(t.text(), '')
  })
}

test('message_done 以持久历史校准最后丢失的帧，并禁止迟到帧复活', async () => {
  const t = setup(); t.start()
  t.pending[0].resolve(snapshot(t.pending[0].params.request_id, '半截'))
  await tick()
  t.setHistory({ messages: [{ message_id: identity.message_id, role: 'assistant', text: '完整结果', presentations: [], created_at: 1, reasoning: [{ reasoning_id: 'r', text: '最终思考' }] }] })
  t.event('delta.message_done', { ...identity, status: 'complete', channel_ends: { text: 12 } })
  await tick()
  assert.equal(t.text(), '完整结果')
  t.frame(0, 6, '迟到')
  assert.equal(t.text(), '完整结果')
  assert.equal(t.store.get(identity.session_id).messages[0].streaming, undefined)
})

test('message_patch 替换正文但不重开消息', async () => {
  const t = setup(); t.start()
  t.pending[0].resolve(snapshot(t.pending[0].params.request_id, '原文'))
  await tick()
  t.setHistory({ messages: [{ message_id: identity.message_id, role: 'assistant', text: '原文', presentations: [], created_at: 1 }] })
  t.event('delta.message_done', { ...identity, status: 'complete', channel_ends: { text: 6 } })
  await tick()
  t.event('delta.message_patch', { session_id: identity.session_id, message_id: identity.message_id, generation: identity.generation, text: '改写后' })
  assert.equal(t.text(), '改写后')
  assert.equal(t.store.get(identity.session_id).messages[0].streaming, undefined)
  assert.equal(t.pending.length, 1)
})

test('删除优先于在途快照和重放开始事件', async () => {
  const t = setup(); t.start()
  t.event('message.deleted', identity)
  t.pending[0].resolve(snapshot(t.pending[0].params.request_id, '已删除正文'))
  t.start()
  await tick()
  assert.equal(t.text(), undefined)
  assert.equal(t.pending.length, 1)
})

test('冷启动历史中的 v2 在途身份能建立订阅且思考段保留持久结束时间', async () => {
  const t = setup()
  t.setHistory({ messages: [{ ...identity, role: 'assistant', text: '', streaming: true, presentations: [], created_at: 1 }] })
  await t.store.load(identity.session_id)
  assert.equal(t.pending.length, 1)
  t.event('delta.reasoning_done', { ...identity, reasoning_id: 'r', ended_at: 99 })
  t.pending[0].resolve(snapshot(t.pending[0].params.request_id, '结果', { channels: { text: { text: '结果', end: 6 }, 'reasoning:r': { text: '思考', end: 6 } } }))
  await tick()
  assert.deepEqual(t.store.get(identity.session_id).messages[0].reasoning?.map((r) => [r.text, r.ended_at]), [['思考', 99]])
})


test('重连中途：新快照覆盖、之后的帧接上，不重复也不丢段', async () => {
  const t = setup(); t.start()
  t.pending[0].resolve(snapshot(t.pending[0].params.request_id, '你'))
  await tick()
  t.event('_disconnected', {})
  t.event('_connected', { epoch: identity.epoch, active_streams: [identity] })
  t.frame(1, 6, '呀')
  t.pending[1].resolve(snapshot(t.pending[1].params.request_id, '你好'))
  await tick()
  assert.equal(t.text(), '你好呀')
  t.frame(1, 6, '呀')
  assert.equal(t.text(), '你好呀')
})

test('多段回合：tool_calls 结束第一段后第二段独立订阅、各自成文', async () => {
  const t = setup(); t.start()
  t.pending[0].resolve(snapshot(t.pending[0].params.request_id, '第一段'))
  await tick()
  t.setHistory({ messages: [{ message_id: identity.message_id, role: 'assistant', text: '第一段', presentations: [], created_at: 1 }] })
  t.event('delta.message_done', { ...identity, status: 'tool_calls', channel_ends: { text: 9 } })
  await tick()
  const second = { ...identity, message_id: 'msg-2', generation: 'gen-2' }
  t.event('delta.message_start', { ...second, role: 'assistant', stream_mode: 'v2' })
  assert.equal(t.pending.length, 2)
  assert.equal(t.pending[1].params.message_id, 'msg-2')
  t.pending[1].resolve({ ...snapshot(t.pending[1].params.request_id, '第二段'), ...second })
  await tick()
  const messages = t.store.get(identity.session_id).messages
  assert.equal(messages.find((m) => m.message_id === 'msg-1')?.text, '第一段')
  assert.equal(messages.find((m) => m.message_id === 'msg-2')?.text, '第二段')
})
