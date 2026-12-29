// 干什么：排队列表（T-019）和消息不丢不重（T-001 / T-022）：回复进行中发送进排队不进聊天、ack 换 id、chat.queue.updated 覆盖、轮到时挪进聊天、立即发送 / 删除 / 拖动 / 编辑 / 移到新旁聊发对的 RPC、只有附件的行文案；带 client_message_id 发、重发沿用同一个、重拉历史留下没发出去的气泡和附件、推送按编号认领本地气泡、送进手机任务后收住这一轮。
// 怎么跑（web/ 下）：npx rolldown test/chatQueue.test.ts --file /tmp/chatQueue.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/chatQueue.test.mjs
// 需要：web/node_modules；不连 Core，用假 client。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { stripTypeScriptTypes } from 'node:module'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { canMoveQueuedToSide, ChatStore, keepFailed, mergeQueue, moveQueued, queueLabel, type QueueItem } from '../src/lib/chat'
import { steerNote } from '../src/lib/steer'
import { QueueTray } from '../src/components/QueueTray'
import { shownMsg } from '../src/lib/chatPresentation'

// Chat 整页依赖 Vite 的 SVG 加载器。直接运行页面中的回合判定，保留真实 ChatStore 的通知顺序。
const chatSource = readFileSync(resolve('src/pages/Chat.tsx'), 'utf8')
const tracker = chatSource.match(/function stoppedTurnId\([^]*?\n\}/)?.[0]
assert.ok(tracker)
const stoppedTurnId = Function('return ' + stripTypeScriptTypes(tracker))()
const helpers = chatSource.match(/function hasStoppedFooter\([^]*?function standaloneStops\([^]*?\n\}/)?.[0]
assert.ok(helpers)
const { standaloneStops, stoppedFooters, hasStoppedFooter } = Function(stripTypeScriptTypes(helpers) + '\nreturn { standaloneStops, stoppedFooters, hasStoppedFooter }')()

function make(reply: (m: string, p: any) => any = () => ({})) {
  let fn: (e: any) => void = () => {}
  const calls: { m: string; p: any }[] = []
  const c: any = {
    on: (f: any) => { fn = f }, onState: () => () => {}, info: { state: 'connected' }, session: { node_id: 'n', access_token: 'pat' },
    request: async (m: string, p: any) => { calls.push({ m, p }); const r = reply(m, p); if (r instanceof Error) throw r; return r },
    bulkUrl: (p: string) => 'http://core' + p,
  }
  const store = new ChatStore(c)
  const busy = (sid: string) => (store as any).touch(sid, (s: any) => { s.streaming = true; s.messages.push({ message_id: 'a1', role: 'assistant', text: '在做', presentations: [], created_at: 1, streaming: true }) })
  return { store, calls, busy, ev: (event: string, payload: any) => fn({ type: 'event', event, payload, seq: 0, ts_ms: Date.now() }) }
}

test('没有正文就停止，紧接着出队也只在原用户消息下显示一次', () => {
  const { store, ev } = make()
  const start = (id: string, extra = {}) => ev('delta.message_start', { session_id: 's1', role: 'user', message_id: id, text: id, ...extra })
  start('u1')
  start('u2', { queued: true })
  const done = { session_id: 's1', turn_id: 'u1', status: 'cancelled', origin: 'chat', how: 'user' }
  ev('delta.turn_done', done)
  const id = stoppedTurnId(store, 's1', done)
  start('u2', { dequeued: true })
  assert.equal(store.get('s1').note, null)
  assert.deepEqual(store.get('s1').messages.map(m => m.message_id), ['u1', 'u2'])
  assert.equal(id, 'u1')
  assert.match(chatSource, /useEvents\(\['delta.turn_done'\][^]*?stoppedTurnId\(store, sid, payload\)[^]*?setStopped\(prev => new Set\(prev\).add\(id\)\)/)
  assert.match(chatSource, /stoppedAfter\(m\) && <div[^>]+><StoppedNote/)
  assert.doesNotMatch(chatSource, /st\.note\?\.kind === 'stopped' && st\.note\.after === visible\[/)
})

test('并发时只标被停的那一条，转向或其他会话不留标记', () => {
  const { store, ev } = make()
  for (const id of ['u1', 'u2']) ev('delta.message_start', { session_id: 's1', role: 'user', message_id: id, text: id })
  const done = { session_id: 's1', turn_id: 'u1', status: 'cancelled', origin: 'chat', how: 'user' }
  ev('delta.turn_done', done)
  assert.equal(stoppedTurnId(store, 's1', done), 'u1')
  assert.equal(stoppedTurnId(store, 'other', done), undefined)
  for (const how of ['follow_up', 'interrupt']) assert.equal(stoppedTurnId(store, 's1', { ...done, how }), undefined)
})

test('旁聊停止后补回半截回复，只留该轮回复的页脚，未收到回复的轮次仍显示独立提示', async () => {
  const reply = { role: 'assistant', message_id: 'a2', text: '花瓣是很薄的那种粉，对着', status: 'interrupted', presentations: [] }
  const user = { role: 'user', message_id: 'u2', text: '樱花', presentations: [] }
  const { store, ev } = make(() => ({ messages: [user, reply] }))
  const start = (id: string, extra = {}) => ev('delta.message_start', { session_id: 's1', role: 'user', message_id: id, text: id, ...extra })
  start('u2')
  start('u3', { queued: true })
  start('u4', { queued: true })
  const done = { session_id: 's1', user_message_id: 'u2', status: 'cancelled', how: 'user' }
  ev('delta.turn_done', done)
  const stopped = new Set([stoppedTurnId(store, 's1', done)])
  const turns = new Map([['a2', 'u2']])
  assert.deepEqual([...standaloneStops(store.get('s1').messages, turns, stopped)], ['u2'])
  await store.load('s1')
  start('u3', { dequeued: true })
  const visible = store.get('s1').messages
  assert.deepEqual(visible.filter(hasStoppedFooter).map(m => m.message_id), ['a2'])
  assert.deepEqual([...standaloneStops(visible, turns, stopped)], [])
  assert.deepEqual([...standaloneStops(visible, turns, stopped, 'u3')], ['u3'])
  assert.deepEqual([...standaloneStops([{ ...reply, reply_to: 'u3' }], turns, stopped, 'u3')], ['u2'])
  assert.deepEqual([...standaloneStops([{ ...reply, reply_to: { message_id: 'u3' } }], turns, stopped, 'u3')], ['u3'])
  assert.deepEqual([...standaloneStops([{ ...reply, streaming: true }], turns, stopped)], ['u2'])
  assert.deepEqual([...stopped], ['u2'])
  assert.match(chatSource, /const stopRows = standaloneStops\(visible, turnMids, stopped,[^\n]+\n\s*const stoppedAfter = .*stopRows\.has\(m\.message_id\)/)
  assert.match(chatSource, /const stopped = hasStoppedFooter\(m\)/)
  assert.match(chatSource, /<MessageView [^>]*stopped=\{footerIds\.has\(m\.message_id\)\}/)
})

for (const body of ['', '梨花刚开']) test('A 继续输出、C D 排队，B 停止后到重开始终只标一次，正文字数 ' + body.length, async () => {
  const session_id = 'side'
  const identity = (id: string) => ({ session_id, epoch: 'e', turn_id: id, message_id: 'reply_' + id, generation: 'g' + id })
  const user = (id: string) => ({ session_id, message_id: id, role: 'user', text: id, presentations: [] })
  const history = [user('A'), { ...user('B'), stopped: true },
    ...(body ? [{ role: 'assistant', message_id: 'reply_B', text: body, status: 'interrupted', reply_to_message_id: 'B' }] : []),
    { role: 'assistant', message_id: 'reply_A', text: '云层', reply_to_message_id: 'A' }, user('C'), user('D')]
  const { store, ev, calls } = make((method, p) => {
    if (method === 'chat.stream.snapshot') {
      const id = p.message_id === 'reply_A' ? 'A' : 'B'
      const text = id === 'A' ? '云' : body
      return { ...identity(id), request_id: p.request_id, type: 'stream.snapshot', state: 'streaming', channels: {
        text: { text, end: Buffer.byteLength(text) }, 'reasoning:r': { text: '构思', end: 6 } } }
    }
    if (method === 'chat.cancel') return { stopped: true, how: 'user', turn_id: 'internal_B' }
    if (method === 'chat.history') return { messages: history }
  })
  const expectOne = (chat: ChatStore, remembered = new Set<string>()) => {
    const { messages, note } = chat.get(session_id)
    const visible = messages.filter(m => shownMsg(m, new Map()))
    const turns = new Map([['reply_A', 'B'], ['reply_B', 'A']]) // 相邻用户故意与实际归属相反
    const rows = standaloneStops(visible, turns, remembered, note?.kind === 'stopped' ? note.after : undefined)
    assert.deepEqual([...rows], body ? [] : ['B'])
    assert.deepEqual([...stoppedFooters(visible, turns)], body ? [['B', 'reply_B']] : [])
  }
  for (const id of ['A', 'B']) ev('delta.message_start', user(id))
  for (const id of ['A', 'B']) ev('delta.message_start', { ...identity(id), role: 'assistant', reply_to_message_id: id })
  for (const id of ['C', 'D']) ev('delta.message_start', { ...user(id), queued: true })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(store.get(session_id).queue.length, 2)
  assert.equal(store.get(session_id).messages.find(m => m.message_id === 'reply_B')?.reasoning?.[0].text, '构思')
  const stopping = store.cancel(session_id)
  expectOne(store)
  await stopping
  expectOne(store)
  const request_id = calls.find(c => c.m === 'chat.stream.snapshot' && c.p.message_id === 'reply_A')!.p.request_id
  ev('stream.frame', { ...identity('A'), type: 'stream.frame', request_id, channel: 'text', text: '层', start: 3, end: 6 })
  expectOne(store)
  ev('delta.message_done', { ...identity('B'), status: 'cancelled' })
  const done = { session_id, turn_id: 'B', status: 'cancelled', how: 'user', origin: 'chat' }
  ev('delta.turn_done', done)
  const remembered = new Set<string>()
  const id = stoppedTurnId(store, session_id, done)
  if (id) remembered.add(id)
  const a = store.get(session_id).messages.find(m => m.message_id === 'reply_A')!
  assert.equal(a.text, '云层')
  assert.equal(a.streaming, true)
  assert.equal(a.status, undefined)
  expectOne(store, remembered)
  for (const id of ['C', 'D']) {
    ev('delta.message_start', { ...user(id), dequeued: true })
    ev('delta.turn_done', { session_id, turn_id: id, status: 'done' })
    expectOne(store, remembered)
  }
  ev('delta.turn_done', { session_id, turn_id: 'A', status: 'done' })
  await new Promise(resolve => setImmediate(resolve))
  expectOne(store, remembered)
  const reopened = make(() => ({ messages: history })).store
  await reopened.load(session_id)
  expectOne(reopened)
})

test('分段中断只在最后一段显示一次，引用另一轮不改变停止归属', () => {
  const visible = [{ role: 'user', message_id: 'A', stopped: true }, { role: 'user', message_id: 'B', stopped: true },
    { role: 'assistant', message_id: 'b1', status: 'interrupted', text: '第一段', reply_to: 'B' },
    { role: 'assistant', message_id: 'b2', status: 'interrupted', text: '第二段', reply_to_message_id: 'B', reply_to: { message_id: 'A' } }]
  assert.deepEqual([...standaloneStops(visible, new Map(), new Set())], ['A'])
  assert.deepEqual([...stoppedFooters(visible, new Map())], [['B', 'b2']])
})

test('另一个端停下尚未开流的 B，不收掉 A，也不把已插入的补充消息算成一轮', () => {
  const { store, ev } = make()
  const session_id = 'side'
  for (const id of ['A', 'B']) ev('delta.message_start', { session_id, message_id: id, role: 'user', text: id })
  ev('delta.message_start', { session_id, message_id: 'a1', turn_id: 'A', role: 'assistant' })
  ev('delta.message_start', { session_id, message_id: 'more', role: 'user', text: '补充', dequeued: true,
    steer: { target: { kind: 'turn', id: 'internal_B' }, state: 'delivered' } })
  ev('delta.turn_done', { session_id, turn_id: 'B', status: 'cancelled', how: 'user' })
  const st = store.get(session_id)
  assert.deepEqual(st.note, { kind: 'stopped', after: 'B' })
  assert.deepEqual([...standaloneStops(st.messages, new Map(), new Set())], ['B'])
  assert.equal(st.messages.find(m => m.message_id === 'a1')?.streaming, true)
  ev('delta.turn_done', { session_id, turn_id: 'A', status: 'done' })
  assert.equal(store.busy(session_id), 'idle')
})

test('取消回执明确未停下时，撤去乐观的独立提示和页脚', async () => {
  for (const body of ['', '已写完']) {
    const { store, ev } = make(() => ({ stopped: false, turn_id: null }))
    ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u1', text: '提问' })
    ev('delta.message_start', { session_id: 's1', role: 'assistant', message_id: 'a1', turn_id: 'u1' })
    store.get('s1').messages[1].text = body
    await store.cancel('s1')
    assert.equal(store.get('s1').note, null)
    assert.equal(store.get('s1').messages.some(hasStoppedFooter), false)
  }
})

test('正常完成先于停止失败时不保留乐观标记', async () => {
  let reject!: (e: Error) => void
  const { store, ev } = make(() => new Promise((_, fail) => { reject = fail }))
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u1', text: '第一条' })
  const request = store.cancel('s1')
  const done = { session_id: 's1', turn_id: 'u1', status: 'done', origin: 'chat' }
  ev('delta.turn_done', done)
  assert.equal(stoppedTurnId(store, 's1', done), undefined)
  reject(new Error('offline'))
  await request
  assert.equal(store.get('s1').note, null)
})

test('回复进行中发送：进排队列表、不画进聊天；ack 后换成 Core 的 id', async () => {
  const { store, busy, calls } = make((m) => (m === 'chat.stream' ? { message_id: 'u2', session_id: 's1', queued: true } : {}))
  busy('s1')
  await store.send('s1', '顺便看看发票')
  const st = store.get('s1')
  assert.deepEqual(st.messages.map((m) => m.message_id), ['a1'])
  assert.deepEqual(st.queue.map((x) => [x.message_id, x.text, !!x.local]), [['u2', '顺便看看发票', false]])
  assert.equal(calls.filter((x) => x.m === 'chat.stream').length, 1)
})

test('忙时发送保留原消息编号，与空闲发送共用全部请求参数', async () => {
  const idle = make(() => ({ message_id: 'cmid-kept', session_id: 's1' }))
  const queued = make(() => ({ message_id: 'cmid-kept', session_id: 's1', queued: true }))
  queued.busy('s1')
  const quote = { message_id: 'quoted', presentation_id: 'card-quoted', role: 'assistant' as const, text: '引用' }
  const attachments = [{ file_id: 'file-1', name: 'report.txt', mime: 'text/plain', size: 10, kind: 'file' as const, url: '/files/file-1' }]
  for (const { store } of [idle, queued]) {
    await store.send('s1', '重发原话', false, quote, attachments, ['idea-1'], { mode: 'queue' }, 'chat.stream', 'cmid-kept')
  }
  assert.deepEqual(queued.calls[0], idle.calls[0])
  assert.equal(queued.calls[0].p.client_message_id, 'cmid-kept')
  assert.equal(queued.calls[0].p.reply_to, 'card-quoted')
  assert.equal(queued.store.get('s1').queue[0].cmid, 'cmid-kept')
})

test('这一轮恰好刚结束、没排上：按普通消息进聊天', async () => {
  const { store, busy } = make((m) => (m === 'chat.stream' ? { message_id: 'u3', session_id: 's1', queued: false } : {}))
  busy('s1')
  await store.send('s1', '晚到一步')
  const st = store.get('s1')
  assert.equal(st.queue.length, 0)
  assert.equal(st.messages.at(-1)!.message_id, 'u3')
})

test('斜杠命令和旁聊不进排队', async () => {
  const { store, busy } = make((m) => (m === 'chat.stream' ? { message_id: 'u4', session_id: 's1' } : {}))
  busy('s1')
  await store.send('s1', '/status')
  assert.equal(store.get('s1').queue.length, 0)
})

test('没进去（网络错）：行上标原因，可重试；正文超长：拿掉这一行，字回输入框', async () => {
  let code = 'internal'
  const { store, busy } = make((m) => (m === 'chat.stream' ? Object.assign(new Error('x'), { code }) : {}))
  busy('s1')
  await assert.rejects(store.send('s1', '一句'))
  assert.ok(store.get('s1').queue[0].error)
  code = 'text_too_long'
  await assert.rejects(store.send('s1', '很长'))
  assert.deepEqual(store.get('s1').queue.map((x) => x.text), ['一句'])
})

test('message_start{queued} 来自别的端：补进排队；chat.queue.updated 整份覆盖；dequeued 挪到聊天末尾', () => {
  const { store, busy, ev } = make()
  busy('s1')
  ev('delta.message_start', { session_id: 's1', message_id: 'u5', role: 'user', text: '手机上发的', queued: true })
  assert.deepEqual(store.get('s1').queue.map((x) => x.message_id), ['u5'])
  assert.equal(store.get('s1').messages.length, 1)
  ev('chat.queue.updated', { session_id: 's1', items: [{ message_id: 'u6', text: '第二' }, { message_id: 'u5', text: '手机上发的' }] })
  assert.deepEqual(store.get('s1').queue.map((x) => x.message_id), ['u6', 'u5'])
  ev('delta.message_start', { session_id: 's1', message_id: 'u6', role: 'user', text: '第二', dequeued: true })
  assert.deepEqual(store.get('s1').queue.map((x) => x.message_id), ['u5'])
  assert.equal(store.get('s1').messages.at(-1)!.message_id, 'u6')
  assert.equal(store.get('s1').streaming, true)
})

test('delta.message_start 普通插入：sender 按白名单复制，普通消息结构无 sender 不变', () => {
  const { store, ev } = make()
  const raw = { role: 'participant', participant_id: 'p_064', display_name: '访客甲', extra: 'drop', identity: 'participant', owner_token: 'secret' }
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u-p', text: '访客的话', sender: raw })
  const m = store.get('s1').messages.find((x) => x.message_id === 'u-p')!
  assert.deepEqual(m.sender, { role: 'participant', participant_id: 'p_064', display_name: '访客甲' })
  assert.deepEqual(Object.keys(m.sender!).sort(), ['display_name', 'participant_id', 'role'])
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u-plain', text: '普通的话' })
  const plain = store.get('s1').messages.find((x) => x.message_id === 'u-plain')!
  assert.equal(Object.prototype.hasOwnProperty.call(plain, 'sender'), false)
  assert.deepEqual(Object.keys(plain).sort(), ['created_at', 'message_id', 'presentations', 'role', 'text'])
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u-bad', text: '坏 sender', sender: { role: 'owner', participant_id: 'p', display_name: 'x' } })
  const bad = store.get('s1').messages.find((x) => x.message_id === 'u-bad')!
  assert.equal(Object.prototype.hasOwnProperty.call(bad, 'sender'), false)
})

test('queued sender：QueueTray 显示 participant 的 display_name（纯文本转义），标签/编辑/拖动文案保持', () => {
  const { store, ev } = make()
  const hostile = '<img src=x onerror=alert(1)>'
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'q-p', text: '访客排队的话', queued: true, sender: { role: 'participant', participant_id: 'p_064', display_name: hostile, extra: 'leak' } })
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'q-o', text: '主人排队的话', queued: true })
  const [pq, oq] = store.get('s1').queue
  assert.deepEqual(pq.sender, { role: 'participant', participant_id: 'p_064', display_name: hostile })
  assert.equal(Object.prototype.hasOwnProperty.call(oq, 'sender'), false)
  const acts = { sendNow: () => {}, steerNow: () => {}, edit: () => {}, remove: () => {}, reorder: () => {}, toSide: () => {}, retry: () => {} }
  const html = renderToStaticMarkup(h(QueueTray, { items: store.get('s1').queue, editingId: 'q-p', acts }))
  assert.ok(html.includes('&lt;img src=x onerror=alert(1)&gt;'), 'display_name 走 React 文本子节点转义')
  assert.ok(html.includes('&lt;img src=x onerror=alert(1)&gt; · '), 'display_name 后接 · 分隔符且仍是纯文本')
  assert.ok(!html.includes('<img src=x'), '不把 display_name 当 HTML')
  assert.ok(!html.includes('p_064'), 'QueueTray 不显示 participant_id')
  assert.ok(html.includes('编辑中'))
  assert.ok(html.includes('排队'))
  assert.ok(html.includes('aria-label="拖动调整顺序：访客排队的话"'), '拖动 aria-label 仍用 queueLabel')
  assert.ok(!readFileSync(resolve('src/components/QueueTray.tsx'), 'utf8').includes('dangerouslySetInnerHTML'))
})

test('QueueTray：Participant 排队项桌面隐藏插入/编辑/移到新旁聊且不生成空更多菜单；普通 Owner 保留', () => {
  const acts = { sendNow: () => {}, steerNow: () => {}, edit: () => {}, remove: () => {}, reorder: () => {}, toSide: () => {}, retry: () => {} }
  const sender = { role: 'participant' as const, participant_id: 'p_064', display_name: '访客丙' }
  const pq: QueueItem = { message_id: 'q-p', text: '访客排队的话', sender }
  const oq: QueueItem = { message_id: 'q-o', text: '主人排队的话' }

  const phtml = renderToStaticMarkup(h(QueueTray, { items: [pq], editingId: null, acts }))
  assert.ok(phtml.includes('访客丙'), '保留姓名')
  assert.ok(phtml.includes('立即发送'), '保留立即发送')
  assert.ok(phtml.includes('删除'), '保留删除')
  assert.ok(!phtml.includes('插入'), 'participant 不显示插入')
  assert.ok(!phtml.includes('编辑'), 'participant 不显示编辑')
  assert.ok(!phtml.includes('更多'), '没有可用条目时不生成更多菜单')

  const ohtml = renderToStaticMarkup(h(QueueTray, { items: [oq], editingId: null, acts }))
  assert.ok(ohtml.includes('插入'), '普通 Owner 保留插入')
  assert.ok(ohtml.includes('编辑'), '普通 Owner 保留编辑')
  assert.ok(ohtml.includes('立即发送'), '普通 Owner 保留立即发送')
  assert.ok(ohtml.includes('删除'), '普通 Owner 保留删除')
  assert.ok(ohtml.includes('aria-label="更多"'), '普通 Owner 保留更多菜单')

  const p2 = renderToStaticMarkup(h(QueueTray, { items: [pq, { ...pq, message_id: 'q-p2', text: '访客第二条' }], editingId: null, acts }))
  assert.ok(p2.includes('aria-label="拖动调整顺序：访客排队的话"'), 'participant 保留拖动调整顺序')
  assert.ok(p2.includes('aria-label="更多"'), 'participant 多条时保留调整顺序菜单')
  assert.ok(!p2.includes('插入'), 'participant 多条也不显示插入')
  assert.ok(!p2.includes('编辑'), 'participant 多条也不显示编辑')
  assert.ok(!p2.includes('移到新旁聊'), 'participant 不显示移到新旁聊')

  assert.equal(canMoveQueuedToSide({}), true)
  assert.equal(canMoveQueuedToSide(oq), true)
  assert.equal(canMoveQueuedToSide({ annual_report_trigger: true }), false)
  assert.equal(canMoveQueuedToSide({ sender }), false, 'helper 明示拒绝 participant')
  assert.equal(canMoveQueuedToSide({ sender, annual_report_trigger: true }), false)
})

test('chat.queue.updated 与重拉历史：队列项带服务端 sender 时只复制白名单字段', async () => {
  const raw = { role: 'participant', participant_id: 'p_064', display_name: '访客甲', extra: 'drop' }
  const safe = { role: 'participant', participant_id: 'p_064', display_name: '访客甲' }
  const { store, ev } = make()
  ev('chat.queue.updated', { session_id: 's1', items: [
    { message_id: 'q1', text: '一', sender: raw },
    { message_id: 'q2', text: '二', sender: { role: 'owner', participant_id: 'p', display_name: 'x' } },
  ] })
  const q = store.get('s1').queue
  assert.deepEqual(q.map((x) => x.sender), [safe, undefined])
  assert.equal(Object.prototype.hasOwnProperty.call(q[1], 'sender'), false)

  const reloaded = make((m) => m === 'chat.history' ? {
    messages: [
      { message_id: 'h-p', role: 'user', text: '历史访客', presentations: [], created_at: 1, sender: raw },
      { message_id: 'h-plain', role: 'user', text: '历史普通', presentations: [], created_at: 2 },
    ],
    queue: [{ message_id: 'q3', text: '重拉队列', sender: raw }],
  } : {})
  await reloaded.store.load('s1')
  const st = reloaded.store.get('s1')
  assert.deepEqual(st.queue[0].sender, safe)
  assert.deepEqual(st.messages.find((m) => m.message_id === 'h-p')!.sender, safe)
  const plain = st.messages.find((m) => m.message_id === 'h-plain')!
  assert.equal(Object.prototype.hasOwnProperty.call(plain, 'sender'), false)
})

test('queued → dequeued：sender 保留到 messages；认领本地乐观消息也保留 sender', () => {
  const { store, ev } = make()
  const safe = { role: 'participant', participant_id: 'p_064', display_name: '访客乙' }
  const raw = { ...safe, extra: 'drop' }
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u-q', text: '排队', queued: true, sender: raw })
  assert.deepEqual(store.get('s1').queue[0].sender, safe)
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u-q', text: '排队', dequeued: true, sender: raw })
  assert.equal(store.get('s1').queue.length, 0)
  assert.deepEqual(store.get('s1').messages.find((m) => m.message_id === 'u-q')!.sender, safe)

  ;(store as any).touch('s1', (s: any) => s.messages.push({ message_id: 'local_claim', cmid: 'u-claim', role: 'user', text: '本地', presentations: [], created_at: 1 }))
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u-claim', text: '本地', sender: raw })
  const claimed = store.get('s1').messages.find((m) => m.message_id === 'u-claim')!
  assert.equal(claimed.key, 'local_claim')
  assert.deepEqual(claimed.sender, safe)

  ;(store as any).touch('s1', (s: any) => s.queue.push({ message_id: 'local_q', local: true, text: '本地排队', cmid: 'u-claim-q' }))
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u-claim-q', text: '本地排队', queued: true, sender: raw })
  const q = store.get('s1').queue.find((x) => x.message_id === 'u-claim-q')!
  assert.equal(!!q.local, false)
  assert.deepEqual(q.sender, safe)
})

test('同文身份不混：Owner 本地无 cmid 乐观气泡与 participant 同时到达不合并（普通/queued/dequeued）；cmid 同 ID 仍认领', () => {
  const raw = { role: 'participant', participant_id: 'p_064', display_name: '访客丁', extra: 'drop' }
  const safe = { role: 'participant', participant_id: 'p_064', display_name: '访客丁' }

  // 普通 message_start
  const normal = make()
  ;(normal.store as any).touch('s1', (s: any) => s.messages.push(
    { message_id: 'local_o1', role: 'user', text: '同一句', presentations: [], created_at: 1 },
    { message_id: 'local_o2', role: 'user', text: '普通同文', presentations: [], created_at: 2 },
  ))
  normal.ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u-p1', text: '同一句', sender: raw })
  let msgs = normal.store.get('s1').messages
  assert.deepEqual(msgs.map((m) => [m.message_id, m.sender?.role ?? null]), [['local_o1', null], ['local_o2', null], ['u-p1', 'participant']])
  assert.deepEqual(msgs.find((m) => m.message_id === 'u-p1')!.sender, safe)
  normal.ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u-o2', text: '普通同文' })
  msgs = normal.store.get('s1').messages
  assert.equal(msgs.some((m) => m.message_id === 'local_o2'), false, '无 sender 同文仍按文字认领')
  assert.equal(msgs.find((m) => m.message_id === 'u-o2')!.key, 'local_o2')

  // queued
  const queued = make()
  ;(queued.store as any).touch('s1', (s: any) => s.queue.push(
    { message_id: 'local_q1', local: true, text: '同一句排队' },
    { message_id: 'local_q2', local: true, text: '普通排队', cmid: 'u-q-o2' },
  ))
  queued.ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u-pq1', text: '同一句排队', queued: true, sender: raw })
  let q = queued.store.get('s1').queue
  assert.deepEqual(q.map((x) => [x.message_id, !!x.local, x.sender?.role ?? null]), [
    ['local_q1', true, null],
    ['local_q2', true, null],
    ['u-pq1', false, 'participant'],
  ])
  assert.deepEqual(q.find((x) => x.message_id === 'u-pq1')!.sender, safe)
  queued.ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u-o-q1', text: '同一句排队', queued: true })
  q = queued.store.get('s1').queue
  assert.equal(q.some((x) => x.message_id === 'local_q1'), false, 'queued 无 sender 同文仍按文字认领')
  assert.ok(q.some((x) => x.message_id === 'u-o-q1' && !x.local))

  // dequeued
  const dequeued = make()
  ;(dequeued.store as any).touch('s1', (s: any) => s.messages.push(
    { message_id: 'local_d1', role: 'user', text: '同一句出队', presentations: [], created_at: 1 },
  ))
  dequeued.ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u-pd1', text: '同一句出队', dequeued: true, sender: raw })
  msgs = dequeued.store.get('s1').messages
  assert.deepEqual(msgs.map((m) => [m.message_id, m.sender?.role ?? null]), [['local_d1', null], ['u-pd1', 'participant']])
  assert.deepEqual(msgs.find((m) => m.message_id === 'u-pd1')!.sender, safe)

  // 已有完全同 ID（cmid）的本地乐观气泡仍认领并保留 sender
  const exact = make()
  ;(exact.store as any).touch('s1', (s: any) => s.messages.push(
    { message_id: 'local_exact', cmid: 'u-exact', role: 'user', text: '同一句出队', presentations: [], created_at: 1 },
  ))
  exact.ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u-exact', text: '同一句出队', dequeued: true, sender: raw })
  msgs = exact.store.get('s1').messages
  assert.equal(msgs.length, 1)
  assert.equal(msgs[0].message_id, 'u-exact')
  assert.equal(msgs[0].key, 'local_exact')
  assert.deepEqual(msgs[0].sender, safe)
})

test('删掉的消息（任一端）从排队列表里拿掉', () => {
  const { store, ev } = make()
  ev('chat.queue.updated', { session_id: 's1', items: [{ message_id: 'u7', text: 'x' }] })
  ev('message.deleted', { session_id: 's1', message_id: 'u7' })
  assert.equal(store.get('s1').queue.length, 0)
})

test('立即发送 / 删除 / 拖动 / 编辑 / 移到新旁聊：发对的 RPC', async () => {
  const { store, calls, ev } = make((m) => (m === 'chat.queue.to_side' ? { session_id: 'side9', message_id: 'u9', from_session_id: 's1' } : {}))
  ev('chat.queue.updated', { session_id: 's1', items: [{ message_id: 'u8', text: '一' }, { message_id: 'u9', text: '二' }, { message_id: 'u10', text: '三' }] })
  await store.queueReorder('s1', ['u10', 'u8', 'u9'])
  assert.deepEqual(store.get('s1').queue.map((x) => x.message_id), ['u10', 'u8', 'u9'])
  assert.deepEqual(calls.at(-1), { m: 'chat.queue.reorder', p: { session_id: 's1', message_ids: ['u10', 'u8', 'u9'] } })
  await store.queueSave('s1', 'u8', '一（改）', [])
  assert.deepEqual(store.get('s1').queue.map((x) => x.text), ['三', '一（改）', '二'])
  assert.deepEqual(calls.at(-1), { m: 'chat.queue.edit', p: { message_id: 'u8', text: '一（改）' } })
  await store.queueSendNow('s1', 'u10')
  assert.deepEqual(calls.at(-1), { m: 'chat.queue.send_now', p: { message_id: 'u10' } })
  await store.queueDelete('s1', 'u8')
  assert.deepEqual(calls.at(-1), { m: 'messages.delete', p: { message_id: 'u8' } })
  assert.equal(await store.queueToSide('s1', 'u9'), 'side9')
  assert.deepEqual(store.get('s1').queue.map((x) => x.message_id), ['u10'])
})

test('删除失败放回原位；已经不在了（not_found）当作删掉', async () => {
  let code = 'internal'
  const { store, ev } = make((m) => (m === 'messages.delete' ? Object.assign(new Error('x'), { code }) : {}))
  ev('chat.queue.updated', { session_id: 's1', items: [{ message_id: 'u1', text: 'a' }] })
  await assert.rejects(store.queueDelete('s1', 'u1'))
  assert.equal(store.get('s1').queue.length, 1)
  code = 'not_found'
  await store.queueDelete('s1', 'u1')
  assert.equal(store.get('s1').queue.length, 0)
})

test('chat.history 带 queue：载入时放进排队列表', async () => {
  const { store } = make((m) => (m === 'chat.history' ? { messages: [], has_more: false, queue: [{ message_id: 'q1', text: '排着' }] } : {}))
  await store.load('s1')
  assert.deepEqual(store.get('s1').queue.map((x) => x.message_id), ['q1'])
})

test('mergeQueue：Core 为准，本端还没 ack 的和没进去的接在后面', () => {
  const mine = [{ message_id: 'local_1', text: 'a', local: true }, { message_id: 'u1', text: 'b' }, { message_id: 'local_2', text: 'c', local: true, error: 'x' }]
  assert.deepEqual(mergeQueue(mine, [{ message_id: 'u2', text: 'd' }]).map((x) => x.message_id), ['u2', 'local_1', 'local_2'])
})

test('moveQueued：按挪完的位置算', () => {
  assert.deepEqual(moveQueued(['a', 'b', 'c'], 'a', 2), ['b', 'c', 'a'])
  assert.deepEqual(moveQueued(['a', 'b', 'c'], 'c', 0), ['c', 'a', 'b'])
  assert.deepEqual(moveQueued(['a', 'b', 'c'], 'b', 9), ['a', 'c', 'b'])
  assert.deepEqual(moveQueued(['a', 'b'], 'x', 0), ['a', 'b'])
})

test('只有附件的行：N 张图片 / N 个文件', () => {
  const img = { file_id: 'f', name: 'a.png', mime: 'image/png', size: 1, kind: 'image' as const, url: '' }
  const doc = { ...img, name: 'a.pdf', mime: 'application/pdf', kind: 'file' as const }
  assert.equal(queueLabel({ text: '', attachments: [img, img] }), '2 张图片')
  assert.equal(queueLabel({ text: ' ', attachments: [img, doc] }), '2 个文件')
  assert.equal(queueLabel({ text: '看这个', attachments: [img] }), '看这个')
})

const lost = () => Object.assign(new Error('x'), { code: 'timeout' })
const att = { file_id: 'f1', name: '账单.pdf', mime: 'application/pdf', size: 3, kind: 'file', url: '/v1/files/f1' } as any

test('发送带 client_message_id；ack 丢了重发沿用同一个（Core 认出是同一条）', async () => {
  let fail = true
  const { store, calls } = make((m, p) => (m === 'chat.stream' ? (fail ? lost() : { message_id: p.client_message_id, session_id: 's1', duplicate: true }) : {}))
  await store.send('s1', '在吗', false).catch(() => {})
  const first = calls.find((x) => x.m === 'chat.stream')!.p.client_message_id
  assert.match(first, /^[A-Za-z0-9_.:-]{8,128}$/)
  const bad = store.get('s1').messages.find((m) => m.error)!
  fail = false
  await store.resend('s1', bad)
  assert.equal(calls.filter((x) => x.m === 'chat.stream').at(-1)!.p.client_message_id, first)
  const mine = store.get('s1').messages.filter((m) => m.role === 'user')
  assert.equal(mine.length, 1)
  assert.equal(mine[0].message_id, first)
})

test('重拉历史：没发出去的气泡和附件留着可重发；Core 已有这条（只是 ack 丢了）就不再留', async () => {
  let history: any[] = []
  const { store } = make((m) => (m === 'chat.stream' ? lost() : m === 'chat.history' ? { messages: history } : {}))
  await store.send('s1', '带附件的', false, undefined, [att]).catch(() => {})
  await store.send('s1', '第二条', false).catch(() => {})
  const [a, b] = store.get('s1').messages
  history = [{ message_id: b.cmid, role: 'user', text: '第二条', presentations: [], created_at: 1 }]
  await store.load('s1')
  const msgs = store.get('s1').messages
  assert.equal(msgs.length, 2)
  assert.equal(msgs.find((m) => m.error)!.attachments![0].file_id, 'f1')
  assert.ok(msgs.some((m) => m.message_id === b.cmid && !m.error))
  assert.deepEqual(keepFailed([a, b], history).map((m) => m.text), ['带附件的'])
})

test('推送按编号认领本地气泡：同一句话连发两遍各认各的', async () => {
  const { store, calls, ev } = make((m) => (m === 'chat.stream' ? new Promise(() => {}) : {}))
  store.send('s1', '好', false)
  ;(store as any).touch('s1', (st: any) => { st.streaming = false }) // 第一条还没回音时会话空了，第二条照普通发送
  store.send('s1', '好', false)
  await Promise.resolve()
  const ids = calls.filter((x) => x.m === 'chat.stream').map((x) => x.p.client_message_id)
  assert.notEqual(ids[0], ids[1])
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: ids[1], text: '好' })
  const msgs = store.get('s1').messages.filter((m) => m.role === 'user')
  assert.equal(msgs[1].message_id, ids[1])
  assert.ok(msgs[0].message_id.startsWith('local_'))
})

test('回复进行中发的那条：带编号；Core 推来 queued 时按编号认领排队里的本地行，ack 丢了重试沿用同一个', async () => {
  let fail = true
  const { store, busy, calls, ev } = make((m, p) => (m === 'chat.stream' ? (fail ? lost() : { message_id: p.client_message_id, session_id: 's1', queued: true, duplicate: true }) : {}))
  busy('s1')
  await assert.rejects(store.send('s1', '顺便'))
  const id = calls.find((x) => x.m === 'chat.stream')!.p.client_message_id
  assert.match(id, /^[A-Za-z0-9_.:-]{8,128}$/)
  const row = store.get('s1').queue[0]
  assert.ok(row.error && row.local)
  fail = false
  await store.queueRetry('s1', row.message_id)
  assert.equal(calls.filter((x) => x.m === 'chat.stream').at(-1)!.p.client_message_id, id)
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: id, text: '顺便', queued: true })
  assert.deepEqual(store.get('s1').queue.map((x) => [x.message_id, !!x.local, !!x.error]), [[id, false, false]])
})

test('ack 失败后 Core 推来这条：认领并去掉「没发出去」，不留两条', async () => {
  const { store, calls, ev } = make((m) => (m === 'chat.stream' ? lost() : {}))
  await store.send('s1', '断线时发的', false).catch(() => {})
  const id = calls.find((x) => x.m === 'chat.stream')!.p.client_message_id
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: id, text: '断线时发的' })
  const msgs = store.get('s1').messages
  assert.equal(msgs.length, 1)
  assert.equal(msgs[0].error, undefined)
})

test('chat.steer.updated 五个状态：消息下的小字按状态和对象（turn=插入 / phone、browser=送达）变', () => {
  const { store, ev } = make()
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u1', text: '换成蓝色的' })
  const note = (target: any, state: string) => {
    ev('chat.steer.updated', { session_id: 's1', message_id: 'u1', steer: { target, state } })
    return steerNote(store.get('s1').messages[0].steer)
  }
  const turn = { kind: 'turn', id: 't1' }, phone = { kind: 'phone', id: 'r1' }
  assert.deepEqual(['queued', 'delivered', 'queued_for_next_turn', 'cancelled', 'rejected'].map((st) => note(turn, st)),
    ['将插入当前这一轮', '已插入', '留到下一轮', '没有插入', '没能插入'])
  assert.deepEqual(['queued', 'delivered', 'queued_for_next_turn', 'cancelled', 'rejected'].map((st) => note(phone, st)),
    ['待送达', '已送达', '留给下一件', '任务已停，没送达', '没送达'])
  assert.equal(note({ kind: 'browser', id: 'b1' }, 'delivered'), '已送达')
  assert.equal(steerNote(undefined), null)
})

test('chat.history 里消息带 steer：刷新后小字照样在；旧字段 phone_steer 不再读', () => {
  assert.equal(steerNote({ target: { kind: 'phone', id: 'r1' }, as: 'steer', state: 'delivered' }), '已送达')
  assert.equal(steerNote({ state: 'rejected' }), '没能插入')
})

test('mode：不带就不带；带了原样发给 chat.stream；回执 delivery=steer 的排队行标成插入，queue 的标排队', async () => {
  const { store, busy, calls } = make((m, p) => (m === 'chat.stream' ? { message_id: p.mode === 'steer' ? 'u5' : 'u6', session_id: 's1', queued: true, delivery: p.mode === 'steer' ? 'steer' : 'queue' } : {}))
  busy('s1')
  await store.send('s1', '先这样')
  await store.send('s1', '改一下', false, undefined, undefined, undefined, { mode: 'steer' })
  const sends = calls.filter((x) => x.m === 'chat.stream')
  assert.equal('mode' in sends[0].p, false)
  assert.equal(sends[1].p.mode, 'steer')
  assert.deepEqual(store.get('s1').queue.map((x) => [x.message_id, x.delivery]), [['u6', 'queue'], ['u5', 'steer']])
})

test('chat.queue.steer_now：回 delivery=steer 就把那一行改成插入；chat.queue.updated 带 delivery 照 Core 覆盖', async () => {
  const { store, calls, ev } = make((m) => (m === 'chat.queue.steer_now' ? { session_id: 's1', message_id: 'q1', delivery: 'steer', steer: { target: { kind: 'turn', id: 't1' }, state: 'queued' } } : {}))
  ev('chat.queue.updated', { session_id: 's1', items: [{ message_id: 'q1', text: '一句', delivery: 'queue' }, { message_id: 'q2', text: '两句', delivery: 'steer' }] })
  assert.deepEqual(store.get('s1').queue.map((x) => x.delivery), ['queue', 'steer'])
  await store.queueSteerNow('s1', 'q1')
  assert.deepEqual(calls.at(-1), { m: 'chat.queue.steer_now', p: { message_id: 'q1' } })
  assert.deepEqual(store.get('s1').queue.map((x) => x.delivery), ['steer', 'steer'])
})

test('排着的 steer 轮到：message_start{dequeued, steer} 挪进聊天并带 steer；没并进去（queued_for_next_turn）的回排队样子', () => {
  const { store, ev } = make()
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u7', text: '插一句', queued: true, steer: { target: { kind: 'turn', id: 't1' }, state: 'queued' } })
  assert.equal(store.get('s1').queue[0].delivery, 'steer')
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u7', text: '插一句', dequeued: true, steer: { target: { kind: 'turn', id: 't1' }, state: 'delivered' } })
  assert.equal(store.get('s1').queue.length, 0)
  assert.equal(steerNote(store.get('s1').messages.at(-1)!.steer), '已插入')
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u8', text: '再插', queued: true, steer: { target: { kind: 'turn', id: 't1' }, state: 'queued' } })
  ev('chat.steer.updated', { session_id: 's1', message_id: 'u8', steer: { target: { kind: 'turn', id: 't1' }, state: 'queued_for_next_turn' } })
  assert.equal(store.get('s1').queue.find((x) => x.message_id === 'u8')!.delivery, 'queue')
})

test('chat.cancel：停完还在做的件数照回包 background，端上不自己数', async () => {
  const { store, busy } = make((m) => (m === 'chat.cancel' ? { how: 'user', background: 2 } : {}))
  busy('s1')
  await store.cancel('s1')
  assert.equal(store.get('s1').background, 2)
})

test('turn_done cancelled 带 how：follow_up / interrupt 不写「已停止」说明，user 照写', () => {
  for (const [how, expect] of [['user', true], ['follow_up', false], ['interrupt', false]] as const) {
    const { store, ev } = make()
    ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u1', text: '做个事' })
    ev('delta.turn_done', { session_id: 's1', status: 'cancelled', origin: 'chat', how })
    assert.equal(store.get('s1').note?.kind === 'stopped', expect, how)
  }
})

test('手机任务卡上的按钮：点的这一下不自己画成已选，等 Core 推 delta.presentation；失败不回滚（本来就没改）', async () => {
  const { store, ev } = make((m) => (m === 'chat.option.select' ? { message_id: 'u9', session_id: 's1', text: '继续', state: {} } : {}))
  ev('delta.message_start', { session_id: 's1', role: 'assistant', message_id: 'a9' })
  ev('delta.presentation', { session_id: 's1', message_id: 'a9', presentation_id: 'p1', kind: 'option', data: { options: [{ text: '继续' }], phone: { run_id: 'r1', kind: 'ask' } } })
  const sel = () => (store.get('s1').messages.find((m) => m.presentations.some((p) => p.presentation_id === 'p1'))!.presentations[0].state as any)?.selectedText
  const pending = store.selectOption('s1', 'p1', 1, '继续')
  assert.equal(sel(), undefined)
  await pending
  assert.equal(sel(), undefined)
})



test('忙时转排队仍用发送入口的编号，失败重试不换编号', async () => {
  let fail = true
  const { store, busy, calls } = make((m) => m !== 'chat.stream' ? {} : fail ? new Error('offline') : { message_id: 'u-cmid', session_id: 's1', queued: true })
  busy('s1')
  await assert.rejects(store.send('s1', '同一条', false, undefined, undefined, undefined, undefined, 'chat.stream', 'cmid-original'))
  assert.equal(store.get('s1').queue[0].cmid, 'cmid-original')
  fail = false
  await store.queueRetry('s1', store.get('s1').queue[0].message_id)
  assert.deepEqual(calls.filter((x) => x.m === 'chat.stream').map((x) => x.p.client_message_id), ['cmid-original', 'cmid-original'])
})

test('保存等待回执才更新；失败和原条出队均不自动新发', async () => {
  for (const code of ['not_found', 'internal']) {
    let reject!: (error: unknown) => void
    const { store, calls, ev } = make((m) => m === 'chat.queue.edit' ? new Promise((_, fail) => { reject = fail }) : {})
    ev('chat.queue.updated', { session_id: 's1', items: [{ message_id: 'u1', text: '原文' }] })
    const saving = store.queueSave('s1', 'u1', '草稿', [])
    assert.equal(store.get('s1').queue[0].text, '原文')
    if (code === 'not_found') ev('chat.queue.updated', { session_id: 's1', items: [] })
    reject(Object.assign(new Error('未保存'), { code }))
    await assert.rejects(saving)
    assert.deepEqual(store.get('s1').queue.map((x) => x.text), code === 'not_found' ? [] : ['原文'])
    assert.deepEqual(calls.map((x) => x.m), ['chat.queue.edit'])
  }
})

test('保存成功保留身份和位置；期间已出队的不重新放进队列', async () => {
  for (const dequeued of [false, true]) {
    let resolve!: (result: unknown) => void
    const { store, ev } = make((m) => m === 'chat.queue.edit' ? new Promise((ok) => { resolve = ok }) : {})
    ev('chat.queue.updated', { session_id: 's1', items: [{ message_id: 'u1', text: '原文' }, { message_id: 'u2', text: '后面' }] })
    const saving = store.queueSave('s1', 'u1', '修改', [att])
    assert.equal(store.get('s1').queue[0].text, '原文')
    if (dequeued) ev('delta.message_start', { session_id: 's1', message_id: 'u1', role: 'user', text: '修改', dequeued: true })
    resolve({ session_id: 's1', items: [] })
    await saving
    assert.deepEqual(store.get('s1').queue.map((x) => [x.message_id, x.text]), dequeued ? [['u2', '后面']] : [['u1', '修改'], ['u2', '后面']])
    if (!dequeued) assert.equal(store.get('s1').queue[0].attachments![0].file_id, att.file_id)
  }
})


test('编辑生命周期没有远端开关；出队仅标不可保存，不清正文或附件', () => {
  const page = readFileSync(resolve('src/pages/Chat.tsx'), 'utf8')
  const lifecycle = page.slice(page.indexOf('  const cancelEdit ='), page.indexOf('  const saveEdit ='))
  assert.doesNotMatch(lifecycle, /queueHold|request\(|queueSave\(/)
  const gone = page.slice(page.indexOf('  // 原条出队'), page.indexOf('  useEffect(() => { store.loadBusySend()'))
  assert.doesNotMatch(gone, /endEdit\(|removeItem\(|\.clear\(/)
  assert.match(gone, /setEditUnavailable\(true\)/)
  const composer = page.slice(page.indexOf('    if (onCancelEdit) {', page.indexOf('  const submit = async')))
  assert.match(composer, /await onSend\(t, atts\); setText\(''\)/)
  assert.doesNotMatch(page, /queueHold/)
})
