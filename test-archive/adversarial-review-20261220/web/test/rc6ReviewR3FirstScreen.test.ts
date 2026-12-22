// RC6 R3 首屏/队列继发回归（Web）：
//  - R2-22 duplicate 回执恢复历史、队列、忙闲状态，不重复渲染气泡/不重发生成；
//  - R2-23 失效的旧首屏请求逆序返回时不得更新当前页、写缓存或让重新挂载恢复已消费入口。
// 怎么跑（web/ 下）：npx rolldown test/rc6ReviewR3FirstScreen.test.ts --file /tmp/rc6ReviewR3FirstScreen.test.mjs --platform node --module-types .css=empty && node --test --force-exit /tmp/rc6ReviewR3FirstScreen.test.mjs
// 需要：web/node_modules；不连 Core，用假 client。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { cacheKey, queryCache } from '../src/lib/jobs'
import { flight } from '../src/lib/queryFlight'
import { ChatStore } from '../src/lib/chat'
import * as coreLib from '../src/lib/core'
import type { FirstScreenData, FirstScreenStarter } from '../src/lib/firstScreen'
import { FirstScreen } from '../src/components/FirstScreen'

const ANNUAL: FirstScreenStarter = {
  id: 'fs_annual_2026deadbeef', kind: 'annual_report', text: '帮我生成 2026 AI 年报', prompt: '帮我生成 2026 AI 年报',
  by: 'trigger', sources: [], source_labels: [], refs: [],
}
const FIRST_KEY = cacheKey('home.first_screen', '{}')
const firstData: FirstScreenData = { starters: [ANNUAL], refining: false, updated_at: 1 }
const emptyData: FirstScreenData = { starters: [], refining: false, updated_at: 2 }

function err(code: string, raw = ''): Error {
  return Object.assign(new Error(code), { code, raw })
}

function cleanupFirstScreen() {
  queryCache.delete(FIRST_KEY)
  flight.forget(FIRST_KEY)
}

function primeFirstScreen() {
  cleanupFirstScreen()
  queryCache.set(FIRST_KEY, firstData)
  flight.touch(FIRST_KEY)
  assert.equal(flight.fresh(FIRST_KEY), true)
}

function renderFirstScreen(): string {
  const fakeCore = () => ({
    info: { state: 'connected' }, session: { owner_id: 'r3_web_owner' }, on: () => () => {}, onState: () => () => {}, request: async () => ({}),
  })
  return renderToStaticMarkup(
    h((coreLib as any).CoreCtx.Provider, { value: fakeCore() } as never, h(FirstScreen, { onRun: () => {} })),
  )
}

/** 用和 core.tsx 相同的“当前 generation 才提交”规则驱动一次请求；旧版走 fetch 兼容路径，便于在 f808 上复现红灯。 */
function runQueryPromise(key: string, promise: Promise<any>, commit: (d: any) => void): Promise<any> {
  const f = flight as any
  if (typeof f.fetchResult === 'function') {
    return f.fetchResult(key, () => promise, true).then((r: any) => {
      const accepted = typeof (coreLib as any).acceptQueryResult === 'function'
        ? (coreLib as any).acceptQueryResult(key, r)
        : f.isCurrent(key, r.token)
      if (accepted) commit(r.data)
      return r.data
    })
  }
  return flight.fetch(key, () => promise, true).then((d) => { commit(d); return d })
}

function deferred<T>() {
  let resolve!: (v: T) => void
  let reject!: (e: unknown) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

test('R2-23 首屏旧请求逆序返回：当前页、缓存和重新挂载都保持消费后的空入口', async () => {
  primeFirstScreen()
  try {
    const a = deferred<FirstScreenData>()
    let current: FirstScreenData | null = null
    const commit = (d: FirstScreenData) => {
      current = d
      queryCache.set(FIRST_KEY, d)
    }
    const runA = runQueryPromise(FIRST_KEY, a.promise, commit)
    // 消费后使旧请求失效；新请求 B 先返回空集。
    ;(coreLib as any).invalidateFirstScreenCache()
    const b = deferred<FirstScreenData>()
    const runB = runQueryPromise(FIRST_KEY, b.promise, commit)
    b.resolve(emptyData)
    await runB
    assert.deepEqual(current!.starters, [])
    assert.deepEqual((queryCache.get(FIRST_KEY) as FirstScreenData).starters, [])
    assert.doesNotMatch(renderFirstScreen(), /fs-starter/, 'B 返回后重挂载不得显示旧入口')

    // A 后返回：它的 generation 已失效，不得覆盖当前订阅或把旧入口写回缓存。
    a.resolve(firstData)
    await runA
    assert.deepEqual(current!.starters, [], '旧请求不得更新当前页面')
    assert.deepEqual((queryCache.get(FIRST_KEY) as FirstScreenData).starters, [], '旧请求不得写回缓存')
    assert.doesNotMatch(renderFirstScreen(), /fs-starter/, 'A 迟到后重新挂载仍不得恢复已消费入口')
  } finally {
    cleanupFirstScreen()
  }
})

test('R2-23 正常最新请求生效，最新请求失败后下一次请求仍可恢复', async () => {
  primeFirstScreen()
  try {
    let current: FirstScreenData | null = null
    const commit = (d: FirstScreenData) => { current = d; queryCache.set(FIRST_KEY, d) }
    await runQueryPromise(FIRST_KEY, Promise.resolve(emptyData), commit)
    assert.deepEqual(current!.starters, [])
    assert.doesNotMatch(renderFirstScreen(), /fs-starter/)

    ;(coreLib as any).invalidateFirstScreenCache()
    await assert.rejects(runQueryPromise(FIRST_KEY, Promise.reject(new Error('offline')), commit))
    assert.deepEqual(current!.starters, [])

    await runQueryPromise(FIRST_KEY, Promise.resolve(firstData), commit)
    assert.deepEqual(current!.starters.map((s) => s.id), [ANNUAL.id])
    assert.match(renderFirstScreen(), /fs-starter/)
  } finally {
    cleanupFirstScreen()
  }
})

function completedHistory(cmid: string, prompt: string) {
  return [
    { message_id: cmid, role: 'user', text: prompt, presentations: [], created_at: 1 },
    {
      message_id: 'a-delivered', role: 'assistant', text: '年度总结已交付。', created_at: 2,
      tools: [], presentations: [{ presentation_id: 'p-annual', id: 'p-annual', kind: 'html_widget', data: { annual_report: true, artifact_id: 'art-1', html: '<p>report</p>' } }],
    },
  ]
}

function duplicateHarness(opts: { key: string; firstQueued: boolean; completed: boolean; cmid: string; prompt: string }) {
  let listener: (e: any) => void = () => {}
  const calls: { m: string; p: any }[] = []
  let streamCalls = 0
  let generations = 0
  const history = opts.completed ? completedHistory(opts.cmid, opts.prompt) : []
  const queue = opts.completed ? [] : [{ message_id: opts.cmid, text: opts.prompt, delivery: opts.firstQueued ? 'queue' : 'start' }]
  const status = opts.completed ? 'idle' : 'working'
  const client: any = {
    info: { state: 'connected' }, session: { node_id: 'node-1', access_token: 'pat' }, on: (f: any) => { listener = f },
    onState: () => () => {}, bulkUrl: (p: string) => 'http://core' + p,
    request: async (m: string, p: any) => {
      calls.push({ m, p })
      if (m === 'chat.stream') {
        streamCalls++
        if (streamCalls === 1) {
          generations++ // Core 实际只处理一次；回执/终态事件在客户端丢失。
          throw err('timeout', 'ack and terminal events lost')
        }
        return {
          message_id: p.client_message_id, session_id: opts.key, duplicate: true,
          ...(opts.firstQueued ? { delivery: 'queue', queued: true } : { delivery: 'start' }),
        }
      }
      if (m === 'chat.history') return { messages: history, has_more: false, queue }
      if (m === 'sessions.list') return { sessions: [{ session_id: opts.key, kind: 'main', is_primary: true, status, background: 0 }] }
      return {}
    },
  }
  const store = new ChatStore(client)
  const emit = (event: string, payload: any) => listener({ type: 'event', event, payload, seq: 0, ts_ms: Date.now() })
  return { store, calls, emit, stats: () => ({ streamCalls, generations }) }
}

test('R2-22 已生成的普通消息丢回执与终态：duplicate 回执恢复交付历史、空闲状态且只生成一次', async () => {
  const cmid = 'r3-web-duplicate-0001'
  const prompt = '帮我生成 2026 AI 年报'
  const { store, calls, stats } = duplicateHarness({ key: 's1', firstQueued: false, completed: true, cmid, prompt })
  await assert.rejects(store.send('s1', prompt, false, undefined, undefined, undefined, { first_screen_id: ANNUAL.id }, 'chat.stream', cmid))
  const failed = store.get('s1').messages.find((m) => m.error && m.role === 'user')!
  assert.equal(failed.cmid, cmid)

  await store.resend('s1', failed)
  const st = store.get('s1')
  assert.deepEqual(stats(), { streamCalls: 2, generations: 1 })
  assert.equal(calls.filter((x) => x.m === 'chat.stream')[1].p.client_message_id, cmid)
  assert.equal(st.streaming, false)
  assert.equal(store.busy('s1'), 'idle')
  assert.deepEqual(st.queue, [])
  assert.equal(st.messages.filter((m) => m.role === 'user').length, 1, '不重复渲染用户气泡')
  assert.equal(st.messages.find((m) => m.role === 'user')!.message_id, cmid)
  const reply = st.messages.find((m) => m.role === 'assistant')!
  assert.equal(reply.text, '年度总结已交付。')
  assert.equal(reply.presentations[0].presentation_id, 'p-annual')
  assert.ok(calls.some((x) => x.m === 'chat.history'), 'duplicate 后必须拉权威历史')
  assert.ok(calls.some((x) => x.m === 'sessions.list'), 'duplicate 后必须拉权威忙闲状态')
})

test('R2-22 已出队的旧排队快照：duplicate 返回 queued=true 也不得复活旧队列项', async () => {
  const cmid = 'r3-web-queued-0001'
  const prompt = '首屏排队项已出队并完成'
  const { store, calls, stats } = duplicateHarness({ key: 'main', firstQueued: true, completed: true, cmid, prompt })
  ;(store as any).touch('main', (s: any) => { s.streaming = true })
  await assert.rejects(store.send('main', prompt, false, undefined, undefined, undefined, { first_screen_id: ANNUAL.id }, 'chat.stream', cmid))
  const row = store.get('main').queue[0]
  assert.equal(row.local, true)
  assert.equal(row.cmid, cmid)

  await store.queueRetry('main', row.message_id)
  const st = store.get('main')
  assert.deepEqual(stats(), { streamCalls: 2, generations: 1 })
  assert.equal(st.streaming, false)
  assert.equal(store.busy('main'), 'idle')
  assert.deepEqual(st.queue, [], '旧快照 queued=true 不得让已出队消息重新出现在队列')
  assert.equal(st.messages.filter((m) => m.role === 'user').length, 1)
  assert.equal(st.messages.filter((m) => m.role === 'assistant').length, 1)
  assert.equal(st.messages.find((m) => m.role === 'assistant')!.text, '年度总结已交付。')
  assert.ok(calls.some((x) => x.m === 'chat.history'))
  assert.ok(calls.some((x) => x.m === 'sessions.list'))
})

test('R2-22 普通排队消息只丢回执：duplicate 后按权威队列保留一条、忙闲正确且不重发', async () => {
  const cmid = 'r3-web-queue-live-01'
  const prompt = '排队中的普通消息'
  const { store, calls, stats } = duplicateHarness({ key: 'main', firstQueued: true, completed: false, cmid, prompt })
  ;(store as any).touch('main', (s: any) => { s.streaming = true })
  await assert.rejects(store.send('main', prompt, false, undefined, undefined, undefined, undefined, 'chat.stream', cmid))
  const row = store.get('main').queue[0]
  await store.queueRetry('main', row.message_id)
  const st = store.get('main')
  assert.deepEqual(stats(), { streamCalls: 2, generations: 1 })
  assert.equal(st.queue.length, 1)
  assert.equal(st.queue[0].message_id, cmid)
  assert.equal(st.queue[0].local, undefined)
  assert.equal(st.queue[0].error, undefined)
  assert.equal(st.streaming, true)
  assert.equal(store.busy('main'), 'working')
  assert.equal(st.messages.filter((m) => m.role === 'user').length, 0, '仍排队的消息只在队列显示一次')
  assert.ok(calls.some((x) => x.m === 'chat.history'))
  assert.ok(calls.some((x) => x.m === 'sessions.list'))
})
