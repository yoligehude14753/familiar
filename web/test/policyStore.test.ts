// 干什么：avatar policy 本地状态的单测（缓存读写、有缓存先用、服务端覆盖缓存、旧 Core 回打包值、旧形象留下的键不影响新形象）。
// 怎么跑（web/ 下）：npx rolldown test/policyStore.test.ts --file /tmp/policyStore.test.mjs --platform node && node --test /tmp/policyStore.test.mjs
// 需要：web/node_modules；不依赖 React、Core，用内存 storage 桩。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import defaults from '../src/components/soul/defaults.json'
import { POLICY_KEY, createPolicyStore, pullPolicy, readPolicyCache, writePolicyCache, type Storage } from '../src/components/soul/policyStore'

const pol = defaults as Record<string, any>
const mem = (init: Record<string, string> = {}): Storage & { m: Map<string, string> } => {
  const m = new Map(Object.entries(init))
  return { m, getItem: (k) => m.get(k) ?? null, setItem: (k, v) => { m.set(k, v) } }
}
const broken: Storage = { getItem: () => { throw new Error('denied') }, setItem: () => { throw new Error('denied') } }
const SLOW = { events: { base_debounce_ms: 200 } }
const OLD = { style: {}, shape: {}, palette: {}, pose: {}, mood: {}, head: {}, face: {}, cue: {}, motion: {}, idle: {}, tap: { single: ['wink'] }, action: { face: {} } }

test('打包策略只有当前形象', () => {
  for (const key of Object.keys(OLD).filter(k => !['tap', 'action'].includes(k))) assert.equal(key in pol, false, key)
  assert.equal(pol.mili.moods.idle, '00-idle')
})

test('policy 缓存读写；坏数据、不可用 storage 不抛', () => {
  const s = mem()
  assert.equal(readPolicyCache(s), null)
  writePolicyCache(s, SLOW)
  assert.deepEqual(readPolicyCache(s), SLOW)
  assert.equal(readPolicyCache(mem({ [POLICY_KEY]: '{bad' })), null)
  assert.equal(readPolicyCache(mem({ [POLICY_KEY]: '[1]' })), null)
  assert.equal(readPolicyCache(broken), null)
  assert.doesNotThrow(() => writePolicyCache(broken, {}))
  assert.equal(readPolicyCache(null), null)
})

test('启动有缓存：current = merge(defaults, 缓存)，已知', () => {
  const st = createPolicyStore(pol, mem({ [POLICY_KEY]: JSON.stringify(SLOW) }))
  assert.equal(st.known(), true)
  assert.equal(st.get().events.base_debounce_ms, 200)
  assert.deepEqual(st.get().mili, pol.mili) // 缓存里没有的键仍来自打包值
  assert.deepEqual(st.get().events.base_moods, pol.events.base_moods)
})

test('无缓存、storage 不可用：未知，用打包值', () => {
  const st = createPolicyStore(pol, mem())
  assert.equal(st.known(), false)
  assert.equal(st.get(), pol)
  assert.equal(createPolicyStore(pol, broken).known(), false)
  assert.equal(createPolicyStore(pol, null).known(), false)
})

test('服务端结果覆盖缓存并通知订阅者', () => {
  const s = mem({ [POLICY_KEY]: JSON.stringify({ events: { base_debounce_ms: 180 } }) })
  const st = createPolicyStore(pol, s)
  let n = 0
  st.subscribe(() => n++)
  st.apply(SLOW)
  assert.equal(n, 1)
  assert.equal(st.get().events.base_debounce_ms, 200)
  assert.deepEqual(JSON.parse(s.m.get(POLICY_KEY)!), SLOW)
  st.apply(null) // 非对象忽略
  assert.equal(n, 1)
  // 新启动读到的是服务端值
  assert.equal(createPolicyStore(pol, s).get().events.base_debounce_ms, 200)
})

test('失败：旧 Core 错误码算已知（打包值），超时 / 离线不算', () => {
  for (const code of ['timeout', 'offline', 'disconnected', undefined]) {
    const st = createPolicyStore(pol, mem())
    st.fail(code)
    assert.equal(st.known(), false, String(code))
  }
  for (const code of ['unknown_method', 'method_not_found']) {
    const st = createPolicyStore(pol, mem())
    let n = 0
    st.subscribe(() => n++)
    st.fail(code)
    assert.equal(st.known(), true, code)
    assert.equal(n, 1)
    assert.equal(st.get(), pol)
  }
})

test('旧 Core 错误码：即使有缓存也回到打包值，并覆盖缓存；超时不动缓存', () => {
  const s = mem({ [POLICY_KEY]: JSON.stringify(SLOW) })
  const st = createPolicyStore(pol, s)
  assert.equal(st.get().events.base_debounce_ms, 200)
  let n = 0
  st.subscribe(() => n++)
  st.fail('unknown_method')
  assert.equal(n, 1)
  assert.equal(st.known(), true)
  assert.equal(st.get().events.base_debounce_ms, pol.events.base_debounce_ms)
  assert.deepEqual(JSON.parse(s.m.get(POLICY_KEY)!), {})
  // 下次启动读到 {}：已知且是打包值
  const st2 = createPolicyStore(pol, s)
  assert.equal(st2.known(), true)
  assert.equal(st2.get().events.base_debounce_ms, pol.events.base_debounce_ms)
  const s3 = mem({ [POLICY_KEY]: JSON.stringify(SLOW) })
  const st3 = createPolicyStore(pol, s3)
  st3.fail('timeout')
  assert.equal(st3.get().events.base_debounce_ms, 200)
})

test('清除旧画法和无效的嵌套参数，保留受支持的事件配置', () => {
  const legacy = { ...OLD, ...SLOW }
  const s = mem({ [POLICY_KEY]: JSON.stringify(legacy) })
  const st = createPolicyStore(pol, s)
  assert.equal(st.known(), true)
  assert.deepEqual(JSON.parse(s.m.get(POLICY_KEY)!), SLOW)
  assert.deepEqual(st.get().mili, pol.mili)
  assert.deepEqual(st.get().action, pol.action)
  assert.equal(st.get().events.base_debounce_ms, 200)
  st.apply(OLD)
  assert.deepEqual(st.get(), pol)
  assert.deepEqual(JSON.parse(s.m.get(POLICY_KEY)!), {})
})

test('pullPolicy：成功 apply；CoreError.code 交给 fail；无码异常当离线', async () => {
  const s = mem({ [POLICY_KEY]: JSON.stringify(SLOW) })
  const st = createPolicyStore(pol, s)
  await pullPolicy(st, async () => { throw Object.assign(new Error('x'), { code: 'timeout' }) })
  assert.equal(st.get().events.base_debounce_ms, 200)
  await pullPolicy(st, async () => { throw new TypeError('network') })
  assert.equal(st.get().events.base_debounce_ms, 200)
  await pullPolicy(st, async () => { throw Object.assign(new Error('x'), { code: 'unknown_method' }) })
  assert.equal(st.get().events.base_debounce_ms, pol.events.base_debounce_ms)
  await pullPolicy(st, async () => ({ values: SLOW }))
  assert.equal(st.get().events.base_debounce_ms, 200)
  assert.deepEqual(JSON.parse(s.m.get(POLICY_KEY)!), SLOW)
  const st2 = createPolicyStore(pol, mem())
  await pullPolicy(st2, async () => { throw Object.assign(new Error('x'), { code: 'offline' }) })
  assert.equal(st2.known(), false)
})
