// 文件系统数据源（Windows），逐项翻译自 macos/Sources/PamMac/IngestFiles.swift 和 IngestDeny.swift（IngestFileRules / IngestDeny）：
// 只产出元数据观察和 raw_ref（file://路径），不读文件内容。记什么：只记文档类文件；点目录、家目录下的 AppData（相当于 Mac 的 ~/Library）、
// 依赖 / 构建 / 缓存目录、应用包不进也不记；代码仓库（有 .git）只记仓库根一条 file.dir_meta{zone: repo}；一个目录里图片 / 音视频多于 MEDIA_DIR_CAP 个
// 只记一条 file.dir_meta{zone: media}；一个目录最多逐个记最近改的 dirCap 个，超出另记 file.dir_meta{zone: bulk}。硬拒绝（凭证目录、密码管理器、
// 浏览器凭据库）连元数据都不记。符号链接和目录联接（junction）不跟。
// 回填分两段：先扫（从家目录按目录先序走，每批最多看 visitCap 个目录项，不上报），再按修改时间从新到旧每批 limit 条发完。
// 增量：fs.watch（ReadDirectoryChangesW，递归）事件进队列，同 Mac 的 FSEvents 处理；删除按目录折叠，每天最多 forwardCap 条。
// fs.watch 不能像 FSEvents 那样重放停机期间的事件：壳启动时由 ingest-host 补一次对账（只发上次增量之后改过的）。
// 对账（每周）：再走一遍，只发上次对账以来改过的。
// 三份清单和 Core core/src/pam/ingest/hygiene.py 逐项一致（core/tests/test_ingest_hygiene.py 比对），改一边要改另一边。
// 路径一律换成正斜杠（C:/Users/me/Documents/a.docx）：正文第一行写成 ~/Documents/a.docx，raw_ref = file://C:/Users/me/…（同 agent_ingest 的写法）。
import { lstatSync, watch, type FSWatcher } from 'node:fs'
import { lstat, readdir } from 'node:fs/promises'
import { Batch, Cursor, DAY, Mode, Obs, Source, epoch } from './ingest-core'

// ---------- 记什么（同 Mac IngestFileRules、Core hygiene.py） ----------
/** 不进也不记的目录名（比较时不分大小写） */
export const SKIP_DIRS = new Set([
  'node_modules', 'bower_components', 'jspm_packages', 'build', 'dist', 'target', 'deriveddata', 'pods', 'carthage',
  'venv', 'virtualenv', 'site-packages', '__pycache__', '__macosx', 'cache', 'caches', 'tmp', 'temp', 'logs', 'pkg',
  '_actions', '_temp', '_tool', '_diag',
])
/** 应用包及其它不往里看的 bundle（目录扩展名） */
export const PACKAGE_EXTS = new Set([
  'app', 'photoslibrary', 'photolibrary', 'migratedphotolibrary', 'aplibrary', 'musiclibrary', 'tvlibrary', 'imovielibrary',
  'theater', 'bundle', 'framework', 'xcarchive', 'xcodeproj', 'xcworkspace', 'xcassets', 'playground', 'dsym', 'kext',
  'plugin', 'appex', 'lproj', 'nib', 'storyboardc', 'mlmodelc', 'docset', 'prefpane', 'saver', 'qlgenerator', 'sparsebundle',
])
/** 记的扩展名（小写） */
export const DOC_EXTS = new Set([
  'doc', 'docx', 'docm', 'dot', 'dotx', 'odt', 'rtf', 'rtfd', 'pages', 'wps', 'tex',
  'xls', 'xlsx', 'xlsm', 'xlsb', 'ods', 'numbers', 'csv', 'tsv', 'et',
  'ppt', 'pptx', 'pptm', 'pps', 'ppsx', 'odp', 'key', 'dps',
  'pdf', 'epub', 'mobi', 'azw3',
  'txt', 'text', 'md', 'markdown', 'mdx', 'rst', 'org', 'ipynb', 'srt', 'xmind', 'opml', 'drawio',
  'html', 'htm', 'mhtml', 'webarchive', 'eml', 'msg',
  'jpg', 'jpeg', 'png', 'gif', 'heic', 'heif', 'webp', 'tif', 'tiff', 'bmp', 'svg', 'dng', 'cr2', 'cr3', 'nef', 'arw',
  'mp3', 'm4a', 'wav', 'aac', 'flac', 'ogg', 'opus', 'aiff', 'amr',
  'mp4', 'mov', 'm4v', 'mkv', 'avi', 'webm', 'wmv', 'flv', 'mpg', 'mpeg',
  'zip', 'rar', '7z', 'tar', 'gz', 'tgz', 'bz2', 'xz', 'zst', 'dmg', 'iso',
  'psd', 'psb', 'ai', 'sketch', 'fig', 'xd', 'indd', 'afdesign', 'afphoto', 'blend', 'c4d', 'fbx', 'stl', 'step', 'stp',
  'dwg', 'dxf', '3mf', 'glb', 'gltf', 'usdz', 'prproj', 'aep', 'drp', 'fcpxml', 'fcpbundle', 'logicx', 'band',
])
/** DOC_EXTS 里的图片 / 音频 / 视频：一个目录多于 MEDIA_DIR_CAP 个就折成一条 */
export const MEDIA_EXTS = new Set([
  'jpg', 'jpeg', 'png', 'gif', 'heic', 'heif', 'webp', 'tif', 'tiff', 'bmp', 'svg', 'dng', 'cr2', 'cr3', 'nef', 'arw',
  'mp3', 'm4a', 'wav', 'aac', 'flac', 'ogg', 'opus', 'aiff', 'amr',
  'mp4', 'mov', 'm4v', 'mkv', 'avi', 'webm', 'wmv', 'flv', 'mpg', 'mpeg',
])
export const MEDIA_DIR_CAP = 20
/** .key 普通文件小于这个字节数的当私钥，不记 */
export const MIN_KEYNOTE_BYTES = 32 * 1024
/** 只在家目录那一层不进的目录：Windows 的 AppData、Mac 的 Library */
export const HOME_SKIP = new Set(['AppData', 'Library'])

export function ext(name: string): string {
  const i = name.lastIndexOf('.')
  return i > 0 && i < name.length - 1 ? name.slice(i + 1).toLowerCase() : ''
}
/** 隐藏的、Office 打开文档时留的锁文件（~$报告.docx） */
export const hidden = (name: string): boolean => name.startsWith('.') || name.startsWith('~$')
export const media = (name: string): boolean => MEDIA_EXTS.has(ext(name))
export const docName = (name: string): boolean => !hidden(name) && DOC_EXTS.has(ext(name))
export const tinyKey = (name: string, size: number, isDir: boolean): boolean => !isDir && ext(name) === 'key' && size < MIN_KEYNOTE_BYTES
/** 这个目录不进也不记。atHome = 它直接在家目录下 */
export const skipDir = (name: string, atHome: boolean): boolean =>
  hidden(name) || (atHome && HOME_SKIP.has(name)) || SKIP_DIRS.has(name.toLowerCase()) || PACKAGE_EXTS.has(ext(name))

// ---------- 硬拒绝（同 Mac IngestDeny） ----------
/** 凭证与密钥目录（相对家目录） */
export const CREDENTIAL_DIRS = ['.ssh', '.gnupg', '.aws', '.config/gh', '.password-store', '.docker/config.json', '.kube/config']
/** 路径里任何一段（不分大小写）含这些就当密码管理器数据 */
export const PASSWORD_MANAGER_MARKS = ['1password', 'onepassword', 'agilebits', 'bitwarden', 'dashlane', 'lastpass', 'nordpass', 'proton pass', 'protonpass', 'proton.pass', 'keepass']
/** 浏览器凭据库、Firefox 的同类文件：按文件名拒 */
export const CREDENTIAL_FILES = new Set([
  'cookies', 'cookies-journal', 'cookies-wal', 'safe browsing cookies', 'safe browsing cookies-journal',
  'login data', 'login data-journal', 'login data-wal', 'login data for account', 'login data for account-journal',
  'web data', 'web data-journal', 'web data-wal', 'trust tokens', 'trust tokens-journal',
  'key3.db', 'key4.db', 'logins.json', 'cookies.sqlite', 'cookies.sqlite-wal', 'cert9.db', 'signons.sqlite',
])

export const slash = (p: string): string => p.replace(/\\/g, '/').replace(/\/+$/, '') || '/'

export function denied(path: string, home: string): boolean {
  const lower = slash(path).toLowerCase()
  const h = slash(home).toLowerCase()
  for (const d of CREDENTIAL_DIRS) {
    const full = `${h}/${d}`
    if (lower === full || lower.startsWith(full + '/')) return true
  }
  const comps = lower.split('/')
  if (CREDENTIAL_FILES.has(comps[comps.length - 1])) return true
  return comps.some((c) => PASSWORD_MANAGER_MARKS.some((m) => c.includes(m)))
}

/** 像密钥的文件：只记元数据，不交给解析器深读 */
export function secretLike(name: string): boolean {
  const n = name.toLowerCase()
  if (n === '.env' || n.startsWith('.env.') || n.endsWith('.env')) return true
  if (['.netrc', '.npmrc', '.pypirc', '.git-credentials', '.pgpass', '.my.cnf', 'credentials', 'credentials.json', 'service-account.json', '.htpasswd'].includes(n)) return true
  if (['id_rsa', 'id_ed25519', 'id_ecdsa', 'id_dsa'].some((k) => n.startsWith(k))) return true
  return ['pem', 'key', 'p12', 'pfx', 'keystore', 'jks', 'kdbx', 'ovpn', 'gpg', 'asc', 'token', 'secret'].includes(ext(n))
}

const TEXT_EXTS = new Set([
  'md', 'markdown', 'txt', 'text', 'rtf', 'pdf', 'doc', 'docx', 'pptx', 'ppt', 'xlsx', 'xls', 'csv', 'tsv', 'key', 'pages', 'numbers',
  'json', 'yaml', 'yml', 'toml', 'xml', 'html', 'htm', 'org', 'rst', 'tex', 'ipynb', 'epub', 'eml',
])
/** 文本类（交给解析器做内容抽取的候选） */
export const textClass = (name: string): boolean => TEXT_EXTS.has(ext(name))

// ---------- 数据源 ----------
type Stat = { isDir: boolean; isReg: boolean; isLink: boolean; size: number; mtime: number }
type Entry = { name: string; isDir: boolean; isReg: boolean }
/** 遍历找到的一条候选：文件（含文档包），或目录级的一条（zone 不为空） */
type Cand = { path: string; size: number; mtime: number; zone?: string; children?: number }
type WalkState = { after: string[] | null; limit: number; minMtime: number | null; items: Cand[]; visited: number; last: string | null; stopped: boolean }

const toStat = (st: import('node:fs').Stats): Stat =>
  ({ isDir: st.isDirectory(), isReg: st.isFile(), isLink: st.isSymbolicLink(), size: st.size, mtime: st.mtimeMs / 1000 })

async function stat(p: string): Promise<Stat | null> {
  try { return toStat(await lstat(p)) } catch { return null }
}
function statSync(p: string): Stat | null {
  try { return toStat(lstatSync(p)) } catch { return null }
}

const comps = (p: string): string[] => p.split('/').filter(Boolean)
/** a 在遍历顺序里是否不晚于 b（按路径段逐段比较；祖先排在子孙前面） */
function notAfter(a: string[], b: string[]): boolean {
  for (let i = 0; i < Math.min(a.length, b.length); i++) if (a[i] !== b[i]) return a[i] < b[i]
  return a.length <= b.length
}
const isAncestor = (a: string[], b: string[]): boolean => a.length < b.length && a.every((x, i) => x === b[i])
const same = (a: string[], b: string[]): boolean => a.length === b.length && a.every((x, i) => x === b[i])
const parentOf = (p: string): string => p.slice(0, Math.max(p.lastIndexOf('/'), 0)) || '/'
const baseOf = (p: string): string => p.slice(p.lastIndexOf('/') + 1)

export class FilesSource implements Source {
  readonly name = 'files'
  readonly forwardS = 60
  readonly reconcileS = 7 * DAY
  readonly hasHistory = false
  readonly home: string
  readonly root: string
  /** 一批最多看多少个目录项（跳过的也算） */
  visitCap = 5_000
  /** 一个目录最多记几个文件（按最近修改取） */
  dirCap = 200
  /** 增量每天最多报多少条（新增 / 改动 / 删除都算），超出的等对账补 */
  forwardCap = 2_000
  /** 同一批增量里一个还在的目录下删了多于这么多个文件：只记一条目录级的删除 */
  removedFold = 20
  /** 壳重启后补读：对账从这个时间（上次增量）往后找，而不是上次对账 */
  since: number | null = null
  static readonly rules = '4'
  static readonly maxPending = 50_000

  private pending = new Map<string, number>()
  private seq = 0
  private scanAfter: string | null = null
  private scanFound: Cand[] = []
  private plan: Cand[] | null = null
  private repoCache = new Map<string, boolean>()
  private repoCacheAt = 0
  private watcher: FSWatcher | null = null

  constructor(home: string, root?: string) {
    this.home = slash(home)
    this.root = slash(root ?? home)
  }

  available(): boolean { return statSync(this.root)?.isDir === true }

  // ---------- 增量队列 ----------
  /** 变动的路径：过一遍规则，留下的按「要重新看的路径」排队——仓库里的改动排仓库根，文档包里的排文档包，文档类文件排自己，目录排自己 */
  enqueue(path: string, isDir?: boolean): void {
    const key = this.queueKey(slash(path), isDir)
    if (!key) return
    if (this.pending.size >= FilesSource.maxPending && !this.pending.has(key)) return
    this.seq = Math.max(this.seq + 1, Date.now() * 1000)  // 跨重启也单调：committed 按它丢已推的
    this.pending.set(key, this.seq)
  }

  queueKey(p: string, isDir?: boolean): string | null {
    if (p === this.root || !p.toLowerCase().startsWith(this.root.toLowerCase() + '/')) return null
    const rel = comps(p.slice(this.root.length))
    const atHome = this.root === this.home
    for (let i = 0; i < rel.length - 1; i++) if (skipDir(rel[i], atHome && i === 0)) return null
    let dir = this.root
    for (const n of rel.slice(0, -1)) {
      dir += '/' + n
      if (DOC_EXTS.has(ext(n))) return denied(dir, this.home) ? null : dir
      if (this.isRepo(dir)) return denied(dir, this.home) ? null : dir
    }
    const last = rel[rel.length - 1]
    if (!last || hidden(last) || denied(p, this.home)) return null
    if (docName(last)) return p
    if (!(isDir ?? statSync(p)?.isDir ?? false) || skipDir(last, atHome && rel.length === 1)) return null
    return p
  }

  /** 目录里有 .git（目录或 worktree 的指针文件）就是仓库根。结果缓存 10 分钟 */
  isRepo(dir: string): boolean {
    if (Date.now() - this.repoCacheAt > 600_000 || this.repoCache.size > 20_000) { this.repoCache.clear(); this.repoCacheAt = Date.now() }
    const hit = this.repoCache.get(dir)
    if (hit !== undefined) return hit
    const v = statSync(dir + '/.git') !== null
    this.repoCache.set(dir, v)
    return v
  }

  get pendingCount(): number { return this.pending.size }

  /** 整源删除后重新回填：排着的增量不用再推 */
  resetQueue(): void { this.pending.clear(); this.plan = null; this.scanAfter = null; this.scanFound = [] }

  committed(cursor: Cursor): void {
    const id = Number(cursor.event_seq)
    if (!Number.isFinite(id)) return
    for (const [k, v] of this.pending) if (v <= id) this.pending.delete(k)
  }

  /** 递归监听家目录（Windows 上是 ReadDirectoryChangesW）；onChange 在有新排队的路径时调 */
  watch(onChange: () => void): void {
    if (this.watcher) return
    try {
      this.watcher = watch(this.root, { recursive: true, persistent: false }, (_ev, file) => {
        if (!file) return
        this.enqueue(`${this.root}/${String(file)}`)
        if (this.pending.size) onChange()
      })
      this.watcher.on('error', () => { this.unwatch() })
    } catch {
      this.watcher = null
    }
  }

  unwatch(): void {
    try { this.watcher?.close() } catch { /* ignore */ }
    this.watcher = null
  }

  // ---------- 观察 ----------
  display(p: string): string {
    const h = this.home
    if (p.toLowerCase() === h.toLowerCase()) return '~'
    return p.toLowerCase().startsWith(h.toLowerCase() + '/') ? '~' + p.slice(h.length) : p
  }

  fileObs(p: string, size: number, mtime: number): Obs {
    const name = baseOf(p)
    const secret = secretLike(name)
    const meta: Record<string, unknown> = { path: p, name, ext: ext(name), size, mtime: Math.trunc(mtime * 1000), deep: !secret && textClass(name) }
    if (secret) meta.secret_like = true
    return { kind: 'file.meta', observedAt: mtime, text: this.display(p), rawRef: 'file://' + p, meta, hashKey: `file|${p}|${size}|${Math.trunc(mtime)}` }
  }

  /** 目录级的一条：zone = repo / bulk / media。去重键按天：同一个仓库 / 目录一天最多一条 */
  dirObs(p: string, zone: string, at: number, children: number): Obs {
    return { kind: 'file.dir_meta', observedAt: at, text: this.display(p), rawRef: 'file://' + p,
             meta: { path: p, zone, children, mtime: Math.trunc(at * 1000), deep: false }, hashKey: `dir|${p}|${zone}|${Math.trunc(at / DAY)}` }
  }

  removedObs(d: string, zone: string, children: number, day: number, now: number): Obs {
    return { kind: 'file.removed', observedAt: now, text: this.display(d), rawRef: 'file://' + d, meta: { path: d, zone, children }, hashKey: `removed|${d}|${zone}|${day}` }
  }

  obs(c: Cand): Obs { return c.zone ? this.dirObs(c.path, c.zone, c.mtime, c.children ?? 0) : this.fileObs(c.path, c.size, c.mtime) }

  /** p 已经不在了：往上找到最上面一层也不在了的目录（到 root 为止） */
  async goneTop(p: string): Promise<string> {
    let top = p
    for (;;) {
      const up = parentOf(top)
      if (!up.toLowerCase().startsWith(this.root.toLowerCase() + '/') || (await stat(up)) !== null) return top
      top = up
    }
  }

  async repoActivity(p: string): Promise<number> {
    const ts = await Promise.all([p, p + '/.git', p + '/.git/index'].map(stat))
    return Math.max(0, ...ts.filter((s): s is Stat => !!s).map((s) => s.mtime))
  }

  /** 目录项（按名字排序）；符号链接、目录联接既不是目录也不是普通文件，后面都不看 */
  async list(dir: string): Promise<Entry[] | null> {
    try {
      const ds = await readdir(dir, { withFileTypes: true })
      return ds.map((d) => ({ name: d.name, isDir: d.isDirectory(), isReg: d.isFile() })).sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0))
    } catch {
      return null
    }
  }

  /** 一个目录自己的那一份：直接子项里的文档类文件（含文档包），minMtime 之后改过的；媒体 / 数量折叠同 Mac */
  async docs(dir: string, kids: Entry[], minMtime: number | null): Promise<Cand[]> {
    const found: Cand[] = []
    for (const k of kids) {
      if (!(k.isReg || k.isDir) || !docName(k.name)) continue
      const p = `${dir}/${k.name}`
      const st = await stat(p)
      if (!st || st.isLink || (minMtime !== null && st.mtime < minMtime) || tinyKey(k.name, st.size, st.isDir) || denied(p, this.home)) continue
      found.push({ path: p, size: st.isDir ? 0 : st.size, mtime: st.mtime })
    }
    const out: Cand[] = []
    const med = found.filter((c) => media(baseOf(c.path)))
    let rest = found
    if (med.length > MEDIA_DIR_CAP) {
      out.push({ path: dir, size: 0, mtime: Math.max(...med.map((c) => c.mtime)), zone: 'media', children: med.length })
      const m = new Set(med.map((c) => c.path))
      rest = found.filter((c) => !m.has(c.path))
    }
    if (rest.length <= this.dirCap) return [...out, ...rest]
    const keep = new Set([...rest].sort((a, b) => b.mtime - a.mtime).slice(0, this.dirCap).map((c) => c.path))
    return [...out, { path: dir, size: 0, mtime: Math.max(...rest.map((c) => c.mtime)), zone: 'bulk', children: rest.length }, ...rest.filter((c) => keep.has(c.path))]
  }

  /** 先序：这个目录自己的一份（仓库根一条，或它的文档类文件），然后按名字进子目录。s.after = 上次发完的最后一个目录 */
  async walk(dir: string, s: WalkState): Promise<void> {
    if (s.stopped) return
    let done = false
    if (s.after) {
      const dc = comps(dir)
      if (same(dc, s.after)) { s.after = null; done = true } else if (isAncestor(dc, s.after)) done = true
    }
    if (!done && (s.items.length >= s.limit || s.visited >= this.visitCap)) { s.stopped = true; return }
    const kids = await this.list(dir)
    if (!kids) { if (!done) s.last = dir; return }
    if (dir !== this.root && kids.some((k) => k.name === '.git')) {
      if (!done) {
        s.visited += 1
        const at = await this.repoActivity(dir)
        if (s.minMtime === null || at >= s.minMtime) s.items.push({ path: dir, size: 0, mtime: at, zone: 'repo', children: kids.length })
        s.last = dir
      }
      return
    }
    if (!done) {
      s.visited += kids.length
      s.items.push(...(await this.docs(dir, kids, s.minMtime)))
      s.last = dir
    }
    const atHome = dir === this.home
    for (const k of kids) {
      if (!k.isDir) continue
      if (s.stopped) return
      if (skipDir(k.name, atHome) || DOC_EXTS.has(ext(k.name))) continue
      const p = dir === '/' ? '/' + k.name : `${dir}/${k.name}`
      if (s.after) {
        const pc = comps(p)
        if (!same(pc, s.after) && !isAncestor(pc, s.after)) {
          if (notAfter(pc, s.after)) continue
          s.after = null
        }
      }
      if (denied(p, this.home)) continue
      await this.walk(p, s)
    }
  }

  async next(mode: Mode, cursor: Cursor, limit: number, now: number): Promise<Batch> {
    const c: Cursor = { ...cursor }
    if (mode === 'history') return { items: [], cursor: c, more: false }  // 回填本来就是全量
    if (mode === 'forward') return this.forward(c, limit, now)
    if (c.rules !== FilesSource.rules) {
      c.rules = FilesSource.rules
      for (const k of ['r_last', 'bf_t', 'bf_p']) delete c[k]
      this.plan = null; this.scanAfter = null; this.scanFound = []
    }
    if (mode === 'reconcile') {
      // 对账：边走边发，游标 = 最后发完的目录；只发上次对账（或壳重启前最后一次增量）以来改过的
      const from = this.since ?? epoch(c.reconciled_at) ?? 0
      const s: WalkState = { after: c.r_last ? comps(c.r_last) : null, limit: Math.max(1, limit), minMtime: from - DAY, items: [], visited: 0, last: null, stopped: false }
      await this.walk(this.root, s)
      const more = s.stopped && s.last !== null
      if (more) c.r_last = s.last!; else { delete c.r_last; this.since = null }
      return { items: s.items.map((x) => this.obs(x)), cursor: c, more }
    }
    let todo = this.plan
    if (!todo) {
      // 扫：这一批只找候选、不上报
      const s: WalkState = { after: this.scanAfter ? comps(this.scanAfter) : null, limit: Infinity, minMtime: 0, items: [], visited: 0, last: null, stopped: false }
      await this.walk(this.root, s)
      this.scanFound.push(...s.items)
      if (s.stopped && s.last) { this.scanAfter = s.last; return { items: [], cursor: c, more: true } }
      // 扫完：从新到旧排，去掉上次（重启前）已经发过的
      const all = this.scanFound
      this.scanFound = []; this.scanAfter = null
      all.sort((a, b) => (a.mtime !== b.mtime ? b.mtime - a.mtime : a.path < b.path ? -1 : a.path > b.path ? 1 : 0))
      const t = epoch(c.bf_t)
      todo = t === undefined ? all : all.filter((x) => !(x.mtime > t || (x.mtime === t && x.path <= (c.bf_p ?? ''))))
    }
    const batch = todo.slice(0, Math.max(0, limit))
    const rest = todo.slice(batch.length)
    const more = rest.length > 0
    const l = batch[batch.length - 1]
    if (more && l) { c.bf_t = String(l.mtime); c.bf_p = l.path } else { delete c.bf_t; delete c.bf_p }
    this.plan = more ? rest : null
    return { items: batch.map((x) => this.obs(x)), cursor: c, more }
  }

  private async forward(c: Cursor, limit: number, now: number): Promise<Batch> {
    const batch = [...this.pending.entries()].sort((a, b) => a[1] - b[1]).slice(0, limit)
    let items: Obs[] = []
    let maxID = Number(c.event_seq ?? 0) || 0
    // 删除按目录折叠：整个目录没了只记最上面那层一条；目录还在、一批删了多于 removedFold 个也只记一条
    const gone = new Map<string, number>(), removed = new Map<string, string[]>(), changed = new Map<string, Obs[]>()
    for (const [p, id] of batch) {
      maxID = Math.max(maxID, id)
      if (denied(p, this.home)) continue
      const name = baseOf(p), parent = parentOf(p)
      const st = await stat(p)
      if (!st) {
        const top = await this.goneTop(p)
        if (top !== p || !docName(name)) gone.set(top, (gone.get(top) ?? 0) + 1)
        else removed.set(parent, [...(removed.get(parent) ?? []), p])
        continue
      }
      if (st.isLink) continue
      if (docName(name)) {
        if ((st.isReg || st.isDir) && !tinyKey(name, st.size, st.isDir)) changed.set(parent, [...(changed.get(parent) ?? []), this.fileObs(p, st.isDir ? 0 : st.size, st.mtime)])
      } else if (st.isDir) {
        const kids = await this.list(p)
        if (!kids) continue
        if (kids.some((k) => k.name === '.git')) items.push(this.dirObs(p, 'repo', now, kids.length))
        else items.push(...(await this.docs(p, kids, null)).map((x) => this.obs(x)))  // 目录事件：只看直接子文件
      }
    }
    const day = Math.trunc(now / DAY)
    for (const d of [...changed.keys()].sort()) {
      const o = changed.get(d)!
      const kids = o.length > MEDIA_DIR_CAP ? await this.list(d) : null
      if (kids) items.push(...(await this.docs(d, kids, null)).map((x) => this.obs(x))); else items.push(...o)
    }
    for (const d of [...gone.keys()].sort()) items.push(this.removedObs(d, 'dir', gone.get(d)!, day, now))
    for (const d of [...removed.keys()].sort()) {
      const ps = removed.get(d)!
      if (ps.length > this.removedFold) items.push(this.removedObs(d, 'bulk', ps.length, day, now))
      else items.push(...ps.map((p) => ({ kind: 'file.removed', observedAt: now, text: this.display(p), rawRef: 'file://' + p, meta: { path: p }, hashKey: `removed|${p}|${Math.trunc(now)}` })))
    }
    // 每天总量上限：删除排在最后，先被截掉
    let sent = c.fw_d === String(day) ? Number(c.fw_n ?? 0) || 0 : 0
    items = items.slice(0, Math.max(0, this.forwardCap - sent))
    sent += items.length
    c.fw_d = String(day); c.fw_n = String(sent)
    c.event_seq = String(maxID)
    const left = [...this.pending.values()].some((v) => v > maxID)
    return { items, cursor: c, more: left && batch.length >= limit }
  }
}
