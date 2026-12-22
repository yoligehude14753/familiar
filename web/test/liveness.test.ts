// 干什么：连接存活判定（net.ts Liveness）与界面门槛（CONN_UI / connStuck）——回音慢不等于断、页面被挂起（Mac 合盖、标签页冻结）后醒来不误判、
//         醒来立刻探一次、真断了照常判死；client.downSince 在 retryNow 时重新起算。
// 怎么跑（web/ 下）：npx rolldown test/liveness.test.ts --file /tmp/liveness.test.mjs --platform node && node --test /tmp/liveness.test.mjs
// 需要：web/node_modules；不连网，时钟是假的（直接调 tick）。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { CONN_UI, Liveness, NET, connStuck } from '../src/lib/net'

/** 假时钟 + 手动走拍：run(ms) 每 250 ms 调一次 tick；jump(ms) 模拟被挂起（时间过去了，中间一拍都没走） */
function rig() {
  let now = 1_000_000
  const out = { pings: 0, dead: 0 }
  const live = new Liveness(() => { out.pings++ }, () => { out.dead++ }, () => now)
  live.start(); live.stop() // 起点对齐假时钟；定时器停掉，下面手动走拍
  return {
    out, live,
    run(ms: number) { for (let t = 0; t < ms && !out.dead; t += 250) { now += 250; live.tick() } },
    jump(ms: number) { now += ms; live.tick() },
    rx() { live.rx() },
  }
}

test('空闲 25 s 发 ping，回音晚 9 s 不断，10 s 没回音才判死', () => {
  const r = rig()
  r.run(24_750); assert.equal(r.out.pings, 0)
  r.run(250); assert.equal(r.out.pings, 1)
  r.run(9_750); assert.equal(r.out.dead, 0) // 原来 3 s 就掐断
  r.run(1_000); assert.equal(r.out.dead, 1)
})

test('急探（回前台 / 切网）等 5 s', () => {
  const r = rig()
  r.live.probe(); assert.equal(r.out.pings, 1)
  r.run(4_750); assert.equal(r.out.dead, 0)
  r.run(750); assert.equal(r.out.dead, 1)
})

test('有回音就接着走下一轮', () => {
  const r = rig()
  r.run(25_000); r.run(500); r.rx()
  r.run(24_000); assert.equal(r.out.dead, 0); assert.equal(r.out.pings, 1)
  r.run(1_500); assert.equal(r.out.pings, 2)
})

test('等回音时被挂起 5 分钟：醒来不当场判死，回音到了连接照用', () => {
  const r = rig()
  r.run(25_000); assert.equal(r.out.pings, 1)
  r.jump(300_000); assert.equal(r.out.dead, 0) // 原来：now - pingAt > 3 s，当场掐断
  r.run(500); r.rx()
  r.run(20_000); assert.equal(r.out.dead, 0)
})

test('挂起后连接真的没了：从醒来起等满一个窗口再判死', () => {
  const r = rig()
  r.run(25_000)
  r.jump(300_000)
  r.run(9_500); assert.equal(r.out.dead, 0)
  r.run(1_000); assert.equal(r.out.dead, 1)
})

test('空闲时被挂起：醒来马上探一次，不等下一个 25 s', () => {
  const r = rig()
  r.run(1_000); assert.equal(r.out.pings, 0)
  r.jump(3_000); assert.equal(r.out.pings, 1)
  r.run(4_500); assert.equal(r.out.dead, 0)
  r.run(1_000); assert.equal(r.out.dead, 1) // 急探窗口 5 s
})

test('回复进行中 2 s 没帧就探', () => {
  const r = rig()
  r.live.turnStarted('req:1')
  r.run(1_750); assert.equal(r.out.pings, 0)
  r.run(500); assert.equal(r.out.pings, 1)
})

test('慢链路：按实测回音时延放宽，封顶 15 s', () => {
  const r = rig()
  for (let i = 0; i < 30; i++) { r.live.probe(); r.run(3_000); r.rx() } // 每次回音都要 3 s
  assert.equal(r.out.dead, 0)
  r.live.probe()
  r.run(11_000); assert.equal(r.out.dead, 0) // 4 × 3 s = 12 s
  r.run(1_500); assert.equal(r.out.dead, 1)
  assert.ok(NET.maxPongTimeoutMs === 15_000)
})

test('界面门槛：安静期 5 s；30 s 或连续 5 次失败 / 鉴权失败才算连不上', () => {
  assert.equal(CONN_UI.quietMs, 5_000)
  assert.equal(connStuck(6_000, 3), false)  // Core 重启：一两秒内被拒 3 次，还不算
  assert.equal(connStuck(15_000, 4), false)
  assert.equal(connStuck(8_000, 5), true)
  assert.equal(connStuck(30_000, 1), true)
  assert.equal(connStuck(0, 0, 'auth'), true)
})
