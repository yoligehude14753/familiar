// 干什么：探路用的 probeHealth（src/lib/net.ts）对**中继**入口的判定（终审 P2）：
//   中继侧给 /h/<id>/v1/health 加了 CORS 头，web 这边先按普通 cors 读真实的 r.ok / body——
//   以前一律 no-cors，拿到的是 opaque 响应，分不出「中继在、Core 不在（502）」和「都在」，死条目会被探成通。
//   CORS 读不到（旧中继没这些头 / 被扩展拦）才回落 no-cors 的 opaque 判定，旧 Core / 旧中继照样能加入。
// 怎么跑（web/ 下）：bash test/run_all.sh net
// 需要：web/node_modules；假 fetch，不连任何东西。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { isRelayUrl, probeHealth } from '../src/lib/net'

const RELAY = 'https://relay.example/h/aaaaaaaaaaaaaaaa'
const LAN = 'http://192.168.1.2:18810'
const g = globalThis as any

/** 假 fetch：记下每次请求的 url + init，按 handler 回话。
 *  handler 里同步 throw 一律折成 rejected promise——真实 fetch 遇到 CORS 失败 / 断网就是 reject，不是同步抛；
 *  写成同步抛就测不出「cors 失败后回落 no-cors」这条分支（异常会直接穿出 probeHealth，被兜成 false）。 */
function fakeFetch(handler: (url: string, init: any) => any) {
  const calls: { url: string; init: any }[] = []
  const real = g.fetch
  g.fetch = (url: string, init: any) => { calls.push({ url: String(url), init }); return Promise.resolve().then(() => handler(String(url), init)) }
  return { calls, restore: () => { g.fetch = real } }
}
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
/** no-cors 的 opaque 响应：ok 恒为 false，读不出状态码和 body（浏览器就是这么给的） */
const opaque = () => ({ ok: false, type: 'opaque', json: async () => ({}) })

test('中继健康检查的形状认得出来（<relay>/h/<host_id>），普通 /h/… 不算', () => {
  assert.equal(isRelayUrl(RELAY), true)
  assert.equal(isRelayUrl(RELAY + '/'), true)
  assert.equal(isRelayUrl('https://relay.example/h/aaaaaaaaaaaaaaaa/v1/health'), true)
  assert.equal(isRelayUrl('https://relay.example/h/help'), false, '太短的 host 段不当路径')
  assert.equal(isRelayUrl(LAN), false)
  assert.equal(isRelayUrl('https://familiar.example.com'), false)
})

test('中继：先按普通 cors 读真实结果——502（中继在、Core 不在）判不通，不再回落 opaque 把死条目探通', async () => {
  const f = fakeFetch(() => json({ error: 'bad_gateway' }, 502))
  try {
    assert.equal(await probeHealth(RELAY), false)
    assert.equal(f.calls.length, 1, '读到了就按它判，不再多打一次 no-cors')
    assert.equal(f.calls[0].url, RELAY + '/v1/health')
    assert.notEqual(f.calls[0].init?.mode, 'no-cors', '第一次是按普通 cors 打的')
  } finally { f.restore() }
})

test('中继：cors 读得通、body 说在服务 → 通；draining → 不通；role 不认识 → 不通', async () => {
  for (const [body, want] of [[{ serving: true, role: 'primary' }, true], [{ draining: true, role: 'primary' }, false], [{ role: 'mirror' }, false], [{}, true]] as const) {
    const f = fakeFetch(() => json(body))
    try { assert.equal(await probeHealth(RELAY), want, JSON.stringify(body)) } finally { f.restore() }
  }
})

test('中继：cors 被拒（旧中继没给头 / 扩展拦）→ 回落 no-cors 的 opaque 判定，旧 Core 兼容不变', async () => {
  let n = 0
  const f = fakeFetch((_u, init) => {
    n += 1
    if (n === 1) throw new TypeError('Failed to fetch') // 浏览器遇到 CORS 失败就是这样 reject
    assert.equal(init?.mode, 'no-cors', '回落那一次是 no-cors')
    return opaque()
  })
  try {
    assert.equal(await probeHealth(RELAY), true, 'opaque 拿得到回应就算通（老行为）')
    assert.equal(f.calls.length, 2, 'cors 失败后才补一次 no-cors')
  } finally { f.restore() }
})

test('中继：网络直接不通（两次都 reject）→ 不通，不抛', async () => {
  const f = fakeFetch(() => { throw new TypeError('Failed to fetch') })
  try { assert.equal(await probeHealth(RELAY), false) } finally { f.restore() }
})

test('非中继的跨源入口照旧只打一次 no-cors（局域网 IP 没有 CORS 头，别白等一次 cors 失败）', async () => {
  const f = fakeFetch(() => opaque())
  try {
    assert.equal(await probeHealth(LAN), true)
    assert.equal(f.calls.length, 1)
    assert.equal(f.calls[0].init?.mode, 'no-cors')
  } finally { f.restore() }
})

test('同源（页面由这个 Core 托管）不带 mode，读 body 判；非 2xx 不通', async () => {
  const f = fakeFetch(() => json({ serving: true, role: 'primary' }))
  try {
    assert.equal(await probeHealth('http://localhost'), true, 'location.origin 就是 http://localhost（env-stub）')
    assert.equal(f.calls[0].init?.mode, undefined, '同源不加 mode')
    assert.equal(f.calls[0].url, 'http://localhost/v1/health')
  } finally { f.restore() }
  const f2 = fakeFetch(() => json({}, 503))
  try { assert.equal(await probeHealth('http://localhost'), false) } finally { f2.restore() }
})
