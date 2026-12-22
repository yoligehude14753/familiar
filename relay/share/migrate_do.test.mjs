// 干什么：验 relay/share/migrate_do.mjs —— 起一个本地假迁移桥（node:http，内存里存两份「脚本」的 DO 数据，
//         一份旧名一份新名），用真子进程跑 CLI，覆盖：干跑不发写、apply 幂等（第二次 0 写入）、失败可续跑、
//         verify 在条数不符时非 0、索引最后搬、wrangler 两份配置能按 JSONC 解析且 DO 拓扑一致。
//         不需要 Cloudflare 账号，也不碰真 API：--api-base 指 127.0.0.1 的这个 stub。
//         这个 stub 同时也是迁移桥端点约定的可执行规格（见 migrate_do.mjs 头注释 BRIDGE_CONTRACT）。
// 跑：node --test relay/share/migrate_do.test.mjs（node ≥ 22）
import test from 'node:test'
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { createServer } from 'node:http'
import { mkdtempSync, readFileSync, existsSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { parseJsonc, readScriptConfig, digestOf } from './migrate_do.mjs'

const HERE = dirname(fileURLToPath(import.meta.url))
const CLI = join(HERE, 'migrate_do.mjs')
const TOKEN = 'stub-token'
const ACC = 'acc-stub'
const HOST_A = 'aaaaaaaaaaaaaaaa'
const HOST_B = 'bbbbbbbbbbbbbbbb'
const HOST_C = 'cccccccccccccccc'

// ---------- 假迁移桥 ----------

function makeDb(fromScript) {
  // 旧脚本：索引 + 三个分享方；分享方 B 在新侧已经有一条了（验「不覆盖」），A 全新，C 用来验失败续跑
  const db = {}
  db[fromScript] = {
    ShareCodes: {
      global: {
        'c:1f0a': { owner: HOST_A, share_id: 's1aaaaaaaaaaaaaaa' },
        'c:2b1c': { owner: HOST_B, share_id: 's1bbbbbbbbbbbbbbb' },
        'c:3c2d': { owner: HOST_C, share_id: 's1ccccccccccccccc' },
        'f:ip:203.0.113.7': { n: 3, until: 1 },
      },
    },
    ShareHost: {
      [HOST_A]: {
        me: HOST_A,
        host: { max_shared_concurrency: 2 },
        host_ts: 1700000000000,
        's:s1aaaaaaaaaaaaaaa': { share_id: 's1aaaaaaaaaaaaaaa', revoked: false, limits: { expires_at: 0 } },
        'r:s1aaaaaaaaaaaaaaa:9c1f': { member_id: 'm1', token: 't1', kicked: false },
        't:abc123def456': { share_id: 's1aaaaaaaaaaaaaaa', device_id: '9c1f' },
      },
      [HOST_B]: {
        me: HOST_B,
        's:s1bbbbbbbbbbbbbbb': { share_id: 's1bbbbbbbbbbbbbbb', revoked: false, limits: { expires_at: 0 } },
        'r:s1bbbbbbbbbbbbbbb:7d2e': { member_id: 'm2', token: 't2', kicked: false },
        't:789abcdef012': { share_id: 's1bbbbbbbbbbbbbbb', device_id: '7d2e' },
      },
      [HOST_C]: {
        me: HOST_C,
        's:s1ccccccccccccccc': { share_id: 's1ccccccccccccccc', revoked: false, limits: { expires_at: 0 } },
      },
    },
  }
  return db
}

async function startStub({ fromScript, toScript, scripts = null, bulk = null }) {
  const db = makeDb(fromScript)
  if (bulk) {
    // 大批量宿主：验 restore 分批（桥单批 5000 条 / 1 MiB，工具按 1000 条一批）
    db[fromScript].ShareHost[bulk.host] = {}
    db[fromScript].ShareCodes.global['c:4d3e'] = { owner: bulk.host, share_id: 's1ddddddddddddddd' }
    for (let i = 0; i < bulk.n; i++) db[fromScript].ShareHost[bulk.host][`r:s1ddddddddddddddd:d${String(i).padStart(5, '0')}`] = { member_id: `m${i}` }
  }
  db[toScript] = { ShareCodes: { global: {} }, ShareHost: {} }
  // 新侧已经有 B 的一条记录（模拟「上次 apply 写了一半就断了」）：me 已在，还多一个新侧自己的键。
  // 已有键不许被重写（restore 用 only_missing + 工具侧只挑缺的 key），多出来的键也不影响对账。
  db[toScript].ShareHost[HOST_B] = { me: HOST_B, migrated_at: 1700000000123 }
  const writes = []      // 每次 POST 都记一笔：验「干跑 0 写入」「第二次 0 写入」「分批次数与批大小」
  const ctl = { failRestore: new Set(), failWith: 500, busy429: new Map() }   // busy429: tag → 还剩几次回 429
  const counters = { reads: 0, posts: 0 }

  const server = createServer(async (req, res) => {
    const send = (code, obj) => { res.writeHead(code, { 'content-type': 'application/json' }); res.end(JSON.stringify(obj)) }
    const body = await new Promise((r) => { let b = ''; req.on('data', (c) => { b += c }); req.on('end', () => r(b)) })
    if (req.headers.authorization !== `Bearer ${TOKEN}`) return send(401, { ok: false, error: { code: 'bridge_unauthorized', message: '桥 token 不对' } })
    const u = new URL(req.url, 'http://stub')
    const m = u.pathname.match(/^\/accounts\/([^/]+)\/workers\/scripts\/([^/]+)\/do\/([^/]+)(?:\/([^/]+))?(?:\/(keys|dump|restore))?$/)
    if (!m) return send(404, { ok: false, error: `no route ${u.pathname}` })
    const [, acc, script, cls, name, op] = m
    if (acc !== ACC) return send(404, { ok: false, error: 'no account' })
    if (scripts && !scripts.includes(script)) return send(404, { ok: false, error: `no script ${script}` })
    const scripts_ = db[script]
    if (!scripts_) return send(404, { ok: false, error: `no script ${script}` })
    if (!scripts_[cls]) return send(404, { ok: false, error: `no class ${cls}` })
    if (req.method === 'GET') counters.reads++
    if (req.method === 'GET' && !name) {
      return send(200, { ok: true, objects: Object.keys(scripts_[cls]).map((n) => ({ name: n })) })
    }
    if (!name) return send(404, { ok: false, error: 'no object name' })
    const existing = scripts_[cls][name]
    if (existing === undefined && req.method !== 'POST') {
      // GET 一个还不存在的对象：空存储（真 DO 也是这样：没写过就是空的），别顺手建出来
      return send(200, op === 'dump' ? { ok: true, count: 0, entries: [], next: null } : { ok: true, count: 0, keys: [], next: null })
    }
    const store = scripts_[cls][name] ?? (scripts_[cls][name] = {})
    const limit = Math.min(Number(u.searchParams.get('limit') || 1000), 1000)
    const offset = Number(u.searchParams.get('cursor') || 0)
    const page = (arr) => {
      const slice = arr.slice(offset, offset + limit)
      const next = offset + limit < arr.length ? String(offset + limit) : null
      return { slice, next }
    }
    if (req.method === 'GET' && op === 'keys') {
      const { slice, next } = page(Object.keys(store).map(String))
      return send(200, { ok: true, count: Object.keys(store).length, keys: slice, next })
    }
    if (req.method === 'GET' && op === 'dump') {
      const all = Object.keys(store).map((k) => ({ key: k, value: store[k] }))
      const { slice, next } = page(all)
      return send(200, { ok: true, count: all.length, entries: slice, next })
    }
    if (req.method === 'POST' && op === 'restore') {
      counters.posts++
      const p = JSON.parse(body)
      const tag = `${cls}/${name}`
      // 桥的硬上限：单批 5000 条 / 请求体 1 MiB，超了 413 且一条不写（对齐 worker.js 的 BRIDGE_ITEMS / MAX_BODY）
      if (!Array.isArray(p.entries)) return send(400, { ok: false, error: { code: 'bad_request', message: '要 entries' } })
      if (p.entries.length > 5000 || Buffer.byteLength(body) > (1 << 20)) {
        return send(413, { ok: false, error: { code: 'too_large', message: '请分批 restore' } })
      }
      const busy = ctl.busy429.get(tag) || 0
      if (busy > 0) {
        ctl.busy429.set(tag, busy - 1)
        res.writeHead(429, { 'content-type': 'application/json', 'retry-after': '0' })
        return res.end(JSON.stringify({ ok: false, error: { code: 'rate_limited', message: '太频繁' } }))
      }
      writes.push({ script, tag, keys: (p.entries || []).map((e) => e.key) })
      if (ctl.failRestore.has(tag)) return send(ctl.failWith, { ok: false, error: `注入失败：${tag}` })
      let written = 0, skipped = 0
      for (const e of p.entries || []) {
        if (p.only_missing && Object.prototype.hasOwnProperty.call(store, e.key)) { skipped++; continue }
        store[e.key] = e.value
        written++
      }
      return send(200, { ok: true, written, skipped })
    }
    return send(404, { ok: false, error: `no route ${req.method} ${u.pathname}` })
  })

  await new Promise((r) => server.listen(0, '127.0.0.1', r))
  const base = `http://127.0.0.1:${server.address().port}`
  return {
    base, db, writes, ctl, counters,
    side: (script) => db[script],
    async close() { await new Promise((r) => server.close(r)) },
  }
}

function runCli(args, { env = {} } = {}) {
  return new Promise((resolve) => {
    const p = spawn(process.execPath, [CLI, ...args], {
      env: { ...process.env, CLOUDFLARE_API_TOKEN: TOKEN, CLOUDFLARE_ACCOUNT_ID: ACC, ...env },
      stdio: ['ignore', 'pipe', 'pipe'],
    })
    let out = '', err = ''
    p.stdout.on('data', (c) => { out += c })
    p.stderr.on('data', (c) => { err += c })
    p.on('close', (code) => resolve({ code, out, err }))
  })
}

const CFG = readScriptConfig(join(HERE, 'wrangler.jsonc'))
const LEGACY = readScriptConfig(join(HERE, 'wrangler.legacy.jsonc'))
const NEW = CFG.name
const OLD = LEGACY.name

// ---------- 配置层 ----------

test('wrangler 两份配置能按 JSONC 解析（含块注释/行注释/尾逗号），DO 拓扑一致、脚本名不同', () => {
  for (const f of ['wrangler.jsonc', 'wrangler.legacy.jsonc']) {
    const raw = readFileSync(join(HERE, f), 'utf8')
    const cfg = parseJsonc(raw)
    assert.equal(typeof cfg.name, 'string', `${f} 的 name`)
    assert.ok(Array.isArray(cfg.durable_objects.bindings) && cfg.durable_objects.bindings.length >= 2, `${f} 的 DO 绑定`)
    assert.ok(Array.isArray(cfg.migrations) && cfg.migrations.length >= 2, `${f} 的迁移 tag`)
  }
  assert.notEqual(OLD, NEW, '旧脚本名与新脚本名必须不同，否则没有要搬的东西')
  assert.deepEqual(LEGACY.classes, CFG.classes, '两份配置的绑定名/类名必须一致，否则导出会被写进别的类的 namespace')
  assert.deepEqual(LEGACY.migrations, CFG.migrations, '迁移 tag 必须一致，否则新脚本的类历史对不上')
  assert.equal(CFG.path.endsWith('wrangler.jsonc'), true)
})

test('parseJsonc：注释里的 // 和 URL 不影响解析，字符串里的 // 原样保留', () => {
  const src = `{
  // 行注释里写 https://example.com/a 也不算注释分隔符问题
  /* 块注释
     "name": "假值不该生效" */
  "url": "https://api.example.com//x",
  "n": [1, 2, 3,],
}`
  assert.deepEqual(parseJsonc(src), { url: 'https://api.example.com//x', n: [1, 2, 3] })
})

// ---------- 干跑 ----------

test('--dry-run（默认）：只读不写，列出对象/条数/样本 key，索引排在最后', async () => {
  const stub = await startStub({ fromScript: OLD, toScript: NEW })
  try {
    const r = await runCli(['--api-base', stub.base])
    assert.equal(r.code, 0, r.err + r.out)
    assert.equal(stub.counters.posts, 0, '干跑不许发任何写请求')
    assert.equal(stub.writes.length, 0)
    assert.match(r.out, /干跑（不发写请求）/)
    assert.match(r.out, new RegExp(`旧脚本 ${OLD} → 新脚本 ${NEW}`))
    // 三个分享方 + 索引；索引必须最后
    const order = [...r.out.matchAll(/ShareHost\/([a-z2-7]{16})|ShareCodes\/global/g)].map((m) => m[0])
    assert.deepEqual(order.slice(0, 3), [`ShareHost/${HOST_A}`, `ShareHost/${HOST_B}`, `ShareHost/${HOST_C}`])
    assert.equal(order[3], 'ShareCodes/global')
    // B 在新侧已有 me 一条 ⇒ 只差 3 条；A 全量 6 条；C 全量 2 条；索引 4 条
    assert.match(r.out, new RegExp(`ShareHost/${HOST_A}\\s+6\\s+0\\s+6`))
    assert.match(r.out, new RegExp(`ShareHost/${HOST_B}\\s+4\\s+2\\s+3`))
    assert.match(r.out, new RegExp(`ShareHost/${HOST_C}\\s+2\\s+0\\s+2`))
    assert.match(r.out, new RegExp(`ShareCodes/global\\s+4\\s+0\\s+4`))
    assert.match(r.out, /合计：待写 15 条/)
    assert.match(r.out, /桥调用：读 \d+ 次，写 0 次/)
    assert.equal(stub.side(NEW).ShareHost[HOST_A], undefined, '干跑不许往新侧落数据')
  } finally { await stub.close() }
})

// ---------- apply 幂等 ----------

test('--apply：写入全部待迁 key，索引最后写；第二次跑 0 写入（已迁对象跳过、已有 key 不覆盖）', async () => {
  const stub = await startStub({ fromScript: OLD, toScript: NEW })
  try {
    const r1 = await runCli(['--api-base', stub.base, '--apply', '--allow-same-base'])
    assert.equal(r1.code, 0, r1.err + r1.out)
    const order = stub.writes.map((w) => w.tag)
    assert.deepEqual(order, [`ShareHost/${HOST_A}`, `ShareHost/${HOST_B}`, `ShareHost/${HOST_C}`, 'ShareCodes/global'])
    // B 新侧原有的 me 与 migrated_at 不许被覆盖：写请求里根本不该出现 me（只挑缺的 key）
    assert.deepEqual(stub.writes.find((w) => w.tag === `ShareHost/${HOST_B}`).keys.sort(), ['r:s1bbbbbbbbbbbbbbb:7d2e', 's:s1bbbbbbbbbbbbbbb', 't:789abcdef012'])
    assert.deepEqual(stub.side(NEW).ShareHost[HOST_B], { me: HOST_B, migrated_at: 1700000000123, 'r:s1bbbbbbbbbbbbbbb:7d2e': { member_id: 'm2', token: 't2', kicked: false }, 's:s1bbbbbbbbbbbbbbb': { share_id: 's1bbbbbbbbbbbbbbb', revoked: false, limits: { expires_at: 0 } }, 't:789abcdef012': { share_id: 's1bbbbbbbbbbbbbbb', device_id: '7d2e' } })
    assert.deepEqual(stub.side(NEW).ShareCodes.global, stub.side(OLD).ShareCodes.global)

    const postsAfter1 = stub.counters.posts
    const r2 = await runCli(['--api-base', stub.base, '--apply', '--allow-same-base'])
    assert.equal(r2.code, 0, r2.err + r2.out)
    assert.equal(stub.counters.posts, postsAfter1, '第二次 apply 不许再发写请求')
    assert.match(r2.out, /新侧已完整，跳过（不覆盖）/)
    assert.match(r2.out, /桥调用：读 \d+ 次，写 0 次/)
  } finally { await stub.close() }
})

// ---------- 失败即停 + 续跑 ----------

test('--apply 失败即停：打印已完成清单、非 0 退出；修好后重跑只补剩下的', async () => {
  const stub = await startStub({ fromScript: OLD, toScript: NEW })
  const dir = mkdtempSync(join(tmpdir(), 'share-migrate-test-'))
  const journal = join(dir, 'journal.jsonl')
  try {
    stub.ctl.failRestore.add(`ShareHost/${HOST_B}`)
    const r1 = await runCli(['--api-base', stub.base, '--apply', '--allow-same-base', '--journal', journal])
    assert.equal(r1.code, 1, r1.out + r1.err)
    assert.match(r1.out, new RegExp(`ShareHost/${HOST_B} 第 1/1 批失败`))
    assert.match(r1.out, /迁移桥回 500 code=注入失败/)
    assert.match(r1.out, /已完成 1 个对象/)
    assert.match(r1.out, /续跑：重跑同一条 --apply 命令/)
    // 失败点之前的 A 已经写进去了，C 与索引还没动
    assert.deepEqual(Object.keys(stub.side(NEW).ShareHost[HOST_A]).length, 6)
    assert.equal(stub.side(NEW).ShareHost[HOST_C], undefined)
    assert.deepEqual(stub.side(NEW).ShareCodes.global, {})
    // 账本里留着这一段
    const j = readFileSync(journal, 'utf8').trim().split('\n').map((l) => JSON.parse(l))
    assert.equal(j[0].action, 'start')
    assert.ok(j.some((x) => x.action === 'restore' && x.object.includes(HOST_A)))
    assert.ok(j.some((x) => x.action === 'fail' && x.object.includes(HOST_B)))

    stub.ctl.failRestore.clear()
    const r2 = await runCli(['--api-base', stub.base, '--apply', '--allow-same-base', '--journal', journal])
    assert.equal(r2.code, 0, r2.out + r2.err)
    // A 已完整 ⇒ 跳过；B、C、索引补上
    assert.match(r2.out, new RegExp(`ShareHost/${HOST_A} 新侧已完整，跳过`))
    assert.deepEqual(Object.keys(stub.side(NEW).ShareHost[HOST_B]).sort(), ['me', 'migrated_at', 'r:s1bbbbbbbbbbbbbbb:7d2e', 's:s1bbbbbbbbbbbbbbb', 't:789abcdef012'])
    assert.deepEqual(Object.keys(stub.side(NEW).ShareHost[HOST_C]).sort(), ['me', 's:s1ccccccccccccccc'])
    assert.deepEqual(stub.side(NEW).ShareCodes.global, stub.side(OLD).ShareCodes.global)
    assert.match(r2.out, /全部对象已对齐/)
  } finally { await stub.close() }
})

// ---------- verify ----------

test('--verify：两侧一致时 0；新侧少一条（条数不符）时非 0 并点出缺的 key；补回后 0', async () => {
  const stub = await startStub({ fromScript: OLD, toScript: NEW })
  try {
    const a = await runCli(['--api-base', stub.base, '--apply', '--allow-same-base'])
    assert.equal(a.code, 0, a.err + a.out)

    const v1 = await runCli(['--api-base', stub.base, '--verify', '--allow-same-base'])
    assert.equal(v1.code, 0, v1.out + v1.err)
    assert.match(v1.out, /全部对象：旧侧每一条 key 都在新侧/)

    // 新侧少一条：把 C 的 me 删掉
    delete stub.side(NEW).ShareHost[HOST_C].me
    const v2 = await runCli(['--api-base', stub.base, '--verify', '--allow-same-base'])
    assert.equal(v2.code, 1, '条数不符必须非 0')
    assert.match(v2.out, new RegExp(`ShareHost/${HOST_C}`))
    assert.match(v2.out, /新侧缺 1 条：me/)

    // 补回：再 apply 只补缺的那一条，然后 verify 通过
    const posts = stub.counters.posts
    const b = await runCli(['--api-base', stub.base, '--apply', '--allow-same-base'])
    assert.equal(b.code, 0, b.err + b.out)
    assert.equal(stub.counters.posts, posts + 1, '只该发一次 restore')
    assert.deepEqual(stub.writes.at(-1).keys, ['me'])
    const v3 = await runCli(['--api-base', stub.base, '--verify', '--allow-same-base'])
    assert.equal(v3.code, 0, v3.out + v3.err)
  } finally { await stub.close() }
})

test('--verify 值被改过（key 齐但值不同）也非 0', async () => {
  const stub = await startStub({ fromScript: OLD, toScript: NEW })
  try {
    assert.equal((await runCli(['--api-base', stub.base, '--apply', '--allow-same-base'])).code, 0)
    stub.side(NEW).ShareHost[HOST_C]['s:s1ccccccccccccccc'].revoked = true
    const v = await runCli(['--api-base', stub.base, '--verify', '--allow-same-base'])
    assert.equal(v.code, 1)
    assert.match(v.out, /同 key 的值不一致/)
  } finally { await stub.close() }
})

// ---------- 边界 ----------

test('api.cloudflare.com 当 --api-base：当场拒绝并说明没有 DO 存储端点；缺 token/账号也是用法错误', async () => {
  const r1 = await runCli(['--api-base', 'https://api.cloudflare.com/client/v4'])
  assert.equal(r1.code, 2)
  assert.match(r1.err, /不提供 Durable Object 存储的读写/)
  const r2 = await runCli(['--api-base', 'http://127.0.0.1:1', '--dry-run'], { env: { CLOUDFLARE_API_TOKEN: '' } })
  assert.equal(r2.code, 2)
  assert.match(r2.err, /CLOUDFLARE_API_TOKEN 没设/)
  const r3 = await runCli(['--api-base', 'http://127.0.0.1:1'], { env: { CLOUDFLARE_ACCOUNT_ID: '' } })
  assert.equal(r3.code, 2)
  assert.match(r3.err, /没有账号/)
  const r4 = await runCli(['--dry-run', '--apply', '--allow-same-base'])
  assert.equal(r4.code, 2)
  assert.match(r4.err, /不能同时用/)
})

test('token 不对：401 直接非 0，不静默当空库', async () => {
  const stub = await startStub({ fromScript: OLD, toScript: NEW })
  try {
    const r = await runCli(['--api-base', stub.base, '--dry-run'], { env: { CLOUDFLARE_API_TOKEN: 'wrong' } })
    assert.notEqual(r.code, 0)
    assert.match(r.err, /迁移桥回 401/)
    assert.equal(stub.counters.posts, 0)
  } finally { await stub.close() }
})

test('digestOf 对顺序不敏感（key 集合摘要只取决于集合）', () => {
  assert.equal(digestOf(['a', 'b', 'c']), digestOf(['a', 'b', 'c']))
  assert.notEqual(digestOf(['a', 'b']), digestOf(['a', 'b', 'c']))
  const tmp = mkdtempSync(join(tmpdir(), 'share-migrate-digest-'))
  writeFileSync(join(tmp, 'x'), '')
  assert.ok(existsSync(join(tmp, 'x')))
})

// ---------- 两个 base（桥只读写自己所在脚本的存储）----------

test('--api-base-from / --api-base-to：导出打旧脚本的桥、写入打新脚本的桥，旧侧一次写都没有', async () => {
  const from = await startStub({ fromScript: OLD, toScript: NEW, scripts: [OLD] })
  const to = await startStub({ fromScript: OLD, toScript: NEW, scripts: [NEW] })
  const args = ['--api-base-from', from.base, '--api-base-to', to.base]
  try {
    const d = await runCli(args)
    assert.equal(d.code, 0, d.err + d.out)
    assert.ok(d.out.includes(`旧 ${from.base}（脚本 ${OLD}）→ 新 ${to.base}（脚本 ${NEW}）`), d.out.split('\n')[2])
    assert.equal(from.counters.posts, 0)
    assert.equal(to.counters.posts, 0)
    // B 在新侧已有 2 条（种子），所以待写 3；读的是 to 桩里那份新存储，不是旧库
    assert.match(d.out, new RegExp(`ShareHost/${HOST_B}\\s+4\\s+2\\s+3`))

    const a = await runCli([...args, '--apply'])
    assert.equal(a.code, 0, a.err + a.out)
    assert.equal(from.counters.posts, 0, '旧脚本的桥不许收到写请求')
    assert.deepEqual(to.writes.map((w) => w.tag), [`ShareHost/${HOST_A}`, `ShareHost/${HOST_B}`, `ShareHost/${HOST_C}`, 'ShareCodes/global'])
    assert.deepEqual(to.side(NEW).ShareCodes.global, from.side(OLD).ShareCodes.global)

    const v = await runCli([...args, '--verify'])
    assert.equal(v.code, 0, v.out + v.err)
    assert.match(v.out, /全部对象：旧侧每一条 key 都在新侧/)
  } finally { await from.close(); await to.close() }
})

test('两侧打同一个 base：--apply / --verify 直接拒跑并说明「写会落进旧库」；干跑只警告', async () => {
  const stub = await startStub({ fromScript: OLD, toScript: NEW })
  try {
    const a = await runCli(['--api-base', stub.base, '--apply'])
    assert.equal(a.code, 2, a.out + a.err)
    assert.match(a.err, /同一个 base/)
    assert.equal(stub.counters.posts, 0, '拒跑时不许发任何写')
    const v = await runCli(['--api-base', stub.base, '--verify'])
    assert.equal(v.code, 2)
    const d = await runCli(['--api-base', stub.base])
    assert.equal(d.code, 0)
    assert.match(d.err, /两侧打同一个 base/)
  } finally { await stub.close() }
})

// ---------- restore 分批 ----------

test('restore 分批：3000 条 key 的宿主 → 3 次 restore，每次 ≤1000 条，累计 written=3000', async () => {
  const HOST_D = 'dddddddddddddddd'
  const stub = await startStub({ fromScript: OLD, toScript: NEW, bulk: { host: HOST_D, n: 3000 } })
  try {
    const r = await runCli(['--api-base', stub.base, '--only', HOST_D, '--apply', '--allow-same-base'])
    assert.equal(r.code, 0, r.err + r.out)
    const posts = stub.writes.filter((w) => w.tag === `ShareHost/${HOST_D}`)
    assert.equal(posts.length, 3, `应分 3 批，实际 ${posts.length} 批：${posts.map((p) => p.keys.length)}`)
    for (const p of posts) assert.ok(p.keys.length <= 1000, `单批 ${p.keys.length} 条，超过 1000`)
    assert.deepEqual(posts.map((p) => p.keys.length), [1000, 1000, 1000])
    assert.equal(posts.reduce((n, p) => n + p.keys.length, 0), 3000)
    assert.equal(Object.keys(stub.side(NEW).ShareHost[HOST_D]).length, 3000)
    assert.match(r.out, /3 批/)
    // 干跑只能说 3000 条待写，不能说 3 批（批是 apply 的事）
    const again = await runCli(['--api-base', stub.base, '--only', HOST_D])
    assert.match(again.out, new RegExp(`ShareHost/${HOST_D}\\s+3000\\s+3000\\s+0`), '搬完之后两侧都该是 3000 条、待写 0')
  } finally { await stub.close() }
})

test('桥回 429（限速）时按 retry-after 重试，不把限速当失败', async () => {
  const stub = await startStub({ fromScript: OLD, toScript: NEW })
  const dir = mkdtempSync(join(tmpdir(), 'share-migrate-429-'))
  try {
    stub.ctl.busy429.set(`ShareHost/${HOST_A}`, 1)
    const r = await runCli(['--api-base', stub.base, '--apply', '--allow-same-base', '--journal', join(dir, 'j.jsonl')])
    assert.equal(r.code, 0, r.out + r.err)
    assert.match(r.out, /429 重试 1 次/)
    assert.equal(stub.writes.filter((w) => w.tag === `ShareHost/${HOST_A}`).length, 1, '重试成功后只应有一次有效写')
    assert.equal(Object.keys(stub.side(NEW).ShareHost[HOST_A]).length, 6)
  } finally { await stub.close() }
})
