// 干什么：小窝手势判定的单测（轻点、点脸蛋、连点 3 下 / 6 下、来回摸、按住拎起、熟悉度增长、同一句不连着说）。
// 怎么跑（web/ 下）：npx rolldown test/den.test.ts --file /tmp/den.test.mjs --platform node && node --test /tmp/den.test.mjs
// 需要：web/node_modules；不依赖 React、Core、DOM，时钟、定时器、存储都注入。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { Den, bondLevel, denOn, zoneOf, type DenOut } from '../src/components/den/den'

const LINES = { tap: ['t1', 't2'], tapShy: ['shy'], tickle: ['tk'], pet: ['pet'], dizzy: ['dz'], lifted: ['up'], land: ['land'], heart: ['♥'] }
function mk(bond0 = 0.5, rng = () => 0.9) {
  let now = 0
  const timers: { f: () => void; at: number; on: boolean }[] = []
  const store = { v: bond0, add(d: number) { this.v = Math.max(0, Math.min(1, this.v + d)) } }
  const seen: DenOut[] = []
  const den = new Den((o) => seen.push(o), () => LINES, {
    now: () => now, rng, store,
    setTimer: (f, ms) => { const h = { f, at: now + ms / 1000, on: true }; timers.push(h); return h },
    clearTimer: (h) => { if (h) (h as { on: boolean }).on = false },
  })
  /** 时钟走到 t 秒，到点的定时器按顺序触发 */
  const go = (t: number) => { for (const h of [...timers].sort((a, b) => a.at - b.at)) if (h.on && h.at <= t) { now = h.at; h.on = false; h.f() } now = t }
  const tap = (x = 0.5, y = 0.4) => { den.pointerDown(x, y); go(now + 0.05); return den.pointerUp() }
  return { den, store, seen, go, tap, at: () => now }
}

test('点哪里：腮红附近算脸蛋，其余算脸', () => {
  assert.equal(zoneOf(0.35, 0.40), 'cheek')
  assert.equal(zoneOf(0.65, 0.40), 'cheek')
  assert.equal(zoneOf(0.5, 0.45), 'face')
  assert.equal(zoneOf(0.5, 0.66), 'face')
})

test('轻点：冒一句话、熟悉度涨一点，不换脸；同一句不连着说', () => {
  const { den, store, tap, go, at } = mk()
  assert.equal(tap(), 'tap')
  assert.equal(den.out.face, null)
  const first = den.out.line!.s
  assert.ok(LINES.tap.includes(first))
  assert.ok(Math.abs(store.v - 0.503) < 1e-9)
  go(at() + 5)
  tap()
  assert.notEqual(den.out.line!.s, first)
  assert.equal(den.out.line!.n, 2)
})

test('不熟的时候一半概率怕生', () => {
  const shy = mk(0.1, () => 0.1)
  shy.tap()
  assert.equal(shy.den.out.line!.s, 'shy')
  const bold = mk(0.1, () => 0.9)
  bold.tap()
  assert.ok(LINES.tap.includes(bold.den.out.line!.s))
})

test('点脸蛋怕痒：换成俏皮的脸，0.9 秒后换回', () => {
  const { den, tap, go, at } = mk()
  tap(0.35, 0.40)
  assert.equal(den.out.face, 'playful')
  assert.equal(den.out.line!.s, 'tk')
  go(at() + 1)
  assert.equal(den.out.face, null)
})

test('3 秒内连点：第 3 下开心 + ♥，第 6 下起吓一跳（越点越久）；隔久了重新数', () => {
  const { den, store, tap, go, at } = mk()
  tap(); tap()
  assert.equal(den.out.face, null)
  tap()
  assert.equal(den.out.face, 'happy')
  assert.equal(den.out.line!.s, '♥')
  assert.ok(store.v > 0.515)
  tap(); tap()
  tap()
  assert.equal(den.out.face, 'surprised')
  assert.equal(den.out.line!.s, 'dz')
  go(at() + 2.0)
  assert.equal(den.out.face, 'surprised')
  go(at() + 0.5)
  assert.equal(den.out.face, null)
  go(at() + 4)
  tap()
  assert.equal(den.out.face, null) // 重新从第 1 下数
})

test('来回摸：开心的脸，松手后再留 4 秒；熟悉度随摸的距离涨；松手不算点击', () => {
  const { den, store, go, at } = mk()
  den.pointerDown(0.3, 0.3)
  den.pointerMove(0.5, 0.3)
  assert.equal(den.out.face, 'happy')
  assert.equal(den.out.line!.s, 'pet')
  const b0 = store.v
  den.pointerMove(0.3, 0.3); den.pointerMove(0.5, 0.3)
  assert.ok(store.v > b0)
  assert.equal(den.pointerUp(), 'pet')
  go(at() + 3.9)
  assert.equal(den.out.face, 'happy')
  go(at() + 0.2)
  assert.equal(den.out.face, null)
})

test('按住不动 0.35 秒：拎起来（吓一跳的脸），跟着手指走、有边界；松手放下', () => {
  const { den, go } = mk()
  den.pointerDown(0.5, 0.5)
  go(0.34)
  assert.equal(den.out.face, null)
  go(0.36)
  assert.equal(den.out.face, 'surprised')
  assert.equal(den.out.line!.s, 'up')
  den.pointerMove(0.6, 0.3)
  assert.ok(Math.abs(den.out.lift[0] - 0.1) < 1e-9 && Math.abs(den.out.lift[1] + 0.2) < 1e-9)
  den.pointerMove(2, -2)
  assert.deepEqual(den.out.lift, [0.25, -0.33])
  assert.equal(den.pointerUp(), 'lift')
  assert.deepEqual(den.out.lift, [0, 0])
  assert.equal(den.out.face, null)
  assert.equal(den.out.line!.s, 'land')
})

test('按下后已经在摸了，到 0.35 秒不会变成拎起；按久了没动成也不算点击', () => {
  const a = mk()
  a.den.pointerDown(0.3, 0.3); a.den.pointerMove(0.5, 0.3)
  a.go(0.5)
  assert.equal(a.den.out.face, 'happy')
  const b = mk()
  b.den.pointerDown(0.5, 0.5); b.den.pointerMove(0.56, 0.5) // 挪了一点：不算不动，也还没到摸
  b.go(0.5)
  assert.equal(b.den.pointerUp(), null)
  assert.equal(b.den.out.line, null)
})

test('小窝只在功能表里明确开着时才有：表还没到、旧 Core 表里没有这一项、关着都没有', () => {
  assert.equal(denOn({}), false)
  assert.equal(denOn({ soul: { enabled: true } }), false)
  assert.equal(denOn({ pupu_avatar: { enabled: false } }), false)
  assert.equal(denOn({ pupu_avatar: { enabled: true } }), true)
})

test('熟悉度三档', () => {
  assert.deepEqual([0, 0.29, 0.3, 0.69, 0.7, 1].map(bondLevel), ['new', 'new', 'friend', 'friend', 'close', 'close'])
})
