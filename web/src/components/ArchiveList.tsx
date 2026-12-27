// 压缩包内容列表（media-file-packages MF-04，Muse 未取证，自定最简）：预览页 archive 模式。files.archive 取条目，
// 上方文件块（类型图标、文件名、“ZIP · 大小 · {n} 个文件”），下面按目录平铺、目录行可折叠（默认展开第一层），每行 = 类型图标 + 名字 + 大小，居左。
// 点能预览的成员 → 再进一层预览页（#/artifacts?a=<id>&m=<路径>），返回回到列表；点不能预览的 → macOS 原生打开、浏览器下载。
// 加密 / 路径不安全 / 过大（>200 MB）的行灰显，点了提示原因；列表截断时末尾一行“只列出了前 {n} 项”。不做解压到工作区、解压全部、嵌套 zip 展开。
import { useEffect, useMemo, useState } from 'react'
import { useCore } from '../lib/core'
import type { CoreError } from '../lib/client'
import { t } from '../lib/i18n'
import { Icon } from './Icon'
import { toast } from './ui'
import { download, FileBadge, fileKey, fileMeta, fileName, fmtSize, openKind, type FileInfo } from './FileCard'
import { memberUrl, openMember, type ArchiveSrc } from '../lib/artifactNav'
import { dragOut, failText, fetchFile, nativeFiles, useFetch } from '../lib/fileFetch'

type Entry = { path: string; size: number; csize: number; dir: boolean; encrypted: boolean; unsafe: boolean; too_large?: boolean; ext: string }
type Listing = { entries: Entry[]; total: number; truncated: boolean }
// 太大 / 压缩比异常的成员 /member 会回 413：Core 在条目里给 too_large（口径只在 core base/archive.py 一处），端上据此先灰显；旧 Core 没给就不灰显（点了照样提示）
const tooBig = (e: Entry) => e.too_large === true
type Row = { path: string; name: string; depth: number; dir: boolean; e?: Entry }

/** 条目拼成树再按“目录在前、名字排序”平铺；只出现在文件路径里的目录也补一行 */
function rowsOf(list: Entry[]): Row[] {
  const dirs = new Set<string>(), files = new Map<string, Entry>()
  for (const e of list) {
    const parts = e.path.split('/').filter(Boolean)
    for (let i = 1; i < parts.length; i++) dirs.add(parts.slice(0, i).join('/'))
    if (e.dir) dirs.add(parts.join('/')); else files.set(e.path, e)
  }
  const kids = new Map<string, Row[]>()
  const add = (r: Row) => { const p = r.path.includes('/') ? r.path.slice(0, r.path.lastIndexOf('/')) : ''; (kids.get(p) ?? kids.set(p, []).get(p)!).push(r) }
  dirs.forEach((d) => add({ path: d, name: d.split('/').pop()!, depth: d.split('/').length - 1, dir: true }))
  files.forEach((e, p) => { const parts = p.split('/').filter(Boolean); add({ path: parts.join('/'), name: parts[parts.length - 1] || p, depth: parts.length - 1, dir: false, e }) })
  const out: Row[] = []
  const walk = (p: string) => (kids.get(p) ?? []).sort((a, b) => Number(b.dir) - Number(a.dir) || a.name.localeCompare(b.name)).forEach((r) => { out.push(r); if (r.dir) walk(r.path) })
  walk('')
  return out
}

const blocked = (e: Entry) => (e.encrypted ? t('这个文件有密码，打不开') : e.unsafe ? t('这个文件的路径不安全，不能打开')
  : tooBig(e) ? t('这个文件太大，请下载整个压缩包后再看') : '')

export function ArchiveList({ src, file, onPreview }: { src: ArchiveSrc; file: FileInfo; onPreview?: (ok: boolean) => void }) {
  const c = useCore()
  const [st, setSt] = useState<{ kind: 'loading' } | { kind: 'bad' } | { kind: 'error' } | { kind: 'ok'; l: Listing }>({ kind: 'loading' })
  const [n, setN] = useState(0)
  const [closed, setClosed] = useState<Set<string> | null>(null)
  useEffect(() => {
    let alive = true
    setSt({ kind: 'loading' })
    c.request<Listing>('files.archive', src.artifact_id ? { artifact_id: src.artifact_id } : { file_id: src.file_id })
      .then((l) => alive && setSt({ kind: 'ok', l }))
      .catch((e: CoreError) => alive && setSt({ kind: e.code === 'bad_request' ? 'bad' : 'error' }))
    return () => { alive = false }
  }, [c, src.artifact_id, src.file_id, n])
  useEffect(() => { if (st.kind !== 'loading') onPreview?.(st.kind === 'ok') }, [st.kind, onPreview])
  const rows = useMemo(() => (st.kind === 'ok' ? rowsOf(st.l.entries) : []), [st])
  // 默认展开第一层：第二层及更深的目录先收起
  const shut = closed ?? new Set(rows.filter((r) => r.dir && r.depth >= 1).map((r) => r.path))
  const hidden = (r: Row) => [...shut].some((d) => r.path.startsWith(d + '/'))
  const toggle = (p: string) => { const s = new Set(shut); if (s.has(p)) s.delete(p); else s.add(p); setClosed(s) }
  // 截断时列出的只是前 2000 项，个数用卡上的 files（Core 数的全部文件），没有再退回 total
  const count = st.kind === 'ok' ? (st.l.truncated ? (file.files ?? st.l.total) : st.l.entries.filter((e) => !e.dir).length) : file.files
  return (
    <div className="fp-archive">
      <div className="ap-file-row">
        <FileBadge ext="zip" type="archive" size={48} />
        <div className="grow" style={{ minWidth: 0 }}>
          <div className="t-card-title ell">{fileName(file)}</div>
          <div className="t-caption ell">{fileMeta({ ...file, files: count })}</div>
        </div>
      </div>
      {st.kind === 'loading' && <div className="ap-skel" aria-hidden="true">{[60, 80, 70, 50].map((w, i) => <i key={i} className="skel" style={{ width: w + '%' }} />)}</div>}
      {st.kind === 'bad' && <div className="ap-msg" role="alert"><p className="t-body">{t('这个压缩包打不开，可能已损坏')}</p>
        <button className="btn sm" onClick={() => download(c, file)}>{t('下载')}</button></div>}
      {st.kind === 'error' && <div className="ap-msg" role="alert"><p className="t-body">{t('没加载出来')}</p><button className="btn sm" onClick={() => setN(n + 1)}>{t('重试@@加载')}</button></div>}
      {st.kind === 'ok' && (
        <ul className="fp-list" aria-label={fileName(file)}>
          {rows.filter((r) => !hidden(r)).map((r) => r.dir
            ? <li key={'d:' + r.path}>
                <button className="fp-row" aria-expanded={!shut.has(r.path)} title={r.path} style={{ paddingLeft: `min(25%, ${8 + r.depth * 20}px)` }} onClick={() => toggle(r.path)}>
                  <span className={`fp-chev${shut.has(r.path) ? '' : ' open'}`}><Icon name="chev" size={16} /></span>
                  <Icon name="folder" size={20} /><span className="t-body grow ell">{r.name}</span>
                </button>
              </li>
            : <MemberRow key={r.path} src={src} r={r} v={file.mtime ?? 1} />)}
          {st.l.truncated && <li className="t-caption fp-note">{t('只列出了前 {0} 项', st.l.entries.length)}</li>}
        </ul>
      )}
    </div>
  )
}

function MemberRow({ src, r, v }: { src: ArchiveSrc; r: Row; v: number }) {
  const c = useCore()
  const e = r.e!
  const d: FileInfo = { name: r.name, ext: e.ext, size: e.size, url: memberUrl(src, e.path), mtime: v }  // mtime 用压缩包的：包改写后缓存换新
  const k = fileKey(d)
  const fs = useFetch(k)
  const why = blocked(e)
  // 嵌套的压缩包当普通成员（不再展开）
  const canPreview = openKind(d) === 'preview' && !/^(zip|rar|7z|tar|gz|tgz|bz2|xz)$/.test(e.ext) && !d.preview_url
  const click = () => {
    if (why) { toast(why); return }
    if (canPreview) { openMember(src, e.path, e.size); return }
    if (nativeFiles()) void fetchFile(c.httpUrl.bind(c), k, d.url!, r.name, 'open', null, () => c.httpAuthHeaders())
    else download(c, d)
  }
  const right = fs?.state === 'running' ? (fs.percent ? t('正在下载 {0}%', fs.percent) : t('正在下载'))
    : fs?.state === 'failed' ? failText(fs.reason, e.ext.toUpperCase()) : fmtSize(e.size)
  return (
    <li>
      <button className={`fp-row${why ? ' off' : ''}`} style={{ paddingLeft: `min(30%, ${28 + r.depth * 20}px)` }} onClick={click} aria-disabled={!!why || undefined} title={why || r.path}
        {...(nativeFiles() && !why ? { draggable: true, onDragStart: dragOut(c.httpUrl.bind(c), k, d.url!, r.name, () => c.httpAuthHeaders()) } : {})}>
        <FileBadge ext={e.ext} size={20} /><span className="t-body grow ell">{r.name}</span>
        <span className={`t-caption fp-size${fs?.state === 'failed' ? ' bad' : ''}`}>{right}</span>
      </button>
    </li>
  )
}
