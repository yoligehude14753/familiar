// 干什么：useQuery 的请求调度（lib/queryFlight.ts）：同 key 并发只发一次、进页在新鲜窗口内不重发、事件让 key 过期、重连全部过期、失败不留在途；useQuery 状态（queryStatus）。
//   「切页请求次数」的断言：同一时刻 4 个组件取 core.status 只发 1 次（改前每个组件各发 1 次 = 4 次），来回切 5 次页只发首次那 1 次。
// 怎么跑：web/node_modules/.bin/rolldown web/test/queryFlight.test.ts --file /tmp/pam-queryFlight.test.cjs --platform node --format cjs && node --test /tmp/pam-queryFlight.test.cjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { FRESH_MS, createQueryFlight, createResumeGate, RESUME_MS } from '../src/lib/queryFlight'
import { queryStatus } from '../src/lib/core'

const clock = () => { let t = 1_000_000; return { now: () => t, tick: (ms: number) => { t += ms } } }
const counter = () => { let n = 0; return { fetcher: () => Promise.resolve({ n: ++n }), get n() { return n } } }

test('同一时刻 4 个组件取同一个 key：只发 1 次（改前 4 次）', async () => {
  const f = createQueryFlight(), c = counter()
  const rs = await Promise.all([1, 2, 3, 4].map(() => f.fetch('core.status {}', c.fetcher)))
  assert.equal(c.n, 1)
  assert.deepEqual(rs.map((r) => r.n), [1, 1, 1, 1])
  assert.equal(f.pending(), 0)
})

test('来回切 5 次页（挂载取数）：新鲜窗口内只发首次那 1 次', async () => {
  const k = clock(), f = createQueryFlight(k.now), c = counter()
  let sent = 0
  const mount = async () => { if (f.fresh('feed.list {}')) return; sent++; await f.fetch('feed.list {}', c.fetcher) }
  for (let i = 0; i < 5; i++) { await mount(); k.tick(2000) }
  assert.equal(sent, 1)
  k.tick(FRESH_MS) // 窗口过了：再进页要重拉
  await mount()
  assert.equal(sent, 2)
})

test('force（事件 / 手动刷新）：同一事件让多个组件同时重拉时合并成一次', async () => {
  const f = createQueryFlight()
  let n = 0
  const slow = () => new Promise<number>((r) => setTimeout(() => r(++n), 5))
  f.watch('k', ['x.updated'])
  f.invalidate('x.updated')
  const a = f.fetch('k', slow, true), b = f.fetch('k', slow, true), c = f.fetch('k', slow, true) // 三个组件收到同一个事件
  await Promise.all([a, b, c]); assert.equal(n, 1)
})

test('force_after_invalidate_does_not_reuse_older_flight：过期之前发出的在途请求不复用（r2 S28-F1）', async () => {
  const k = clock(), f = createQueryFlight(k.now)
  let n = 0
  const slow = () => new Promise<number>((r) => setTimeout(() => r(++n), 5))
  f.watch('sessions.list {}', ['sessions.updated'])
  const before = f.fetch('sessions.list {}', slow, true) // t=0：变更前发出，挂着
  k.tick(50); f.invalidate('sessions.updated') // t=50：变更事件到了
  k.tick(10) // t=60：事件后重拉，哪怕离上一个请求只有 60 ms（旧规则 100 ms 内会复用）
  const after = f.fetch('sessions.list {}', slow, true)
  assert.notEqual(before, after)
  await Promise.all([before, after]); assert.equal(n, 2)
  // 变更前的那个请求晚回来，也不算一次「新鲜」的成功：进页还要重拉
  f.invalidate('sessions.updated')
  const stale = f.fetch('sessions.list {}', () => Promise.resolve(9), true)
  f.invalidate('sessions.updated')
  await stale
  assert.equal(f.fresh('sessions.list {}'), false)
})

test('重连（invalidateAll）之后的 force 也不复用重连前发出的请求', async () => {
  const f = createQueryFlight()
  let n = 0
  const slow = () => new Promise<number>((r) => setTimeout(() => r(++n), 5))
  const old = f.fetch('k', slow)
  f.invalidateAll()
  const fresh = f.fetch('k', slow, true)
  await Promise.all([old, fresh]); assert.equal(n, 2)
})

test('事件到达让登记过的 key 过期；重连全部过期；没登记的不受影响', async () => {
  const k = clock(), f = createQueryFlight(k.now), c = counter()
  await f.fetch('goals.list {}', c.fetcher); await f.fetch('tasks.list {}', c.fetcher); await f.fetch('core.status {}', c.fetcher)
  f.watch('goals.list {}', ['goals.updated']); f.watch('tasks.list {}', ['tasks.updated'])
  f.invalidate('goals.updated')
  assert.equal(f.fresh('goals.list {}'), false)
  assert.equal(f.fresh('tasks.list {}'), true)
  assert.equal(f.fresh('core.status {}'), true)
  f.invalidateAll()
  assert.equal(f.fresh('tasks.list {}') || f.fresh('core.status {}'), false)
})

test('预取（touch）记一次成功；请求失败不留在途、不记成功', async () => {
  const f = createQueryFlight()
  f.touch('feed.list {}'); assert.equal(f.fresh('feed.list {}'), true)
  await assert.rejects(f.fetch('x', () => Promise.reject(new Error('boom'))))
  assert.equal(f.pending(), 0); assert.equal(f.fresh('x'), false)
  assert.equal((await f.fetch('x', () => Promise.resolve(7))), 7) // 失败后能重发
})

test('queryStatus：没数据在取 = loading；有数据在取 = refreshing（页面别再换骨架）；有数据空闲 = ready；没数据且失败 = error', () => {
  assert.equal(queryStatus(null, true, null), 'loading')
  assert.equal(queryStatus(null, false, null), 'error') // 不在取、没数据也没错误：不能永远 loading
  assert.equal(queryStatus({ a: 1 }, true, null), 'refreshing')
  assert.equal(queryStatus({ a: 1 }, false, null), 'ready')
  assert.equal(queryStatus(null, false, '出错了'), 'error')
  assert.equal(queryStatus({ a: 1 }, false, '出错了'), 'ready') // 有旧数据：保留显示，错误另行提示
})

test('在途请求被 forget / invalidate 取代后，下一次取数不复用旧请求，旧回包也不算当前', async () => {
  const f = createQueryFlight()
  let n = 0
  const slow = () => new Promise<number>((r) => setTimeout(() => r(++n), 5))
  const p1 = f.fetchResult('k', slow)
  f.forget('k')
  const p2 = f.fetchResult('k', slow, true)
  const [r1, r2] = await Promise.all([p1, p2])
  assert.equal(n, 2)
  assert.equal(f.isCurrent('k', r1.token), false)
  assert.equal(f.isCurrent('k', r2.token), true)
})

test('回前台：藏得不够久不刷新，藏够 RESUME_MS 才刷新，且只刷新一次（G9-09）', () => {
  let t = 0
  const g = createResumeGate(() => t, RESUME_MS)
  assert.equal(g.show(), false) // 没藏过
  g.hide(); t += RESUME_MS - 1; assert.equal(g.show(), false) // 短切
  g.hide(); t += RESUME_MS; assert.equal(g.show(), true)
  assert.equal(g.show(), false) // 同一次回前台不重复
  g.hide(); t += 10; g.hide(); t += RESUME_MS // 连续 hide 以第一次为准
  assert.equal(g.show(), true)
})
