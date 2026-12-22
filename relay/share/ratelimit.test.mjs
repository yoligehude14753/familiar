// 共享算力中继的两处单元测试（不起 wrangler，直接在 node 里用假 Durable Object storage 跑 worker.js 的类）：
//   1. 兑换防爆破（R-08）：只限产生失败的来源；没有全局熔断；计数落 storage，换一个实例（= DO 被回收）不清零；反复被限的来源加码；过期记录被清扫；记录上限；错误码与提示不变。
//   2. 用量对账（R-02）：分享方 sync / usage 帧带来它那边的额度账，中继不一致就按它校正（整份 + 每个兑换人），回 usage.diff；有请求在跑或在写盘时跳过；老分享方不带字段就什么都不做。
// 跑：node --test relay/share/ratelimit.test.mjs（node ≥ 22）
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, writeFileSync, mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, dirname } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

globalThis.WebSocketRequestResponsePair = class { constructor(a, b) { this.a = a; this.b = b } }
// worker.js 是 Cloudflare 的 ES module（package.json 没声明 type）：拷成 .mjs 再 import，node 版本无关
const here = dirname(fileURLToPath(import.meta.url))
const tmp = mkdtempSync(join(tmpdir(), 'share-worker-'))
writeFileSync(join(tmp, 'worker.mjs'), readFileSync(join(here, 'worker.js')))
writeFileSync(join(tmp, 'codes.generated.js'), readFileSync(join(here, 'codes.generated.js')))  // worker.js 的生成依赖，拷到临时目录才能 import
const { ShareCodes, ShareHost } = await import(pathToFileURL(join(tmp, 'worker.mjs')).href)

// ---- 假 Durable Object storage（get / put / delete / list / alarm），同一个 Map = 同一个 DO 的盘 ----
function fakeStorage(map = new Map()) {
  let alarm = null
  return {
    map,
    async get(k) { return map.has(k) ? structuredClone(map.get(k)) : undefined },
    async put(a, b) { if (typeof a === 'string') map.set(a, structuredClone(b)); else for (const [k, v] of Object.entries(a)) map.set(k, structuredClone(v)) },
    async delete(k) { for (const x of Array.isArray(k) ? k : [k]) map.delete(x) },
    async list({ prefix = '' } = {}) { return new Map([...map].filter(([k]) => k.startsWith(prefix)).sort(([a], [b]) => (a < b ? -1 : 1)).map(([k, v]) => [k, structuredClone(v)])) },
    async getAlarm() { return alarm },
    async setAlarm(t) { alarm = t },
  }
}

let clock = 1_800_000_000_000
Date.now = () => clock
const MIN = 60_000

let seq = 0
const nonce = () => (++seq).toString(16).padStart(32, '0')
// 一个兑换请求：ip / device 是来源；code_hash 不在索引里 = 口令不对
function redeem(codes, ip, device, code_hash = 'f'.repeat(64)) {
  return codes.fetch(new Request('https://do/redeem', { method: 'POST', body: JSON.stringify({ ip, device, nonce: nonce(), code_hash }) }))
}
const body = async (r) => (await r.json()).error

function mk(map = new Map(), owner = null) {
  const storage = fakeStorage(map)
  const env = { HOSTS: { idFromName: (n) => n, get: () => ({ fetch: async () => owner ? owner() : new Response('{}', { status: 200 }) }) } }
  return { storage, codes: new ShareCodes({ storage }, env) }
}
const dev = (n) => 'dev' + String(n).padStart(13, 'a')

test('同一来源 10 次失败后被限，错误码 / 提示 / Retry-After 不变', async () => {
  const { codes } = mk()
  for (let i = 0; i < 10; i++) { const r = await redeem(codes, '1.1.1.1', dev(i)); assert.equal(r.status, 403); assert.equal((await body(r)).code, 'wrong_code') }
  const r = await redeem(codes, '1.1.1.1', dev(99))
  const e = await body(r)
  assert.equal(r.status, 429)
  assert.equal(e.code, 'rate_limited'); assert.equal(e.type, 'familiar_share')
  assert.match(e.message, /^尝试太频繁，请 \d+ 分钟后再试$/)
  assert.ok(Number(r.headers.get('retry-after')) > 0 && Number(r.headers.get('retry-after')) <= 600)
})

test('没有全局熔断：很多来源各自失败 700 次，别的来源照常（以前全局每分钟 600 次失败会停掉所有人）', async () => {
  const { codes } = mk()
  for (let i = 0; i < 700; i++) { const r = await redeem(codes, `10.0.${i >> 8}.${i & 255}`, dev(i)); assert.equal(r.status, 403) }  // 700 个来源各 1 次，同一分钟
  const r = await redeem(codes, '9.9.9.9', dev(5000))
  assert.equal(r.status, 403)  // 照常回「口令不对」，不是 429
  assert.equal((await body(r)).code, 'wrong_code')
})

test('一个来源被限不影响别的来源（同设备换 IP 仍受设备限速，别人不受影响）', async () => {
  const { codes } = mk()
  for (let i = 0; i < 10; i++) await redeem(codes, '2.2.2.2', dev(1))
  assert.equal((await redeem(codes, '2.2.2.2', dev(2))).status, 429)   // 同 IP 换设备：仍被限
  assert.equal((await redeem(codes, '3.3.3.3', dev(1))).status, 429)   // 同设备换 IP：设备记录还在
  assert.equal((await redeem(codes, '3.3.3.3', dev(2))).status, 403)   // 都是新来源：照常
  assert.equal((await redeem(codes, '4.4.4.4', dev(3))).status, 403)
})

test('计数落盘：换一个实例（DO 被回收）不清零，限速还在', async () => {
  const map = new Map()
  let { codes } = mk(map)
  for (let i = 0; i < 6; i++) await redeem(codes, '5.5.5.5', dev(i))
  ;({ codes } = mk(map))                                     // 实例回收，同一份盘
  for (let i = 0; i < 4; i++) assert.equal((await redeem(codes, '5.5.5.5', dev(10 + i))).status, 403)  // 接着数：第 7~10 次
  ;({ codes } = mk(map))
  assert.equal((await redeem(codes, '5.5.5.5', dev(20))).status, 429)   // 再回收一次，被限的状态还在
  assert.ok([...map.keys()].some((k) => k.startsWith('f:ip:5.5.5.5')))
})

test('窗口外的失败不累计；被限到期后恢复；反复被限的来源加码（翻倍，最多 6 倍）；24 小时没再失败从头算', async () => {
  const { codes } = mk()
  const fails = async (ip, n, d0) => { for (let i = 0; i < n; i++) await redeem(codes, ip, dev(d0 + i)) }
  await fails('6.6.6.6', 9, 0); clock += 11 * MIN                       // 10 分钟窗口外
  await fails('6.6.6.6', 9, 100)
  assert.equal((await redeem(codes, '6.6.6.6', dev(300))).status, 403)  // 第 10 次失败：这次刚好触发（还是 403），之后被限
  let r = await redeem(codes, '6.6.6.6', dev(301)); assert.equal(r.status, 429)
  let w = Number(r.headers.get('retry-after')); assert.ok(w > 9 * 60 && w <= 10 * 60, `首次限速 ≈10 分钟，得 ${w}`)
  clock += w * 1000 + 1000
  assert.equal((await redeem(codes, '6.6.6.6', dev(302))).status, 403)  // 到期恢复（这次是第 1 次失败）
  await fails('6.6.6.6', 9, 400)                                          // 凑满第二轮 10 次
  r = await redeem(codes, '6.6.6.6', dev(500)); w = Number(r.headers.get('retry-after'))
  assert.equal(r.status, 429); assert.ok(w > 19 * 60 && w <= 20 * 60, `第二次限速翻倍 ≈20 分钟，得 ${w}`)
  clock += w * 1000 + 1000
  for (let round = 3; round <= 6; round++) {                              // 第 3 次 40 分钟，第 4 次起封顶 60 分钟
    await fails('6.6.6.6', 10, 1000 * round)
    r = await redeem(codes, '6.6.6.6', dev(9000 + round)); w = Number(r.headers.get('retry-after'))
    const want = Math.min(2 ** (round - 1), 6) * 10
    assert.ok(w > (want - 1) * 60 && w <= want * 60, `第 ${round} 次限速 ≈${want} 分钟，得 ${w / 60}`)
    clock += w * 1000 + 1000
  }
  clock += 25 * 3600_000                                                  // 24 小时没再失败：记忆清掉，回到 10 分钟
  await fails('6.6.6.6', 10, 20000)
  r = await redeem(codes, '6.6.6.6', dev(30000)); w = Number(r.headers.get('retry-after'))
  assert.ok(r.status === 429 && w <= 10 * 60, `24 小时后重新按 10 分钟算，得 ${w / 60}`)
})

test('被限期间的请求不再延长限速（攻击者不能靠狂发把自己限得更久）', async () => {
  const { codes } = mk()
  for (let i = 0; i < 10; i++) await redeem(codes, '7.7.7.7', dev(i))
  const first = Number((await redeem(codes, '7.7.7.7', dev(50))).headers.get('retry-after'))
  clock += 5 * MIN
  for (let i = 0; i < 50; i++) await redeem(codes, '7.7.7.7', dev(100 + i))
  const later = Number((await redeem(codes, '7.7.7.7', dev(200))).headers.get('retry-after'))
  assert.ok(later <= first - 5 * 60 + 2, `5 分钟后剩余 ≈${first - 300}，得 ${later}`)
})

test('口令对了不算失败；对的口令照常转给分享方；分享方回 wrong_code（指定的人名单外）才计失败', async () => {
  const map = new Map([['c:' + 'a'.repeat(64), { owner: 'o1', share_id: 's1' }]])
  let reply = new Response('{"ok":true}', { status: 200 })
  const { codes, storage } = mk(map, () => reply.clone())
  for (let i = 0; i < 30; i++) assert.equal((await redeem(codes, '8.8.8.8', dev(1), 'a'.repeat(64))).status, 200)
  assert.equal([...storage.map.keys()].filter((k) => k.startsWith('f:')).length, 0)
  reply = new Response(JSON.stringify({ error: { code: 'wrong_code' } }), { status: 403 })
  for (let i = 0; i < 10; i++) assert.equal((await redeem(codes, '8.8.8.8', dev(1), 'a'.repeat(64))).status, 403)
  assert.equal((await redeem(codes, '8.8.8.8', dev(1), 'a'.repeat(64))).status, 429)
})

test('口令格式不对（bad_code）不记失败：连试 15 次也不会变 rate_limited，错误码不变', async () => {
  // 行为变更（WP1）：bad_code 是客户端 / 通道版本对不上，不是试口令。以前它会计一次失败，10 分钟内 10 次就 rate_limited
  // ——线上旧 worker 不认 FAMILIAR- 前缀时，用户每点一次「兑换」都是一次 bad_code，越点越被限，永远修不好（台账 #1）。
  const { codes, storage } = mk()
  for (let i = 0; i < 15; i++) {
    const r = await codes.fetch(new Request('https://do/redeem', { method: 'POST', body: JSON.stringify({ ip: '1.2.3.4', device: dev(1), nonce: nonce(), code_hash: null }) }))
    assert.equal(r.status, 400); assert.equal((await body(r)).code, 'bad_code')
  }
  assert.equal([...storage.map.keys()].filter((k) => k.startsWith('f:')).length, 0, 'bad_code 一条失败记录都不该留')
  // wrong_code 的计数照旧：同一来源接着试真口令，10 次之后照样被限
  for (let i = 0; i < 10; i++) assert.equal((await redeem(codes, '1.2.3.4', dev(1))).status, 403)
  assert.equal((await redeem(codes, '1.2.3.4', dev(1))).status, 429)
})

test('闹钟清扫：过期的来源记录被删，还在限速 / 还在加码记忆期的留着；还有剩就再约一次', async () => {
  const { codes, storage } = mk()
  for (let i = 0; i < 3; i++) await redeem(codes, '11.0.0.1', dev(i))      // 只失败 3 次（窗口过后可清）
  for (let i = 0; i < 10; i++) await redeem(codes, '11.0.0.2', dev(50 + i)) // 被限（加码记忆 24 小时）
  assert.ok(await storage.getAlarm())
  clock += 11 * MIN
  await codes.alarm()
  const keys = [...storage.map.keys()].filter((k) => k.startsWith('f:'))
  assert.ok(!keys.includes('f:ip:11.0.0.1'), '3 次失败的来源过了窗口应被清掉')
  assert.ok(keys.includes('f:ip:11.0.0.2'), '被限过的来源在 24 小时内保留加码记忆')
  assert.ok(await storage.getAlarm() > clock, '还有记录，再约一次清扫')
  clock += 25 * 3600_000
  await codes.alarm()
  assert.equal([...storage.map.keys()].filter((k) => k.startsWith('f:')).length, 0)
})

test('记录数有上限：满了新来源不再记（宁可少记），已记的来源照常被限', async () => {
  const map = new Map()
  for (let i = 0; i < 50_000; i++) map.set('f:ip:fill' + i, { l: [clock], s: 0, u: 0, a: clock })
  const { codes } = mk(map)
  for (let i = 0; i < 20; i++) assert.equal((await redeem(codes, '12.0.0.1', dev(i))).status, 403)   // 新来源：不记，也就不会被限
  map.set('f:ip:12.0.0.9', { l: Array(9).fill(clock), s: 0, u: 0, a: clock })
  await redeem(codes, '12.0.0.9', dev(9999))
  assert.equal((await redeem(codes, '12.0.0.9', dev(9998))).status, 429)                              // 已记的来源照常
})

// ---------- 用量对账（R-02） ----------
const t0 = () => new Date(clock + 8 * 3600_000).toISOString().slice(0, 10)
function host(map = new Map()) {
  const storage = fakeStorage(map)
  const state = { storage, setWebSocketAutoResponse() {}, getWebSockets: () => [], acceptWebSocket() {} }
  const h = new ShareHost(state, { HOSTS: {}, CODES: {} })
  h.sent = []
  h.send = (o) => { h.sent.push(o); return true }
  return { h, storage }
}
async function seed(storage, { usage = { day: t0(), today: 10, total: 100 }, devs = { d1: { member: 'm1', usage: { day: t0(), today: 4, total: 40 } }, d2: { member: 'm2', usage: { day: t0(), today: 6, total: 60 } } } } = {}) {
  await storage.put('s:sh1', { share_id: 'sh1', code_hash: 'a'.repeat(64), limits: {}, mode: 'quota', scope: 'public', allow: [], usage })
  for (const [d, r] of Object.entries(devs)) await storage.put(`r:sh1:${d}`, { device_id: d, member_id: r.member, token: 'x', usage: r.usage })
}
const snap = (o) => ({ share_id: 'sh1', day: t0(), ...o })

test('用量一致：什么都不做、不回 usage.diff', async () => {
  const { h, storage } = host(); await seed(storage)
  await h.rebase([snap({ today: 10, total: 100, members: { m1: { today: 4, total: 40 }, m2: { today: 6, total: 60 } } })], 'ws')
  assert.deepEqual(h.sent, [])
  assert.equal((await storage.get('s:sh1')).recon, undefined)
})

test('用量不一致：按分享方校正整份分享和每个兑换人，回 usage.diff（relay / host 各一份）', async () => {
  const { h, storage } = host(); await seed(storage)
  await h.rebase([snap({ today: 7, total: 130, members: { m1: { today: 7, total: 70 }, m2: { today: 0, total: 60 } } })], 'ws')
  assert.deepEqual(h.sent, [{ t: 'usage.diff', share_id: 'sh1', relay: { today: 10, total: 100 }, host: { today: 7, total: 130 } }])
  const s = await storage.get('s:sh1')
  assert.deepEqual([s.usage.today, s.usage.total, s.recon.relay, s.recon.host], [7, 130, { today: 10, total: 100 }, { today: 7, total: 130 }])
  assert.deepEqual((await storage.get('r:sh1:d1')).usage, { day: t0(), today: 7, total: 70 })
  assert.deepEqual((await storage.get('r:sh1:d2')).usage, { day: t0(), today: 0, total: 60 })
  assert.deepEqual(h._usage(s), { today: 7, total: 130 })    // 内存里的缓存同步更新，下一个请求的限额检查立刻按新数判
})

test('分享方的 day 不是今天（快照跨午夜）：今天按 0 算；累计照用', async () => {
  const { h, storage } = host(); await seed(storage)
  await h.rebase([{ share_id: 'sh1', day: '2020-01-01', today: 99, total: 100, members: {} }], 'ws')
  const s = await storage.get('s:sh1')
  assert.deepEqual([s.usage.today, s.usage.total], [0, 100])
})

test('这份分享有请求在跑、或有记账正在写盘：跳过，等下一次', async () => {
  const { h, storage } = host(); await seed(storage)
  h.jobs.set('j1', { share_id: 'sh1' })
  await h.rebase([snap({ today: 1, total: 1, members: {} })], 'ws')
  h.jobs.clear(); h._accounting = 1
  await h.rebase([snap({ today: 1, total: 1, members: {} })], 'ws')
  assert.deepEqual(h.sent, [])
  assert.equal((await storage.get('s:sh1')).usage.total, 100)
  h._accounting = 0
  h.jobs.set('j2', { share_id: 'other' })   // 别的分享的请求不拦
  await h.rebase([snap({ today: 1, total: 1, members: {} })], 'ws')
  assert.equal((await storage.get('s:sh1')).usage.total, 1)
})

test('坏数据 / 老分享方：不带 usage 字段、字段不是数字、分享不存在、成员对不上都不崩不改', async () => {
  const { h, storage } = host(); await seed(storage)
  for (const bad of [undefined, null, 'x', [null, 1, 'a', {}], [{ share_id: 5 }], [snap({ today: 'a', total: 1 })], [snap({ today: -1, total: 1 })], [snap({ today: NaN, total: 1 })], [{ share_id: 'nope', day: t0(), today: 1, total: 1 }]]) await h.rebase(bad, 'ws')
  assert.deepEqual(h.sent, [])
  assert.equal((await storage.get('s:sh1')).usage.total, 100)
  await h.rebase([snap({ today: 10, total: 100, members: { zzz: { today: 5, total: 5 }, m1: 'bad', m2: { today: 'x', total: 1 } } })], 'ws')   // 对不上的成员和坏成员忽略
  assert.deepEqual(h.sent, [])
  assert.deepEqual((await storage.get('r:sh1:d1')).usage, { day: t0(), today: 4, total: 40 })
})
