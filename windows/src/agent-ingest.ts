// 读这台 Windows 电脑上其他 AI 工具（Claude Code / Codex / Cursor …）的会话，传给 Core 解析（proto/CONTRACT.md「其他 agent 会话摄取」、docs/design/agent-ingest-client.md）。
// 壳只做「按 Core 下发的发现表找文件、按 Core 给的偏移读新增的整行、按 Core 给的规则裁剪、raw deflate 后上传」；解析、分段、去重、水位都在 Core。
// 连 Core 的 WS 在页面里：调用经 preload 转给页面（web lib/agentRelay.ts，只放行 agents.ingest.plan / diff / push）。
// 节奏：从新到旧读；大文件一段段读（每段 chunk_bytes、切在换行上），读完一段接着读下一段；每批之间歇 Core 给的 wait_ms，
//   Core 说 yield（用户正在用 / 后台总暂停）就结束这一轮，下一轮从 Core 记的偏移接着读。
// .jsonl.zst / .jsonl.zstd 归档：边解压边读，偏移按解压后的字节算（node:zlib 的 zstd，同 Orca）；SQLite 来源用 node:sqlite（同 Orca，Electron 43 / Node 24 自带）。
// 下面几段搬自 Orca（MIT，Copyright (c) 2026 Lovecast Inc.，https://github.com/stablyai/orca @ 2bb20586ebc39d605e16d95f57420e20a16e7485，
// 许可证原文 third_party/orca/LICENSE，搬了什么见 third_party/orca/agent-ingest.md）：
//   forEachSessionFile ← src/main/ai-vault/session-scanner-discovery.ts（改：谓词换成 Core 下发的 match，去掉 WSL 闸门和 issues）
//   NewestFiles ← src/main/ai-vault/session-newest-files.ts SessionNewestFiles（改名，逻辑原样）
//   createConcurrencyGate ← src/main/ai-vault/remote-session-scan-concurrency.ts（原样）
//   readRange ← src/main/ai-vault/local-log-tail-reader.ts readLocalLogTailRange（改：读到最后一个换行为止，截短时让 Core 从头读）
//   openSqliteReadonly ← src/main/ai-vault/session-scanner-opencode-sqlite-open.ts（改：node:sqlite DatabaseSync，只读 + query_only）
//   zstdTranscriptStream ← src/main/native-chat/transcript-zstd-decompression.ts（@ 0184d8187de369349ac447bb50fa0b7f9c68a4f2，原样）
import { createReadStream } from 'node:fs'
import { open, readdir, stat } from 'node:fs/promises'
import { join } from 'node:path'
import { pipeline, type Readable } from 'node:stream'
import { createZstdDecompress, deflateRawSync } from 'node:zlib'

export type Match = { exts: string[]; seg: string; names: string[]; prefix: string; skip_dirs: string[] }
export type Rules = { keep: Record<string, string[]>[]; drop: string[]; cap_in?: string[]; cap: number }
export type Query = { sql: string; params: unknown[]; cursor: Record<string, unknown> }
export type PlanSource = { id: string; agent: string; name: string; fmt: 'jsonl' | 'json' | 'sqlite'; roots: string[]; match: Match; lines?: Rules; sqlite?: Record<string, Query> }
export type Limits = { chunk_bytes: number; push_bytes: number; push_files: number; diff_page: number; sql_limit: number; whole_bytes: number }
export type Advice = { wait_ms?: number; yield?: boolean }
export type Plan = { on: boolean; reason?: string; sources: PlanSource[]; limits: Limits; advice?: Advice; env_keys?: string[] }
export type Call = (method: string, params: Record<string, unknown>) => Promise<any>
type FileWithMtime = { path: string; mtimeMs: number; size: number }

/** 一行超过一块还没遇到换行时，最多再往后找这么多字节；再长的行跳过 */
const MAX_LINE = 64 * 1024 * 1024

// ---------- 发现（Orca forEachSessionFile / isDiscoverableSessionFile） ----------
/** 这份文件是不是这条来源的会话：同 Core sources.Source.accepts（skip_dirs 在遍历时已整棵跳过） */
export function accepts(m: Match, path: string): boolean {
  const p = path.replace(/\\/g, '/')
  if (!m.exts.some((e) => p.endsWith(e))) return false
  const base = p.slice(p.lastIndexOf('/') + 1)
  return (!m.seg || p.includes(`/${m.seg}/`)) && (!m.names.length || m.names.includes(base)) && base.startsWith(m.prefix)
}

/** Streams matches to `onFile` so a bounded consumer never retains the whole tree. */
export async function forEachSessionFile(dirPath: string, m: Match, onFile: (path: string) => Promise<void>, signal?: AbortSignal): Promise<void> {
  signal?.throwIfAborted()
  let entries
  try {
    entries = await readdir(dirPath, { withFileTypes: true })
  } catch {
    return
  }
  for (const entry of entries) {
    signal?.throwIfAborted()
    const fullPath = join(dirPath, entry.name)
    if (entry.isDirectory()) {
      // Skip whole subtrees an agent never wants (e.g. subagent transcripts), avoiding the readdir cost of descending into them.
      if (!m.skip_dirs.includes(entry.name)) await forEachSessionFile(fullPath, m, onFile, signal)
      continue
    }
    if (entry.isFile() && accepts(m, fullPath)) {
      await onFile(fullPath)
    }
  }
}

/** Retain only the requested newest files, preserving traversal order on ties.（Orca SessionNewestFiles） */
export class NewestFiles {
  private readonly files: FileWithMtime[] = []
  private readonly limit: number

  constructor(limit: number) {
    this.limit = Number.isFinite(limit) ? Math.max(0, Math.trunc(limit) || 0) : Infinity
  }

  add(file: FileWithMtime): void {
    // The backfill enumerates with no limit; skip the insert search entirely.
    if (!Number.isFinite(this.limit)) {
      this.files.push(file)
      return
    }
    if (this.limit <= 0) return
    const last = this.files.at(-1)
    if (this.files.length >= this.limit && last && file.mtimeMs <= last.mtimeMs) return
    let low = 0
    let high = this.files.length
    while (low < high) {
      const middle = (low + high) >>> 1
      if (this.files[middle].mtimeMs >= file.mtimeMs) low = middle + 1
      else high = middle
    }
    this.files.splice(low, 0, file)
    if (this.files.length > this.limit) this.files.pop()
  }

  get size(): number {
    return this.files.length
  }

  /** The unbounded path appends in traversal order, so the sort is not redundant. */
  newest(): FileWithMtime[] {
    return [...this.files].sort((a, b) => b.mtimeMs - a.mtimeMs)
  }
}

/** 一条来源在这台机器上的全部会话文件，从新到旧；stat 共用一个并发上限 */
export async function discover(src: PlanSource, gate = createConcurrencyGate(8), signal?: AbortSignal): Promise<FileWithMtime[]> {
  const out = new NewestFiles(Infinity)
  for (const root of src.roots) {
    await forEachSessionFile(root, src.match, async (p) => {
      const st = await gate(() => stat(p)).catch(() => null)
      if (st?.isFile()) out.add({ path: p, mtimeMs: st.mtimeMs, size: st.size })
    }, signal)
  }
  return out.newest()
}

/** 这条来源要扫的根目录。DSH 的 `DSH_HOME` 指向临时目录时 Core 下发的 roots 只有临时目录，
 *  这里补上家目录默认的 `~/.dsh/sessions`（Windows `%USERPROFILE%\.dsh\sessions`）和显式的 `DSH_HOME/sessions`，去重后一起扫 */
export function rootsFor(src: PlanSource, home: string, env: Record<string, string | undefined>): string[] {
  if (src.id !== 'dsh' && src.agent !== 'dsh') return src.roots
  const roots = [...src.roots]
  if (home) roots.push(join(home, '.dsh', 'sessions'))
  if (env.DSH_HOME) roots.push(join(env.DSH_HOME, 'sessions'))
  const seen = new Set<string>()
  const out: string[] = []
  for (const p of roots) {
    const key = p.replace(/[\\/]+$/, '')
    if (seen.has(key)) continue
    seen.add(key)
    out.push(p)
  }
  return out
}

// ---------- 并发上限（Orca createConcurrencyGate） ----------
export function createConcurrencyGate(maxInFlight: number): <T>(run: () => Promise<T>) => Promise<T> {
  const limit = Math.max(1, Math.floor(maxInFlight))
  const waiting: (() => void)[] = []
  let inFlight = 0

  return async <T>(run: () => Promise<T>): Promise<T> => {
    if (inFlight < limit) {
      inFlight++
    } else {
      // The releasing call hands its slot over directly, so a queued caller can never race a fresh one into an over-limit slot.
      await new Promise<void>((resolve) => waiting.push(resolve))
    }
    try {
      return await run()
    } finally {
      const next = waiting.shift()
      if (next) next()
      else inFlight--
    }
  }
}

// ---------- 读（Orca readLocalLogTailRange） ----------
/** 从 offset 读到这一块里最后一个换行（含）。end = 读到哪；reset = 文件比 offset 短了（被截短 / 重写），要从 0 读。
 *  一整块里都没有换行（单行超过一块）：继续往后找换行，超过 MAX_LINE 的行整行跳过（buf 为空、end 越过它） */
export async function readRange(path: string, offset: number, chunk: number): Promise<{ buf: Buffer; end: number; size: number; mtimeMs: number; reset: boolean }> {
  if (!Number.isSafeInteger(offset) || offset < 0) throw new Error('bad offset')
  const handle = await open(path, 'r')
  try {
    const st = await handle.stat()
    if (!st.isFile()) throw new Error('not a file')
    if (offset > st.size) return { buf: Buffer.alloc(0), end: 0, size: st.size, mtimeMs: st.mtimeMs, reset: true }
    let want = Math.min(chunk, st.size - offset)
    for (;;) {
      const buf = Buffer.allocUnsafe(want)
      const { bytesRead } = want > 0 ? await handle.read(buf, 0, want, offset) : { bytesRead: 0 }
      const got = buf.subarray(0, bytesRead)
      const nl = got.lastIndexOf(0x0a)
      if (nl >= 0) return { buf: got.subarray(0, nl + 1), end: offset + nl + 1, size: st.size, mtimeMs: st.mtimeMs, reset: false }
      if (offset + bytesRead >= st.size) return { buf: Buffer.alloc(0), end: offset, size: st.size, mtimeMs: st.mtimeMs, reset: false }  // 最后一行还没写完
      if (want >= MAX_LINE) return { buf: Buffer.alloc(0), end: await skipLine(handle, offset + want, st.size), size: st.size, mtimeMs: st.mtimeMs, reset: false }
      want = Math.min(want * 4, MAX_LINE, st.size - offset)
    }
  } finally {
    await handle.close()
  }
}

async function skipLine(handle: import('node:fs/promises').FileHandle, from: number, size: number): Promise<number> {
  const buf = Buffer.allocUnsafe(1024 * 1024)
  for (let pos = from; pos < size; pos += buf.length) {
    const { bytesRead } = await handle.read(buf, 0, buf.length, pos)
    const i = buf.subarray(0, bytesRead).indexOf(0x0a)
    if (i >= 0) return pos + i + 1
    if (!bytesRead) break
  }
  return from
}

// ---------- .jsonl.zst / .jsonl.zstd（Orca zstdTranscriptStream） ----------
/** Pipes raw compressed bytes through the zstd decoder; errors on the raw stream surface on the output. */
export function zstdTranscriptStream(raw: Readable): Readable {
  const decoder = createZstdDecompress()
  // pipeline links lifetimes so an early close of the decoded stream releases the raw stream's fd.
  pipeline(raw, decoder, () => undefined)
  return decoder
}

export type Segment = { buf: Buffer; offset: number; end: number; eof: boolean; reset: boolean }

/** 压缩会话归档的后缀：Codex 用 `.jsonl.zst`，DSH 用 `.jsonl.zstd`——同一个解压流读法。
 *  与 Core `agent_ingest/scanner.py` 的 `ZST_SUFFIXES`、macOS `IngestAgents.swift` 同一份判据：只认 `.zst` 会把
 *  DSH 的 `.jsonl.zstd` 当纯文本读（解压后全是乱码、还可能把错的水位推上去）。 */
export const ZST_SUFFIXES = ['.zst', '.zstd']
/** 大小写**敏感**，与 Core `scanner._is_archive` 的 `path.endswith(ZST_SUFFIXES)` 同口径：
 *  Core 下发的 `match.exts` 也是大小写敏感的（`.JSONL.ZSTD` 连 accepts 都进不来），两侧同口径比各自宽容更好核对。 */
export const isZstPath = (path: string): boolean => ZST_SUFFIXES.some((s) => (path || '').endsWith(s))

/** 边解压边读一份压缩归档：从解压后的 offset 起，一段最多 chunk 字节、切在最后一个换行；一行比一段长就带上这一整行，超过 MAX_LINE 的行跳过。
 *  只留当前这一段，读过的扔掉。每段的 offset 都是上一段的 end（Core 的水位）。解压到底时 eof（最后没换行的半行不要）；
 *  解压后比 offset 还短（归档被重写）时 reset，从 0 读；归档坏了就读到坏处为止、当作到底 */
export async function* zstSegments(path: string, offset: number, chunk: number): AsyncGenerator<Segment> {
  const stream = zstdTranscriptStream(createReadStream(path))
  let pos = 0, start = offset, parts: Buffer[] = [], held = 0, hasNl = false, skipping = false
  const take = (): Segment | null => {  // 攒够一段且里面有换行：切出一段
    if (held < chunk || !hasNl) return null
    const all = parts.length === 1 ? parts[0] : Buffer.concat(parts)
    let cut = all.subarray(0, chunk).lastIndexOf(0x0a) + 1
    if (!cut) cut = all.indexOf(0x0a) + 1
    const seg = { buf: all.subarray(0, cut), offset: start, end: start + cut, eof: false, reset: false }
    start += cut; parts = [all.subarray(cut)]; held = all.length - cut; hasNl = parts[0].includes(0x0a)
    return seg
  }
  try {
    for await (const c of stream as AsyncIterable<Buffer>) {
      let b = c
      if (pos + b.length <= offset) { pos += b.length; continue }  // 已读过的
      if (pos < offset) b = b.subarray(offset - pos)
      pos += c.length
      if (skipping) {
        const i = b.indexOf(0x0a)
        if (i < 0) continue
        const from = start
        start = pos - b.length + i + 1; skipping = false; b = b.subarray(i + 1)
        yield { buf: Buffer.alloc(0), offset: from, end: start, eof: false, reset: false }
      }
      if (!b.length) continue
      parts.push(b); held += b.length; hasNl ||= b.includes(0x0a)
      for (let s = take(); s; s = take()) yield s
      if (held >= MAX_LINE && !hasNl) { skipping = true; parts = []; held = 0 }  // 超长的一行：丢掉已攒的，找到它的换行再报
    }
  } catch {
    // 坏归档：已解出的整行照传，当作读到底
  } finally {
    stream.destroy()
  }
  if (pos < offset) { yield { buf: Buffer.alloc(0), offset: 0, end: 0, eof: false, reset: true }; return }
  const all = Buffer.concat(parts)
  const cut = skipping ? 0 : all.lastIndexOf(0x0a) + 1
  yield { buf: all.subarray(0, cut), offset: start, end: start + cut, eof: true, reset: false }
}

// ---------- 裁剪（Core parse.trim_line 的同一套规则；JS 按 UTF-16 截，和 Core 按字符截在少数字符上差一两个字，Core 只取前 2000 字，不影响结果） ----------
function at(o: any, path: string): any {
  for (const k of path.split('.')) {
    if (!o || typeof o !== 'object' || Array.isArray(o)) return undefined
    o = o[k]
  }
  return o
}

/** 工具结果块（某个对象的 type 或 role 在 zones 里）里的字符串截到 n 字；说的话、工具参数不截 */
function capped(o: any, n: number, zones: string[], inside = false): any {
  if (typeof o === 'string') return inside && o.length > n ? o.slice(0, n) : o
  if (Array.isArray(o)) return o.map((x) => capped(x, n, zones, inside))
  if (o && typeof o === 'object') {
    const ins = inside || zones.includes(o.type) || zones.includes(o.role)
    return Object.fromEntries(Object.entries(o).map(([k, v]) => [k, capped(v, n, zones, ins)]))
  }
  return o
}

/** 一行 JSON：不要的回 null，要的去掉 drop 字段、工具结果块里的字符串截到 cap 字 */
export function trimLine(rules: Rules, obj: any): any | null {
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return null
  if (rules.keep.length && !rules.keep.some((g) => Object.entries(g).every(([k, vs]) => vs.includes(at(obj, k))))) return null
  const kept = Object.fromEntries(Object.entries(obj).filter(([k]) => !rules.drop.includes(k)))
  return capped(kept, rules.cap, rules.cap_in ?? [])
}

/** 一段整行 → 裁剪后的整行（坏行、不要的行去掉） */
export function trimLines(rules: Rules, buf: Buffer): Buffer {
  const out: string[] = []
  for (const line of buf.toString('utf8').split('\n')) {
    if (!line.trim()) continue
    let obj
    try { obj = JSON.parse(line) } catch { continue }
    const t = trimLine(rules, obj)
    if (t !== null) out.push(JSON.stringify(t) + '\n')
  }
  return Buffer.from(out.join(''), 'utf8')
}

export const deflate = (b: Buffer): string => deflateRawSync(b).toString('base64')

// ---------- SQLite（Orca openOpenCodeDatabaseReadonly） ----------
type Db = { prepare(sql: string): { all(...p: unknown[]): unknown[]; setReturnArrays?(on: boolean): void }; exec(sql: string): void; close(): void }
let sqliteMod: { DatabaseSync: new (p: string, o: Record<string, unknown>) => Db } | null | undefined

/** node:sqlite 有没有（Electron 43 自带的 Node 24 有；在更老的 Node 上跑单测时没有就跳过） */
export function sqliteAvailable(): boolean {
  if (sqliteMod === undefined) {
    try { sqliteMod = require('node:sqlite') } catch { sqliteMod = null }
  }
  return !!sqliteMod
}

/** 只读打开、再加 query_only，Core 给的 SELECT 写不了用户的库；结果按列顺序回数组 */
export function runQuery(dbPath: string, q: Query): unknown[][] {
  if (!sqliteAvailable()) throw new Error('sqlite_unavailable')
  const db = new sqliteMod!.DatabaseSync(dbPath, { readOnly: true, timeout: 1500 })
  try {
    db.exec('PRAGMA query_only = ON')
    const st = db.prepare(q.sql)
    return st.all(...q.params).map((r) => Object.values(r as Record<string, unknown>))
  } finally {
    db.close()
  }
}

// ---------- 一轮 ----------
export type Deps = {
  call: Call
  deviceId: string
  home: string
  env: Record<string, string | undefined>
  /** 报给 Core 的平台名（agents.ingest.plan）：Linux 包报 linux，其余报 windows；不给按本机平台算 */
  platform?: 'windows' | 'linux'
  sleep?: (ms: number) => Promise<void>
  signal?: AbortSignal
  log?: (msg: string) => void
}
export type RoundResult = { on: boolean; reason?: string; added: number; pushed: number; yielded: boolean; more: boolean }

const pause = (ms: number) => new Promise<void>((r) => setTimeout(r, ms))
/** 一轮里每个来源最多传几批就换下一个：几个 AI 工具轮着读，不是一个读完才轮到下一个（T-358，同 Mac AgentReader.turn） */
export const TURN = 3

/** 跨来源轮转游标与同一来源的明文/归档偏好：按设备+家目录记，跨 runRound 保留（同一台机器多轮接续） */
type RoundState = { nextSource?: string; preferArchive: Record<string, boolean> }
const roundStates = new Map<string, RoundState>()
function stateFor(d: Deps): RoundState {
  const key = `${d.deviceId}\0${d.home}`
  let st = roundStates.get(key)
  if (!st) {
    st = { preferArchive: {} }
    roundStates.set(key, st)
    if (roundStates.size > 64) {
      const first = roundStates.keys().next().value
      if (first !== undefined && first !== key) roundStates.delete(first)
    }
  }
  return st
}

/** 一轮：plan → 每条来源发现 → diff（分页）→ 读 / 裁剪 / 压缩 → push。more = 这一轮因为让路 / 上限没读完 */
export async function runRound(d: Deps): Promise<RoundResult> {
  const sleep = d.sleep ?? pause
  const res: RoundResult = { on: false, added: 0, pushed: 0, yielded: false, more: false }
  const platform = d.platform ?? (process.platform === 'linux' ? 'linux' : 'windows')
  let plan: Plan = await d.call('agents.ingest.plan', { device_id: d.deviceId, platform, home: d.home })
  const env = Object.fromEntries((plan.env_keys ?? []).filter((k) => d.env[k]).map((k) => [k, d.env[k] as string]))
  if (Object.keys(env).length) plan = await d.call('agents.ingest.plan', { device_id: d.deviceId, platform, home: d.home, env })
  res.on = plan.on
  res.reason = plan.reason
  if (!plan.on) return res
  const L = plan.limits
  let advice: Advice = plan.advice ?? {}
  const yieldNow = async (a: Advice | undefined): Promise<boolean> => {
    advice = a ?? advice
    if (advice.yield) { res.yielded = res.more = true; return true }
    if (advice.wait_ms) await sleep(Math.min(advice.wait_ms, 120_000))
    return !!d.signal?.aborted
  }
  const gate = createConcurrencyGate(8)
  const state = stateFor(d)
  const sources = plan.sources ?? []
  let start = 0
  if (state.nextSource) {
    const idx = sources.findIndex((s) => s.id === state.nextSource)
    if (idx >= 0) start = idx
  }
  for (let step = 0; step < sources.length; step++) {
    const idx = (start + step) % sources.length
    const src = sources[idx]
    if (d.signal?.aborted) break
    // 不管这次是读完、用完份额还是让路，游标都落到下一个来源：让路时只暂停本轮，
    // 下一轮从下一个来源接着推，排在后面的 dsh / workbuddy 不会被前面的来源反复饿死
    const nextId = sources[(idx + 1) % sources.length].id
    try {
      if (src.fmt === 'sqlite') {
        if (!sqliteAvailable()) continue
        let turns = 0
        let pending = false
        const dbs = Object.entries(src.sqlite ?? {})
        for (let i = 0; i < dbs.length; i++) {
          if (turns >= TURN) { pending = true; break }
          const [root, first] = dbs[i]
          const st = await stat(root).catch(() => null)
          if (!st?.isFile()) continue
          let q: Query | null = first
          while (q) {
            let item: Record<string, unknown>
            try { item = { rows: runQuery(root, q), cursor: q.cursor } } catch (e) { item = { error: String((e as Error).message ?? e).slice(0, 200) } }
            const r = await d.call('agents.ingest.push', { device_id: d.deviceId, db: [{ source: src.id, path: root, size: st.size, mtime: st.mtimeMs / 1000, ...item }] })
            res.added += r.added ?? 0; res.pushed++; turns++
            const got = r.db?.[0]
            q = got?.more ? got.query : null
            if (await yieldNow(r.advice)) return res
            if (turns >= TURN) {
              if (q) pending = true  // 还有下一批：让出本源，外层游标轮到下一个来源，下一轮接着读
              break
            }
          }
          if (turns >= TURN) {
            if (i + 1 < dbs.length) pending = true
            break
          }
        }
        if (pending) res.more = true
        continue
      }
      const roots = rootsFor(src, d.home, d.env)
      const files = await discover({ ...src, roots }, gate, d.signal)
      if (!files.length) continue
      await d.call('agents.ingest.diff', { device_id: d.deviceId, files: [], totals: { [src.id]: { files: files.length, oldest: files[files.length - 1].mtimeMs / 1000 } } })
      // 同一来源里增量明文和历史压缩归档交替优先：两类都有待读文件时，每读一轮就换另一类先推
      const pref = !!state.preferArchive[src.id]
      const archives = files.filter((f) => isZstPath(f.path))
      const plain = files.filter((f) => !isZstPath(f.path))
      if (archives.length && plain.length) state.preferArchive[src.id] = !pref
      const ordered = pref ? [...archives, ...plain] : [...plain, ...archives]
      let turns = 0
      for (let i = 0; i < ordered.length; i += L.diff_page) {
        const page = ordered.slice(i, i + L.diff_page)
        const byPath = new Map(page.map((f) => [f.path, f]))
        const r = await d.call('agents.ingest.diff', { device_id: d.deviceId, files: page.map((f) => ({ source: src.id, path: f.path, size: f.size, mtime: f.mtimeMs / 1000 })) })
        let batch: Record<string, unknown>[] = [], bytes = 0
        const flush = async (): Promise<boolean> => {
          if (!batch.length) return false
          const p = await d.call('agents.ingest.push', { device_id: d.deviceId, files: batch })
          res.added += p.added ?? 0; res.pushed++
          batch = []; bytes = 0; turns++
          return yieldNow(p.advice)
        }
        let cut = false
        for (const w of r.want ?? []) {
          if (turns >= TURN) { cut = true; break }  // 换来源只在两份文件之间：一份大文件这一轮照样读完
          const f = byPath.get(w.path)
          if (!f) continue
          // 大文件一段接一段：每段一份，攒满一批就传；读到的都先进这一批再传，让路时不丢已读的段
          const items = readWanted(src, f, w, L)
          for (;;) {
            let next: IteratorResult<Record<string, unknown>>
            try { next = await items.next() } catch (e) { d.log?.(`agent-ingest read ${src.id}: ${(e as Error).message}`); break }
            if (next.done) break
            batch.push(next.value); bytes += String(next.value.z ?? '').length
            if ((batch.length >= L.push_files || bytes >= L.push_bytes) && await flush()) { await items.return(undefined); return res }
          }
        }
        if (await flush()) return res
        if (cut || (turns >= TURN && i + L.diff_page < ordered.length)) { res.more = true; break }  // 这个来源这轮的份额用完：没传的下一轮 diff 还会要
      }
    } finally {
      state.nextSource = nextId
    }
  }
  return res
}

/** 让路时没读完的那份压缩归档：下一轮 Core 要的偏移正好是它读到的地方就接着用 */
let zstKeep: { key: string; next: number; it: AsyncGenerator<Segment> } | null = null

/** Core 要的一份文件 → 一段段要传的内容（读一段交出去一段，不攒整份）：.json 整份；.jsonl 从偏移按段读到最后一个换行；
 *  .jsonl.zst / .jsonl.zstd 边解压边按段读（判据见 isZstPath） */
async function* readWanted(src: PlanSource, f: FileWithMtime, w: any, L: Limits): AsyncGenerator<Record<string, unknown>> {
  const base = { source: src.id, path: f.path }
  const z = (buf: Buffer) => deflate(src.lines ? trimLines(src.lines, buf) : buf)
  if (w.whole) {
    if (f.size > L.whole_bytes) return
    const h = await open(f.path, 'r')
    let data: Buffer, st
    try { st = await h.stat(); data = await h.readFile() } finally { await h.close() }
    yield { ...base, size: st.size, mtime: st.mtimeMs / 1000, z: deflate(data) }
    return
  }
  if (isZstPath(f.path)) {
    const meta = { ...base, size: f.size, mtime: f.mtimeMs / 1000 }
    const key = `${f.path}\n${f.size}\n${f.mtimeMs}\n${L.chunk_bytes}`, off = w.offset ?? 0
    let it: AsyncGenerator<Segment>
    if (zstKeep && zstKeep.key === key && zstKeep.next === off) it = zstKeep.it
    else { void zstKeep?.it.return(undefined); it = zstSegments(f.path, off, L.chunk_bytes) }
    zstKeep = null
    for (;;) {
      const r = await it.next()
      if (r.done) return
      const s = r.value
      zstKeep = s.eof || s.reset ? null : { key, next: s.end, it }  // 让路了下一轮从这里接着解压，不从头再解
      yield { ...meta, offset: s.offset, end: s.end, eof: s.eof, z: z(s.buf) }
    }
  }
  let off = w.offset ?? 0
  for (;;) {
    const r = await readRange(f.path, off, L.chunk_bytes)
    const meta = { ...base, size: r.size, mtime: r.mtimeMs / 1000 }
    if (r.reset) { yield { ...meta, offset: 0, end: 0, z: deflate(Buffer.alloc(0)) }; return }
    if (r.end <= off) return  // 只剩没写完的一行
    yield { ...meta, offset: off, end: r.end, z: z(r.buf) }
    if (r.end >= r.size) return
    off = r.end
  }
}

// ---------- 常驻 ----------
/** 页面连上 Core 后开始：读完一轮歇 idleMs（没读完 / 让路了歇 busyMs）再来；页面断开或 Core 不收（模块关、Core 就在本机）时停到下次连上 */
export class AgentIngestLoop {
  private running = false
  private stopped = false
  private ac: AbortController | null = null

  constructor(private readonly deps: () => Deps | null, private readonly idleMs = 5 * 60_000, private readonly busyMs = 60_000) {}

  start(): void {
    this.stopped = false
    if (this.running) return
    this.running = true
    void this.loop()
  }

  stop(): void {
    this.stopped = true
    this.ac?.abort()
  }

  private async loop(): Promise<void> {
    try {
      while (!this.stopped) {
        const d = this.deps()
        if (!d) break
        this.ac = new AbortController()
        let wait = this.idleMs
        try {
          const r = await runRound({ ...d, signal: this.ac.signal })
          if (!r.on) break
          if (r.more) wait = this.busyMs
        } catch (e) {
          d.log?.(`agent-ingest round failed: ${(e as Error).message}`)
          wait = this.busyMs
        }
        if (!this.stopped) await pause(wait)
      }
    } finally {
      this.running = false
    }
  }
}
