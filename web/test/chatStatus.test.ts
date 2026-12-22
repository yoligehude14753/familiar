// 干什么：A:chat-status 工作状态的 store 回放测试（点子执行会话先收到 working 再打开、todo / 投递补发不亮状态、hello_ok 快照清空）。
// 怎么跑（web/ 下）：npx rolldown test/chatStatus.test.ts --file /tmp/chatStatus.test.mjs --platform node && node --test /tmp/chatStatus.test.mjs
// 需要：web/node_modules；不连 Core，用假 client 喂事件。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ChatStore } from '../src/lib/chat'

test('灵感只绑定当前消息；发送后普通消息不继承', async () => {
  const requests: Record<string, unknown>[] = []
  const c: any = { on: () => () => {}, session: { node_id: 'fixture' }, request: async (_: string, params: Record<string, unknown>) => { requests.push(params); return { message_id: `m${requests.length}`, session_id: 'main' } } }
  const store = new ChatStore(c)
  await store.send('main', '提案', false, undefined, undefined, ['b-318'])
  await store.send('main', '普通消息')
  assert.deepEqual(requests[0].inspiration_ids, ['b-318'])
  assert.equal('inspiration_ids' in requests[1], false)
  assert.deepEqual(store.get('main').messages[0].inspiration_ids, ['b-318'])
})

test('灵感失败的草稿重发仍携带原引用和附件', async () => {
  const requests: Record<string, unknown>[] = []
  const c: any = { on: () => () => {}, session: { node_id: 'fixture' }, request: async (_: string, params: Record<string, unknown>) => { requests.push(params); if (requests.length === 1) throw new Error('fixture failure'); return { message_id: 'm2', session_id: 'fixture-side' } } }
  const store = new ChatStore(c)
  const file: any = { file_id: 'file-fixture', name: 'brief.txt' }
  await assert.rejects(store.send(null, '提案', true, undefined, [file], ['b-318']))
  const failed = store.get('new').messages[0]
  await store.resendDraft(failed)
  assert.deepEqual(requests[1].inspiration_ids, ['b-318'])
  assert.deepEqual(requests[1].items, [{ type: 'text', text: '提案' }, { type: 'file', file_id: 'file-fixture' }])
})

function make() {
  let fn: (e: any) => void = () => {}
  const c: any = { on: (f: any) => { fn = f }, request: async () => ({}), session: { node_id: 'n' } }
  const store = new ChatStore(c)
  return { store, ev: (event: string, payload: any) => fn({ event, payload, ts_ms: Date.now() }) }
}

test('其他设备的用户消息事件保留灵感引用供重试', () => {
  const { store, ev } = make()
  ev('delta.message_start', { session_id: 'main', message_id: 'remote-user', role: 'user', text: '提案', inspiration_ids: ['b-318'] })
  assert.deepEqual(store.get('main').messages[0].inspiration_ids, ['b-318'])
})

test('点子执行：working 早于打开会话到达，打开后仍是努力工作中', () => {
  const { store, ev } = make()
  ev('_connected', { active_streams: [], status: [] })
  ev('agent.status', { session_id: 's_idea', activity: 'working', background: 0 }) // ideas.execute 返回前回合已开跑
  assert.equal(store.busy('s_idea'), 'working')
  ev('delta.message_start', { session_id: 's_idea', message_id: 'm1', role: 'assistant', origin: 'idea' })
  ev('agent.status', { session_id: 's_idea', activity: 'idle', background: 0 })
  ev('delta.turn_done', { session_id: 's_idea', status: 'done', origin: 'idea' })
  assert.equal(store.busy('s_idea'), 'idle')
})

test('别的端发起的一轮：连上之后才开始，working 一到就算进行中（停止键），idle 收起；停止中的不被迟到的 working 亮回（N9）', async () => {
  const { store, ev } = make()
  ev('_connected', { active_streams: [], status: [] }) // 这端先连上，另一端之后才在这个旁聊发消息；这端后来才打开它（用户消息事件到时还没打开过）
  assert.equal(store.get('s_t5').streaming, false)
  ev('agent.status', { session_id: 's_t5', activity: 'working', background: 0 })
  assert.equal(store.get('s_t5').streaming, true)
  assert.equal(store.busy('s_t5'), 'working')
  ev('agent.status', { session_id: 's_t5', activity: 'needs_approval', background: 0 })
  assert.equal(store.get('s_t5').streaming, true)
  ev('agent.status', { session_id: 's_t5', activity: 'idle', background: 0 })
  assert.equal(store.get('s_t5').streaming, false)
  ev('agent.status', { session_id: 's_t5', activity: 'working', background: 0 })
  const stop = store.cancel('s_t5')
  ev('agent.status', { session_id: 's_t5', activity: 'working', background: 0 }) // 点了停止、Core 还没确认前又来一条 working
  assert.equal(store.get('s_t5').streaming, false)
  await stop
})

test('todo / 投递回合结束补发的消息不点亮状态', () => {
  const { store, ev } = make()
  ev('_connected', { active_streams: [], status: [] })
  for (const origin of ['todo', 'proactive', 'handoff']) {
    ev('delta.message_start', { session_id: 'main', message_id: `q_${origin}`, role: 'assistant', origin })
    assert.equal(store.busy('main'), 'idle', origin)
    ev('delta.turn_done', { session_id: 'main', status: 'done', origin })
    assert.equal(store.busy('main'), 'idle', origin)
  }
})

test('hello_ok 快照整体替换：不在快照里的会话回到空闲', () => {
  const { store, ev } = make()
  ev('_connected', { active_streams: [], status: [] })
  ev('agent.status', { session_id: 's1', activity: 'working', background: 0 })
  ev('_connected', { active_streams: [], status: [{ session_id: 's2', activity: 'needs_approval', background: 0 }] })
  assert.equal(store.busy('s1'), 'idle')
  assert.equal(store.busy('s2'), 'needs_approval')
})

test('浏览器任务卡还没绑到消息就推进度（host_message_id=null）：不造空消息，页面不崩（冒烟 445975 W4）', () => {
  const { store, ev } = make()
  ev('delta.message_start', { session_id: 'main', message_id: 'u1', role: 'user', text: '用云电脑打开 example.com' })
  ev('delta.presentation', { session_id: 'main', host_message_id: null, presentation_id: 'bt1', kind: 'browser_task', data: { browserTask: { status: 'running' } }, state: {}, update: true })
  const msgs = store.get('main').messages
  assert.equal(msgs.length, 1)
  assert.ok(msgs.every((m) => typeof m.message_id === 'string'))
  // 之后正常绑定到回复消息，再更新能找到那张卡
  ev('delta.presentation', { session_id: 'main', message_id: 'a1', presentation_id: 'bt1', kind: 'browser_task', data: { browserTask: { status: 'running' } }, state: {} })
  ev('delta.presentation', { session_id: 'main', host_message_id: null, presentation_id: 'bt1', kind: 'browser_task', data: { browserTask: { status: 'done' } }, state: {}, update: true })
  const a1 = store.get('main').messages.find((m) => m.message_id === 'a1')!
  assert.equal((a1.presentations[0].data as any).browserTask.status, 'done')
  assert.equal(store.get('main').messages.length, 2)
})
