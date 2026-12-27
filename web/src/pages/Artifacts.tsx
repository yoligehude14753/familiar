// 产物页（规格 ~/Documents/pam-muse-ref/specs/artifacts-list.md）：标题行（网格/列表切换）、搜索、类型筛选、列表行 / 网格卡、⋯ 菜单
// （置顶、复制链接、下载、删除确认）、空态 / 无结果 / 加载 / 失败 / 离线。排序与类型由 Core artifacts.list 给定，端上不再猜。
// #/artifacts?a=<id> 时整页换成产物预览页（pages/ArtifactView.tsx，归 artifacts-preview）。
import { useEffect, useMemo, useRef, useState } from 'react'
import { go, useConn, useCore, useQuery, useRoute } from '../lib/core'
import { router } from '../lib/router'
import { settingsOwned } from '../lib/tabOrder'
import { useSettingsDirectory } from '../lib/hover'
import { useModule } from '../lib/modules'
import { restoreArtifact, trashOrConfirm, UNDO_MS } from '../lib/artifactDelete'
import type { CoreError } from '../lib/client'
import type { Artifact } from '../lib/types'
import { Icon } from '../components/Icon'
import { Dialog, ErrorState, Menu, PageState, toast } from '../components/ui'
import { download, FileBadge, typeName } from '../components/FileCard'
import { layerManager } from '../lib/layerManager'
import { useEscapeConsumer } from '../lib/useLayer'
import { locale, t } from '../lib/i18n'
import { hhmm } from '../lib/clock'
import { copyNow } from '../lib/clipboard'
import { forward, forwardNote, stopNote, stopSharing } from '../lib/artifactShare'
import {
  ANNUAL_REPORT_SHARE_OPEN_LATEST, ANNUAL_REPORT_SHARE_STALE, APP_LINK_RETRY_NOTE, appLinkErrorState, appLinkState,
  copyValidatedUrl, type AppLinkState,
} from '../lib/annualReportShare'
import { ArtifactRename } from '../components/ArtifactRename'
import { ArtifactView, openArtifact, openVersions } from './ArtifactView'
import { ArtifactVersions } from './ArtifactVersions'

type Kind = NonNullable<Artifact['type']>
/** 类型决定标签和 FileBadge 图形，所有文件共用一套配色。 */
const TYPES: Record<Kind, string> = {
  doc: t('文档@@type'), slides: t('幻灯片@@type'), sheet: t('表格@@type'), web: t('网页@@type'),
  code: t('代码@@type'), image: t('图片@@type'), pdf: 'PDF', audio: t('音频@@type'),
  video: t('视频@@type'), archive: t('压缩包@@type'), file: t('文件@@type'),
}
const ORDER: Kind[] = ['doc', 'slides', 'sheet', 'web', 'code', 'image', 'pdf', 'audio', 'video', 'archive', 'file']
const typeOf = (a: Artifact): Kind => (a.type && a.type in TYPES ? a.type : 'file')
/** 类型名（搜索页产物结果第二行“{类型} · {时间}”复用，app-search S08） */
export const typeLabel = (k?: string) => TYPES[(k && k in TYPES ? k : 'file') as Kind]
const seedOf = (a: Artifact) => ({ title: a.title, ext: a.ext, viewer: a.viewer })
/** 副标题里的类型：与聊天文件卡同一条规则（typeName：网页写“网页”，其余大写后缀，照 Muse 产物行 PDF / DOCX，AP-51）；没有后缀才用类型名。筛选 chip 仍按类别 */
const subType = (a: Artifact) => { const e = (a.ext ?? '').toLowerCase(); return e ? typeName(e, a.viewer === 'site') : TYPES[typeOf(a)] }
type View = 'grid' | 'list'

/** 今天 HH:mm / 昨天 HH:mm / 今年 M月D日 / 更早 YYYY年M月D日（英文按系统格式） */
function stamp(v: number | string | undefined) {
  const d = new Date(typeof v === 'string' && /^\d+$/.test(v) ? +v : (v as number))
  if (!v || isNaN(+d)) return ''
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime()
  const diff = Math.round((day(new Date()) - day(d)) / 864e5)
  const hm = hhmm(d)
  if (diff === 0) return hm
  if (diff === 1) return t('昨天 {0}', hm)
  if (d.getFullYear() === new Date().getFullYear()) return d.toLocaleDateString(locale, { month: 'short', day: 'numeric' })
  return d.toLocaleDateString(locale, { year: 'numeric', month: 'short', day: 'numeric' })
}

const terms = (s: string) => s.toLowerCase().split(/\s+/).filter(Boolean)
/** 空格分词、全部命中、忽略大小写；搜标题、类型标签（中英）、文件名、内容开头 */
function matches(a: Artifact, ts: string[]) {
  if (!ts.length) return true
  const k = typeOf(a)
  const hay = [a.title, TYPES[k], subType(a), k, a.name ?? '', a.preview ?? ''].join(' ').toLowerCase()
  return ts.every((w) => hay.includes(w))
}

/** 标题上高亮命中的词 */
function Hl({ text, ts }: { text: string; ts: string[] }) {
  if (!ts.length) return <>{text}</>
  const re = new RegExp(`(${ts.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')})`, 'gi')
  return <>{text.split(re).map((p, i) => (i % 2 ? <mark key={i}>{p}</mark> : p))}</>
}

/** 网格卡画布：pptx / docx 用 Core 的首页缩略图（thumb_url），图片用原图（url）；带 Authorization 头取成 blob（令牌不进 img 地址），
 *  滚到可见才取；取不到或其他类型显示类型色块 */
function Canvas({ a, children }: { a: Artifact; children?: React.ReactNode }) {
  const c = useCore()
  const k = typeOf(a)
  const path = a.thumb_url || (k === 'image' && a.url) || ''
  const box = useRef<HTMLSpanElement>(null)
  const [seen, setSeen] = useState(false)
  const [src, setSrc] = useState('')
  useEffect(() => {
    if (!path || seen || !box.current) return
    const io = new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting)) { setSeen(true); io.disconnect() } }, { rootMargin: '200px' })
    io.observe(box.current); return () => io.disconnect()
  }, [path, seen])
  useEffect(() => {
    if (!path || !seen) return
    let url = '', alive = true
    // B8：令牌只走 Authorization 头（c.httpFetchAuth），地址里不带
    c.httpFetchAuth(`${path}${a.mtime ? `?v=${a.mtime}` : ''}`).then((r) => (r.ok ? r.blob() : Promise.reject()))
      .then((b) => { if (alive) { url = URL.createObjectURL(b); setSrc(url) } }).catch(() => {})
    return () => { alive = false; if (url) URL.revokeObjectURL(url); setSrc('') }
  }, [c, path, seen, a.mtime])
  return (
    <span ref={box} className={`art-canvas${src ? ' has-img' : ''}`}>
      {src ? <img src={src} alt="" className={k === 'image' ? 'cover' : 'top'} /> : <FileBadge ext={a.ext ?? ''} type={k} size={48} />}{children}
    </span>
  )
}

export function Artifacts() {
  const { q } = useRoute()
  // 同一个产物页内进出预览时保留检索上下文，离开模块自动释放。
  const [s, setS] = useState('')
  const [kind, setKind] = useState<Kind | 'all'>('all')
  const open = q.get('a')
  const upload = q.get('f')  // 用户在聊天里发的文件（media-file-render MFR-03）
  const member = q.get('m')  // 压缩包里的单个文件（media-file-packages MF-04）
  const ver = q.get('v')  // 历史版本：all = 列表，数字 = 第几版（pages/ArtifactVersions.tsx）
  if (open && ver) return <ArtifactVersions key={'v:' + open} id={open} sel={ver} />
  if (open) return <ArtifactView key={open + ':' + (member ?? '')} id={open} member={member} />
  if (upload) return <ArtifactView key={'f:' + upload + ':' + (member ?? '')} id={upload} upload member={member} />
  return <ArtifactList s={s} setS={setS} kind={kind} setKind={setKind} />
}

function ArtifactList({ s, setS, kind, setKind }: { s: string; setS: (value: string) => void; kind: Kind | 'all'; setKind: (value: Kind | 'all') => void }) {
  const c = useCore()
  const showBack = !useSettingsDirectory() && settingsOwned('artifacts')
  const trashOn = useModule('trash')
  const conn = useConn()
  const online = conn.state === 'connected' || conn.state === 'local'
  const list = useQuery<{ artifacts: Artifact[] }>('artifacts.list', {}, ['artifacts.updated', 'network.updated'])
  const [view, setViewRaw] = useState<View>(() => (localStorage.getItem('pam.art.view') as View) || 'list')
  const setView = (v: View) => { setViewRaw(v); localStorage.setItem('pam.art.view', v) }
  const [menuFor, setMenuFor] = useState<string | null>(null)
  const [menuAt, setMenuAt] = useState<{ x: number; y: number } | null>(null)  // 右键时菜单从鼠标位置弹出；点 ⋯ 时为 null
  const [confirm, setConfirm] = useState<Artifact | null>(null)
  const [renaming, setRenaming] = useState<Artifact | null>(null)
  const [busy, setBusy] = useState(false)
  const [fading, setFading] = useState<string | null>(null)
  const search = useRef<HTMLInputElement>(null)
  useEscapeConsumer(!!s, () => {
    if (!search.current || document.activeElement !== search.current || layerManager.hasOpenLayers()) return false
    setS('')
    return true
  })
  // 每次打开菜单都向 Core 重取应用内链接；只有校验为绝对 http(s) 的 url 才允许出现复制动作。
  const [links, setLinks] = useState<Record<string, AppLinkState | { kind: 'loading' }>>({})
  useEffect(() => {
    if (!menuFor) return
    let alive = true
    setLinks((prev) => ({ ...prev, [menuFor]: { kind: 'loading' } }))
    const target = (list.data?.artifacts || []).find((x) => x.artifact_id === menuFor)
    c.request<unknown>('artifacts.share', { artifact_id: menuFor, ...(target?.sha256 ? { expected_sha256: target.sha256 } : {}) }).then(
      (r) => {
        if (!alive) return
        const next = appLinkState(r)
        setLinks((prev) => ({ ...prev, [menuFor]: next }))
      },
      (e) => {
        if (!alive) return
        const next = appLinkErrorState(e)
        const view: AppLinkState = next.kind === 'retry'
          ? { ...next, note: (e as CoreError)?.code === 'not_found' ? t('这个产物已删除') : APP_LINK_RETRY_NOTE }
          : next
        setLinks((prev) => ({ ...prev, [menuFor]: view }))
      },
    )
    return () => { alive = false }
  }, [menuFor, c, list.data])
  useEffect(() => {
    // “/” 聚焦搜索（不在输入框里时）
    const k = (e: KeyboardEvent) => {
      if (e.key !== '/' || !search.current || e.defaultPrevented || e.isComposing || e.ctrlKey || e.altKey || e.metaKey || layerManager.hasOpenLayers()) return
      if (e.target instanceof Element && e.target.closest('input,textarea,select,[contenteditable]')) return
      e.preventDefault()
      search.current.focus()
    }
    window.addEventListener('keydown', k); return () => window.removeEventListener('keydown', k)
  }, [])
  // 删除淡出：Core 在 RPC 返回前就发 artifacts.updated，列表可能先被重拉掉；淡出期间按删除前的快照渲染，180ms 后再用最新数据
  const [frozen, setFrozen] = useState<Artifact[] | null>(null)
  const all = frozen ?? list.data?.artifacts ?? []
  const kinds = useMemo(() => ORDER.filter((k) => all.some((a) => typeOf(a) === k)), [all])
  useEffect(() => { if (kind !== 'all' && list.data && !kinds.includes(kind)) setKind('all') }, [kind, kinds, list.data, setKind])
  const ts = useMemo(() => terms(s), [s])
  const items = useMemo(() => all.filter((a) => (kind === 'all' || typeOf(a) === kind) && matches(a, ts)), [all, kind, ts])
  const filtering = ts.length > 0 || kind !== 'all'

  const fail = (e: unknown, msg: string) => {
    if ((e as CoreError).code === 'not_found') { toast(t('这个产物已删除'), { tone: 'bad' }); list.refetch() } else toast(msg, { tone: 'bad' })
  }
  const pin = async (a: Artifact) => {
    const to = !a.pinned
    try { await c.request('artifacts.pin', { artifact_id: a.artifact_id, pinned: to }); toast(to ? t('已置顶') : t('已取消置顶'), { tone: 'ok' }) }
    catch (e) { fail(e, t('没能置顶，稍后再试')) }
  }
  const share = async (a: Artifact) => {
    // 点击当下重新向 Core 核对应用内地址（显式读取 link=false 不创建 token）：菜单打开后切到仅局域网/撤销不能复制旧地址。
    try {
      const r = await c.request<unknown>('artifacts.share', { artifact_id: a.artifact_id, ...(a.sha256 ? { expected_sha256: a.sha256 } : {}) })
      const state = appLinkState(r)
      if (state.kind !== 'ready') { toast(state.kind === 'stale' ? ANNUAL_REPORT_SHARE_STALE : t('没能复制链接'), { tone: 'bad' }); return }
      await copyValidatedUrl(state.url, 'app', {
        write: copyNow,
        onCopied: () => toast(t('已复制链接'), { tone: 'ok' }),
        onFailed: () => toast(t('没能复制链接'), { tone: 'bad' }),
      })
    } catch (e) {
      const state = appLinkErrorState(e)
      toast(state.kind === 'stale' ? ANNUAL_REPORT_SHARE_STALE : t('没能复制链接'), { tone: 'bad' })
    }
  }
  const fwd = async (a: Artifact) => {
    // 没有 SHA 的旧/超大/空文件也不能直接发缓存 share_url：重新向 Core 请求（版本化年报缺绑定会被 Core 拒绝）。
    const r = await forward(c, a.artifact_id, a.title, a.sha256 ? a.share_url : undefined,
      a.sha256 ? { expectedSha256: a.sha256 } : undefined)
    const n = forwardNote(r)
    if (n) toast(n.text, { tone: n.tone })
    if (r === 'gone') list.refetch()
  }
  const unshare = async (a: Artifact) => {
    const n = stopNote(await stopSharing(c, a.artifact_id))
    toast(n.text, { tone: n.tone })
  }
  /** 下载前先 HEAD 一次：已删除给“这个产物已删除”，其他失败给“下载没成功，稍后再试”（a 标签下载本身拿不到结果） */
  const save = async (a: Artifact) => {
    try {
      const r = await c.httpFetchAuth(`/v1/artifacts/${encodeURIComponent(a.artifact_id)}/file`, { method: 'HEAD', cache: 'no-store' })
      if (r.status === 404) { toast(t('这个产物已删除'), { tone: 'bad' }); list.refetch(); return }
      if (!r.ok) throw new Error(String(r.status))
    } catch { toast(t('下载没成功，稍后再试'), { tone: 'bad' }); return }
    download(c, a)
  }
  const fadeOut = (id: string) => {
    setFading(id)
    setTimeout(() => { list.setData((d) => (d ? { artifacts: d.artifacts.filter((x) => x.artifact_id !== id) } : d)); setFading(null); setFrozen(null) }, 180)
  }
  // 菜单里的「删除」：可恢复就直接进回收站并给「撤销」，不先确认；回收站关着才弹确认框（永久删除）
  const del = async (a: Artifact) => {
    if (busy) return
    const id = a.artifact_id
    setBusy(true)
    setFrozen(list.data?.artifacts ?? [])
    const step = await trashOrConfirm(c, id, trashOn)
    setBusy(false)
    if (step === 'trashed') {
      fadeOut(id)
      toast(t('已移到回收站'), { tone: 'ok', ms: UNDO_MS, action: { label: t('撤销'), run: () => { void restoreArtifact(c, id).then((ok) => { if (ok) { toast(t('已恢复'), { tone: 'ok' }); list.refetch() } else toast(t('没能恢复，稍后再试'), { tone: 'bad' }) }) } } })
      return
    }
    setFrozen(null)
    if (step === 'confirm') setConfirm(a)
    else if (step === 'gone') { toast(t('这个产物已删除'), { tone: 'bad' }); list.refetch() }
    else toast(t('没能删除，稍后再试'), { tone: 'bad' })
  }
  const remove = async () => {
    if (!confirm || busy) return
    const id = confirm.artifact_id
    setBusy(true)
    try {
      setFrozen(list.data?.artifacts ?? [])
      await c.request('artifacts.remove', { artifact_id: id })
      setConfirm(null); fadeOut(id); toast(t('已删除'), { tone: 'ok' })
    } catch (e) { setFrozen(null); setConfirm(null); fail(e, t('没能删除，稍后再试')) } finally { setBusy(false) }
  }
  const menu = (a: Artifact) => {
    const state = links[a.artifact_id]
    const copyItem = state?.kind === 'ready' ? { label: t('复制链接'), onSelect: () => void share(a) } : null
    const staleItem = state?.kind === 'stale' ? { label: ANNUAL_REPORT_SHARE_OPEN_LATEST, onSelect: () => openArtifact(a.artifact_id, seedOf(a)) } : null
    return (
      <Menu label={t('「{0}」的更多操作', a.title)} btnClass="icon-btn art-more" open={menuFor === a.artifact_id} at={menuFor === a.artifact_id ? menuAt : null} onOpenChange={(v) => { if (v) setLinks((prev) => ({ ...prev, [a.artifact_id]: { kind: 'loading' } })); setMenuFor(v ? a.artifact_id : null); if (!v) setMenuAt(null) }} items={[
        { label: a.pinned ? t('取消置顶') : t('置顶'), onSelect: () => pin(a) },
        { label: t('重命名'), onSelect: () => setRenaming(a) },
        copyItem,
        staleItem,
        { label: t('转发'), onSelect: () => void fwd(a) },
        a.shared && { label: t('已分享 · 停止分享'), onSelect: () => void unshare(a) },
        { label: t('下载'), onSelect: () => save(a) },
        { label: t('历史版本'), onSelect: () => openVersions(a.artifact_id, seedOf(a)) },
        { label: t('删除'), onSelect: () => void del(a), danger: true, sep: true },
      ]} />
    )
  }
  const ctx = (a: Artifact) => (e: React.MouseEvent) => {
    e.preventDefault()
    setLinks((prev) => ({ ...prev, [a.artifact_id]: { kind: 'loading' } }))
    setMenuAt({ x: e.clientX, y: e.clientY })
    setMenuFor(a.artifact_id)
  }
  const pinMark = (a: Artifact) => a.pinned && <span className="art-pin" role="img" aria-label={t('已置顶')}><Icon name="pin" size={14} /></span>
  const sub = (a: Artifact) => [subType(a), stamp(a.updated_at ?? a.created_at)].filter(Boolean).join(' · ')
  const clear = () => { setS(''); setKind('all'); search.current?.focus() }

  let body: React.ReactNode
  // 没有数据时：断线（重连中，或首次连接已失败过）→ 离线文案；首次连接中 / 加载中 → 骨架；在线且失败 → 没加载出来
  const offline = !online && (conn.state === 'reconnecting' || conn.state === 'idle' || (conn.fails ?? 0) > 0 || !!conn.error)
  if (!list.data) {
    // 整页没数据：断线 / 失败都用整页居中态（PageState）；空列表、搜索无结果是分区内空态，仍居左
    body = offline ? <PageState kind="offline" title={t('现在连不上 Familiar，连上后会自动刷新。')} />
      : !online || list.loading ? <ArtSkeleton view={view} />
      : <ErrorState page onRetry={list.refetch} />
  } else if (all.length === 0) {
    body = <div className="art-state t-body muted">{t('还没有产物')}</div>
  } else if (items.length === 0) {
    body = <State text={t('没有找到相关的产物')} action={kind !== 'all' && ts.length ? t('清除搜索和筛选') : kind !== 'all' ? t('清除筛选') : t('清除搜索')} onAction={clear} />
  } else if (view === 'grid') {
    body = (
      <div className="art-grid" key="grid" role="list">
        {items.map((a) => (
          <div key={a.artifact_id} role="listitem" className={`art-card${fading === a.artifact_id ? ' fading' : ''}`} onContextMenu={ctx(a)}>
            <button className="art-open" title={a.title} onClick={() => openArtifact(a.artifact_id, seedOf(a))}>
              <Canvas a={a}>{pinMark(a)}</Canvas>
              <span className="art-text"><span className="t-card-title art-title2"><Hl text={a.title} ts={ts} /></span><span className="t-caption ell">{sub(a)}</span></span>
            </button>
            {menu(a)}
          </div>
        ))}
      </div>
    )
  } else {
    body = (
      <div className="art-rows" key="list" role="list">
        {items.map((a) => (
          <div key={a.artifact_id} role="listitem" className={`art-row${fading === a.artifact_id ? ' fading' : ''}`} onContextMenu={ctx(a)}>
            <button className="art-open" title={a.title} onClick={() => openArtifact(a.artifact_id, seedOf(a))}>
              <FileBadge ext={a.ext ?? ''} type={typeOf(a)} size={36} />
              <span className="art-text">
                <span className="art-line"><span className="t-card-title ell"><Hl text={a.title} ts={ts} /></span>{pinMark(a)}</span>
                <span className="t-caption ell">{sub(a)}</span>
              </span>
            </button>
            {menu(a)}
          </div>
        ))}
      </div>
    )
  }

  const hasAny = all.length > 0
  return (
    <div className="page-inner art-page">
      <div className="art-head">
        {showBack && <button className="icon-btn" aria-label={t('返回')} onClick={() => router.back({ page: 'settings' })}><Icon name="back" /></button>}
        <h1 className="t-page-title">{t('产物')}</h1>
        {trashOn && <button className="icon-btn" onClick={() => go('trash')} aria-label={t('回收站')} title={t('回收站')}><Icon name="trash" /></button>}
        {hasAny && <button className="icon-btn art-toggle" onClick={() => setView(view === 'grid' ? 'list' : 'grid')} aria-label={view === 'grid' ? t('切换为列表') : t('切换为网格')} title={view === 'grid' ? t('切换为列表') : t('切换为网格')}>
          <Icon name={view === 'grid' ? 'rows' : 'grid'} />
        </button>}
      </div>
      {hasAny && <>
        <div className="search-box art-search">
          <span className="search-ic" aria-hidden="true"><Icon name="search" size={20} /></span>
          <input ref={search} className="input sq" type="search" placeholder={t('搜索产物')} value={s} onChange={(e) => setS(e.target.value)} aria-label={t('搜索产物')} />
          {s && <button type="button" className="icon-btn art-clear" aria-label={t('清空搜索')} onClick={() => { setS(''); search.current?.focus() }}><Icon name="close" size={16} /></button>}
        </div>
        {kinds.length > 1 && <div className="art-chips" role="radiogroup" aria-label={t('类型')}>
          {(['all', ...kinds] as const).map((k, i, options) => (
            <button key={k} role="radio" aria-checked={kind === k} tabIndex={kind === k ? 0 : -1} className={`art-chip${kind === k ? ' on' : ''}`} onClick={() => setKind(k)}
              onKeyDown={(e) => {
                const next = e.key === 'Home' ? 0 : e.key === 'End' ? options.length - 1
                  : e.key === 'ArrowRight' || e.key === 'ArrowDown' ? (i + 1) % options.length
                  : e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? (i + options.length - 1) % options.length : -1
                if (next < 0) return
                e.preventDefault()
                setKind(options[next])
                e.currentTarget.parentElement?.querySelectorAll('button')[next]?.focus()
              }}>{k === 'all' ? t('全部') : TYPES[k]}</button>
          ))}
        </div>}
        {filtering && <div className="t-caption art-count" aria-live="polite">{items.length === 1 ? t('{0} 个结果@@one', 1) : t('{0} 个结果', items.length)}</div>}
      </>}
      {body}
      {renaming && <ArtifactRename id={renaming.artifact_id} title={renaming.title} onClose={() => setRenaming(null)} onGone={list.refetch} />}
      {confirm && (
        <Dialog title={t('删除“{0}”？', confirm.title)} onClose={() => !busy && setConfirm(null)}>
          <p className="t-body" style={{ margin: '0 0 16px' }}>{t('删除后，产物页和聊天里的文件卡都打不开了，我生成的文件也会一起删掉。删除后不能撤销。')}</p>
          <div className="row" style={{ justifyContent: 'flex-end', gap: 8 }}>
            <button className="btn" onClick={() => setConfirm(null)} disabled={busy}>{t('取消')}</button>
            <button className="btn danger" onClick={() => void remove()} disabled={busy}>{t('删除')}</button>
          </div>
        </Dialog>
      )}
    </div>
  )
}

function State({ text, action, onAction }: { text: string; action?: string; onAction?: () => void }) {
  return (
    <div className="art-state">
      <div className="t-body">{text}</div>
      {action && <button className="btn ghost sm art-state-act" onClick={onAction}>{action}</button>}
    </div>
  )
}

function ArtSkeleton({ view }: { view: View }) {
  return view === 'grid' ? (
    <div className="art-grid" aria-hidden="true">
      {Array.from({ length: 6 }, (_, i) => <div key={i} className="art-card skel-card"><i className="skel art-canvas" /><span className="art-text"><i className="skel" style={{ width: '70%' }} /><i className="skel" style={{ width: '40%' }} /></span></div>)}
    </div>
  ) : (
    <div className="art-rows" aria-hidden="true">
      {Array.from({ length: 6 }, (_, i) => <div key={i} className="art-row skel-row"><span className="art-open"><i className="skel art-ic" /><span className="art-text"><i className="skel" style={{ width: `${70 - i * 5}%` }} /><i className="skel" style={{ width: '30%' }} /></span></span></div>)}
    </div>
  )
}
