// 产物预览页（规格 ~/Documents/pam-muse-ref/specs/artifacts-preview.md）：#/artifacts?a=<id> 时产物页整页换成这里（侧栏保留）。
// 顶栏：圆形返回 + 标题（居左单行）+ 圆形 ⋯（下载 / 复制全文 / 删除）。内容按类型：HTML（沙箱、能跑脚本、演示翻页）、图片、PDF、代码、markdown、
// 文本、CSV、JSON、音视频、office 与其他（文件块 + 下载）。状态：加载骨架、没加载出来、已删除、连接断开、内容为空、只显示开头。
// media-file-render（specs/media-file-render.md）：#/artifacts?f=<file_id> = 用户在聊天里发的文件（MFR-03），内容从 /v1/files/{id} 取，没有删除；
// 代码 / JSON / log 左侧行号（MFR-06）；macOS 壳里 ⋯ 多“用其他应用打开 / 快速查看 / 分享”（原生 file.open，MFR-04）。
import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type PointerEvent } from 'react'
import DOMPurify from 'dompurify'
import { go, useConn, useCore, useEvents } from '../lib/core'
import { router } from '../lib/router'
import { layerManager } from '../lib/layerManager'
import { useEscapeConsumer } from '../lib/useLayer'
import { copyNow } from '../lib/clipboard'
import { useModule } from '../lib/modules'
import { restoreArtifact, trashOrConfirm, UNDO_MS } from '../lib/artifactDelete'
import { forward, forwardNote, stopNote, stopSharing } from '../lib/artifactShare'
import { stripToken, useTicketSrc, type CoreClient, type CoreError } from '../lib/client'
import type { Artifact, ArtifactSource } from '../lib/types'
import { sourceRoute, sourceText } from '../lib/artifactSource'
import { md } from '../lib/format'
import { CODE_EXT, highlight, highlightBlocks, langOf } from '../lib/highlight'
import { t } from '../lib/i18n'
import { Icon } from '../components/Icon'
import { Dialog, ErrorState, Menu, PageState, toast, transition } from '../components/ui'
import { download, FileBadge, fileKey, fileMeta, fileName, openSite, withQuery, type FileInfo } from '../components/FileCard'
import { ArchiveList } from '../components/ArchiveList'
import { ArtifactRename } from '../components/ArtifactRename'
import { failText, fetchFile as nativeFetch, nativeFiles, revealSaved, type Then } from '../lib/fileFetch'
import { isElectronShell, isMacShell } from '../lib/bridge'
import { previewRequest, previewSource, readText } from '../lib/artifactText'
import { memberSizes, memberUrl, openVersions, reportFilePreview, seeds, uploads, type ArchiveSrc, type Seed } from '../lib/artifactNav'
export { memberUrl, openArtifact, openMember, openUpload, openVersions } from '../lib/artifactNav'
export type { ArchiveSrc, Seed, UploadSeed } from '../lib/artifactNav'

/** 从历史版本返回：应用内进来的回到原处，直接打开链接的回到这个产物的预览页 */
export function leaveVersions(id: string) {
  router.back({ page: 'artifacts', q: { a: id } })
}

/** 预览和历史版本共用同一条返回路径，HTML 预览中的按键由 iframe 桥转发。 */
export function usePreviewEscape(back: () => void, active = true) {
  useEscapeConsumer(active, (e) => {
    if (e.defaultPrevented || layerManager.hasOpenLayers() || (e.target instanceof Element && e.target.closest('input,textarea,select,[contenteditable]'))) return false
    back()
    return true
  })
  useEffect(() => {
    if (!active) return
    const m = (e: MessageEvent) => {
      if (e.data?.pam !== 'esc' || layerManager.hasOpenLayers()) return
      if ([...document.querySelectorAll<HTMLIFrameElement>('.ap-frame')].some((f) => f.contentWindow === e.source)) back()
    }
    window.addEventListener('message', m)
    return () => window.removeEventListener('message', m)
  }, [back, active])
}
export const seedTitle = (id: string) => seeds.get(id)?.title ?? ''
const OFFICE = new Set(['docx', 'doc', 'pptx', 'ppt', 'key', 'xlsx', 'xls', 'odt', 'odp', 'ods', 'pages', 'numbers'])
const AUDIO = new Set(['mp3', 'm4a', 'wav', 'ogg', 'oga', 'aac', 'flac', 'opus'])
const ARCHIVE = new Set(['zip', 'rar', '7z', 'tar', 'gz', 'tgz', 'bz2', 'xz'])
const VIDEO = new Set(['mp4', 'mov', 'webm', 'm4v'])
const IMAGE = new Set(['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'bmp', 'avif'])
const KIND_EXT: Record<string, string> = { markdown: 'md', md: 'md', letter: 'md', text: 'txt', code: 'txt', csv: 'csv', json: 'json', html: 'html', web: 'html' }
type Mode = 'site' | 'html' | 'image' | 'pdf' | 'audio' | 'video' | 'office' | 'archive' | 'other' | 'md' | 'csv' | 'json' | 'code' | 'text'
const TEXT_MODES = new Set<Mode>(['md', 'csv', 'json', 'code', 'text'])
const COLUMN_MODES = new Set<Mode>(['md', 'csv', 'json', 'code', 'text', 'other', 'archive'])
const FULL_PREVIEW_STYLE = { minHeight: 'min(720px, calc(100dvh - 180px))' }

// Core 找不到磁盘文件时 size 和 mtime 都是 0。空文件仍有 mtime，托管网页不依赖本地文件。
const missingFile = (mode: Mode, file: FileInfo) => mode !== 'site' && !file.size && !file.mtime
const needsColumnLayout = (mode: Mode, file?: FileInfo) =>
  !file || missingFile(mode, file) || COLUMN_MODES.has(mode) || (mode === 'office' && !file.preview_url)

function extOf(a: { ext?: string; kind?: string; file?: FileInfo; name?: string } | Seed | undefined): string {
  if (!a) return ''
  const x = a as Artifact
  return (x.file?.ext || x.ext || (x.file?.name || x.name || '').split('.').pop() || KIND_EXT[x.kind ?? ''] || '').toLowerCase()
}
function modeOf(ext: string, viewer?: string, binary?: boolean): Mode {
  if (viewer === 'site') return 'site'
  if (ext === 'html' || ext === 'htm' || viewer === 'html') return 'html'
  if (IMAGE.has(ext) || viewer === 'image') return 'image'
  if (ext === 'pdf') return 'pdf'
  if (AUDIO.has(ext)) return 'audio'
  if (VIDEO.has(ext)) return 'video'
  if (OFFICE.has(ext)) return 'office'
  if (ext === 'zip') return 'archive'  // 压缩包内容列表（media-file-packages MF-04）；rar / 7z / tar 只有文件块
  if (ext === 'md' || ext === 'markdown') return 'md'
  if (ext === 'csv') return 'csv'
  if (ext === 'json') return 'json'
  if (CODE_EXT.has(ext)) return 'code'
  if (binary) return 'other'
  return 'text'
}

/** 带 Authorization 头取产物文件（令牌不进能跑脚本的 iframe 地址，规格 §4） */
async function fetchFile(c: CoreClient, path: string, init?: RequestInit): Promise<Response> {
  // B8：令牌只走 Authorization 头，地址里一个字节都不带（c.httpFetchAuth 内部就是这么发的）
  const r = await c.httpFetchAuth(path, init)
  if (!r.ok) throw Object.assign(new Error(String(r.status)), { status: r.status })
  return r
}
/** 边下边报进度（D1）：有 Content-Length 才报百分比；读完拼回一个 Response 交给后面的 read */
async function withProgress(r: Response, on: (pct: number) => void): Promise<Response> {
  const total = Number(r.headers.get('content-length')) || 0
  if (!total || !r.body) return r
  const rd = r.body.getReader(), parts: Uint8Array[] = []
  let got = 0
  for (;;) {
    const { done, value } = await rd.read()
    if (done) break
    parts.push(value); got += value.length
    on(Math.min(99, Math.floor((got / total) * 100)))
  }
  return new Response(new Blob(parts as BlobPart[]), { headers: r.headers })
}

/** 用户在聊天里发的文件（MFR-03）：附件里的 name / size / mime 先存着，标题和类型立即有 */
/** 上传文件能不能进预览页：zip 等（other）不能，点了照旧下载 */
export const uploadPreviewable = (name: string) => { const e = (name.split('.').pop() || '').toLowerCase(); return /\.(txt|text)$/i.test(name) || ARCHIVE.has(e) || (name.includes('.') && modeOf(e, undefined, true) !== 'other') }
const TEXT_LIMIT = 1 << 20
const PREVIEW_OFFICE = new Set(['docx', 'pptx', 'xlsx'])
/** Content-Disposition 里的文件名（filename*=UTF-8'' 优先） */
function dispName(h: string | null): string {
  if (!h) return ''
  const m = /filename\*=UTF-8''([^;]+)/i.exec(h)
  if (m) try { return decodeURIComponent(m[1]) } catch { /* 用下面的 */ }
  return /filename="([^"]*)"/i.exec(h)?.[1] ?? ''
}
/** 上传文件拼成产物预览页用的形状：二进制不取内容（渲染组件自己按 url 取），文本取开头 1 MiB（Range） */
async function loadUpload(c: CoreClient, id: string): Promise<Artifact & { truncated?: boolean }> {
  const seed = uploads.get(id)
  const url = seed?.url || `/v1/files/${encodeURIComponent(id)}`
  let name = seed?.name || '', size = seed?.size ?? 0, mime = seed?.mime || ''
  if (!name) {
    const r = await c.httpFetchAuth(url, { method: 'HEAD' })
    if (!r.ok) throw Object.assign(new Error(String(r.status)), { code: r.status === 404 ? 'not_found' : r.status === 401 ? 'offline' : 'error' })
    name = dispName(r.headers.get('content-disposition')) || t('文件@@file'); size = Number(r.headers.get('content-length')) || 0; mime = r.headers.get('content-type') || ''
  }
  const ext = (name.includes('.') ? name.split('.').pop() || '' : '').toLowerCase()
  const mode = modeOf(ext, undefined, true)
  const text = TEXT_MODES.has(mode) || /^(text\/|application\/json)/.test(mime) || ext === 'txt' || ext === 'text'
  const file: FileInfo = { name, size, mime, ext, url, mtime: 1, ...(PREVIEW_OFFICE.has(ext) ? { preview_url: seed?.preview_url || `/v1/files/${encodeURIComponent(id)}/preview` } : {}) }
  const base = { artifact_id: '', title: name, kind: text ? 'text' : 'file', created_at: 0, ext, file }
  if (!text) return { ...base, binary: true }
  const r = await c.httpFetchAuth(url, { headers: { Range: `bytes=0-${TEXT_LIMIT - 1}` } })
  if (!r.ok) throw Object.assign(new Error(String(r.status)), { code: r.status === 404 ? 'not_found' : r.status === 401 ? 'offline' : 'error' })
  const b = await r.arrayBuffer()
  const total = Number(/\/(\d+)$/.exec(r.headers.get('content-range') || '')?.[1]) || b.byteLength
  if (!file.size) file.size = total
  let content: string
  try { content = new TextDecoder('utf-8', { fatal: b.byteLength >= total }).decode(b) } catch { content = new TextDecoder('gb18030').decode(b) }
  return { ...base, content, truncated: total > b.byteLength }
}

/** macOS 壳：原生下载到缓存后打开 / 快速查看 / 存到“下载” / 在 Finder 中显示 / 分享（MFR-04、media-file-packages MF-13，lib/fileFetch）。
 *  anchor = 菜单按钮的位置，分享面板贴着它弹；失败给 toast（预览页没有卡片第二行） */
function nativeFile(c: CoreClient, file: FileInfo, mode: Then, expectedSha256?: string) {
  const btn = document.querySelector('.ap-top-end button')?.getBoundingClientRect()
  let url = fileSrc(file)
  if (expectedSha256) url += (url.includes('?') ? '&' : '?') + 'sha256=' + encodeURIComponent(expectedSha256)
  const cacheKey = expectedSha256 ? `${fileKey(file)}-${expectedSha256.slice(0, 16)}`.replace(/[^A-Za-z0-9._-]+/g, '_') : fileKey(file)
  void nativeFetch(c.httpUrl.bind(c), cacheKey, url, file.download_name || fileName(file), mode, btn, () => c.httpAuthHeaders()).then((r) => {
    if (r.ok && mode === 'save' && r.path) toast(t('已存到“下载”'), { tone: 'ok', action: { label: t('在 Finder 中显示'), run: () => revealSaved(r.path!) } })
    else if (!r.ok) toast(failText(r.reason ?? 'other', (file.ext || '').toUpperCase()), { tone: 'bad' })
  })
}

/** 压缩包里的单个文件（MF-04）：#/artifacts?a=<id>&m=<条目路径>（或 f=<file_id>&m=）。内容从 /member?path= 取，支持 Range（视频能拖动） */
async function loadMember(c: CoreClient, src: ArchiveSrc, path: string): Promise<Artifact & { truncated?: boolean }> {
  const url = memberUrl(src, path)
  const name = path.split('/').pop() || path
  const ext = (name.includes('.') ? name.split('.').pop() || '' : '').toLowerCase()
  const text = TEXT_MODES.has(modeOf(ext, undefined, true)) || ext === 'txt'
  const err = (st: number) => Object.assign(new Error(String(st)), { code: st === 404 ? 'not_found' : st === 401 ? 'offline' : 'error' })
  let size = memberSizes.get(url) ?? 0
  if (!size) {  // 刷新后没有列表带过来的大小：HEAD 取 Content-Length
    const r = await c.httpFetchAuth(url, { method: 'HEAD' }).catch(() => null)
    if (!r) throw err(0)
    if (!r.ok) throw err(r.status)
    size = Number(r.headers.get('content-length')) || 0
  }
  const file: FileInfo = { name, ext, size, url, mtime: 1 }
  const base = { artifact_id: '', title: name, kind: text ? 'text' : 'file', created_at: 0, ext, file }
  if (!text) return { ...base, binary: true }
  const r = await fetchFile(c, url).catch((e) => { throw err(e.status ?? 0) })
  const rd = r.body!.getReader(), parts: Uint8Array[] = []
  let got = 0
  for (;;) {
    const { done, value } = await rd.read()
    if (done) break
    parts.push(value); got += value.length
    if (got >= TEXT_LIMIT) { void rd.cancel(); break }
  }
  const b = new Uint8Array(await new Blob(parts as BlobPart[]).arrayBuffer()).slice(0, TEXT_LIMIT)
  const cut = got >= TEXT_LIMIT && size > TEXT_LIMIT
  let content: string
  try { content = new TextDecoder('utf-8', { fatal: !cut }).decode(b) } catch { content = new TextDecoder('gb18030').decode(b) }
  return { ...base, content, truncated: cut }
}

type State = { kind: 'loading' } | { kind: 'error' } | { kind: 'gone' } | { kind: 'offline' } | { kind: 'ok'; a: Artifact & { truncated?: boolean } }

// 只在预览内容或错误提示已经挂载后回报。历史版本等复用 Content 的入口没有文件卡来源。
const PreviewResult = createContext<(ok: boolean) => void>(() => {})
function usePreviewResult(ok?: boolean) {
  const report = useContext(PreviewResult)
  useEffect(() => { if (ok !== undefined) report(ok) }, [report, ok])
  return report
}

export function ArtifactView({ id, upload = false, member }: { id: string; upload?: boolean; member?: string | null }) {
  const c = useCore()
  const trashOn = useModule('trash')
  const conn = useConn()
  const online = conn.state === 'connected' || conn.state === 'local'
  const [st, setSt] = useState<State>({ kind: 'loading' })
  const route = router.getLocation()
  const report = useCallback((ok: boolean) => {
    if (!upload && !member) reportFilePreview(c, route, id, ok)
  }, [c, route, id, upload, member])
  useEffect(() => { if (st.kind === 'gone' || st.kind === 'error') report(false) }, [st.kind, report])
  const [confirm, setConfirm] = useState(false)
  const [renaming, setRenaming] = useState(false)
  const [busy, setBusy] = useState(false)
  const deleting = useRef(false)
  const useed = upload ? uploads.get(id) : undefined
  const seed: Seed | undefined = upload ? (useed && { title: useed.name, ext: (useed.name.split('.').pop() || '').toLowerCase() }) : seeds.get(id)
  const src: ArchiveSrc = upload ? { file_id: id } : { artifact_id: id }
  const load = useCallback(() => (member ? loadMember(c, upload ? { file_id: id } : { artifact_id: id }, member) : upload ? loadUpload(c, id) : c.request<Artifact & { truncated?: boolean }>('artifacts.get', { artifact_id: id }))
    .then((a) => setSt({ kind: 'ok', a }))
    .catch((e: CoreError) => setSt((s) => e.code === 'not_found' ? { kind: 'gone' } : s.kind === 'ok' ? s
      : { kind: e.code === 'offline' ? 'offline' : 'error' })), [c, id, upload, member])
  // 不在线：首次连接还没失败过（idle / 第一次 connecting）显示骨架，其余（重连中、失败后再连）都显示“连接断开”
  const firstConnect = (conn.state === 'idle' || conn.state === 'connecting') && !conn.fails && !conn.error
  useEffect(() => { if (online) load(); else setSt((s) => (s.kind === 'ok' ? s : { kind: firstConnect ? 'loading' : 'offline' })) }, [online, load, firstConnect])
  useEffect(() => { const el = document.getElementById('page'); if (el) el.scrollTop = 0 }, [id])
  useEvents(['artifacts.updated'], (e) => {
    const p = (e.payload || {}) as { artifact_id?: string; change?: string }
    if (upload || member || p.artifact_id !== id || deleting.current) return
    if (p.change === 'removed') setSt({ kind: 'gone' }); else load()
  })
  const back = useCallback(() => {
    router.back({ page: 'artifacts', q: member ? (upload ? { f: id } : { a: id }) : undefined })
  }, [id, member, upload])
  usePreviewEscape(back, !confirm && !renaming)
  const onGone = useCallback(() => setSt({ kind: 'gone' }), [])

  const a = st.kind === 'ok' ? st.a : null
  const file: FileInfo | undefined = a ? (a.file ?? { artifact_id: a.artifact_id, title: a.title, kind: a.kind }) : undefined
  const ext = extOf(a ?? seed)
  const mode = modeOf(ext, a?.file?.viewer ?? seed?.viewer, a?.binary)
  const title = a?.title || seed?.title || ''
  const isText = TEXT_MODES.has(mode) && !a?.binary
  const dl = () => file && download(c, file)
  // 截断的文本（只拿到开头 1 MiB）复制前先从 /file 取全文；Safari / WKWebView 要求在点击当下写剪贴板，所以交一个 Promise 给 ClipboardItem
  const copy = () => {
    const full = a?.truncated && file ? fetchFile(c, fileSrc(file)).then(readText) : null
    const cb = navigator.clipboard
    const w = !full ? copyNow(a?.content ?? '') : typeof ClipboardItem !== 'undefined' && cb?.write
      ? cb.write([new ClipboardItem({ 'text/plain': full.then((x) => new Blob([x], { type: 'text/plain' })) })])
      : full.then((x) => copyNow(x))
    w.then(() => toast(t('已复制'), { tone: 'ok' }), () => toast(t('未能复制到剪贴板'), { tone: 'bad' }))
  }
  // 菜单里的「删除」：可恢复就直接进回收站并给「撤销」，不先确认；回收站关着才弹确认框（永久删除）
  const del = async () => {
    if (deleting.current) return
    const origin = router.getLocation()
    setBusy(true); deleting.current = true
    const step = await trashOrConfirm(c, id, trashOn)
    setBusy(false)
    if (step === 'trashed') {
      toast(t('已移到回收站'), { tone: 'ok', ms: UNDO_MS, action: { label: t('撤销'), run: () => { void restoreArtifact(c, id).then((ok) => toast(ok ? t('已恢复') : t('没能恢复，稍后再试'), { tone: ok ? 'ok' : 'bad' })) } } })
      seeds.delete(id)
      if (router.getLocation() === origin) back()
      return
    }
    deleting.current = false
    if (step === 'confirm') setConfirm(true)
    else if (step === 'gone') setSt({ kind: 'gone' })
    else toast(t('没能删除，稍后再试'), { tone: 'bad' })
  }
  const remove = async () => {
    if (deleting.current) return
    const origin = router.getLocation()
    setBusy(true); deleting.current = true
    try {
      await c.request('artifacts.remove', { artifact_id: id })
      setConfirm(false); toast(t('已删除'), { tone: 'ok' })
      seeds.delete(id)
      if (router.getLocation() === origin) back()
    } catch (e) {
      deleting.current = false
      if ((e as CoreError).code === 'not_found') { setConfirm(false); setSt({ kind: 'gone' }) } else toast(t('没能删除，稍后再试'), { tone: 'bad' })
    } finally { setBusy(false) }
  }
  const fwd = async () => {
    // 全屏预览绑定当前可见内容的 SHA；页面未刷新而另一端重做时 Core 回 stale，绝不转发新版本。
    const visibleArtifactSha = a?.sha256
    const r = await forward(c, id, title, a?.share_url, { expectedSha256: visibleArtifactSha })
    const n = r === 'gone' ? null : forwardNote(r)
    if (r === 'gone') setSt({ kind: 'gone' })
    if (n) toast(n.text, { tone: n.tone })
  }
  const unshare = async () => {
    const n = stopNote(await stopSharing(c, id))
    toast(n.text, { tone: n.tone })
  }
  const native = nativeFiles() && !!file && mode !== 'site'
  const column = needsColumnLayout(mode, file)

  return (
    <div className="ap-page">
      <header className="ap-top">
        <button className="icon-btn ap-round" onClick={back} aria-label={t('返回')} title={t('返回')}><Icon name="back" /></button>
        <h1 className="t-card-title ap-title" title={title}>{title}</h1>
        <div className="ap-top-end">
          {a && <Menu label={t('「{0}」的更多操作', title)} btnClass="icon-btn ap-round" items={[
            mode === 'site' && { label: t('在浏览器打开'), onSelect: () => file && openSite(c.httpUrl.bind(c), file) },
            native && { label: t('用其他应用打开'), onSelect: () => nativeFile(c, file!, 'open', a?.sha256) },
            native && { label: t('快速查看'), onSelect: () => nativeFile(c, file!, 'quicklook', a?.sha256) },
            native && { label: t('分享'), onSelect: () => nativeFile(c, file!, 'share', a?.sha256) },
            native ? { label: t('下载'), onSelect: () => nativeFile(c, file!, 'save', a?.sha256) } : { label: t('下载'), onSelect: dl },
            native && isMacShell() && { label: t('在 Finder 中显示'), onSelect: () => nativeFile(c, file!, 'reveal', a?.sha256) },
            !upload && !member && { label: t('重命名'), onSelect: () => setRenaming(true) },
            !upload && !member && { label: t('转发'), onSelect: () => void fwd() },
            !upload && !member && a.shared && { label: t('已分享 · 停止分享'), onSelect: () => void unshare() },
            isText && { label: t('复制全文'), onSelect: copy },
            !upload && !member && { label: t('历史版本'), onSelect: () => openVersions(id) },
            !upload && !member && { label: t('删除'), onSelect: () => void del(), danger: true, sep: true },
          ]} />}
        </div>
      </header>
      {a?.source && !upload && !member && <SourceLine s={a.source} />}
      <div className={`ap-body ${column ? 'col' : 'full'}${st.kind === 'gone' || st.kind === 'offline' || st.kind === 'error' ? ' state' : ''}`}
        style={column ? undefined : FULL_PREVIEW_STYLE}>
        {/* 整个预览区的状态：整页居中态（PageState）；内容块内部失败（下方各 Viewer 的 Msg）仍居左 */}
        {st.kind === 'gone' ? <PageState kind="info" graceMs={0} title={upload || member ? t('这个文件已经不在了') : t('这个产物已删除')} action={t('返回')} onAction={back} />
          : st.kind === 'offline' ? <PageState kind="offline" title={t('现在连不上 Familiar，连上后会自动刷新。')} />
          : st.kind === 'error' ? <ErrorState page onRetry={() => { setSt({ kind: 'loading' }); load() }} />
          : !a ? <Skel mode={mode} />
          : <PreviewResult.Provider value={report}><Content a={a} mode={mode} ext={ext} file={file!} onGone={onGone} src={src} /></PreviewResult.Provider>}
      </div>
      {renaming && a && <ArtifactRename id={id} title={a.title} onClose={() => setRenaming(false)} onGone={onGone} />}
      {confirm && (
        <Dialog title={t('删除“{0}”？', title)} onClose={() => !busy && setConfirm(false)}>
          <p className="t-body" style={{ margin: '0 0 16px' }}>{t('删除后，产物页和聊天里的文件卡都打不开了，我生成的文件也会一起删掉。删除后不能撤销。')}</p>
          <div className="row" style={{ justifyContent: 'flex-end' }}>
            <button className="btn" onClick={() => setConfirm(false)} disabled={busy}>{t('取消')}</button>
            <button className="btn danger" onClick={remove} disabled={busy}>{t('删除')}</button>
          </div>
        </Dialog>
      )}
    </div>
  )
}

function SourceLine({ s }: { s: ArtifactSource }) {
  const to = sourceRoute(s)
  const text = sourceText(s)
  return <p className="t-caption muted ap-src">{to ? <button className="link-btn" onClick={() => transition(() => go(to[0], to[1]))}>{text}</button> : text}</p>
}

/** 历史版本的预览（pages/ArtifactVersions.tsx）：artifacts.version 形状同 artifacts.get，按同一套类型渲染；
 *  文件从 /versions/{n}/file 取，office 用那一版的 /preview，网页开 @n/ 只读预览。压缩包只给文件块（成员列表是现在的那份） */
export function VersionBody({ id, n }: { id: string; n: number }) {
  const c = useCore()
  const [st, setSt] = useState<State>({ kind: 'loading' })
  const [k, setK] = useState(0)
  useEffect(() => {
    let alive = true
    setSt({ kind: 'loading' })
    c.request<Artifact & { truncated?: boolean }>('artifacts.version', { artifact_id: id, version: n })
      .then((a) => { if (alive) setSt({ kind: 'ok', a }) })
      .catch((e: CoreError) => { if (alive) setSt({ kind: e.code === 'not_found' ? 'gone' : e.code === 'offline' ? 'offline' : 'error' }) })
    return () => { alive = false }
  }, [c, id, n, k])
  const onGone = useCallback(() => setSt({ kind: 'gone' }), [])
  const a = st.kind === 'ok' ? st.a : null
  const file: FileInfo | undefined = a?.file
  const ext = extOf(a ?? undefined)
  const m = modeOf(ext, file?.viewer, a?.binary)
  const mode: Mode = m === 'archive' ? 'other' : m
  const column = needsColumnLayout(mode, file)
  return (
    <div className={`ap-body ${column ? 'col' : 'full'}${st.kind === 'ok' || st.kind === 'loading' ? '' : ' state'}`}
      style={column ? undefined : FULL_PREVIEW_STYLE}>
      {st.kind === 'gone' ? <PageState kind="info" graceMs={0} title={t('这一版已经拿不到了')} />
        : st.kind === 'offline' ? <PageState kind="offline" title={t('现在连不上 Familiar，连上后会自动刷新。')} />
        : st.kind === 'error' ? <ErrorState page onRetry={() => setK((x) => x + 1)} />
        : !a || !file ? <Skel mode={mode} />
        : <Content a={a} mode={mode} ext={ext} file={file} onGone={onGone} src={{ artifact_id: id }} />}
    </div>
  )
}

function Msg({ text, action, onAction }: { text: string; action?: string; onAction?: () => void }) {
  return <div className="ap-msg" role="alert"><p className="t-body">{text}</p>{action && <button className="btn" onClick={onAction}>{action}</button>}</div>
}

function Skel({ mode }: { mode: Mode }) {
  if (COLUMN_MODES.has(mode)) return <div className="ap-skel" aria-hidden="true">{[70, 95, 88, 92, 60, 85, 40].map((w, i) => <i key={i} className="skel" style={{ width: w + '%' }} />)}</div>
  return <div className="ap-skel block skel" aria-hidden="true" />
}

function Content({ a, mode, ext, file, onGone, src }: { a: Artifact & { truncated?: boolean }; mode: Mode; ext: string; file: FileInfo; onGone: () => void; src: ArchiveSrc }) {
  const content = a.content ?? ''
  const missing = missingFile(mode, file)
  const text = TEXT_MODES.has(mode) && !a.binary
  const empty = (text && !content.trim() && !a.truncated) || (a.binary && !file.size && mode !== 'site')
  const unavailable = missing || empty || mode === 'other' || (mode === 'office' && !file.preview_url)
  const report = usePreviewResult(unavailable ? false : text && content.trim() ? true : undefined)
  if (missing) return <Msg text={t('找不到这个产物的文件，可能被移动或删除了。')} action={t('回到产物列表')} onAction={() => transition(() => go('artifacts'))} />
  if (empty) return <Msg text={t('内容为空')} />
  const more = a.truncated ? <p className="t-caption ap-pv-note">{t('文件较大，只显示了开头。完整内容请下载。')}</p> : null
  switch (mode) {
    case 'site': return <SiteFrame file={file} title={a.title} />
    case 'html': return <HtmlFrame key={fileKey(file)} file={file} fallback={a.truncated ? '' : content} title={a.title} slides={file.page_unit === 'slides' ? file.pages ?? 0 : 0} onGone={onGone} />
    case 'image': return <ImageView file={file} title={a.title} />
    case 'pdf': return <PdfView file={file} title={a.title} onGone={onGone} />
    case 'audio': return <MediaView file={file} video={false} key={file.mtime} />
    case 'video': return <MediaView file={file} video key={file.mtime} />
    case 'office': return file.preview_url ? <OfficeFrame file={file} title={a.title} onGone={onGone} /> : <FileBlock file={file} />
    case 'archive': return <ArchiveList src={src} file={file} onPreview={report} />
    case 'other': return <FileBlock file={file} note={ARCHIVE.has(ext) ? t('这种压缩包不能在应用里打开') : t('这种文件不能直接预览')} />
    case 'md': return <><Doc text={content} />{more}</>
    case 'csv': return <><CsvTable text={content} />{more}</>
    case 'json': return <><JsonView text={content} />{more}</>
    case 'code': return <><CodeLines text={content} html={highlight(content, ext === 'log' ? '' : langOf(ext))} />{more}</>
    default: return <><div className="t-body ap-pv-text">{content}</div>{more}</>
  }
}

/** 文档：type-body、760 栏、居左；表格横滑（md() 已包 .md-table）、任务列表（☐/☑）、代码块高亮；绝对地址图片显示，相对路径图片换成占位。
 *  链接已由 md() 加 target=_blank（macOS 交系统浏览器，浏览器开新标签页，E7） */
function Doc({ text }: { text: string }) {
  const html = useMemo(() => {
    const doc = new DOMParser().parseFromString(`<div>${md(text, undefined, true)}</div>`, 'text/html')
    const root = doc.body.firstElementChild as HTMLElement
    root.querySelectorAll('img').forEach((img) => {
      if (/^https?:/i.test(img.getAttribute('src') || '')) return
      const ph = doc.createElement('span'); ph.className = 'ap-img-ph t-caption'; ph.textContent = img.getAttribute('alt') || t('图片没显示出来')
      img.replaceWith(ph)
    })
    highlightBlocks(root)
    // 再净化一次（高亮插入了 span）；保留 md() 给链接加的 target / rel 和图片的 referrerpolicy
    return DOMPurify.sanitize(root.innerHTML, { ADD_ATTR: ['target', 'referrerpolicy', 'loading'] })
  }, [text])
  return <div className="md t-body ap-doc" dangerouslySetInnerHTML={{ __html: html }} />
}

const MAX_ROWS = 1000
function parseCsv(s: string, limit: number): { rows: string[][]; more: boolean } {
  const rows: string[][] = []
  let row: string[] = [], cell = '', q = false
  for (let i = 0; i < s.length; i++) {
    const ch = s[i]
    if (q) { if (ch === '"') { if (s[i + 1] === '"') { cell += '"'; i++ } else q = false } else cell += ch; continue }
    if (ch === '"' && cell === '') q = true
    else if (ch === ',') { row.push(cell); cell = '' }
    else if (ch === '\n' || ch === '\r') {
      if (ch === '\r' && s[i + 1] === '\n') i++
      row.push(cell); cell = ''; rows.push(row); row = []
      if (rows.length > limit) return { rows: rows.slice(0, limit + 1), more: true }
    } else cell += ch
  }
  if (cell || row.length) { row.push(cell); rows.push(row) }
  return { rows, more: false }
}
function CsvTable({ text }: { text: string }) {
  const { rows, more } = useMemo(() => parseCsv(text.replace(/^﻿/, ''), MAX_ROWS), [text])
  const [head, ...body] = rows
  const shown = body.slice(0, MAX_ROWS)
  return <>
    <div className="ap-table-wrap ap-csv"><table className="t-body">
      {head && <thead><tr>{head.map((h, i) => <th key={i}>{h}</th>)}</tr></thead>}
      <tbody>{shown.map((r, i) => <tr key={i}>{r.map((v, j) => <td key={j}>{v}</td>)}</tr>)}</tbody>
    </table></div>
    {(more || body.length > MAX_ROWS) && <p className="t-caption ap-pv-note">{t('只显示前 1000 行')}</p>}
  </>
}

function JsonView({ text }: { text: string }) {
  const [src, html] = useMemo(() => {
    let s = text
    try { s = JSON.stringify(JSON.parse(text), null, 2) } catch { /* 原样 */ }
    return [s, highlight(s, 'json')]
  }, [text])
  return <CodeLines text={src} html={html} />
}

/** 代码 / JSON / log（MFR-06，自定）：左侧行号槽同字号、tertiary 色、右对齐、不可选中、不随横向滚动；复制全文不带行号（复制走 content） */
function CodeLines({ text, html }: { text: string; html: string }) {
  const n = useMemo(() => { let k = 1; for (let i = 0; i < text.length; i++) if (text.charCodeAt(i) === 10) k++; return text.endsWith('\n') ? k - 1 : k }, [text])
  const nums = useMemo(() => Array.from({ length: n }, (_, i) => i + 1).join('\n'), [n])
  return (
    <div className="ap-code ap-code-lines">
      <pre className="ap-gutter" aria-hidden="true">{nums}</pre>
      <pre className="ap-code-body"><code dangerouslySetInnerHTML={{ __html: html }} /></pre>
    </div>
  )
}

/** 页内桥：注入到 srcdoc 的 <head> 后，所有 HTML 产物都带。
 *  ① 存储：沙箱是不透明源，原生 localStorage / sessionStorage 会抛异常，换成只在内存里的实现（关页即清，不存盘，规格 C1）；
 *  ② 外链：页内点 http(s) 链接一律 window.open 新窗口（macOS 走 createWebViewWith 交系统浏览器，浏览器开新标签页），不在画布里加载外站（E7）；
 *  ③ 背景：页面自己写了背景就用页面的；html 和 body 都没写时补上页面自己配色方案的画布色（Canvas：普通页白底，声明 color-scheme: dark 的页深色底），
 *  不再写死白色（AP-49）；首帧前外面显示灰块占位。④ Esc：报给外面；⑤ 演示（N>1）：按钮发 postMessage → 页内派发方向键；页码按页面实际显示的那一页报（带 active/current/present 类、
 *  或可见面积最大的 .slide），页内点击、页内按键、滚动翻页都跟；认不出当前页时才按派发次数计（不认方向键的页面这时仍可能对不上）。 */
const BRIDGE = `<script>(function(){var P=parent,N=__N__,syn=false,cur=1;
function ok(n){try{var s=window[n];s.setItem("__t","1");s.removeItem("__t");return true}catch(e){return false}}
function mk(){var m=Object.create(null),o={getItem:function(k){k=String(k);return k in m?m[k]:null},setItem:function(k,v){m[String(k)]=String(v)},removeItem:function(k){delete m[String(k)]},clear:function(){for(var k in m)delete m[k]},key:function(i){var ks=Object.keys(m);return i<ks.length?ks[i]:null}};Object.defineProperty(o,"length",{get:function(){return Object.keys(m).length}});return o}
["localStorage","sessionStorage"].forEach(function(n){if(!ok(n))try{Object.defineProperty(window,n,{value:mk(),configurable:true})}catch(e){}});
addEventListener("click",function(e){if(e.defaultPrevented||e.button)return;var a=e.target&&e.target.closest&&e.target.closest("a[href]");if(!a)return;var t=(a.getAttribute("target")||"").toLowerCase();if(t&&t!=="_self"&&t!=="_top"&&t!=="_parent"&&t!=="_blank")return;if(!/^https?:/i.test(a.href))return;e.preventDefault();window.open(a.href,"_blank","noopener")});
function key(k){syn=true;try{var o={key:k,code:k,keyCode:k==="ArrowRight"?39:37,which:k==="ArrowRight"?39:37,bubbles:true,cancelable:true};(document.activeElement||document.body||document).dispatchEvent(new KeyboardEvent("keydown",o));document.dispatchEvent(new KeyboardEvent("keyup",o))}finally{syn=false}}
function list(){var s=document.querySelectorAll(".slide");return s.length>1?s:document.querySelectorAll(".reveal .slides>section")}
function area(el){var r=el.getBoundingClientRect();if(!r.width||!r.height)return 0;var cs=getComputedStyle(el);if(cs.visibility==="hidden"||+cs.opacity<.05)return 0;return Math.max(0,Math.min(r.right,innerWidth)-Math.max(r.left,0))*Math.max(0,Math.min(r.bottom,innerHeight)-Math.max(r.top,0))}
function detect(){var s=list(),i,b=0,ba=0,sa=0;if(s.length<2)return 0;for(i=0;i<s.length;i++)if(/(^|\\s)(active|current|present|is-active)(\\s|$)/.test(s[i].className)||s[i].getAttribute("aria-current"))return i+1;
for(i=0;i<s.length;i++){var x=area(s[i]);if(x>ba){sa=ba;ba=x;b=i+1}else if(x>sa)sa=x}return ba>0&&ba>sa*1.2?b:0}
function rep(p){if(p&&p!==cur){cur=p;P.postMessage({pam:"page",n:p},"*")}}
var tm=0;function later(){clearTimeout(tm);tm=setTimeout(function(){rep(detect())},120)}
function moved(d){setTimeout(function(){rep(detect()||Math.min(N,Math.max(1,cur+d)));setTimeout(function(){rep(detect())},450)},60)}
function clear(el){if(!el)return true;var c=getComputedStyle(el).backgroundColor;return c==="transparent"||/^rgba\\(.*,\\s*0\\)/.test(c)}
addEventListener("DOMContentLoaded",function(){var d=document.documentElement;if(clear(d)&&clear(document.body))d.style.backgroundColor="Canvas";P.postMessage({pam:"preview-ready"},"*")});
addEventListener("keydown",function(e){if(e.key==="Escape"||syn||N<2)return;var d={ArrowRight:1,ArrowDown:1,PageDown:1," ":1,ArrowLeft:-1,ArrowUp:-1,PageUp:-1}[e.key];if(d)moved(d)},true);
// Esc 只监听冒泡阶段并尊重页内 preventDefault：保存面板/其它页内层先消费的 Esc 不再同时触发外层返回。
addEventListener("keydown",function(e){if(e.key!=="Escape"||e.defaultPrevented)return;P.postMessage({pam:"esc"},"*")});
if(N<2)return;
addEventListener("message",function(e){if(e.source!==P||!e.data||e.data.pam!=="slide")return;key(e.data.dir>0?"ArrowRight":"ArrowLeft");moved(e.data.dir)});
var x0=null,y0=0;addEventListener("touchstart",function(e){x0=e.touches[0].clientX;y0=e.touches[0].clientY},{passive:true});
addEventListener("touchend",function(e){if(x0==null)return;var dx=e.changedTouches[0].clientX-x0,dy=e.changedTouches[0].clientY-y0;x0=null;if(Math.abs(dx)>50&&Math.abs(dx)>Math.abs(dy)*1.5){var d=dx<0?1:-1;key(d>0?"ArrowRight":"ArrowLeft");moved(d)}},{passive:true});
addEventListener("click",later,true);addEventListener("scroll",later,true);addEventListener("hashchange",later);addEventListener("transitionend",later,true);
addEventListener("DOMContentLoaded",function(){rep(detect());try{new MutationObserver(later).observe(document.body,{subtree:true,attributes:true,attributeFilter:["class","style","hidden","aria-current"]})}catch(e){}});})();</script>`
/** 注入可被页内层消费的预览桥（Esc 冒泡到 window 且尊重 preventDefault）；导出供行为测试直接执行生成的脚本。 */
export function withPreviewBridge(html: string, slides: number) {
  const b = BRIDGE.replace('__N__', String(slides))
  const m = /<head[^>]*>/i.exec(html) || /<html[^>]*>/i.exec(html) || /<!doctype[^>]*>/i.exec(html)
  return m ? html.slice(0, m.index + m[0].length) + b + html.slice(m.index + m[0].length) : b + html
}

const fileSrc = (f: FileInfo) => f.url || `/v1/artifacts/${f.artifact_id}/file`
/** 内嵌地址换票（B8 收尾：地址里没有令牌）：票一次性，重试计数变了就重取一张；取不到票退回 httpUrl（不白屏） */
const useInlineSrc = (c: CoreClient, f: FileInfo, n: number) =>
  useTicketSrc(c, withQuery(fileSrc(f), `inline=1${f.mtime ? `&v=${f.mtime}` : ''}${n ? `&r=${n}` : ''}`), n)
/** 取文件：404 → 已删除；401 / 网络错误 → 连接断开，3 秒后自动再取；其他 → 没加载出来 + 重试。按 mtime 重取（产物改写后，D10） */
/** read 抛 bad 表示文件取到了但内容坏（例如不是 PDF），和取不到分开（取不到给重试，坏了给下载） */
function useFile<T>(c: CoreClient, file: FileInfo, read: (r: Response) => Promise<T>, onGone: () => void) {
  const [val, setVal] = useState<T | null>(null)
  const [err, setErr] = useState<'' | 'error' | 'offline' | 'bad'>('')
  const [pct, setPct] = useState(-1)
  const [n, setN] = useState(0)
  const path = fileSrc(file)
  useEffect(() => {
    let alive = true
    setErr(''); setVal(null); setPct(-1)
    const init = read === readText ? previewRequest(path, isElectronShell()) : undefined
    fetchFile(c, path, init).then((r) => withProgress(r, (p) => alive && setPct(p))).then(read).then((v) => { if (alive) setVal(v) })
      .catch((e) => {
        if (!alive) return
        if (e.bad) setErr('bad'); else if (e.status === 404) onGone(); else setErr(e.status === 401 || !e.status ? 'offline' : 'error')
      })
    return () => { alive = false }
  }, [c, path, file.mtime, n, onGone, read])
  useEffect(() => { if (err !== 'offline') return; const id = setTimeout(() => setN((k) => k + 1), 3000); return () => clearTimeout(id) }, [err])
  return { val, err, pct, retry: () => setN((k) => k + 1) }
}
/** 二进制下载中：有百分比画进度条 + “正在下载 n%”，没有就灰块骨架（D1） */
function Loading({ pct }: { pct: number }) {
  if (pct < 0) return <div className="ap-skel block skel" aria-hidden="true" />
  return (
    <div className="ap-dl" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct}>
      <div className="ap-dl-bar"><i style={{ width: pct + '%' }} /></div>
      <span className="t-caption">{t('正在下载 {0}%', pct)}</span>
    </div>
  )
}
/** iframe（PDF、托管网页）点进去后会拿走键盘焦点，Esc 冒不到外面；鼠标移出画布就把焦点收回本页 */
const releaseFocus = (e: PointerEvent<HTMLElement>) => {
  const f = e.currentTarget.querySelector('iframe')
  if (f && document.activeElement === f) f.blur()
}

/** HTML：sandbox 只给脚本和弹窗（不同源，读不到本站令牌）；内容带 Authorization 头从 /file 取回放进 srcdoc（不经 WS、不受 1 MiB 截断，规格 C1）；
 *  取不到时用 artifacts.get 给的完整内容兜底。打开即聚焦，桌面 ←/→ 直接翻页，Esc 经桥报给外面 */
function HtmlFrame({ file, fallback, title, slides, onGone }: { file: FileInfo; fallback: string; title: string; slides: number; onGone: () => void }) {
  const c = useCore()
  const { val: html, err, pct, retry } = useFile(c, file, readText, onGone)
  const src = previewSource(html, err, fallback)
  usePreviewResult(src == null && err ? false : undefined)
  if (src == null && err === 'offline') return <Msg text={t('现在连不上 Familiar，连上后会自动刷新。')} />
  if (src == null && err) return <Msg text={t('没加载出来')} action={t('重试@@加载')} onAction={retry} />
  if (src == null) return <Loading pct={pct} />
  return <HtmlDocument src={src} title={title} slides={slides} />
}

// 每版文档挂载时初始化。WKWebView 可能在被动 effect 之前发出 load，不能再把就绪状态清掉。
function HtmlDocument({ src, title, slides }: { src: string; title: string; slides: number }) {
  const ref = useRef<HTMLIFrameElement>(null)
  const [ready, setReady] = useState(false)
  const [page, setPage] = useState(1)
  const doc = useMemo(() => withPreviewBridge(src, slides), [src, slides])
  usePreviewResult(ready ? !!src.trim() : undefined)
  useEffect(() => {
    if (!ready) return
    ref.current?.focus()
    ref.current?.contentWindow?.focus()
  }, [ready])
  useLayoutEffect(() => {
    // 页内桥报的是当前显示的第几页（不是增量），按钮禁用状态跟着它走
    const on = (e: MessageEvent) => {
      if (!e.source || e.source !== ref.current?.contentWindow) return
      if (e.data?.pam === 'preview-ready') return setReady(true)
      if (slides < 2 || e.data?.pam !== 'page') return
      const n = Number(e.data.n)
      if (n >= 1 && n <= slides) setPage(n)
    }
    window.addEventListener('message', on); return () => window.removeEventListener('message', on)
  }, [slides])
  const step = (dir: number) => { ref.current?.contentWindow?.postMessage({ pam: 'slide', dir }, '*'); ref.current?.focus() }
  return (
    <div className="ap-stage">
      {!ready && <div className="ap-skel block skel" aria-hidden="true" />}
      <iframe ref={ref} className={`ap-frame html ${ready ? '' : 'hidden'}`} title={t('{0}的预览', title)} sandbox="allow-scripts allow-popups allow-popups-to-escape-sandbox"
        srcDoc={doc} onLoad={() => setReady(true)} />
      {slides > 1 && ready && (
        <div className="ap-slides" role="group">
          <button className="icon-btn ap-round" onClick={() => step(-1)} disabled={page <= 1} aria-label={t('上一页@@演示')} title={t('上一页@@演示')}><Icon name="back" /></button>
          <span className="t-caption ap-slide-pos" aria-live="polite">{t('{0} / {1}@@演示页码', page, slides)}</span>
          <button className="icon-btn ap-round" onClick={() => step(1)} disabled={page >= slides} aria-label={t('下一页@@演示')} title={t('下一页@@演示')}><span className="flip"><Icon name="back" /></span></button>
        </div>
      )}
    </div>
  )
}

/** 网页产物（create_web_static）：托管地址是能力地址，不带访问令牌；服务端同样加 CSP sandbox */
function useSiteSrc(c: CoreClient, url: string): string {
  const [src, setSrc] = useState('')
  useEffect(() => {
    let alive = true
    let objectUrl: string | null = null
    if (!url) { setSrc(''); return }
    if (!c.usesRelayHttp()) { setSrc(stripToken(c.httpUrl(url, { mode: 'none' }))); return }
    // 中继不转普通 HTTP：经壳 / 隧道取回 Blob 再给 iframe，避免直接打中继地址 404
    void c.httpFetchAuth(url).then((r) => (r.ok ? r.blob() : Promise.reject(new Error('http ' + r.status))))
      .then((b) => { if (!alive) return; objectUrl = URL.createObjectURL(b); setSrc(objectUrl) })
      .catch(() => { if (alive) setSrc('') })
    return () => { alive = false; if (objectUrl) { URL.revokeObjectURL(objectUrl); objectUrl = null } }
  }, [c, url])
  return src
}
function SiteFrame({ file, title }: { file: FileInfo; title: string }) {
  const c = useCore()
  const src = useSiteSrc(c, file.site_url || '')
  return <div className="ap-stage" onPointerLeave={releaseFocus}><iframe className="ap-frame" title={t('{0}的预览', title)} sandbox="allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox allow-modals allow-downloads" src={src} /></div>
}

/** docx / pptx / xlsx（artifact-builders）：Core 转成的静态 HTML（/preview，带令牌取回放进 srcdoc），iframe 不给脚本；转不出来退回文件块 + 下载 */
function OfficeFrame({ file, title, onGone }: { file: FileInfo; title: string; onGone: () => void }) {
  const c = useCore()
  const { val: html, err } = useFile(c, { ...file, url: file.preview_url }, readText, onGone)
  const report = usePreviewResult(err ? false : undefined)
  if (err === 'offline') return <Msg text={t('现在连不上 Familiar，连上后会自动刷新。')} />
  if (err) return <FileBlock file={file} note={t('这个文件没法在这里预览，可以下载后打开。')} />
  if (html == null) return <div className="ap-skel block skel" aria-hidden="true" />
  return <div className="ap-stage" onPointerLeave={releaseFocus}><iframe className="ap-frame html" title={t('{0}的预览', title)} sandbox="" srcDoc={html} onLoad={() => report(!!html.trim())} /></div>
}

/** 图片：适应画布居中；点一下在 适应 / 100% 间切换，100% 时可滚动。SVG 也只用 <img>（不执行脚本），绝不顶层打开 */
function ImageView({ file, title }: { file: FileInfo; title: string }) {
  const c = useCore()
  const [fit, setFit] = useState(true)
  const [err, setErr] = useState(false)
  const [n, setN] = useState(0)
  const src = useInlineSrc(c, file, n)
  const report = usePreviewResult(err ? false : undefined)
  if (err) return <Msg text={t('没加载出来')} action={t('重试@@加载')} onAction={() => { setErr(false); setN(n + 1) }} />
  return (
    <div className={`ap-stage ap-image ${fit ? 'fit' : 'actual'}`}>
      <img src={src || undefined} alt={title} onLoad={() => report(true)} onError={() => setErr(true)} onClick={() => setFit(!fit)}
        title={fit ? t('查看原始大小') : t('适应窗口')} style={{ cursor: fit ? 'zoom-in' : 'zoom-out' }}
        role="button" tabIndex={0} aria-label={fit ? t('查看原始大小') : t('适应窗口')} onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setFit(!fit) } }} />
    </div>
  )
}

/** 取到的不是 PDF（开头 1 KB 里没有 %PDF-）才算“打不开”；加密的 PDF 交给内置查看器问密码 */
async function readPdf(r: Response): Promise<Blob> {
  const b = await r.blob()
  if (!new TextDecoder('latin1').decode(await b.slice(0, 1024).arrayBuffer()).includes('%PDF-')) throw Object.assign(new Error('bad'), { bad: true })
  return b
}
/** PDF：带 Authorization 头取成 blob，iframe 载 blob 地址（令牌不进 iframe 地址）；文件改写后按 mtime 重取 */
function PdfView({ file, title, onGone }: { file: FileInfo; title: string; onGone: () => void }) {
  const c = useCore()
  const { val: blob, err, pct, retry } = useFile(c, file, readPdf, onGone)
  // PDF 插件与托管站点的跨域 iframe 即使显示错误页也会触发 load，不能据此确认打开。
  usePreviewResult(err ? false : undefined)
  const url = useMemo(() => (blob ? URL.createObjectURL(new Blob([blob], { type: 'application/pdf' })) : null), [blob])
  useEffect(() => () => { if (url) URL.revokeObjectURL(url) }, [url])
  if (err === 'offline') return <Msg text={t('现在连不上 Familiar，连上后会自动刷新。')} />
  if (err === 'bad') return <Msg text={t('这个 PDF 打不开')} action={t('下载')} onAction={() => download(c, file)} />
  if (err) return <Msg text={t('没加载出来')} action={t('重试@@加载')} onAction={retry} />
  if (!url) return <Loading pct={pct} />
  return <div className="ap-stage" onPointerLeave={releaseFocus}><iframe className="ap-frame pdf" title={t('{0}的预览', title)} src={url} /></div>
}

/** 音视频：原生播放（C11）；加载失败 → 没加载出来 + 重试 */
function MediaView({ file, video }: { file: FileInfo; video: boolean }) {
  const c = useCore()
  const [err, setErr] = useState(false)
  const [n, setN] = useState(0)
  const src = useInlineSrc(c, file, n)
  const report = usePreviewResult(err ? false : undefined)
  if (err) return <Msg text={t('没加载出来')} action={t('重试@@加载')} onAction={() => { setErr(false); setN(n + 1) }} />
  const on = { src: src || undefined, controls: true, preload: 'metadata' as const, onLoadedData: () => report(true), onError: () => setErr(true) }
  return <div className={`ap-stage ap-media ${video ? 'video' : 'audio'}`}>{video ? <video {...on} /> : <audio {...on} />}</div>
}

/** office / 其他：文件块（类型色块 + 文件名 + 类型 · 大小 · 页数 + 简述）+ 主按钮“下载”。macOS 经 WKDownload 存到“下载”并在访达中选中 */
function FileBlock({ file, note }: { file: FileInfo; note?: string }) {
  const c = useCore()
  const name = fileName(file)
  const summary = file.summary && file.summary !== name && file.summary !== file.title ? file.summary : ''
  return (
    <div className="ap-file">
      <div className="ap-file-row">
        <FileBadge ext={(file.ext || name.split('.').pop() || '').toLowerCase()} size={48} />
        <div className="grow" style={{ minWidth: 0 }}>
          <div className="t-card-title">{name}</div>
          <div className="t-caption">{fileMeta(file)}</div>
        </div>
      </div>
      {summary && <p className="t-body ap-file-sum">{summary}</p>}
      {note && <p className="t-body ap-file-sum">{note}</p>}
      <button className="btn primary" onClick={() => download(c, file)}><Icon name="down" size={16} />{t('下载')}</button>
    </div>
  )
}
