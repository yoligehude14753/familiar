// 干什么：W27 整改回归（Web）：首屏触发身份随失败气泡 / 本地队列 / 重发保留；过期入口明确提示且不再重发；chat.retry 的 delivered / not_supported / unknown_method 分流；队列项的专用年报边界；首屏 15s 缓存在发送、入队、清空、home.updated 后失效。
// 怎么跑（web/ 下）：npx rolldown test/rc6ReviewFirstScreen.test.ts --file /tmp/rc6ReviewFirstScreen.test.mjs --platform node --module-types .css=empty && node --test --force-exit /tmp/rc6ReviewFirstScreen.test.mjs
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
import { ChatStore, canResend, sendError } from '../src/lib/chat'
import * as chatLib from '../src/lib/chat'
import * as coreLib from '../src/lib/core'
import * as firstLib from '../src/lib/firstScreen'
import type { FirstScreenData, FirstScreenStarter } from '../src/lib/firstScreen'
import { FirstScreen } from '../src/components/FirstScreen'

const ANNUAL: FirstScreenStarter = {
  id: 'fs_annual_2026deadbeef', kind: 'annual_report', text: '帮我生成 2026 AI 年报', prompt: '帮我生成 2026 AI 年报',
  by: 'trigger', sources: [], source_labels: [], refs: [],
}
const FIRST_KEY = cacheKey('home.first_screen', '{}')
const firstData: FirstScreenData = { starters: [ANNUAL], refining: false, updated_at: 1 }

function err(code: string, raw = ''): Error {
  return Object.assign(new Error(code), { code, raw })
}

function make(reply: (m: string, p: any, n: number) => any = () => ({})) {
  let fn: (e: any) => void = () => {}
  const calls: { m: string; p: any }[] = []
  let count = 0
  const c: any = {
    on: (f: any) => { fn = f }, onState: () => () => {}, info: { state: 'connected' }, session: { node_id: 'n', access_token: 'pat' },
    request: async (m: string, p: any) => {
      calls.push({ m, p })
      const r = reply(m, p, ++count)
      if (r instanceof Error) throw r
      return r
    },
    bulkUrl: (p: string) => 'http://core' + p,
  }
  const store = new ChatStore(c)
  const busy = (sid: string) => (store as any).touch(sid, (s: any) => {
    s.streaming = true
    s.messages.push({ message_id: 'a1', role: 'assistant', text: '在做', presentations: [], created_at: 1, streaming: true })
  })
  const ev = (event: string, payload: any) => fn({ type: 'event', event, payload, seq: 0, ts_ms: Date.now() })
  return { store, calls, busy, ev }
}

function primeFirstScreen() {
  cleanupFirstScreen()
  queryCache.set(FIRST_KEY, firstData)
  flight.touch(FIRST_KEY)
  assert.equal(flight.fresh(FIRST_KEY), true)
}
function cleanupFirstScreen() {
  queryCache.delete(FIRST_KEY)
  const f = flight as any
  if (typeof f.forget === 'function') f.forget(FIRST_KEY)
  else flight.invalidateAll()
}
function assertFirstScreenGone() {
  assert.equal(queryCache.has(FIRST_KEY), false)
  assert.equal(flight.fresh(FIRST_KEY), false)
}

test('首次发送丢回执：失败气泡保留 first_screen_id 和 cmid，重发原样带且 Core 按原编号去重', async () => {
  let attempts = 0
  const { store, calls } = make((m, p) => {
    if (m !== 'chat.stream') return {}
    attempts += 1
    if (attempts === 1) return err('timeout', 'ack lost')
    return { message_id: p.client_message_id, session_id: 'main', duplicate: true }
  })
  await assert.rejects(store.send('main', ANNUAL.prompt, false, undefined, undefined, undefined, { first_screen_id: ANNUAL.id }))
  const failed = store.get('main').messages.find((m) => m.error)!
  assert.equal(failed.first_screen_id, ANNUAL.id)
  assert.match(failed.cmid!, /^[A-Za-z0-9_.:-]{8,128}$/)
  const cmid = failed.cmid

  await store.resend('main', failed)
  const sends = calls.filter((x) => x.m === 'chat.stream')
  assert.equal(sends.length, 2)
  assert.equal(sends[0].p.first_screen_id, ANNUAL.id)
  assert.equal(sends[1].p.first_screen_id, ANNUAL.id)
  assert.equal(sends[1].p.client_message_id, cmid)
  assert.equal(sends[1].p.text, ANNUAL.prompt)
  const [ok] = store.get('main').messages.filter((m) => m.role === 'user')
  assert.equal(ok.message_id, cmid)
  assert.equal(ok.first_screen_id, ANNUAL.id)
  assert.equal(ok.error, undefined)
})

test('首次发送未到 Core：失败气泡重发沿用原 cmid，不放宽成普通消息', async () => {
  let fail = true
  const { store, calls } = make((m, p) => {
    if (m !== 'chat.stream') return {}
    return fail ? err('offline') : { message_id: p.client_message_id, session_id: 'main' }
  })
  await assert.rejects(store.send('main', ANNUAL.prompt, false, undefined, undefined, undefined, { first_screen_id: ANNUAL.id }))
  const failed = store.get('main').messages.find((m) => m.error)!
  fail = false
  await store.resend('main', failed)
  const sends = calls.filter((x) => x.m === 'chat.stream')
  assert.equal(sends.length, 2)
  assert.equal(sends[1].p.client_message_id, sends[0].p.client_message_id)
  assert.equal(sends[1].p.first_screen_id, sends[0].p.first_screen_id)
})

test('本地排队首屏触发：队列项保留 first_screen_id 和 cmid，丢回执 / 排队重试都原样带', async () => {
  let fail = true
  const { store, busy, calls, ev } = make((m, p) => {
    if (m !== 'chat.stream') return {}
    return fail ? err('timeout', 'ack lost') : { message_id: p.client_message_id, session_id: 'main', queued: true, duplicate: true }
  })
  busy('main')
  await assert.rejects(store.send('main', ANNUAL.prompt, false, undefined, undefined, undefined, { first_screen_id: ANNUAL.id }, 'chat.stream', 'w27-web-queue-01'))
  const row = store.get('main').queue[0]
  assert.equal(row.local, true)
  assert.equal(row.first_screen_id, ANNUAL.id)
  assert.equal(row.cmid, 'w27-web-queue-01')
  assert.ok(row.error)

  fail = false
  await store.queueRetry('main', row.message_id)
  const sends = calls.filter((x) => x.m === 'chat.stream')
  assert.equal(sends.length, 2)
  assert.equal(sends[1].p.client_message_id, 'w27-web-queue-01')
  assert.equal(sends[1].p.first_screen_id, ANNUAL.id)
  const acked = store.get('main').queue[0]
  assert.equal(acked.message_id, 'w27-web-queue-01')
  assert.equal(acked.local, false)
  assert.equal(acked.first_screen_id, ANNUAL.id)

  const claimed = make((m) => (m === 'chat.stream' ? err('timeout') : {}))
  claimed.busy('main')
  await assert.rejects(claimed.store.send('main', ANNUAL.prompt, false, undefined, undefined, undefined, { first_screen_id: ANNUAL.id }, 'chat.stream', 'w27-web-claim-01'))
  claimed.ev('delta.message_start', { session_id: 'main', message_id: 'w27-web-claim-01', role: 'user', text: ANNUAL.prompt, queued: true })
  const claimedRow = claimed.store.get('main').queue.find((x) => x.message_id === 'w27-web-claim-01')!
  assert.equal(claimedRow.error, undefined)
  assert.equal(claimedRow.first_screen_id, ANNUAL.id)
  assert.equal(claimedRow.cmid, 'w27-web-claim-01')
})

test('过期首屏入口：明确提示、不可重发、清掉首屏缓存；排队失败也保留原因且不再发', async () => {
  primeFirstScreen()
  try {
    const { store, calls } = make((m) => (m === 'chat.stream' ? err('expired', '这条首屏推荐已失效。') : {}))
    const thrown: any = await store.send('main', ANNUAL.prompt, false, undefined, undefined, undefined, { first_screen_id: ANNUAL.id }).catch((e) => e)
    assert.equal(thrown.code, 'expired')
    assertFirstScreenGone()
    const failed = store.get('main').messages.find((m) => m.error)!
    assert.match(failed.error!, /失效/)
    assert.equal(failed.no_resend, true)
    assert.equal(failed.first_screen_id, ANNUAL.id)
    assert.equal(canResend('expired'), false)
    assert.match(sendError({ code: 'expired' }), /失效/)
    const n = calls.length
    await store.resend('main', failed)
    assert.equal(calls.length, n)
  } finally {
    cleanupFirstScreen()
  }

  primeFirstScreen()
  try {
    let fail = true
    const { store, busy, calls } = make((m) => (m === 'chat.stream' && fail ? err('expired', '这条首屏推荐已失效。') : {}))
    busy('main')
    await assert.rejects(store.send('main', ANNUAL.prompt, false, undefined, undefined, undefined, { first_screen_id: ANNUAL.id }, 'chat.stream', 'w27-web-expire-01'))
    assertFirstScreenGone()
    const row = store.get('main').queue.find((x) => x.cmid === 'w27-web-expire-01')!
    assert.match(row.error!, /失效/)
    assert.equal(row.no_resend, true)
    assert.equal(row.first_screen_id, ANNUAL.id)
    const n = calls.length
    fail = false
    await store.queueRetry('main', row.message_id)
    assert.equal(calls.length, n)
  } finally {
    cleanupFirstScreen()
  }
})

test('chat.retry 分流：delivered 只刷新提示；not_supported 不重发；只有 unknown_method 走旧 Core 新编号', async () => {
  const delivered = make((m) => {
    if (m === 'chat.retry') return err('delivered', '这份年度总结已经生成，无需重试。')
    if (m === 'chat.history') return { messages: [], has_more: false }
    return {}
  })
  delivered.ev('delta.message_start', { session_id: 'main', message_id: 'u-delivered', role: 'user', text: ANNUAL.prompt })
  const deliveredUser = delivered.store.get('main').messages.find((m) => m.message_id === 'u-delivered')!
  const deliveredErr: any = await delivered.store.retry('main', deliveredUser).catch((e) => e)
  assert.equal(deliveredErr.code, 'delivered')
  assert.match(deliveredErr.message, /已经生成/)
  assert.equal(delivered.calls.some((x) => x.m === 'chat.stream'), false)
  assert.equal(delivered.calls.some((x) => x.m === 'chat.history'), true)
  assert.equal(delivered.store.get('main').streaming, false)

  const unsupported = make((m) => (m === 'chat.retry' ? err('not_supported', '这条已并进当时那一轮，不能重试') : {}))
  unsupported.ev('delta.message_start', { session_id: 'main', message_id: 'u-unsupported', role: 'user', text: '普通消息' })
  const unsupportedUser = unsupported.store.get('main').messages.find((m) => m.message_id === 'u-unsupported')!
  await assert.rejects(unsupported.store.retry('main', unsupportedUser), (e: any) => e.code === 'not_supported')
  assert.equal(unsupported.calls.some((x) => x.m === 'chat.stream'), false)

  const oldCore = make((m, p) => {
    if (m === 'chat.retry') return err('unknown_method')
    if (m === 'chat.stream') return { message_id: p.client_message_id, session_id: 'main' }
    return {}
  })
  oldCore.ev('delta.message_start', { session_id: 'main', message_id: 'u-old', role: 'user', text: '旧端原话' })
  const oldUser = { ...oldCore.store.get('main').messages.find((m) => m.message_id === 'u-old')!, cmid: 'old-cmid-1234' }
  await oldCore.store.retry('main', oldUser)
  const resend = oldCore.calls.find((x) => x.m === 'chat.stream')
  assert.ok(resend)
  assert.notEqual(resend!.p.client_message_id, 'old-cmid-1234')
  assert.match(resend!.p.client_message_id, /^[A-Za-z0-9_.:-]{8,128}$/)
})

test('队列 UI 状态：专用年报项禁止移旁聊；拒绝时保留原队列；编辑成普通文本后允许移动', async () => {
  const canMove = (x: any) => (chatLib as any).canMoveQueuedToSide(x)
  let rejectMove = true
  const { store, calls, ev } = make((m) => {
    if (m === 'chat.queue.edit') return { session_id: 'main', items: [], text: '普通文本' }
    if (m === 'chat.queue.to_side') return rejectMove ? err('not_supported', '专用入口不能移动') : { session_id: 'side-1', message_id: 'u-side' }
    return {}
  })
  ev('chat.queue.updated', { session_id: 'main', items: [{ message_id: 'u-queue', text: ANNUAL.prompt, delivery: 'queue', annual_report_trigger: true }] })
  const locked = store.get('main').queue[0]
  assert.equal(locked.annual_report_trigger, true)
  assert.equal(canMove(locked), false)
  const mergedAfterRemoteEdit = chatLib.mergeQueue(
    [{ message_id: 'local_t', text: ANNUAL.prompt, local: true, cmid: 'cm_w27_remote', first_screen_id: ANNUAL.id, annual_report_trigger: true }],
    [{ message_id: 'cm_w27_remote', text: '普通文本', delivery: 'queue' }],
  )
  assert.equal(mergedAfterRemoteEdit[0].cmid, 'cm_w27_remote')
  assert.equal(mergedAfterRemoteEdit[0].annual_report_trigger, undefined)
  assert.equal(mergedAfterRemoteEdit[0].first_screen_id, undefined)
  assert.equal(canMove(mergedAfterRemoteEdit[0]), true)

  await assert.rejects(store.queueToSide('main', 'u-queue'))
  assert.deepEqual(store.get('main').queue.map((x) => x.message_id), ['u-queue'])

  await store.queueSave('main', 'u-queue', '普通文本', [])
  const editable = store.get('main').queue[0]
  assert.equal(editable.annual_report_trigger, undefined)
  assert.equal(editable.first_screen_id, undefined)
  assert.equal(canMove(editable), true)

  rejectMove = false
  assert.equal(await store.queueToSide('main', 'u-queue'), 'side-1')
  assert.equal(store.get('main').queue.length, 0)
  assert.ok(calls.some((x) => x.m === 'chat.queue.edit'))
})

test('首屏缓存：发消息 / 入队 / 清空 / home.updated 都清除 15s 新鲜度与缓存，不复活旧推荐', async () => {
  const events = (firstLib as any).FIRST_SCREEN_EVENTS as string[]
  for (const e of ['home.updated', 'onboarding.updated', 'chat.queue.updated', 'delta.message_start', 'chat.cleared']) {
    assert.ok(events.includes(e), `FIRST_SCREEN_EVENTS 缺 ${e}`)
  }
  assert.equal(typeof (coreLib as any).invalidateFirstScreenCache, 'function')

  primeFirstScreen()
  try {
    const { store } = make((m, p) => (m === 'chat.stream' ? { message_id: p.client_message_id, session_id: 'main' } : {}))
    await store.send('main', '直接发消息')
    assertFirstScreenGone()
  } finally { cleanupFirstScreen() }

  primeFirstScreen()
  try {
    const { store, busy } = make((m, p) => (m === 'chat.stream' ? { message_id: p.client_message_id, session_id: 'main', queued: true } : {}))
    busy('main')
    await store.send('main', '忙时入队')
    assertFirstScreenGone()
  } finally { cleanupFirstScreen() }

  primeFirstScreen()
  try {
    const { store } = make((m) => (m === 'chat.clear' ? { session_id: 'main', clear_id: 'clr_w27', cleared_at: Date.now(), kept: [], undo_left_ms: 600000 } : {}))
    await store.clearChat('main')
    assertFirstScreenGone()
  } finally { cleanupFirstScreen() }

  primeFirstScreen()
  try {
    const { ev } = make()
    ev('home.updated', { change: 'first_screen_consumed' })
    assertFirstScreenGone()
  } finally { cleanupFirstScreen() }
})

test('双端空主聊：A 首条入队后删除，B 收到事件无需刷新看不到旧入口；15 秒内清空也不复用', async () => {
  const fakeCore = () => ({
    info: { state: 'connected' }, session: { owner_id: 'w27_b' }, on: () => () => {}, onState: () => () => {}, request: async () => ({}),
  })
  const renderB = () => renderToStaticMarkup(
    h((coreLib as any).CoreCtx.Provider, { value: fakeCore() } as never, h(FirstScreen, { onRun: () => {} })),
  )
  primeFirstScreen()
  try {
    const { store, ev } = make()
    assert.match(renderB(), /fs-starter/)
    ev('home.updated', { change: 'first_screen_consumed' })
    assertFirstScreenGone()
    assert.doesNotMatch(renderB(), /fs-starter/)
    ev('chat.queue.updated', { session_id: 'main', items: [{ message_id: 'u-first', text: ANNUAL.prompt, delivery: 'queue', annual_report_trigger: true }] })
    assert.equal(store.get('main').queue.length, 1)
    ev('message.deleted', { session_id: 'main', message_id: 'u-first' })
    assert.equal(store.get('main').queue.length, 0)
    assert.doesNotMatch(renderB(), /fs-starter/)
  } finally { cleanupFirstScreen() }

  primeFirstScreen()
  try {
    const { store } = make((m) => {
      if (m === 'chat.clear') return { session_id: 'main', clear_id: 'clr_fast', cleared_at: Date.now(), kept: [], undo_left_ms: 600000 }
      if (m === 'chat.stream') return { message_id: 'u-fast', session_id: 'main' }
      return {}
    })
    await store.send('main', '首条消息')
    await store.clearChat('main')
    assertFirstScreenGone()
    assert.doesNotMatch(renderB(), /fs-starter/)
  } finally { cleanupFirstScreen() }
})
