// 干什么：Core 盖了 push 戳就只照它弹（null 不弹、前台不弹、alert=false 静音）；旧 Core 没盖戳时 route=in_app 不弹、其余照弹；动态更新一律不弹；
// 同会话同一类消息只留一条（tag = 会话 + 类别）；别的设备读过 / 会话删了撤掉；新设备要登录弹一条、处理完撤掉。
// 怎么跑（web/ 下）：npx rolldown test/notifyRoute.test.ts --file /tmp/notifyRoute.test.mjs --platform node && node --test /tmp/notifyRoute.test.mjs
// 需要：web/node_modules；不连 Core，用假 Notification 记录弹出。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { handleNotifyEvent } from '../src/lib/notifyPrefs'

// Notification / hasFocus 只在弹的时候读，import 之后再装桩即可
const popped: string[] = []
const bodies: string[] = []
const closed: string[] = []
const g = globalThis as any
const silent: string[] = []
g.Notification = class {
  static permission = 'granted'; onclick: any; onclose: any; tag: string
  constructor(title: string, o: any) { this.tag = o.tag; popped.push(o.tag); bodies.push(o.body); if (o.silent) silent.push(o.tag) }
  close() { closed.push(this.tag); this.onclose?.() }
}
g.document.hasFocus = () => false
g.focus ??= () => {}
const now = () => Date.now()
const ev = (id: string, extra: any) => handleNotifyEvent({ event: 'bot_message', ts_ms: now(), payload: { session_id: 'main', message_id: id, title: 'Familiar', preview: 'hi', notify_body: 'hi', source: 'proactive', ...extra } })
const updated = (session_id: string, change: string) => handleNotifyEvent({ event: 'sessions.updated', ts_ms: now(), payload: { session_id, change } })

test('route=in_app 不弹，缺省 / push 照弹', () => {
  ev('m1', { route: 'in_app' })
  ev('m2', {})
  ev('m3', { route: 'push' })
  assert.deepEqual(popped, ['msg:main:msg', 'msg:main:msg'])
})

test('Core 的 push 戳：null 只在站内，有值才弹，alert=false 静音；前台时只有你要的提醒在别的会话照弹', () => {
  popped.length = 0
  ev('p1', { push: null })
  ev('p2', { push: { cls: 'urgent', alert: true } })
  ev('p3', { push: { cls: 'blocked', alert: false } })
  assert.deepEqual(popped, ['msg:main:urgent', 'msg:main:blocked'])
  assert.deepEqual(silent, ['msg:main:blocked'])
  g.document.hasFocus = () => true
  try {
    popped.length = 0
    ev('p4', { push: { cls: 'blocked', alert: true } })
    ev('p5', { push: { cls: 'asked', alert: true }, session_id: 'other' })
    assert.deepEqual(popped, ['msg:other:asked'])
  } finally { g.document.hasFocus = () => false }
})

test('同会话同一类合成一条（新的替换旧的），不同会话 / 不同类各一条；同一条消息不弹第二次', () => {
  popped.length = 0; bodies.length = 0
  const urgent = { cls: 'urgent', alert: true }
  ev('c1', { session_id: 's1', push: urgent, notify_body: '一' })
  ev('c2', { session_id: 's1', push: urgent, notify_body: '二' })
  ev('c2', { session_id: 's1', push: urgent, notify_body: '二' })
  ev('c3', { session_id: 's1', push: { cls: 'blocked', alert: true } })
  ev('c4', { session_id: 's2', push: urgent })
  assert.deepEqual(popped, ['msg:s1:urgent', 'msg:s1:urgent', 'msg:s1:blocked', 'msg:s2:urgent'])
  assert.deepEqual(bodies.slice(0, 2), ['一', '二'])
})

test('别的设备读过 / 会话删了：只撤这个会话的消息通知；主聊天的空 session_id 也认', () => {
  closed.length = 0
  const urgent = { cls: 'urgent', alert: true }
  ev('r1', { session_id: 'r1s', push: urgent })
  ev('r2', { session_id: 'r2s', push: urgent })
  ev('r3', { session_id: '', push: urgent })
  updated('r1s', 'message')
  assert.deepEqual(closed, [])
  updated('r1s', 'seen')
  assert.deepEqual(closed, ['msg:r1s:urgent'])
  updated('r2s', 'deleted')
  assert.deepEqual(closed, ['msg:r1s:urgent', 'msg:r2s:urgent'])
  updated('main', 'seen')
  assert.ok(closed.includes('msg:main:urgent'))
  assert.ok(closed.slice(2).every((x) => x.startsWith('msg:main:')))
  const n = closed.length
  updated('r1s', 'seen')
  assert.equal(closed.length, n)
})

test('新设备登录通知已移除：login.requested / login.decided 不再弹、也不再撤', () => {
  popped.length = 0; closed.length = 0
  handleNotifyEvent({ event: 'login.requested', ts_ms: now(), payload: { request_id: 'L1', display_name: 'Pixel', device_family: 'phone', route: 'lan' } })
  handleNotifyEvent({ event: 'login.decided', ts_ms: now(), payload: { request_id: 'L1', status: 'approved' } })
  assert.deepEqual(popped, [])
  assert.deepEqual(closed, [])
})

test('动态更新不弹；审批照 push 戳', () => {
  popped.length = 0
  handleNotifyEvent({ event: 'feed.updated', ts_ms: now(), payload: { change: 'edition_created', units: 3, edition_id: 'e1' } })
  handleNotifyEvent({ event: 'approval.requested', ts_ms: now(), payload: { approval_id: 'a1', status: 'pending', notify: { title: '需要你批准：付款', body: '点开核对' }, push: null } })
  handleNotifyEvent({ event: 'approval.requested', ts_ms: now(), payload: { approval_id: 'a2', status: 'pending', notify: { title: '需要你批准：付款', body: '点开核对' }, push: { cls: 'blocked', alert: true } } })
  assert.deepEqual(popped, ['ap:a2'])
})

test('会话归档 / 删除：撤掉这条会话弹过的消息和审批通知，别的会话的不动；别的设备读过只撤消息、审批留着', () => {
  closed.length = 0
  ev('k1', { session_id: 's_arch' })
  ev('k2', { session_id: 's_keep' })
  handleNotifyEvent({ event: 'approval.requested', ts_ms: Date.now(), payload: { approval_id: 'a9', session_id: 's_arch', status: 'pending', notify: { title: '需要你批准：付款', body: '点开核对' }, push: { cls: 'blocked', alert: true } } })
  handleNotifyEvent({ event: 'sessions.updated', ts_ms: Date.now(), payload: { session_id: 's_arch', change: 'archived' } })
  assert.deepEqual(closed.sort(), ['ap:a9', 'msg:s_arch:msg'])  // 消息通知的 tag 是「会话 + 类」
  closed.length = 0
  ev('k4', { session_id: 's_seen' })
  handleNotifyEvent({ event: 'approval.requested', ts_ms: Date.now(), payload: { approval_id: 'a10', session_id: 's_seen', status: 'pending', notify: { title: '需要你批准：付款', body: '点开核对' }, push: { cls: 'blocked', alert: true } } })
  updated('s_seen', 'seen')
  assert.deepEqual(closed, ['msg:s_seen:msg'])
  ev('k3', { session_id: 's_del' })
  handleNotifyEvent({ event: 'sessions.updated', payload: { session_id: 's_del', change: 'deleted' } })
  assert.ok(closed.includes('msg:s_del:msg') && !closed.includes('msg:s_keep:msg'))
})

test('授权状态：http 地址（非安全上下文）单列 insecure，和浏览器不支持分开', async () => {
  const { authState, authStateSync, requestAuth } = await import('../src/lib/notifyPrefs')
  const prev = g.isSecureContext
  try {
    g.isSecureContext = false
    assert.equal(authStateSync(), 'insecure')
    assert.equal(await authState(), 'insecure')
    assert.equal(await requestAuth(), 'insecure')
    g.isSecureContext = true
    assert.equal(authStateSync(), 'granted')
    const N = g.Notification
    delete g.Notification
    assert.equal(authStateSync(), 'unsupported')
    g.Notification = N
  } finally { g.isSecureContext = prev }
})

test('macOS 授权状态：从没申请 / 申请失败 / 拒绝 / 允许 分开；旧版原生只给 notifications 时照旧', async () => {
  const { nativeAuthOf } = await import('../src/lib/notifyPrefs')
  assert.equal(nativeAuthOf({ notifications: 'unknown', notifications_state: 'not_determined' }), 'default')
  assert.equal(nativeAuthOf({ notifications: 'unknown', notifications_state: 'request_failed' }), 'request_failed')
  assert.equal(nativeAuthOf({ notifications: 'denied', notifications_state: 'denied' }), 'system_denied')
  assert.equal(nativeAuthOf({ notifications: 'granted', notifications_state: 'granted' }), 'granted')
  assert.equal(nativeAuthOf({ notifications: 'unknown' }), 'default')
  assert.equal(nativeAuthOf({ notifications: 'denied' }), 'system_denied')
  assert.equal(nativeAuthOf({ notifications: 'granted' }), 'granted')
  assert.equal(nativeAuthOf(null), 'granted')
  assert.equal(nativeAuthOf({ notifications_state: 'weird', notifications: 'denied' }), 'system_denied')
})

test('响到什么程度按 push.cls：卡在你身上的留在屏幕上；标题按来源；真弹出来了报 push.shown', async () => {
  const { onNotifyConnected } = await import('../src/lib/notifyPrefs')
  const sticky: string[] = []
  const titles: Record<string, string> = {}
  const reported: any[] = []
  const N = g.Notification
  g.Notification = class { static permission = 'granted'; onclick: any; onclose: any; constructor(title: string, o: any) { titles[o.tag] = title; if (o.requireInteraction) sticky.push(o.tag) } close() {} }
  try {
    onNotifyConnected(async (m: string, p: any) => { if (m === 'push.shown') reported.push(p); return {} as any }, 'Familiar')
    // 通知 tag 按「会话 + 类」（同会话同一类只留一条最新的），这里每条放在不同会话里分别看
    ev('l1', { session_id: 's1', push: { cls: 'blocked', alert: true, key: 'blocked:browser:t1' }, source: 'browser' })
    ev('l2', { session_id: 's2', push: { cls: 'asked', alert: true, key: 'asked:run:r1' }, source: 'task', notify_kind: 'reminder' })
    ev('l3', { session_id: 's3', push: { cls: 'asked', alert: true, key: 'asked:tell:sub:a' }, source: 'reply' })
    ev('l4', { session_id: 's4', push: { cls: 'asked', alert: true, key: 'asked:run:r2' }, source: 'task' })
    assert.deepEqual(sticky, ['msg:s1:blocked'])
    assert.equal(titles['msg:s2:asked'], '提醒')
    assert.equal(titles['msg:s3:asked'], 'Familiar')
    assert.equal(titles['msg:s4:asked'], '定时任务')
    await new Promise((r) => setTimeout(r, 0))
    assert.deepEqual(reported.map((x) => x.key), ['blocked:browser:t1', 'asked:run:r1', 'asked:tell:sub:a', 'asked:run:r2'])
    assert.equal(reported[0].cls, 'blocked')
  } finally { g.Notification = N }
})

test('补推判定与新鲜度边界：共享用例 proto/vectors/notify_replay.json（三端同一份）', async () => {
  const { replaySkips, freshEvent, noteCoreNow } = await import('../src/lib/notifyPrefs')
  const { readFileSync } = await import('node:fs')
  const vec = JSON.parse(readFileSync(process.cwd() + '/../proto/vectors/notify_replay.json', 'utf8'))  // 须在 web/ 下跑（同 modules.test.ts）
  const now = 1_800_000_000_000
  noteCoreNow(now, now)
  for (const c of vec.cases) {
    const i = c.input
    const got = i.kind === 'replay' ? replaySkips(i.seq || undefined, i.hello_seq, i.offline_ms, i.cls) : freshEvent(now - i.age_ms, now)
    assert.equal(got, c.expect, c.name)
  }
  noteCoreNow(0)
})

test('补推按 seq 判，不看时钟：本机钟拨快 1 小时结果不变（r2 S20-F1 / Lean replayed_urgent_pops_when_clock_slow）', async () => {
  const { replaySkips, LONG_OFFLINE_MS } = await import('../src/lib/notifyPrefs')
  const realNow = Date.now
  try {
    Date.now = () => realNow() + 3600_000
    assert.equal(replaySkips(51, 50, LONG_OFFLINE_MS + 1, 'asked'), false)
    assert.equal(replaySkips(50, 50, LONG_OFFLINE_MS + 1, 'urgent'), true)
  } finally { Date.now = realNow }
})

test('10 分钟内才弹按 Core 钟算：本机钟快 / 慢都不影响（G-C8-07）', async () => {
  const { freshEvent, noteCoreNow } = await import('../src/lib/notifyPrefs')
  const core = 1_800_000_000_000 // Core 的钟（固定时刻，不读真实时间）
  try {
    noteCoreNow(core, core + 30 * 60_000) // 本机钟快 30 分钟
    assert.equal(freshEvent(core - 60_000, core + 30 * 60_000 + 5_000), true) // 1 分钟前的事件照弹
    assert.equal(freshEvent(core - 11 * 60_000, core + 30 * 60_000), false)
    noteCoreNow(core, core - 2 * 3600_000) // 本机钟慢 2 小时：补推的历史不当新事件
    assert.equal(freshEvent(core - 60 * 60_000, core - 2 * 3600_000), false)
    assert.equal(freshEvent(core - 60_000, core - 2 * 3600_000), true)
    assert.equal(freshEvent(undefined, core), false) // 不带 ts_ms 当旧事件
    noteCoreNow(undefined, core + 30 * 60_000) // 旧 Core 不给 now_ms：按本机钟（原样）
    assert.equal(freshEvent(core - 60_000, core + 30 * 60_000), false)
  } finally {
    noteCoreNow(undefined)
  }
})
