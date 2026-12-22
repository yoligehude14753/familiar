// 干什么：窗口已经停在首屏时再点 familiar://join#…（P1 热启动）——Windows 壳只 loadURL 一个「同路径、只换 hash」的地址
//   （app://familiar/index.html#join=…，windows/src/entry.ts joinLoadUrl），文档不重载，模块顶层那次 takeHashJoinLink() 早跑完了。
//   这里验 lib/join.ts 的 watchHashJoin + 兑换闸：每次 hash 变化都擦 hash 并只兑换一次、重复派发 / 进行中 / 已成功都不重入、
//   会话被清空（resetJoinGate）之后换一条新链接还能再兑一次 —— 闸防的是同一次加入重入，不是「这个页面只许加入一次」（P2）、
//   取消订阅后不再收、地址栏里不留令牌。
// 怎么跑（web/ 下）：bash test/run_all.sh hashjoinWatch
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { beginJoin, endJoin, joinBlocked, resetJoinGate, watchHashJoin } from '../src/lib/join'

/** 壳里那一页的地址（和 H5 的 https://<入口>#join=… 同一个形状） */
const ORIGIN = 'app://familiar'
const TOKEN = 'eyJ2IjoxLCJ0IjoiaG90In0'
const OTHER = 'eyJ2IjoxLCJ0IjoiaG90MiJ9'

/** 一个够用的假浏览器：window 的 hashchange 监听登记表、location、history.replaceState（真的把 hash 一起换掉） */
function browser(init: { hash?: string; pathname?: string; search?: string } = {}) {
  const g = globalThis as any
  const keep = { window: g.window, location: g.location, history: g.history }
  const handlers: (() => void)[] = []
  const rewrites: string[] = []
  const loc = { origin: ORIGIN, protocol: 'app:', host: 'familiar', pathname: init.pathname ?? '/index.html', search: init.search ?? '', hash: init.hash ?? '' }
  g.window = {
    addEventListener: (t: string, f: () => void) => { if (t === 'hashchange') handlers.push(f) },
    removeEventListener: (t: string, f: () => void) => {
      if (t !== 'hashchange') return
      const i = handlers.indexOf(f)
      if (i >= 0) handlers.splice(i, 1)
    },
  }
  g.location = loc
  // 真浏览器的 replaceState 换的是整个地址（hash 一并没了）：这里跟着改 loc —— 同一个 handler 再跑一遍就找不到 hash 了
  g.history = { replaceState: (_s: unknown, _t: string, url: string) => { rewrites.push(url); loc.hash = '' } }
  /** 浏览器派发一次 hashchange（页面自己的监听器都会收到） */
  const fire = () => { for (const f of [...handlers]) f() }
  /** 用户点开一条加入链接：地址栏换成带 hash 的地址，浏览器随后派发 hashchange */
  const click = (hash: string) => { loc.hash = hash; fire() }
  const done = () => { g.window = keep.window; g.location = keep.location; g.history = keep.history }
  return { loc, handlers, rewrites, fire, click, done }
}

test('闸：一次只放一个；失败放行（用户可能换了新链接），成功之后再也不发起', () => {
  resetJoinGate()
  assert.equal(joinBlocked(), false)
  const r1 = beginJoin()
  assert.ok(r1 >= 0)
  assert.equal(beginJoin(), -1, '进行中：第二次占不到闸')
  assert.equal(joinBlocked(), true)
  endJoin(false, r1)
  assert.equal(joinBlocked(), false, '这一遍失败：放行（换一条链接还能兑）')
  const r2 = beginJoin()
  assert.ok(r2 >= 0)
  endJoin(true, r2)
  assert.equal(joinBlocked(), true, '已经加入成功：闸关上')
  assert.equal(beginJoin(), -1, '成功之后不再发起（令牌已经用掉了）')
  resetJoinGate()
  assert.equal(joinBlocked(), false)
})

test('hashchange 到了就擦掉 hash 并兑换一次：同一条重复派发不重入（令牌不进地址栏历史）', () => {
  resetJoinGate()
  const b = browser()
  const got: string[] = []
  const off = watchHashJoin((link) => got.push(link))
  try {
    b.click('#join=' + TOKEN)
    assert.deepEqual(got, [ORIGIN + '/index.html#join=' + TOKEN], '取出来的是壳刚加载的那条地址，形状和 H5 一致')
    assert.deepEqual(b.rewrites, ['/index.html'], '取出来就 replaceState：令牌不留在地址栏 / 历史 / 后端日志里')
    assert.equal(b.loc.hash, '', '地址栏里没有 hash 了')
    b.fire()
    b.fire() // 浏览器重发、StrictMode 再来一遍：hash 已经擦掉，找不到就没得兑
    assert.equal(got.length, 1, '重复派发只兑一次')
    assert.deepEqual(b.rewrites, ['/index.html'])
  } finally { off(); b.done() }
})

test('加入进行中 / 已经成功：hash 照样擦掉，但不重复发起（一次令牌被 Core 用掉，第二遍只会得到「过期 / 已用」）', () => {
  resetJoinGate()
  const b = browser()
  const got: string[] = []
  const off = watchHashJoin((link) => got.push(link))
  try {
    const r1 = beginJoin()
    assert.ok(r1 >= 0, '页面上那一次已经在跑')
    b.click('#join=' + TOKEN)
    assert.deepEqual(got, [], '进行中：不发起第二次')
    assert.equal(b.loc.hash, '', '就算不兑，hash 也照样擦掉（令牌不留在地址栏）')
    endJoin(false, r1) // 这一遍失败，闸放开
    b.click('#join=' + OTHER)
    assert.deepEqual(got, [ORIGIN + '/index.html#join=' + OTHER], '失败之后换一条新链接还能兑')
    const r2 = beginJoin()
    endJoin(true, r2) // 这一遍成功
    b.click('#join=' + OTHER)
    assert.equal(got.length, 1, '已经加入成功：不再发起')
  } finally { off(); b.done(); resetJoinGate() }
})

// agy 终审 P2：endJoin(true) 把 joinedOnce 永久置 true 之后，同一个 SPA 生命周期里「换个地址」回首屏
// （FIRSTOPEN_EVENT 清会话 → resetJoinGate）再来一条新 #join=，必须还能兑一次；没复位时照旧防重入。
test('加入成功后会话被清空 / 回到首屏（resetJoinGate）：换一条新链接还能再兑一次；没复位时仍防重入', () => {
  resetJoinGate()
  const b = browser()
  const got: string[] = []
  // 和 main.tsx 的 redeemHashJoin 一样：先过闸，成功就 endJoin(true)
  const redeem = (link: string) => { const r = beginJoin(); if (r < 0) return; got.push(link); endJoin(true, r) }
  const off = watchHashJoin(redeem)
  try {
    b.click('#join=' + TOKEN)
    assert.deepEqual(got, [ORIGIN + '/index.html#join=' + TOKEN], '第一次：照常兑')
    b.click('#join=' + OTHER)
    assert.equal(got.length, 1, '没复位：闸关着（同一次加入不重入），新链接只擦不兑')
    assert.equal(b.loc.hash, '', '不兑也照样擦掉 hash（令牌不留在地址栏）')
    resetJoinGate() // FIRSTOPEN_EVENT：清会话、回首屏
    b.click('#join=' + OTHER)
    assert.deepEqual(got[1], ORIGIN + '/index.html#join=' + OTHER, '复位之后：换一条新链接能再兑一次')
    assert.equal(got.length, 2)
    assert.equal(b.loc.hash, '', '这一条的 hash 也擦掉了')
    assert.deepEqual(b.rewrites, ['/index.html', '/index.html', '/index.html'])
  } finally { off(); b.done(); resetJoinGate() }
})

test('复位之前那次兑换的 endJoin 晚到：不许把新一格的闸重新关上', () => {
  resetJoinGate()
  const b = browser()
  const got: string[] = []
  let pendingRound = -1
  const redeem = (link: string) => { const r = beginJoin(); if (r < 0) return; pendingRound = r; got.push(link) } // 这一轮先不放闸（晚点才回来）
  const off = watchHashJoin(redeem)
  try {
    b.click('#join=' + TOKEN)
    assert.equal(got.length, 1)
    resetJoinGate() // 会话被清空：上一轮作废
    endJoin(true, pendingRound)   // 上一轮那次兑换这时才成功返回
    assert.equal(joinBlocked(), false, '跨了 reset 的旧成功不算数，闸不该被它关上')
    b.click('#join=' + OTHER)
    assert.deepEqual(got[1], ORIGIN + '/index.html#join=' + OTHER, '新链接照常兑')
    assert.equal(got.length, 2)
  } finally { off(); b.done(); resetJoinGate() }
})

test('挂监听时已经在 hash 里的那一条：订阅那一刻就兑掉（模块加载完到 effect 挂上之间的空档）', () => {
  resetJoinGate()
  const b = browser({ hash: '#join=' + TOKEN, pathname: '/h/abcdefghijklmnop' })
  const got: string[] = []
  const off = watchHashJoin((link) => got.push(link))
  try {
    assert.deepEqual(got, [ORIGIN + '/h/abcdefghijklmnop#join=' + TOKEN])
    assert.deepEqual(b.rewrites, ['/h/abcdefghijklmnop'])
  } finally { off(); b.done() }
})

test('不是加入链接的 hash 不动：不兑、也不 replaceState（#/chat 这类路由 hash 是页面自己的）', () => {
  resetJoinGate()
  const b = browser()
  const got: string[] = []
  const off = watchHashJoin((link) => got.push(link))
  try {
    b.click('#/chat')
    assert.deepEqual(got, [])
    assert.deepEqual(b.rewrites, [], '没命中就不碰地址栏')
    assert.equal(b.loc.hash, '#/chat', '路由 hash 原样留着')
  } finally { off(); b.done() }
})

test('取消订阅之后不再收（effect 卸载 / StrictMode 重挂）', () => {
  resetJoinGate()
  const b = browser()
  const got: string[] = []
  const off = watchHashJoin((link) => got.push(link))
  off()
  try {
    assert.deepEqual(b.handlers, [], '监听器已经摘掉')
    b.click('#join=' + TOKEN)
    assert.deepEqual(got, [])
    assert.equal(b.loc.hash, '#join=' + TOKEN, '没人消费就不动地址栏')
  } finally { b.done() }
})
