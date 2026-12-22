// Familiar 共享算力中继（proto/CONTRACT.md「共享算力 v1」）：Cloudflare Worker + 两种 Durable Object。
// ShareHost：每个分享方（share_host_id）一个，持分享方 Core 的出站 WS（帧照 share-core 的 compute_share/link.py）、
//             share 镜像、兑换记录、会话 token 哈希、relay 侧用量。接收方请求先在这里按限额拦一道，再经 WS 交给分享方 Core，
//             分享方回的 OpenAI chunk 对象在这里拼成 SSE（或非流式 JSON）。单线程，不用加锁。
// ShareCodes：全局一个，code_hash → {owner, share_id}，兑换防爆破计数（按来源，落在 DO storage，实例回收不清零；没有全局熔断，一个来源被限不影响别的来源）。
// 接收方请求都要 Familiar Core 的 Ed25519 设备签名（尽力而为：挡直接 curl，挡不住拆开 Core 的人）。口令就是唯一密钥，不设单独密码（用户 11-06 定）。
// 本机：bash relay/share/e2e_local.sh；部署见 relay/share/DEPLOY.md（网络会话确认前不上线）。
// 口令的格式与归一化不在这个文件里：按 proto/codes.json 生成的 codes.generated.js（前缀、本体长度、分组、归一化顺序都在契约里）。
import { normalizeCode } from './codes.generated.js'

const enc = new TextEncoder(), dec = new TextDecoder()
const DEV = /^[a-z2-7]{16}$/
const MAX_BODY = 1 << 20          // 请求体 / 单帧上限 1 MiB
const SKEW = 300                  // 签名时间允许偏差（秒）
const HEAD_TIMEOUT = 30_000       // 分享方收到 req 后多久内要回 head
const HB_DEAD = 20_000             // 20s 没收到分享方任何帧（含自动回复的 ping）就判死
const RESEND_MAX = 1                // 没出字就断线的请求最多重发 1 次
const HOST_GRACE = 10_000          // 分享方断线后 10s 内来的请求排队等它重连（国内到 CF 重连要 1–8s）；从断线那一刻算，过了就直接回 owner_offline
const QUEUE_IDLE = 5_000           // 并发满时排队的票据（X-Familiar-Queue）这么久没再来重试，就当它不等了
const MIN_REPLY = 16               // 计量的分享：剩下的额度扣掉这次输入（按字节 / 4 估：汉字 3 字节约 0.6 token，英文 4 字节约 1 token）后至少还够回这么多 token 才接（分享方另按实际 token 再判一次）
const REPLY_HOLD = 16384           // 没写 max_tokens 的请求按这么多预留输出（和分享方 forward.REPLY_HOLD 一致）
const TICKET = /^[0-9a-f]{16,32}$/
const FAIL_WIN = 600_000, FAIL_MAX = 10       // 同 IP / 同设备 10 分钟内兑换失败 10 次 → 限速（只限这个来源）
const STRIKE_CAP = 6                          // 反复被限的来源加码：第 n 次被限停 FAIL_WIN × min(2^n, 6)（最多 1 小时）；24 小时没再失败就从头算
const STRIKE_RESET = 24 * 3600_000
const FAIL_KEYS_MAX = 50_000                  // 落盘的来源记录上限（防被刷爆存储）；满了新来源不再记，已记的照常限
const ASK_TIMEOUT = 10_000        // 兑换时等分享方回 redeem.ok / redeem.err
const JOB_MAX = 15 * 60_000       // 单个请求最长 15 分钟

const MSG = {
  bad_request: [400, '请求格式不对'],
  bad_code: [400, '口令格式不对'],
  bad_signature: [401, '请求签名不对，请用 Familiar 打开'],
  invalid_token: [401, '共享已失效，请重新输入口令'],
  revoked: [401, '分享方已停止这个共享'],
  kicked: [401, '分享方已把你移出这个共享'],
  wrong_code: [403, '口令不对'],
  expired: [410, '这个共享已过期'],
  too_large: [413, '请求太大'],
  daily_limit: [429, '今天的共享额度用完了，明天 0 点恢复'],
  total_limit: [429, '共享额度已用完'],
  device_daily_limit: [429, '你今天的额度用完了'],
  redeemers_full: [429, '这个共享的人数满了'],
  busy: [429, '同时请求太多，请稍后再试'],
  rate_limited: [429, '尝试太频繁，请稍后再试'],
  owner_offline: [503, '分享方现在不在线'],
  owner_error: [502, '分享方出错了'],
  owner_timeout: [504, '分享方没有响应'],
  owner_limit: [429, '分享方那边的额度或并发已满'],
  not_found: [404, '没有这个地址'],
  bridge_unauthorized: [401, '迁移桥 token 不对'],
}

// ahead：busy 时排在前面还有几个（只给带 X-Familiar-Queue 的请求）
// owner_limit / owner_error 的细分原因码（分享方 Core 在 err 帧里给 code；接收方只读码，不读 message 里的话）
const OWNER_REASONS = new Set(['daily_limit', 'total_limit', 'owner_quota_short', 'no_model'])
function err(code, { status, message, retry, ahead, reason } = {}) {
  const [s, m] = MSG[code] || [500, '通道出错了']
  const h = { 'content-type': 'application/json; charset=utf-8' }
  if (retry) h['retry-after'] = String(retry)
  else if (code === 'busy') h['retry-after'] = '2'
  const e = { code, message: message || m, type: 'familiar_share' }
  if (ahead != null) e.ahead = ahead
  if (reason) e.reason = reason
  return new Response(JSON.stringify({ error: e }), { status: status || s, headers: h })
}
const json = (o, status = 200) => Response.json(o, { status })

// ---- 编码与签名 ----
const hex = (b) => [...new Uint8Array(b)].map((x) => x.toString(16).padStart(2, '0')).join('')
const sha256hex = async (s) => hex(await crypto.subtle.digest('SHA-256', typeof s === 'string' ? enc.encode(s) : s))
function b64u(s) {
  try {
    const t = atob(s.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((s.length + 3) % 4))
    return Uint8Array.from(t, (c) => c.charCodeAt(0))
  } catch { return null }
}
const B32 = 'abcdefghijklmnopqrstuvwxyz234567'
function b32(bytes) {
  let bits = 0, v = 0, out = ''
  for (const x of bytes) { v = (v << 8) | x; bits += 8; while (bits >= 5) { out += B32[(v >>> (bits - 5)) & 31]; bits -= 5 } }
  if (bits) out += B32[(v << (5 - bits)) & 31]
  return out
}
const deviceIdOf = async (pub) => b32(new Uint8Array(await crypto.subtle.digest('SHA-256', pub)).subarray(0, 10))

// 校验设备签名；成功回 {device, pub, nonce}，失败回 null。body 是请求体字节（GET 为空）。
async function verify(req, path, body) {
  const g = (k) => req.headers.get(k) || ''
  const device = g('x-familiar-device'), pubS = g('x-familiar-pub'), ts = g('x-familiar-ts'), nonce = g('x-familiar-nonce'), sigS = g('x-familiar-sig')
  if (!DEV.test(device) || !/^\d{1,12}$/.test(ts) || !/^[0-9a-f]{32}$/.test(nonce)) return null
  if (Math.abs(Number(ts) - Date.now() / 1000) > SKEW) return null
  const pub = b64u(pubS), sig = b64u(sigS)
  if (!pub || pub.length !== 32 || !sig || sig.length !== 64) return null
  if ((await deviceIdOf(pub)) !== device) return null
  const msg = `familiar-share-v1\n${req.method}\n${path}\n${ts}\n${nonce}\n${await sha256hex(body)}`
  try {
    const key = await crypto.subtle.importKey('raw', pub, { name: 'Ed25519' }, false, ['verify'])
    if (!(await crypto.subtle.verify({ name: 'Ed25519' }, key, sig, enc.encode(msg)))) return null
  } catch { return null }
  return { device, pub: pubS, nonce }
}

// 自然日按 Asia/Shanghai（UTC+8，无夏令时）
const today = () => new Date(Date.now() + 8 * 3600_000).toISOString().slice(0, 10)
const now = () => Math.floor(Date.now() / 1000)

// 会话 token：pst_<share_host_id>_<64 位 hex>，中继只存 sha256。前缀里的 id 只用来找 DO，不是凭证。
const TOKEN = /^pst_([a-z2-7]{16})_[0-9a-f]{64}$/

// 分享方连接签名（share-core link.py）：?pub=&ts=&sig=，sig = Ed25519("familiar-share-host\n<id>\n<ts>")
async function verifyHost(id, q) {
  const pub = b64u(q.get('pub') || ''), sig = b64u(q.get('sig') || ''), ts = q.get('ts') || ''
  if (!pub || pub.length !== 32 || !sig || sig.length !== 64 || !/^\d{1,12}$/.test(ts)) return null
  if (Math.abs(Number(ts) - Date.now() / 1000) > SKEW || (await deviceIdOf(pub)) !== id) return null
  try {
    const key = await crypto.subtle.importKey('raw', pub, { name: 'Ed25519' }, false, ['verify'])
    if (!(await crypto.subtle.verify({ name: 'Ed25519' }, key, sig, enc.encode(`familiar-share-host\n${id}\n${ts}`)))) return null
  } catch { return null }
  return { ts: Number(ts), sig: q.get('sig') }
}

// ---- 网页预检的 CORS（只有 /share/peek）----
// 网页（familiar 站点）在装 Familiar 之前直接问通道「这个口令还能不能用」：浏览器要先发 OPTIONS 预检，再带设备签名 POST。
// 只放行 /share/peek 这一个端点（兑换、聊天、取消、退出、分享方连接都不加 CORS）；签名和限速照旧，CORS 不是鉴权，只是让浏览器肯把响应交给页面。
// 允许的来源由环境变量 PEEK_ORIGINS 定（空格或逗号分隔）：写完整来源 https://familiar.example.com，或 http://localhost:* 表示任意端口；
// 没设 = 只有本机（localhost / 127.0.0.1，开发用）；设成空 = 关掉网页预检。官方部署由 ops/deploy_share_relay.sh 按站点地址 + 本机写进去，自建换成自己的站点。
const PEEK_PATH = '/share/peek'
const DEFAULT_PEEK_ORIGINS = 'http://localhost:* http://127.0.0.1:*'
const PEEK_HEADERS = 'content-type, x-familiar-device, x-familiar-pub, x-familiar-ts, x-familiar-nonce, x-familiar-sig'

function peekOrigin(req, env) {
  const o = req.headers.get('origin') || ''
  let u
  try { u = new URL(o) } catch { return null }
  if (u.origin !== o) return null  // 只认规范写法的来源（没有路径、没有结尾斜杠）
  const list = String(env && env.PEEK_ORIGINS !== undefined ? env.PEEK_ORIGINS : DEFAULT_PEEK_ORIGINS).split(/[\s,]+/).filter(Boolean)
  for (const p of list) {
    if (p === o) return o
    if (p.endsWith(':*')) {
      const base = p.slice(0, -2)
      if (o === base || (o.startsWith(base + ':') && /^\d{1,5}$/.test(o.slice(base.length + 1)))) return o
    }
  }
  return null
}

const withPeekCors = (r, origin) => {
  const out = new Response(r.body, r)
  out.headers.set('access-control-allow-origin', origin)
  out.headers.set('access-control-expose-headers', 'Date, Retry-After')  // Date：页面用它判断是不是本机时间不准
  out.headers.append('vary', 'Origin')
  return out
}

// ---- 迁移桥（运维端点，改了脚本名才用得上；MIGRATE_TOKEN 没设时整块不存在）----
// 干什么：改名时把 Durable Object 的存储从旧脚本搬到新脚本。客户端是 relay/share/migrate_do.mjs
// （端点约定见该文件头的 BRIDGE_CONTRACT，顺序与判据见 relay/share/MIGRATION.md）。
// 为什么 worker 侧只做鉴权/路由/限速、真正碰存储的在 DO 里：Cloudflare 没有「枚举某个脚本的 DO 对象」
// 也没有「列出某个 DO 的全部 key」的外部 API（/accounts/<acc>/workers/scripts/<script>/ 下只有内容、
// 设置、部署、定时、tail），storage 只能由 DO 自己读。所以这里只按 <Class>/<name> 转给对应 DO，
// 由 DO 里的 migrate 分支去 list/get/put（见下面的 migrateDo）。
// 默认关：没设 MIGRATE_TOKEN = 这四个端点全 404（与「这个地址不存在」不可区分）；默认部署不带这个面。
// 路径逐字照抄 migrate_do.mjs 拼的官方 account/script 前缀：
//   GET  /accounts/<acc>/workers/scripts/<script>/do/<Class>                          → {ok, objects:[{name}]}
//   GET  /accounts/<acc>/workers/scripts/<script>/do/<Class>/<name>/keys?limit&cursor → {ok, count, keys, next}
//   GET  /accounts/<acc>/workers/scripts/<script>/do/<Class>/<name>/dump?limit&cursor → {ok, count, entries, next}
//   POST /accounts/<acc>/workers/scripts/<script>/do/<Class>/<name>/restore           → {ok, written, skipped}
// <script> 段不校验成本脚本名：工具对旧、新两侧用的是同一个 --api-base，两侧的 script 段都会打到这里，
// 而这里能读写的存储永远是本脚本自己的（脚本名之间已经由 CF 路由隔离）。只把它记进审计日志。
const BRIDGE_ROUTE = /^\/accounts\/([^/]+)\/workers\/scripts\/([^/]+)\/do\/([^/]+)(?:\/([^/]+))?(?:\/(keys|dump|restore))?$/
const BRIDGE_CLASSES = { ShareCodes: 'CODES', ShareHost: 'HOSTS' }   // 类名白名单：只这两个
const BRIDGE_METHOD = { objects: 'GET', keys: 'GET', dump: 'GET', restore: 'POST' }
const BRIDGE_PAGE = 1000          // 单页上限（与 migrate_do.mjs 的 PAGE 一致）
const BRIDGE_ITEMS = 5000         // 一次 restore 的条数上限；更大的批次会先被请求体上限（MAX_BODY）拦下
const BRIDGE_WIN = 60_000, BRIDGE_MAX = 240   // 每个来源每分钟最多 240 次桥调用（本 isolate 内存计数，回收即清零）
const bridgeHits = new Map()

function bridgeThrottle(ip, t) {
  let h = bridgeHits.get(ip)
  if (!h || t >= h.until) { h = { n: 0, until: t + BRIDGE_WIN }; bridgeHits.set(ip, h) }
  h.n++
  if (bridgeHits.size > 1000) for (const [k, v] of bridgeHits) if (t >= v.until) bridgeHits.delete(k)
  return h.n > BRIDGE_MAX ? Math.max(1, Math.ceil((h.until - t) / 1000)) : 0
}

// 定长比较：长度不同直接否，相同逐字符异或（不因为前缀对得快就提前返回）
function sameSecret(a, b) {
  if (a.length !== b.length) return false
  let d = 0
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i)
  return d === 0
}
const pct = (s) => { try { return decodeURIComponent(s) } catch { return '' } }

async function bridge(req, env, m, ip, search) {
  const token = env && typeof env.MIGRATE_TOKEN === 'string' ? env.MIGRATE_TOKEN : ''
  if (!token) return err('not_found')            // 没设 MIGRATE_TOKEN：当作没有这个地址
  const wait = bridgeThrottle(ip, Date.now())
  if (wait) return err('rate_limited', { retry: wait, message: `迁移桥调用太频繁，${wait} 秒后再试` })
  const [, acc, script, cls, nameRaw, op] = m
  if (!sameSecret(req.headers.get('authorization') || '', `Bearer ${token}`)) {
    console.log(`migrate-bridge deny ${req.method} ${pct(cls)}/${nameRaw ? pct(nameRaw) : '-'} ip=${ip}`)
    return err('bridge_unauthorized')
  }
  if (!/^[\w.-]{1,64}$/.test(acc) || !/^[\w.-]{1,64}$/.test(script)) return err('not_found')
  if (!Object.prototype.hasOwnProperty.call(BRIDGE_CLASSES, cls)) return err('not_found')
  const name = nameRaw ? pct(nameRaw) : ''
  const kind = op || 'objects'
  if (BRIDGE_METHOD[kind] !== req.method) return err('not_found')
  if (kind === 'objects' ? !!name : !name) return err('not_found')
  if (cls === 'ShareCodes' && name && name !== 'global') return err('not_found')
  if (cls === 'ShareHost' && name && !DEV.test(name)) return err('not_found')

  const target = cls === 'ShareCodes' ? 'global' : name
  const audit = (status, note) => console.log(`migrate-bridge ${req.method} ${cls}/${target || '*'}${kind === 'objects' ? '' : '/' + kind} ip=${ip} status=${status}${note || ''}`)
  // ShareCodes 只用一个对象（idFromName('global')），不用问 DO
  if (kind === 'objects' && cls === 'ShareCodes') { audit(200, ' objects=1'); return json({ ok: true, objects: [{ name: 'global' }] }) }

  const ns = env[kind === 'objects' ? 'CODES' : BRIDGE_CLASSES[cls]]
  const key = kind === 'objects' ? 'global' : target
  if (!ns || typeof ns.idFromName !== 'function' || typeof ns.get !== 'function') return err('not_found')

  let payload
  if (kind === 'restore') {
    if (Number(req.headers.get('content-length') || 0) > MAX_BODY) return err('too_large', { message: '这一批太大（请求体上限 1 MiB），请分批 restore' })
    const raw = new Uint8Array(await req.arrayBuffer())
    if (raw.length > MAX_BODY) return err('too_large', { message: '这一批太大（请求体上限 1 MiB），请分批 restore' })
    let p
    try { p = JSON.parse(dec.decode(raw)) } catch { return err('bad_request') }
    if (!p || typeof p !== 'object' || !Array.isArray(p.entries)) return err('bad_request')
    if (p.entries.length > BRIDGE_ITEMS) return err('too_large', { message: `一次最多 ${BRIDGE_ITEMS} 条，请分批 restore` })
    // only_missing 恒为 true：只补缺，不覆盖；请求体里别的字段（delete / overwrite / force …）不往下传
    payload = { op: 'restore', entries: p.entries, only_missing: true }
  } else {
    const page = Math.min(Math.max(Number(search.get('limit') || BRIDGE_PAGE) || BRIDGE_PAGE, 1), BRIDGE_PAGE)
    const cursor = String(search.get('cursor') || '').slice(0, 512)
    payload = { op: kind === 'objects' ? 'owners' : kind, limit: page, cursor: cursor || null }
  }

  const r = await ns.get(ns.idFromName(key)).fetch(new Request('https://do/migrate', {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(payload),
  }))
  const text = await r.text()
  let note = ''
  try {
    const j = JSON.parse(text)
    if (j && typeof j === 'object') note = ` count=${j.count ?? '-'} written=${j.written ?? '-'} skipped=${j.skipped ?? '-'}`
  } catch { /* 不是 JSON（DO 崩了）：只记状态码 */ }
  audit(r.status, note)   // 审计：方法、类/对象名、来源、状态码、条数；不记 token、不记 key、不记 value
  return new Response(text, { status: r.status, headers: { 'content-type': 'application/json; charset=utf-8' } })
}

const worker = {
  async fetch(req, env) {
    const path = new URL(req.url).pathname
    if (path !== PEEK_PATH) return worker.handle(req, env)
    const origin = peekOrigin(req, env)
    if (req.method === 'OPTIONS') {
      if (!origin) return new Response(null, { status: 403 })
      return new Response(null, { status: 204, headers: {
        'access-control-allow-origin': origin, 'access-control-allow-methods': 'POST', 'access-control-allow-headers': PEEK_HEADERS,
        'access-control-max-age': '600', vary: 'Origin',
      } })
    }
    const r = await worker.handle(req, env)
    return origin ? withPeekCors(r, origin) : r
  },

  async handle(req, env) {
    const u = new URL(req.url), path = u.pathname
    const ip = req.headers.get('cf-connecting-ip') || req.headers.get('x-forwarded-for') || 'local'
    // ok / service / v 是既有探活字段，一个字都不能变（e2e_local.sh、e2e_ratelimit.sh、MIGRATION.md 都按它们判）；
    // build 只在部署时给了 BUILD_SHA（ops/deploy_share_relay.sh）才出现，用来确认线上跑的到底是哪个 commit（P0 就是发布漂移）。
    if (path === '/' || path === '/share/health') return json({ ok: true, service: 'familiar-share', v: 1, ...(env?.BUILD_SHA ? { build: env.BUILD_SHA } : {}) })
    let bm
    if ((bm = path.match(BRIDGE_ROUTE))) return bridge(req, env, bm, ip, u.searchParams)   // 迁移桥（没设 MIGRATE_TOKEN 就 404）
    let m
    if ((m = path.match(/^\/share\/host\/([a-z2-7]{16})$/)) && req.method === 'GET') {
      const v = await verifyHost(m[1], u.searchParams)
      if (!v) return err('bad_signature', { status: 403 })
      const h = new Headers(req.headers)
      h.set('x-v-host', m[1]); h.set('x-v-ts', String(v.ts)); h.set('x-v-sig', v.sig)
      return env.HOSTS.get(env.HOSTS.idFromName(m[1])).fetch(new Request('https://do/host', { headers: h }))
    }
    if (!path.startsWith('/share/')) return err('not_found')
    if (req.method !== 'GET' && req.method !== 'POST') return err('not_found')
    if (Number(req.headers.get('content-length') || 0) > MAX_BODY) return err('too_large')
    const body = new Uint8Array(await req.arrayBuffer())
    if (body.length > MAX_BODY) return err('too_large')
    const v = await verify(req, path, body)
    if (!v) return err('bad_signature')

    // peek：兑换前确认，只查分享信息，不建成员、不发 token（同一套限速和失败计数）
    if ((path === '/share/redeem' || path === '/share/peek') && req.method === 'POST') {
      let p
      try { p = JSON.parse(dec.decode(body)) } catch { return err('bad_request') }
      if (!p || typeof p !== 'object') return err('bad_request')
      const norm = normalizeCode(p.code)
      const fwd = {
        ip, device: v.device, nonce: v.nonce,
        code_hash: norm ? await sha256hex(norm) : null,
        user: cleanUser(p.user),
        peek: path === '/share/peek',
      }
      return env.CODES.get(env.CODES.idFromName('global')).fetch('https://do/redeem', { method: 'POST', body: JSON.stringify(fwd) })
    }

    const routes = { 'POST /share/v1/chat/completions': 'chat', 'POST /share/v1/cancel': 'cancel', 'GET /share/v1/models': 'models', 'GET /share/v1/quota': 'quota', 'POST /share/leave': 'leave' }
    const op = routes[`${req.method} ${path}`]
    if (!op) return err('not_found')
    const tok = (req.headers.get('authorization') || '').replace(/^Bearer\s+/i, '')
    const tm = tok.match(TOKEN)
    if (!tm) return err('invalid_token')
    const h = { 'x-v-device': v.device, 'x-v-nonce': v.nonce, 'x-v-token': await sha256hex(tok) }
    const q = (req.headers.get('x-familiar-queue') || '').toLowerCase()
    if (TICKET.test(q)) h['x-v-queue'] = q
    const rq = (req.headers.get('x-familiar-req') || '').toLowerCase()
    if (TICKET.test(rq)) h['x-v-req'] = rq
    return env.HOSTS.get(env.HOSTS.idFromName(tm[1])).fetch(`https://do/${op}`, { method: 'POST', headers: h, body })
  },
}
export default worker

// ---- 迁移桥的 DO 侧（ShareHost / ShareCodes 共用同一份实现）----
// 为什么必须落在 DO 类里：Cloudflare 不提供「列出某个 Durable Object 的全部 key」的 API，
// 也没有从外部按名字遍历 DO 的入口 —— storage 只有 DO 自己（this.state.storage）能读。
// 所以 worker 侧只能按 <Class>/<name> 用 idFromName(name) 找到那一个实例并转发（见上面的 bridge），
// 真正的 list / get / put 只能在这里做。两个类的 fetch 各加一行：pathname 是 /migrate 就交给本函数。
// 只读 + 只补缺 + 不删除：本函数没有 storage.delete 分支，restore 只写「目标上不存在」的 key；
// 请求体里多带的字段（delete / overwrite / force …）一律不看。返回体沿用 json()，错误走 err()。
async function migrateDo(storage, req) {
  let p
  try { p = await req.json() } catch { return err('bad_request') }
  if (!p || typeof p !== 'object') return err('bad_request')
  const limit = Math.min(Math.max(Number(p.limit) || BRIDGE_PAGE, 1), BRIDGE_PAGE)
  const cursor = typeof p.cursor === 'string' && p.cursor ? p.cursor : null

  if (p.op === 'owners') {
    // ShareHost 的对象名没法枚举（没有这个 API），改用同样权威的口令索引：ShareCodes 里每个
    // c:<code_hash> 的 value.owner 就是 ShareHost 的对象名（MIGRATION.md §1：索引是分享方清单的唯一来源）。
    return json({ ok: true, objects: (await migrateOwners(storage)).map((name) => ({ name })) })
  }
  if (p.op === 'keys' || p.op === 'dump') {
    const { page, next } = await migratePage(storage, cursor, limit)
    const total = cursor ? null : await migrateCount(storage)   // 总条数只在第一页算（要扫全量，别每页都算）
    if (p.op === 'keys') return json({ ok: true, count: page.length, total, keys: page, next })
    return json({ ok: true, count: page.length, total, entries: await migrateEntries(storage, page), next })
  }
  if (p.op !== 'restore') return err('not_found')

  const items = Array.isArray(p.entries) ? p.entries : []
  if (items.length > BRIDGE_ITEMS) return err('too_large', { message: `一次最多 ${BRIDGE_ITEMS} 条，请分批 restore` })
  const clean = [], seen = new Set()
  for (const e of items) {
    const k = e && typeof e.key === 'string' ? e.key : ''
    if (!k || k.length > 512) return err('bad_request')
    if (seen.has(k)) continue          // 同一批里重复的 key 只认第一次
    seen.add(k)
    clean.push({ key: k, value: e.value })
  }
  let written = 0, skipped = 0
  for (let i = 0; i < clean.length; i += 128) {   // storage.get 一次最多 128 个 key
    const chunk = clean.slice(i, i + 128)
    const have = await storage.get(chunk.map((e) => e.key))
    const puts = {}
    for (const e of chunk) {
      if (have.has(e.key)) { skipped++; continue }   // 目标已有同 key：不写（不覆盖）
      puts[e.key] = e.value
      written++
    }
    if (Object.keys(puts).length) await storage.put(puts)
  }
  return json({ ok: true, written, skipped })
}

// 一页 key：cursor 之后（不含）最多 limit 个；next 是本页最后一个 key，null = 没有下一页。
// 用 start（含）而不是 startAfter（不是每个存储实现都认）：多取一条（有 cursor 时两条）——
// 一条过掉 cursor 那条，另一条用来判断后面还有没有，页大小才不会被「多取的那条」吃掉。
async function migratePage(storage, cursor, limit, prefix) {
  // start 是**包含式**（真 workerd 实测）：多要一条用来判断还有没有下一页，再把等于 cursor 的那条丢掉。
  // 这里**不做字符串比较**：真 DO 按 UTF-8 字节序排，JS 的 > 按 UTF-16 码元排，非 ASCII 键会永久漏（真机实测
  // ka / k\uFFFD / k😀：按 JS 序过滤时 k😀 永远取不到，dump 只回 2 条而 total 仍报 3）。
  const opts = { limit: limit + (cursor ? 2 : 1) }
  if (prefix) opts.prefix = prefix
  if (cursor) opts.start = cursor
  let m = await storage.list(opts)
  if (cursor) m = new Map([...m].filter(([k]) => String(k) !== cursor))
  const keys = [...m.keys()].map(String)
  const page = keys.slice(0, limit)
  return { page, next: keys.length > page.length ? page[page.length - 1] : null }
}

// 对象总条数：只在第一页给。超过 5 万条不算（省 CPU），回 null —— 客户端只读 keys / entries / next。
async function migrateCount(storage) {
  let cursor = null, n = 0
  for (let i = 0; i < 50; i++) {
    const { page, next } = await migratePage(storage, cursor, BRIDGE_PAGE)
    n += page.length
    if (!next) return n
    cursor = next
  }
  return null
}

async function migrateEntries(storage, keys) {
  const out = []
  for (let i = 0; i < keys.length; i += 128) {
    const chunk = keys.slice(i, i + 128)
    const m = await storage.get(chunk)
    for (const k of chunk) out.push({ key: k, value: m.has(k) ? m.get(k) : null })
  }
  return out
}

async function migrateOwners(storage) {
  const owners = new Set()
  let cursor = null
  for (let i = 0; i < 50; i++) {
    const { page, next } = await migratePage(storage, cursor, BRIDGE_PAGE, 'c:')
    if (!page.length) break
    for (const e of await migrateEntries(storage, page)) {
      const o = e.value && typeof e.value.owner === 'string' ? e.value.owner : ''
      if (o) owners.add(o)
    }
    if (!next) break
    cursor = next
  }
  return [...owners].sort()
}

// 全局索引：code_hash → {owner, share_id}（持久化），兑换失败计数（按来源，持久化）。
// 防爆破只看「谁在失败」：同 IP、同设备各记一条（storage 键 f:ip:<ip> / f:dev:<id>），到 FAIL_MAX 次只限这一个来源；
// 没有「全局失败多了大家一起停」的熔断（以前全局每分钟 600 次失败会停掉所有人的兑换，攻击者造 600 次失败就能让所有人用不了）。
// 80 位口令本身试不出来，限速只是让刷口令的来源变慢；分布式（很多 IP）刷的代价只是中继的请求数，不影响别的来源。
export class ShareCodes {
  constructor(state, env) {
    this.state = state
    this.owners = env.HOSTS
    this.nonces = new Map()
    this.nkeys = null        // 已落盘的来源记录数（懒加载）
  }

  async fetch(req) {
    const u = new URL(req.url)
    if (u.pathname === '/migrate') return migrateDo(this.state.storage, req)   // 迁移桥的 DO 侧（只读 + 只补缺），见 migrateDo
    const p = await req.json()
    if (u.pathname === '/claim') {
      const k = 'c:' + p.code_hash, cur = await this.state.storage.get(k)
      if (cur && (cur.owner !== p.owner || cur.share_id !== p.share_id)) return json({ ok: false })
      if (!cur) await this.state.storage.put(k, { owner: p.owner, share_id: p.share_id })
      return json({ ok: true })
    }
    if (u.pathname !== '/redeem') return err('not_found')
    const t = Date.now()
    if (!seen(this.nonces, p.device + ':' + p.nonce, t)) return err('bad_signature')
    const wait = await this.limited(p, t)
    if (wait) return err('rate_limited', { retry: wait, message: `尝试太频繁，请 ${Math.ceil(wait / 60)} 分钟后再试` })
    // bad_code = 口令形态对不上（旧客户端 / 通道版本不一致），不是试口令，不记失败：计入防爆破只会把整版客户端
    // 10 分钟内推成 rate_limited，让「格式不对」变成「尝试太频繁」，越试越像被限流（台账 #1）。试错计数只留下面的 wrong_code。
    if (!p.code_hash) return err('bad_code')
    const hit = await this.state.storage.get('c:' + p.code_hash)
    if (!hit) { await this.fail(p, t); return err('wrong_code') }
    const r = await this.owners.get(this.owners.idFromName(hit.owner)).fetch(p.peek ? 'https://do/peek' : 'https://do/redeem', {
      method: 'POST', body: JSON.stringify({ ...p, share_id: hit.share_id }),
    })
    if (r.status === 403 && (await r.clone().json().catch(() => ({})))?.error?.code === 'wrong_code') await this.fail(p, t)
    return r
  }

  static keys(p) { return ['f:ip:' + p.ip, 'f:dev:' + p.device] }

  // 返回还要等几秒（0 = 不限）：只看这次请求自己的两个来源（IP、设备）
  async limited(p, t) {
    let wait = 0
    for (const k of ShareCodes.keys(p)) {
      const e = await this.state.storage.get(k)
      if (e && e.u > t) wait = Math.max(wait, Math.ceil((e.u - t) / 1000))
    }
    return wait
  }

  // 记一次失败：记录 {l: 窗口内的失败时间, s: 已被限几次, u: 限到何时, a: 最近一次失败}。到 FAIL_MAX 次就限这个来源：
  // 第一次限到「这 FAIL_MAX 次里最早一次 + FAIL_WIN」（和以前一样）；之后每被限一次翻倍（STRIKE_CAP 封顶）。
  async fail(p, t) {
    if (this.nkeys == null) this.nkeys = (await this.state.storage.list({ prefix: 'f:' })).size
    const puts = {}
    for (const k of ShareCodes.keys(p)) {
      let e = await this.state.storage.get(k)
      if (!e) {
        if (this.nkeys >= FAIL_KEYS_MAX) continue   // 记录满了：新来源先不记（已记的来源照常限）
        e = { l: [], s: 0, u: 0, a: 0 }; this.nkeys++
      }
      if (e.s && t - e.a > STRIKE_RESET) e.s = 0
      e.l = [...e.l.filter((x) => t - x < FAIL_WIN), t]; e.a = t
      if (e.l.length >= FAIL_MAX && !(e.u > t)) {
        e.u = e.s ? t + FAIL_WIN * Math.min(2 ** e.s, STRIKE_CAP) : e.l[0] + FAIL_WIN
        e.s++; e.l = []
      }
      puts[k] = e
    }
    if (Object.keys(puts).length) { await this.state.storage.put(puts); await this.armSweep() }
  }

  async armSweep() {
    if ((await this.state.storage.getAlarm()) == null) await this.state.storage.setAlarm(Date.now() + FAIL_WIN)
  }

  // 清掉过期的来源记录（窗口外、没有被限、也过了加码的记忆期）；还有剩的就再约一次
  async alarm() {
    const t = Date.now(), dead = []
    let left = 0
    for (const [k, e] of await this.state.storage.list({ prefix: 'f:' })) {
      const keep = e.u > t || t - e.a < (e.s ? STRIKE_RESET : FAIL_WIN)
      if (keep) left++; else dead.push(k)
    }
    for (let i = 0; i < dead.length; i += 128) await this.state.storage.delete(dead.slice(i, i + 128))
    this.nkeys = left
    if (left) await this.state.storage.setAlarm(t + FAIL_WIN)
  }
}

// nonce 去重：SKEW*2 内同一个 key 只能用一次。返回 true = 第一次见。
function seen(map, key, t) {
  if (map.size > 20_000) for (const [k, exp] of map) if (exp < t) map.delete(k)
  if ((map.get(key) || 0) > t) return false
  map.set(key, t + SKEW * 2000)
  return true
}

// 用量 {day, today, total}：跨天 today 归零
const fold = (u) => ({ today: u && u.day === today() ? u.today : 0, total: (u && u.total) || 0 })
const add = (u, n) => { const f = fold(u); return { day: today(), today: f.today + n, total: f.total + n } }
const posInt = (x, max = 1e15) => (Number.isFinite(+x) && +x > 0 ? Math.min(Math.floor(+x), max) : undefined)
const STOP = new Set(['canceled', 'owner_timeout', 'revoked', 'kicked', 'invalid_token'])
// share-core 的 limits：daily_tokens / total_tokens / expires_at / max_members / concurrency，null = 不限。
// 方式 mode：quota 按 token 计量；seat（席位，每个成员并发 1）和 unlimited 不判 token，两项恒为 null。
const MODES = ['quota', 'seat', 'unlimited']
function cleanLimits(l, mode) {
  l = l && typeof l === 'object' ? l : {}
  const o = {}
  for (const k of ['daily_tokens', 'total_tokens', 'expires_at', 'max_members']) { const v = posInt(l[k]); if (v !== undefined) o[k] = v }
  if (mode !== 'quota') { delete o.daily_tokens; delete o.total_tokens }
  const c = posInt(l.concurrency, 1000); if (c) o.concurrency = c
  return o
}
// 分享方回的 err.status → 给接收方的错误码
// 兑换方的称呼（USER.md「称呼：」）：分享方的接收方列表里显示，认得出是谁；一行、最多 20 字、去掉控制字符和尖括号
const cleanUser = (v) => (typeof v === 'string' ? v.replace(/[\u0000-\u001f\u007f<>]/g, '').trim().slice(0, 20) : '') || undefined

function ownerCode(status) {
  return { 400: 'bad_request', 401: 'revoked', 403: 'kicked', 410: 'expired', 413: 'too_large', 429: 'owner_limit', 503: 'owner_offline' }[status] || 'owner_error'
}

// 每个分享方一个。存储键：me；host_ts（上次连接签名的 ts，防重放抢连接）；s:<share_id>；
// r:<share_id>:<device_id> → {device_id, member_id, token, kicked, usage, ...}；t:<sha256(token)> → {share_id, device_id}
export class ShareHost {
  constructor(state, env) {
    this.state = state
    this.env = env
    this.jobs = new Map()    // 进行中的请求（只在内存：分享方断线 / DO 回收时一并结束）
    this.asks = new Map()    // 等分享方回 redeem.ok / redeem.err
    this.nonces = new Map()
    this.lastRx = 0
    this._waiters = []   // 分享方断线时排队的请求，等分享方重连
    this._accounting = 0     // 正在写盘记账的请求数（rebase 要等它们写完）
    this._usageCache = new Map()  // share_id → {day, today, total}：内存里的用量，和 storage 同步但不等写入
    this.queues = new Map()  // share_id → Map(票据 → 上次来的毫秒)：并发满时在等的接收方，空出来按先来后到放行
    this.boot = Date.now()
    this.offlineAt = null    // 分享方断线的时刻（同步存 offline_at，DO 被回收后还认得）；在线时为 null
    // 分享方发 {"t":"ping"}，自动回 {"t":"pong"}（不唤醒 DO）；中继发的 ping 由分享方在 webSocketMessage 回 pong
    state.setWebSocketAutoResponse(new WebSocketRequestResponsePair('{"t": "ping"}', '{"t":"pong"}'))
  }

  // 只算 OPEN 的：正在关的旧连接不算在线。半开连接在用到时判死：分享方每 5s 发 ping（运行时自动回、不唤醒 DO），
  // 最近一次自动回复和收到的帧都超过 HB_DEAD 就断开。中继不能自己定时发 ping 或挂 setInterval：DO 有活跃计时器就不休眠，
  // 每个在线分享方按全天计时，几个分享方就能耗尽免费档每日 13,000 GB·s（账户级，主中继 DO 一起 1101）。
  ws() {
    const w = this.state.getWebSockets('host').find((x) => x.readyState === 1)
    if (!w) return undefined
    const auto = this.state.getWebSocketAutoResponseTimestamp(w)
    const last = Math.max(auto ? auto.getTime() : 0, this.lastRx, (w.deserializeAttachment() || {}).rx || 0)  // 内存的 lastRx 休眠后清零，attachment 不会
    if (last && Date.now() - last > HB_DEAD) {
      try { w.close(1011, 'heartbeat timeout') } catch {}
      this.gone(w, last)  // 离线从最后收到帧算起，这时来的请求不再白等重连
      return undefined
    }
    return w
  }
  send(o, ws = this.ws()) { try { ws && ws.send(JSON.stringify(o)); return !!ws } catch { return false } }
  async me() { return (this._me ||= await this.state.storage.get('me')) }
  expired(s) { return s.limits.expires_at && now() >= s.limits.expires_at }
  rid() { return hex(crypto.getRandomValues(new Uint8Array(8))) }

  async fetch(req) {
    const op = new URL(req.url).pathname.slice(1)
    if (op === 'migrate') return migrateDo(this.state.storage, req)   // 迁移桥的 DO 侧（只读 + 只补缺），见 migrateDo
    if (op === 'host') return this.hostConnect(req)
    if (op === 'redeem') return this.redeem(await req.json())
    if (op === 'peek') return this.redeem(await req.json(), true)
    const dev = req.headers.get('x-v-device')
    if (!seen(this.nonces, dev + ':' + req.headers.get('x-v-nonce'), Date.now())) return err('bad_signature')
    const th = req.headers.get('x-v-token'), t = await this.state.storage.get('t:' + th)
    if (!t || t.device_id !== dev) return err('invalid_token')
    const s = await this.state.storage.get('s:' + t.share_id), r = await this.state.storage.get(`r:${t.share_id}:${dev}`)
    if (!s || !r || r.token !== th) return err('invalid_token')
    if (s.revoked) return err('revoked')
    if (r.kicked) return err('kicked')
    if (s.scope === 'direct' && !s.allow.includes(dev)) return err('kicked')
    if (this.expired(s)) return err('expired')
    if (op === 'chat') return this.chat(s, r, new Uint8Array(await req.arrayBuffer()), req.headers.get('x-v-queue'), req.headers.get('x-v-req'))
    if (op === 'cancel') {
      // 接收方不等了（首字超时 / 用户停下）：这边收不到它断开（还没回头时没有写可失败），由它明说；按 canceled 收尾，分享方随之停
      const rq = req.headers.get('x-v-req')
      if (rq) this.abortWhere((j) => j.req === rq && j.share_id === s.share_id && j.device_id === dev, 'canceled')
      return json({})
    }
    if (op === 'models') return json({ object: 'list', data: [{ id: 'familiar-share', object: 'model', owned_by: 'familiar-share' }] })
    if (op === 'quota') return json({ share_id: s.share_id, label: s.label || '', limits: s.limits, usage: this._usage(s), device_usage: fold(r.usage), owner_online: !!this.ws(), revoked: false })
    if (op === 'leave') {
      // 朋友删掉共享来源：名额放出来，并转告分享方标「已退出」（分享方不在线时，下次连上 sync 后补发）
      this.abortWhere((j) => j.share_id === s.share_id && j.device_id === dev, 'invalid_token')
      r.token = ''; r.left = now()
      await this.state.storage.put(`r:${s.share_id}:${dev}`, r)
      await this.state.storage.delete('t:' + th)
      this.send({ t: 'member.leave', share_id: s.share_id, member_id: r.member_id })
      return json({})
    }
    return err('not_found')
  }

  async hostConnect(req) {
    if (req.headers.get('upgrade') !== 'websocket') return new Response('expected websocket', { status: 426 })
    const id = req.headers.get('x-v-host'), ts = Number(req.headers.get('x-v-ts')), sig = req.headers.get('x-v-sig')
    // 同一个签名只能连一次，ts 不能比上次连接的旧：抓到连接地址的人没法拿它顶掉分享方
    if (ts < ((await this.state.storage.get('host_ts')) || 0) || !seen(this.nonces, 'host:' + sig, Date.now())) return err('bad_signature', { status: 403 })
    this._connecting = true  // 到把排队的请求交给新连接为止：这期间来等的直接排队（不按断线时长判离线）
    await this.state.storage.put({ host_ts: ts, me: id }); this._me = id
    this.offlineAt = null; await this.state.storage.delete('offline_at')
    for (const old of this.state.getWebSockets('host')) { try { old.close(1012, 'replaced') } catch {} ; this.detach(old) }
    const [a, b] = Object.values(new WebSocketPair())
    this.lastRx = Date.now()
    for (const w of this._waiters) w.resolve(b)  // 排队的请求现在能转发了
    this._waiters = []; this._connecting = false
    this.state.acceptWebSocket(b, ['host'])
    b.serializeAttachment({ rx: this.lastRx })
    return new Response(null, { status: 101, webSocket: a })
  }

  async webSocketClose(ws) {
    try { ws.close(1000, 'bye') } catch {}  // 回 close 帧：不回的话分享方那边的 close() 要等满自己的超时（aiohttp 10s）才能重连
    this.gone(ws)
  }
  async webSocketError(ws) { this.gone(ws) }
  gone(ws, at = Date.now()) {
    if (!this.ws() && !this._connecting) {  // 被新连接顶掉的旧连接关掉时不算离线
      if (this.offlineAt == null) { this.offlineAt = at; this.state.storage.put('offline_at', at).catch(() => {}) }
    }
    this.detach(ws)
    for (const [id, a] of this.asks) if (a.ws === ws) { this.asks.delete(id); a.resolve({ t: 'redeem.err', status: 503 }) }
  }

  // 分享方 → 中继：sync / usage / share.put / share.revoke / member.kick / ping；redeem.ok / redeem.err；chunk / end / err
  async webSocketMessage(ws, raw) {
    this.lastRx = Date.now()
    try { ws.serializeAttachment({ rx: this.lastRx }) } catch {}
    if (typeof raw !== 'string' || raw.length > MAX_BODY) return
    let f
    try { f = JSON.parse(raw) } catch { return }
    if (!f || typeof f !== 'object') return
    const t = f.t
    if (t === 'ping') return this.send({ t: 'ping' }, ws)
    if (t === 'redeem.ok' || t === 'redeem.err') {
      const a = this.asks.get(f.id)
      if (a && a.ws === ws) { this.asks.delete(f.id); clearTimeout(a.timer); a.resolve(f) }
      else if (t === 'redeem.ok') this.send({ t: 'redeem.cancel', id: f.id }, ws)  // 超时后才到：朋友那边已经报错了，让分享方撤掉刚建的成员
      return
    }
    if (t === 'chunk' || t === 'end' || t === 'err') return this.onReply(ws, f)
    if (t === 'sync') {
      // 0 = 分享方的模型只能同时处理 1 个、先留给自己（不分），和 null（不限）分开存；以前 0 被当成不限，朋友的请求照样转过去
      const raw = f.host && f.host.max_shared_concurrency
      const cap = raw === 0 || raw === '0' ? 0 : (posInt(raw, 1000) ?? null)
      await this.state.storage.put('host', { max_shared_concurrency: cap }); this._host = { max_shared_concurrency: cap }
      const live = new Set()
      for (const sh of Array.isArray(f.shares) ? f.shares : []) if (await this.put(sh)) live.add(sh.share_id)
      for (const s of (await this.state.storage.list({ prefix: 's:' })).values()) if (!live.has(s.share_id) && !s.revoked) await this.revoke(s.share_id)
      for (const sh of Array.isArray(f.shares) ? f.shares : []) if (live.has(sh.share_id) && sh.usage && typeof sh.usage === 'object') await this.rebase([{ ...sh.usage, share_id: sh.share_id }], ws)
      for (const id of live) {  // 分享方不在线时退出的朋友：补发一次（分享方按 member_id 去重）
        for (const r of (await this.state.storage.list({ prefix: `r:${id}:` })).values()) if (r.left && !r.kicked) this.send({ t: 'member.leave', share_id: id, member_id: r.member_id }, ws)
      }
      return
    }
    if (t === 'usage') return this.rebase(f.shares, ws)  // 分享方周期性发来的用量快照（校正中继的计数）
    if (t === 'share.put') return void (await this.put(f.share))
    if (t === 'share.revoke') return this.revoke(String(f.share_id || ''))
    if (t === 'member.kick') return this.kick(String(f.share_id || ''), [String(f.member_id || '')])
  }

  // 新建或更新 share 镜像；分享方是权威，曾撤销又出现在 sync 里就恢复。返回是否收下。
  async put(sh) {
    if (!sh || typeof sh.share_id !== 'string' || !/^[\w-]{1,64}$/.test(sh.share_id) || !/^[0-9a-f]{64}$/.test(sh.code_hash || '')) return false
    const k = 's:' + sh.share_id
    let s = await this.state.storage.get(k)
    if (!s || s.code_hash !== sh.code_hash) {
      const r = await this.env.CODES.get(this.env.CODES.idFromName('global')).fetch('https://do/claim', {
        method: 'POST', body: JSON.stringify({ code_hash: sh.code_hash, owner: await this.me(), share_id: sh.share_id }),
      })
      if (!(await r.json()).ok) return false // 口令哈希撞上别人的（实际不会发生），不收
      s = { share_id: sh.share_id, created_at: now(), usage: (s && s.usage) || null }
    }
    const mode = MODES.includes(sh.mode) ? sh.mode : 'quota'
    const scope = sh.scope === 'direct' ? 'direct' : 'public'
    const allow = scope === 'direct' && Array.isArray(sh.allow) ? [...new Set(sh.allow.filter((x) => DEV.test(x)))].slice(0, 50) : []
    Object.assign(s, { code_hash: sh.code_hash, label: String(sh.label || '').slice(0, 60),
      mode, scope, allow, limits: cleanLimits(sh.limits, mode), revoked: false })
    await this.state.storage.put(k, s)
    if (s.usage) this._usageCache.set(s.share_id, s.usage)  // seed cache
    // 指定的人：名单里去掉的设备立刻停掉进行中的请求（token 在 fetch 里按名单判失效，名单加回来就能接着用）
    if (scope === 'direct') this.abortWhere((j) => j.share_id === s.share_id && !allow.includes(j.device_id), 'invalid_token')
    if (Array.isArray(sh.kicked) && sh.kicked.length) await this.kick(s.share_id, sh.kicked.map(String))
    return true
  }

  async revoke(share_id) {
    const s = await this.state.storage.get('s:' + share_id)
    if (!s || s.revoked) return
    s.revoked = true; await this.state.storage.put('s:' + share_id, s)
    this.abortWhere((j) => j.share_id === share_id, 'revoked')  // token 记录留着：之后再请求看到 revoked 而不是 invalid_token（重新输口令没用）
  }

  // 分享方按 member_id 踢；中继按 device_id 记，扫一遍这个 share 的兑换记录对上
  async kick(share_id, member_ids) {
    const want = new Set(member_ids)
    for (const [k, r] of await this.state.storage.list({ prefix: `r:${share_id}:` })) {
      if (!want.has(r.member_id) || r.kicked) continue
      r.kicked = true
      await this.state.storage.put(k, r) // token 记录留着：被踢的人再请求能看到 kicked 而不是 invalid_token
      this.abortWhere((j) => j.share_id === share_id && j.device_id === r.device_id, 'kicked')
    }
  }

  // 问分享方 Core：回 redeem.ok / redeem.err 帧
  ask(frame, ws) {
    return new Promise((resolve) => {
      const a = { ws, resolve, timer: setTimeout(() => {
        this.asks.delete(frame.id)
        this.send({ t: 'redeem.cancel', id: frame.id }, ws)  // 分享方可能已经建了成员：撤掉，不留占名额的空成员
        resolve({ t: 'redeem.err', status: 504 })
      }, ASK_TIMEOUT) }
      this.asks.set(frame.id, a)
      if (!this.send(frame, ws)) { clearTimeout(a.timer); this.asks.delete(frame.id); resolve({ t: 'redeem.err', status: 503 }) }
    })
  }

  // 由 ShareCodes 转来：{share_id, device, code_hash}。中继先判撤销 / 过期 / 名单 / 被踢 / 人数，再问分享方。
  // peek = 兑换前确认：同样的判断走完就回分享信息，不问分享方、不建记录、不发 token（已有的 token 照常能用）。
  async redeem(p, peek = false) {
    const sk = 's:' + p.share_id, s = await this.state.storage.get(sk)
    if (!s || s.code_hash !== p.code_hash) return err('wrong_code')
    if (s.revoked) return err('revoked', { status: 410 })
    if (this.expired(s)) return err('expired')
    if (s.scope === 'direct' && !s.allow.includes(p.device)) return err('wrong_code') // 不透露分享存在；ShareCodes 照样计失败次数
    const k = `r:${s.share_id}:${p.device}`
    let r = await this.state.storage.get(k)
    if (r && r.kicked) return err('kicked', { status: 403 })
    if ((!r || r.left) && s.limits.max_members) {  // 退出过的人回来要重新占一个名额
      const n = [...(await this.state.storage.list({ prefix: `r:${s.share_id}:` })).values()].filter((x) => !x.kicked && !x.left).length
      if (n >= s.limits.max_members) return err('redeemers_full')
    }
    let ws = this.ws()
    if (!ws) ws = await this.waitForHost()
    if (!ws) return err('owner_offline')
    if (peek) return json({ share_id: s.share_id, label: s.label || '', mode: s.mode, limits: s.limits, usage: this._usage(s), owner_online: true, joined: !!(r && r.token) })
    // 兑换不需要分享方审批（用户 11-06 定：要停就撤销口令），分享方立即回 ok / err
    const f = await this.ask({ t: 'redeem', id: this.rid(), share_id: s.share_id, device_id: p.device, ...(p.user ? { user: p.user } : {}) }, ws)
    if (f.t !== 'redeem.ok' || typeof f.member_id !== 'string' || !f.member_id) {
      const st = Number(f.status) || 502
      const code = st === 401 ? 'revoked' : st === 504 ? 'owner_timeout' : st === 429 ? 'redeemers_full' : ownerCode(st)
      if (code === 'kicked' && r) { r.kicked = true; await this.state.storage.put(k, r) }
      return err(code, { status: { revoked: 410, kicked: 403 }[code], message: String(f.error || '').slice(0, 200) })
    }
    const raw = crypto.getRandomValues(new Uint8Array(32))
    const token = `pst_${await this.me()}_${hex(raw)}`, th = await sha256hex(token)
    if (r && r.token) await this.state.storage.delete('t:' + r.token)
    r = { ...(r || { device_id: p.device, redeemed_at: now(), usage: null, last_used_at: 0 }), member_id: f.member_id, token: th, left: 0 }
    await this.state.storage.put({ [k]: r, ['t:' + th]: { share_id: s.share_id, device_id: p.device } })
    return json({ token, share_id: s.share_id, label: s.label || '', limits: s.limits, usage: fold(s.usage), owner_online: true })
  }

  _usage(s) {
    const c = this._usageCache.get(s.share_id)
    return c ? fold(c) : fold(s.usage)
  }

  async chat(s, r, body, ticket, req) {
    let b
    try { b = JSON.parse(dec.decode(body)) } catch { return err('bad_request') }
    if (!b || typeof b !== 'object' || !Array.isArray(b.messages) || !b.messages.length) return err('bad_request')
    const L = s.limits, su = this._usage(s), left = []
    if (L.total_tokens) { if (su.total >= L.total_tokens) return err('total_limit'); left.push(L.total_tokens - su.total) }
    if (L.daily_tokens) { if (su.today >= L.daily_tokens) return err('daily_limit'); left.push(L.daily_tokens - su.today) }
    const mine = [...this.jobs.values()].filter((j) => j.share_id === s.share_id)
    if (s.mode === 'seat' && mine.some((j) => j.device_id === r.device_id)) return err('busy', { message: '你的席位正在用，等这次回复完再发' })
    const hostCap = ((this._host ||= (await this.state.storage.get('host')) || {})).max_shared_concurrency
    if (hostCap === 0) return err('owner_limit', { message: '分享方的模型同时只能处理 1 个请求，现在先留给分享方自己用，暂时分不出来' })
    if (hostCap) {  // 分享方所有分享合计满了：同样排队给位次（产品定义「满了就排队、显示排在第几」），没带票据的旧接收方照旧直接回忙
      const ahead = this.admit('*host', ticket, hostCap - this.jobs.size)
      if (ahead >= 0) return ticket ? err('busy', { ahead, retry: 1 }) : err('busy', { message: '分享方的模型正忙，请稍后再试' })
    }
    if (L.concurrency) {
      const ahead = this.admit(s.share_id, ticket, L.concurrency - mine.length)
      if (ahead >= 0) return ticket ? err('busy', { ahead, retry: 1 }) : err('busy')
    }
    let ws = this.ws()
    if (!ws) ws = await this.waitForHost()
    if (!ws) return err('owner_offline')
    const stream = !!b.stream
    // 只转分享方认的字段（share-core forward.clean_body）；模型由分享方定
    const out = { messages: b.messages }
    for (const k of ['tools', 'tool_choice', 'temperature', 'response_format']) if (b[k] != null) out[k] = b[k]
    // 接收方这次请求的档位（当面 / 交办 / 定时 / 后台）：分享方的模型门按它和自己的请求同档排（docs/design/run-center.md）
    if (['user', 'delegated', 'scheduled', 'background'].includes(b.pam_tier)) out.pam_tier = b.pam_tier
    // 额度硬上限（S11）：在跑的请求按「输入估算 + max_tokens」占着额度，新请求只能用剩下的；记账也不超过占的（finish）
    const want = posInt(b.max_tokens ?? b.max_completion_tokens)
    let hold = 0
    if (left.length) {
      const room = Math.min(...left) - mine.reduce((a, j) => a + (j.hold || 0), 0), est = Math.ceil(body.length / 4)
      if (est + MIN_REPLY > room) return err('owner_limit', { reason: 'owner_quota_short', message: `剩余额度不够这次请求（还剩约 ${Math.max(0, room)} 额度，这次约要 ${est + MIN_REPLY}）` })
      out.max_tokens = Math.min(want || REPLY_HOLD, room - est)
      hold = est + out.max_tokens
    } else if (want) out.max_tokens = want

    const id = this.rid()
    const { readable, writable } = new TransformStream()
    const job = {
      id, req: req || null, ws, share_id: s.share_id, device_id: r.device_id, stream, writer: writable.getWriter(), headed: false, done: false,
      inBytes: body.length, outBytes: 0, created: now(), content: '', tools: [], finish: null, cid: 'chatcmpl-' + id, model: 'familiar-share', hold,
    }
    const head = new Promise((res) => { job.resolve = res })
    job.timer = setTimeout(() => this.finish(job, { code: 'owner_timeout' }), HEAD_TIMEOUT)
    job.cap = setTimeout(() => this.finish(job, { code: 'owner_timeout' }), JOB_MAX)
    this.jobs.set(id, job)
    job.frame = { t: 'req', share_id: s.share_id, member_id: r.member_id, body: out }
    job.retries = 0
    if (!this.send({ ...job.frame, id }, ws)) this.detach(ws)
    const h = await head
    if (h instanceof Response) return h
    return new Response(readable, { status: 200, headers: { 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-cache' } })
  }

  sse(job, o) {
    const d = typeof o === 'string' ? o : JSON.stringify(o)
    job.outBytes += d.length
    job.writer.write(enc.encode(`data: ${d}\n\n`)).catch(() => this.finish(job, { code: 'canceled' }))
  }

  onReply(ws, f) {
    const job = this.jobs.get(f.id)
    if (!job || job.ws !== ws) { if (f.t === 'chunk') this.send({ t: 'cancel', id: f.id }, ws); return }
    if (f.t === 'end') return this.finish(job, { usage: f.usage })
    if (f.t === 'err') {
      const st = Number(f.status) || 502
      return this.finish(job, { code: ownerCode(st), message: String(f.error || '').slice(0, 300), reason: OWNER_REASONS.has(f.code) ? f.code : undefined })
    }
    const c = f.data && typeof f.data === 'object' ? f.data : null
    if (!c) return
    job.gotData = true  // 已经开始出字：之后断线不再重发
    clearTimeout(job.timer)
    if (c.id) job.cid = c.id
    if (c.model) job.model = c.model
    if (job.stream) {
      if (!job.headed) { job.headed = true; job.resolve({ status: 200 }) }
      return this.sse(job, c)
    }
    // 非流式：攒起来，end 时拼成 chat.completion
    const ch = (c.choices || [])[0] || {}, d = ch.delta || {}
    if (typeof d.content === 'string') { job.content += d.content; job.outBytes += d.content.length }
    if (Array.isArray(d.tool_calls)) for (const tc of d.tool_calls) job.tools[tc.index ?? job.tools.length] = { id: tc.id, type: 'function', function: tc.function }
    if (ch.finish_reason) job.finish = ch.finish_reason
  }

  // 结束一个请求：没开始回就给错误响应，流式已开始就在流里写错误再关；然后记账。可重入。
  async finish(job, { code, message, usage, reason } = {}) {
    if (job.done) return
    job.done = true; clearTimeout(job.timer); clearTimeout(job.cap); this.jobs.delete(job.id)
    if (STOP.has(code)) this.send({ t: 'cancel', id: job.id }, job.ws) // 中继这边喊停的，让分享方别再生成
    const u = usage && Number(usage.total_tokens) > 0 ? usage : null
    if (job.stream && job.headed) {
      if (code && code !== 'canceled') this.sse(job, { error: { code, message: message || (MSG[code] || [])[1] || '分享方出错了', type: 'familiar_share', ...(reason ? { reason } : {}) } })
      else if (!code) {
        if (u) this.sse(job, { id: job.cid, object: 'chat.completion.chunk', created: job.created, model: job.model, choices: [], usage: u })
        this.sse(job, '[DONE]')
      }
      job.writer.close().catch(() => {}) // 不等：接收方不读时不能卡住记账
    } else {
      job.writer.abort().catch(() => {})
      if (code) job.resolve(err(code, { message, reason }))
      else {
        const msg = { role: 'assistant', content: job.content || null }
        if (job.tools.length) msg.tool_calls = job.tools.filter(Boolean)
        job.resolve(json({ id: job.cid, object: 'chat.completion', created: job.created, model: job.model,
          choices: [{ index: 0, message: msg, finish_reason: job.finish || 'stop' }], usage: u || undefined }))
      }
    }
    let n = u ? Math.floor(u.total_tokens) : (job.outBytes ? Math.ceil(job.inBytes / 3) + Math.ceil(job.outBytes / 3) : 0)
    if (job.hold) n = Math.min(n, job.hold)
    if (n) await this.account(job, n)
  }

  async account(job, n) {
    // 先在内存里加，下一个请求的限额检查立刻能看到
    const prev = this._usageCache.get(job.share_id) || { day: today(), today: 0, total: 0 }
    this._usageCache.set(job.share_id, add(prev, n))
    this._accounting++   // 写盘期间不做用量校正（rebase），免得校正被这次写盘盖掉
    try {
      const sk = 's:' + job.share_id, rk = `r:${job.share_id}:${job.device_id}`
      const s = await this.state.storage.get(sk), r = await this.state.storage.get(rk)
      if (!s) return
      s.usage = add(s.usage, n)
      const puts = { [sk]: s }
      if (r) { r.usage = add(r.usage, n); r.last_used_at = now(); puts[rk] = r }
      await this.state.storage.put(puts)
    } finally { this._accounting-- }
  }

  // 用量对账（以分享方为准）：分享方 sync / usage 帧带来它那边的用量（真实的上游用量记在它那里），
  // 中继自己的计数在请求被取消 / 分享方出错（中继只能按字节估）、分享方重装或换电脑之后会和它不一样。
  // 不一样就按分享方校正（整份分享 + 每个兑换人），并回一帧 usage.diff 告诉分享方差了多少；一样就什么都不做。
  // 这份分享有请求在跑（还没结算）或正在写盘时跳过，下一次再校正。老分享方不带 usage 字段 = 不校正。
  async rebase(list, ws) {
    const nz = (x) => (Number.isFinite(+x) && +x >= 0 ? Math.min(Math.floor(+x), 1e15) : null)
    for (const u of Array.isArray(list) ? list : []) {
      if (!u || typeof u !== 'object' || typeof u.share_id !== 'string') continue
      const id = u.share_id, sk = 's:' + id
      const s = await this.state.storage.get(sk)
      if (!s) continue
      const host = { today: u.day === today() ? nz(u.today) : 0, total: nz(u.total) }
      if (host.today == null || host.total == null) continue
      if (this._accounting || [...this.jobs.values()].some((j) => j.share_id === id)) continue
      const cur = this._usage(s)
      const members = u.members && typeof u.members === 'object' ? Object.entries(u.members).slice(0, 100) : []
      const puts = {}
      for (const [k, r] of await this.state.storage.list({ prefix: `r:${id}:` })) {
        const m = members.find(([mid]) => mid === r.member_id)
        if (!m || !m[1] || typeof m[1] !== 'object') continue
        const mine = { today: u.day === today() ? nz(m[1].today) : 0, total: nz(m[1].total) }
        if (mine.today == null || mine.total == null) continue
        const was = fold(r.usage)
        if (was.today !== mine.today || was.total !== mine.total) { r.usage = { day: today(), ...mine }; puts[k] = r }
      }
      if (cur.today === host.today && cur.total === host.total && !Object.keys(puts).length) continue
      if (this._accounting || [...this.jobs.values()].some((j) => j.share_id === id)) continue  // 上面读盘期间来了新请求
      s.usage = { day: today(), ...host }
      s.recon = { at: now(), relay: cur, host }
      puts[sk] = s
      this._usageCache.set(id, s.usage)
      await this.state.storage.put(puts)
      if (cur.today !== host.today || cur.total !== host.total) this.send({ t: 'usage.diff', share_id: id, relay: cur, host }, ws)
    }
  }

  abortWhere(pred, code) { for (const j of [...this.jobs.values()]) if (pred(j)) this.finish(j, { code }) }

  // 分享方连接没了：还没出字的请求等它重连后重发一次（换新 id，旧连接迟到的 chunk 按 id 对不上直接丢），出过字的或已重发过的带错误结束
  detach(ws) {
    for (const j of [...this.jobs.values()]) {
      if (j.ws !== ws || j.done) continue
      if (!j.gotData && j.retries < RESEND_MAX) this.resend(j)
      else this.finish(j, { code: 'owner_offline' })
    }
  }

  async resend(j) {
    j.ws = null; j.retries++
    const ws = await this.waitForHost()
    if (j.done) return
    if (!ws) return this.finish(j, { code: 'owner_offline' })
    this.jobs.delete(j.id); j.id = this.rid(); this.jobs.set(j.id, j); j.ws = ws
    clearTimeout(j.timer); j.timer = setTimeout(() => this.finish(j, { code: 'owner_timeout' }), HEAD_TIMEOUT)
    if (!this.send({ ...j.frame, id: j.id }, ws)) this.finish(j, { code: 'owner_offline' })
  }

  // 并发满时排队：同一张票据每次重试刷新时间，前面在等的都还在时不让后来的插队。能进回 -1，否则回前面还有几个在等。
  // 没带票据的请求（旧接收方）不进队，只在空位多于排队人数时能进。
  admit(share_id, ticket, free) {
    const q = this.queues.get(share_id) || new Map(), t = Date.now()
    for (const [k, at] of q) if (t - at > QUEUE_IDLE) q.delete(k)
    const order = [...q.keys()], at = ticket && q.has(ticket) ? order.indexOf(ticket) : order.length
    if (free > at) q.delete(ticket)
    else if (ticket) q.set(ticket, t)
    if (q.size) this.queues.set(share_id, q); else this.queues.delete(share_id)
    return free > at ? -1 : at
  }

  // 分享方断线时排队等重连：从断线那一刻起最多 HOST_GRACE 毫秒（断了很久的直接回 null，不让每个请求都白等）
  async waitForHost() {
    if (this.ws()) return this.ws()
    if (this.offlineAt == null && !this._connecting) {
      this.offlineAt = (await this.state.storage.get('offline_at')) ?? this.boot
      if (this.ws()) return this.ws()
    }
    const left = this._connecting ? HOST_GRACE : HOST_GRACE - (Date.now() - (this.offlineAt ?? this.boot))
    if (left <= 0) return null
    return new Promise((resolve) => {
      const resolve0 = resolve
      const timer = setTimeout(() => { resolve0(null); this._waiters = this._waiters.filter((w) => w.resolve !== resolve0) }, left)
      this._waiters.push({ resolve: (w) => { clearTimeout(timer); resolve0(w) }, timer })
    })
  }
}
