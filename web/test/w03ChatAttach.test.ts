// 干什么：W03 这一包的四条回归闸——D7 消息操作只留一个「···」（framed 的卡不再画整条栏）、
//   BUG-47c 卡片作答消费回执（message_id / queued）与 dequeued 合并（忙时点选项卡不会画出幽灵气泡、不会画两遍）、
//   B03-001 附件草稿按连接分开（WeakMap）+ mount/dispose 可重入 + 续传每次请求现读口令并支持中止、
//   BUG-08/09 Mac 侧栏让出窗口按钮那一行（全屏收回 12px）。
// 怎么跑（web 下）：npx rolldown test/w03ChatAttach.test.ts --file /tmp/w03.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/w03.test.mjs
// 需要：web/node_modules；不连 Core，用假 client 和假 fetch。
import './focus-stub'
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { MessageShell } from '../src/components/MessageActions'
import { ChatStore } from '../src/lib/chat'
import { attach } from '../src/lib/attach'
import { uploadResumable } from '../src/lib/resumable'

const render = (el: any) => renderToStaticMarkup(el)
const rails = (html: string) => (html.match(/class="[^"]*\bmsg-rail\b/g) ?? []).length
const acts = (x: Record<string, unknown> = {}) => ({ role: 'assistant', time: 1, reaction: null, canReact: true, canReply: true, canCopy: true, onReact: () => {}, onReply: () => {}, onCopy: async () => true, ...x }) as any

// ---------------------------------------------------------------- D7
test('D7：消息旁边的操作栏只有一个「···」，原文外露的 ☺ / ↩ 都没了', () => {
  for (const role of ['assistant', 'user'] as const) {
    const html = render(h(MessageShell, { a: acts({ role }), children: h('div', null, '正文') }))
    assert.match(html, /<button [^>]*aria-label="更多选项"[^>]*aria-haspopup="menu"[^>]*><svg\b[^]*?<\/svg><\/button>/)
    assert.doesNotMatch(html, /message-action-label|>更多选项</)
    assert.equal(rails(html), 1, `${role} 消息有且只有一条操作栏`)
    assert.equal((html.match(/aria-label="更多选项"/g) ?? []).length, 1, `${role} 的栏里只有一个「···」`)
    assert.ok(!html.includes('留下心情'), `${role}：心情收进「···」菜单，栏上不再外露`)
    assert.ok(!html.includes('aria-label="回复"'), `${role}：回复收进菜单`)
    assert.ok(!html.includes('aria-label="复制"'), `${role}：复制收进菜单`)
  }
})

test('D7：卡自己带恒显「…」（framed）时整条栏不画，不重复', () => {
  const html = render(h(MessageShell, { a: acts({ framed: true }), children: h('div', null, '卡片') }))
  assert.equal(rails(html), 0)
  assert.ok(!html.includes('aria-label="消息操作"'))
  // 没有可做的操作（既不能心情、回复、复制，也没有菜单项）时同样的空态
  const none = render(h(MessageShell, { a: acts({ canReact: false, canReply: false, canCopy: false }), children: h('div', null, '只读') }))
  assert.equal(rails(none), 0)
})

// ---------------------------------------------------------------- BUG-47c
function make(reply: (m: string, p: any) => any = () => ({})) {
  let fn: (e: any) => void = () => {}
  const calls: { m: string; p: any }[] = []
  const c: any = {
    on: (f: any) => { fn = f }, onState: () => () => {}, info: { state: 'connected' }, session: { node_id: 'n', access_token: 'pat' },
    request: async (m: string, p: any) => { calls.push({ m, p }); const r = reply(m, p); if (r instanceof Error) throw r; return r },
    bulkUrl: (p: string) => 'http://core' + p,
  }
  const store = new ChatStore(c)
  const touch = (sid: string, f: (s: any) => void) => (store as any).touch(sid, f)
  const busy = (sid: string) => touch(sid, (s: any) => { s.streaming = true; s.messages.push({ message_id: 'a1', role: 'assistant', text: '在做', presentations: [], created_at: 1, streaming: true }) })
  return { store, calls, busy, touch, ev: (event: string, payload: any) => fn({ type: 'event', event, payload, seq: 0, ts_ms: Date.now() }) }
}

test('BUG-47c：这一轮还在跑时点选项卡，回执说排上了——那条进排队列表，不画成聊天里的幽灵气泡', async () => {
  const { store, busy } = make((m) => (m === 'chat.option.select' ? { message_id: 'u9', session_id: 's1', text: '继续', queued: true } : {}))
  busy('s1')
  await store.selectOption('s1', 'p1', 1, '继续')
  const st = store.get('s1')
  assert.deepEqual(st.messages.map((m) => m.message_id), ['a1'], '聊天里不多一条（它会由 delta.message_start{dequeued} 挪进来）')
  assert.deepEqual(st.queue.map((x) => [x.message_id, x.text]), [['u9', '继续']], '先进排队列表')
})

test('BUG-47c：空闲时点选项卡，回执带回来的 message_id 换掉本地气泡的 id 并记成 cmid（重发 / 重拉历史按它认）', async () => {
  const { store } = make((m) => (m === 'chat.option.select' ? { message_id: 'u9', session_id: 's1', text: '继续', state: {} } : {}))
  await store.selectOption('s1', 'p1', 1, '继续')
  const users = store.get('s1').messages.filter((m) => m.role === 'user')
  assert.equal(users.length, 1, '只有一条用户消息')
  assert.equal(users[0].message_id, 'u9', 'id 换成了 Core 的')
  assert.equal(users[0].cmid, 'u9', 'cmid 记成同一个编号')
  assert.equal(store.get('s1').queue.length, 0)
})

test('BUG-47c：清单卡 / 卡片上打的字走同一条回执，忙时同样进排队列表', async () => {
  for (const [method, run] of [
    ['chat.list.select', (s: ChatStore) => s.selectList('s1', 'p1', 1, '甲')],
    ['chat.option.select', (s: ChatStore) => s.selectOptionText('s1', 'p1', '自己写一句')],
  ] as const) {
    const { store, busy } = make((m) => (m === method ? { message_id: 'u7', session_id: 's1', text: 'x', queued: true } : {}))
    busy('s1')
    await run(store)
    assert.deepEqual(store.get('s1').queue.map((x) => x.message_id), ['u7'], `${method}：排着的那条进排队列表`)
    assert.equal(store.get('s1').messages.filter((m) => m.role === 'user').length, 0, `${method}：聊天里不多一条`)
  }
})

test('BUG-47c：排着的那条轮到了（dequeued）——本端那条乐观气泡并成同一条，不画两遍', async () => {
  const { store, ev, touch } = make()
  touch('s1', (s) => s.messages.push({ message_id: 'local_1', role: 'user', text: '继续', presentations: [], created_at: 1 }))
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u9', text: '继续', queued: true })
  assert.deepEqual(store.get('s1').queue.map((x) => x.message_id), ['u9'], '先只进排队列表')
  ev('delta.message_start', { session_id: 's1', role: 'user', message_id: 'u9', text: '继续', dequeued: true })
  const st = store.get('s1')
  assert.deepEqual(st.messages.map((m) => m.message_id), ['u9'], '聊天里只有一条，本地那条并掉了')
  assert.equal(st.messages[0].text, '继续')
  assert.equal(st.messages[0].key, 'local_1', '换了 id 的这条仍按原来的 key 画（不重挂载）')
  assert.equal(st.queue.length, 0)
})

// ---------------------------------------------------------------- B03-001
const fakeClient = (state = 'connected') => {
  const offs: (() => void)[] = []
  return {
    info: { state }, session: { node_id: 'n', access_token: 'pat' },
    onState: (f: any) => { offs.push(f); return () => { const i = offs.indexOf(f); if (i >= 0) offs.splice(i, 1) } },
    _subs: offs,
  } as any
}
const ATT = [{ file_id: 'f1', name: 'a.txt', mime: 'text/plain', size: 3, kind: 'file' as const, url: '/v1/files/f1' }]

test('D1：同名修订只替换当前草稿，发送不带旧文件，批量不同名保留顺序', async () => {
  const store = attach(fakeClient('offline'))
  store.restore('chat', ATT)
  store.restore('other', ATT)
  const v2 = new File(['new'], 'a.txt')
  store.add('chat', [v2, new File(['b'], 'b.txt'), new File(['c'], 'c.txt')])
  assert.deepEqual(store.list('chat').map(d => d.name), ['a.txt', 'b.txt', 'c.txt'])
  assert.equal(await store.list('chat')[0].file.text(), 'new')
  assert.equal(store.list('chat')[0].status, 'waiting')
  assert.deepEqual(store.take('chat'), [])
  assert.deepEqual(store.take('other'), ATT)
})

test('D1：同批同名取最后一份，十个附件满额时仍可替换', () => {
  const store = attach(fakeClient('offline'))
  const files = Array.from({ length: 10 }, (_, i) => new File(['first'], i + '.txt'))
  const newer = new File(['second'], '0.txt')
  store.add('chat', [...files, newer])
  assert.equal(store.list('chat').length, 10)
  assert.equal(store.list('chat')[0].file, newer)
  store.add('chat', [files[0]])
  assert.deepEqual(store.list('chat').map(d => d.file), files)
})

test('B03-001：草稿按连接分开（WeakMap），不会把上一台的附件带到新连接上', () => {
  const c1 = fakeClient(), c2 = fakeClient()
  assert.equal(attach(c1), attach(c1), '同一条连接拿到同一份草稿')
  assert.notEqual(attach(c1), attach(c2), '换连接就是另一份')
  const a = attach(c1)
  a.restore('k', ATT)
  assert.equal(a.list('k').length, 1)
  assert.equal(attach(c2).list('k').length, 0)
})

test('B03-001：mount / dispose 可重入（StrictMode 成对跑），dispose 清空草稿；切 host 后新连接是空的', () => {
  const c1 = fakeClient()
  const a = attach(c1)
  a.mount(); a.mount() // StrictMode：连着挂两次不多订阅
  assert.equal(c1._subs.length, 1)
  a.restore('k', ATT)
  a.dispose()
  assert.equal(c1._subs.length, 0, 'dispose 退订了')
  assert.equal(a.list('k').length, 0, 'dispose 清空了草稿（换 host_id 时不把旧主人的附件留在内存里）')
  a.mount(); a.mount() // 再挂回来还是只有一份订阅
  assert.equal(c1._subs.length, 1)
  a.dispose()
  assert.equal(c1._subs.length, 0)
  // 换 host_id：另一台连接的草稿互不影响
  const c2 = fakeClient()
  attach(c2).restore('k', ATT)
  a.dispose()
  assert.equal(attach(c2).list('k').length, 1)
})

test('B03-001：续传每次请求现读口令，signal 中止时报「不在了」而不是失败', async () => {
  const seen: (string | undefined)[] = []
  const realFetch = globalThis.fetch
  let put = 0
  const c: any = {
    session: { access_token: 'tok-1', node_id: 'n' },
    bulkUrl: (p: string) => 'http://core' + p,
    bulkRoute: (p: string) => ({ url: 'http://core' + p, direct: false }),
  }
  globalThis.fetch = (async (input: any, init: RequestInit = {}) => {
    if (init.signal?.aborted) throw new DOMException('aborted', 'AbortError') // 真的 fetch 就是这么做的
    const u = new URL(String(input)); const m = (init.method || 'GET').toUpperCase()
    seen.push((init.headers as Record<string, string> | undefined)?.authorization)
    // 第一个请求之后 Core 续签了口令：后面的请求必须用新的
    if (seen.length === 1) c.session.access_token = 'tok-2'
    const json = (s: number, b: unknown) => new Response(JSON.stringify(b), { status: s })
    if (u.pathname === '/v1/uploads' && m === 'POST') return json(200, { upload_id: 'up1', offset: 0, chunk_size: 1024 })
    if (m === 'GET') return json(200, { upload_id: 'up1', offset: put, size: 3 })
    put = 3
    return json(200, { upload_id: 'up1', offset: 3, size: 3, file: { file_id: 'f1', name: 'f.bin', size: 3 } })
  }) as any
  try {
    const file = new File([new Uint8Array(3)], 'f.bin')
    const r = await uploadResumable(c, file)
    assert.equal(r.ok, true)
    assert.ok(seen.length >= 2)
    assert.equal(seen[0], 'Bearer tok-1')
    assert.equal(seen[1], 'Bearer tok-2', '口令是每次请求现读的（不是调用时锁死的那一份）')

    // 已经中止的 signal：直接当这条不在了（调用方 dispose / 换连接），不标成失败
    const ac = new AbortController(); ac.abort()
    const gone = await uploadResumable(c, file, { signal: ac.signal })
    assert.deepEqual(gone, { ok: false, err: 'gone' })
  } finally { globalThis.fetch = realFetch }
})

// ---------------------------------------------------------------- BUG-08/09
test('BUG-08/09：Mac 外壳的侧栏让出窗口按钮那一行 52px，全屏时收回 12px', () => {
  const css = readFileSync(resolve('src/components/sidebar.css'), 'utf8')
  assert.match(css, /\.side-wrap \.sidebar\[data-mac\] \{ padding-top: 52px; \}/)
  assert.match(css, /html\[data-mac-fullscreen\] \.side-wrap \.sidebar\[data-mac\] \{ padding-top: 12px; \}/)
})
