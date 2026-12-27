import { useMemo, useRef, useState, type PointerEvent } from 'react'
import { lang, t as tr } from '../lib/i18n'
import { WIDGET_SANDBOX } from '../lib/widgetCards'
import { Icon } from './Icon'
import { Dialog } from './ui'
import './annual-reader.css'

const chapters = lang === 'en'
  ? ['Bill', 'Team', 'Pace', 'Type', 'Hardware', 'Letter']
  : ['年度账单', '年度搭档', '时间节律', '年度人格', '年度硬件', '岁末来信']
const posterStyle = `<style id="annual-reader-host">
html body #deck{width:100vw;height:100vh;transform:none}
#deck .slide{border-radius:0;box-shadow:none;transition:none}
#deck .slide:not(.active),body #actions,body #spill{display:none}
</style>`

function prepare(html: string) {
  const original = { doc: html, interactive: false }
  if (!html.includes('annual-report-screen') || !html.includes('</head>')) return original
  const payload = html.match(/<script id="pam-wrapped-data"[^>]*>([\s\S]*?)<\/script>/)?.[1]
  if (payload) {
    try {
      const census = JSON.parse(payload).census
      if (!census || census.empty || !Object.keys(census).length) return original
    } catch { return original }
  }
  return { doc: html.replace('</head>', posterStyle + '</head>'), interactive: true }
}

export function AnnualReader({ title, html, share }: { title: string; html: string; share: () => void }) {
  const { doc, interactive } = useMemo(() => prepare(html), [html])
  const [page, setPage] = useState(1)
  const [expanded, setExpanded] = useState(false)
  const frame = useRef<HTMLIFrameElement>(null)
  const drag = useRef<{ id: number; x: number; y: number } | null>(null)
  function display(screen: number) {
    if (interactive) frame.current?.contentWindow?.postMessage({ pam: 'annual-report-screen', screen }, '*')
  }
  function turn(screen: number) {
    if (screen < 1 || screen > chapters.length || screen === page) return
    setPage(screen)
    display(screen)
    if (!window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      frame.current?.animate([{ transform: `translateX(${screen > page ? 9 : -9}%)`, opacity: .72 },
        { transform: 'none', opacity: 1 }], { duration: 230, easing: 'ease-out' })
    }
  }
  function release(event: PointerEvent<HTMLDivElement>) {
    const start = drag.current
    if (start?.id !== event.pointerId) return
    drag.current = null
    const paper = event.currentTarget
    paper.removeAttribute('data-pulling')
    paper.style.removeProperty('--pull')
    const dx = event.clientX - start.x
    if (event.type === 'pointerup' && Math.abs(dx) > Math.max(32, paper.clientWidth * .12, Math.abs(event.clientY - start.y) * 1.3)) {
      turn(page - Math.sign(dx))
    }
  }
  function arrow(delta: number) {
    const label = delta < 0 ? tr('上一页@@演示') : tr('下一页@@演示')
    return <button type="button" className="annual-turn" aria-label={label} title={label}
      aria-disabled={page + delta < 1 || page + delta > chapters.length} onClick={() => turn(page + delta)}>
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d={delta < 0 ? 'M20 12H4m7-7-7 7 7 7' : 'M4 12h16m-7-7 7 7-7 7'} /></svg>
    </button>
  }
  const shareButton = <button type="button" className="annual-send" aria-label={tr('分享年报')} onClick={share}>
    <Icon name="share" size={16}/>{tr('分享')}</button>
  const position = `${page}/${chapters.length} · ${chapters[page - 1]}`
  const body = <>
    <div className="annual-paper" data-turnable={interactive} data-autofocus={expanded && interactive || undefined} role="group" tabIndex={interactive ? 0 : undefined}
      aria-label={interactive ? position : title} onPointerDown={event => {
        if (!interactive || !event.isPrimary || event.button !== 0) return
        event.currentTarget.focus({ preventScroll: true })
        event.currentTarget.setPointerCapture(event.pointerId)
        drag.current = { id: event.pointerId, x: event.clientX, y: event.clientY }
      }} onPointerMove={event => {
        const start = drag.current
        if (start?.id !== event.pointerId) return
        const dx = event.clientX - start.x
        if (Math.abs(dx) < Math.abs(event.clientY - start.y)) return
        event.currentTarget.dataset.pulling = ''
        event.currentTarget.style.setProperty('--pull', `${Math.max(-52, Math.min(52, dx * .42))}px`)
      }} onPointerUp={release} onPointerCancel={release} onLostPointerCapture={release}>
      <iframe ref={frame} sandbox={WIDGET_SANDBOX} title={title} srcDoc={doc} loading={expanded ? 'eager' : 'lazy'}
        tabIndex={interactive ? -1 : 0} referrerPolicy="no-referrer" onLoad={() => display(page)} />
    </div>
    {interactive && <nav className="annual-strip" aria-label={tr('年报章节')}>
      {arrow(-1)}
      {chapters.map((name, index) => <button type="button" key={name} className="annual-stop"
        aria-current={page === index + 1 ? 'page' : undefined} aria-label={`${index + 1} · ${name}`}
        title={name} onClick={() => turn(index + 1)} />)}
      {arrow(1)}
      <span className="annual-live" role="status">{position}</span>
    </nav>}
  </>
  return <section className="annual-reader" aria-label={title} onKeyDown={event => {
    if (!interactive || event.altKey || event.ctrlKey || event.metaKey) return
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      event.preventDefault()
      event.stopPropagation()
      turn(page + (event.key === 'ArrowLeft' ? -1 : 1))
      return
    }
    if (/^[1-9]$/.test(event.key)) {
      const screen = Number(event.key)
      if (screen > chapters.length) return
      event.preventDefault()
      event.stopPropagation()
      turn(screen)
    }
  }}>
    <div className="annual-head">
      <strong>{title}</strong>{shareButton}
      <button type="button" className="annual-expand" aria-label={tr('全屏查看')} title={tr('全屏查看')} onClick={() => setExpanded(true)}>
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5"/></svg>
      </button>
    </div>
    {expanded ? <Dialog title={title} variant="annual-viewer" actions={shareButton} onClose={() => setExpanded(false)}>{body}</Dialog> : body}
  </section>
}
