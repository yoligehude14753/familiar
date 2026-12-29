// 文件卡（presentation kind=file）与用户附件文件卡（media-file-packages）：照 Muse——类型图标 + 标题 + 类型副标题 + ⋯。
// 产物卡：第一行是文档标题（title；为空或只是文件名去后缀时用文件名），第二行只写类型（网页写“网页”，jpeg 写 JPG，其余大写后缀，AP-51）；
// 大小、页数、简述放进 ⋯ 菜单顶部一行灰字（MF-01，ios-01 / ios-06）。附件卡保留“类型 · 大小 · 页数”（Muse 未取证，自定）。
// 类型图标（MF-02）：按 type 分组使用不同线性图标，统一淡紫底与灰紫线条。
// 文件卡、附件、产物列表、预览页文件块共用；不在色块里写字母。pptx / docx / pdf 卡上方有首页缩略图（/thumb，带令牌取成 blob）。
// 点按（MF-03）：网页 / HTML / 图片 / PDF / 文本 / 代码 / 音视频 / 有 preview_url 的 office / 压缩包 → 统一预览页；其余 → macOS 壳里原生“打开”，浏览器里下载。
// 音频卡内有播放条（MF-07），视频卡上方灰块 + 播放钮；下载中 / 失败 / 已存到“下载”在第二行显示（MF-11，macOS 原生 file.open，lib/fileFetch.ts）。
// 超过 12 个文件的清单卡（viewer=bundle，MF-05）：“另外 {n} 个文件”，点开进产物页。
import { useContext, useEffect, useRef, useState } from 'react'
import { Menu, toast } from './ui'
import { Icon } from './Icon'
import { go, useCore } from '../lib/core'
import { openArtifact, openUpload, openVersions } from '../lib/artifactNav'
import { num, t } from '../lib/i18n'
import { browserDownload, dragOut, failText, fetchFile, nativeFiles, revealSaved, useFetch, type Then } from '../lib/fileFetch'
import { isMacShell } from '../lib/bridge'
import { stripToken, useTicketSrc, type CoreClient } from '../lib/client'
import { CardDeleteCtx } from './MessageActions'
import { InlineVideo } from './InlineVideo'
import { isInlineVideo } from '../lib/inlineVideo'
import './file-svg-preview.css'

export interface FileInfo {
  artifact_id?: string; file_id?: string; title?: string; name?: string; path?: string; kind?: string; ext?: string; mime?: string; size?: number
  url?: string; mtime?: number; viewer?: string; pages?: number; page_unit?: string; summary?: string; chars?: number; type?: string
  deleted?: boolean | number; missing?: boolean
  /** 网页产物（artifact.create_web_static）：Core 托管地址、文件数、下载名（整站 zip）；zip 时 files 是条目数 */
  site_url?: string; files?: number; download_name?: string; download_mime?: string
  /** docx / pptx / xlsx：应用内预览页（静态 HTML）与缩略图（pptx、docx、pdf） */
  preview_url?: string; thumb_url?: string
  /** 清单卡（viewer=bundle） */
  count?: number; names?: string[]
  /** 可见内容哈希（年报/产物版本绑定）：原生缓存键也带它，同 mtime 换内容不会复用旧字节 */
  sha256?: string
}

/** 类型分组（与 Core type_of 同名）：没有 type 时按后缀推 */
export type FileGroup = 'pdf' | 'doc' | 'slides' | 'sheet' | 'web' | 'image' | 'audio' | 'video' | 'code' | 'archive' | 'file'
const GROUP_EXT: [FileGroup, RegExp][] = [
  ['pdf', /^pdf$/], ['doc', /^(docx?|rtf|odt|pages|md|markdown|txt|epub)$/], ['slides', /^(pptx?|key|odp)$/], ['sheet', /^(xlsx?|csv|tsv|ods|numbers)$/],
  ['web', /^(html?|site)$/], ['image', /^(png|jpe?g|gif|webp|svg|bmp|avif|heic|heif|tiff?)$/], ['audio', /^(mp3|m4a|wav|ogg|oga|aac|flac|opus)$/],
  ['video', /^(mp4|mov|m4v|webm|mkv|avi)$/], ['archive', /^(zip|rar|7z|tar|gz|tgz|bz2|xz)$/],
  ['code', /^(json|js|mjs|cjs|jsx|tsx?|py|sh|bash|zsh|css|s?css|less|ya?ml|xml|sql|go|rs|java|kts?|swift|c|h|cpp|cc|hpp|cs|rb|php|lua|r|toml|ini|dart|scala|vue|svelte|log)$/],
]
const GROUPS = new Set<string>(GROUP_EXT.map(([g]) => g).concat('file'))
export function fileGroup(ext: string, type?: string): FileGroup {
  if (type && GROUPS.has(type) && type !== 'file') return type as FileGroup
  return GROUP_EXT.find(([, re]) => re.test(ext))?.[0] ?? 'file'
}
const GROUP_ICON: Record<FileGroup, string> = {
  pdf: 'pdf', doc: 'file', slides: 'slides', sheet: 'table', web: 'globe', image: 'image', audio: 'audio', video: 'video', code: 'code', archive: 'zipfile', file: 'file',
}
export const groupIcon = (g: FileGroup) => GROUP_ICON[g]

/** 副标题里的类型（AP-51，两端与产物列表同一条规则）：网页写“网页”，jpeg 写 JPG，其余一律大写后缀 */
export function typeName(ext: string, site = false) {
  if (site || ext === 'html' || ext === 'htm') return t('网页@@site')
  if (ext === 'jpeg') return 'JPG'
  return ext.toUpperCase()
}
/** 有首页缩略内容的类型（Core 给 thumb_url）：pptx 是整页 16:9，docx / pdf 从顶部裁 */
const THUMB = new Set(['pptx', 'docx', 'pdf'])
const LEGACY_EXT: Record<string, string> = { markdown: 'md', text: 'txt', code: 'txt' }

// 名字里没有点（README）就没有后缀，类型显示“文件”（MF-09，与 Android 一致）
const extOfName = (n: string) => { const b = n.split('/').pop() || ''; const i = b.lastIndexOf('.'); return i > 0 ? b.slice(i + 1) : '' }
export const fileExt = (d: FileInfo) => (d.ext || extOfName(d.name || d.path || '') || LEGACY_EXT[d.kind ?? ''] || d.kind || '').toLowerCase()
export const fileName = (d: FileInfo) => (d.viewer === 'site' && d.title) || d.name || (d.path || '').split('/').pop()?.replace(/^art_[0-9a-f]{12}-/, '') || d.title || t('文件@@file')
export const fileUrl = (d: FileInfo) => d.url || (d.artifact_id ? `/v1/artifacts/${encodeURIComponent(d.artifact_id)}/file` : d.file_id ? `/v1/files/${encodeURIComponent(d.file_id)}` : '')
/** 产物卡第一行（MF-01）：文档标题；标题为空或只是文件名去后缀（Core 默认标题）时用文件名 */
export function fileTitle(d: FileInfo) {
  const name = fileName(d)
  const tt = (d.title || '').trim()
  const stem = name.replace(/\.[^.]+$/, '')
  const norm = (s: string) => s.replace(/[-_\s]+/g, ' ').trim().toLowerCase()
  return !tt || norm(tt) === norm(stem) || tt === name ? name : tt
}
/** 在 url 上追加查询参数（url 可能已带 ?path= 等） */
export const withQuery = (u: string, q: string) => (q ? u + (u.includes('?') ? '&' : '?') + q : u)

export function fmtSize(n?: number) {
  if (!n) return ''
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${num(n / 1024, { maximumFractionDigits: n < 10240 ? 1 : 0 })} KB`
  if (n < 1024 ** 3) return `${num(n / 1048576, { maximumFractionDigits: 1 })} MB`
  return `${num(n / 1024 ** 3, { maximumFractionDigits: 1 })} GB`
}

function fmtPages(n?: number, unit?: string) {
  if (!n) return ''
  const one = n === 1 // 英文单复数，中文同一句
  if (unit === 'sheets') return one ? t('{0} 个工作表@@one', n) : t('{0} 个工作表', n)
  if (unit === 'rows') return one ? t('{0} 行@@one', n) : t('{0} 行', n)
  if (unit === 'slides') return one ? t('{0} 页@@slides-one', n) : t('{0} 页@@slides', n)
  return one ? t('{0} 页@@one', n) : t('{0} 页', n)
}

/** 原生下载的缓存键：来源 id + mtime（文件改写后换新） */
export const fileKey = (d: FileInfo) => `${d.artifact_id || d.file_id || fileUrl(d)}-${d.mtime ?? 0}${d.sha256 ? '-' + d.sha256.slice(0, 16) : ''}`.replace(/[^A-Za-z0-9._-]+/g, '_')

/** 浏览器里触发下载：先带 Authorization 头把字节取成 blob 再 a.download（B8：令牌不进地址，见 lib/fileFetch.browserDownload），
 *  取不到才退回地址；壳里由原生补 X-Pam-Local。macOS 壳里交原生存到“下载”（不跳 Finder，给“在 Finder 中显示”），MF-13。
 *  core 可以传 CoreClient（要令牌头的场合），也可以传现成的 httpUrl 函数（老的调用点只给地址）。 */
export function download(core: CoreClient | ((p: string) => string), d: FileInfo) {
  const u = fileUrl(d)
  if (!u) { toast(t('这个文件没有下载地址'), { tone: 'bad' }); return }
  const c = typeof core === 'function' ? null : core
  const httpUrl = typeof core === 'function' ? core : core.httpUrl.bind(core)
  if (nativeFiles() && !/^https?:/.test(u)) {
    void fetchFile(httpUrl, fileKey(d), u, d.download_name || fileName(d), 'save', null, c ? () => c.httpAuthHeaders() : undefined).then((r) => {
      if (r.ok && r.path) toast(t('已存到“下载”'), { tone: 'ok', action: { label: t('在 Finder 中显示'), run: () => revealSaved(r.path!) } })
      else if (!r.ok) toast(failText(r.reason ?? 'other'), { tone: 'bad' })
    })
    return
  }
  const name = d.download_name || fileName(d)
  if (c) browserDownload(c, u, name, () => c.httpAuthHeaders())
  else browserDownload(httpUrl, u, name)
  toast(t('开始下载 {0}', fileName(d)))
}

/** 大小为正方形外框边长，紧凑列表也保留可辨认的图形。 */
export function FileBadge({ ext, type, size = 40 }: { ext: string; type?: string; size?: number }) {
  const g = fileGroup(ext, type)
  const icon = size >= 32 ? 20 : size >= 24 ? 16 : 14
  return <span className="file-badge art-ic" style={{ width: size, height: size }} aria-hidden="true"><Icon name={GROUP_ICON[g]} size={icon} /></span>
}

/** 类型 · 大小 · 页数（附件卡、预览页文件块、⋯ 菜单顶部） */
export function fileMeta(d: FileInfo) {
  const ext = fileExt(d)
  const site = d.viewer === 'site' && !!d.site_url
  const n = d.files ?? 0
  return [typeName(ext, site) || t('文件@@file'), (site && n > 1) || (ext === 'zip' && n > 0) ? (n === 1 ? t('{0} 个文件@@one', n) : t('{0} 个文件', n)) : '',
    fmtSize(d.size) || (d.chars ? t('{0} 字', d.chars) : ''), fmtPages(d.pages, d.page_unit)].filter(Boolean).join(' · ')
}
/** 产物卡第二行：只写类型（MF-01） */
const cardType = (d: FileInfo) => typeName(fileExt(d), d.viewer === 'site' && !!d.site_url) || t('文件@@file')
/** 点卡进应用内预览页的类型 */
const PREVIEW = /^(html?|md|markdown|txt|csv|json|pdf|png|jpe?g|gif|webp|svg|bmp|avif|mp3|m4a|wav|ogg|oga|aac|flac|opus|mp4|mov|webm|m4v|js|mjs|cjs|jsx|tsx?|java|kts?|swift|go|rs|c|h|cpp|cc|hpp|cs|scala|dart|php|py|rb|r|sh|bash|zsh|ya?ml|toml|ini|conf|env|sql|s?css|less|xml|vue|log)$/
const ARCHIVE = /^(zip|rar|7z|tar|gz|tgz|bz2|xz)$/
/** 点卡怎么开（MF-03）：site = 托管网页；preview = 预览页（含 office 有 preview_url、压缩包）；none = 系统打开 / 下载 */
export function openKind(d: FileInfo): 'site' | 'preview' | 'none' {
  const ext = fileExt(d)
  if (d.viewer === 'site' && d.site_url) return 'site'
  if (d.viewer === 'html' || d.viewer === 'image' || PREVIEW.test(ext) || ARCHIVE.test(ext) || !!d.preview_url) return 'preview'
  return 'none'
}

/** 网页产物在外部浏览器打开：托管地址是能力地址，不带访问令牌（macOS 的 WKWebView 把 target=_blank 交给系统浏览器） */
export function openSite(httpUrl: (p: string) => string, d: FileInfo) {
  if (!d.site_url) return
  // B8：带令牌的地址不外开（片段里那份与查询串里那份都去掉）
  window.open(stripToken(httpUrl(d.site_url)), '_blank', 'noopener,noreferrer')
}

/** 缩略图：带 Authorization 头取成 blob（令牌不进 img 地址）；取不到就不显示 */
function Thumb({ d, alt, top }: { d: FileInfo; alt: string; top: boolean }) {
  const c = useCore()
  const [src, setSrc] = useState('')
  useEffect(() => {
    if (!d.thumb_url) return
    let url = '', alive = true
    // B8：令牌只走 Authorization 头（c.httpFetchAuth），缩略图地址里不带
    c.httpFetchAuth(withQuery(d.thumb_url, d.mtime ? `v=${d.mtime}` : '')).then((r) => (r.ok ? r.blob() : Promise.reject()))
      .then((b) => { if (alive) { url = URL.createObjectURL(b); setSrc(url) } }).catch(() => {})
    return () => { alive = false; if (url) URL.revokeObjectURL(url) }
  }, [c, d.thumb_url, d.mtime])
  return src ? <img className={`file-thumb${top ? ' top' : ''}`} src={src} alt={alt} /> : null
}

export function svgPreviewPath(d: FileInfo) {
  if (fileExt(d) !== 'svg' || !d.artifact_id || !d.url || d.deleted || d.missing || (d.size === 0 && d.mtime === 0)) return ''
  if (d.url.split('?', 1)[0] !== `/v1/artifacts/${encodeURIComponent(d.artifact_id)}/file`) return ''
  return withQuery(stripToken(d.url), `inline=1${d.mtime ? `&v=${d.mtime}` : ''}`)
}

function SvgPreview({ path, title, open, label }: { path: string; title: string; open: () => void; label: string }) {
  const src = useTicketSrc(useCore(), path)
  const [failed, setFailed] = useState(false)
  if (!src || failed) return null
  return (
    <button className="file-thumb-btn file-svg-preview" onClick={open} aria-label={label} tabIndex={-1}>
      <img src={src} alt={title} onError={() => setFailed(true)} />
    </button>
  )
}

// 同一时间只播一条（MF-07）：开始播另一条时前一条暂停
let playing: HTMLAudioElement | null = null
const fmtTime = (s: number) => (Number.isFinite(s) && s > 0 ? `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}` : '0:00')
/** 音频播放条：播放 / 暂停圆键 + 进度 + 时长；载 /file?inline=1，不先整份下载 */
function AudioBar({ d, name }: { d: FileInfo; name: string }) {
  const c = useCore()
  const ref = useRef<HTMLAudioElement>(null)
  const [on, setOn] = useState(false)
  const [pos, setPos] = useState(0)
  const [dur, setDur] = useState(0)
  const [err, setErr] = useState(false)
  const [n, setN] = useState(0)
  // B8 收尾：播放条地址换票（票一次性，重试计数变了就重取一张）；取不到票退回 httpUrl
  const src = useTicketSrc(c, withQuery(fileUrl(d), `inline=1${d.mtime ? `&v=${d.mtime}` : ''}${n ? `&r=${n}` : ''}`), n)
  useEffect(() => () => { if (playing === ref.current) playing = null }, [])
  const toggle = () => {
    const a = ref.current
    if (!a) return
    if (!a.paused) { a.pause(); return }
    if (playing && playing !== a) playing.pause()
    playing = a
    a.play().catch(() => setErr(true))
  }
  if (err) return <div className="file-status bad t-caption"><button className="link-btn" onClick={() => { setErr(false); setN(n + 1) }}>{t('没播放出来 · 重试')}</button></div>
  return (
    <div className="file-audio">
      <audio ref={ref} src={src || undefined} preload="none" onPlay={() => setOn(true)} onPause={() => setOn(false)} onEnded={() => { setOn(false); setPos(0) }}
        onTimeUpdate={(e) => setPos(e.currentTarget.currentTime)} onLoadedMetadata={(e) => setDur(e.currentTarget.duration)} onError={() => setErr(true)} />
      <button className="icon-btn file-play" onClick={toggle} aria-label={on ? t('暂停') : t('播放 {0}', name)} title={on ? t('暂停') : t('播放')}>
        <Icon name={on ? 'pause' : 'play'} size={16} />
      </button>
      <input className="file-seek" type="range" min={0} max={dur || 0} step={0.1} value={pos} disabled={!dur} aria-label={t('播放进度')}
        onChange={(e) => { const a = ref.current; if (a) { a.currentTime = +e.target.value; setPos(+e.target.value) } }} />
      <span className="t-caption file-time">{dur ? `${fmtTime(pos)} / ${fmtTime(dur)}` : fmtTime(pos)}</span>
    </div>
  )
}

/** 第二行的下载状态（MF-11）：下载中进度 / 失败原因 + 重试 / 已存到“下载” · 在 Finder 中显示；没有状态时显示 normal */
function StatusLine({ k, normal, type }: { k: string; normal: string; type: string }) {
  const st = useFetch(k)
  if (st?.state === 'running') return (
    <span className="file-status" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={st.percent || undefined}>
      <span className={`file-bar${st.percent ? '' : ' indet'}`}><i style={st.percent ? { width: st.percent + '%' } : undefined} /></span>
      <span className="xs muted">{st.percent ? t('正在下载 {0}%', st.percent) : t('正在下载')}</span>
    </span>
  )
  if (st?.state === 'failed') return (
    <span className="file-status bad xs">
      {failText(st.reason, type)}
      {st.reason === 'noapp' ? null : st.reason !== 'gone' && <> · <button className="link-btn" onClick={(e) => { e.stopPropagation(); st.retry() }}>{t('重试@@下载')}</button></>}
    </span>
  )
  if (st?.state === 'saved') return (
    <span className="file-status xs muted">{t('已存到“下载”')} · <button className="link-btn" onClick={(e) => { e.stopPropagation(); revealSaved(st.path) }}>{t('在 Finder 中显示')}</button></span>
  )
  return <span className="xs muted ell">{normal}</span>
}

/** 卡片 / 附件 / 成员行共用的动作：打开（预览页或原生）、⋯ 菜单 */
export function useFileActions(d: FileInfo, src: 'artifact' | 'file', anchor: () => DOMRect | null | undefined, presentationId?: string) {
  const c = useCore()
  const httpUrl = c.httpUrl.bind(c)
  const ext = fileExt(d)
  const name = fileName(d)
  const kind = openKind(d)
  const k = fileKey(d)
  const native = nativeFiles()
  // 壳的原生下载也把令牌头一起交给它（B8：地址里不带令牌）
  const nat = (then: Then) => fetchFile(httpUrl, k, fileUrl(d), d.download_name || name, then, then === 'share' ? anchor() : null, () => c.httpAuthHeaders())
  const preview = () => {
    if (src === 'file' && d.file_id) openUpload(d.file_id, { name, size: d.size, mime: d.mime, url: d.url, preview_url: d.preview_url })
    else if (d.artifact_id) openArtifact(d.artifact_id, { title: d.title || name, ext, viewer: d.viewer, page_unit: d.page_unit, pages: d.pages }, presentationId)
  }
  const open = () => {
    if (kind === 'site' && d.artifact_id) return preview()
    if (kind === 'preview' && (d.artifact_id || d.file_id)) return preview()
    if (native) return void nat('open')
    download(c, d)
  }
  const site = kind === 'site'
  const items = [
    kind !== 'none' && { label: t('预览'), onSelect: preview },
    site && src === 'artifact' && { label: t('在浏览器打开'), onSelect: () => openSite(httpUrl, d) },
    native && !site && { label: t('打开'), onSelect: () => void nat('open') },
    native && !site && { label: t('快速查看'), onSelect: () => void nat('quicklook') },
    native && !site ? { label: t('下载'), onSelect: () => void nat('save') } : { label: t('下载'), onSelect: () => download(c, d) },
    native && !site && isMacShell() && { label: t('在 Finder 中显示'), onSelect: () => void nat('reveal') },
    native && !site && { label: t('分享…'), onSelect: () => void nat('share') },
    src === 'artifact' && !!d.artifact_id && { label: t('历史版本'), onSelect: () => openVersions(d.artifact_id!, { title: d.title || name, ext, viewer: d.viewer }) },
  ]
  // 拖出到 Finder（MF-13）：只在 macOS 壳里，网页产物不拖
  const drag = native && !site && isMacShell() ? { draggable: true, onDragStart: dragOut(httpUrl, k, fileUrl(d), d.download_name || name, () => c.httpAuthHeaders()) } : {}
  return { open, items, kind, k, name, ext, drag }
}

/** ⋯ 菜单顶部一行灰字（不可点）：类型 · 大小 · 页数 + 简述（MF-01） */
const metaHeading = (d: FileInfo, name: string) => {
  const s = d.summary && d.summary !== name && d.summary !== d.title ? d.summary : ''
  return [fileMeta(d), s].filter(Boolean).join(' · ')
}

export function FileCard({ d, presentationId }: { d: FileInfo; presentationId?: string }) {
  const box = useRef<HTMLDivElement>(null)
  if (d.viewer === 'bundle') return <BundleCard d={d} />
  return <ArtifactFile d={d} box={box} presentationId={presentationId} />
}

function ArtifactFile({ d, box, presentationId }: { d: FileInfo; box: React.RefObject<HTMLDivElement | null>; presentationId?: string }) {
  const { open, items, kind, k, name, ext, drag } = useFileActions(d, 'artifact', () => box.current?.querySelector('.menu-wrap')?.getBoundingClientRect(), presentationId)
  const core = useCore()
  const title = fileTitle(d)
  const g = fileGroup(ext, d.type)
  const thumb = THUMB.has(ext) && !!d.thumb_url
  const svg = svgPreviewPath(d)
  const label = kind === 'none' ? t('打开 {0}', title) : t('预览 {0}', title)
  const [first, ...rest] = items.filter(Boolean) as { label: string; onSelect: () => void }[]
  const del = useContext(CardDeleteCtx) // 聊天里的产物卡：⋯ 最后一项「删除」只删这张卡，产物还在产物页
  return (
    <div ref={box} className={`pcard sq file-card${thumb ? ' has-thumb' : ''}`}>
      {thumb && <button className="file-thumb-btn" onClick={open} aria-label={label} tabIndex={-1}><Thumb d={d} alt={t('{0}的预览', title)} top={ext !== 'pptx'} /></button>}
      {svg && <SvgPreview key={svg} path={svg} title={title} open={open} label={label} />}
      {g === 'video' && (isInlineVideo({ ...d, ext }) && !!d.artifact_id
        ? <InlineVideo url={fileUrl(d)} mtime={d.mtime} title={title} onDownload={() => download(core, d)} />
        : <button className="file-thumb-btn file-video" onClick={open} aria-label={label} tabIndex={-1}><FileBadge ext={ext} type={d.type} size={40} /><span className="file-video-play"><Icon name="play" fill size={20} /></span></button>)}
      <div className="file-row">
        <div className="file-main">
          <button className="file-open" onClick={open} title={title !== name ? `${title}\n${name}` : name} aria-label={label} {...drag}>
            <FileBadge ext={kind === 'site' ? 'site' : ext} type={d.type} />
            <span className="file-name ell">{title}</span>
          </button>
          <StatusLine k={k} normal={cardType(d)} type={cardType(d)} />
        </div>
        {/* Muse 菜单里的具体项目未取证（MM:59/121 只写了有 ⋯），自定：预览 / 在浏览器打开 / 打开 / 快速查看 / 下载 / 在 Finder 中显示 / 分享…（后四项只在 macOS 壳里） */}
        <Menu label={t('更多')} items={[{ ...first, heading: metaHeading(d, name) }, ...rest, del && { label: t('删除'), onSelect: del, danger: true, sep: true }]} />
      </div>
      {g === 'audio' && <AudioBar d={d} name={title} />}
    </div>
  )
}

/** 用户气泡里的文件附件（MF-10）：紧凑卡（无缩略图），第二行“类型 · 大小 · 页数”，点开同产物规则，⋯ 没有删除、在浏览器打开 */
export function AttachmentFile({ a }: { a: FileInfo & { file_id: string; name: string } }) {
  const box = useRef<HTMLDivElement>(null)
  const d: FileInfo = { ...a, artifact_id: undefined }
  const { open, items, kind, k, ext, drag } = useFileActions(d, 'file', () => box.current?.querySelector('.menu-wrap')?.getBoundingClientRect())
  const label = kind === 'none' ? t('打开 {0}', a.name) : t('预览 {0}', a.name)
  const [first, ...rest] = items.filter(Boolean) as { label: string; onSelect: () => void }[]
  return (
    <div ref={box} className="pcard sq file-card user-file">
      <div className="file-row">
        <div className="file-main">
          <button className="file-open" onClick={open} aria-label={label} title={a.name} {...drag}>
            <FileBadge ext={ext} type={a.type} />
            <span className="file-name ell">{a.name}</span>
          </button>
          <StatusLine k={k} normal={fileMeta(d)} type={typeName(ext)} />
        </div>
        <Menu label={t('更多')} items={[first, ...rest]} />
      </div>
      {fileGroup(ext, a.type) === 'audio' && <AudioBar d={d} name={a.name} />}
    </div>
  )
}

/** 超过 12 个文件的清单卡（MF-05）：点开进产物页（还没有按会话筛选，先打开产物页） */
function BundleCard({ d }: { d: FileInfo }) {
  const n = d.count ?? 0
  const names = (d.names ?? []).join(t('、'))
  return (
    <div className="pcard sq file-card">
      <div className="file-row">
        <button className="file-main" onClick={() => go('artifacts')} aria-label={t('另外 {0} 个文件', n)}>
          <FileBadge ext="" type="file" />
          <span className="grow" style={{ minWidth: 0 }}>
            <span className="file-name ell">{t('另外 {0} 个文件', n)}</span>
            {names && <span className="xs muted ell">{names}</span>}
          </span>
          <Icon name="chev" size={16} />
        </button>
      </div>
    </div>
  )
}
