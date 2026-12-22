// 干什么：网页里的朋友口令预检（src/lib/shareWebCheck.ts）：
//   ① 签名和 Windows 壳 / Core 同一套（familiar-share-v1 签名串、设备编号 = base32(sha256(pub)[:10])、nonce 32 位 hex），用 node:crypto 独立验一遍；
//   ② 通道明说的原因（口令不对 / 撤销 / 过期 / 满员 / 用完 / 太频繁 / 本机时间不准）各给一类，owner_offline 不算口令有问题；
//   ③ 不确定一律返回 null（页面照旧走下载页）：浏览器不支持 Ed25519、没有 crypto.subtle、连不上 / 被跨域规则拦下 / 超时、通道回 5xx / 404 / 认不出的错；
//   ④ 设备密钥只在内存里（不可导出、不碰 localStorage），同一页复用同一把；请求不带 cookie。
// 怎么跑（web/ 下）：npx rolldown test/shareWebCheck.test.ts --file /tmp/shareWebCheck.test.mjs --platform node --module-types .css=empty && node --test /tmp/shareWebCheck.test.mjs
// 需要：web/node_modules、node ≥ 22（WebCrypto 认 Ed25519）；不连网。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createHash, createPublicKey, verify } from 'node:crypto'
import { webcrypto } from 'node:crypto'
import { base32 } from '../src/lib/bytes'
import { canWebCheck, clockSkewSeconds, webShareCheck } from '../src/lib/shareWebCheck'
import { DEFAULT_SHARE_RELAY_URL, shareRelayUrl } from '../src/lib/endpoints'

const RELAY = 'https://share.example.test'
const CODE = 'FAMILIAR-QAQA-QAQA-QAQA-QAQA'
const NOW = 1_800_000_000_000
const subtle = (): SubtleCrypto => webcrypto.subtle as unknown as SubtleCrypto
const json = (status: number, obj: unknown, headers: Record<string, string> = {}) => new Response(JSON.stringify(obj), { status, headers })
const err = (status: number, code: string, headers: Record<string, string> = {}) => json(status, { error: { code, message: code } }, headers)
type Call = { url: string; init: RequestInit }
const spy = (...rs: Array<Response | Error>) => {
  const calls: Call[] = []
  const f = (async (url: string, init: RequestInit) => {
    calls.push({ url, init })
    const r = rs[Math.min(calls.length - 1, rs.length - 1)]
    if (r instanceof Error) throw r
    return r.clone()
  }) as unknown as typeof fetch
  return { f, calls }
}
const run = (f: typeof fetch, extra: Record<string, unknown> = {}) => webShareCheck(CODE, { fetch: f, subtle: subtle(), relay: RELAY, now: () => NOW, ...extra } as any)
const OK_PEEK = { share_id: 's1', label: '朋友', mode: 'direct', limits: {}, usage: {}, owner_online: true, joined: false }

test('签名和壳 / Core 同一套：签名串、设备编号、公钥、nonce 都对，用 node:crypto 独立验过', async () => {
  const { f, calls } = spy(json(200, OK_PEEK))
  assert.deepEqual(await run(f), { ok: true })
  assert.equal(calls.length, 1)
  const { url, init } = calls[0]
  assert.equal(url, RELAY + '/share/peek')
  assert.equal(init.method, 'POST')
  assert.equal(init.credentials, 'omit', '不带 cookie')
  const h = init.headers as Record<string, string>
  assert.equal(h['Content-Type'], 'application/json')
  const body = init.body as Uint8Array
  assert.deepEqual(JSON.parse(new TextDecoder().decode(body)), { code: CODE })
  const pub = Buffer.from(h['X-Familiar-Pub'], 'base64url')
  assert.equal(pub.length, 32)
  assert.equal(h['X-Familiar-Device'], base32(createHash('sha256').update(pub).digest().subarray(0, 10)))
  assert.match(h['X-Familiar-Device'], /^[a-z2-7]{16}$/)
  assert.equal(h['X-Familiar-Ts'], String(NOW / 1000))
  assert.match(h['X-Familiar-Nonce'], /^[0-9a-f]{32}$/)
  const msg = `familiar-share-v1\nPOST\n/share/peek\n${h['X-Familiar-Ts']}\n${h['X-Familiar-Nonce']}\n${createHash('sha256').update(body).digest('hex')}`
  const key = createPublicKey({ key: Buffer.concat([Buffer.from('302a300506032b6570032100', 'hex'), pub]), format: 'der', type: 'spki' })
  assert.ok(verify(null, Buffer.from(msg), key, Buffer.from(h['X-Familiar-Sig'], 'base64url')), '签名验得过')
})

test('base32 和通道 / 壳同一写法（RFC 4648 小写不补 =）', () => {
  assert.equal(base32(new Uint8Array([0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff])), '7'.repeat(16))
  assert.equal(base32(new TextEncoder().encode('foobar')), 'mzxw6ytboi')
})

test('每次请求新 nonce；同一页复用同一把设备密钥；中继地址带路径时签名串里的路径也带上', async () => {
  const a = spy(json(200, OK_PEEK), json(200, OK_PEEK))
  const s = subtle()
  await webShareCheck(CODE, { fetch: a.f, subtle: s, relay: RELAY, now: () => NOW } as any)
  await webShareCheck(CODE, { fetch: a.f, subtle: s, relay: RELAY, now: () => NOW } as any)
  const [h1, h2] = a.calls.map((c) => c.init.headers as Record<string, string>)
  assert.equal(h1['X-Familiar-Pub'], h2['X-Familiar-Pub'])
  assert.notEqual(h1['X-Familiar-Nonce'], h2['X-Familiar-Nonce'])
  const b = spy(json(200, OK_PEEK))
  await webShareCheck(CODE, { fetch: b.f, subtle: subtle(), relay: RELAY + '/api/', now: () => NOW } as any)
  const h = b.calls[0].init.headers as Record<string, string>
  const pub = Buffer.from(h['X-Familiar-Pub'], 'base64url')
  const body = b.calls[0].init.body as Uint8Array
  const msg = `familiar-share-v1\nPOST\n/api/share/peek\n${h['X-Familiar-Ts']}\n${h['X-Familiar-Nonce']}\n${createHash('sha256').update(body).digest('hex')}`
  const key = createPublicKey({ key: Buffer.concat([Buffer.from('302a300506032b6570032100', 'hex'), pub]), format: 'der', type: 'spki' })
  assert.ok(verify(null, Buffer.from(msg), key, Buffer.from(h['X-Familiar-Sig'], 'base64url')))
  assert.equal(b.calls[0].url, RELAY + '/api/share/peek')
})

test('设备密钥不可导出（私钥拿不出来），不写任何存储', async () => {
  const s = subtle()
  let stored = 0
  const ls = { setItem: () => { stored++ }, getItem: () => null }
  ;(globalThis as any).localStorage = ls
  const { f } = spy(json(200, OK_PEEK))
  await webShareCheck(CODE, { fetch: f, subtle: s, relay: RELAY, now: () => NOW } as any)
  assert.equal(stored, 0)
  const gen = (s as any).generateKey.bind(s)
  let ext: boolean | null = null
  const probe = { ...s, generateKey: (a: any, e: boolean, u: any) => { ext = e; return gen(a, e, u) }, exportKey: s.exportKey.bind(s), digest: s.digest.bind(s), sign: s.sign.bind(s) } as unknown as SubtleCrypto
  await webShareCheck(CODE, { fetch: f, subtle: probe, relay: RELAY, now: () => NOW } as any)
  assert.equal(ext, false)
})

test('通道明说的原因：各归一类', async () => {
  const cases: Array<[Response, string]> = [
    [err(403, 'wrong_code'), 'invalid'], [err(400, 'bad_code'), 'format'], [err(403, 'revoked'), 'revoked'], [err(403, 'expired'), 'expired'],
    [err(403, 'kicked'), 'kicked'], [err(403, 'redeemers_full'), 'full'], [err(403, 'total_limit'), 'used_up'], [err(403, 'daily_limit'), 'used_up'],
    [err(429, 'rate_limited'), 'later'], [json(429, {}), 'later'],
  ]
  for (const [r, kind] of cases) {
    const { f, calls } = spy(r)
    assert.deepEqual(await run(f), { ok: false, kind }, kind)
    assert.equal(calls.length, 1, `${kind} 不重试`)
  }
})

test('额度已用完的分享（peek 成功但用量 ≥ 总额度）算「额度用完」；对方没开 Familiar 不算口令有问题', async () => {
  assert.deepEqual(await run(spy(json(200, { ...OK_PEEK, limits: { total_tokens: 100 }, usage: { total: 100 } })).f), { ok: false, kind: 'used_up' })
  assert.deepEqual(await run(spy(json(200, { ...OK_PEEK, limits: { total_tokens: 100 }, usage: { total: 40 } })).f), { ok: true })
  assert.deepEqual(await run(spy(err(503, 'owner_offline')).f), { ok: true })
})

test('签名被拒：通道 Date 头和本机差得多才说时间不准；差不多就换 nonce 重试一次，还不行当不知道', async () => {
  const far = new Date(NOW + 20 * 60_000).toUTCString()
  const a = spy(err(401, 'bad_signature', { Date: far }))
  assert.deepEqual(await run(a.f), { ok: false, kind: 'clock' })
  assert.equal(a.calls.length, 1)
  const near = new Date(NOW + 2_000).toUTCString()
  const b = spy(err(401, 'bad_signature', { Date: near }))
  assert.equal(await run(b.f), null)
  assert.equal(b.calls.length, 2)
  assert.notEqual((b.calls[0].init.headers as any)['X-Familiar-Nonce'], (b.calls[1].init.headers as any)['X-Familiar-Nonce'])
  const c = spy(err(401, 'bad_signature'))
  assert.equal(await run(c.f), null, '没有 Date 头证明不了是时钟')
  assert.equal(clockSkewSeconds('Mon, 16 Nov 2026 00:00:10 GMT', Date.parse('Mon, 16 Nov 2026 00:00:00 GMT')), 10)
  assert.equal(clockSkewSeconds(null, NOW), null)
})

test('不确定一律 null：连不上 / 跨域被拦 / 超时 / 5xx / 旧通道没有预检接口 / 认不出的错', async () => {
  assert.equal(await run(spy(new TypeError('Failed to fetch')).f), null)
  assert.equal(await run(spy(err(404, 'not_found')).f), null)
  assert.equal(await run(spy(new Response('nope', { status: 405 })).f), null)
  assert.equal(await run(spy(json(500, {})).f), null)
  assert.equal(await run(spy(err(403, 'something_new')).f), null)
  assert.equal(await run(spy(json(200, { hello: 1 })).f), null, '成功但不是分享信息：不当作通过')
  const slow = (async (_u: string, init: RequestInit) => new Promise((_, rej) => init.signal!.addEventListener('abort', () => rej(new DOMException('aborted', 'AbortError'))))) as unknown as typeof fetch
  const t0 = Date.now()
  assert.equal(await run(slow, { timeoutMs: 30 }), null)
  assert.ok(Date.now() - t0 < 1000, '超时不重试，很快放行')
})

test('5xx 重试一次：第二次成功就用第二次', async () => {
  const { f, calls } = spy(json(502, {}), json(200, OK_PEEK))
  assert.deepEqual(await run(f), { ok: true })
  assert.equal(calls.length, 2)
})

test('不支持 Ed25519 / 没有 crypto.subtle / 没有通道地址：不发请求，返回 null，不抛错', async () => {
  const noEd = { generateKey: async () => { throw new DOMException('Unrecognized name', 'NotSupportedError') } } as unknown as SubtleCrypto
  const a = spy(json(200, OK_PEEK))
  assert.equal(await webShareCheck(CODE, { fetch: a.f, subtle: noEd, relay: RELAY } as any), null)
  assert.equal(await webShareCheck(CODE, { fetch: a.f, subtle: null, relay: RELAY } as any), null)
  assert.equal(await webShareCheck(CODE, { fetch: a.f, subtle: subtle(), relay: '' } as any), null)
  assert.equal(await webShareCheck('', { fetch: a.f, subtle: subtle(), relay: RELAY } as any), null)
  assert.equal(a.calls.length, 0)
  assert.equal(await canWebCheck(noEd), false)
  assert.equal(await canWebCheck(null), false)
  assert.equal(await canWebCheck(subtle()), true)
})

test('通道地址：没注入 = 官方默认；测试里不经过 vite 就是默认值', () => {
  assert.equal(shareRelayUrl(), DEFAULT_SHARE_RELAY_URL)
})
