// 干什么：Wave 1-C 聊天韧性回归——停止后立即发送只产生一条消息（不同时出现在 messages + queue）、
//   流快照瞬时失败保留 streamRequests 且后续流帧仍能应用、传输断线 / 流空闲超时显示可操作的用户文案而不是原始栈噪声。
// 怎么跑（web/ 下）：bash test/run_all.sh wave1cChatResilience
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ChatStore, sendError, turnEndNote } from '../src/lib/chat'
import { turnErrorRestore } from '../src/lib/modelSource'
import { cleanTurnFailure, isTransportNoise, userMessage } from '../src/lib/errors'

const deferred = <T = unknown>() => {
  let resolve!: (v: T) => void
  let reject!: (e: unknown) => void
  const promise = new Promise<T>((ok, fail) => { resolve = ok; reject = fail })
  return { promise, resolve, reject }
}
const tick = (ms = 10) => new Promise((r) => setTimeout(r, ms))

function chatClient(request: (m: string, p: any) => Promise<any>) {
  let fn: (e: any) => void = () => {}
  const calls: { m: string; p: any }[] = []
  const c: any = {
    on: (f: any) => { fn = f }, onState: () => () => {}, info: { state: 'connected' }, session: { node_id: 'n', access_token: 'pat' },
    request: (m: string, p: any) => { calls.push({ m, p }); return request(m, p) },
  }
  const store = new ChatStore(c)
  return {
    store, calls,
    ev: (event: string, payload: any) => fn({ type: 'event', event, payload, seq: 0, ts_ms: Date.now() }),
    touch: (sid: string, f: (s: any) => void) => (store as any).touch(sid, f),
  }
}

test('停止后立即发送：chat.cancel 未完成时发送，消息只出现一次（不会同时在 messages 和 queue）', async () => {
  let streamParams: any
  const streamRes = deferred()
  const cancelRes = deferred()
  const { store, ev, touch } = chatClient((m, p) => {
    if (m === 'chat.cancel') return cancelRes.promise
    if (m === 'chat.stream') { streamParams = p; return streamRes.promise }
    return Promise.resolve({})
  })
  touch('s1', (s) => { s.streaming = true; s.messages.push({ message_id: 'a1', role: 'assistant', text: '在做', presentations: [], created_at: 1, streaming: true }) })
  const cancelling = store.cancel('s1')
  assert.equal(store.get('s1').streaming, false, '点停止后本地乐观收起')
  const sending = store.send('s1', '第二条')
  await tick()
  const cmid = streamParams.client_message_id
  assert.ok(cmid)
  streamRes.resolve({ message_id: cmid, session_id: 's1', queued: true })
  await sending
  let st = store.get('s1')
  const occurrences = () => st.messages.filter((m) => m.role === 'user' && m.text === '第二条').length
    + st.queue.filter((x) => x.text === '第二条').length
  assert.equal(occurrences(), 1, '消息只在 queue 一处')
  assert.equal(st.messages.some((m) => m.text === '第二条'), false, 'messages 不再画同一条')
  assert.deepEqual(st.queue.map((x) => [x.message_id, x.text, !!x.local]), [[cmid, '第二条', false]])
  ev('chat.queue.updated', { session_id: 's1', items: [{ message_id: cmid, text: '第二条' }] })
  st = store.get('s1')
  assert.equal(occurrences(), 1, '随后到达的排队整份覆盖仍只有一条')
  assert.deepEqual(st.queue.map((x) => x.message_id), [cmid])
  cancelRes.resolve({ how: 'user', background: 0 })
  await cancelling
  assert.equal(store.get('s1').stopping, false)
  assert.equal(store.get('s1').streaming, false, 'Core 收尾且没有活跃回合时 queued ACK 不再无条件点亮 streaming')
})

test('停止后立即发送（乐观 streaming 已为 false 的普通分支）：ACK queued 或队列事件先到都只留 queue 一处', async () => {
  for (const eventFirst of [false, true]) {
    let streamParams: any
    const streamRes = deferred()
    const { store, ev, touch } = chatClient((m, p) => {
      if (m === 'chat.stream') { streamParams = p; return streamRes.promise }
      return Promise.resolve({})
    })
    touch('s1', (s) => {
      s.streaming = false
      s.messages.push({ message_id: 'a1', role: 'assistant', text: '在做', presentations: [], created_at: 1 })
    })
    const sending = store.send('s1', '晚到的第二条')
    await tick()
    const cmid = streamParams.client_message_id
    if (eventFirst) {
      ev('chat.queue.updated', { session_id: 's1', items: [{ message_id: cmid, text: '晚到的第二条' }] })
      assert.equal(store.get('s1').messages.some((m) => m.role === 'user'), false, '队列事件先到：本地气泡已挪走')
      assert.deepEqual(store.get('s1').queue.map((x) => x.message_id), [cmid])
    }
    streamRes.resolve({ message_id: cmid, session_id: 's1', queued: true })
    await sending
    const st = store.get('s1')
    assert.equal(st.messages.filter((m) => m.role === 'user' && m.text === '晚到的第二条').length, 0, `eventFirst=${eventFirst}: messages 不再保留`)
    assert.deepEqual(st.queue.map((x) => x.message_id), [cmid], `eventFirst=${eventFirst}: queue 恰好一条`)
  }
})

test('queued ACK 只清 stopping / stopFailed / note，不无条件强行把 streaming 点亮', async () => {
  for (const prevStreaming of [false, true]) {
    let streamParams: any
    const streamRes = deferred()
    const { store, touch } = chatClient((m, p) => {
      if (m === 'chat.stream') { streamParams = p; return streamRes.promise }
      return Promise.resolve({})
    })
    touch('s1', (s) => {
      s.streaming = prevStreaming; s.stopping = true; s.stopFailed = true
      s.note = { kind: 'stopped', after: 'u1' }
      s.messages.push({ message_id: 'a1', role: 'assistant', text: '在做', presentations: [], created_at: 1 })
    })
    const sending = store.send('s1', '排队消息')
    await tick()
    const cmid = streamParams.client_message_id
    streamRes.resolve({ message_id: cmid, session_id: 's1', queued: true })
    await sending
    const st = store.get('s1')
    assert.equal(st.stopping, false, `prevStreaming=${prevStreaming}: 清 stopping`)
    assert.equal(st.stopFailed, false, `prevStreaming=${prevStreaming}: 清 stopFailed`)
    assert.equal(st.note, null, `prevStreaming=${prevStreaming}: 清 note`)
    assert.equal(st.streaming, prevStreaming, `prevStreaming=${prevStreaming}: 不无条件改 streaming`)
    assert.deepEqual(st.queue.map((x) => [x.message_id, !!x.local]), [[cmid, false]])
  }
})

test('ACK 与 dequeued 竞态（普通发送）：dequeued 先到，queued ACK 保留已出队的真实消息且不重建队列行', async () => {
  let streamParams: any
  const streamRes = deferred()
  const { store, ev, touch } = chatClient((m, p) => {
    if (m === 'chat.stream') { streamParams = p; return streamRes.promise }
    return Promise.resolve({})
  })
  touch('s1', (s) => { s.streaming = false; s.stopping = false })
  const sending = store.send('s1', '竞态消息')
  await tick()
  const cmid = streamParams.client_message_id
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: cmid, text: '竞态消息', dequeued: true })
  let st = store.get('s1')
  assert.equal(st.messages.filter((m) => m.message_id === cmid).length, 1)
  streamRes.resolve({ message_id: cmid, session_id: 's1', queued: true })
  await sending
  st = store.get('s1')
  assert.equal(st.messages.filter((m) => m.message_id === cmid).length, 1, '真实消息被保留，不被 queued ACK 删掉')
  assert.equal(st.queue.length, 0, '不重建队列行')
})

test('ACK 与 dequeued 竞态（排队分支）：dequeued 先到后 ACK 清掉本地占位，不重建队列行', async () => {
  let streamParams: any
  const streamRes = deferred()
  const { store, ev, touch } = chatClient((m, p) => {
    if (m === 'chat.stream') { streamParams = p; return streamRes.promise }
    return Promise.resolve({})
  })
  touch('s1', (s) => {
    s.streaming = true; s.stopping = true
    s.messages.push({ message_id: 'a1', role: 'assistant', text: '在做', presentations: [], created_at: 1 })
  })
  const sending = store.send('s1', '排队竞态')
  await tick()
  const cmid = streamParams.client_message_id
  touch('s1', (s) => { s.streaming = false })
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: cmid, text: '排队竞态', dequeued: true })
  streamRes.resolve({ message_id: cmid, session_id: 's1', queued: true })
  await sending
  const st = store.get('s1')
  assert.equal(st.messages.filter((m) => m.message_id === cmid).length, 1, '已出队消息保留')
  assert.equal(st.queue.some((x) => x.message_id === cmid || x.local), false, '不重建队列行，并清掉本地占位')
  assert.equal(st.stopping, false)
})

test('流快照瞬时失败：保留 streamRequests，后续 stream.frame 仍按原 request_id 应用', async () => {
  const snap = deferred()
  let calls = 0
  const { store, ev } = chatClient((m) => {
    if (m === 'chat.stream.snapshot') { calls++; return snap.promise }
    return Promise.resolve({})
  })
  ev('delta.message_start', { session_id: 's1', message_id: 'a1', role: 'assistant', epoch: 'e1', turn_id: 't1', generation: 'g1' })
  const requestId = (store as any).streamRequests.get('a1')
  assert.ok(requestId)
  assert.equal(calls, 1)
  snap.reject(Object.assign(new Error('Connection error'), { code: 'timeout' }))
  await tick()
  assert.equal((store as any).streamRequests.get('a1'), requestId, '瞬时失败不删 request id')
  ev('stream.frame', { message_id: 'a1', session_id: 's1', epoch: 'e1', turn_id: 't1', generation: 'g1', request_id: requestId, type: 'stream.frame', channel: 'text', start: 0, end: 5, text: 'hello' })
  assert.equal(store.get('s1').messages.find((m) => m.message_id === 'a1')?.text, 'hello')
  // 非 CoreError 的网络错同样按瞬时失败处理，不抛出未处理拒绝
  ev('delta.message_start', { session_id: 's1', message_id: 'a2', role: 'assistant', epoch: 'e1', turn_id: 't2', generation: 'g2' })
  const rid2 = (store as any).streamRequests.get('a2')
  // 第二次 snapshot 请求仍返回同一个 deferred（已 reject），处理完后再放一帧
  await tick()
  assert.equal((store as any).streamRequests.get('a2'), rid2)
})

test('传输断线 / 流空闲超时 / EPIPE：失败说明换成用户可读文案并保留重试指引', () => {
  const msgs = [{ message_id: 'u1', role: 'user' as const, text: '你好', presentations: [], created_at: 1 }]
  const r = turnEndNote(msgs, { status: 'error', error: 'EPIPE: broken pipe\nTraceback (most recent call last)', error_message: 'stream idle timeout' }, new Set(), null)
  assert.equal(r.note?.kind, 'failed')
  assert.match(r.note!.reason!, /连接中断了/)
  for (const noise of ['EPIPE', 'stream idle timeout', 'Traceback']) assert.ok(!r.note!.reason!.includes(noise), `说明里不该出现 ${noise}`)
  assert.match(r.note!.detail || '', /EPIPE|Traceback/, '原始诊断只进详情')
  const r2 = turnEndNote(msgs, { status: 'error', error: 'Connection error.' }, new Set(), null)
  assert.match(r2.note!.reason ?? '', /连接中断了/)
  assert.equal(cleanTurnFailure('模型返回了错误').reason, '模型返回了错误', '普通失败说明保持原样')
  assert.equal(isTransportNoise('stream idle timeout'), true)
  assert.equal(isTransportNoise('normal failure'), false)
})

test('历史 turn_error 与发送错误同样清洗 raw transport 噪声', () => {
  const restored = turnErrorRestore([{ message_id: 'u1', role: 'user', text: '你好', turn_error: { message: 'EPIPE', detail: 'Traceback (most recent call last)' } }])
  assert.match(restored.note?.reason || '', /连接中断了/)
  assert.ok(!restored.note!.reason.includes('EPIPE'))
  assert.match(sendError({ code: 'internal', raw: 'Connection error: EPIPE' }), /连接中断了/)
  assert.match(sendError({ code: 'timeout' }), /连接中断了/)
  assert.equal(userMessage(new Error('stream idle timeout')), '连接中断了，请检查网络后再重试。')
})
