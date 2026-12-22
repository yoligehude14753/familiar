// 干什么：选路（net.ts pickRoute / decideRoute / RouteStats / shouldSwitch）——局域网通就用、公网同档按质量（成功率 + 延迟）、中继兜底、失败入口不拖慢首连、连着时明显更好才换。
// 怎么跑（web/ 下）：npx rolldown test/route.test.ts --file /tmp/route.test.mjs --platform node && node --test /tmp/route.test.mjs
// 需要：web/node_modules；不连网，用假探测。地址都是编造的，逻辑只看类型。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { MIN_CORE_PROTO, NET, PROTO, ROUTE, RouteStats, betterKnown, decideRoute, dropCountsAgainstRoute, pickRoute, protoIssue, shouldSwitch } from '../src/lib/net'

// 等待窗口放宽到 600 ms、计时断言都按它的比例算：闸门机器负载高时定时器会晚几十上百毫秒，绝对值 40–60 ms 的断言会偶发失败
NET.lanWaitMs = 600
ROUTE.settleMs = 300
const QUICK = NET.lanWaitMs / 2 // 「没等窗口」的上限
const lan = { url: 'http://192.168.1.20:18810', kind: 'lan' }
const tail = { url: 'http://100.101.102.103:18810', kind: 'tailscale' }
const cf = { url: 'https://core.example.com', kind: 'public' }
const edge = { url: 'https://core.203-0-113-7.sslip.io:8443', kind: 'public' }
const relay = { url: 'https://relay.example.net/h/abcdefghijklmnop', kind: 'relay' }
const roster = [lan, tail, cf, edge, relay]

/** ms = 多久回，ok = 通不通；没列的入口永远不回（挂住） */
const fake = (plan: Record<string, [number, boolean]>) => (u: string) =>
  new Promise<boolean>((r) => { const p = plan[u]; if (p) setTimeout(() => r(p[1]), p[0]) })

test('在家：局域网通就用，不等公网', async () => {
  const t0 = Date.now()
  const hit = await pickRoute(roster, fake({ [lan.url]: [5, true], [cf.url]: [1, true], [relay.url]: [0, true] }))
  assert.equal(hit, lan)
  assert.ok(Date.now() - t0 < QUICK)
})

test('在外面：局域网、tailnet 挂住，公网最多再等 lanWaitMs，不等 tailnet 超时', async () => {
  const t0 = Date.now()
  const hit = await pickRoute(roster, fake({ [cf.url]: [10, true], [edge.url]: [30, true], [relay.url]: [0, true] }))
  assert.equal(hit, cf)
  const ms = Date.now() - t0
  assert.ok(ms >= NET.lanWaitMs - 5 && ms < NET.lanWaitMs + QUICK, `用了 ${ms} ms`)
})

test('等待期定时器比 Date.now() 早到（机器忙时）：照样在定时器到点时选公网，不挂住', async () => {
  const real = Date.now
  let lag = 0
  Date.now = () => real() - lag
  try {
    const p = pickRoute([lan, tail, cf], fake({ [cf.url]: [5, true] }))
    lag = 20
    const hit = await Promise.race([p, new Promise((r) => setTimeout(() => r('hang'), NET.lanWaitMs + 500))])
    assert.equal(hit, cf)
  } finally { Date.now = real }
})

test('同档按延迟：tailnet 走中转比公网慢就用公网，直连更快就用 tailnet', async () => {
  assert.equal(await pickRoute([tail, cf], fake({ [tail.url]: [60, true], [cf.url]: [10, true] })), cf)
  assert.equal(await pickRoute([tail, cf], fake({ [tail.url]: [5, true], [cf.url]: [30, true] })), tail)
})

test('中继只在 tailnet、公网都不通时用', async () => {
  assert.equal(await pickRoute([cf, relay], fake({ [cf.url]: [40, true], [relay.url]: [0, true] })), cf)
  assert.equal(await pickRoute([cf, edge, relay], fake({ [cf.url]: [5, false], [edge.url]: [10, false], [relay.url]: [0, true] })), relay)
  assert.equal(await pickRoute([cf, relay], fake({ [cf.url]: [5, false], [relay.url]: [5, false] })), null)
})

test('失败过的入口不再等它，中继不用陪 tailnet 等超时；它这次回了照常参选', async () => {
  const mem = new RouteStats()
  mem.fail(cf.url); mem.fail(tail.url)
  const t0 = Date.now()
  assert.equal(await pickRoute([tail, cf, relay], fake({ [relay.url]: [5, true] }), mem), relay)
  assert.ok(Date.now() - t0 < QUICK)
  assert.equal(await pickRoute([tail, cf, relay], fake({ [cf.url]: [5, true], [relay.url]: [15, true] }), mem), cf)
})

test('11-11 现场：一半超时的 Cloudflare 先回、刚断过一次的 edge 晚到——仍选 edge', async () => {
  const mem = new RouteStats()
  for (let i = 0; i < 6; i++) i % 2 ? mem.ok(cf.url, 3000) : mem.fail(cf.url)
  for (let i = 0; i < 6; i++) mem.ok(edge.url, 1000)
  mem.fail(edge.url)
  assert.equal(await pickRoute([cf, edge], fake({ [cf.url]: [5, true], [edge.url]: [60, true] }), mem), edge)
})

test('没量过的同档入口：最多再等 settleMs；已知更差的不等', async () => {
  let t0 = Date.now()
  assert.equal(await pickRoute([cf, edge], fake({ [cf.url]: [5, true] })), cf)
  let ms = Date.now() - t0
  assert.ok(ms >= ROUTE.settleMs - 5 && ms < ROUTE.settleMs + QUICK, `用了 ${ms} ms`)
  const mem = new RouteStats()
  for (let i = 0; i < 4; i++) mem.fail(edge.url)
  mem.ok(edge.url, 3000)
  t0 = Date.now()
  assert.equal(await pickRoute([cf, edge], fake({ [cf.url]: [5, true] }), mem), cf)
  ms = Date.now() - t0
  assert.ok(ms < QUICK, `用了 ${ms} ms`)
})

test('探测结果在选完后照样记进质量（下次首连不再等它）', async () => {
  const mem = new RouteStats()
  await pickRoute([lan, cf], fake({ [lan.url]: [NET.lanWaitMs + 30, false], [cf.url]: [5, true] }), mem)
  await new Promise((r) => setTimeout(r, 200))
  assert.ok(mem.skip(lan.url))
  const t0 = Date.now()
  assert.equal(await pickRoute([lan, cf], fake({ [cf.url]: [5, true] }), mem), cf)
  assert.ok(Date.now() - t0 < QUICK)
})

test('RouteStats：代价 = 延迟 + 失败率 × 8 s', () => {
  const s = new RouteStats()
  assert.equal(s.cost(cf.url), undefined)
  s.ok(cf.url, 1000); assert.equal(s.cost(cf.url), 1000)
  s.fail(cf.url); assert.equal(s.cost(cf.url), 1000 + 0.25 * ROUTE.failPenaltyMs); assert.ok(s.skip(cf.url))
  s.ok(cf.url); assert.ok(!s.skip(cf.url)); assert.equal(s.cost(cf.url), 1000 + 0.1875 * ROUTE.failPenaltyMs)
  s.fail(edge.url); assert.equal(s.cost(edge.url), ROUTE.defaultRttMs + ROUTE.failPenaltyMs)
  s.clear(); assert.equal(s.cost(cf.url), undefined)
})

test('心跳往返比 health 探测超时还慢：算失败；否则带往返时间算成功', () => {
  const s = new RouteStats(), h = 'http://203.0.113.5:18820'
  s.ok(h, 100); s.echo(h, NET.probeHttpMs + 1); assert.equal(s.failRate(h), 0.25)
  s.echo(h, 200); assert.equal(s.failRate(h), 0.1875); assert.equal(s.cost(h), 125 + 0.1875 * ROUTE.failPenaltyMs)
  s.echo(cf.url, NET.probeHttpMs + 1); assert.equal(s.failRate(cf.url), 0) // https 探测超时更长
})

test('decideRoute：档位、局域网等待期、同档按代价与 settle 窗口', () => {
  const tiers = [0, 1, 2], no = [false, false, false]
  assert.equal(decideRoute(tiers, [undefined, 100, 50], no, [undefined, true, true], false, true), 'wait')
  assert.equal(decideRoute(tiers, [undefined, 100, 50], no, [undefined, true, true], false, false), 1)
  assert.equal(decideRoute(tiers, [undefined, undefined, 50], no, [undefined, undefined, true], false, false), 'wait')
  assert.equal(decideRoute(tiers, [], no, [false, false, false], false, false), 'none')
  assert.equal(decideRoute([], [], [], [], false, false), 'none')
  const pub = [1, 1, 1]
  assert.equal(decideRoute(pub, [7000, 1200, 9000], no, [true, true, false], false, false), 1)
  assert.equal(decideRoute(pub, [7000, 1000, undefined], no, [true, undefined, false], false, false), 'wait')
  assert.equal(decideRoute(pub, [7000, 1000, undefined], no, [true, undefined, false], true, false), 0)
  assert.equal(decideRoute(pub, [1000, 7000, undefined], no, [true, undefined, false], false, false), 0)
  assert.equal(decideRoute(pub, [7000, 9000, 9000], [false, true, true], [true, undefined, undefined], false, false), 0)
  assert.equal(decideRoute([0, 1], [9000, 1000], [true, false], [undefined, true], false, true), 1)
})

test('shouldSwitch：更低一档就换、不往中继换、同档要明显更好', () => {
  assert.equal(shouldSwitch(1, 1000, 0, 2500), true)
  assert.equal(shouldSwitch(1, 1000, 0, undefined), true) // 没量过：照旧换
  // 低档但很慢：超过当前 3 倍且超过 1 s 就不换（11-12 K20：61 → 4593、756 → 6461）
  assert.equal(shouldSwitch(1, 61, 0, 4593), false)
  assert.equal(shouldSwitch(1, 756, 0, 6461), false)
  assert.equal(shouldSwitch(1, 1000, 0, 5000), false)
  assert.equal(shouldSwitch(1, 100, 0, 900), true) // 9 倍但不到 1 s：换
  assert.equal(shouldSwitch(1, 2000, 0, 5900), true) // 不到 3 倍：换
  assert.equal(shouldSwitch(1, 9000, 2, 100), false)
  assert.equal(shouldSwitch(1, 7000, 1, 1100), true)
  assert.equal(shouldSwitch(1, 1500, 1, 900), false)
  assert.equal(shouldSwitch(1, 1800, 1, 850), false)
  assert.equal(shouldSwitch(1, undefined, 1, 100), false)
})

test('betterKnown：只看已有记录——当前入口明显变差就去比，没量过 / 刚失败的局域网、只是略好的不算', () => {
  const st = new RouteStats()
  st.ok(edge.url, 1500); st.ok(cf.url, 1000); st.fail(cf.url); st.fail(cf.url) // 连着的 cf 代价 ~4500
  assert.equal(betterKnown(cf.url, [lan, cf, edge], st), true)
  assert.equal(betterKnown(edge.url, [lan, cf, edge], st), false) // 局域网没量过
  st.fail(lan.url)
  assert.equal(betterKnown(edge.url, [lan, cf, edge], st), false) // 局域网刚失败
  st.ok(lan.url, 50)
  assert.equal(betterKnown(edge.url, [lan, cf, edge], st), false) // 刚失败过一次：代价 ~6 s，低档也不换
  for (let i = 0; i < 4; i++) st.ok(lan.url, 50)
  assert.equal(betterKnown(edge.url, [lan, cf, edge], st), true) // 稳定通了：换回局域网
  const near = new RouteStats(); near.ok(edge.url, 1200); near.ok(cf.url, 900)
  assert.equal(betterKnown(edge.url, [cf, edge], near), false)
  assert.equal(betterKnown(edge.url, [edge, relay], (near.ok(relay.url, 10), near)), false) // 不往中继换
})

test('探测通、握手连续不通的入口降到最后一档：同一网络上一直选别的，网络变化或用户点重试才恢复', async () => {
  const st = new RouteStats()
  const probes = fake({ [lan.url]: [5, true], [cf.url]: [10, true], [relay.url]: [0, true] })
  st.handshakeFail(lan.url)
  assert.equal(st.demoted(lan.url), false) // 一次不算
  assert.equal(await pickRoute(roster, probes, st), lan)
  st.handshakeFail(lan.url)
  assert.equal(st.demoted(lan.url), true)
  assert.equal(st.tier(lan.url, lan.kind), 3)
  // 探测照样通、成功样本也不撤销降档：选公网
  assert.equal(await pickRoute(roster, probes, st), cf)
  assert.equal(await pickRoute(roster, probes, st), cf)
  // 换线比较也看降档：连着公网时不会因为局域网「更低一档」换过去
  assert.equal(shouldSwitch(st.tier(cf.url, cf.kind), st.cost(cf.url), st.tier(lan.url, lan.kind), st.cost(lan.url)), false)
  // 其余都不通时仍会试它
  assert.equal(await pickRoute([lan, cf], fake({ [lan.url]: [5, true], [cf.url]: [5, false] }), st), lan)
  // 用户点重试：恢复原档位
  st.clearDemoted()
  assert.equal(st.tier(lan.url, lan.kind), 0)
  assert.equal(await pickRoute(roster, probes, st), lan)
  // 网络变化（clear）同样恢复；握手成功也清掉连续计数
  st.handshakeFail(lan.url); st.handshakeFail(lan.url); st.clear()
  assert.equal(st.demoted(lan.url), false)
  st.handshakeFail(lan.url); st.handshakeOk(lan.url); st.handshakeFail(lan.url)
  assert.equal(st.demoted(lan.url), false)
})

test('Core 说 bye（重启 / 停服）后到下次连上之前，断开和探测不通都不记成入口坏了；握手通了恢复记录（T-384）', () => {
  let now = 1_000_000
  const st = new RouteStats(() => now)
  st.ok(lan.url, 30)
  st.holdForRestart()
  st.fail(lan.url); st.handshakeFail(lan.url); st.handshakeFail(lan.url)
  assert.equal(st.cost(lan.url), 30)
  assert.equal(st.demoted(lan.url), false)
  st.handshakeOk(lan.url) // 重启完连上：解除
  st.fail(lan.url)
  assert.ok((st.cost(lan.url) ?? 0) > 30)
  const st2 = new RouteStats(() => now)
  st2.holdForRestart(); now += ROUTE.restartHoldMs + 1 // 说了 bye 却一直没回来：过了窗口照常记
  st2.fail(cf.url)
  assert.ok((st2.cost(cf.url) ?? 0) > ROUTE.defaultRttMs)
})

test('连着时断开：先说了 bye 或重连后 started_at 变了（Core 重启过）不算入口坏；同一个 Core 进程才算（T-384）', () => {
  assert.equal(dropCountsAgainstRoute(true, 5, 5), false)
  assert.equal(dropCountsAgainstRoute(false, 5, 9), false)
  assert.equal(dropCountsAgainstRoute(false, 5, 5), true)
  assert.equal(dropCountsAgainstRoute(false, undefined, 9), true) // 老 Core 不带 started_at：照旧记
})

test('协议版本：Core 回 client_too_old 要升级这端；Core 协议低于最低要求要升级 Core；老 Core 不带 proto 算 0（T-379）', () => {
  assert.equal(protoIssue({ errorCode: 'client_too_old' }), 'client')
  assert.equal(protoIssue({ errorCode: 'unauthorized' }), undefined)
  assert.equal(protoIssue({ coreProto: PROTO }), undefined)
  assert.equal(protoIssue({ coreProto: undefined }), MIN_CORE_PROTO > 0 ? 'core' : undefined)
  assert.equal(protoIssue({ coreProto: 1, minCore: 2 }), 'core')
})
