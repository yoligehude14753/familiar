// 干什么：冷启动首屏缓存（lib/bootCache）：主聊天最近消息、会话列表按账号存本机；重启后 ChatStore 连上之前先显示，连上后被 chat.history 覆盖；流式中 / 失败的消息不存；设备被移除时清掉、不再写回（T-363）。
// 怎么跑（web/ 下）：npx rolldown test/bootCache.test.ts --file /tmp/bootCache.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/bootCache.test.mjs
// 需要：web/node_modules；不连 Core，用假 client。
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { BOOT_MSGS, bootClear, bootGet, bootMessages, bootSet } from '../src/lib/bootCache'
import { ChatStore, MAIN } from '../src/lib/chat'
import { CoreClient } from '../src/lib/client'

const msg = (id: string, extra: any = {}) => ({ message_id: id, role: 'assistant', text: 't' + id, presentations: [], created_at: 1, ...extra }) as any
const sess = (id: string) => ({ session_id: id, title: id, kind: 'side', updated_at: 1 }) as any
const reset = () => localStorage.removeItem('pam.boot.v1')

function client(owner: string, history: () => any) {
  let fn: (e: any) => void = () => {}
  const c: any = {
    on: (f: any) => { fn = f }, onState: () => () => {}, info: { state: 'connected' }, session: { node_id: 'n', access_token: 'pat', owner_id: owner },
    request: async (m: string) => (m === 'chat.history' ? history() : m === 'sessions.list' ? { sessions: [] } : m === 'approvals.list' ? { approvals: [] } : {}),
  }
  return { c, ev: (event: string, payload: any) => fn({ type: 'event', event, payload, seq: 0, ts_ms: Date.now() }) }
}

test('按账号存取：别的账号读不到，两格互不覆盖', () => {
  reset()
  bootSet('o1', 'main', [msg('a')])
  bootSet('o1', 'sessions', [sess('s1')])
  assert.deepEqual(bootGet('o1', 'main')?.map((m) => m.message_id), ['a'])
  assert.deepEqual(bootGet('o1', 'sessions')?.map((s) => s.session_id), ['s1'])
  assert.equal(bootGet('o2', 'main'), null)
  assert.equal(bootGet(undefined, 'sessions'), null)
  bootSet('o2', 'sessions', [sess('x')])
  assert.equal(bootGet('o1', 'main'), null, '换了账号：上一个账号的不留')
})

test('只存已写完的最近若干条，本地状态字段不存', () => {
  const ms = [...Array.from({ length: BOOT_MSGS + 5 }, (_, i) => msg('m' + i, { key: 'k' + i })), msg('live', { streaming: true }), msg('step', { stepping: true }), msg('bad', { error: '发送失败' })]
  const out = bootMessages(ms)
  assert.equal(out.length, BOOT_MSGS)
  assert.equal(out[0].message_id, 'm5')
  assert.equal(out.at(-1)!.message_id, 'm' + (BOOT_MSGS + 4))
  assert.ok(out.every((m) => m.key === undefined))
})

test('太大不存（不挤掉别的本机数据）', () => {
  reset()
  bootSet('o1', 'main', [msg('a', { text: 'x'.repeat(500_000) })])
  assert.equal(bootGet('o1', 'main'), null)
})

test('ChatStore：连上之前先显示缓存，loaded 仍是 false；chat.history 回来后覆盖并写回', async () => {
  reset()
  bootSet('o1', 'main', [msg('old1'), msg('old2')])
  const { c } = client('o1', () => ({ messages: [msg('new1')] }))
  const store = new ChatStore(c)
  const st = store.get(MAIN)
  assert.deepEqual(st.messages.map((m) => m.message_id), ['old1', 'old2'])
  assert.equal(st.loaded, false, '仍按未加载处理：连上后照常重拉')
  await store.load(MAIN)
  assert.deepEqual(store.get(MAIN).messages.map((m) => m.message_id), ['new1'])
  await new Promise((r) => setTimeout(r, 2100))
  assert.deepEqual(bootGet('o1', 'main')?.map((m) => m.message_id), ['new1'])
})

test('ChatStore：别的账号的缓存不显示', () => {
  reset()
  bootSet('o1', 'main', [msg('old1')])
  const { c } = client('o2', () => ({ messages: [] }))
  assert.equal(new ChatStore(c).get(MAIN).messages.length, 0)
})

test('被移除：CoreClient 进「已移除」时清掉缓存（T-363）', () => {
  reset()
  bootSet('o1', 'main', [msg('a')])
  bootSet('o1', 'sessions', [sess('s1')])
  const c = new CoreClient({ base: 'http://x.lan', roster: [], node_id: 'n', access_token: 'pat', refresh_token: 'r', owner_id: 'o1', saved_at: Date.now() } as any)
  ;(c as any).markRemoved()
  assert.equal(c.info.error, 'removed')
  assert.equal(localStorage.getItem('pam.boot.v1'), null)
  bootSet('o1', 'main', [msg('b')])
  bootClear()
  assert.equal(bootGet('o1', 'main'), null, '退出登录（回分流页）同样清掉')
})

test('被移除：ChatStore 排着的那次写回不再把聊天写回本机', async () => {
  reset()
  const { c } = client('o1', () => ({ messages: [msg('new1')] }))
  const store = new ChatStore(c)
  await store.load(MAIN)
  c.info = { state: 'idle', error: 'removed' }
  bootClear()
  await new Promise((r) => setTimeout(r, 2100))
  assert.equal(bootGet('o1', 'main'), null)
})

test('发出带密码的消息：ack 带回打码后的正文就换掉气泡；ack 之前的用户消息不进本机缓存', async () => {
  reset()
  let ack: (v: any) => void = () => {}
  const { c } = client('o1', () => ({ messages: [] }))
  const req = c.request
  c.request = (m: string, p: any) => (m === 'chat.stream' ? new Promise((r) => { ack = r }) : req(m, p))
  const store = new ChatStore(c)
  await store.load(MAIN)
  const sent = store.send(MAIN, '支付密码是 382915')
  const pending = store.get(MAIN).messages.at(-1)!
  assert.equal(pending.text, '支付密码是 382915')
  assert.deepEqual(bootMessages(store.get(MAIN).messages), [], '还没 ack：原文不存进本机缓存')
  ack({ message_id: 'm1', session_id: 'main', user_text: '支付密码是 （已隐去的密码）' })
  await sent
  const got = store.get(MAIN).messages.find((m) => m.message_id === 'm1')!
  assert.equal(got.text, '支付密码是 （已隐去的密码）')
  await new Promise((r) => setTimeout(r, 2100))
  assert.ok(!JSON.stringify(localStorage.getItem('pam.boot.v1')).includes('382915'), '本机缓存里没有原文')
})
