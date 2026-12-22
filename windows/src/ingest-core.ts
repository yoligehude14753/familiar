// Windows 壳的本机数据采集（浏览记录、书签、文件），和 Mac 对齐（R3-24）：逐项翻译自 macos/Sources/PamMac/IngestCore.swift。
// 每个数据源一个 Source（backfill / forward / reconcile / history），产出观察，由 Runner 分批推给 Core（proto/CONTRACT.md「数据摄取」sources.publish，
// 带本批之后的游标），Core 写进 observations 后才推进并落盘本机游标；推失败或 Core 回「读取已关」游标不动，下次重推（Core 按 dedup_key 去重）。
// 连 Core 的 WS 在页面里，调用经页面转发（web lib/agentRelay.ts），接线在 ingest-host.ts。
import { createHash } from 'node:crypto'
import { readPrivateJson, writePrivateJson } from './private-json'

export type Mode = 'backfill' | 'forward' | 'reconcile' | 'history'
export type Cursor = Record<string, string>

/** 一条观察：解析前的原始事实，字段同 Mac 的 Observation；observedAt 是 epoch 秒 */
export type Obs = {
  kind: string
  observedAt: number
  text: string
  rawRef: string
  entities?: string[]
  meta?: Record<string, unknown>
  /** 去重键：默认 rawRef + 正文 */
  hashKey?: string
}

/** 一批：这批观察 + 推成功后要落盘的新游标；more = 这个模式下还有下一批 */
export type Batch = { items: Obs[]; cursor: Cursor; more: boolean }

export interface Source {
  /** 本机游标的键：chrome / edge / brave / bookmarks / files；Core 侧数据源 id 见 CONTRACTS */
  readonly name: string
  readonly forwardS: number
  readonly reconcileS: number
  /** 有没有回填窗口之前的历史可以往更早读（浏览记录有；书签、文件没有） */
  readonly hasHistory: boolean
  available(): boolean
  next(mode: Mode, cursor: Cursor, limit: number, now: number): Promise<Batch>
  /** 游标已落盘（Core 已收下）：队列型的源据此丢掉已推的事件 */
  committed?(cursor: Cursor): void
}

export class IngestError extends Error {
  /** busy：对方 App 正拿着库的锁，这一轮不读、游标不动，下一轮再试（不算出错，同 Mac IngestError.busy） */
  constructor(readonly kind: 'permission' | 'unavailable' | 'failed' | 'busy', readonly what: string) {
    super(`${kind}:${what}`)
  }
}

export const DAY = 86_400
/** 回填窗口：浏览记录先读近 90 天，更早的由 history 模式从新到旧接着读完 */
export const BACKFILL_WINDOW = 90 * DAY
const MAX_TEXT = 256 * 1024

export const sha256 = (s: string): string => createHash('sha256').update(s, 'utf8').digest('hex')

/** 数字原样、其余转成字符串（游标值都是字符串，同 Mac 的 Ingest.fmt） */
export const fmt = (d: number): string => String(d)
export const epoch = (s: string | undefined): number | undefined => {
  if (s === undefined || s === '') return undefined
  const v = Number(s)
  return Number.isFinite(v) ? v : undefined
}

/** 本机源名 → Core 数据源 id（`win.<名字>`）与 origin_kind */
export const CONTRACTS: Record<string, [string, string]> = {
  chrome: ['win.chrome_history', 'browser'], edge: ['win.edge_history', 'browser'], brave: ['win.brave_history', 'browser'],
  bookmarks: ['win.bookmarks', 'browser'], files: ['win.fs', 'file'],
}
export const contract = (name: string): [string, string] => CONTRACTS[name] ?? [`win.${name}`, 'device']

/** 只记了字符串的实体，上报时按长相补 type */
export function entity(v: string): { type: string; value: string } {
  let type = 'mention'
  if (/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(v)) type = 'email'
  else if (/^\+?[\d\s\-()]{6,}$/.test(v)) type = 'phone'
  else if (/^[a-z0-9-]+(\.[a-z0-9-]+)+$/i.test(v)) type = 'url'
  return { type, value: v }
}

export const contentHash = (o: Obs): string => sha256(o.hashKey ?? `${o.rawRef}\n${o.text}`)

/** sources.publish 的一条：observed_at 毫秒；dedup_key = contentHash；meta 折成正文末尾一行 `[meta] k=v; …`；text 不能为空 */
export function obsDict(o: Obs): Record<string, unknown> {
  const m: Record<string, unknown> = { ...(o.meta ?? {}) }
  let t = o.text
  if (t.length > MAX_TEXT) { t = t.slice(0, MAX_TEXT); m.truncated = true }
  if (!t.trim()) t = `${o.kind} ${o.rawRef}`
  const keys = Object.keys(m).sort()
  if (keys.length) t += '\n[meta] ' + keys.map((k) => `${k}=${m[k]}`).join('; ')
  const d: Record<string, unknown> = { kind: o.kind, observed_at: Math.round(o.observedAt * 1000), text: t, raw_ref: o.rawRef, dedup_key: contentHash(o) }
  if (o.entities?.length) d.entities = o.entities.map(entity)
  return d
}

// ---------- 脱敏（同 Mac Ingest.redactURL） ----------
const SECRET_QUERY_KEYS = new Set([
  'token', 'access_token', 'refresh_token', 'id_token', 'code', 'auth', 'authorization', 'key', 'api_key', 'apikey',
  'password', 'passwd', 'pwd', 'secret', 'sig', 'signature', 'session', 'sessionid', 'sid', 'otp', 'ticket', 'reset',
  'reset_token', 'verify', 'verification', 'jwt', 'x-amz-signature', 'x-amz-credential', 'client_secret',
])
const MARK = '[redacted]'

/** URL 查询参数和 fragment 里像凭证的值换成 [redacted]；路径上的长令牌段（重置链接常见）也抹掉。没改的原样返回 */
export function redactURL(raw: string): string {
  let u: URL
  try { u = new URL(raw) } catch { return raw }
  let changed = false
  const q = [...u.searchParams.entries()]
  if (q.length) {
    const out = q.map(([name, value]): [string, string] => {
      const k = name.toLowerCase()
      if (value && (SECRET_QUERY_KEYS.has(k) || k.endsWith('token') || k.endsWith('secret') || k.endsWith('password'))) { changed = true; return [name, MARK] }
      return [name, value]
    })
    if (changed) u.search = new URLSearchParams(out).toString()
  }
  if (u.hash && /(access_token|id_token|token|code)=/i.test(u.hash)) { u.hash = MARK; changed = true }
  const lower = u.pathname.toLowerCase()
  if (['reset', 'verify', 'confirm', 'magic', 'activate', 'password'].some((w) => lower.includes(w))) {
    const p = u.pathname.split('/').map((seg) => (seg.length >= 20 && /^[A-Za-z0-9_\-.=]+$/.test(seg) ? MARK : seg)).join('/')
    if (p !== u.pathname) { u.pathname = p; changed = true }
  }
  if (!changed) return raw
  return u.toString().replace(/%5Bredacted%5D/gi, MARK)
}

export const host = (url: string): string => { try { return new URL(url).hostname } catch { return '' } }

// ---------- 游标落盘：一个 JSON 文件 {源: {键: 值}}，只在 Core 确认后写 ----------
export class CursorStore {
  private all: Record<string, Cursor>

  constructor(private readonly path: string | null) {
    this.all = (path && readPrivateJson(path, (v) => (v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, Cursor>) : undefined))) || {}
  }

  get(name: string): Cursor { return { ...(this.all[name] ?? {}) } }

  set(name: string, c: Cursor): void {
    this.all[name] = { ...c }
    if (this.path) { try { writePrivateJson(this.path, this.all) } catch { /* 写不了下次重推，Core 按 dedup_key 去重 */ } }
  }

  reset(name: string): void { this.set(name, {}) }
}

// ---------- 基线差分（快照 + Delta，书签用） ----------
export type SnapshotItem = { id: string; hash: string; obs: Obs }

/** 新快照对基线：新增 / 变化的发观察，消失的发 removedKind；一批最多 limit 条，只把这批涉及的 id 写进新基线 */
export function baselineStep(snapshot: SnapshotItem[], cursor: Cursor, removedKind: string, limit: number, now: number): Batch {
  let base: Record<string, string> = {}
  try { base = JSON.parse(cursor.baseline ?? '{}') ?? {} } catch { base = {} }
  const items: Obs[] = []
  let more = false
  const current = new Map<string, SnapshotItem>()
  for (const it of snapshot) if (!current.has(it.id)) current.set(it.id, it)
  for (const it of [...current.values()].sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0))) {
    if (base[it.id] === it.hash) continue
    if (items.length >= limit) { more = true; break }
    items.push(it.obs)
    base[it.id] = it.hash
  }
  if (!more) {
    for (const id of Object.keys(base).sort()) {
      if (current.has(id)) continue
      if (items.length >= limit) { more = true; break }
      items.push({ kind: removedKind, observedAt: now, text: '', rawRef: id, hashKey: `removed:${id}:${base[id]}` })
      delete base[id]
    }
  }
  const sorted = Object.fromEntries(Object.keys(base).sort().map((k) => [k, base[k]]))
  return { items, cursor: { ...cursor, baseline: JSON.stringify(sorted) }, more }
}

// ---------- 调度（同 Mac IngestRunner） ----------
/** 推一块：source 是 Core 数据源 id；cursor 只随一批的最后一块给。回 false = Core 没收（读取已关），游标不动 */
export type Publish = (source: string, items: Record<string, unknown>[], cursor: Cursor | null) => Promise<boolean>

export type SourceStatus = { name: string; enabled: boolean; available: boolean; backfillDone: boolean; published: number; lastError?: string; paused: boolean }

const sleep = (s: number) => new Promise<void>((r) => setTimeout(r, s * 1000))

export class Runner {
  isBusy: () => boolean = () => false
  isEnabled: (name: string) => boolean = () => true
  /** 持续同步开关（Core sources.set sync_enabled）：关着时 runOnce 不跑，只响应显式 sync */
  autoSync: (name: string) => boolean = () => true
  onError: (name: string, e: IngestError) => void = () => {}
  historyPause: () => number | null = () => null
  /** 单批上限：条数同 Core sources.publish 的 200；字节数留在 WS 帧上限之下 */
  batchLimit = 200
  maxBatchBytes = 512 * 1024
  maxBatchesPerPass = 25
  /** 回填 / 对账的批间停顿（秒） */
  batchPause = 2
  historyBatchesPerPass = 5
  wait: (s: number) => Promise<void> = sleep

  private triggered = new Set<string>()
  private wanted = new Map<string, Mode>()
  private errors = new Map<string, string>()
  private pausedSet = new Set<string>()

  constructor(readonly sources: Source[], readonly store: CursorStore, readonly publish: Publish) {}

  /** 事件驱动的增量（文件变动）：下一轮该源立即跑 forward */
  trigger(name: string): void { this.triggered.add(name) }

  /** 下一轮（回填完了的话）按这个模式跑一次：文件源重启后补读停机期间改过的 */
  want(name: string, mode: Mode): void { this.wanted.set(name, mode) }

  source(name: string): Source | undefined { return this.sources.find((s) => s.name === name) }

  due(s: Source, c: Cursor, now: number, triggered: boolean): Mode | null {
    if (c.backfill_done !== '1') return 'backfill'
    const w = this.wanted.get(s.name)
    if (w) { this.wanted.delete(s.name); return w }
    if (now - (epoch(c.reconciled_at) ?? 0) >= s.reconcileS) return 'reconcile'
    if (triggered || now - (epoch(c.forward_at) ?? 0) >= s.forwardS) return 'forward'
    if (s.hasHistory && c.h_state !== 'done') return 'history'
    return null
  }

  async runOnce(now = Date.now() / 1000): Promise<Record<string, number>> {
    const out: Record<string, number> = {}
    for (const s of this.sources) {
      const trig = this.triggered.delete(s.name)
      if (!this.isEnabled(s.name) || !this.autoSync(s.name) || !s.available()) continue
      const mode = this.due(s, this.store.get(s.name), now, trig)
      if (mode) out[s.name] = await this.run(s, mode, now)
    }
    return out
  }

  /** 显式同步一个源（设置里点「立即同步」）；mode 不给就按 due 选 */
  async sync(name: string, mode: Mode | null, now = Date.now() / 1000): Promise<number | null> {
    const s = this.source(name)
    if (!s || !this.isEnabled(name) || !s.available()) return null
    const c = this.store.get(name)
    const m = mode ?? this.due(s, c, now, true) ?? 'forward'
    if (m === 'backfill' && c.backfill_done === '1') {
      const r = { ...c }
      delete r.backfill_done
      this.store.set(name, r)
    }
    return this.run(s, m, now)
  }

  private async run(s: Source, mode: Mode, now: number): Promise<number> {
    let total = 0
    let cursor = this.store.get(s.name)
    this.pausedSet.delete(s.name)
    for (let i = 0; i < (mode === 'history' ? this.historyBatchesPerPass : this.maxBatchesPerPass); i++) {
      if ((mode === 'backfill' || mode === 'history') && this.isBusy()) { this.pausedSet.add(s.name); break }
      let batch: Batch
      try {
        batch = await s.next(mode, cursor, this.batchLimit, now)
      } catch (err) {
        const e = err instanceof IngestError ? err : new IngestError('failed', String((err as Error)?.message ?? err).slice(0, 200))
        if (e.kind === 'busy') { this.errors.delete(s.name); return total }
        this.errors.set(s.name, e.message)
        this.onError(s.name, e)
        return total
      }
      const next: Cursor = { ...batch.cursor }
      next.published = String((Number(cursor.published ?? 0) || 0) + batch.items.length)
      const t = fmt(Math.round(now))
      next.synced_at = t
      if (!batch.more) {
        if (mode === 'backfill') { next.backfill_done = '1'; next.forward_at = t; next.reconciled_at = next.reconciled_at ?? t }
        else if (mode === 'forward') next.forward_at = t
        else if (mode === 'reconcile') { next.reconciled_at = t; next.forward_at = t }
        else next.h_state = 'done'
      }
      // 空批也要让 Core 记下回填完成（Core 水位为空 = 从没同步过或被整源删除）
      if (batch.items.length || (mode === 'backfill' && !batch.more)) {
        try {
          if (!(await this.send(contract(s.name)[0], batch.items, next))) { this.errors.set(s.name, 'core_rejected'); return total }
        } catch {
          this.errors.set(s.name, 'publish_failed')
          return total
        }
      }
      total += batch.items.length
      this.store.set(s.name, next)
      s.committed?.(next)
      cursor = next
      this.errors.delete(s.name)
      if (!batch.more) break
      const pause = mode === 'history' ? (this.historyPause() ?? this.batchPause) : this.batchPause
      if (mode !== 'forward' && pause > 0) await this.wait(pause)
    }
    return total
  }

  /** 按条数和字节数切块逐块推，游标只随最后一块（Core 的水位不会跑到数据前面） */
  private async send(source: string, items: Obs[], cursor: Cursor): Promise<boolean> {
    const chunks: Record<string, unknown>[][] = []
    let chunk: Record<string, unknown>[] = [], bytes = 0
    for (const o of items) {
      const d = obsDict(o)
      const n = Buffer.byteLength(JSON.stringify(d))
      if (chunk.length && (chunk.length >= this.batchLimit || bytes + n > this.maxBatchBytes)) { chunks.push(chunk); chunk = []; bytes = 0 }
      chunk.push(d); bytes += n
    }
    if (chunk.length || !chunks.length) chunks.push(chunk)
    for (let i = 0; i < chunks.length; i++) {
      if (!(await this.publish(source, chunks[i], i === chunks.length - 1 ? cursor : null))) return false
    }
    return true
  }

  status(): SourceStatus[] {
    return this.sources.map((s) => {
      const c = this.store.get(s.name)
      return { name: s.name, enabled: this.isEnabled(s.name), available: s.available(), backfillDone: c.backfill_done === '1',
               published: Number(c.published ?? 0) || 0, lastError: this.errors.get(s.name), paused: this.pausedSet.has(s.name) }
    })
  }
}
