// 聊天里的网页卡（html_widget）和图片选择卡（image_picker），由 Cards.tsx 的 PresentationCard 分发；逻辑在 lib/widgetCards.ts。
// 网页卡：srcdoc 放进 sandbox="allow-scripts" 的 iframe（不给 same-origin，卡内脚本碰不到主页面和令牌，Core 另加了禁联网的 CSP），高度按卡内报的自适应。
// 图片选择卡：网格点选，单选点一下就发，多选点完按「选好了」；调 chat.image_picker.select，选过后只显示已选、不能再选。
// 年报卡（data.annual_report === true）多一个分享区：给只读链接 + 固定文案 + 一键复制；平台按钮只打开 App，从不声称已发送。
import { useEffect, useRef, useState } from 'react'
import { Icon } from './Icon'
import { AnnualReader } from './AnnualReader'
import { Dialog, toast } from './ui'
import { openArtifact } from '../lib/artifactNav'
import { fetchWidgetHtml } from '../lib/artifactText'
import { isNativeTransportShell } from '../lib/bridge'
import { useConn, useCore, useEvents } from '../lib/core'
import { copyNow } from '../lib/clipboard'
import { coreAsset } from '../lib/format'
import { useTicketSrc } from '../lib/client'
import { t as tr } from '../lib/i18n'
import type { Presentation } from '../lib/types'
import {
  ANNUAL_REPORT_SHARE_NO_LINK, ANNUAL_REPORT_SHARE_OPEN_LATEST, ANNUAL_REPORT_SHARE_STALE, ANNUAL_REPORT_SHARE_TARGETS,
  ANNUAL_REPORT_SHARE_TEXT, annualReportShareContent, annualReportShareVisible,
  copyValidatedShareContent, currentPlatformShareAvailable,
  SharePanelController, cardShareTarget, sharePanelView, shareUrlOf, type ShareLinkState,
} from '../lib/annualReportShare'
import { WIDGET_SANDBOX, clientTz, pickCap, pickError, pickedOf, readHeightMsg, togglePick, widgetDoc, widgetHeight, type PickImage } from '../lib/widgetCards'
import './widget-cards.css'

export function HtmlWidgetCard({ p }: { p: Presentation }) {
  const d = p.data || {}
  if (typeof d.html === 'string' && d.html) return <WidgetContent p={p} html={d.html} />
  if (!p.presentation_id || typeof d.widget_html_url !== 'string' || !d.widget_html_url) return null
  return <LazyWidget key={`${p.presentation_id}:${d.widget_html_url}`} p={p} id={p.presentation_id} url={d.widget_html_url} />
}

function LazyWidget({ p, id, url }: { p: Presentation; id: string; url: string }) {
  const c = useCore()
  const { state } = useConn()
  const online = state === 'connected' || state === 'local'
  const paper = useRef<HTMLDivElement>(null)
  const [html, setHtml] = useState('')
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    // 冷启动会先恢复上次的卡片，等本次连接就绪再向选定的主机取原文。
    if (!online || html || failed) return
    let active: AbortController | undefined
    let observer: IntersectionObserver | undefined
    function stop() {
      active?.abort()
      active = undefined
    }
    function load() {
      if (active) return
      const abort = new AbortController()
      active = abort
      fetchWidgetHtml(c, id, url, abort.signal, isNativeTransportShell()).then(
        text => { if (!abort.signal.aborted) setHtml(text) },
        () => { if (!abort.signal.aborted) setFailed(true) },
      )
    }
    if (!paper.current || typeof IntersectionObserver === 'undefined') load()
    else {
      observer = new IntersectionObserver(entries => {
        if (entries[entries.length - 1]?.isIntersecting) load()
        else stop()
      }, { root: paper.current.closest('.thread'), rootMargin: '480px 0px' })
      observer.observe(paper.current)
    }
    return () => { observer?.disconnect(); stop() }
  }, [c, id, url, online, html, failed])

  if (html) return <WidgetContent p={p} html={html} />
  const annual = annualReportShareVisible(p.data)
  const title = p.data.title || (annual ? tr('年终总结') : tr('网页卡'))
  return <div className={annual ? 'annual-reader' : 'pcard sq pc-widget'}>
    {annual ? <div className="annual-head"><strong>{title}</strong></div>
      : <div className="pc-widget-head"><span className="pc-title grow">{title}</span>
        {p.data.artifact_id && <span className="icon-btn" aria-hidden="true" />}</div>}
    <div ref={paper} className={annual ? 'annual-paper' : 'pc-widget-frame'} role="status" aria-busy={!failed}
      aria-label={failed ? tr('没加载出来') : tr('正在加载')}
      style={{ height: annual ? undefined : widgetHeight(p.data.height), display: 'grid', placeItems: 'center',
        background: 'linear-gradient(155deg, #fff9eb, #f4e5cf)', color: '#69482d', overflow: 'clip' }}>
      {failed ? <button type="button" className="btn sm" style={{ width: 'auto', padding: '0 20px', borderRadius: 24,
        background: '#563a29', color: '#fff9eb', minHeight: 44, position: 'sticky', top: 68, bottom: 16 }} onClick={() => setFailed(false)}>
        {tr('重试@@加载')}</button> :
        <div aria-hidden="true" style={{ width: '65%', display: 'grid', gap: 10, position: 'sticky', top: 68, bottom: 16 }}>
          {['42%', '100%', '80%'].map(width => <span key={width} className="skel"
            style={{ width, height: 9, margin: 0, borderRadius: 6, backgroundColor: '#e4ceb1' }} />)}
        </div>}
    </div>
    {annual && <div className="annual-strip" aria-hidden="true" />}
  </div>
}

function WidgetContent({ p, html }: { p: Presentation; html: string }) {
  const c = useCore()
  const d = p.data || {}
  const frame = useRef<HTMLIFrameElement>(null)
  const [reported, setReported] = useState<number | null>(null)
  const [shareOpen, setShareOpen] = useState(false)
  const [share, setShare] = useState<ShareLinkState | null>(null)
  const controller = useRef<SharePanelController | null>(null)
  if (!controller.current) controller.current = new SharePanelController(c, setShare)
  const fixed = typeof d.height === 'number' && d.height > 0
  const annualReport = annualReportShareVisible(d)
  const artifactId = typeof d.artifact_id === 'string' ? d.artifact_id : ''
  useEffect(() => {
    if (fixed || annualReport) return
    const on = (e: MessageEvent) => { const h = readHeightMsg(e, frame.current?.contentWindow); if (h) setReported(h) }
    window.addEventListener('message', on)
    return () => window.removeEventListener('message', on)
  }, [fixed, annualReport])
  useEvents(['artifacts.updated', 'network.updated'], (e) => { controller.current?.onEvent(e.event, e.payload) })
  useEffect(() => () => { controller.current?.dispose(); controller.current = null }, [c])
  const title = annualReport ? d.title || tr('年终总结') : d.title || tr('网页卡')
  const platformShare = currentPlatformShareAvailable()
  // 打开面板即绑定这张卡可见版本；撤销 / 重做 / network.updated 由控制器作废旧 URL，动作前重新向 Core 复核。
  const openShare = async (create = true) => {
    setShareOpen(true)
    // 请求由 SharePanelController 携带可见版本：expected_sha256（预览卡 artifact_sha256）与 presentation_id。
    const target = cardShareTarget(d, p.presentation_id)
    if (!target) {
      const seeded = shareUrlOf(d)
      setShare(seeded ? { kind: 'ready', url: seeded } : { kind: 'no-link', note: '' })
      return
    }
    // 只有用户初次打开分享面板是显式创建；撤销后的“重试/刷新”只读复核，不重新签发 token。
    await controller.current?.refresh(target, create)
  }
  const copyText = (value: string, done: string) => {
    void copyNow(value).then(() => toast(done, { tone: 'ok' }), () => toast(tr('复制失败'), { tone: 'bad' }))
  }
  const copyContent = () => {
    void controller.current?.withFreshLink(async (url) => {
      const ok = await copyValidatedShareContent(url, {
        write: copyNow,
        onCopied: () => toast(tr('已复制分享文案'), { tone: 'ok' }),
        onFailed: () => toast(tr('复制失败'), { tone: 'bad' }),
      })
      if (!ok) toast(tr('复制失败'), { tone: 'bad' })
    })
  }
  const view = sharePanelView(share, false, platformShare)
  const link = share?.kind === 'ready' ? share.url : ''
  // 平台按钮只做两件事：把整段内容放进剪贴板、试着打开目标 App。发布在 App 里由用户自己完成，
  // 所以 toast 只说「已复制 / 打开后粘贴」，永远不说「已发送 / 已发布」。
  const openTarget = (target: string, label: string) => {
    if (!platformShare) return
    void controller.current?.withFreshLink(async (url) => {
      await copyValidatedShareContent(url, {
        write: copyNow,
        onCopied: () => toast(tr('已复制分享内容，打开 {0} 后粘贴', label), { tone: 'ok' }),
        onFailed: () => toast(tr('没能复制分享内容，请手动复制后粘贴到 {0}', label), { tone: 'bad' }),
      })
      window.open(target, '_blank', 'noopener,noreferrer')
    })
  }
  return (
    <>
      {annualReport ? <AnnualReader key={p.presentation_id} html={html} title={title} share={() => void openShare(true)} /> :
      <div className="pcard sq pc-widget">
        <div className="pc-widget-head">
          <span className="pc-title grow">{title}</span>
          {d.artifact_id && <button type="button" className="icon-btn" onClick={() => openArtifact(d.artifact_id, { title, ext: 'html' })}
            aria-label={tr('全屏查看')} title={tr('全屏查看')}><Icon name="ext" size={16} /></button>}
        </div>
        <iframe ref={frame} className="pc-widget-frame" title={title} sandbox={WIDGET_SANDBOX} srcDoc={widgetDoc(html, fixed)}
          referrerPolicy="no-referrer" loading="lazy" style={{ height: widgetHeight(d.height, reported) }} />
      </div>}
      {shareOpen && (
        <Dialog title={tr('分享年报')} onClose={() => setShareOpen(false)}>
          <div className="annual-share-dialog">
            {view.kind === 'loading' && <div className="t-caption" role="status">{tr('正在生成分享链接…')}</div>}
            {view.kind === 'retry' && (
              <div className="t-caption error-text" role="alert">
                {share?.kind === 'retry' && share.note ? share.note : tr('没能生成链接，稍后再试')}
                <button type="button" className="link-btn" onClick={() => void openShare(false)}>{tr('重试@@加载')}</button>
              </div>
            )}
            {view.kind === 'no-link' && (
              <div className="annual-share-note" role="status">
                <strong className="annual-share-note-title">{ANNUAL_REPORT_SHARE_NO_LINK}</strong>
              </div>
            )}
            {view.kind === 'stale' && (
              <div className="annual-share-note" role="alert">
                <strong className="annual-share-note-title">{ANNUAL_REPORT_SHARE_STALE}</strong>
                {artifactId && (
                  <button type="button" className="btn sm" onClick={() => { setShareOpen(false); openArtifact(artifactId, { title, ext: 'html' }) }}>
                    {ANNUAL_REPORT_SHARE_OPEN_LATEST}
                  </button>
                )}
              </div>
            )}
            {view.kind === 'expired' && (
              <div className="annual-share-note" role="alert">
                <strong className="annual-share-note-title">{ANNUAL_REPORT_SHARE_STALE}</strong>
                <button type="button" className="btn sm" onClick={() => void openShare(false)}>{tr('刷新')}</button>
              </div>
            )}
            {view.showText && (
              <label className="annual-share-field">
                <span className="t-caption">{tr('分享文案')}</span>
                <textarea className="textarea sq t-body annual-share-copy" rows={link ? 5 : 3} readOnly
                  style={{ wordBreak: 'normal', overflowWrap: 'break-word' }}
                  value={link ? annualReportShareContent(link) : ANNUAL_REPORT_SHARE_TEXT} aria-label={tr('分享文案')}
                  onFocus={(e) => e.currentTarget.select()} />
              </label>
            )}
            {view.kind === 'no-link' && (
              <div className="row wrap annual-share-actions">
                <button type="button" className="btn" onClick={() => copyText(ANNUAL_REPORT_SHARE_TEXT, tr('已复制文案'))}>
                  {tr('复制文案（不含链接）')}
                </button>
              </div>
            )}
            {(view.showPlatforms || view.showFullCopy) && (
              <div className="annual-share-platforms" aria-label={tr('打开分享平台')}>
                {view.showPlatforms && ANNUAL_REPORT_SHARE_TARGETS.map((target) => (
                  <button type="button" className="btn sm ghost" key={target.label}
                    onClick={() => openTarget(target.url, target.label)}>{target.label}</button>
                ))}
                {view.showFullCopy && (
                  <button type="button" className="btn sm ghost" disabled={!link} onClick={() => copyContent()}>
                    {tr('复制分享文案')}
                  </button>
                )}
              </div>
            )}
          </div>
        </Dialog>
      )}
    </>
  )
}

export function ImagePickerCard({ p, busy }: { p: Presentation; busy: boolean }) {
  const c = useCore()
  const d = p.data || {}
  const all: PickImage[] = Array.isArray(d.images) ? d.images : []
  const cap = pickCap(d)
  const server = pickedOf(p.state)
  const [local, setLocal] = useState<number[]>([]) // 发出去、Core 已接受但 delta 还没到时的已选
  const [cur, setCur] = useState<number[]>([]) // 多选正在挑的
  const [sending, setSending] = useState(false)
  const done = server.length ? server : local
  const locked = done.length > 0 || sending
  const send = async (indices: number[]) => {
    if (locked || busy || !p.presentation_id || !indices.length) return
    setSending(true); setCur(indices)
    try {
      const tz = clientTz()
      const r = await c.request<{ state?: unknown }>('chat.image_picker.select', { presentation_id: p.presentation_id, indices, ...(tz ? { client_tz: tz } : {}) })
      setLocal(pickedOf(r?.state).length ? pickedOf(r?.state) : indices)
    } catch (e) {
      setCur(d.multiple ? indices : [])
      const m = pickError(e); if (m) toast(m, { tone: 'bad' })
    } finally { setSending(false) }
  }
  const tap = (i: number) => {
    if (locked || busy) return
    if (!d.multiple) send([i]); else setCur(togglePick(cur, i, cap))
  }
  const shown = all.map((im, i) => ({ im, i: i + 1 })).filter((x) => x.im && coreAsset(x.im.url))
  if (shown.length < 2) return null
  const marked = done.length ? done : cur
  return (
    <div className="pcard sq pc-picker" role="group" aria-label={d.prompt || tr('选一张图')}>
      {d.prompt && <div className="pc-title pc-picker-prompt">{d.prompt}</div>}
      <div className={`pc-picker-grid ${shown.length > 4 ? 'three' : ''}`}>
        {shown.map(({ im, i }) => {
          const sel = marked.includes(i)
          const full = !!d.multiple && !sel && cur.length >= cap
          const off = (locked && !sel) || (!locked && (busy || full))
          return <PickCell key={i} c={c} im={im} n={i} sel={sel} off={off} spin={sending && sel} onTap={() => tap(i)} />
        })}
      </div>
      {done.length > 0
        ? <div className="pc-extra pc-picker-note">{tr('已选 {0} 张', done.length)}</div>
        : d.multiple && <>
          <div className="pc-extra pc-picker-note">{tr('最多选 {0} 张', cap)}</div>
          <button type="button" className="pc-action" disabled={!cur.length || sending || busy} onClick={() => send(cur)}>
            {sending ? tr('正在发送') : tr('选好了（{0}/{1}）', cur.length, cap)}</button>
        </>}
    </div>
  )
}

function PickCell({ c, im, n, sel, off, spin, onTap }: { c: ReturnType<typeof useCore>; im: PickImage; n: number; sel: boolean; off: boolean; spin: boolean; onTap: () => void }) {
  const [st, setSt] = useState<'loading' | 'ok' | 'bad'>('loading')
  const [k, setK] = useState(0)
  // B8 收尾：候选图走一次性票据（票一次性，retry 计数 k 变了就重取一张）
  const src = useTicketSrc(c, im.url.startsWith('/') ? im.url : '', k)
  const name = im.label || im.name || tr('第 {0} 张', n)
  return (
    <button type="button" className={`pc-pick ${sel ? 'sel' : ''}`} disabled={off && st !== 'bad'} aria-pressed={sel} aria-label={name}
      onClick={() => { if (st === 'bad') { setSt('loading'); setK(k + 1) } else onTap() }}>
      <span className={`img-cell pc-pick-img ${st}`}>
        {st === 'bad'
          ? <span className="t-caption">{tr('图片加载失败 · 重试')}</span>
          : <img key={k} src={src || undefined} alt="" loading="lazy" draggable={false} onLoad={() => setSt('ok')} onError={() => { c.dropTicket(im.url); setSt('bad') }} />}
        {sel && <span className="pc-pick-mark" aria-hidden>{spin ? <span className="spin xs" /> : <Icon name="check" size={16} />}</span>}
      </span>
      {im.label && <span className="pc-extra pc-pick-label">{im.label}</span>}
    </button>
  )
}
