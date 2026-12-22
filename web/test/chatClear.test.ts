// 干什么：清空对话（chat.clear）：旧 Core 不显示入口、清空后只留分界点之后的（本机发送中的、没办完的事留着并排最上）、别的端清的同样生效、
// 撤销重拉、顶部「已清空 · 撤销」何时在、往前翻页游标跳过没办完的事、搜索定位翻到分界点后改带 cleared 往回找、看完回来收窄、审批卡过滤、确认框文案。
// 怎么跑（web/ 下）：npx rolldown test/chatClear.test.ts --file /tmp/chatClear.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/chatClear.test.mjs
// 需要：web/node_modules；不连 Core，用假 client。
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ChatStore, keptFirst } from '../src/lib/chat'
import { showAfterClear } from '../src/lib/approvalAnchor'
import { clearLines, undoRow } from '../src/lib/chatClear'
import type { Approval, Message } from '../src/lib/types'

const T = 1_800_000_000_000 // 毫秒时间戳（小于 1e12 的数各处按秒算）
const msg = (id: string, at: number, extra: Partial<Message> = {}): Message => ({ message_id: id, role: 'user', text: id, presentations: [], created_at: T + at, ...extra })

function make(reply: (m: string, p: any) => any = () => ({})) {
  let fn: (e: any) => void = () => {}
  const calls: { m: string; p: any }[] = []
  const c: any = {
    on: (f: any) => { fn = f }, onState: () => () => {}, info: { state: 'connected' }, session: { node_id: 'n', access_token: 'pat' },
    request: async (m: string, p: any) => { calls.push({ m, p }); const r = reply(m, p); if (r instanceof Error) throw r; return r },
  }
  const store = new ChatStore(c)
  return { store, calls, ev: (event: string, payload: any) => fn({ type: 'event', event, payload, seq: 0, ts_ms: Date.now() }) }
}

test('旧 Core（chat.history 不带 cleared_at）不显示入口；新 Core 没清空过也显示', async () => {
  let withKey = false
  const { store } = make((m) => (m === 'chat.history' ? { messages: [], has_more: false, ...(withKey ? { cleared_at: null, clear_id: null } : {}) } : {}))
  await store.load('s1')
  assert.equal(store.canClear('s1'), false)
  withKey = true
  await store.load('s1')
  assert.equal(store.canClear('s1'), true)
  assert.equal(store.get('s1').clearedAt, null)
})

test('清空：分界点之前的去掉，本机发送中的和没办完的事留着、排最上；不再往前翻', async () => {
  const { store, calls } = make((m) => {
    if (m === 'chat.history') return { messages: [msg('m1', 1000), msg('k1', 1500, { role: 'assistant' }), msg('m2', 2000)], has_more: true, cleared_at: null, clear_id: null }
    if (m === 'chat.clear') return { session_id: 's1', clear_id: 'clr_1', cleared_at: T + 3000, kept: ['k1'] }
    return {}
  })
  await store.load('s1')
  ;(store as any).touch('s1', (s: any) => { s.messages.push(msg('local_9', 2500)) })
  const r = await store.clearChat('s1')
  assert.equal(r.clear_id, 'clr_1')
  assert.deepEqual(calls.find((x) => x.m === 'chat.clear')!.p, { session_id: 's1' })
  const st = store.get('s1')
  assert.deepEqual(st.messages.map((m) => m.message_id), ['k1', 'local_9'])
  assert.ok(st.messages[0].kept && st.messages[0].cleared)
  assert.equal(st.hasMore, false)
  assert.equal(st.clearedAt, T + 3000)
})

test('别的端清的（chat.cleared 事件）：同样变成清空后的样子；之后到的消息照常显示', async () => {
  const { store, ev } = make((m) => (m === 'chat.history' ? { messages: [msg('m1', 1000)], has_more: false, cleared_at: null, clear_id: null } : {}))
  await store.load('s1')
  ev('chat.cleared', { session_id: 's1', clear_id: 'clr_2', cleared_at: T + 1500, kept: [] })
  assert.deepEqual(store.get('s1').messages, [])
  ev('delta.message_start', { session_id: 's1', message_id: 'p1', role: 'assistant' })
  assert.deepEqual(store.get('s1').messages.map((m) => m.message_id), ['p1'])
})

test('撤销：带 clear_id 调 undo，重拉历史', async () => {
  let n = 0
  const { store, calls } = make((m) => {
    if (m === 'chat.history') { n++; return { messages: n > 1 ? [msg('m1', 1000)] : [], has_more: false, cleared_at: n > 1 ? null : T + 2000, clear_id: n > 1 ? null : 'clr_3' } }
    if (m === 'chat.clear.undo') return { session_id: 's1', clear_id: null, cleared_at: null, kept: [], undone: true }
    return {}
  })
  await store.load('s1')
  await store.undoClear('s1', 'clr_3')
  await new Promise((r) => setTimeout(r, 0))
  assert.deepEqual(calls.find((x) => x.m === 'chat.clear.undo')!.p, { session_id: 's1', clear_id: 'clr_3' })
  assert.deepEqual(store.get('s1').messages.map((m) => m.message_id), ['m1'])
  assert.equal(store.get('s1').clearedAt, null)
})

test('往前翻页的游标跳过排在最上的「没办完的事」；翻回来的那页仍让它们排最上', async () => {
  const { store } = make((m, p) => {
    if (m !== 'chat.history') return {}
    if (!p.before) return { messages: [msg('k1', 100, { kept: true, cleared: true }), msg('n2', 2000), msg('n3', 3000)], has_more: true, cleared_at: T + 1000, clear_id: 'c' }
    return { messages: [msg('k1', 100, { kept: true, cleared: true }), msg('n1', 1500)], has_more: false, cleared_at: T + 1000, clear_id: 'c' }
  })
  await store.load('s1')
  assert.equal(store.oldest('s1'), 'n2')
  await store.load('s1', store.oldest('s1'))
  assert.deepEqual(store.get('s1').messages.map((m) => m.message_id), ['k1', 'n1', 'n2', 'n3'])
})

test('搜索定位清空前的消息：翻到分界点没找到，改带 cleared:true 往回找；回到聊天收窄', async () => {
  const { store, calls } = make((m, p) => {
    if (m !== 'chat.history') return {}
    if (p.cleared) return p.before ? { messages: [msg('old1', 100, { cleared: true })], has_more: false, cleared_at: T + 1000, clear_id: 'c' }
      : { messages: [msg('old2', 500, { cleared: true }), msg('n1', 2000)], has_more: true, cleared_at: T + 1000, clear_id: 'c' }
    return { messages: [msg('n1', 2000)], has_more: false, cleared_at: T + 1000, clear_id: 'c' }
  })
  await store.load('s1')
  assert.equal(await store.locate('s1', 'old1'), true)
  assert.equal(store.get('s1').wide, true)
  assert.deepEqual(store.get('s1').messages.map((m) => m.message_id), ['old1', 'old2', 'n1'])
  assert.ok(calls.some((x) => x.m === 'chat.history' && x.p.cleared === true && x.p.before === 'old2'))
  store.narrow('s1')
  await new Promise((r) => setTimeout(r, 0))
  assert.equal(store.get('s1').wide, false)
  assert.deepEqual(store.get('s1').messages.map((m) => m.message_id), ['n1'])
  assert.equal(calls.at(-1)!.p.cleared, undefined)
})

test('没清空过的会话：定位找不到就是找不到，不改带 cleared', async () => {
  const { store, calls } = make((m) => (m === 'chat.history' ? { messages: [msg('n1', 2000)], has_more: false, cleared_at: null, clear_id: null } : {}))
  await store.load('s1')
  assert.equal(await store.locate('s1', 'nope'), false)
  assert.ok(!calls.some((x) => x.p?.cleared))
})

test('keptFirst：没办完的事排最上，其余先后不变', () => {
  assert.deepEqual(keptFirst([msg('a', 1), msg('k', 0, { kept: true }), msg('b', 2)]).map((m) => m.message_id), ['k', 'a', 'b'])
})

test('审批卡：清空后等批的照画，清空前已决定的不画', () => {
  const a = (status: string, at: number) => ({ approval_id: status + at, status, created_at: T + at } as unknown as Approval)
  assert.equal(showAfterClear(a('pending', 100), T + 1000), true)
  assert.equal(showAfterClear(a('approved', 100), T + 1000), false)
  assert.equal(showAfterClear(a('approved', 2000), T + 1000), true)
  assert.equal(showAfterClear(a('approved', 100), null), true)
})

test('确认框文案：固定三句，正在回复 / 排着的按情况加；等审批的不再单独说（清空不带回任何卡）', () => {
  assert.equal(clearLines('Familiar', null).length, 3)
  const all = clearLines('Familiar', { busy: true, queued: 2, open: 1 })
  assert.equal(all.length, 5)
  assert.ok(all[1].includes('Familiar') && all[4].includes('2'))
  assert.equal(clearLines('Familiar', { busy: false, queued: 0, open: 0 }).length, 3)
  // 冒烟 D5：第一句回答「一条不剩吗、后台的事怎么办、能不能撤销」，不出现「同步」
  const first = clearLines('Familiar', null)[0]
  assert.ok(first.includes('收起') && first.includes('后台') && first.includes('10 分钟内可以撤销') && !first.includes('同步'))
})

test('顶部「已清空 · 撤销」：撤销时间内一直在（刷新后按 Core 给的剩余时长接着算），过了时间、清空后发了消息、在看清空前的都不画', async () => {
  const { store, ev } = make((m) => (m === 'chat.history' ? { messages: [], has_more: false, cleared_at: T + 1000, clear_id: 'clr_7', undo_left_ms: 60_000 } : {}))
  await store.load('s1') // 刷新 / 换设备：从 chat.history 拿
  const now = Date.now()
  assert.equal(undoRow(store.get('s1'), now), 'clr_7')
  assert.equal(undoRow(store.get('s1'), now + 61_000), null)
  ev('delta.message_start', { session_id: 's1', message_id: 'p1', role: 'assistant' }) // 主动消息不算
  assert.equal(undoRow(store.get('s1'), now), 'clr_7')
  ;(store as any).touch('s1', (s: any) => { s.messages.push(msg('k1', 500, { kept: true })) }) // 清空前没办完的事也不算
  assert.equal(undoRow(store.get('s1'), now), 'clr_7')
  ;(store as any).touch('s1', (s: any) => { s.messages.push(msg('local_1', 2000)) })
  assert.equal(undoRow(store.get('s1'), now), null)
  assert.equal(undoRow({ clearId: 'c', undoUntil: now + 1000, wide: true, messages: [] }, now), null)
  ev('chat.cleared', { session_id: 's2', clear_id: 'clr_8', cleared_at: T, kept: [], undo_left_ms: 600_000 }) // 别的端清的：本端也有这一行
  assert.equal(undoRow(store.get('s2')), 'clr_8')
  ev('chat.cleared', { session_id: 's2', clear_id: null, cleared_at: null, kept: [], undo_left_ms: 0, undone: true })
  assert.equal(undoRow(store.get('s2')), null)
})
