// 输入框附件（chat-composer §2.3）：选中即上传（一律走续传会话 /v1/uploads，整传 POST /v1/files 已删），按会话草稿放在内存里，切会话保留、刷新丢。
// 一台连接的草稿只属于那条连接（WeakMap<CoreClient, AttachStore>）：换地址 / 退出登录时旧 store 由 main.tsx 的 effect 卸掉
// （退订事件、中止正在传的、放掉 preview 的 blob:、清空草稿），不把上一台的附件带过来，也不留悬着的订阅。
// 大图先在端上缩到总像素 ≤ 400 万、长边 ≤ 8192（带透明存 PNG，否则 JPEG；GIF 不动）；HEIC/AVIF/BMP/TIFF 能解码就转；单个 ≤4 GB、每条 ≤10 个；离线时标「等待上传」，连上自动传。
// 每块 8 MB：断了从 Core 已收到的字节接着传，点重试也接着传，不从头来；达到 bulk_min_mb 且有 https 入口时走直连（lib/bulkRoute.ts）。
// 用法：const a = attach(client)；a.mount() / a.dispose()（main.tsx 的 effect，StrictMode 下成对跑）；a.add(key, files)；a.list(key)；a.remove(key, id)；a.retry(key, id)；a.take(key) 发送时取走已传完的。
import { useSyncExternalStore } from 'react'
import type { CoreClient } from './client'
import { t } from './i18n'
import { toast } from '../components/ui'
import { cancelUploadSession, uploadResumable } from './resumable'

export const MAX_BYTES = 4 * 1024 * 1024 * 1024
export const MAX_COUNT = 10
// 缩图（media-images M2）：总像素 ≤ 400 万、长边 ≤ 8192（长截图不再缩成一条）；带透明的存 PNG，不透明转 JPEG 0.9
const MAX_PIXELS = 4_000_000
const MAX_EDGE = 8192
const NATIVE = ['image/png', 'image/jpeg', 'image/webp'] // Core kind=image 认、超限才重编码（GIF 不动，保留动画）
const CONVERT = ['image/heic', 'image/heif', 'image/avif', 'image/bmp', 'image/tiff'] // Core 不收为图片：能解码就转成 JPEG / PNG

export interface Attachment { file_id: string; name: string; mime: string; size: number; kind: 'image' | 'file'; url: string; width?: number; height?: number }
export interface Draft {
  id: string; name: string; size: number; mime: string; kind: 'image' | 'file'; preview?: string
  status: 'waiting' | 'uploading' | 'done' | 'error'; progress: number; att?: Attachment; err?: string; file: File
  uploadId?: string // 分块续传的会话，重试时接着传
}

/** 有没有能传文件的 Core。c 为 null 是**合法状态**（访客页 / 无核页面在 CoreCtx 外面），这里不解引用它 */
const online = (c: CoreClient | null) => !!c && (c.info.state === 'connected' || c.info.state === 'local')

/** 有没有透明像素：缩到 64 边长抽样 alpha（够判断，省内存） */
function hasAlpha(bmp: ImageBitmap): boolean {
  const k = Math.min(1, 64 / Math.max(bmp.width, bmp.height))
  const cv = document.createElement('canvas'); cv.width = Math.max(1, Math.round(bmp.width * k)); cv.height = Math.max(1, Math.round(bmp.height * k))
  const g = cv.getContext('2d', { willReadFrequently: true })!; g.drawImage(bmp, 0, 0, cv.width, cv.height)
  const d = g.getImageData(0, 0, cv.width, cv.height).data
  for (let i = 3; i < d.length; i += 4) if (d[i] < 255) return true
  return false
}

async function shrink(f: File): Promise<File> {
  const convert = CONVERT.includes(f.type)
  if (!convert && !NATIVE.includes(f.type)) return f
  try {
    const bmp = await createImageBitmap(f)
    const k = Math.min(1, Math.sqrt(MAX_PIXELS / (bmp.width * bmp.height)), MAX_EDGE / Math.max(bmp.width, bmp.height))
    if (k >= 1 && !convert) { bmp.close(); return f }
    const alpha = f.type !== 'image/jpeg' && hasAlpha(bmp)
    const w = Math.max(1, Math.round(bmp.width * k)), h = Math.max(1, Math.round(bmp.height * k))
    const cv = document.createElement('canvas'); cv.width = w; cv.height = h
    cv.getContext('2d')!.drawImage(bmp, 0, 0, w, h); bmp.close()
    const type = alpha ? 'image/png' : 'image/jpeg'
    const blob = await new Promise<Blob | null>((r) => cv.toBlob(r, type, 0.9))
    if (!blob) return f
    return new File([blob], f.name.replace(/\.[^.]+$/, '') + (alpha ? '.png' : '.jpg'), { type })
  } catch { return f }
}

export class AttachStore {
  private drafts = new Map<string, Draft[]>()
  private subs = new Set<() => void>()
  private off: (() => void) | null = null
  private inflight = new Set<AbortController>()
  private uploads = new Map<string, AbortController>()
  version = 0
  constructor(private c: CoreClient | null) {}
  /** 挂到连接上（main.tsx 的 effect 调）：连上了就把「等待上传」的接着传。可重入——StrictMode 会 mount → dispose → mount */
  mount() {
    const c = this.c
    if (!c || this.off) return
    this.off = c.onState(() => { if (online(c)) for (const [k, l] of this.drafts) for (const d of l) if (d.status === 'waiting') this.upload(k, d.id) })
  }
  /** 卸掉：退订、中止正在传的、清空草稿（放掉 blob:）。换连接 / 退出登录 / 卸载都走这里，不留上一台的草稿 */
  dispose() {
    this.off?.(); this.off = null
    this.clearAll()
  }
  subscribe = (f: () => void) => { this.subs.add(f); return () => { this.subs.delete(f) } }
  private emit() { this.version++; this.subs.forEach((f) => f()) }
  list(k: string) { return this.drafts.get(k) ?? [] }
  private keyOf(k: string, id: string) { return k + '\u0000' + id }
  private abortDraft(k: string, id: string) {
    const key = this.keyOf(k, id)
    const ac = this.uploads.get(key)
    if (ac) { ac.abort(); this.uploads.delete(key) }
  }
  private cancelDrafts(list: Draft[]) {
    if (!this.c) return
    for (const d of list) if (d.uploadId && d.status !== 'done') void cancelUploadSession(this.c, d.uploadId)
  }
  private patch(k: string, id: string, p: Partial<Draft>) {
    const cur = this.list(k)
    if (!cur.some((d) => d.id === id)) return
    this.drafts.set(k, cur.map((d) => (d.id === id ? { ...d, ...p } : d))); this.emit()
  }

  add(k: string, files: FileList | File[]) {
    if (!this.c) return NO_CORE_HINT()   // 没有 Core 上下文：明确不做（不排队、不假装上传）
    const next = [...this.list(k)]
    const incoming = new Map<string, File>()
    for (const file of Array.from(files)) {
      if (file.size > MAX_BYTES) { toast(t('文件太大，单个不能超过 4 GB'), { tone: 'bad' }); continue }
      incoming.set(file.name || t('文件@@file'), file)
    }
    const fresh: Draft[] = []
    let full = false
    for (const [name, f] of incoming) {
      const at = next.findIndex(d => d.name === name)
      if (at < 0 && next.length >= MAX_COUNT) { full = true; continue }
      // HEIC / AVIF / BMP / TIFF 不少浏览器显示不了：先按文件放（不做 <img> 预览），上传前能解码转成 JPEG / PNG 才改成图片，草稿保留原名以便同名替换（和 Core kind=image 只认四种一致）
      const kind = /^image\/(png|jpeg|webp|gif)$/.test(f.type) ? 'image' : 'file'
      const draft: Draft = { id: Math.random().toString(36).slice(2), name, size: f.size, mime: f.type, kind, file: f,
        preview: kind === 'image' ? URL.createObjectURL(f) : undefined, status: 'waiting', progress: 0 }
      if (at < 0) next.push(draft)
      else {
        this.release(k, next[at])
        next[at] = draft
      }
      fresh.push(draft)
    }
    if (full) toast(t('一次最多 10 个附件'), { tone: 'bad' })
    if (!fresh.length) return
    this.drafts.set(k, next); this.emit()
    if (online(this.c)) for (const d of fresh) this.upload(k, d.id)
  }

  private release(k: string, d: Draft) {
    this.abortDraft(k, d.id)
    if (d.preview?.startsWith('blob:')) URL.revokeObjectURL(d.preview)
    // 分块上传到一半被移除：先中止本端这一条，再告诉当前连接的 Core 丢掉半截文件（走当前线路 / 中继隧道，失败留 warn；Core 24 小时后也会清）
    this.cancelDrafts([d])
  }

  remove(k: string, id: string) {
    const d = this.list(k).find(x => x.id === id)
    if (!d) return
    this.release(k, d)
    this.drafts.set(k, this.list(k).filter((x) => x.id !== id)); this.emit()
  }

  retry(k: string, id: string) {
    if (!this.c) return NO_CORE_HINT()
    if (online(this.c)) this.upload(k, id); else this.patch(k, id, { status: 'waiting', err: undefined })
  }

  /** 发送时取走已传完的附件；没传上去的留在草稿里（不静默丢掉，等用户重试或移除） */
  take(k: string): Attachment[] {
    const out = this.list(k).filter((d) => d.status === 'done' && d.att).map((d) => d.att!)
    const left = this.list(k).filter((d) => !(d.status === 'done' && d.att))
    if (left.length) this.drafts.set(k, left); else this.drafts.delete(k)
    this.emit()
    return out
  }

  /** 已传好的附件放回草稿（编辑排着的消息时带回输入框，T-019）；整份替换 */
  restore(k: string, atts: Attachment[]) {
    this.drafts.set(k, atts.map((a) => ({ id: a.file_id, name: a.name, size: a.size, mime: a.mime, kind: a.kind, file: new File([], a.name, { type: a.mime }),
      preview: a.kind === 'image' ? a.url + (a.url.includes('?') ? '&' : '?') + 'inline=1' : undefined, status: 'done' as const, progress: 1, att: a })))
    this.emit()
  }

  /** 丢掉这个键下的全部附件（离开新旁聊草稿页时用，sidechat S-02） */
  clear(k: string) {
    if (!this.drafts.has(k)) return
    const list = this.list(k)
    for (const d of list) {
      this.abortDraft(k, d.id)
      if (d.preview && d.status !== 'done') URL.revokeObjectURL(d.preview)
    }
    this.cancelDrafts(list)
    this.drafts.delete(k); this.emit()
  }

  /** 丢掉全部键下的附件（切 host_id / dispose 时用）：preview 的 blob: 一律释放，不跟着旧连接留着 */
  clearAll() {
    for (const ac of this.inflight) ac.abort()
    this.inflight.clear()
    this.uploads.clear()
    if (!this.drafts.size) return
    for (const [, l] of this.drafts) {
      for (const d of l) if (d.preview && d.status !== 'done') URL.revokeObjectURL(d.preview)
      this.cancelDrafts(l)
    }
    this.drafts.clear(); this.emit()
  }

  private async upload(k: string, id: string) {
    if (!this.c) return   // 没有 Core 上下文：不发请求
    const d0 = this.list(k).find((x) => x.id === id)
    if (!d0 || d0.status === 'uploading' || d0.status === 'done') return
    this.patch(k, id, { status: 'uploading', progress: d0.uploadId ? d0.progress : 0, err: undefined }) // 续传：进度环从已传的位置接着走，不先归零
    let file = d0.kind === 'image' ? await shrink(d0.file) : d0.file
    if (!this.list(k).some((x) => x.id === id)) return // shrink 期间已被移除 / 清空：别再发上传
    if (CONVERT.includes(d0.file.type)) {
      const j = await shrink(d0.file)
      if (!this.list(k).some(x => x.id === id)) return
      if (j !== d0.file) { file = j; this.patch(k, id, { kind: 'image', file: j, mime: j.type, size: j.size, preview: URL.createObjectURL(j) }) }
    }
    return this.uploadChunked(k, id, file, d0.uploadId) // 一律走续传会话（整传 POST /v1/files 已删）
  }

  /** 续传会话上传（见 uploadResumable）：进度、uploadId 写回草稿；失败留着 uploadId 等用户点重试 */
  private async uploadChunked(k: string, id: string, file: File, uploadId?: string) {
    if (!this.c) return
    const ac = new AbortController()
    const key = this.keyOf(k, id)
    const prev = this.uploads.get(key)
    if (prev) prev.abort()
    this.uploads.set(key, ac)
    this.inflight.add(ac)
    try {
      const r = await uploadResumable(this.c, file, {
        uploadId, sessionId: sessionOf(k), signal: ac.signal, alive: () => this.list(k).some((x) => x.id === id),
        onProgress: (f) => this.patch(k, id, { progress: f }), onUploadId: (u) => this.patch(k, id, { uploadId: u }),
      })
      if (r.ok) return this.patch(k, id, { status: 'done', progress: 1, att: r.att as unknown as Attachment, uploadId: undefined })
      if (r.err === 'gone') return
      if (r.err === 'too_large') return this.patch(k, id, { status: 'error', err: t('文件太大，单个不能超过 4 GB') })
      this.patch(k, id, { status: online(this.c) ? 'error' : 'waiting', err: t('没传上去，点一下重试') })
    } finally {
      this.inflight.delete(ac)
      if (this.uploads.get(key) === ac) this.uploads.delete(key)
    }
  }
}

/** 草稿键是旁聊的会话 id 时记到上传上：没发出去就删了这条旁聊，Core 按它把附件一起清掉 */
const sessionOf = (k: string) => (k.startsWith('ses_') ? k : undefined)

/** 没有 Core 上下文（访客页 / 无核页面 / 首帧）时的显式分支：附件功能整体不可用。
 *  说一句人话、什么都不做——不去读 null.info、不排队、不发请求；list/take 照常返回空，调用方不用改。 */
const NO_CORE_HINT = () => toast(t('这个页面不能上传附件'), { tone: 'bad' })

/** 每台连接一份草稿：换连接 = 另开一份，旧的那份由 main.tsx 的 effect 卸掉（dispose） */
const stores = new WeakMap<CoreClient, AttachStore>()
/** 没有 Core 上下文时用的惰性实例：和真 store 分开，别让一次 null 把有核的实例占掉（占掉之后聊天页就再也传不上文件） */
const inert = new AttachStore(null)
/** c 为 null = 没有 Core 上下文：返回惰性 store（只存内存草稿，永不发请求）。 */
export function attach(c: CoreClient | null): AttachStore {
  if (!c) return inert
  let s = stores.get(c)
  if (!s) { s = new AttachStore(c); stores.set(c, s) }
  return s
}

export function useDrafts(c: CoreClient | null, k: string): Draft[] {
  const s = attach(c)
  useSyncExternalStore(s.subscribe, () => s.version, () => s.version)
  return s.list(k)
}
