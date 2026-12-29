// 聊天消息里的富内容（chat-messages E07 E12 E16 E21）：助手 markdown 正文（代码块语言名 + 复制、高亮、正文图片点开）、
// 用户文字（纯文本，只把网址变成链接）、图片（单张 / 两列网格 +N / 骨架 / 失败重试 / 全屏查看，一组图左右切换、适应 / 原始大小，media-images）。
// 流式时按帧节流、正文图片节点复用、复制代码走 lib/clipboard（media-chat-content MC-01 MC-04）
// 用法：<ChatMarkdown text streaming />、<UserText text />、<ImageGrid images />；图片地址只接受 Core 的 /v1/artifacts、/v1/files
import { useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { useCore } from '../lib/core'
import { coreAsset, md, shortUrl } from '../lib/format'
import { useTicketSrc } from '../lib/client'
import { cutUrl } from '../lib/linkify'
import { highlightBlocks } from '../lib/highlight'
import { t } from '../lib/i18n'
import { copyNow } from '../lib/clipboard'
import { FilesCtx, chipFiles, markFiles, matchFile } from '../lib/fileMentions'
import { openArtifact } from '../lib/artifactNav'
import { Icon } from './Icon'
import { useLayer } from '../lib/useLayer'
import { toast } from './ui'

export interface Img { url: string; alt?: string; width?: number; height?: number; name?: string }

/** 把「不带令牌的 Core 地址」还原成 /v1/... 路径（换票用）；外站地址、data: 返回空串 */
const corePath = (src: string) => {
  if (!src) return ''
  try {
    const u = new URL(src, typeof location === 'undefined' ? 'http://x' : location.origin)
    const p = u.pathname + u.search
    return coreAsset(p) ? p : ''
  } catch { return '' }
}

/** 流式时把正文节流到每帧最多渲染一次（MC-04）；结束时立即用全文 */
function useFrameText(text: string, live: boolean) {
  const [v, setV] = useState(text)
  const latest = useRef(text); latest.current = text
  const raf = useRef(0)
  useEffect(() => {
    if (!live || raf.current) return
    raf.current = requestAnimationFrame(() => { raf.current = 0; setV(latest.current) })
  }, [text, live])
  useEffect(() => () => cancelAnimationFrame(raf.current), [])
  return live ? v : text
}

export function ChatMarkdown({ text, streaming }: { text: string; streaming?: boolean }) {
  const c = useCore()
  const ref = useRef<HTMLDivElement>(null)
  const [view, setView] = useState<{ list: Img[]; at: number } | null>(null)
  const [copied, setCopied] = useState(-1) // 刚复制的代码块序号；重建 DOM 后仍显示“已复制”
  const timer = useRef(0)
  useEffect(() => () => clearTimeout(timer.current), [])
  const shown = useFrameText(text, !!streaming)
  const files = useContext(FilesCtx)
  const paths = useMemo(() => files.map((f) => f.path), [files])
  // 正文提到的本会话文件变成可点芯片（.md-file），点开同文件卡的预览
  // B8 收尾：正文图片的地址不带令牌（片段也不带），票由下面的 layout effect 换成 ?ticket=…
  const html = useMemo(() => chipFiles(md(markFiles(shown, paths), (u) => (coreAsset(u) ? c.httpUrl(u, { mode: 'none' }) : u)), paths), [shown, c, paths])
  const openFile = (el: HTMLElement) => {
    const p = matchFile(el.textContent || '', paths)
    const f = p ? files.find((x) => x.path === p) : undefined
    if (f) openArtifact(f.artifact_id, { title: f.title || p!.slice(p!.lastIndexOf('/') + 1), ext: f.ext, viewer: f.viewer, page_unit: f.page_unit, pages: f.pages })
  }
  // 正文图片节点按 src 复用（MC-04）：流式中整块换 innerHTML 时把已加载 / 失败的格子放回去，骨架不反复闪
  const cells = useRef(new Map<string, HTMLElement>())
  const blobUrls = useRef(new Map<string, string>())
  useLayoutEffect(() => {
    const el = ref.current; if (!el) return
    highlightBlocks(el)
    el.querySelectorAll('pre').forEach((pre) => {
      if (pre.parentElement?.classList.contains('md-code')) return
      const lang = /language-([\w+-]+)/.exec(pre.querySelector('code')?.className || '')?.[1] || ''
      const box = document.createElement('div'); box.className = 'md-code'
      const head = document.createElement('div'); head.className = 'md-code-head'
      const l = document.createElement('span'); l.textContent = lang
      const b = document.createElement('button'); b.type = 'button'; b.className = 'md-copy'; b.setAttribute('aria-label', t('复制代码'))
      head.append(l, b); pre.replaceWith(box); box.append(head, pre)
    })
    // 正文里的 Core 图片（E16 → E21）：与 ImageGrid 同一套骨架、“图片加载失败 · 重试”，点开全屏
    const seen = new Set<string>()
    el.querySelectorAll('img').forEach((img) => {
      img.draggable = false // 地址里没有令牌，也不让拖到别的 App（media-images M5）
      if (img.parentElement?.classList.contains('img-cell')) return
      const key = img.getAttribute('src') || ''
      const old = key && !seen.has(key) ? cells.current.get(key) : undefined
      if (key) seen.add(key)
      if (old) { img.replaceWith(old); return }
      const cell = document.createElement('span'); cell.className = 'img-cell md-img loading'
      // 键盘可打开看图器（A11Y-06）：格子可聚焦、当按钮读，Enter / 空格在 onKeyDown 里处理
      cell.tabIndex = 0; cell.setAttribute('role', 'button'); cell.setAttribute('aria-label', img.alt ? t('查看图片：{0}', img.alt) : t('查看图片'))
      img.replaceWith(cell); cell.append(img)
      if (key) cells.current.set(key, cell)
      // B8 收尾：src 是「不带令牌的 Core 地址」，先摘掉（别拿必然 401 的地址发请求），换到票再挂上；外站图原样留着
      const path = corePath(key)
      if (path) { img.removeAttribute('src'); img.setAttribute('data-pam-path', path) }
      const load = (fresh: boolean) => {
        if (c.usesRelayHttp()) {
          // Relay 上普通 HTTP 一律 404：用带鉴权的 fetch 经壳 / 隧道取回 Blob，再挂 object URL
          void c.httpFetchAuth(path).then((r) => (r.ok ? r.blob() : Promise.reject(new Error('http ' + r.status))))
            .then((b) => {
              if (!img.isConnected) return
              const prev = blobUrls.current.get(key)
              if (prev) URL.revokeObjectURL(prev)
              const u = URL.createObjectURL(b)
              blobUrls.current.set(key, u)
              img.src = u
            })
            .catch(() => { if (img.isConnected) bad() })
        } else {
          void c.ticketSrc(path, { fresh }).then((x) => { if (img.isConnected) img.src = x }).catch(() => { if (img.isConnected) bad() })
        }
      }
      const bad = () => {
        const b = document.createElement('button'); b.type = 'button'; b.className = 'img-cell md-img bad'
        const s = document.createElement('span'); s.className = 't-caption'; s.textContent = t('图片加载失败 · 重试'); b.append(s)
        b.onclick = (e) => {
          e.stopPropagation(); b.replaceWith(cell); if (key) cells.current.set(key, cell)
          cell.className = 'img-cell md-img loading'
          const u = img.getAttribute('src') || ''
          img.removeAttribute('src')
          // 票是一次性的：重试重取一张新票（拿不到票的地址原样重试）
          if (path) load(true)
          else img.src = u
        }
        cell.replaceWith(b); if (key) cells.current.set(key, b)
      }
      const ok = () => { cell.className = 'img-cell md-img ok' }
      img.onload = ok; img.onerror = bad
      if (path) load(false)
      else if (img.complete) { if (img.naturalWidth) ok(); else if (img.getAttribute('src')) bad() }
    })
    for (const k of [...cells.current.keys()]) if (!seen.has(k)) {
      cells.current.delete(k)
      const u = blobUrls.current.get(k)
      if (u) { URL.revokeObjectURL(u); blobUrls.current.delete(k) }
    }
  }, [html])
  useEffect(() => () => { for (const u of blobUrls.current.values()) URL.revokeObjectURL(u); blobUrls.current.clear() }, [])
  useLayoutEffect(() => {
    ref.current?.querySelectorAll('.md-copy').forEach((b, i) => { b.textContent = i === copied ? t('已复制') : t('复制代码') })
  }, [html, copied])
  const onClick = (e: React.MouseEvent) => {
    const el = e.target as HTMLElement
    if (el.classList.contains('md-copy')) {
      const code = el.closest('.md-code')?.querySelector('code')?.textContent ?? ''
      const i = [...(ref.current?.querySelectorAll('.md-copy') ?? [])].indexOf(el)
      copyNow(code).then(() => { setCopied(i); clearTimeout(timer.current); timer.current = window.setTimeout(() => setCopied(-1), 1500) },
        () => toast(t('未能复制到剪贴板'), { tone: 'bad' }))
      return
    }
    if (el.classList.contains('md-file')) return openFile(el)
    if (el.tagName === 'IMG') openImg(el as HTMLImageElement)
  }
  // 同一段正文里的图是一组：点哪张从哪张开始，左右切换（media-images M1）
  const openImg = (img: HTMLImageElement) => {
    const all = Array.from(ref.current?.querySelectorAll<HTMLImageElement>('.md-img img') ?? [])
    // 交给看图器的是路径（不是已经用掉的带票地址）：它自己换一张新票
    setView({ list: all.map((i) => ({ url: i.getAttribute('data-pam-path') || i.src, alt: i.alt })), at: Math.max(0, all.indexOf(img)) })
  }
  const onKeyDown = (e: React.KeyboardEvent) => {
    const el = e.target as HTMLElement
    if ((e.key === 'Enter' || e.key === ' ') && el.classList.contains('md-file')) { e.preventDefault(); return openFile(el) }
    if ((e.key !== 'Enter' && e.key !== ' ') || el.tagName !== 'SPAN' || !el.classList.contains('md-img')) return
    const img = el.querySelector('img'); if (!img) return
    e.preventDefault(); openImg(img)
  }
  return (
    <>
      <div ref={ref} className={`md ${streaming ? 'streaming' : ''}`} onClick={onClick} onKeyDown={onKeyDown} dangerouslySetInnerHTML={{ __html: html }} />
      {view && <ImageViewer images={view.list} start={view.at} onClose={() => setView(null)} />}
    </>
  )
}

const URL_RE = /\b(https?:\/\/[^\s<>"'，。；！？、）】]+[^\s<>"'，。；！？、）】.,;:!?)\]])/g
/** 用户文字：不排版 markdown（E07），只把 http(s) 网址变成链接 */
function PlainUserText({ text, fullUrls = false }: { text: string; fullUrls?: boolean }) {
  const out: ReactNode[] = []
  let last = 0
  for (const m of text.matchAll(URL_RE)) {
    const cut = cutUrl(m[0])
    if (!cut) continue
    out.push(text.slice(last, m.index))
    out.push(<a key={m.index} href={cut[0]} target="_blank" rel="noopener noreferrer" title={cut[0]}>{fullUrls ? cut[0] : shortUrl(cut[0])}</a>)
    last = m.index! + cut[1]
  }
  out.push(text.slice(last))
  return <div className="user-text">{out}</div>
}

/** 同一 id 的完整引用才折叠，残缺标记仍按原文显示。 */
export function splitExternal(text: string): { text: string; label?: string }[] {
  const re = /<<<外部内容 id="([^"\n]+)">>>\n([^\n]*)\n([\s\S]*?)\n<<<外部内容结束 id="\1">>>/g
  const parts: { text: string; label?: string }[] = []
  let last = 0
  for (const m of text.matchAll(re)) {
    // Core 在完整引用前拼了两个换行。只移除这对分隔符，正文换行和缩进保持原样。
    const plain = text.slice(last, m.index).replace(/\n\n$/, '')
    if (plain.trim()) parts.push({ text: plain })
    parts.push({ label: m[2], text: m[3] })
    last = m.index! + m[0].length
  }
  if (last < text.length) parts.push({ text: text.slice(last) })
  return parts
}

export function UserText({ text }: { text: string }) {
  return <>{splitExternal(text).map((part, i) => part.label !== undefined
    ? <details key={i} className="external-reference">
        <summary>
          <Icon name="chev" size={14} />
          <span className="reference-short">{t('来源')}</span>
          <span className="reference-label">{part.label.trim() ? part.label : t('来源')}</span>
        </summary>
        <blockquote><PlainUserText text={part.text} fullUrls /></blockquote>
      </details>
    : <PlainUserText key={i} text={part.text} />)}</>
}

/** 聊天里当图片画的后缀（media-images M3，两端同一份）；svg / tiff 等照文件卡显示、点开进产物预览 */
export const CHAT_IMAGE_EXT = ['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'heic', 'heif', 'avif']
/** HEIC 只有 WebKit（Safari 17+、macOS App 的 WKWebView）能解；Chrome / Edge / Firefox 解不了，照文件卡显示（qa：Chrome 里一直“加载失败”） */
const HEIC_OK = typeof navigator !== 'undefined' && /AppleWebKit/.test(navigator.userAgent) && !/Chrome|Chromium|CriOS|Edg|Android|Firefox|FxiOS/.test(navigator.userAgent)
export const isChatImage = (name?: string) => {
  const ext = (/\.([a-z0-9]+)$/i.exec(name || '')?.[1] || '').toLowerCase()
  return CHAT_IMAGE_EXT.includes(ext) && (HEIC_OK || (ext !== 'heic' && ext !== 'heif'))
}

/** 单张的显示比例夹在 0.4–3（与 Android 一致）：长截图不缩成一条、全景图不压扁；超出部分裁掉，长图从顶部裁（M2） */
const clampRatio = (r: number) => Math.min(3, Math.max(0.4, r))

/** 一组图片：单张按比例（宽不超过气泡、高不超过 320）；2–4 张两列；超过 4 张第 4 格盖 +N；点任意一格打开整组 */
export function ImageGrid({ images, caption, className = '' }: { images: Img[]; caption?: string; className?: string }) {
  const [at, setAt] = useState<number | null>(null)
  const list = images.filter((i) => coreAsset(i.url))
  if (!list.length) return null
  const shown = list.slice(0, 4)
  const more = list.length - shown.length
  return (
    <div className={`img-msg ${className}`}>
      <div className={`img-grid ${shown.length > 1 ? 'multi' : 'single'}`}>
        {shown.map((im, i) => <ImageCell key={im.url + i} img={im} single={shown.length === 1} more={i === 3 && more > 0 ? more : 0} onOpen={() => setAt(i)} />)}
      </div>
      {caption && <div className="img-caption t-caption">{caption}</div>}
      {at != null && <ImageViewer images={list} start={at} onClose={() => setAt(null)} />}
    </div>
  )
}

function ImageCell({ img, single, more, onOpen }: { img: Img; single: boolean; more: number; onOpen: () => void }) {
  const c = useCore()
  const [st, setSt] = useState<'loading' | 'ok' | 'bad'>('loading')
  const [n, setN] = useState(0)
  const src = useTicketSrc(c, img.url.startsWith('/') ? img.url : '', n)
  // 宽高未知先按 4:3 占位，加载完按真实比例重排（M2）
  const [nat, setNat] = useState<number | null>(null)
  const raw = img.width && img.height ? img.width / img.height : nat ?? 4 / 3
  const ratio = clampRatio(raw)
  const style = single ? { aspectRatio: String(ratio), width: `min(100%, ${Math.round(320 * ratio)}px)` } : undefined
  const alt = img.alt || img.name || t('图片')
  if (st === 'bad') return (
    <button type="button" className="img-cell bad" style={style} onClick={() => { setSt('loading'); setN(n + 1) }}>
      <span className="t-caption">{t('图片加载失败 · 重试')}</span>
    </button>
  )
  return (
    <button type="button" className={`img-cell ${st} ${raw < 1 ? 'tall' : ''}`} style={style} onClick={onOpen} aria-label={more ? `${alt}${t('，')}+${more}` : alt}>
      <img key={n} src={src || undefined} alt={alt} loading="lazy" draggable={false}
        onLoad={(e) => { const i = e.currentTarget; if (i.naturalWidth && i.naturalHeight) setNat(i.naturalWidth / i.naturalHeight); setSt('ok') }}
        onError={() => { c.dropTicket(img.url); setSt('bad') }} />
      {more > 0 && <span className="img-more" aria-hidden="true">+{more}</span>}
    </button>
  )
}

/** 下载名（M4）：有带后缀的 name 用它，否则不给值，让浏览器按 Core 的 Content-Disposition / Content-Type 定（不再存成没后缀的文件） */
const saveName = (img: Img) => (img.name && /\.[a-z0-9]{2,5}$/i.test(img.name) ? img.name : '')

/** 全屏看图（M1 M2 M4）：一组图左右切换（← → / 两侧圆钮），顶部居中“2 / 6”；点图在 适应 / 原始大小 间切；
 *  长图（宽高比 < 0.5）默认宽度铺满上下滚、宽图（> 2.5）高度铺满左右滚；加载中转圈、失败可重试；关闭：Esc（归唯一的浮层栈）、关闭钮、适应时点图外空白 */
export function ImageViewer({ img, images, start = 0, onClose }: { img?: Img; images?: Img[]; start?: number; onClose: () => void }) {
  const c = useCore()
  const list = images?.length ? images : img ? [img] : []
  const [i, setI] = useState(Math.min(start, Math.max(0, list.length - 1)))
  const [st, setSt] = useState<'loading' | 'ok' | 'bad'>('loading')
  const [n, setN] = useState(0)
  const [actual, setActual] = useState(false)
  const [ratio, setRatio] = useState(0)
  const box = useRef<HTMLDivElement>(null)
  useEffect(() => { setSt('loading'); setActual(false); setRatio(0); box.current?.scrollTo(0, 0) }, [i])
  // 入栈（kind: viewer）：Esc 只关这一层，切页按默认 routePolicy='close-on-route' 自动关。原来靠元素级 onKeyDown 处理 Esc，
  // 事件会被外层的 Dialog capture 截断（F-03）；返回值给 .overlay.img-viewer 定层。放在下面的 early return 之前，钩子顺序才稳定
  const zIndex = useLayer(true, { kind: 'viewer', onClose: () => onClose() })
  const cur = list[i]
  // 看图器每次显示都是全新的一次请求（票一次性，复用会 401）：fresh=true 跳过缓存
  const curPath = cur && cur.url.startsWith('/') ? cur.url : ''
  const ticket = useTicketSrc(c, curPath, n, true)
  if (!cur) return null
  const src = curPath ? ticket : cur.url
  const many = list.length > 1
  // 到头停住、不循环（与 Android HorizontalPager 一致）；首张不出“上一张”，末张不出“下一张”
  const go = (d: number) => setI(Math.min(list.length - 1, Math.max(0, i + d)))
  const mode = actual ? 'actual' : ratio && ratio < 0.5 ? 'fill-w' : ratio > 2.5 ? 'fill-h' : 'fit'
  // 保存：优先带 Authorization 头把字节取回来再 a.download（令牌不进地址）；取不到才退回带票地址
  const save = () => {
    const hit = (href: string, revoke = false) => {
      const a = document.createElement('a'); a.href = href; a.download = saveName(cur); a.rel = 'noopener'
      document.body.appendChild(a)
      try { a.click() } finally { a.remove(); if (revoke) setTimeout(() => URL.revokeObjectURL(href), 60_000) }
    }
    if (!curPath) { if (src) hit(src); return }
    c.httpFetchAuth(curPath).then((r) => (r.ok ? r.blob() : Promise.reject())).then((b) => hit(URL.createObjectURL(b), true))
      .catch(() => { if (src) hit(src) })
  }
  // 挂到 body：.thread 的 mask-image 会成为裁切区，fixed 的查看器放在里面会被裁、被侧栏和顶栏盖住（qa MI-01）
  return createPortal(
    <div className="overlay img-viewer" role="dialog" aria-modal="true" aria-label={cur.alt || t('图片')} style={{ zIndex: zIndex || undefined }}
      onKeyDown={(e) => {
        // 只留左右切图：Esc 归 layerManager（元素级连 capture 都抢不过 Dialog 的那次按键）
        if (e.key === 'ArrowLeft') { e.preventDefault(); go(-1) } else if (e.key === 'ArrowRight') { e.preventDefault(); go(1) }
      }}>
      {many && <div className="img-viewer-count t-caption" aria-live="polite" aria-label={t('第 {0} 张，共 {1} 张', i + 1, list.length)}>{t('{0} / {1}@@看图计数', i + 1, list.length)}</div>}
      <div className="img-viewer-bar">
        <button className="icon-btn" onClick={save} aria-label={t('保存图片')} title={t('保存图片')}><Icon name="down" /></button>
        <button className="icon-btn" autoFocus onClick={onClose} aria-label={t('关闭')} title={t('关闭')}><Icon name="close" /></button>
      </div>
      <div ref={box} className={`img-viewer-stage ${mode}`} onClick={(e) => { if (e.target === e.currentTarget && !actual) onClose() }}>
        {st === 'loading' && <span className="spin img-viewer-spin" aria-label={t('加载中')} />}
        {st === 'bad'
          ? <button type="button" className="img-viewer-bad t-body" onClick={() => { setSt('loading'); setN(n + 1) }}>{t('图片加载失败 · 重试')}</button>
          : <img key={`${i}-${n}`} src={src} alt={cur.alt || t('图片')} draggable={false} className={st === 'loading' ? 'loading' : ''}
              onLoad={(e) => { const m = e.currentTarget; if (m.naturalHeight) setRatio(m.naturalWidth / m.naturalHeight); setSt('ok') }}
              onError={() => { if (curPath) c.dropTicket(curPath); setSt('bad') }}
              onClick={() => setActual(!actual)} title={actual ? t('适应窗口') : t('查看原始大小')} style={{ cursor: actual ? 'zoom-out' : 'zoom-in' }}
              role="button" tabIndex={0} aria-label={actual ? t('适应窗口') : t('查看原始大小')} onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setActual(!actual) } }} />}
      </div>
      {many && <>
        {i > 0 && <button className="img-viewer-nav prev" onClick={() => go(-1)} aria-label={t('上一张')} title={t('上一张')}><Icon name="back" /></button>}
        {i < list.length - 1 && <button className="img-viewer-nav next" onClick={() => go(1)} aria-label={t('下一张')} title={t('下一张')}><Icon name="chev" /></button>}
      </>}
    </div>,
    document.body,
  )
}
