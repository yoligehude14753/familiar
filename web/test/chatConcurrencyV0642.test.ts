// v0.6.4.2 D1 主聊天并发（Web）：活动 turn 集合派生忙碌态、turn_done 只结算自身 turn、agent.status idle 仅在无活动 turn 时全量收口、
// 迟到 ACK 不复活 streaming、pendingSlash/compacting 清理、重连清 compacting、snapshot 死 requestId 清理、composer 单动作按钮槽。
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { ChatStore } from '../src/lib/chat'

function make(reply: (m: string, p: any) => any = () => ({})) {
  let fn: (e: any) => void = () => {}
  const calls: { m: string; p: any }[] = []
  const pending: { params: any; resolve: (v: any) => void; reject: (e: any) => void }[] = []
  const c: any = {
    on: (f: any) => { fn = f }, onState: () => () => {}, info: { state: 'connected' },
    session: { node_id: 'n', access_token: 'pat' },
    request: (m: string, p: any) => {
      calls.push({ m, p })
      const r = reply(m, p)
      if (m === 'chat.stream.snapshot') return new Promise((resolve, reject) => pending.push({ params: p, resolve, reject }))
      if (r instanceof Error) return Promise.reject(r)
      return Promise.resolve(r)
    },
  }
  const store = new ChatStore(c)
  return { store, calls, pending, ev: (event: string, payload: any) => fn({ type: 'event', event, payload, seq: 0, ts_ms: Date.now() }) }
}

test('并发两轮：turn_done 只结算自身 turn，兄弟流保持 streaming，agent.status idle 不把全量消息收掉', () => {
  const { store, ev } = make()
  ev('_connected', { active_streams: [], status: [] })
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u1', text: '问一' })
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u2', text: '问二' })
  ev('delta.message_start', { session_id: 's1', role: 'assistant', message_id: 'a1', turn_id: 'u1', text: '' })
  ev('delta.message_start', { session_id: 's1', role: 'assistant', message_id: 'a2', turn_id: 'u2', text: '' })
  const st = store.get('s1')
  assert.equal(st.streaming, true)
  assert.equal(st.messages.find((m) => m.message_id === 'a1')!.streaming, true)
  assert.equal(st.messages.find((m) => m.message_id === 'a2')!.streaming, true)
  // 过期 / 早到的 idle 不能把并发兄弟流全量结算掉
  ev('agent.status', { session_id: 's1', activity: 'idle', background: 0 })
  assert.equal(store.get('s1').streaming, true)
  assert.equal(store.get('s1').messages.find((m) => m.message_id === 'a2')!.streaming, true)
  // 只结束第一轮
  ev('delta.turn_done', { session_id: 's1', turn_id: 'u1', status: 'done', origin: 'chat' })
  assert.equal(store.get('s1').streaming, true)
  assert.notEqual(store.get('s1').messages.find((m) => m.message_id === 'a1')!.streaming, true)
  assert.equal(store.get('s1').messages.find((m) => m.message_id === 'a2')!.streaming, true)
  // 最后一轮结束才整套收口
  ev('delta.turn_done', { session_id: 's1', turn_id: 'u2', status: 'done', origin: 'chat' })
  assert.equal(store.get('s1').streaming, false)
  assert.equal(store.busy('s1'), 'idle')
  assert.notEqual(store.get('s1').messages.find((m) => m.message_id === 'a2')!.streaming, true)
})

test('并发修订的回执换成真实消息编号，最后一轮结束后恢复空闲', async () => {
  const session_id = 's1'
  const { store, ev } = make((method, p) => method === 'brief.revise'
    ? { session_id, message_id: 'msg_' + p.input_message_id, user_text: p.goal, queued: false, delivery: 'start' }
    : {})
  await Promise.all(['A', 'B'].map(input_message_id => store.send(session_id, '重来', false, undefined, undefined, undefined,
    { input_message_id, goal: '修订' + input_message_id }, 'brief.revise')))
  assert.deepEqual(store.get(session_id).messages.map(m => [m.message_id, m.text]), [['msg_A', '修订A'], ['msg_B', '修订B']])
  ev('delta.turn_done', { session_id, turn_id: 'msg_B', status: 'done', origin: 'chat' })
  assert.equal(store.busy(session_id), 'working')
  assert.equal(store.get(session_id).streaming, true)
  ev('delta.turn_done', { session_id, turn_id: 'msg_A', status: 'done', origin: 'chat' })
  assert.equal(store.busy(session_id), 'idle')
  ev('agent.status', { session_id, activity: 'idle', background: 0 })
  assert.equal(store.busy(session_id), 'idle')
  assert.equal(store.get(session_id).streaming, false)
})

for (const sibling of [false, true]) {
  test(`两次修订均在 idle 后过期，${sibling ? '保留新开的回复' : '最后一次失败后立即恢复发送'}`, async () => {
    const session_id = 'main'
    const rejects: ((reason: unknown) => void)[] = []
    const { store, ev } = make(method => method === 'brief.revise'
      ? new Promise((_, reject) => rejects.push(reject)) : {})
    const start = (id: string) => {
      ev('delta.message_start', { session_id, role: 'user', message_id: id, text: id })
      ev('delta.message_start', { session_id, role: 'assistant', message_id: 'reply_' + id, turn_id: id })
    }
    ev('agent.status', { session_id, activity: 'working', background: 0 })
    start('A')
    start('B')
    const pending = ['A', 'B'].map(input_message_id => store.send(session_id, '重来', false, undefined, undefined, undefined,
      { input_message_id, goal: '修订' + input_message_id }, 'brief.revise'))
    for (const turn_id of ['A', 'B']) ev('delta.turn_done', { session_id, turn_id, status: 'done', origin: 'chat' })
    ev('agent.status', { session_id, activity: 'idle', background: 0 })
    rejects[0]({ code: 'not_found' })
    await assert.rejects(pending[0], { code: 'not_found' })
    assert.equal(store.busy(session_id), 'working')
    if (sibling) start('C')
    rejects[1]({ code: 'not_found' })
    await assert.rejects(pending[1], { code: 'not_found' })
    assert.equal(store.busy(session_id), sibling ? 'working' : 'idle')
    assert.equal(store.get(session_id).streaming, sibling)
    assert.equal(store.get(session_id).messages.filter(m => m.error).length, 2)
  })
}

for (const early of ['开始', '开始和结束', '仅结束']) {
  test(`修订的${early}事件先到，回执不重复消息、不复活已结束的回合`, async () => {
    const session_id = 's1', message_id = 'msg_A', user_text = '按这个理解重新来：新目标'
    let ack!: (v: unknown) => void
    const { store, ev } = make(method => method === 'brief.revise' ? new Promise(resolve => { ack = resolve }) : {})
    const sending = store.send(session_id, '重来', false, undefined, undefined, undefined,
      { input_message_id: 'A', goal: '新目标' }, 'brief.revise')
    if (early !== '仅结束') {
      ev('delta.message_start', { session_id, message_id, role: 'user', text: user_text })
      ev('delta.message_start', { session_id, message_id: 'reply_A', role: 'assistant', turn_id: message_id })
    }
    const doneFirst = early !== '开始'
    const finish = () => ev('delta.turn_done', { session_id, turn_id: message_id, status: 'done', origin: 'chat' })
    if (doneFirst) finish()
    ack({ session_id, message_id, user_text, queued: false, delivery: 'start' })
    await sending
    assert.equal(store.get(session_id).streaming, !doneFirst)
    assert.deepEqual(store.get(session_id).messages.filter(m => m.role === 'user').map(m => [m.message_id, m.text]), [[message_id, user_text]])
    if (!doneFirst) finish()
    assert.equal(store.busy(session_id), 'idle')
  })
}

test('排队修订不占活动名额，队列使用实际发送的正文', async () => {
  const session_id = 's1', user_text = '按这个理解重新来：新目标'
  const { store, ev } = make(method => method === 'brief.revise'
    ? { session_id, message_id: 'msg_A', user_text, queued: true, delivery: 'queue' } : {})
  ev('delta.message_start', { session_id, role: 'user', message_id: 'msg_B', text: '另一件事' })
  await store.send(session_id, '重来', false, undefined, undefined, undefined, { input_message_id: 'A' }, 'brief.revise')
  assert.equal(store.busy(session_id), 'working')
  assert.deepEqual(store.get(session_id).queue.map(m => [m.message_id, m.text]), [['msg_A', user_text]])
  ev('delta.turn_done', { session_id, turn_id: 'msg_B', status: 'done', origin: 'chat' })
  assert.equal(store.busy(session_id), 'idle')
})

test('迟到 ACK 不把已 turn_done 的会话重新点成 streaming', async () => {
  let releaseAck: (v: any) => void = () => {}
  const { store, ev } = make((m) => {
    if (m === 'chat.stream') return new Promise((resolve) => { releaseAck = resolve })
    return {}
  })
  ev('_connected', { active_streams: [], status: [] })
  const sending = store.send('s1', '会迟到的消息')
  // 拿到本次的 client_message_id（乐观请求令牌）
  await new Promise((r) => setTimeout(r, 0))
  const cmid = (store as any).activeTurns.get('s1') ? [...(store as any).activeTurns.get('s1')][0] : ''
  assert.ok(cmid)
  ev('delta.turn_done', { session_id: 's1', user_message_id: cmid, status: 'done', origin: 'chat' })
  assert.equal(store.get('s1').streaming, false)
  releaseAck({ message_id: cmid, session_id: 's1' })
  await sending
  assert.equal(store.get('s1').streaming, false, '迟到的 ACK 不得复活 streaming')
})

test('pendingSlash / compacting 不阻塞 idle / turn_done 清理；重连清 compacting', async () => {
  const { store, ev } = make((m) => (m === 'chat.stream' ? { message_id: null, session_id: 's1', status: 'running' } : {}))
  ev('_connected', { active_streams: [], status: [] })
  ev('delta.compaction_started', { session_id: 's1' })
  assert.equal(store.get('s1').compacting, true)
  ev('agent.status', { session_id: 's1', activity: 'idle', background: 0 })
  assert.equal(store.get('s1').compacting, false)
  assert.equal(store.get('s1').streaming, false)
  // 斜杠命令运行中 + compaction started：turn_done 到了也要清理
  ev('delta.compaction_started', { session_id: 's1' })
  await store.send('s1', '/compact')
  ev('delta.turn_done', { session_id: 's1', status: 'cancelled', origin: 'chat' })
  assert.equal(store.get('s1').compacting, false)
  assert.equal(store.get('s1').streaming, false)
  // 重连清 compacting
  ev('delta.compaction_started', { session_id: 's1' })
  ev('_connected', { active_streams: [], status: [{ session_id: 's1', activity: 'idle', background: 0 }] })
  assert.equal(store.get('s1').compacting, false)
})

test('Core 返回 queued/preempted 回执按真实状态更新（不预先强走旧队列）；send 不重置 hasMore', async () => {
  const { store, ev } = make((m, p) => {
    if (m === 'chat.history') return { messages: [{ message_id: 'h1', role: 'assistant', text: '旧回复', presentations: [], created_at: 1 }], has_more: true }
    if (m === 'chat.stream') return { message_id: p.client_message_id, session_id: 's1', queued: true, delivery: 'queue', admission: 'preempt', preempted: 'turn_x' }
    return {}
  })
  ev('_connected', { active_streams: [], status: [] })
  await store.load('s1')
  assert.equal(store.get('s1').hasMore, true)
  ev('delta.message_start', { session_id: 's1', role: 'assistant', message_id: 'a0', turn_id: 't_old', streaming: true })
  await store.send('s1', '排在满额队列里')
  const st = store.get('s1')
  assert.equal(st.hasMore, true, '乐观 send 不能把 hasMore 重置成 false')
  assert.equal(st.queue.length, 1)
  assert.equal(st.queue[0].delivery, 'queue')
})

test('snapshotStream 清掉被拒 / 已结束流的死 requestId', async () => {
  const { store, ev, pending } = make()
  ev('_connected', { active_streams: [], status: [] })
  const identity = { epoch: 'e1', session_id: 's1', turn_id: 't1', message_id: 'a1', generation: 'g1' }
  ev('delta.message_start', { ...identity, role: 'assistant', text: '' })
  assert.equal(pending.length, 1)
  // 快照回来时请求身份已不匹配预期（被拒）：清掉死 requestId，后续帧可按新订阅重新取
  pending[0].resolve({ type: 'stream.snapshot', ...identity, generation: 'g_other', request_id: 'wrong-request', state: 'streaming', channels: {} })
  await new Promise((r) => setTimeout(r, 0))
  assert.equal((store as any).streamRequests.get('a1'), undefined)
})

test('Chat.tsx 右侧 composer 永远只有一个动作按钮槽；个人核不调 member.me；非开发者不挂 ContextInspector', () => {
  const chat = readFileSync(resolve('src/pages/Chat.tsx'), 'utf8')
  const composer = chat.slice(chat.indexOf('export function Composer'))
  // 动作槽内互斥渲染发送 / 暂停按钮，不再在槽外并排渲染 key="stop"
  assert.ok(composer.includes('(!onCancelEdit && !hasInput && stopMode) ?'))
  assert.ok(composer.includes('<span className="send-slot">'))
  assert.ok(!composer.includes('{stopMode && <button key="stop"'))
  // 非群聊 / 个人核（teamOn === false）不查 member.me
  assert.ok(chat.includes("member = useQuery<{ me: { member_id: string } }>('member.me', {}, ['modules.updated'], !!(teamOn && isGroup && online && !touring))"))
  assert.ok(chat.includes("!teamOn || member.data?.me?.member_id === 'mem_owner'"))
  // ContextInspector 只在开发者模式下挂载
  assert.ok(chat.includes('{isDevMode() && !m.streaming && stableId(m.message_id)'))
})

test('只有上传失败的附件才可重试，成功附件不受禁用按钮的透明度影响', () => {
  const chat = readFileSync(resolve('src/pages/Chat.tsx'), 'utf8')
  const strip = chat.slice(chat.indexOf('function AttachStrip('), chat.indexOf('function UserAttachments('))
  assert.match(strip, /d\.status === 'error'\s*\? <button[^>]+className="attach-body"[^]*?s\.retry\(k, d\.id\)[^]*?: <div className="attach-body">\{content\}<\/div>/)
  assert.doesNotMatch(strip, /disabled=/)
  assert.ok(strip.includes('fmtSize(d.size)') && strip.includes('s.remove(k, d.id)'))
})
