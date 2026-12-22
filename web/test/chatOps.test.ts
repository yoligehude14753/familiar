// 干什么：聊天操作回归（qa-chat）：首条 ack 前停止、删掉被引用的消息后发送 / 重发、重连后流式光标、附件传失败不被静默丢掉、正文超长显示 Core 的话且不给重发。
// 怎么跑（web/ 下）：npx rolldown test/chatOps.test.ts --file /tmp/chatOps.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/chatOps.test.mjs
// 需要：web/node_modules；不连 Core，用假 client。
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ChatStore, MAIN, canResend, sendError } from '../src/lib/chat'
import { attach } from '../src/lib/attach'

function make(reply: (m: string, p: any) => any = () => ({})) {
  let fn: (e: any) => void = () => {}
  const calls: { m: string; p: any }[] = []
  const c: any = {
    on: (f: any) => { fn = f }, onState: () => () => {}, info: { state: 'connected' }, session: { node_id: 'n', access_token: 'pat' },
    request: async (m: string, p: any) => { calls.push({ m, p }); const r = reply(m, p); if (r instanceof Error) throw r; return r },
    bulkUrl: (p: string) => 'http://core' + p,
  }
  const store = new ChatStore(c)
  return { store, c, calls, ev: (event: string, payload: any) => fn({ type: 'event', event, payload, seq: 0, ts_ms: Date.now() }) }
}

test('首条 ack 前点停止（mainId 还没有）：chat.cancel 带主会话 id，不是 null', async () => {
  localStorage.removeItem('pam.main_session')
  const { store, calls } = make()
  ;(store as any).touch(MAIN, (s: any) => { s.streaming = true; s.messages.push({ message_id: 'local_1', role: 'user', text: 'hi', presentations: [], created_at: 1 }) })
  await store.cancel(MAIN)
  const c = calls.find((x) => x.m === 'chat.cancel')!
  assert.equal(c.p.session_id, 'main')
})

test('引用的消息删掉后再发：不带 reply_to、本地气泡也不画引用', async () => {
  const { store, calls } = make((m) => (m === 'chat.stream' ? { message_id: 'u2', session_id: 's1' } : {}))
  await store.deleteMessage('a1')
  assert.equal(store.isDeleted('a1'), true)
  await store.send('s1', '你好', false, { message_id: 'a1', role: 'assistant', text: '原文' } as any)
  const s = calls.find((x) => x.m === 'chat.stream')!
  assert.equal(s.p.reply_to, undefined)
  assert.equal(store.get('s1').messages.at(-1)!.quote, undefined)
})

test('重发：先去掉失败气泡再发，不会越点越多', async () => {
  let fail = true
  const { store } = make((m) => (m === 'chat.stream' ? (fail ? Object.assign(new Error('x'), { code: 'internal' }) : { message_id: 'u9', session_id: 's1' }) : {}))
  await store.send('s1', '一条', false).catch(() => {})
  const bad = store.get('s1').messages.find((m) => m.error)!
  assert.ok(bad)
  fail = false
  await store.resend('s1', bad)
  const msgs = store.get('s1').messages.filter((m) => m.role === 'user')
  assert.equal(msgs.length, 1)
  assert.equal(msgs[0].error, undefined)
})

test('重连后 hello_ok 快照说已空闲：每条消息的流式光标也收起', async () => {
  const { store, ev } = make((m) => (m === 'chat.history' ? { messages: [] } : m === 'sessions.list' ? { sessions: [] } : m === 'approvals.list' ? { approvals: [] } : {}))
  ;(store as any).touch('s1', (s: any) => { s.streaming = true; s.messages.push({ message_id: 'a1', role: 'assistant', text: '半截', presentations: [], created_at: 1, streaming: true }) })
  ev('_connected', { active_streams: [], status: [] })
  const st = store.get('s1')
  assert.equal(st.streaming, false)
  assert.equal(st.messages.find((m) => m.message_id === 'a1')?.streaming, false)
})

test('附件：发送只取走传完的，传失败的留在草稿里', () => {
  const { c } = make()
  const a: any = attach(c)
  a.drafts.clear()
  ;(a as any).drafts.set('k', [
    { id: '1', name: 'ok.txt', size: 1, mime: 'text/plain', kind: 'file', status: 'done', progress: 1, att: { file_id: 'f1' } },
    { id: '2', name: 'bad.txt', size: 1, mime: 'text/plain', kind: 'file', status: 'error', progress: 0.3, err: 'x' },
  ])
  const out = a.take('k')
  assert.deepEqual(out.map((x: any) => x.file_id), ['f1'])
  assert.deepEqual(a.list('k').map((d: any) => d.id), ['2'])
})

test('附件：分块上传中移除，通知 Core 删掉半截', () => {
  const { c } = make()
  const hits: { url: string; method?: string }[] = []
  ;(globalThis as any).fetch = async (url: string, init: any) => { hits.push({ url, method: init?.method }); return new Response('{}') }
  const a: any = attach(c)
  a.drafts.clear()
  ;(a as any).drafts.set('k', [{ id: '1', name: 'big.bin', size: 9e7, mime: '', kind: 'file', status: 'uploading', progress: 0.4, uploadId: 'up_1' }])
  a.remove('k', '1')
  assert.deepEqual(hits, [{ url: 'http://core/v1/uploads/up_1', method: 'DELETE' }])
  assert.equal(a.list('k').length, 0)
})

test('一个字没写就被别处停掉：用户消息下标「已停止」，不是空着', () => {
  const { store, ev } = make()
  ;(store as any).touch('s1', (s: any) => { s.streaming = true; s.loaded = true; s.messages.push({ message_id: 'u1', role: 'user', text: '写一首诗', presentations: [], created_at: 1 }) })
  ev('delta.message_start', { session_id: 's1', message_id: 'a1', role: 'assistant' })
  ev('delta.message_done', { session_id: 's1', message_id: 'a1', status: 'cancelled', summary: '' })
  ev('delta.turn_done', { session_id: 's1', status: 'cancelled', origin: 'chat' })
  const st = store.get('s1')
  assert.equal(st.streaming, false)
  assert.deepEqual(st.note, { kind: 'stopped', after: 'u1' })
})

test('正文超长（text_too_long）：气泡下显示 Core 给的那句话、标成不能重发；改短再发时撤掉那条', async () => {
  const said = '这条消息太长了（200018 字，最多 60000 字），请把内容存成文件，用附件发送'
  let fail = true
  const { store } = make((m) => (m === 'chat.stream' ? (fail ? Object.assign(new Error('x'), { code: 'text_too_long', raw: said }) : { message_id: 'u9', session_id: 's1' }) : {}))
  const e: any = await store.send('s1', '很长的一段', false).catch((x) => x)
  assert.equal(e.code, 'text_too_long') // 页面据此把文字放回输入框
  assert.equal(e.message, said)
  const bad = store.get('s1').messages.find((m) => m.error)!
  assert.equal(bad.error, said)
  assert.equal(bad.no_resend, true)
  assert.equal(bad.text, '很长的一段')
  assert.equal(canResend('text_too_long'), false)
  assert.equal(canResend('internal'), true)
  assert.equal(canResend(undefined), true) // 断线 / 超时照旧给重发
  // Core 没带 message 也有一句能看懂的话，不落到「没发出去」
  assert.notEqual(sendError({ code: 'text_too_long' }), sendError({ code: 'internal' }))
  fail = false
  await store.send('s1', '改短了', false)
  const msgs = store.get('s1').messages.filter((m) => m.role === 'user')
  assert.deepEqual(msgs.map((m) => m.text), ['改短了'])
})

test('普通发送失败：照旧「没发出去」、可以重发', async () => {
  const { store } = make((m) => (m === 'chat.stream' ? Object.assign(new Error('x'), { code: 'internal', raw: 'Traceback…' }) : {}))
  await store.send('s1', '一条', false).catch(() => {})
  const bad = store.get('s1').messages.find((m) => m.error)!
  assert.equal(bad.error, sendError({ code: 'internal' }))
  assert.equal(bad.no_resend, undefined)
})

test('工具没跑完就停（本端点停止 / 别的端停止）：工具记成 cancelled，不当成成功（K9，同 Core chat.history）', async () => {
  const { store, ev } = make((m) => (m === 'chat.cancel' ? { cancelled: true } : {}))
  ev('delta.message_start', { session_id: 's1', message_id: 'a1' })
  ev('delta.tool_started', { session_id: 's1', message_id: 'a1', tool_call_id: 'c1', name: 'exec.run' })
  await store.cancel('s1')
  const t1 = store.get('s1').messages.find((m) => m.message_id === 'a1')!.tools![0]
  assert.equal(t1.status, 'cancelled')
  assert.equal(t1.summary, '已停止，没拿到结果')
  ev('delta.message_start', { session_id: 's2', message_id: 'b1' })
  ev('delta.tool_started', { session_id: 's2', message_id: 'b1', tool_call_id: 'c2', name: 'exec.run' })
  ev('delta.turn_done', { session_id: 's2', status: 'cancelled' })
  assert.equal(store.get('s2').messages.find((m) => m.message_id === 'b1')!.tools![0].status, 'cancelled')
  ev('delta.message_start', { session_id: 's3', message_id: 'c1' })
  ev('delta.tool_started', { session_id: 's3', message_id: 'c1', tool_call_id: 'c3', name: 'exec.run' })
  ev('delta.tool_completed', { session_id: 's3', message_id: 'c1', tool_call_id: 'c3', name: 'exec.run', status: 'ok', summary: '结束' })
  ev('delta.turn_done', { session_id: 's3', status: 'cancelled' })
  assert.equal(store.get('s3').messages.find((m) => m.message_id === 'c1')!.tools![0].status, 'ok') // 跑完了的不改
})
