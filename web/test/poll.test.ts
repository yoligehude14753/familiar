// 干什么：定时去问 Core 的写法（lib/poll.ts startPoll）：页面藏着不问、上一次没回来不再发、回到前台马上补问、停了就彻底停。
//   原来 PhoneTasks / BackgroundPanel / Delegated / Inspiration / NoModelEntry / 设置里的更新状态各写一个 setInterval，藏着也照样问，慢网下请求越叠越多。
// 怎么跑（web/ 下）：npx rolldown test/poll.test.ts --file /tmp/poll.test.mjs --platform node && node --test --test-force-exit /tmp/poll.test.mjs
// 需要：web/node_modules；不连 Core，假时钟、假可见性。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { startPoll, type PollEnv } from '../src/lib/poll'

function fakeEnv() {
  let hidden = false
  let tick: (() => void) | null = null
  let vis: (() => void) | null = null
  const env: PollEnv = {
    hidden: () => hidden,
    onVisibility: (cb) => { vis = cb; return () => { vis = null } },
    setInterval: (cb) => { tick = cb; return 1 },
    clearInterval: () => { tick = null },
  }
  return { env, fire: () => tick?.(), setHidden: (h: boolean) => { hidden = h; vis?.() }, running: () => tick !== null, listening: () => vis !== null }
}

test('可见时每个周期调一次，immediate 时开始先调一次', () => {
  const f = fakeEnv(); let n = 0
  startPoll(() => { n++ }, 3000, { env: f.env, immediate: true })
  assert.equal(n, 1)
  f.fire(); f.fire()
  assert.equal(n, 3)
})

test('页面藏着不调；回到前台马上补调一次，不等下个周期', () => {
  const f = fakeEnv(); let n = 0
  startPoll(() => { n++ }, 3000, { env: f.env })
  f.setHidden(true)
  f.fire(); f.fire()
  assert.equal(n, 0)
  f.setHidden(false)
  assert.equal(n, 1)
})

test('上一次没回来不再发下一次；回来（成功或失败）之后接着发', async () => {
  const f = fakeEnv(); let n = 0
  let release!: (ok: boolean) => void
  startPoll(() => { n++; return new Promise((res, rej) => { release = (ok) => (ok ? res(1) : rej(new Error('x'))) }) }, 3000, { env: f.env })
  f.fire(); f.fire(); f.fire()
  assert.equal(n, 1, '没回来时不叠请求')
  release(false)
  await new Promise((r) => setImmediate(r))
  f.fire()
  assert.equal(n, 2, '失败也算结束')
})

test('同步抛错不会把轮询卡死', () => {
  const f = fakeEnv(); let n = 0
  startPoll(() => { n++; throw new Error('boom') }, 3000, { env: f.env })
  f.fire(); f.fire()
  assert.equal(n, 2)
})

test('停止之后计时器和可见性监听都撤掉', () => {
  const f = fakeEnv(); let n = 0
  const stop = startPoll(() => { n++ }, 3000, { env: f.env })
  stop()
  assert.equal(f.running(), false)
  assert.equal(f.listening(), false)
  f.fire(); f.setHidden(false)
  assert.equal(n, 0)
})
