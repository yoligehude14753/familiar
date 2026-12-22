// 浏览器数据源（Windows），逐项翻译自 macos/Sources/PamMac/IngestBrowser.swift：Chrome / Edge / Brave 各 profile 的 History 和书签。
// Windows 上没有 Safari、Arc 不在 Mac 那份路径上，其余规则一样：
// 历史是游标型：游标 (visit_time, id)，首次从 90 天前回填，之后每 15 分钟增量，每天把最近 1 天重读一遍对账；
// 90 天前更早的由 history 模式从新到旧读完（游标 h_ 开头严格递减，读完记 h_<键>done）。
// 同一个网址一天只有一条观察：raw_ref = <浏览器>:<profile>:day:<日期>:<网址指纹>，带当天访问次数 visits 和最近访问时间，Core 按 raw_ref 原地更新。
// 只读 url / title / visit_time，只读打开原库、不复制（同 Mac IngestSQLite.swift）：mode=ro + query_only，不回写、不 checkpoint；
// 浏览器拿着独占锁时，库没有正在写的日志就用 immutable=1 读一次，有就报 busy、游标不动、下一轮再读；不读 Cookies / Login Data / Web Data。
// visit_time 是 1601 年起的微秒（约 1.3e16，超出 JS 安全整数），全程用 BigInt；本机游标里直接存这个整数（Mac 存秒），Core 只看 h_state / h_oldest / h_left。
import { existsSync, readdirSync, readFileSync, rmSync, statSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { basename, join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { BACKFILL_WINDOW, Batch, Cursor, DAY, IngestError, Mode, Obs, SnapshotItem, Source, baselineStep, fmt, host, redactURL, sha256 } from './ingest-core'

const OFFSET_US = 11_644_473_600_000_000n
const MAX_ID = 9_223_372_036_854_775_807n

/** 只要网页：chrome://、about:、data:、javascript:、扩展页、file: 都不要 */
export const keepURL = (url: string): boolean => /^https?:\/\//i.test(url)

export const unix = (w: bigint): number => Number(w - OFFSET_US) / 1e6
export const webkit = (t: number): bigint => BigInt(Math.round(t * 1e6)) + OFFSET_US

// ---------- 只读打开原库 ----------
type Row = Record<string, unknown>
type Db = { prepare(sql: string): { all(...p: unknown[]): Row[]; setReadBigInts(on: boolean): void }; exec(sql: string): void; close(): void }
let sqliteMod: { DatabaseSync: new (p: string | URL, o?: Record<string, unknown>) => Db } | null | undefined

export function sqliteAvailable(): boolean {
  if (sqliteMod === undefined) {
    try { sqliteMod = require('node:sqlite') } catch { sqliteMod = null }
  }
  return !!sqliteMod
}

const locked = (e: unknown): boolean => {
  const c = Number((e as { errcode?: number })?.errcode) & 0xff
  return c === 5 || c === 6 || /database is locked|database table is locked/i.test(String((e as Error)?.message ?? ''))
}

export class Reader {
  private constructor(private readonly db: Db, readonly immutable: boolean) {}

  /** 只读打开 src；浏览器拿着锁、又有正在写的日志时抛 IngestError('busy') */
  static open(src: string): Reader {
    if (!sqliteAvailable()) throw new IngestError('unavailable', 'sqlite')
    if (!existsSync(src)) throw new IngestError('unavailable', basename(src))
    try {
      return Reader.connect(src, false)
    } catch (e) {
      if (e instanceof IngestError) throw e
      if (locked(e)) {
        if (!quiet(src)) throw new IngestError('busy', basename(src))
        try { return Reader.connect(src, true) } catch (e2) { throw Reader.mapped(e2) }
      }
      throw Reader.mapped(e)
    }
  }

  private static connect(src: string, imm: boolean): Reader {
    const db = new sqliteMod!.DatabaseSync(imm ? new URL(pathToFileURL(src).href + '?mode=ro&immutable=1') : src, { readOnly: true, timeout: 2000 })
    try {
      db.exec('PRAGMA query_only = ON')
      db.prepare('SELECT 1 FROM sqlite_master LIMIT 1').all()
      return new Reader(db, imm)
    } catch (e) {
      try { db.close() } catch { /* ignore */ }
      throw e
    }
  }

  static mapped(e: unknown): IngestError {
    if (e instanceof IngestError) return e
    if (locked(e)) return new IngestError('busy', 'locked')
    const code = (e as NodeJS.ErrnoException)?.code
    if (code === 'ENOENT') return new IngestError('unavailable', 'missing')
    if (code === 'EPERM' || code === 'EACCES') return new IngestError('permission', 'file')
    return new IngestError('failed', `sqlite: ${code ?? (e as Error)?.message ?? e}`.slice(0, 200))
  }

  query(sql: string, params: unknown[] = []): Row[] {
    try {
      const st = this.db.prepare(sql)
      st.setReadBigInts(true)
      return st.all(...params)
    } catch (e) { throw Reader.mapped(e) }
  }

  close(): void {
    try { this.db.close() } catch { /* ignore */ }
  }
}

/** 库现在没有在写：没有 -wal / -journal，或者长度为 0（提交完的 TRUNCATE 日志、checkpoint 完的 WAL） */
function quiet(src: string): boolean {
  return ['-wal', '-journal'].every((sfx) => { try { return statSync(src + sfx).size === 0 } catch { return true } })
}

/** 旧版本复制快照留下的 %TEMP%\pam-ingest-*：进程被杀时 close 没跑，永远不会被删。启动时清一次 */
export function sweepLeftovers(dir = tmpdir()): number {
  let n = 0
  let names: string[] = []
  try { names = readdirSync(dir) } catch { return 0 }
  for (const name of names) {
    if (!name.startsWith('pam-ingest-')) continue
    try { rmSync(join(dir, name), { recursive: true, force: true }); n++ } catch { /* 占用中的下次再清 */ }
  }
  return n
}

const big = (v: unknown): bigint => (typeof v === 'bigint' ? v : BigInt(Math.trunc(Number(v ?? 0)) || 0))
const str = (v: unknown): string => (typeof v === 'string' ? v : v == null ? '' : String(v))

// ---------- 游标 ----------
type Start = { w: bigint; id: bigint; key: string }

/** 共用的游标翻页：(w, id) 严格递增；回填起点 = now - 90 天，对账用 r_ 键从 now - 1 天重读一遍，history 用 h_ 键往更早读 */
export function visitStart(mode: Mode, c: Cursor, prefix: string, now: number): Start {
  const k = mode === 'reconcile' ? 'r_' + prefix : mode === 'history' ? 'h_' + prefix : prefix
  const dflt = webkit(now - (mode === 'reconcile' ? DAY : BACKFILL_WINDOW))
  const w = c[k + 'w'] ? BigInt(c[k + 'w']) : dflt
  const id = c[k + 'id'] ? BigInt(c[k + 'id']) : mode === 'history' ? MAX_ID : 0n
  return { w, id, key: k }
}

/** 写回游标；对账读完就把 r_ 键清掉，下次对账重新从 1 天前开始 */
export function visitStore(c: Cursor, key: string, w: bigint, id: bigint, done: boolean, reconcile: boolean): void {
  if (reconcile && done) { delete c[key + 'w']; delete c[key + 'id']; return }
  if (key.startsWith('h_')) { if (done) c[key + 'done'] = '1'; else delete c[key + 'done'] }
  c[key + 'w'] = String(w)
  c[key + 'id'] = String(id)
}

// ---------- 按（网址, 天）合并 ----------
export function dayOf(t: number): { key: string; start: number; end: number } {
  const d = new Date(t * 1000)
  const s = new Date(d.getFullYear(), d.getMonth(), d.getDate())
  const e = new Date(d.getFullYear(), d.getMonth(), d.getDate() + 1)
  const p = (n: number) => String(n).padStart(2, '0')
  return { key: `${s.getFullYear()}-${p(s.getMonth() + 1)}-${p(s.getDate())}`, start: s.getTime() / 1000, end: e.getTime() / 1000 }
}

/** 一个网址一天一条：url 已抹过凭证参数；observed_at = 当天最近一次访问；正文不带次数（次数在 [meta] 行） */
export function visitObs(browser: string, profile: string, url: string, title: string, day: string, visits: number, last: number): Obs {
  const ref = `${browser}:${profile}:day:${day}:${sha256(url).slice(0, 16)}`
  const h = host(url)
  return {
    kind: 'browser.visit', observedAt: last, text: title ? `${title}\n${url}` : url, rawRef: ref, entities: h ? [h] : [],
    meta: { browser, profile, url, title, domain: h, day, visits }, hashKey: `${ref}|${visits}|${Math.trunc(last)}`,
  }
}

/** 一批访问按（网址, 天）合并：同一批里同一个网址同一天只数一次；抹掉凭证参数后相同的网址并成一条（次数相加） */
export class VisitDays {
  private seen = new Set<string>()
  private rows = new Map<string, { url: string; title: string; day: string; visits: number; last: number }>()

  constructor(readonly browser: string, readonly profile: string) {}

  first(id: bigint, day: string): boolean {
    const k = `${id}|${day}`
    if (this.seen.has(k)) return false
    this.seen.add(k)
    return true
  }

  add(url: string, title: string, day: string, visits: number, last: number): void {
    const clean = redactURL(url)
    const k = `${day}|${clean}`
    const t = title.trim()
    const r = this.rows.get(k)
    if (r) this.rows.set(k, { url: clean, title: last >= r.last && t ? t : r.title, day, visits: r.visits + visits, last: Math.max(r.last, last) })
    else this.rows.set(k, { url: clean, title: t, day, visits, last })
  }

  observations(): Obs[] {
    return [...this.rows.values()].map((r) => visitObs(this.browser, this.profile, r.url, r.title, r.day, r.visits, r.last))
  }
}

// ---------- Chromium 系（Chrome / Edge / Brave） ----------
/** 各家用户数据目录（相对 %LOCALAPPDATA%） */
export const CHROMIUM_ROOTS: [string, string][] = [
  ['chrome', 'Google/Chrome/User Data'], ['edge', 'Microsoft/Edge/User Data'], ['brave', 'BraveSoftware/Brave-Browser/User Data'],
]

/** Linux 上同样的三家（相对用户主目录；Chrome / Edge / Brave 在 Linux 用的就是这几个固定路径） */
export const LINUX_CHROMIUM_ROOTS: [string, string][] = [
  ['chrome', '.config/google-chrome'], ['edge', '.config/microsoft-edge'], ['brave', '.config/BraveSoftware/Brave-Browser'],
]

export class ChromiumHistory implements Source {
  readonly forwardS = 15 * 60
  readonly reconcileS = DAY
  readonly hasHistory = true

  constructor(readonly name: string, readonly root: string) {}

  static all(localAppData: string): ChromiumHistory[] {
    return CHROMIUM_ROOTS.map(([n, rel]) => new ChromiumHistory(n, join(localAppData, ...rel.split('/'))))
  }

  /** Linux：根在家目录（不是 %LOCALAPPDATA%） */
  static allLinux(home: string): ChromiumHistory[] {
    return LINUX_CHROMIUM_ROOTS.map(([n, rel]) => new ChromiumHistory(n, join(home, ...rel.split('/'))))
  }

  /** Default、Profile 1…：目录里有 History 文件的才算 */
  profiles(): string[] {
    let kids: string[]
    try { kids = readdirSync(this.root) } catch { return [] }
    return kids.filter((k) => (k === 'Default' || k.startsWith('Profile ')) && existsSync(join(this.root, k, 'History'))).sort()
  }

  available(): boolean { return this.profiles().length > 0 }

  async next(mode: Mode, cursor: Cursor, limit: number, now: number): Promise<Batch> {
    const c: Cursor = { ...cursor }
    const items: Obs[] = []
    let more = false
    const older = mode === 'history'
    let oldest = Infinity, hLeft = 0
    // 多个 profile 轮流：每个 profile 自己一套游标键（p:<profile>:），一批里先满的那个决定 more
    for (const prof of this.profiles()) {
      const left = limit - items.length
      if (left <= 0) { more = true; break }
      const key = `p:${prof}:`
      if (older && c[`h_${key}done`] === '1') continue
      const st = visitStart(mode, c, key, now)
      const snap = Reader.open(join(this.root, prof, 'History'))
      try {
        const rows = snap.query(`SELECT v.id AS id, v.visit_time AS t, v.url AS uid, u.url AS url, u.title AS title
          FROM visits v JOIN urls u ON u.id = v.url
          WHERE ${older ? 'v.visit_time < ? OR (v.visit_time = ? AND v.id < ?)' : 'v.visit_time > ? OR (v.visit_time = ? AND v.id > ?)'}
          ORDER BY ${older ? 'v.visit_time DESC, v.id DESC' : 'v.visit_time, v.id'} LIMIT ?`, [st.w, st.w, st.id, left])
        const days = new VisitDays(this.name, prof)
        let lastW = st.w, lastID = st.id
        for (const r of rows) {
          lastW = big(r.t); lastID = big(r.id)
          const url = str(r.url), uid = big(r.uid)
          if (!keepURL(url)) continue
          const d = dayOf(unix(lastW))
          if (!days.first(uid, d.key)) continue
          const agg = snap.query('SELECT COUNT(*) AS n, MAX(visit_time) AS t FROM visits WHERE url = ? AND visit_time >= ? AND visit_time < ?',
            [uid, webkit(d.start), webkit(d.end)])[0]
          days.add(url, str(r.title), d.key, Number(agg?.n ?? 1) || 1, unix(agg?.t != null ? big(agg.t) : lastW))
        }
        items.push(...days.observations())
        const pMore = rows.length >= left
        if (pMore) more = true
        visitStore(c, st.key, lastW, lastID, !pMore, mode === 'reconcile')
        if (older) {
          oldest = Math.min(oldest, unix(lastW))
          hLeft += Number(snap.query('SELECT COUNT(*) AS n FROM visits WHERE visit_time < ?', [lastW])[0]?.n ?? 0)
        }
      } finally {
        snap.close()
      }
    }
    if (older) {
      c.h_state = more ? 'reading' : 'done'
      c.h_left = String(hLeft)
      if (oldest < Infinity) c.h_oldest = fmt(Math.round(oldest))
    }
    return { items, cursor: c, more }
  }
}

// ---------- 书签（Chromium Bookmarks JSON），全量快照 + 基线差分 ----------
type Mark = { browser: string; profile: string; folder: string; title: string; url: string }

export function walkBookmarks(n: any, browser: string, profile: string, folder: string, out: Mark[]): void {
  if (!n || typeof n !== 'object') return
  if (n.type === 'url' && typeof n.url === 'string') {
    if (keepURL(n.url)) out.push({ browser, profile, folder, title: str(n.name), url: n.url })
    return
  }
  const name = str(n.name)
  const sub = folder ? (name ? `${folder}/${name}` : folder) : name
  for (const k of Array.isArray(n.children) ? n.children : []) walkBookmarks(k, browser, profile, sub, out)
}

export class Bookmarks implements Source {
  readonly name = 'bookmarks'
  readonly forwardS = 15 * 60
  readonly reconcileS = DAY
  readonly hasHistory = false

  constructor(readonly browsers: ChromiumHistory[]) {}

  available(): boolean { return this.browsers.some((b) => b.available()) }

  snapshot(): Mark[] {
    const out: Mark[] = []
    for (const b of this.browsers) {
      for (const p of b.profiles()) {
        let o: any
        try { o = JSON.parse(readFileSync(join(b.root, p, 'Bookmarks'), 'utf8')) } catch { continue }
        const roots = o?.roots && typeof o.roots === 'object' ? o.roots : {}
        for (const k of Object.keys(roots).sort()) walkBookmarks(roots[k], b.name, p, '', out)
      }
    }
    return out
  }

  async next(_mode: Mode, cursor: Cursor, limit: number, now: number): Promise<Batch> {
    const items: SnapshotItem[] = this.snapshot().map((m) => {
      const url = redactURL(m.url)
      const id = sha256(`${m.browser}|${m.profile}|${url}`).slice(0, 24)
      const text = (m.title ? `${m.title}\n${url}` : url) + (m.folder ? `\n${m.folder}` : '')
      const h = host(url)
      const obs: Obs = { kind: 'browser.bookmark', observedAt: now, text, rawRef: `${m.browser}:${m.profile}:bookmark:${id}`, entities: h ? [h] : [],
                         meta: { browser: m.browser, profile: m.profile, url, title: m.title, folder: m.folder } }
      return { id: obs.rawRef, hash: sha256(text), obs }
    })
    return baselineStep(items, cursor, 'browser.bookmark.removed', limit, now)
  }
}
