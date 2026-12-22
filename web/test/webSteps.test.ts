// 干什么：联网步骤（冒烟 M6）：活动行写出搜索词 / 可点的网址；做完后回复下面一行汇总，展开列出搜了什么、打开了哪些来源、哪些没打开；
//         实时（工具挂在隐藏的工具步消息上）和刷新后（chat.history 并到有正文的回复上）归到同一条；旧 Core 没有 web 时从 args 取；
//         无正文就停下时只显示「已停止」，不渲染搜索词、地址和工具参数。
// 怎么跑：web/test/run_all.sh webSteps
// 需要：web/node_modules；不连 Core，用假 client 喂事件。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { ChatStore } from '../src/lib/chat'
import { lastStep, summarize, toolsByShown, trailingTools, webStep, shortUrl } from '../src/lib/webSteps'
import { StoppedNote, WebSteps, WebTarget } from '../src/components/WebSteps'
import type { Message, ToolCall } from '../src/lib/types'

const tool = (name: string, status: string, extra: Partial<ToolCall> = {}): ToolCall => ({ tool_call_id: name + Math.random(), name, status, ...extra })
const shown = (m: Message) => !!(m.text || m.presentations.length || m.streaming || m.role === 'user')

test('webStep：优先用 Core 的 web，旧 Core 从 args 取；失败带原因', () => {
  assert.deepEqual(webStep(tool('web_search', 'running', { web: { kind: 'search', query: '日本 人口' } })), { kind: 'search', status: 'running', query: '日本 人口' })
  assert.deepEqual(webStep(tool('web_search', 'ok', { args: { query: '旧版' } })), { kind: 'search', status: 'ok', query: '旧版' })
  assert.deepEqual(webStep(tool('web_fetch.open', 'ok', { args: { url: 'https://a.example/x' } })), { kind: 'open', status: 'ok', url: 'https://a.example/x' })
  assert.deepEqual(webStep(tool('web_fetch.open', 'running', { args: { ref: 'r1' } })), { kind: 'open', status: 'running' }) // ref 换不出网址
  const bad = webStep(tool('web_fetch.open', 'error', { web: { kind: 'open', url: 'https://b.example', error: '抓取失败：超时' } }))!
  assert.equal(bad.error, '抓取失败：超时')
  assert.equal(webStep(tool('browser.open', 'denied', { args: { url: 'https://c.example' } }))!.error, 'denied')
  assert.equal(webStep(tool('web_fetch.open', 'ok', { args: { url: 'javascript:alert(1)' } }))!.url, undefined) // 不是 http(s) 不当链接
  assert.equal(webStep(tool('cron.list', 'ok')), null)
  assert.equal(shortUrl('https://www.example.com/a/b/?q=1'), 'example.com/a/b')
})

test('summarize：搜索去重；同一网址只算一次，失败后又打开成功的不算没打开；页内查找不算来源', () => {
  const w = summarize([
    tool('web_search', 'ok', { web: { kind: 'search', query: 'q1' } }),
    tool('web_search', 'ok', { web: { kind: 'search', query: 'q1' } }),
    tool('web_search', 'ok', { web: { kind: 'search', query: 'q2' } }),
    tool('web_fetch.open', 'error', { web: { kind: 'open', url: 'https://a.example/1', error: '抓取失败：超时' } }),
    tool('web_fetch.open', 'ok', { web: { kind: 'open', url: 'https://a.example/1', title: 'A' } }),
    tool('web_fetch.open', 'ok', { web: { kind: 'open', url: 'https://a.example/1' } }), // 翻页
    tool('web_fetch.open', 'error', { web: { kind: 'open', url: 'https://b.example/2', error: '抓取失败：403' } }),
    tool('web_fetch.find', 'ok', { web: { kind: 'find', url: 'https://a.example/1' } }),
    tool('cron.list', 'ok'),
  ])
  assert.deepEqual(w.searches, ['q1', 'q2'])
  assert.deepEqual(w.opened.map((s) => [s.url, s.title]), [['https://a.example/1', 'A']])
  assert.deepEqual(w.failed.map((s) => s.url), ['https://b.example/2'])
})

test('活动行：搜索写出搜索词，打开写出可点的网址', () => {
  const s = renderToStaticMarkup(createElement(WebTarget, { tool: tool('web_search', 'running', { web: { kind: 'search', query: '东京 天气' } }) }))
  assert.match(s, /“东京 天气”/)
  const o = renderToStaticMarkup(createElement(WebTarget, { tool: tool('web_fetch.open', 'running', { web: { kind: 'open', url: 'https://news.example.com/a?x=1' } }) }))
  assert.match(o, /<a [^>]*href="https:\/\/news\.example\.com\/a\?x=1"[^>]*target="_blank"[^>]*>news\.example\.com\/a<\/a>/)
  assert.equal(renderToStaticMarkup(createElement(WebTarget, { tool: tool('cron.list', 'running') })), '')
})

test('步骤清单：收起只一行汇总，没有联网步骤不画', () => {
  const tools = [tool('web_search', 'ok', { web: { kind: 'search', query: 'q' } }), tool('web_fetch.open', 'ok', { web: { kind: 'open', url: 'https://a.example', title: 'A' } }),
    tool('web_fetch.open', 'error', { web: { kind: 'open', url: 'https://b.example', error: '抓取失败：超时' } })]
  const s = renderToStaticMarkup(createElement(WebSteps, { tools }))
  assert.match(s, /搜索 1 次，看了 1 个网页，1 个没打开/)
  assert.match(s, /aria-expanded="false"/)
  assert.doesNotMatch(s, /ws-list/)
  assert.equal(renderToStaticMarkup(createElement(WebSteps, { tools: [tool('cron.list', 'ok')] })), '')
})

test('搜索来源：完成事件带来源清单时按搜索词列出，同词合并去重，多的收起；旧 Core 不带来源不标「没有来源」', () => {
  const src = (n: number, from = 0) => Array.from({ length: n }, (_, i) => ({ title: `T${from + i}`, url: `https://s${from + i}.example/p` }))
  const tools = [
    tool('web_search', 'running', { web: { kind: 'search', query: 'q1' } }),
    tool('web_search', 'ok', { web: { kind: 'search', query: 'q1', sources: src(4) } }),
    tool('web_search', 'ok', { web: { kind: 'search', query: 'q1', sources: [...src(2, 2), ...src(2, 4), { title: 'bad', url: 'javascript:1' }] } }),
    tool('web_search', 'ok', { web: { kind: 'search', query: 'q2', sources: [] } }),
    tool('web_search', 'ok', { web: { kind: 'search', query: 'old' } }),
  ]
  const w = summarize(tools)
  assert.deepEqual(w.searches, ['q1', 'q2', 'old'])
  assert.deepEqual(w.found.q1.map((x) => x.title), ['T0', 'T1', 'T2', 'T3', 'T4', 'T5'])
  assert.deepEqual(w.found.q2, [])
  assert.equal(w.found.old, undefined)
  const shut = renderToStaticMarkup(createElement(WebSteps, { tools }))
  assert.match(shut, /搜索 3 次，找到 6 个来源/)
  const s = renderToStaticMarkup(createElement(WebSteps, { tools, initialOpen: true }))
  assert.match(s, /<a [^>]*href="https:\/\/s0\.example\/p"[^>]*target="_blank"[^>]*>T0<\/a><span class="ws-host">s0\.example<\/span>/)
  assert.match(s, /T4/); assert.doesNotMatch(s, />T5</) // 先列 5 个
  assert.match(s, /还有 1 个/)
  assert.equal((s.match(/没有来源/g) ?? []).length, 1) // 只有 q2；old 是旧 Core
  assert.doesNotMatch(s, /javascript:/)
})

function make(handle: (method: string, params: any) => any = () => ({})) {
  let fn: (e: any) => void = () => {}
  const c: any = { on: (f: any) => { fn = f }, request: async (m: string, p: any) => handle(m, p), session: { node_id: 'n' } }
  const store = new ChatStore(c)
  return { store, ev: (event: string, payload: any) => fn({ event, payload, ts_ms: Date.now() }) }
}

test('实时事件与刷新后的历史归到同一条回复，步骤一致', async () => {
  const webS = { kind: 'search', query: '新闻' }, webO = { kind: 'open', url: 'https://a.example/1', title: 'A 页' }
  const hist = { messages: [
    { message_id: 'u1', role: 'user', text: '查新闻', tools: [], presentations: [], created_at: 1 },
    { message_id: 'a3', role: 'assistant', text: '查好了', presentations: [], created_at: 3,
      tools: [{ name: 'web_search', status: 'ok', summary: '', web: webS }, { name: 'web_fetch.open', status: 'ok', summary: '', web: webO }] },
  ] }
  const { store, ev } = make((m) => (m === 'chat.history' ? hist : {}))
  ev('_connected', { active_streams: [], status: [] })
  ev('delta.message_start', { session_id: 'main', message_id: 'u1', role: 'user', text: '查新闻' })
  for (const [mid, id, name, web] of [['a1', 't1', 'web_search', webS], ['a2', 't2', 'web_fetch.open', webO]] as const) {
    ev('delta.message_start', { session_id: 'main', message_id: mid, role: 'assistant' })
    ev('delta.message_done', { session_id: 'main', message_id: mid, status: 'tool_calls' })
    ev('delta.tool_started', { session_id: 'main', message_id: mid, tool_call_id: id, name, args: {}, web: name === 'web_search' ? web : { kind: 'open' } })
    ev('delta.tool_completed', { session_id: 'main', message_id: mid, tool_call_id: id, name, status: 'ok', summary: '', web })
  }
  ev('delta.message_start', { session_id: 'main', message_id: 'a3', role: 'assistant' })
  ev('delta.message_done', { session_id: 'main', message_id: 'a3', status: 'complete', text: '查好了' })
  ev('delta.turn_done', { session_id: 'main', status: 'done' })
  const liveMap = toolsByShown(store.get('main').messages, shown)
  assert.deepEqual([...liveMap.keys()], ['a3'])
  const liveSum = summarize(liveMap.get('a3')!)
  assert.deepEqual(liveSum.searches, ['新闻']); assert.equal(liveSum.opened[0].title, 'A 页')

  await store.load('main')
  const histSum = summarize(toolsByShown(store.get('main').messages, shown).get('a3')!)
  assert.deepEqual(histSum, liveSum)
})

test('搜索中途停下：保留工具状态，不显示未完成的搜索词', async () => {
  // message_done 之后按持久历史校准：Core 此时的历史里已有用户消息和这一步
  const hist = { messages: [
    { message_id: 'u1', role: 'user', text: '联网搜一下', presentations: [], created_at: 1 },
    { message_id: 'a1', role: 'assistant', text: '', presentations: [], created_at: 2 },
  ] }
  const { store, ev } = make((m) => (m === 'chat.history' ? hist : {}))
  ev('_connected', { active_streams: [], status: [] })
  ev('delta.message_start', { session_id: 'main', message_id: 'u1', role: 'user', text: '联网搜一下' })
  ev('delta.message_start', { session_id: 'main', message_id: 'a1', role: 'assistant' })
  ev('delta.message_done', { session_id: 'main', message_id: 'a1', status: 'tool_calls' })
  ev('delta.tool_started', { session_id: 'main', message_id: 'a1', tool_call_id: 't1', name: 'web_search', args: {}, web: { kind: 'search', query: 'macOS 26 通知中心' } })
  await store.cancel('main')
  const st = store.get('main')
  assert.equal(st.note?.kind, 'stopped')
  const tail = trailingTools(st.messages, shown)
  assert.deepEqual(tail.map((t) => [t.name, t.status]), [['web_search', 'cancelled']])
  assert.equal(toolsByShown(st.messages, shown).size, 0) // 没有回复可挂：以前就是在这里丢的
  const s = renderToStaticMarkup(createElement(StoppedNote, { tools: tail }))
  assert.equal(s, '<div class="t-caption status-note">已停止</div>')
})

test('无正文时停止：搜索来源、完整网址、旧版参数均不进入状态行和悬浮提示', () => {
  const tools = [
    tool('web_search', 'ok', { web: { kind: 'search', query: 'q', sources: [{ title: 'A', url: 'https://a.example/1' }, { url: 'https://b.example/2' }] } }),
    tool('web_fetch.open', 'cancelled', { web: { kind: 'open', url: 'https://a.example/1' } }),
    tool('web_fetch.find', 'ok', { web: { kind: 'find', url: 'https://a.example/1' } }), // 页内查找不算「停在哪一步」
  ]
  assert.equal(lastStep(tools)?.url, 'https://a.example/1')
  const s = renderToStaticMarkup(createElement(StoppedNote, { tools }))
  assert.equal(s, '<div class="t-caption status-note">已停止</div>')
  const legacy = [tool('web_search', 'cancelled', { args: { query: '{"job_id":"job_fixture","prompt":"内部指令"}' } })]
  assert.equal(renderToStaticMarkup(createElement(StoppedNote, { tools: legacy })), s)
  assert.equal(renderToStaticMarkup(createElement(StoppedNote, { tools: [tool('cron.list', 'cancelled')] })), '<div class="t-caption status-note">已停止</div>')
})

test('trailingTools：只取最后一条显示的消息之后的工具，用户消息、有正文的回复都会清空', () => {
  const m = (message_id: string, role: 'user' | 'assistant', text: string, tools: ToolCall[] = []): Message => ({ message_id, role, text, tools, presentations: [] } as unknown as Message)
  const t1 = tool('web_search', 'ok'), t2 = tool('web_search', 'ok'), t3 = tool('web_fetch.open', 'cancelled')
  assert.deepEqual(trailingTools([m('u1', 'user', 'a'), m('a1', 'assistant', '', [t1]), m('a2', 'assistant', '好了')], shown), [])
  assert.deepEqual(trailingTools([m('a0', 'assistant', '', [t1]), m('u1', 'user', 'a'), m('a1', 'assistant', '', [t2]), m('a2', 'assistant', '', [t3])], shown), [t2, t3])
})
