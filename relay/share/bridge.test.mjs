// 干什么：验 relay/share/worker.js 里的迁移桥（端点约定 = migrate_do.mjs 头的 BRIDGE_CONTRACT，顺序见 MIGRATION.md §2）：
//         (a) 没设 MIGRATE_TOKEN → 四个端点全 404（默认部署没有这个面，且一个 DO 都不碰）；
//         (b) token 不对 / 没带 → 401；
//         (c) 类名白名单外 → 404（只认 ShareHost / ShareCodes），方法不对也 404；
//         (d) dump 分页：每页 ≤1000，按 next 拼起来是全量，第一页给 total；
//         (e) restore 只补缺：目标已有的同 key 不被覆盖，written / skipped 对得上；
//         (f) restore 没有删除语义：多带的 delete / overwrite / force 之类字段被忽略，一条 key 都不删；
//         (g) 审计日志每条桥调用一行、鉴权失败一行 deny，都不出现 token、key、value。
//         假 DO = 一个对象一张内存 Map + 真的 ShareHost / ShareCodes 实例（DO 侧的 migrate 分支也一起跑到）。
// 跑：node --test relay/share/bridge.test.mjs（node ≥ 22）
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, writeFileSync, mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, dirname } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { makeBridge } from './migrate_do.mjs'   // 客户端自己的请求构造：路径 / 方法 / 体 / 响应字段都按它来对

globalThis.WebSocketRequestResponsePair = class { constructor(a, b) { this.a = a; this.b = b } }
// worker.js 是 Cloudflare 的 ES module（relay/share 没有 package.json 的 type）：拷成 .mjs 再 import，与 node 版本无关
// （cors.test.mjs / ratelimit.test.mjs 用同一个办法）。codes.generated.js 也必须同目录，worker.js 要 import 它。
const here = dirname(fileURLToPath(import.meta.url))
const tmp = mkdtempSync(join(tmpdir(), 'share-bridge-'))
writeFileSync(join(tmp, 'worker.mjs'), readFileSync(join(here, 'worker.js')))
writeFileSync(join(tmp, 'codes.generated.js'), readFileSync(join(here, 'codes.generated.js')))
const worker = (await import(pathToFileURL(join(tmp, 'worker.mjs')).href)).default
const { ShareHost, ShareCodes } = await import(pathToFileURL(join(tmp, 'worker.mjs')).href)

const TOKEN = 'bridge-token-9f3a7c'
const ACC = 'acc-stub'
const SCRIPT = 'familiar-share'
const HOST = 'aaaaaaaaaaaaaaaa'

// ---- 假 Durable Object：一个对象一块盘（get / put / delete / list），和 ratelimit.test.mjs 的一致 ----
const byBytes = (a, b) => Buffer.compare(Buffer.from(a, 'utf8'), Buffer.from(b, 'utf8'))

function fakeStorage(map) {
  let alarm = null
  return {
    async get(k) {
      if (Array.isArray(k)) return new Map(k.filter((x) => map.has(x)).map((x) => [x, structuredClone(map.get(x))]))
      return map.has(k) ? structuredClone(map.get(k)) : undefined
    },
    async put(a, b) {
      if (typeof a === 'string') map.set(a, structuredClone(b))
      else for (const [k, v] of Object.entries(a)) map.set(k, structuredClone(v))
    },
    async delete(k) { for (const x of Array.isArray(k) ? k : [k]) map.delete(x) },
    // 与真 DO 一致：按 **UTF-8 字节序** 升序（不是 JS 的 UTF-16 码元序）、prefix 过滤、start 含、limit 截断
    async list({ prefix = '', start = '', limit = 1000 } = {}) {
      const out = new Map()
      for (const k of [...map.keys()].sort(byBytes)) {
        if (!k.startsWith(prefix) || byBytes(k, start) < 0) continue
        out.set(k, structuredClone(map.get(k)))
        if (out.size >= limit) break
      }
      return out
    },
    async getAlarm() { return alarm },
    async setAlarm(t) { alarm = t },
  }
}

// 一个「脚本」= 一张表：`<Class>/<name>` → Map。同一个 Map 反复喂给真 DO 类 = 同一个 DO 的同一块盘。
function makeSide({ token = TOKEN } = {}) {
  const tables = new Map()
  const table = (cls, name) => {
    const id = `${cls}/${name}`
    if (!tables.has(id)) tables.set(id, new Map())
    return tables.get(id)
  }
  const env = token === null ? {} : { MIGRATE_TOKEN: token }
  const ns = (cls) => ({
    idFromName: (name) => name,
    get: (name) => ({
      fetch: (req) => {
        const state = { storage: fakeStorage(table(cls, name)), setWebSocketAutoResponse() {}, getWebSockets: () => [], acceptWebSocket() {} }
        const inst = cls === 'ShareHost' ? new ShareHost(state, env) : new ShareCodes(state, env)
        return inst.fetch(req)
      },
    }),
  })
  env.HOSTS = ns('ShareHost')
  env.CODES = ns('ShareCodes')
  return { env, tables, table }
}

const bridgeUrl = (tail) => `https://share.test/accounts/${ACC}/workers/scripts/${SCRIPT}/do/${tail}`
function call(env, tail, { method = 'GET', token = TOKEN, body, headers = {} } = {}) {
  const h = { ...headers }
  if (token !== null) h.authorization = `Bearer ${token}`
  if (body !== undefined) h['content-type'] = 'application/json'
  return worker.fetch(new Request(bridgeUrl(tail), { method, headers: h, body: body === undefined ? undefined : JSON.stringify(body) }), env)
}

// ---------- (a) 默认关 ----------

test('没设 MIGRATE_TOKEN：四个端点全部 404，且一个 DO 都不碰', async () => {
  const side = makeSide({ token: null })
  const four = [
    ['ShareHost', 'GET'],
    [`ShareHost/${HOST}/keys`, 'GET'],
    [`ShareHost/${HOST}/dump`, 'GET'],
    [`ShareHost/${HOST}/restore`, 'POST'],
  ]
  for (const [tail, method] of four) {
    const r = await call(side.env, tail, { method, body: method === 'POST' ? { entries: [] } : undefined })
    assert.equal(r.status, 404, tail)
    assert.equal((await r.json()).error.code, 'not_found', tail)
  }
  assert.equal(side.tables.size, 0, '404 时不许转发到任何 DO')
})

// ---------- (b) 鉴权 ----------

test('token 不对 / 没带：401；对了才放行（同一份数据）', async () => {
  const side = makeSide()
  side.table('ShareHost', HOST).set('me', HOST)
  for (const token of ['wrong', '', null]) {
    const r = await call(side.env, `ShareHost/${HOST}/keys`, { token })
    assert.equal(r.status, 401, `token=${JSON.stringify(token)}`)
    assert.equal((await r.json()).error.code, 'bridge_unauthorized')
  }
  const ok = await call(side.env, `ShareHost/${HOST}/keys`)
  assert.equal(ok.status, 200)
  const j = await ok.json()
  assert.equal(j.ok, true)
  assert.deepEqual(j.keys, ['me'])
})

// ---------- (c) 白名单 ----------

test('类名白名单：ShareOwner / 大小写不对全 404；方法不对也 404，不落到 DO', async () => {
  const side = makeSide()
  for (const tail of ['ShareOwner', 'ShareOwner/x/keys', 'sharehost', 'ShareHost/../etc']) {
    const r = await call(side.env, tail)
    assert.equal(r.status, 404, tail)
  }
  // 对象名形状不对（ShareHost 只认 16 位 base32；ShareCodes 只认 global）
  for (const tail of ['ShareHost/nope/keys', `ShareCodes/${HOST}/dump`]) {
    assert.equal((await call(side.env, tail)).status, 404, tail)
  }
  // 方法不对：keys / dump 只接受 GET，restore 只接受 POST
  assert.equal((await call(side.env, `ShareHost/${HOST}/keys`, { method: 'POST', body: {} })).status, 404)
  assert.equal((await call(side.env, `ShareHost/${HOST}/restore`, { method: 'GET' })).status, 404)
  assert.equal(side.tables.size, 0, '被白名单挡下的请求不许碰 DO')
})

test(`GET /do/<Class>：ShareCodes 固定 global；ShareHost 的对象名从索引 c:* 的 owner 推出来（DO 没有枚举对象名的 API）`, async () => {
  const side = makeSide()
  side.table('ShareCodes', 'global').set('c:aa', { owner: HOST, share_id: 's1' })
  side.table('ShareCodes', 'global').set('c:bb', { owner: 'bbbbbbbbbbbbbbbb', share_id: 's2' })
  side.table('ShareCodes', 'global').set('f:ip:203.0.113.7', { l: [1], s: 0, u: 0, a: 1 })
  const codes = await (await call(side.env, 'ShareCodes')).json()
  assert.deepEqual(codes, { ok: true, objects: [{ name: 'global' }] })
  const hosts = await (await call(side.env, 'ShareHost')).json()
  assert.deepEqual(hosts, { ok: true, objects: [{ name: HOST }, { name: 'bbbbbbbbbbbbbbbb' }] })
})

// ---------- (d) dump 分页 ----------

test('dump 分页：单页 ≤1000、游标前进、拼起来是全量（2500 条），第一页给 total', async () => {
  const side = makeSide()
  const m = side.table('ShareHost', HOST)
  for (let i = 0; i < 2500; i++) m.set('k' + String(i).padStart(5, '0'), { n: i })
  const all = [], sizes = []
  let cursor = null, total = undefined
  for (let guard = 0; guard < 10; guard++) {
    const q = `?limit=1000${cursor === null ? '' : `&cursor=${encodeURIComponent(cursor)}`}`
    const r = await call(side.env, `ShareHost/${HOST}/dump${q}`)
    assert.equal(r.status, 200)
    const j = await r.json()
    assert.equal(j.ok, true)
    assert.ok(Array.isArray(j.entries) && j.entries.length <= 1000, `每页 ≤1000，得 ${j.entries.length}`)
    assert.equal(j.count, j.entries.length, 'count = 本页条数')
    if (total === undefined) total = j.total
    sizes.push(j.entries.length)
    all.push(...j.entries)
    if (j.next == null) break
    assert.notEqual(j.next, cursor, '游标必须前进')
    cursor = j.next
  }
  assert.equal(total, 2500, 'total = 对象总条数')
  assert.deepEqual(sizes, [1000, 1000, 500])
  assert.equal(all.length, 2500)
  assert.equal(new Set(all.map((e) => e.key)).size, 2500)
  assert.deepEqual(all[0], { key: 'k00000', value: { n: 0 } })
  assert.deepEqual(all[2499], { key: 'k02499', value: { n: 2499 } })
  // keys 走同一条分页路径，条数一致
  const k1 = await (await call(side.env, `ShareHost/${HOST}/keys?limit=1000`)).json()
  assert.equal(k1.count, 1000)
  assert.equal(k1.total, 2500)
  assert.equal(k1.keys.length, 1000)
  // 空对象 / 不存在的对象：空存储，不报错、不建对象
  const empty = await (await call(side.env, 'ShareHost/cccccccccccccccc/dump?limit=1000')).json()
  assert.deepEqual(empty, { ok: true, count: 0, total: 0, entries: [], next: null })
})

// ---------- (e) restore 只补缺 ----------

test('restore 只补缺：已有 key 的值不被覆盖，返回 written / skipped', async () => {
  const side = makeSide()
  const m = side.table('ShareHost', HOST)
  m.set('me', HOST)
  m.set('s:1', { share_id: '1', revoked: false, limits: { expires_at: 0 } })
  const r = await call(side.env, `ShareHost/${HOST}/restore`, {
    method: 'POST',
    body: {
      only_missing: true,
      entries: [
        { key: 'me', value: 'ffffffffffffffff' },
        { key: 's:1', value: { share_id: '1', revoked: true } },
        { key: 'host_ts', value: 1700000000000 },
        { key: 'offline_at', value: 1700000000001 },
      ],
    },
  })
  assert.equal(r.status, 200)
  assert.deepEqual(await r.json(), { ok: true, written: 2, skipped: 2 })
  assert.equal(m.get('me'), HOST, '已有的 me 不许被覆盖')
  assert.deepEqual(m.get('s:1'), { share_id: '1', revoked: false, limits: { expires_at: 0 } }, '已有的 s:1 不许被覆盖')
  assert.equal(m.get('host_ts'), 1700000000000)
  assert.equal(m.get('offline_at'), 1700000000001)
  // 再来一次同样的请求：全部 skipped，值不变（幂等）
  const again = await (await call(side.env, `ShareHost/${HOST}/restore`, { method: 'POST', body: { entries: [{ key: 'me', value: 'ffffffffffffffff' }] } })).json()
  assert.deepEqual(again, { ok: true, written: 0, skipped: 1 })
  assert.equal(m.get('me'), HOST)
})

// ---------- (f) 没有删除语义 ----------

test('restore 没有删除语义：delete / deletes / remove / overwrite / force 全被忽略，一条 key 都不删', async () => {
  const side = makeSide()
  const m = side.table('ShareCodes', 'global')
  m.set('c:aaa', { owner: HOST, share_id: 's1' })
  m.set('f:ip:203.0.113.7', { l: [1, 2], s: 0, u: 0, a: 2 })
  const r = await call(side.env, 'ShareCodes/global/restore', {
    method: 'POST',
    body: {
      entries: [{ key: 'c:bbb', value: { owner: HOST, share_id: 's2' } }],
      only_missing: true,
      delete: true,
      deletes: ['c:aaa', 'f:ip:203.0.113.7'],
      remove: ['c:aaa'],
      overwrite: true,
      force: true,
    },
  })
  assert.equal(r.status, 200)
  assert.deepEqual(await r.json(), { ok: true, written: 1, skipped: 0 })
  assert.deepEqual([...m.keys()].sort(), ['c:aaa', 'c:bbb', 'f:ip:203.0.113.7'])
  assert.deepEqual(m.get('c:aaa'), { owner: HOST, share_id: 's1' })
  assert.deepEqual(m.get('f:ip:203.0.113.7'), { l: [1, 2], s: 0, u: 0, a: 2 })
})

test('restore 超限：请求体 > 1 MiB 或单次 > 5000 条 → 413，且一条都不写', async () => {
  const side = makeSide()
  const m = side.table('ShareHost', HOST)
  const big = await call(side.env, `ShareHost/${HOST}/restore`, { method: 'POST', body: { entries: [{ key: 'k', value: 'x'.repeat(1 << 20) }] } })
  assert.equal(big.status, 413)
  assert.equal((await big.json()).error.code, 'too_large')
  const many = await call(side.env, `ShareHost/${HOST}/restore`, { method: 'POST', body: { entries: Array.from({ length: 5001 }, (_, i) => ({ key: 'k' + i, value: i })) } })
  assert.equal(many.status, 413)
  assert.equal(m.size, 0, '被 413 挡下的批次一条都没写')
})

// ---------- (g) 审计日志 ----------

test('审计日志：每次桥调用一行、鉴权失败一行 deny，都不含 token / key / value', async () => {
  const side = makeSide()
  const m = side.table('ShareHost', HOST)
  const SECRET = 'VALUE-MUST-NOT-LEAK-9b1f'
  m.set('s:1', { share_id: '1', label: SECRET })
  const lines = []
  const orig = console.log
  console.log = (...a) => { lines.push(a.join(' ')) }
  try {
    await call(side.env, `ShareHost/${HOST}/dump`)
    await call(side.env, `ShareHost/${HOST}/restore`, { method: 'POST', body: { entries: [{ key: 'k:new', value: SECRET }] } })
    await call(side.env, `ShareHost/${HOST}/keys`, { token: 'wrong' })
  } finally { console.log = orig }
  assert.equal(lines.length, 3, lines.join('\n'))
  assert.match(lines[0], /^migrate-bridge GET ShareHost\/aaaaaaaaaaaaaaaa\/dump ip=local status=200/)
  assert.match(lines[1], /^migrate-bridge POST ShareHost\/aaaaaaaaaaaaaaaa\/restore .*written=1 skipped=0/)
  assert.match(lines[2], /^migrate-bridge deny /)
  for (const l of lines) {
    assert.ok(!l.includes(TOKEN), `日志不许出现 token：${l}`)
    assert.ok(!l.includes('wrong'), `日志不许出现请求里的 token：${l}`)
    assert.ok(!l.includes(SECRET), `日志不许出现 value：${l}`)
    assert.ok(!l.includes('s:1') && !l.includes('k:new'), `日志不许出现 key：${l}`)
  }
})

// ---------- 与客户端逐字对得上 ----------

test('客户端的真实请求形状（migrate_do.mjs 的 makeBridge）打到 worker 桥上：keys / dump / restore 全通，路径不用猜', async () => {
  const side = makeSide()
  const m = side.table('ShareHost', HOST)
  m.set('me', HOST)
  m.set('host_ts', 1700000000000)
  const fetchImpl = (url, init) => worker.fetch(new Request(String(url), { method: init.method, headers: init.headers, body: init.body }), side.env)
  const b = makeBridge({ base: 'https://share.test', account: ACC, token: TOKEN, script: SCRIPT, fetchImpl })
  assert.deepEqual(await b.keys('ShareHost', HOST), ['host_ts', 'me'])
  assert.deepEqual(await b.dump('ShareHost', HOST), [{ key: 'host_ts', value: 1700000000000 }, { key: 'me', value: HOST }])
  assert.deepEqual(await b.restore('ShareHost', HOST, [{ key: 'me', value: 'ffffffffffffffff' }, { key: 'offline_at', value: 1 }]), { written: 1, skipped: 1 })
  assert.equal(m.get('me'), HOST, '客户端第二次 apply 不会覆盖已有值')
  assert.equal(m.get('offline_at'), 1)
  // 客户端拿到的 401 提示走的是桥回的状态码
  const bad = makeBridge({ base: 'https://share.test', account: ACC, token: 'wrong', script: SCRIPT, fetchImpl })
  await assert.rejects(() => bad.keys('ShareHost', HOST), /迁移桥回 401/)
})

// ---------- 别的端点没被桥放宽 ----------

test('桥在也不过签名校验：/share/v1/* 没有设备签名照旧 401，/share/health 照旧 200', async () => {
  const side = makeSide()
  assert.equal((await worker.fetch(new Request('https://share.test/share/health'), side.env)).status, 200)
  for (const [method, p] of [['POST', '/share/redeem'], ['POST', '/share/v1/chat/completions'], ['GET', '/share/v1/models'], ['GET', '/share/v1/quota'], ['POST', '/share/leave']]) {
    const r = await worker.fetch(new Request('https://share.test' + p, { method, headers: { 'content-type': 'application/json' }, body: method === 'POST' ? '{}' : undefined }), side.env)
    assert.equal(r.status, 401, p)
    assert.equal((await r.json()).error.code, 'bad_signature', p)
  }
})


test('分页按 UTF-8 字节序，不会漏掉非 ASCII 键', async () => {
  // 真 workerd 的 storage.list 按 UTF-8 字节序；JS 的 String > 按 UTF-16 码元，两者在非 ASCII 上顺序不同。
  // 实测真机：ka / k\uFFFD / k😀 里 😀 排在 \uFFFD 之后（JS 序相反），旧实现据此过滤会把 k😀 永久漏掉，
  // 首页 total 仍报 3 —— 迁移静默丢条。这里用按字节序的假 storage 锁住它。
  const keys = ['ka', 'k\uFFFD', 'k😀', 'zz']
  const side = makeSide()
  for (const k of keys) side.table('ShareHost', 'aaaaaaaaaaaaaaaa').set(k, 'v')
  const env = side.env
  const seen = []
  let cursor = null
  for (let i = 0; i < 20; i++) {
    const r = await call(env, `ShareHost/aaaaaaaaaaaaaaaa/dump${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ''}`)
    assert.equal(r.status, 200)
    const body = await r.json()
    for (const e of body.entries) seen.push(e.key)
    if (!body.next) break
    cursor = body.next
  }
  assert.deepEqual(seen.sort(), [...keys].sort())
})
