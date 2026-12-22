// 干什么：中继 /h/<host_id> 兜底页的行为——深链拼装（base64 padding / 尾巴带别的片段）、拼完擦 hash、
//         SITE_URL 只认 http(s)、JOIN_SCHEME 跟着部署变、地址里没有加入码时不装按钮；
//         /h/<host_id>/v1/health 的 CORS（跨源能读到 503，不再是 opaque）与 /v1/noise 不加 CORS；
//         以及 rc6 加固（relay-hardening.md）：/join 按 IP 分桶 + Retry-After、/register 的 Ed25519 真验签（含过渡开关）、
//         relay_token v2 前缀 + 域分隔 + RELAY_SECRET_NEXT 轮换与旧格式兼容、配对端点 CORS 白名单、
//         /host 防顶号（单房槽位）、/wait 一次性码消费后拒绝二次读。
// 怎么跑（仓库根）：node --test relay/worker.test.mjs。不联网、不起 wrangler（wrangler 那一套在 relay/e2e_pairing.sh）。
// 断的是页面里那段内联脚本自己跑出来的结果：用 vm + stub document 真执行，不在测试里重写一遍拼接逻辑。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import vm from 'node:vm'
import worker, { Room } from './worker.js'

const HOST = 'abcdefghijklmnop'  // 16 位 base32 的 host_id
const URL = `https://relay.example/h/${HOST}`

async function landing(env = {}) {
  const r = await worker.fetch(new Request(URL, { headers: { Accept: 'text/html' } }), env)
  assert.equal(r.status, 200)
  assert.equal(r.headers.get('Content-Type'), 'text/html; charset=utf-8')
  assert.equal(r.headers.get('Cache-Control'), 'no-store')
  return r.text()
}

/** 跑页面内联脚本：stub document / location / history，返回它写进去的元素和 replaceState 的参数 */
function runPage(html, hash) {
  const code = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((m) => m[1]).find((s) => s.includes('location.hash'))
  assert.ok(code, '页面里没有读 location.hash 的内联脚本')
  const els = {}
  const el = (id) => ({ id, hidden: false, value: '', disabled: false, className: '', addEventListener() {}, select() {}, setSelectionRange() {} })
  const document = { getElementById: (id) => (els[id] = els[id] || el(id)), execCommand: () => true }
  const location = { hash, pathname: `/h/${HOST}`, search: '' }
  const replaced = []
  const history = { replaceState: (...args) => { replaced.push(args); location.hash = '' } }
  vm.runInNewContext(code, { document, location, history, navigator: { userAgent: '' }, setTimeout, JSON, console })
  return { open: els.open, link: els.link, hint: els.hint, copy: els.copy, replaced }
}

test('内联脚本：hash 带 base64 padding 或尾巴上的别的片段，都拼出同一条深链，并把 hash 擦掉', async () => {
  const html = await landing()
  const cases = [
    ['#join=AbC_-123', 'AbC_-123'],        // 正常的历史链接
    ['#join=AbC_-123==', 'AbC_-123'],      // base64 padding
    ['#join=AbC_-123&from=x', 'AbC_-123'], // 后面还跟着别的片段
  ]
  for (const [hash, code] of cases) {
    const page = runPage(html, hash)
    assert.deepEqual({ href: page.open.href, value: page.link.value }, { href: `familiar://join#${code}`, value: `familiar://join#${code}` }, hash)
    assert.equal(page.hint.hidden, true, `${hash}：#hint 该隐藏`)
    assert.equal(page.copy.disabled, false, `${hash}：复制按钮该可用`)
    assert.equal(page.replaced.length, 1, `${hash}：该擦一次 hash`)
    assert.equal(page.replaced[0][2], `/h/${HOST}`, `${hash}：地址栏只剩路径`)  // 先存 deep 再擦，擦完还能复制 / 打开
  }
})

test('内联脚本：地址里没有加入码时不装按钮、不擦 hash（这一页就是给人看怎么扫码的）', async () => {
  const html = await landing()
  for (const hash of ['', '#', '#join=', '#other=AbC_-123', '#join=' + '=']) {
    const page = runPage(html, hash)
    assert.equal(page.open, undefined, hash)    // 没碰过 #open：href 还是原来的占位
    assert.equal(page.link, undefined, hash)    // #link 没被填值 / 没被显示
    assert.equal(page.hint, undefined, hash)    // #hint 没被隐藏：留着「这一页没带加入码」的说明
    assert.equal(page.replaced.length, 0, hash) // 没拼出深链就不擦 hash（手改地址后刷新还能再试）
  }
})

test('SITE_URL 只认 http(s)：配错当没配，不出下载按钮，也不把 href 交给别的协议', async () => {
  for (const bad of ['javascript:alert(1)', 'JavaScript:alert(1)', 'data:text/html,<script>', 'site.example.test', '//evil.example', 'ftp://site.example']) {
    const html = await landing({ SITE_URL: bad })
    assert.equal(html.includes('下载 Familiar / Download Familiar'), false, bad)
    assert.equal(html.includes('href="' + bad), false, bad) // 连原样拼进 href 都不行
    assert.equal(html.includes('下载地址在电脑上 Familiar'), true, bad)
  }
  const html = await landing({ SITE_URL: 'https://site.example.test/' }) // 尾部斜杠吃掉，别拼出 //download
  assert.equal(html.includes('href="https://site.example.test/download"'), true)
})

test('JOIN_SCHEME 跟着部署变：data-scheme 和拼出来的深链同一个协议', async () => {
  const def = await landing()
  assert.equal(def.includes('data-scheme="familiar"'), true)
  assert.equal(runPage(def, '#join=AbC_-123').open.href, 'familiar://join#AbC_-123')
  const gov = await landing({ JOIN_SCHEME: 'familiar-gov' })
  assert.equal(gov.includes('data-scheme="familiar-gov"'), true)
  assert.equal(runPage(gov, '#join=AbC_-123').open.href, 'familiar-gov://join#AbC_-123')
})

/** DO 桩：/v1/health 按 online 回 200 或 503 host_offline（跟线上「这台 host 没有 Core 连着」一样），别的路径回 426。
 *  记录收到的请求，用来断言 OPTIONS 预检没有打到 DO。 */
function stubRoom({ online = false } = {}) {
  const seen = []
  const ROOM = {
    idFromName: (name) => name,
    get: () => ({
      fetch: async (r) => {
        const path = new globalThis.URL(r.url).pathname   // 文件里 URL 常量占了这个名字，这里要点全局的
        seen.push(`${r.method} ${path}`)
        if (path.endsWith('/v1/health')) {
          return online
            ? Response.json({ ok: true, relay: true })
            : Response.json({ ok: false, error: { code: 'host_offline' } }, { status: 503 })
        }
        return new Response('expected websocket', { status: 426 })
      },
    }),
  }
  return { ROOM, seen }
}

test('/v1/health 带 CORS 头：Web 跨源能读到 503 和状态码，/v1/noise 不加（2026 relay P2）', async () => {
  const { ROOM, seen } = stubRoom({ online: false })
  const r = await worker.fetch(new Request(`${URL}/v1/health`, { headers: { Origin: 'https://web.example.test' } }), { ROOM })
  // 1. 关键点：状态码和 body 跨源可读 —— 没有 ACAO 时浏览器只能 no-cors 拿 opaque，503 会被当成「可用」
  assert.equal(r.headers.get('Access-Control-Allow-Origin'), '*')
  assert.equal(r.status, 503)
  assert.equal(r.headers.get('Content-Type'), 'application/json')   // withCORS 重包时 DO 原头没丢
  assert.deepEqual(await r.json(), { ok: false, error: { code: 'host_offline' } })

  // 2. 有 Core 连着时的 200 也带同一组头
  const up = await worker.fetch(new Request(`${URL}/v1/health`), stubRoom({ online: true }))
  assert.deepEqual({ status: up.status, acao: up.headers.get('Access-Control-Allow-Origin'), body: await up.json() },
    { status: 200, acao: '*', body: { ok: true, relay: true } })

  // 3. OPTIONS 预检（简单 GET 本来不触发，留着无害）：直接回 CORS，不打到 DO
  const before = seen.length
  const pre = await worker.fetch(new Request(`${URL}/v1/health`, {
    method: 'OPTIONS',
    headers: { Origin: 'https://web.example.test', 'Access-Control-Request-Method': 'GET' },
  }), { ROOM })
  assert.equal(pre.status, 200)
  assert.equal(pre.headers.get('Access-Control-Allow-Origin'), '*')
  assert.match(pre.headers.get('Access-Control-Allow-Methods'), /GET/)
  assert.equal(seen.length, before, 'OPTIONS 不该打到 DO')

  // 4. /v1/noise 一个 CORS 头都不加（WS 升级 101 不能重包），行为跟以前一样透传 DO
  const noise = await worker.fetch(new Request(`${URL}/v1/noise`), stubRoom())
  assert.equal(noise.status, 426)
  assert.equal(noise.headers.get('Access-Control-Allow-Origin'), null)
})

test('e2e 6c 等价：这台 host 没 Core 连着时 /v1/health 仍是 503 + host_offline，只是多了 CORS 头', async () => {
  const { ROOM } = stubRoom({ online: false })
  const r = await worker.fetch(new Request(`${URL}/v1/health`), { ROOM })
  const body = await r.text()   // e2e_pairing.sh 6c 断言的就是 503 和正文里的 host_offline
  assert.equal(r.status, 503, '6c 状态码')
  assert.match(body, /host_offline/, '6c 正文')
  assert.equal(r.headers.get('Access-Control-Allow-Origin'), '*')
})

test('只有普通 GET 回兜底页：WS 升级、/v1/* 行为不变', async () => {
  // /v1/* 照旧交给那台 Core 的 DO（这里用桩，不连 wrangler）
  let routed = ''
  const ROOM = { idFromName: (name) => name, get: () => ({ fetch: async () => { routed = 'do'; return new Response('expected websocket', { status: 426 }) } }) }
  const ws = await worker.fetch(new Request(URL, { headers: { Upgrade: 'websocket' } }), { ROOM })
  assert.equal(ws.status, 404)   // 升级 WS 的 /h/<host_id> 还是落到最后的 404，不进兜底页
  const noise = await worker.fetch(new Request(`${URL}/v1/noise`), { ROOM })
  assert.equal(noise.status, 426)
  assert.equal(routed, 'do')     // /v1/noise 还是回源到 DO，没有被兜底页截走
})

// ═══════════════════════════════════════════════════════════════════════════════════════
// rc6 加固（relay-hardening.md §1–§4）：以下都是对着真 Room / 真 Worker 跑，不重写被测逻辑
// ═══════════════════════════════════════════════════════════════════════════════════════

const HID = 'abcdefghijklmnop'
const b64u = (bytes) => Buffer.from(bytes).toString('base64url')
const hexOf = (bytes) => [...new Uint8Array(bytes)].map((x) => x.toString(16).padStart(2, '0')).join('')

/** 中继侧那套 host_id 派生（base32(sha256(pubkey)[:10])）：测试里自己算一遍，独立对照 worker 的实现 */
const BASE32 = 'abcdefghijklmnopqrstuvwxyz234567'
async function deriveHostId(pubkeyB64u) {
  const raw = Uint8Array.from(Buffer.from(pubkeyB64u.replace(/-/g, '+').replace(/_/g, '/'), 'base64'))
  const h = new Uint8Array(await crypto.subtle.digest('SHA-256', raw)).subarray(0, 10)
  let bits = 0, val = 0, out = ''
  for (const b of h) {
    val = (val << 8) | b; bits += 8
    while (bits >= 5) { out += BASE32[(val >> (bits - 5)) & 31]; bits -= 5 }
  }
  if (bits > 0) out += BASE32[(val << (5 - bits)) & 31]
  return out.toLowerCase()
}

/** 中继侧的 relay_token 算法（v2 = 'v2.' + hex(HMAC(k, 'relay-token|v2|' + host_id))） */
async function hmacHex(secret, msg) {
  const k = await crypto.subtle.importKey('raw', new TextEncoder().encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
  return hexOf(await crypto.subtle.sign('HMAC', k, new TextEncoder().encode(msg)))
}
const v2 = async (secret, hostId) => 'v2.' + await hmacHex(secret, 'relay-token|v2|' + hostId)

/** 新生成一把 Ed25519 签名键（Core 侧自签用；Node 的 WebCrypto 与 Worker 里同一套算法） */
async function ed25519() {
  const kp = await crypto.subtle.generateKey({ name: 'Ed25519' }, true, ['sign', 'verify'])
  const pub = new Uint8Array(await crypto.subtle.exportKey('raw', kp.publicKey))
  return {
    pub,
    sign: async (msg) => b64u(new Uint8Array(await crypto.subtle.sign('Ed25519', kp.privateKey, new TextEncoder().encode(msg)))),
  }
}

/** Durable Object 的最小 state 桩：storage 用 Map，WS 按 tag 记账（/host 的槽位判定靠 getWebSockets） */
function fakeState() {
  const kv = new Map(), socks = [], alarm = { at: null }
  return {
    kv, socks,
    storage: {
      get: async (k) => (kv.has(k) ? kv.get(k) : undefined),
      put: async (k, v) => { kv.set(k, v) },
      delete: async (k) => { for (const key of (Array.isArray(k) ? k : [k])) kv.delete(key) },   // 真 DO 的 delete 也收 key 数组
      list: async ({ prefix = '' } = {}) => new Map([...kv].filter(([k]) => k.startsWith(prefix))),
      getAlarm: async () => alarm.at,
      setAlarm: async (t) => { alarm.at = t },
      deleteAlarm: async () => { alarm.at = null },
    },
    getWebSockets: (tag) => socks.filter((s) => s.tags.includes(tag)),
    acceptWebSocket: (ws, tags) => { ws.tags = tags; socks.push(ws) },
    setWebSocketAutoResponse: () => {},
  }
}

/** 造一个房间（真 Room 实例，env 里给需要的那几个 secret/var） */
const roomOf = (env = {}) => {
  const state = fakeState()
  return { room: new Room(state, env), state }
}

/** /__join__ 内部路由（Worker 与 DO 之间那条）：join / register / wait */
const doJoin = (room, ip = '203.0.113.7') =>
  room.fetch(new Request('https://relay/__join__/join', { method: 'POST', headers: { 'X-Client-IP': ip } }))
const doRegister = (room, code, body) =>
  room.fetch(new Request('https://relay/__join__/register?code=' + encodeURIComponent(code), {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Relay-Origin': 'https://relay.example' },
    body: JSON.stringify(body),
  }))
const doWait = (room, code) =>
  room.fetch(new Request('https://relay/__join__/wait?code=' + encodeURIComponent(code)))

/** 全局那两个 WS 类型：真运行时由 Workers 提供，这里给最小替身（Room 只在 /host、客户端连接里用） */
class FakeWS {
  constructor() { this.tags = []; this.sent = [] }
  send(m) { this.sent.push(m) }
  close(code) { this.closed = code; const i = globalThis.__socks?.indexOf(this); if (i >= 0) globalThis.__socks.splice(i, 1) }
  serializeAttachment() {}
  deserializeAttachment() { return {} }
}

// Node 的 Response 不认 101（那是 Workers 的运行时才有的升级响应）：桩一层，101 → 200 并把 webSocket 挂回对象，
// 断言里看 ws101 就等价于线上那句 `new Response(null, { status: 101, webSocket: a })`。
const RealResponse = globalThis.Response
globalThis.Response = class extends RealResponse {
  constructor(body, init) {
    if (init && init.status === 101) { super(body, { ...init, status: 200 }); this.ws101 = init.webSocket }
    else super(body, init)
  }
  static json(data, init) { return RealResponse.json(data, init) }
}
globalThis.WebSocketPair = class { constructor() { this[0] = new FakeWS(); this[1] = new FakeWS() } }
globalThis.WebSocketRequestResponsePair = class { constructor(a, b) { this.ping = a; this.pong = b } }

test('/join 按 CF-Connecting-IP 分桶：单 IP 第 11 个 429 且带 Retry-After，别的 IP 不受影响', async () => {
  const { room, state } = roomOf({})
  const hit = (ip) => doJoin(room, ip)
  const codes = []
  for (let i = 0; i < 10; i++) {   // 默认 JOIN_MAX_PER_MIN = 10
    const r = await hit('1.1.1.1')
    assert.equal(r.status, 200, `第 ${i + 1} 个该放行`)
    codes.push((await r.clone().json()).code)
  }
  const over = await hit('1.1.1.1')
  assert.equal(over.status, 429)
  const retry = Number(over.headers.get('Retry-After'))
  assert.ok(retry >= 1 && retry <= 60, `Retry-After 要在 1–60 秒之间，实际 ${over.headers.get('Retry-After')}`)
  assert.equal(over.headers.get('X-RateLimit-Remaining'), '0')
  // 原来 20 个是全站一个桶：现在换个 IP 照常能拿（否则又是一次"全世界共用一个计数器"）
  assert.equal((await hit('2.2.2.2')).status, 200)
  // 码记录里带 ip（只写不用），且不落 relay_token（令牌只从 /register 直接回给 Core）
  const rec = JSON.parse(state.kv.get('join:' + codes[0]))
  assert.equal(rec.ip, '1.1.1.1')
  assert.equal('relay_token' in rec, false)
  assert.match(codes[0], /^J-[0-9a-f]{8}$/)
})

test('/join 整站兜底仍在（全局 200/min），env 可覆盖阈值；没有 CF-Connecting-IP 时落 unknown 单桶', async () => {
  const { room } = roomOf({ JOIN_MAX_PER_MIN: '1000', JOIN_GLOBAL_PER_MIN: '3' })
  for (let i = 0; i < 3; i++) assert.equal((await doJoin(room, 'ip-' + i)).status, 200)
  const g = await doJoin(room, 'ip-4')
  assert.equal(g.status, 429, '整站兜底到了')
  assert.ok(Number(g.headers.get('Retry-After')) >= 1)
  // 边缘没有这个头（wrangler dev / 本地直连）：落到同一个 'unknown' 桶，行为与以前一致
  const local = roomOf({})
  for (let i = 0; i < 10; i++) assert.equal((await local.room.fetch(new Request('https://relay/__join__/join', { method: 'POST' }))).status, 200)
  assert.equal((await local.room.fetch(new Request('https://relay/__join__/join', { method: 'POST' }))).status, 429)
})

test('Worker 把 CF-Connecting-IP 作为 X-Client-IP 递进 DO（DO 自己看不到这个头）', async () => {
  const seen = []
  const ROOM = {
    idFromName: (n) => n,
    get: () => ({ fetch: async (r) => { seen.push(r.headers.get('X-Client-IP')); return Response.json({ code: 'J-0123abcd', expires_in: 1800 }) } }),
  }
  const r = await worker.fetch(new Request('https://relay.example/join', {
    method: 'POST', headers: { 'X-Platform-Token': 'pt', 'CF-Connecting-IP': '198.51.100.9' },
  }), { ROOM, PLATFORM_TOKEN: 'pt' })
  assert.equal(r.status, 200)
  assert.deepEqual(seen, ['198.51.100.9'])
  const bare = await worker.fetch(new Request('https://relay.example/join', { method: 'POST', headers: { 'X-Platform-Token': 'pt' } }), { ROOM, PLATFORM_TOKEN: 'pt' })
  assert.equal(bare.status, 200)
  assert.deepEqual(seen, ['198.51.100.9', 'unknown'])
})

/** /register 用的 Worker 环境：RELAY_SECRET 必须有（否则 500）；ROOM 桩记下 DO 收到的 body */
function regEnv(extra = {}) {
  const got = []
  const ROOM = {
    idFromName: (n) => n,
    get: () => ({ fetch: async (r) => { got.push(await r.json()); return Response.json({ relay_token: 'v2.' + 'cd'.repeat(32), relay_url: 'https://relay.example' }) } }),
  }
  return { env: { ROOM, RELAY_SECRET: 'secret-current', ...extra }, got }
}
const postRegister = (env, code, body) => worker.fetch(new Request(`https://relay.example/register?code=${code}`, {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
}), env)

test('/register：Ed25519 真验签（验 ${code}|${host_id}|${ts}），签名错 / 时钟漂 / 换码重放都 400', async () => {
  const key = await ed25519()
  const { env, got } = regEnv()
  const host_id = await deriveHostId(b64u(key.pub))   // 这台的 pubkey 就用签名公钥：顺带覆盖 sig_pub 缺省回落 pubkey 的路径
  const code = 'J-0123abcd'
  const ts = String(Math.floor(Date.now() / 1000))
  const sig = await key.sign(`${code}|${host_id}|${ts}`)

  // 1. 正例：不带 sig_pub，worker 回落用 pubkey 验（将来身份键换成 Ed25519 的客户端就是这样）
  const good = await postRegister(env, code, { host_id, pubkey: b64u(key.pub), ts, sig })
  assert.equal(good.status, 200)
  assert.equal(got.length, 1)

  // 2. 签名被改：400
  const badSig = (sig[0] === 'A' ? 'B' : 'A') + sig.slice(1)
  assert.equal((await postRegister(env, code, { host_id, pubkey: b64u(key.pub), ts, sig: badSig })).status, 400)

  // 3. 时钟漂移超 ±300s：400（同一把签名，只改 ts）
  for (const skew of [-3600, -301, 301, 3600]) {
    const r = await postRegister(env, code, { host_id, pubkey: b64u(key.pub), ts: String(Number(ts) + skew), sig })
    assert.equal(r.status, 400, `ts 漂 ${skew}s 该拒`)
  }
  // 4. 边界内（+290s）照旧收：签名本身绑的是原 ts，所以要拿新 ts 重签
  const ts290 = String(Number(ts) + 290)
  assert.equal((await postRegister(env, code, { host_id, pubkey: b64u(key.pub), ts: ts290, sig: await key.sign(`${code}|${host_id}|${ts290}`) })).status, 200)

  // 5. 签名绑死一次性 code：同一个 sig 换到别的码上无效（重放挡在这里）
  const other = 'J-89abcdef'
  assert.equal((await postRegister(env, other, { host_id, pubkey: b64u(key.pub), ts, sig })).status, 400)
  assert.equal((await postRegister(env, other, { host_id, pubkey: b64u(key.pub), ts, sig: await key.sign(`${other}|${host_id}|${ts}`) })).status, 200)

  // 6. 签名里的 host_id 不是这一台的：400（换 host_id 就得重签，而重签需要私钥）
  const otherHost = await deriveHostId(b64u(new Uint8Array(32).fill(7)))
  assert.equal((await postRegister(env, code, { host_id: otherHost, pubkey: b64u(new Uint8Array(32).fill(7)), ts, sig })).status, 400)
})

test('/register：sig_pub 单独一把签名键也能验（pubkey 仍是 X25519 身份键，host_id 由它派生）', async () => {
  const signKey = await ed25519()
  const noisePub = b64u(crypto.getRandomValues(new Uint8Array(32)))
  const host_id = await deriveHostId(noisePub)
  const code = 'J-0123abcd'
  const ts = String(Math.floor(Date.now() / 1000))
  const { env } = regEnv()
  const body = { host_id, pubkey: noisePub, ts, sig_pub: b64u(signKey.pub), sig: await signKey.sign(`${code}|${host_id}|${ts}`) }
  assert.equal((await postRegister(env, code, body)).status, 200)
  // sig_pub 不是 32 字节 / 不是合法 base64url：400，不抛异常
  assert.equal((await postRegister(env, code, { ...body, sig_pub: b64u(new Uint8Array(16)) })).status, 400)
  assert.equal((await postRegister(env, code, { ...body, sig_pub: '!!!' })).status, 400)
  // 用别的私钥签（公钥对不上）：400
  const wrong = await ed25519()
  assert.equal((await postRegister(env, code, { ...body, sig: await wrong.sign(`${code}|${host_id}|${ts}`) })).status, 400)
})

test('REGISTER_REQUIRE_SIG 过渡开关：不设 = 有 sig 必验、无 sig 放行；设 1 = 一律要验', async () => {
  const key = await ed25519()
  const host_id = await deriveHostId(b64u(key.pub))
  const code = 'J-0123abcd'
  const ts = String(Math.floor(Date.now() / 1000))
  const plain = { host_id, pubkey: b64u(key.pub) }

  // 老 Core（没有 ts/sig）：开关不设 → 放行（发版过渡期不能把在跑的客户端全打死）
  const { env } = regEnv()
  assert.equal((await postRegister(env, code, plain)).status, 200)

  // 开关打开：老 Core 一律 400（O2 部署时要先发客户端再开这个开关）
  const strict = regEnv({ REGISTER_REQUIRE_SIG: '1' })
  assert.equal((await postRegister(strict.env, code, plain)).status, 400)
  // 开关打开 + 带对了签名：照常 200
  assert.equal((await postRegister(strict.env, code, { ...plain, ts, sig: await key.sign(`${code}|${host_id}|${ts}`) })).status, 200)

  // 有 sig 但签名错：开关不设也必须 400（不能靠"没开开关"放行坏签名）
  assert.equal((await postRegister(env, code, { ...plain, ts, sig: 'A'.repeat(86) })).status, 400)
})

test('relay_token 升 v2：/register 下发 v2. 前缀 + 域分隔；RELAY_SIGN_WITH_NEXT=1 时改用它签（无停机轮换）', async () => {
  const { env, got } = regEnv()
  const pubkey = b64u(crypto.getRandomValues(new Uint8Array(32)))
  const host_id = await deriveHostId(pubkey)
  assert.equal((await postRegister(env, 'J-0123abcd', { host_id, pubkey })).status, 200)
  assert.equal(got[0].relay_token, await v2('secret-current', host_id), '签发用当前 secret，且带域分隔')
  assert.equal(got[0].relay_token.startsWith('v2.'), true)

  // 轮换第 2 步：var RELAY_SIGN_WITH_NEXT=1 → 同一版代码开始签发 NEXT 签的令牌（新旧两把同时能验）
  const rolled = regEnv({ RELAY_SECRET_NEXT: 'secret-next', RELAY_SIGN_WITH_NEXT: '1' })
  assert.equal((await postRegister(rolled.env, 'J-0123abcd', { host_id, pubkey })).status, 200)
  assert.equal(rolled.got[0].relay_token, await v2('secret-next', host_id))
})

/** 走 /host 这条真实路由验 tokenOk（tokenOk 本身不导出，用可观察行为断） */
function hostRoute() {
  const seen = []
  const ROOM = { idFromName: (n) => n, get: () => ({ fetch: async (r) => { seen.push(r.url); return new Response('ok') } }) }
  return { env: { ROOM, RELAY_SECRET: 'secret-current' }, seen }
}
const probeHost = async (env, token) => (await worker.fetch(new Request(`https://relay.example/host/${HID}?token=${encodeURIComponent(token)}`), env)).status

test('tokenOk：v2（当前 / NEXT）都认，旧裸 hex 兼容，域分隔与错格式一律 403', async () => {
  const { env } = hostRoute()
  env.RELAY_SECRET_NEXT = 'secret-next'
  assert.equal(await probeHost(env, await v2('secret-current', HID)), 200)                       // v2 当前
  assert.equal(await probeHost(env, await v2('secret-next', HID)), 200)                          // v2 轮换期的下一把
  assert.equal(await probeHost(env, await hmacHex('secret-current', HID)), 200)                  // 老格式（在跑的旧 Core）
  assert.equal(await probeHost(env, await hmacHex('secret-next', HID)), 403)                     // 老格式不因 NEXT 变宽
  // 域分隔：把老消息换个 secret 算出来的 v2 值对不上（同一把 secret 在别处复用也推不出发令牌）
  assert.equal(await probeHost(env, 'v2.' + await hmacHex('secret-current', HID)), 403)
  assert.equal(await probeHost(env, 'v3.' + await hmacHex('secret-current', HID)), 403)          // 未知版本前缀
  assert.equal(await probeHost(env, (await v2('secret-current', HID)).slice(3).toUpperCase()), 403) // 大写 hex 不收
  assert.equal(await probeHost(env, ''), 403)
  const noSecret = { ROOM: env.ROOM }                                                            // 没配 secret：一律 403（不许"没 secret 就放行"）
  assert.equal(await probeHost(noSecret, await v2('secret-current', HID)), 403)
})

test('/host 防顶号：坏令牌 403、另一把有效令牌不许把在跑的 Core 踹下来、同一把才允许重连（槽位空出后可换）', async () => {
  const { room, state } = roomOf({ RELAY_SECRET: 'secret-current', RELAY_SECRET_NEXT: 'secret-next' })
  globalThis.__socks = state.socks
  const tokA = await v2('secret-current', HID), tokB = await v2('secret-next', HID)
  const conn = (t) => room.fetch(new Request(`https://relay/host/${HID}?token=${encodeURIComponent(t)}`, { headers: { Upgrade: 'websocket' } }))

  assert.equal((await conn('deadbeef')).status, 403, 'DO 也自己验一遍令牌（纵深防御）')
  const first = await conn(tokA)
  assert.ok(first.ws101, '同一把令牌：升级成 WS（101 在 Node 里桩成 200 + ws101）')
  assert.equal(state.getWebSockets('host').length, 1)
  assert.match(state.kv.get('hosttok'), /^[0-9a-f]{64}$/, '只记令牌指纹，不落明文令牌')

  assert.equal((await conn(tokB)).status, 409, '另一把有效令牌不许顶号')
  assert.equal(state.getWebSockets('host').length, 1, '槽位还是原来那一条')
  assert.ok((await conn(tokA)).ws101, '同一把令牌是正常断线重连，允许替换')
  assert.equal(state.getWebSockets('host').length, 1)

  state.socks.length = 0                       // Core 掉线：槽位空出来
  assert.ok((await conn(tokB)).ws101, '空槽位下轮换后的新令牌能连进来')
})

test('/wait 严格一次性：ready 交出去就消费掉，第二次 410 consumed，码记录（含 relay_token）不留存', async () => {
  const { room, state } = roomOf({})
  const pubkey = b64u(crypto.getRandomValues(new Uint8Array(32)))
  const host_id = await deriveHostId(pubkey)
  const code = (await (await doJoin(room)).json()).code

  assert.equal((await doRegister(room, code, { host_id, pubkey, relay_token: 'v2.' + 'ab'.repeat(32), reclaim: false })).status, 200)
  // 注册后码记录里没有令牌（/wait 用不到它，别在 DO 存储里多留一份能连 /host 的凭证）
  assert.equal('relay_token' in JSON.parse(state.kv.get('join:' + code)), false)

  const first = await doWait(room, code)
  assert.equal(first.status, 200)
  assert.deepEqual(await first.json(), { status: 'ready', host_id, core_pub: pubkey })
  assert.equal(state.kv.has('join:' + code), false, '一次性码消费后 join: 记录被删掉')
  assert.equal(JSON.parse(state.kv.get('used:' + code)).host_id, host_id)

  const second = await doWait(room, code)
  assert.equal(second.status, 410)
  assert.deepEqual(await second.json(), { status: 'consumed' }, '二次消费拒绝，且明确说"已用过"而不是"没这个码"')

  // 已消费的码再拿去 /register：404（一次性）
  assert.equal((await doRegister(room, code, { host_id, pubkey, relay_token: 'x', reclaim: false })).status, 404)
  // 根本没这个码：404 not_found；格式不对：400（不拿任意串去翻存储）
  assert.deepEqual(await (await doWait(room, 'J-00112233')).json(), { status: 'not_found' })
  assert.equal((await doWait(room, 'not-a-code')).status, 400)
})

test('/wait 的 used: 墓碑跟 join: 记录一起被 alarm 清掉，不留长期可枚举历史', async () => {
  const { room, state } = roomOf({})
  const pubkey = b64u(crypto.getRandomValues(new Uint8Array(32)))
  const host_id = await deriveHostId(pubkey)
  const code = (await (await doJoin(room)).json()).code
  await doRegister(room, code, { host_id, pubkey, relay_token: 'v2.' + 'ab'.repeat(32), reclaim: false })
  assert.equal((await doWait(room, code)).status, 200)
  assert.ok(state.kv.has('used:' + code))
  await room.alarm()                                   // 还没过期：留着（App 重试时能看出"已用过"）
  assert.ok(state.kv.has('used:' + code))
  state.kv.set('used:' + code, JSON.stringify({ at: Date.now() - 3600 * 1000, host_id }))  // 一小时前（默认 ttl 1800s）
  await room.alarm()
  assert.equal(state.kv.has('used:' + code), false)
  assert.deepEqual(await (await doWait(room, code)).json(), { status: 'not_found' })
})

test('配对端点 CORS 白名单：只回自家源 + Vary，别家页面拿不到 ACAO（去掉 ACAO: *）', async () => {
  const seen = []
  const ROOM = { idFromName: (n) => n, get: () => ({ fetch: async () => { seen.push(1); return Response.json({ status: 'pending' }) } }) }
  const env = { ROOM, PLATFORM_TOKEN: 'pt', ALLOWED_ORIGINS: 'https://site.example.test, app://familiar' }

  // 1. 白名单里的源：预检 204 + 回显该源 + Vary: Origin
  const pre = await worker.fetch(new Request('https://relay.example/join', {
    method: 'OPTIONS', headers: { Origin: 'https://site.example.test', 'Access-Control-Request-Method': 'POST' },
  }), env)
  assert.equal(pre.status, 204)
  assert.equal(pre.headers.get('Access-Control-Allow-Origin'), 'https://site.example.test')
  assert.equal(pre.headers.get('Vary'), 'Origin')
  assert.match(pre.headers.get('Access-Control-Allow-Headers'), /X-Platform-Token/)
  assert.ok(Number(pre.headers.get('Access-Control-Max-Age')) > 0)
  assert.equal(seen.length, 0, '预检不打到 DO')

  // 2. 白名单外的源：403 且一个 ACAO 都不给（原来是 *，任意网页都能白嫖 /join）
  const evil = await worker.fetch(new Request('https://relay.example/join', {
    method: 'OPTIONS', headers: { Origin: 'https://evil.example', 'Access-Control-Request-Method': 'POST' },
  }), env)
  assert.equal(evil.status, 403)
  assert.equal(evil.headers.get('Access-Control-Allow-Origin'), null)

  // 3. 真请求带别家 Origin：照常处理，但不回 ACAO（浏览器读不到响应，别家网页借不到这套端点）
  const joined = await worker.fetch(new Request('https://relay.example/join', {
    method: 'POST', headers: { 'X-Platform-Token': 'pt', Origin: 'https://evil.example' },
  }), env)
  assert.equal(joined.status, 200)
  assert.equal(joined.headers.get('Access-Control-Allow-Origin'), null)

  // 4. /wait 一样只有白名单内的源才拿到 ACAO（原来带 ACAO: *）
  const waitOk = await worker.fetch(new Request('https://relay.example/wait?code=J-0123abcd', { headers: { Origin: 'app://familiar' } }), env)
  assert.equal(waitOk.headers.get('Access-Control-Allow-Origin'), 'app://familiar')
  const waitBad = await worker.fetch(new Request('https://relay.example/wait?code=J-0123abcd', { headers: { Origin: 'https://evil.example' } }), env)
  assert.equal(waitBad.headers.get('Access-Control-Allow-Origin'), null)

  // 5. 不透明源（null）与空 Origin：不算自家页面
  for (const o of ['null', '']) {
    const r = await worker.fetch(new Request('https://relay.example/join', { method: 'OPTIONS', headers: { Origin: o } }), env)
    assert.equal(r.status, 403, `Origin=${o || '(空)'} 不该放行`)
  }

  // 6. 本机调试页（wrangler dev / Web dev server）在没有 ALLOWED_ORIGINS 时也放行
  const local = await worker.fetch(new Request('https://relay.example/join', { method: 'OPTIONS', headers: { Origin: 'http://127.0.0.1:5199' } }), { ROOM })
  assert.equal(local.status, 204)
  assert.equal(local.headers.get('Access-Control-Allow-Origin'), 'http://127.0.0.1:5199')
  // 7. 壳内页的默认白名单（app://familiar）：不配 ALLOWED_ORIGINS 也认
  const shell = await worker.fetch(new Request('https://relay.example/join', { method: 'OPTIONS', headers: { Origin: 'app://familiar' } }), { ROOM })
  assert.equal(shell.status, 204)
})

test('配对端点非允许方法：405 也按同一份白名单回 ACAO（别家源照旧没有）', async () => {
  const ROOM = { idFromName: (n) => n, get: () => ({ fetch: async () => new Response('ok') }) }
  const env = { ROOM, ALLOWED_ORIGINS: 'app://familiar' }
  const ok = await worker.fetch(new Request('https://relay.example/register', { method: 'PUT', headers: { Origin: 'app://familiar' } }), env)
  assert.equal(ok.status, 405)
  assert.equal(ok.headers.get('Access-Control-Allow-Origin'), 'app://familiar')
  const bad = await worker.fetch(new Request('https://relay.example/register', { method: 'PUT', headers: { Origin: 'https://evil.example' } }), env)
  assert.equal(bad.status, 405)
  assert.equal(bad.headers.get('Access-Control-Allow-Origin'), null)
})
