#!/usr/bin/env node
// 干什么：把共享算力中继 Durable Object 里的数据从旧脚本名搬到新脚本名，干跑优先、可续跑、不覆盖新侧已有记录。
//
// 为什么需要搬：DO 存储按「脚本名」隔离。同一个 idFromName(name) 在旧脚本和新脚本里是两个互不相通的存储，
// 所以 wrangler.jsonc 的 name 一改，新脚本就是空库 —— 分享方记录（ShareHost 的 me / host / host_ts /
// offline_at / s:<share_id> / r:<share_id>:<device> / t:<sha256(token)>）、口令索引与防爆破计数
// （ShareCodes 的 c:<code_hash> / f:ip: / f:dev:）全留在旧脚本下面，新脚本一条也读不到。旧票据就此孤悬。
//
// 搬什么、按什么顺序：见 relay/share/MIGRATION.md。顺序不是审美 —— 分享方清单本身是从旧侧索引的
// c:<code_hash> → {owner} 取出来的（owner 就是 ShareHost 的对象名，不需要第二份登记表），而 restore 必须
// 先有分享方的 s:/r:/t:/me 再搬 c:，否则口令先能查到 owner、owner 却还没数据，兑换会当场 401。
//
// 走的是哪条口子：Cloudflare 官方 API 不暴露 DO 存储（/accounts/<acc>/workers/scripts/<script>/ 下只有
// 内容、设置、部署、定时、tail），读写 DO 存储只能由脚本自己内部做。所以约定了一套「迁移桥」运维端点，
// 实现随 worker.js 一起发布（没设 MIGRATE_TOKEN 时四个端点全 404），路径形状照抄官方 account/script 前缀：
//   GET  <base>/accounts/<acc>/workers/scripts/<script>/do/<class>                     → {ok, objects:[{name}]}
//   GET  <base>/accounts/<acc>/workers/scripts/<script>/do/<class>/<name>/keys?limit&cursor
//                                                                                      → {ok, keys:[...], next}
//   GET  <base>/accounts/<acc>/workers/scripts/<script>/do/<class>/<name>/dump?limit&cursor
//                                                                                      → {ok, entries:[{key,value}], next}
//   POST <base>/accounts/<acc>/workers/scripts/<script>/do/<class>/<name>/restore
//        体 {entries:[{key,value}], only_missing:true}                                → {ok, written, skipped}
// 桥的边界（照实现的硬约束，不是建议）：
//   * 鉴权 Authorization: Bearer <MIGRATE_TOKEN>；不对回 401 {error:{code:"bridge_unauthorized"}}；
//     MIGRATE_TOKEN 没设 → 四个端点全 404（和「这个地址不存在」不可区分，所以 404 先怀疑 secret 没设）。
//   * 一次 restore 最多 5000 条、请求体 1 MiB；超了回 413 {error:{code:"too_large"}} 且一条都不写。
//     所以本工具按 1000 条 / 512 KiB 一批发（BATCH_ITEMS / BATCH_BYTES），逐批累计。
//   * 单页 limit 最多 1000，游标是上一页最后一个 key（next 为 null 表示没有下一页）。
//   * 每个来源每分钟最多 240 次调用，超了回 429 + retry-after；本工具按 retry-after 重试（最多 3 次）。
//
// **两侧不共用一个地址**：桥只能读「它自己所在脚本」的存储，脚本名段它不校验也不切换。
// 所以要把 --api-base-from 指向旧脚本（导出）、--api-base-to 指向新脚本（导入与对账）。
// 只给一个 --api-base 时两侧共用它（本机 stub 演练可以，真搬迁会把 --to 的写也落进旧库、
// 让「新列全 0」假性成立），因此那种用法在 --apply/--verify 下要显式加 --allow-same-base。
// 拿 api.cloudflare.com 当 base 会当场报错并说明原因，不会真的去打官方 API。
//
// 怎么跑（在没有真账号的情况下也能跑：migrate_do.test.mjs 里的 stub 就是这套约定的可执行规格）
//   node relay/share/migrate_do.mjs --api-base-from https://<旧> --api-base-to https://<新>            # = --dry-run
//   node relay/share/migrate_do.mjs --api-base-from https://<旧> --api-base-to https://<新> --apply
//   node relay/share/migrate_do.mjs --api-base-from https://<旧> --api-base-to https://<新> --verify
// 需要环境变量：CLOUDFLARE_API_TOKEN（桥的 bearer）、CLOUDFLARE_ACCOUNT_ID（可用 --account 覆盖）。
// 本文件不读 ops/secrets 下任何文件，也不打印 token（只打印「已设置」）。
import { createHash } from 'node:crypto'
import { appendFileSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const NEW_CONFIG = join(HERE, 'wrangler.jsonc')
const LEGACY_CONFIG = join(HERE, 'wrangler.legacy.jsonc')
const PAGE = 1000                  // 单页条数（桥的单页上限也是 1000）
const BATCH_ITEMS = 1000           // 一批 restore 的条数上限（桥：单批 5000 条 / 请求体 1 MiB）
const BATCH_BYTES = 512 * 1024     // 一批 restore 的请求体预算：留一半余量，别贴 1 MiB 的硬上限
const RETRY_MAX = 3                // 429（桥限速 240 次/分）最多重试几次
const RETRY_CAP = 60_000           // 单次等待上限（毫秒）
const BRIDGE_CONTRACT = 2

// 拓扑只写「哪个绑定是全局索引、它的对象名是什么」，类名从 wrangler 配置的 bindings 里读，不再抄一遍：
// worker.js 里 CODES 绑 ShareCodes 且只用一个对象 idFromName('global')（兑换与 peek 两处都是），
// HOSTS 绑 ShareHost，对象名就是 share_host_id（/share/host/<id> 与 token 携带的 host 段都是它）。
const INDEX_BINDING = 'CODES'
const INDEX_OBJECT = 'global'
const INDEX_KEY_PREFIX = 'c:'
const HOST_BINDING = 'HOSTS'
const HOST_ID = /^[a-z2-7]{16}$/

const EX_FAIL = 1
const EX_USAGE = 2
const EX_NET = 3

class CliError extends Error {
  constructor(message, code = EX_FAIL) { super(message); this.code = code }
}

// ---------- JSONC ----------

// 去注释（字符串里的 // /* 不算），再把对象/数组尾逗号去掉。wrangler.jsonc 允许注释，JSON.parse 不允许。
export function parseJsonc(text) {
  let out = ''
  for (let i = 0; i < text.length;) {
    const c = text[i]
    if (c === '"') {
      const start = i
      i++
      while (i < text.length) {
        if (text[i] === '\\') { i += 2; continue }
        if (text[i] === '"') { i++; break }
        i++
      }
      out += text.slice(start, i)
      continue
    }
    if (c === '/' && text[i + 1] === '/') { while (i < text.length && text[i] !== '\n') i++; continue }
    if (c === '/' && text[i + 1] === '*') {
      i += 2
      while (i < text.length && !(text[i] === '*' && text[i + 1] === '/')) i++
      i += 2
      continue
    }
    out += c
    i++
  }
  return JSON.parse(stripTrailingCommas(out))
}

function stripTrailingCommas(s) {
  let out = ''
  for (let i = 0; i < s.length;) {
    const c = s[i]
    if (c === '"') {
      const start = i
      i++
      while (i < s.length) {
        if (s[i] === '\\') { i += 2; continue }
        if (s[i] === '"') { i++; break }
        i++
      }
      out += s.slice(start, i)
      continue
    }
    if (c === '}' || c === ']') {
      let j = out.length - 1
      while (j >= 0 && /\s/.test(out[j])) j--
      if (out[j] === ',') out = out.slice(0, j) + out.slice(j + 1)
    }
    out += c
    i++
  }
  return out
}

export function readScriptConfig(path) {
  const cfg = parseJsonc(readFileSync(path, 'utf8'))
  if (!cfg || typeof cfg.name !== 'string' || !cfg.name.trim()) throw new CliError(`${path} 里没有 name`, EX_USAGE)
  const classes = (cfg.durable_objects?.bindings || []).map((b) => ({ binding: b?.name, className: b?.class_name }))
  const migrations = Array.isArray(cfg.migrations) ? cfg.migrations : []
  return { path, name: cfg.name.trim(), classes, migrations }
}

function classFor(cfg, binding) {
  const hit = cfg.classes.find((c) => c.binding === binding && typeof c.className === 'string')
  if (!hit) throw new CliError(`${cfg.path} 里没有 ${binding} 的 Durable Object 绑定（需要 name=${binding} + class_name）`, EX_USAGE)
  return hit.className
}

// ---------- 迁移桥客户端 ----------

// 桥回的错误体是 {error:{code,message,type}}；只取 code 拼进报错，够判因，也不把 message 里的细节当判据。
function bridgeCode(text) {
  try {
    const j = JSON.parse(text)
    return j?.error?.code || j?.error || ''
  } catch { return '' }
}

function makeBridge({ base, account, token, script, timeoutMs = 30_000, fetchImpl = fetch }) {
  const root = `${base.replace(/\/+$/, '')}/accounts/${encodeURIComponent(account)}/workers/scripts/${encodeURIComponent(script)}`
  const stat = { reads: 0, writes: 0, retries: 0 }
  const call = async (method, path, body) => {
    const url = new URL(root + path)
    const headers = { authorization: `Bearer ${token}` }
    const init = { method, headers }
    if (body !== undefined) { headers['content-type'] = 'application/json'; init.body = JSON.stringify(body) }
    for (let attempt = 0; ; attempt++) {
      if (method === 'GET') stat.reads++
      else stat.writes++
      let r
      try {
        r = await fetchImpl(url, { ...init, signal: AbortSignal.timeout(timeoutMs) })
      } catch (e) {
        const why = e?.cause?.code || e?.cause?.message || e?.name || 'fetch 失败'
        throw new CliError(`迁移桥连不上：${method} ${url}（${why}）`, EX_NET)
      }
      const text = await r.text()
      if (r.ok) {
        let j
        try { j = JSON.parse(text) } catch { throw new CliError(`迁移桥回的不是 JSON：${method} ${url}\n${text.slice(0, 400)}`, EX_NET) }
        if (j && j.ok === false) throw new CliError(`迁移桥拒绝：${method} ${url}：${bridgeCode(text) || '（没有 error 字段）'}`, EX_FAIL)
        return j || {}
      }
      // 桥按来源限速（每个 IP 每分钟 240 次），大批量搬迁会撞上：按 retry-after 退避重试，别把限速当成失败
      if (r.status === 429 && attempt < RETRY_MAX) {
        const after = Number(r.headers.get('retry-after') || 0)
        const wait = Math.min(RETRY_CAP, Number.isFinite(after) && after > 0 ? after * 1000 : 1000 * (attempt + 1))
        stat.retries++
        await new Promise((res) => setTimeout(res, wait))
        continue
      }
      const code = bridgeCode(text)
      const hint = r.status === 401 || r.status === 403
        ? '（Authorization 与这个脚本的 MIGRATE_TOKEN 不一致：旧脚本和新脚本各有一份自己的）'
        : r.status === 404
          ? '（MIGRATE_TOKEN 没设 = 四个端点全 404；也可能是类名/对象名/方法不对 —— ShareCodes 只认 global，ShareHost 的名字要是 16 位 base32）'
          : r.status === 413
            ? `（这一批超过桥的上限：单批 5000 条、请求体 1 MiB。本工具按 ${BATCH_ITEMS} 条 / ${Math.round(BATCH_BYTES / 1024)} KiB 分批，还撞上说明单个 value 过大）`
            : r.status === 429
              ? '（桥限速：每个来源每分钟 240 次调用，已重试到上限）'
              : ''
      throw new CliError(`迁移桥回 ${r.status}${code ? ` code=${code}` : ''}：${method} ${url}${hint}\n${text.slice(0, 300)}`, r.status >= 500 || r.status === 429 ? EX_NET : EX_FAIL)
    }
  }

  const objPath = (className, name) => `/do/${encodeURIComponent(className)}/${encodeURIComponent(name)}`
  const paged = async (className, name, tail, field) => {
    const all = []
    let cursor = null
    for (let guard = 0; ; guard++) {
      if (guard > 100_000) throw new CliError(`分页没停下来（${className}/${name} ${tail} 的游标没前进）`, EX_NET)
      const q = `?limit=${PAGE}${cursor == null ? '' : `&cursor=${encodeURIComponent(cursor)}`}`
      const j = await call('GET', `${objPath(className, name)}/${tail}${q}`)
      for (const x of j[field] || []) all.push(x)
      if (j.next == null || j.next === '' || j.next === cursor) break
      cursor = j.next
    }
    return all
  }

  return {
    stat,
    script,
    async keys(className, name) { return (await paged(className, name, 'keys', 'keys')).map(String) },
    async dump(className, name) { return (await paged(className, name, 'dump', 'entries')).map((e) => ({ key: String(e.key), value: e.value })) },
    async restore(className, name, entries) {
      const j = await call('POST', `${objPath(className, name)}/restore`, { entries, only_missing: true })
      return { written: Number(j.written || 0), skipped: Number(j.skipped || 0) }
    },
  }
}

// ---------- 计划 ----------

const digestOf = (parts) => createHash('sha256').update(parts.join('\n')).digest('hex').slice(0, 16)

function planObjects({ fromCfg, toCfg, indexEntries, hosts }) {
  const fromHost = classFor(fromCfg, HOST_BINDING), toHost = classFor(toCfg, HOST_BINDING)
  const fromIdx = classFor(fromCfg, INDEX_BINDING), toIdx = classFor(toCfg, INDEX_BINDING)
  const objects = hosts.map((h, i) => ({ seq: i + 1, kind: 'host', name: h, className: fromHost, toClassName: toHost }))
  // 索引永远最后搬：先让每个分享方的 s:/r:/t:/me 落地，再让 c: 能查到 owner
  objects.push({ seq: objects.length + 1, kind: 'index', name: INDEX_OBJECT, className: fromIdx, toClassName: toIdx })
  return objects
}

function hostsFromIndex(entries, warn) {
  const out = new Set()
  const bad = new Set()
  for (const e of entries) {
    if (!String(e.key).startsWith(INDEX_KEY_PREFIX)) continue
    const owner = e?.value?.owner
    if (typeof owner !== 'string' || !owner) continue
    if (HOST_ID.test(owner)) out.add(owner)
    else bad.add(owner)
  }
  if (bad.size) warn(`索引里有 ${bad.size} 个 owner 不是 16 位 base32 的分享方 id（worker.js 的 /share/host/<id> 只认这种），已跳过：${[...bad].slice(0, 5).join(', ')}`)
  return [...out].sort()
}

// ---------- 三种模式 ----------

async function fetchIndex(ctx) {
  const entries = await ctx.fromBridge.dump(classFor(ctx.fromCfg, INDEX_BINDING), INDEX_OBJECT)
  return entries
}

async function surveyKeys(objs, ctx) {
  const rows = []
  for (const o of objs) {
    const oldKeys = await ctx.fromBridge.keys(o.className, o.name)
    const newKeys = new Set(await ctx.toBridge.keys(o.toClassName, o.name))
    const missing = oldKeys.filter((k) => !newKeys.has(k))
    rows.push({ ...o, oldCount: oldKeys.length, newCount: newKeys.size, oldKeys, missing })
  }
  return rows
}

function statusOf(row) {
  if (row.oldCount === 0) return '旧侧为空'
  if (row.missing.length === 0) return row.newCount > row.oldCount ? '已完整（新侧还多 ' + (row.newCount - row.oldCount) + ' 条）' : '已完整'
  return row.newCount === 0 ? '新侧为空 → 全量' : `部分已迁（新侧 ${row.newCount} 条）`
}

async function dryRun(ctx) {
  const rows = await surveyKeys(ctx.objects, ctx)
  const total = rows.reduce((n, r) => n + r.missing.length, 0)
  const done = rows.filter((r) => r.missing.length === 0).length
  const out = []
  out.push(`干跑（不发写请求）：旧脚本 ${ctx.fromCfg.name} → 新脚本 ${ctx.toCfg.name}`)
  out.push(`账号 ${ctx.account}，共享方 ${ctx.objects.length - 1} 个，索引 1 个（最后搬）`)
  out.push(bridgeLine(ctx))
  out.push('')
  out.push('序号  对象                              旧  新  待写  状态')
  for (const r of rows) {
    const label = `${r.className}/${r.name}`
    out.push(
      `${String(r.seq).padEnd(5)} ${label.padEnd(33)} ${String(r.oldCount).padStart(2)}  ${String(r.newCount).padStart(2)}  ${String(r.missing.length).padStart(4)}  ${statusOf(r)}`
    )
  }
  const samples = rows.filter((r) => r.missing.length)
  if (samples.length) {
    out.push('')
    out.push('新侧缺的 key（每个对象最多列 3 个）与条数：')
    for (const r of samples) {
      const shown = r.missing.slice(0, 3).map((k) => k.replace(/:(?:[0-9a-f]{8,}|[A-Za-z0-9_-]{8,})/g, ':<…>'))
      out.push(`  ${r.className}/${r.name}  ${r.missing.length} 条：${shown.join('  ')}${r.missing.length > 3 ? '  …' : ''}`)
    }
  }
  out.push('')
  out.push(`合计：待写 ${total} 条，${done} 个对象新侧已完整（apply 会跳过，不覆盖）。`)
  out.push(total ? '下一步：同一份计划加 --apply 真写（写完 --verify 对账）。' : '两侧已一致，不需要 --apply。')
  return { rows, total, done, text: out.join('\n') }
}

function journalPath(opts) {
  if (opts.journal) return opts.journal
  return join(tmpdir(), 'familiar-share-migrate', `journal-${opts.to}.jsonl`)
}

function appendJournal(path, rec) {
  try {
    mkdirSync(dirname(path), { recursive: true })
    appendFileSync(path, JSON.stringify({ t: new Date().toISOString(), ...rec }) + '\n')
  } catch { /* 账本是便利，不是判据：写不了也不拦迁移 */ }
}

// 头部一行说清两边各打哪个地址：桥只读写它自己所在脚本的存储，两侧共用一个地址是「演练」不是「搬迁」。
function bridgeLine(ctx) {
  const warn = ctx.sameBase
    ? '  ⚠ 两侧打印同一个 base：桥只读写它自己所在脚本的存储，这种用法只适合本机 stub 演练，真搬迁要给 --api-base-from / --api-base-to'
    : ''
  return `迁移桥：旧 ${ctx.apiBaseFrom}（脚本 ${ctx.from}）→ 新 ${ctx.apiBaseTo}（脚本 ${ctx.to}）${warn}`
}

// 一批 restore 的切法：条数与字节双上限。桥那边单批 5000 条 / 请求体 1 MiB，超了整批 413 且一条不写，
// 所以按 1000 条 / 512 KiB 切，逐批发、逐批累计 —— 半路失败时已写进去的批次不用重来。
export function batchEntries(entries, maxItems = BATCH_ITEMS, maxBytes = BATCH_BYTES) {
  const batches = []
  let cur = [], bytes = 2 // '{}' 之外的 {"entries":[...]} 这点壳子忽略不计，这里只是别从 0 起算太乐观
  for (const e of entries) {
    const n = Buffer.byteLength(JSON.stringify(e)) + 1
    if (cur.length && (cur.length >= maxItems || bytes + n > maxBytes)) { batches.push(cur); cur = []; bytes = 2 }
    cur.push(e)
    bytes += n
  }
  if (cur.length) batches.push(cur)
  return batches
}

async function apply(ctx, rows) {
  const jp = journalPath(ctx.opts)
  const done = []
  const failed = []
  const lines = [`--apply：旧脚本 ${ctx.fromCfg.name} → 新脚本 ${ctx.toCfg.name}（账本 ${jp}）`, bridgeLine(ctx)]
  appendJournal(jp, { action: 'start', from: ctx.fromCfg.name, to: ctx.toCfg.name, objects: rows.length })
  outer:
  for (const r of rows) {
    const tag = `[${r.seq}/${rows.length}] ${r.className}/${r.name}`
    if (r.missing.length === 0) {
      lines.push(`${tag} 新侧已完整，跳过（不覆盖）`)
      appendJournal(jp, { action: 'skip', object: tag, old: r.oldCount, new: r.newCount })
      done.push({ object: tag, written: 0, skipped: 0, note: 'skip' })
      continue
    }
    try {
      const oldEntries = await ctx.fromBridge.dump(r.className, r.name)
      const byKey = new Map(oldEntries.map((e) => [e.key, e]))
      const payload = r.missing.map((k) => byKey.get(k)).filter(Boolean)
      if (payload.length !== r.missing.length) {
        const lost = r.missing.filter((k) => !byKey.has(k))
        throw new CliError(`两侧列举不一致：keys 说有 ${r.missing.length} 条要写，dump 只给了 ${payload.length} 条（缺 ${lost.slice(0, 3).join(', ')}）`, EX_FAIL)
      }
      if (ctx.opts.exportDir) {
        mkdirSync(ctx.opts.exportDir, { recursive: true })
        const f = join(ctx.opts.exportDir, `${r.className}-${r.name}.json`)
        writeFileSync(f, JSON.stringify({ script: ctx.fromCfg.name, className: r.className, name: r.name, entries: payload }, null, 1) + '\n')
      }
      const batches = batchEntries(payload)
      let written = 0, skipped = 0, sent = 0
      for (let i = 0; i < batches.length; i++) {
        try {
          const res = await ctx.toBridge.restore(r.toClassName, r.name, batches[i])
          written += res.written
          skipped += res.skipped
          sent = i + 1
          appendJournal(jp, { action: 'restore', object: tag, batch: `${i + 1}/${batches.length}`, entries: batches[i].length, ...res })
        } catch (e) {
          // 某批失败即停：已经写进去的批次不回滚（only_missing 让重跑只补缺），把进度说清楚
          failed.push({ object: tag, error: e.message, batchesDone: sent, batchesTotal: batches.length, written, skipped })
          appendJournal(jp, { action: 'fail', object: tag, batch: `${i + 1}/${batches.length}`, batchesDone: sent, error: String(e.message || e) })
          lines.push(`${tag} 第 ${i + 1}/${batches.length} 批失败（已成功 ${sent} 批，written=${written} skipped=${skipped}）：${e.message}`)
          break outer
        }
      }
      lines.push(`${tag} 写 ${payload.length} 条 → ${batches.length} 批，written=${written} skipped=${skipped}${batches.length > 1 ? `（每批 ≤${BATCH_ITEMS}）` : ''}`)
      done.push({ object: tag, written, skipped, batches: batches.length })
    } catch (e) {
      failed.push({ object: tag, error: e.message })
      appendJournal(jp, { action: 'fail', object: tag, error: String(e.message || e) })
      lines.push(`${tag} 失败：${e.message}`)
      break outer // 失败即停；已完成清单在下面，同一命令再跑会跳过已完整的对象
    }
  }
  lines.push('')
  lines.push(`已完成 ${done.filter((d) => d.note !== 'skip').length} 个对象（另有 ${done.filter((d) => d.note === 'skip').length} 个本来已完整）：`)
  for (const d of done) lines.push(`  ${d.object}${d.note === 'skip' ? '（跳过）' : `  written=${d.written} skipped=${d.skipped}${d.batches > 1 ? ` 批数=${d.batches}` : ''}`}`)
  if (failed.length) {
    lines.push(`失败 ${failed.length} 个：${failed.map((f) => f.object + (f.batchesTotal ? `（第 ${f.batchesDone + 1}/${f.batchesTotal} 批）` : '')).join(', ')}`)
    lines.push('续跑：重跑同一条 --apply 命令即可 —— 新侧已有记录的对象/批次会被跳过，不覆盖；账本里留着上面这份清单。')
    return { ok: false, text: lines.join('\n'), done, failed, journal: jp }
  }
  lines.push('全部对象已对齐。下一步：同一条命令换 --verify 对账（条数 + key 集合摘要 + 值摘要）。')
  return { ok: true, text: lines.join('\n'), done, failed, journal: jp }
}

async function verify(ctx, rows) {
  const lines = [`--verify：旧脚本 ${ctx.fromCfg.name} → 新脚本 ${ctx.toCfg.name}`, bridgeLine(ctx), '']
  lines.push('对象                              旧  新  旧⊆新  key 摘要         值摘要')
  const bad = []
  for (const r of rows) {
    const oldEntries = await ctx.fromBridge.dump(r.className, r.name)
    const newEntries = await ctx.toBridge.dump(r.toClassName, r.name)
    const newMap = new Map(newEntries.map((e) => [e.key, e.value]))
    const missing = oldEntries.filter((e) => !newMap.has(e.key)).map((e) => e.key)
    const extra = [...newMap.keys()].filter((k) => !oldEntries.some((e) => e.key === k))
    const oldSorted = oldEntries.map((e) => e.key).sort()
    const keyDigest = digestOf(oldSorted)
    const keptKeyDigest = digestOf(oldSorted.filter((k) => newMap.has(k)))
    const valDigestOld = digestOf(oldEntries.slice().sort((a, b) => (a.key < b.key ? -1 : 1)).map((e) => `${e.key}=${canon(e.value)}`))
    const valDigestNew = digestOf(oldEntries.slice().sort((a, b) => (a.key < b.key ? -1 : 1)).filter((e) => newMap.has(e.key)).map((e) => `${e.key}=${canon(newMap.get(e.key))}`))
    const keysOk = missing.length === 0
    const valsOk = valDigestOld === valDigestNew
    const label = `${r.className}/${r.name}`.padEnd(33)
    lines.push(`${label} ${String(oldEntries.length).padStart(3)} ${String(newEntries.length).padStart(3)}  ${keysOk ? ' ok ' : ' 缺 '}   ${keyDigest}=${keptKeyDigest}  ${valsOk ? 'ok' : '不一致'}`)
    if (!keysOk) bad.push({ label: label.trim(), why: `新侧缺 ${missing.length} 条：${missing.slice(0, 5).join(', ')}${missing.length > 5 ? ' …' : ''}` })
    else if (!valsOk) bad.push({ label: label.trim(), why: '同 key 的值不一致（新侧被改过，或迁移时值被截断）' })
    if (keysOk && extra.length) lines.push(`${' '.repeat(35)}新侧多 ${extra.length} 条（切换后新建的口令/记录，属正常）`)
  }
  lines.push('')
  if (bad.length) {
    lines.push(`不一致 ${bad.length} 个对象：`)
    for (const b of bad) lines.push(`  ${b.label}：${b.why}`)
    lines.push('处理：修好桥/权限后重跑 --apply（只补缺的 key，不覆盖已有的），再跑 --verify。')
    return { ok: false, text: lines.join('\n'), bad }
  }
  lines.push('全部对象：旧侧每一条 key 都在新侧，值摘要一致。这一步过了才允许切流量。')
  return { ok: true, text: lines.join('\n'), bad: [] }
}

function canon(v) {
  if (v === null || typeof v !== 'object') return JSON.stringify(v)
  if (Array.isArray(v)) return `[${v.map(canon).join(',')}]`
  const keys = Object.keys(v).sort()
  return `{${keys.map((k) => `${JSON.stringify(k)}:${canon(v[k])}`).join(',')}}`
}

// ---------- CLI ----------

const USAGE = `用法：node relay/share/migrate_do.mjs [--dry-run | --apply | --verify] [选项]

  --dry-run              （默认）只读两侧、只打印计划，不发任何写请求
  --apply                真写：逐对象导出旧侧 → 写进新侧；失败即停，重跑续上
  --verify               对账：条数 + key 集合摘要 + 值摘要
  --api-base-from <url>  旧脚本那份迁移桥（导出侧）。默认 = --api-base
  --api-base-to <url>    新脚本那份迁移桥（导入与对账侧）。默认 = --api-base
  --api-base <url>       两侧共用的地址（默认 http://127.0.0.1:8787）。
                         真搬迁必须给 from/to 两个：桥只能读写它自己所在脚本的存储，
                         共用会让 --to 的写落进旧库、「新列全 0」假性成立
  --allow-same-base      明确接受两侧同一个 base（只用于本机 stub 演练；--apply/--verify 不给就拒跑）
  --account <id>         账号（默认环境变量 CLOUDFLARE_ACCOUNT_ID）
  --from <script>        旧脚本名（默认读 relay/share/wrangler.legacy.jsonc）
  --to <script>          新脚本名（默认读 relay/share/wrangler.jsonc）
  --hosts <a,b,c>        直接指定分享方对象名（默认从旧侧索引的 c: 条目里取 owner）
  --only <a,b,c>         只处理这些分享方（不动索引）
  --limit <n>            最多处理前 n 个对象
  --export-dir <dir>     --apply 时把每个对象的导出内容另存一份（备份产物）
  --journal <path>       账本（默认 <tmpdir>/familiar-share-migrate/journal-<to>.jsonl）
  --json                 结果另打一行 JSON（机器读）
  --timeout <ms>         单次请求超时（默认 30000）
  -h, --help             这份说明

环境：CLOUDFLARE_API_TOKEN（桥的 bearer，只判断有没有，不打印）、CLOUDFLARE_ACCOUNT_ID。
迁移桥的端点约定写在本文件头 BRIDGE_CONTRACT，可执行规格见 relay/share/migrate_do.test.mjs 里的 stub。`

function parseArgs(argv) {
  const o = { mode: null, apiBase: 'http://127.0.0.1:8787', apiBaseFrom: '', apiBaseTo: '', allowSameBase: false, account: '', from: '', to: '', hosts: null, only: null, limit: 0, exportDir: '', journal: '', json: false, timeout: 30_000 }
  const need = (k, v) => { if (v === undefined || v.startsWith('--')) throw new CliError(`${k} 需要值`, EX_USAGE); return v }
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i]
    switch (a) {
      case '--dry-run': o.mode = setMode(o.mode, 'dry-run'); break
      case '--apply': o.mode = setMode(o.mode, 'apply'); break
      case '--verify': o.mode = setMode(o.mode, 'verify'); break
      case '--api-base': o.apiBase = need(a, argv[++i]); break
      case '--api-base-from': o.apiBaseFrom = need(a, argv[++i]); break
      case '--api-base-to': o.apiBaseTo = need(a, argv[++i]); break
      case '--allow-same-base': o.allowSameBase = true; break
      case '--account': o.account = need(a, argv[++i]); break
      case '--from': o.from = need(a, argv[++i]); break
      case '--to': o.to = need(a, argv[++i]); break
      case '--hosts': o.hosts = need(a, argv[++i]).split(',').map((s) => s.trim()).filter(Boolean); break
      case '--only': o.only = need(a, argv[++i]).split(',').map((s) => s.trim()).filter(Boolean); break
      case '--limit': o.limit = Number(need(a, argv[++i])); break
      case '--export-dir': o.exportDir = need(a, argv[++i]); break
      case '--journal': o.journal = need(a, argv[++i]); break
      case '--json': o.json = true; break
      case '--timeout': o.timeout = Number(need(a, argv[++i])); break
      case '-h': case '--help': o.help = true; break
      default: throw new CliError(`不认识的参数：${a}`, EX_USAGE)
    }
  }
  if (!o.mode) o.mode = 'dry-run'
  if (!Number.isFinite(o.limit) || o.limit < 0) throw new CliError('--limit 要是非负整数', EX_USAGE)
  if (!Number.isFinite(o.timeout) || o.timeout <= 0) throw new CliError('--timeout 要是正整数', EX_USAGE)
  return o
}

function setMode(cur, next) {
  if (cur && cur !== next) throw new CliError(`--${cur} 与 --${next} 不能同时用（一次只做一件事）`, EX_USAGE)
  return next
}

async function main(argv = process.argv.slice(2)) {
  const opts = parseArgs(argv)
  if (opts.help) { process.stdout.write(USAGE + '\n'); return 0 }

  // 两侧各打哪个地址：默认都等于 --api-base（向后兼容）。
  const baseFrom = opts.apiBaseFrom || opts.apiBase
  const baseTo = opts.apiBaseTo || opts.apiBase

  // 官方 API 上没有 DO 存储读写端点。说清楚，别让人以为换个 --api-base 就能直连。
  const checkBase = (flag, val) => {
    let u
    try { u = new URL(val) } catch { throw new CliError(`${flag} 不是合法 URL：${val}`, EX_USAGE) }
    if (!/^https?:$/.test(u.protocol)) throw new CliError(`${flag} 只支持 http/https：${val}`, EX_USAGE)
    if (/(^|\.)api\.cloudflare\.com$/i.test(u.hostname)) {
      throw new CliError(
        'api.cloudflare.com 不提供 Durable Object 存储的读写（/workers/scripts/<script>/ 下只有内容、设置、部署、定时、tail），' +
        'DO 数据只能由脚本自己内部读写。base 要指向迁移桥：它随 worker.js 发布，设了 MIGRATE_TOKEN 才启用' +
        '（旧脚本和新脚本各一份，各自指向自己）。见 relay/share/MIGRATION.md「迁移桥」。', EX_USAGE)
    }
    return val.replace(/\/+$/, '')
  }
  const apiBaseFrom = checkBase('--api-base-from', baseFrom)
  const apiBaseTo = checkBase('--api-base-to', baseTo)

  // 桥只读写它自己所在脚本的存储，脚本名段既不校验也不切换。两侧同一个 base ⇒ --to 的写落进旧库，
  // 干跑会显示「新侧已完整」（假性成立），所以写/对账必须先明确接受这种演练用法。
  const sameBase = apiBaseFrom === apiBaseTo
  if (sameBase && opts.mode !== 'dry-run' && !opts.allowSameBase) {
    throw new CliError(
      `--${opts.mode} 的两侧打的是同一个 base（${apiBaseFrom}）：桥只能读写它自己所在脚本的存储，` +
      '这样 --to 的写会落进旧库，「新侧已完整」也会假性成立。真搬迁要给两个地址：' +
      '--api-base-from <旧脚本> --api-base-to <新脚本>；本机 stub 演练确实只有一个进程时加 --allow-same-base。', EX_USAGE)
  }

  const toCfg = readScriptConfig(NEW_CONFIG)
  const fromCfg = readScriptConfig(LEGACY_CONFIG)
  const from = opts.from || fromCfg.name
  const to = opts.to || toCfg.name
  if (from === to) throw new CliError(`旧脚本名和新脚本名一样（${to}）：没有要搬的东西。检查 wrangler.legacy.jsonc 与 wrangler.jsonc 的 name`, EX_USAGE)
  opts.from = from
  opts.to = to

  const token = process.env.CLOUDFLARE_API_TOKEN || ''
  if (!token) throw new CliError('环境变量 CLOUDFLARE_API_TOKEN 没设（迁移桥的 bearer；本工具不读 ops/secrets）', EX_USAGE)
  const account = opts.account || process.env.CLOUDFLARE_ACCOUNT_ID || ''
  if (!account) throw new CliError('没有账号：设 CLOUDFLARE_ACCOUNT_ID 或传 --account', EX_USAGE)

  const fromBridge = makeBridge({ base: apiBaseFrom, account, token, script: from, timeoutMs: opts.timeout })
  const toBridge = makeBridge({ base: apiBaseTo, account, token, script: to, timeoutMs: opts.timeout })
  const warn = (m) => process.stderr.write(`注意：${m}\n`)

  const ctx = { fromCfg, toCfg, from, to, account, apiBaseFrom, apiBaseTo, sameBase, opts, fromBridge, toBridge, warn }
  if (sameBase && opts.mode === 'dry-run') warn(`两侧打同一个 base（${apiBaseFrom}）：桥只读写它自己所在脚本的存储，这次干跑的「新侧」与「旧侧」其实是同一份存储，只适合本机演练。`)

  ctx.objects = []
  if (!(opts.mode === 'verify' && opts.hosts)) {
    const indexEntries = await fetchIndex(ctx)
    const hosts = opts.hosts || hostsFromIndex(indexEntries, warn)
    if (!hosts.length) throw new CliError(`旧侧索引 ${classFor(fromCfg, INDEX_BINDING)}/${INDEX_OBJECT} 里没有 ${INDEX_KEY_PREFIX}* 条目：要么没搬过分享方，要么旧脚本名/账号不对`, EX_FAIL)
    let objs = planObjects({ fromCfg, toCfg, indexEntries, hosts })
    if (opts.only) objs = objs.filter((o) => o.kind === 'host' && opts.only.includes(o.name))
    if (opts.limit) objs = objs.slice(0, opts.limit)
    ctx.objects = objs
  } else {
    let objs = planObjects({ fromCfg, toCfg, indexEntries: [], hosts: opts.hosts })
    if (opts.only) objs = objs.filter((o) => o.kind === 'host' && opts.only.includes(o.name))
    if (opts.limit) objs = objs.slice(0, opts.limit)
    ctx.objects = objs
  }
  if (!ctx.objects.length) throw new CliError('没有要处理的对象（--only/--limit 把计划筛空了？）', EX_USAGE)

  let res
  if (opts.mode === 'dry-run') res = await dryRun(ctx)
  else if (opts.mode === 'apply') res = await apply(ctx, await surveyKeys(ctx.objects, ctx))
  else res = await verify(ctx, ctx.objects)

  process.stdout.write(res.text + '\n')
  const st = { reads: fromBridge.stat.reads + toBridge.stat.reads, writes: fromBridge.stat.writes + toBridge.stat.writes, retries: fromBridge.stat.retries + toBridge.stat.retries }
  process.stdout.write(`桥调用：读 ${st.reads} 次，写 ${st.writes} 次${st.retries ? `，429 重试 ${st.retries} 次` : ''}\n`)
  if (opts.json) {
    process.stdout.write(JSON.stringify({
      mode: opts.mode, from, to, account, apiBaseFrom, apiBaseTo, sameBase,
      writes: fromBridge.stat.writes + toBridge.stat.writes,
      ok: opts.mode === 'dry-run' ? true : !!res.ok,
      pending: opts.mode === 'dry-run' ? res.total : undefined,
      failed: res.failed?.map((f) => f.object) ?? undefined,
      mismatched: res.bad?.map((b) => b.label) ?? undefined,
    }) + '\n')
  }
  if (opts.mode === 'dry-run') return 0
  return res.ok ? 0 : EX_FAIL
}

const isMain = (() => {
  try { return import.meta.url === pathToFileURL(process.argv[1] || '').href } catch { return false }
})()

if (isMain) {
  main().then((code) => { process.exitCode = code }).catch((e) => {
    const code = e instanceof CliError ? e.code : EX_FAIL
    process.stderr.write(`失败：${e?.message || e}\n`)
    process.exitCode = code
  })
}

export { BRIDGE_CONTRACT, INDEX_BINDING, INDEX_OBJECT, HOST_BINDING, main, makeBridge, planObjects, hostsFromIndex, digestOf }
