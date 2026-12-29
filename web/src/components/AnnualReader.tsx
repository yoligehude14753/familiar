import { useEffectEvent, useLayoutEffect, useMemo, useRef, useState, type PointerEvent } from 'react'
import { lang, t as tr } from '../lib/i18n'
import { WIDGET_SANDBOX } from '../lib/widgetCards'
import { Icon } from './Icon'
import { Dialog } from './ui'
import './annual-reader.css'

const chapterNames = lang === 'en'
  ? ['Annual Bill', 'Annual Crew', 'Rhythm of the Year', 'Annual Persona', 'Annual Hardware', 'Year-End Letter']
  : ['年度账单', '年度搭档', '时间节律', '年度人格', '年度硬件', '岁末来信']

// 沙箱没有同源权限。只把模板已经排好的正文交给当前阅读器，旧版年报也可读。
const letterBridge = `<script>
(() => {
  let port
  const opener = () => document.getElementById('letter-open')
  const body = () => document.getElementById('letter-body')
  const canRead = () => !!opener() && !opener().hidden && !!body()?.querySelector(':scope > p')
  window.addEventListener('message', e => {
    if (e.source !== parent || e.data?.pam !== 'annual-report-letter-bind' || !e.ports[0]) return
    port?.close()
    port = e.ports[0]
    port.onmessage = ({data}) => {
      if (data === 'read-letter' && document.querySelector('#p6.active') && canRead()) sendLetter()
      if (data === 'focus-opener') requestAnimationFrame(() => {
        if (document.querySelector('#p6.active') && canRead()) opener().focus({preventScroll:true})
      })
    }
    port.postMessage({canRead:canRead(), label:opener()?.getAttribute('aria-label')})
  })
  // 把指针焦点直接交给宿主，避免子页的默认取焦晚于开信消息到达。
  document.addEventListener('pointerdown', e => {
    if (!port || !e.target.closest('#p6.active #letter-open') || !canRead()) return
    e.preventDefault()
    e.stopPropagation()
  }, true)
  document.addEventListener('click', e => {
    if (!port || !e.isTrusted || !e.target.closest('#p6.active #letter-open') || !canRead() || !opener().getClientRects().length) return
    e.preventDefault()
    e.stopPropagation()
    sendLetter()
  }, true)
  function sendLetter() {
    const paragraphs = Array.from(body().querySelectorAll(':scope > p'), p => ({
      text:Array.from(p.childNodes, n => n.nodeName === 'BR' ? '\\n' : n.textContent).join(''),
      by:p.classList.contains('by')
    }))
    const time = body()?.querySelector(':scope > b > time')?.textContent?.trim()
    const header = (body()?.querySelector(':scope > b')?.textContent || '').trim()
    const date = time || header.replace(/^FAMILIAR\\s*\\/\\s*/i, '').trim()
    port.postMessage({
      title:document.getElementById('p6-title')?.textContent || '',
      date,
      paragraphs
    })
  }
})()
</script>`

type Letter = { title: string; date: string; paragraphs: { text: string; by: boolean }[] }

function isLetter(data: unknown): data is Letter {
  if (!data || typeof data !== 'object') return false
  const { title, date, paragraphs } = data as Letter
  return typeof title === 'string' && typeof date === 'string' && Array.isArray(paragraphs)
    && paragraphs.length > 0 && paragraphs.every(p => typeof p?.text === 'string' && typeof p.by === 'boolean')
}

const posterStyle = `
html, body, #stage { overscroll-behavior: auto; }
#letter-open { -webkit-tap-highlight-color: transparent; }
#deck .paper p { text-wrap: pretty; }
html body #deck{width:100%;height:100%;transform:none}
@supports (transform:scale(calc(1px / 1px))){
  #deck .card{--s:min(calc(100vw / 405px),calc(100vh / 720px))}
}
#deck .slide,#deck .card{border-radius:0;box-shadow:none;transition:none}
#deck .slide::after,#deck .foot > b{display:none}
#deck .slide:not(.active),body #actions,body #spill{display:none}
`

function prepare(html: string) {
  const original = { doc: html, interactive: false, reportsPage: false, chapters: chapterNames }
  if (!html.includes('annual-report-screen') || !html.includes('</head>')) return original
  const payload = html.match(/<script id="pam-wrapped-data"[^>]*>([\s\S]*?)<\/script>/)?.[1]
  if (payload) {
    try {
      const census = JSON.parse(payload).census
      if (!census || census.empty || !Object.keys(census).length) return original
    } catch { return original }
  }
  // v0.6.3 的五页模板能跳页但不回报页码。只查渲染脚本，避免正文里的消息名被当成回执能力。
  const render = html.match(/<script id="pam-wrapped-render"[^>]*>([\s\S]*?)<\/script>/)?.[1]
  const reportsPage = render?.includes('annual-report-page') ?? false
  const chapters = chapterNames.slice(0, html.match(/<section class="slide" id="p\d+"/g)?.length)
  const host = `<style id="annual-reader-host">${posterStyle}</style>${letterBridge}`
  // 历史模板的手势在首尾循环。只替换宿主副本里这一版处理函数，离线原件保持原行为。
  const doc = html.replace('</head>', () => host + '</head>').replace(
    'function turn(step) { displayCard((STATE.i - 1 + step + slides.length) % slides.length + 1); }',
    'function turn(step) { displayCard(STATE.i + step); }',
  )
  return { doc, interactive: true, reportsPage, chapters }
}

export function AnnualReader({ title, html, share }: { title: string; html: string; share: () => void }) {
  const [page, setPage] = useState(1)
  const [expanded, setExpanded] = useState(false)
  const [letter, setLetter] = useState<Letter | null>(null)
  const { doc, interactive, reportsPage, chapters } = useMemo(() => prepare(html), [html])
  const frame = useRef<HTMLIFrameElement>(null)
  const article = useRef<HTMLElement>(null)
  const port = useRef<MessagePort | null>(null)
  const [readLabel, setReadLabel] = useState('')
  const readButton = useRef<HTMLButtonElement>(null)
  const returnToLetter = useRef(false)
  const restoring = useRef<number | null>(null)
  const drag = useRef<{ id: number; x: number; y: number } | null>(null)
  function display(screen: number) {
    if (interactive) frame.current?.contentWindow?.postMessage({ pam: 'annual-report-screen', screen }, '*')
  }
  function turn(screen: number) {
    if (letter || screen < 1 || screen > chapters.length || screen === page) return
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
    } else if (event.type === 'pointerup' && Math.hypot(dx, event.clientY - start.y) < 8) {
      // 内嵌时由纸面接管原模板两侧的点按翻页。
      const x = (event.clientX - paper.getBoundingClientRect().left) / paper.clientWidth
      if (x < .24) turn(page - 1)
      else if (x > .76) turn(page + 1)
    }
  }
  function arrow(delta: number) {
    const label = delta < 0 ? tr('上一页@@演示') : tr('下一页@@演示')
    return <button type="button" className="annual-turn" aria-label={label} title={label}
      aria-disabled={page + delta < 1 || page + delta > chapters.length} onClick={() => turn(page + delta)}>
      <span className="annual-turn-face" aria-hidden="true">
        <svg viewBox="0 0 20 20"><path d={delta < 0 ? 'M13 4 7 10l6 6' : 'M7 4l6 6-6 6'} /></svg>
      </span>
    </button>
  }
  function key(screen: number | 'prev' | 'next' | 'first' | 'last' | 'escape') {
    if (!interactive) return true
    if (screen === 'escape') {
      if (expanded) setExpanded(false)
      return true
    }
    if (screen === 'prev') turn(page - 1)
    else if (screen === 'next') turn(page + 1)
    else if (screen === 'first') turn(1)
    else if (screen === 'last') turn(chapters.length)
    else turn(screen)
    return true
  }
  // 模板启动时会先报告第一页。切换视图后先等新窗口确认目标页，再接受手势回报。
  const receive = useEffectEvent((event: MessageEvent) => {
    const el = frame.current
    if (!el?.contentWindow || event.source !== el.contentWindow || letter || !port.current) return
    const data = event.data
    if (data?.pam === 'annual-report-page' && Number.isInteger(data.screen)) {
      if (restoring.current !== null && data.screen !== restoring.current) return
      restoring.current = null
      el.style.visibility = ''
      setPage(Math.max(1, Math.min(chapters.length, data.screen)))
    } else if (data?.pam === 'annual-report-key' && typeof data.key === 'string') onKey(data.key)
    else if (data?.pam === 'esc') key('escape')
  })
  const bindFrame = useEffectEvent(() => {
    const el = frame.current
    if (!el?.contentWindow) return
    port.current?.close()
    const { port1, port2 } = new MessageChannel()
    port.current = port1
    restoring.current = reportsPage ? page : null
    port1.onmessage = ({ data }) => {
      if (port.current !== port1 || frame.current !== el) return
      readMessage(data)
    }
    el.contentWindow.postMessage({ pam: 'annual-report-letter-bind' }, '*', [port2])
    display(page)
  })
  const readMessage = useEffectEvent((data: unknown) => {
    if (data && typeof data === 'object' && 'canRead' in data) {
      setReadLabel(data.canRead === true && 'label' in data && typeof data.label === 'string' ? data.label : '')
    } else if (page === 6 && readLabel && !letter && isLetter(data)) setLetter(data)
  })
  useLayoutEffect(() => {
    const el = frame.current
    if (!interactive || !el) return
    el.style.visibility = reportsPage && page !== 1 ? 'hidden' : ''
    el.addEventListener('load', bindFrame)
    window.addEventListener('message', receive)
    return () => {
      el.removeEventListener('load', bindFrame)
      window.removeEventListener('message', receive)
      port.current?.close()
      port.current = null
      setReadLabel('')
    }
  }, [doc, expanded, interactive, reportsPage])
  useLayoutEffect(() => {
    if (letter) {
      const dialog = article.current?.closest<HTMLElement>('[role="dialog"]')
      if (dialog) {
        dialog.scrollTop = 0
        dialog.focus({ preventScroll: true })
      }
    } else if (returnToLetter.current) {
      returnToLetter.current = false
      if (expanded) {
        frame.current?.focus({ preventScroll: true })
        port.current?.postMessage('focus-opener')
      } else readButton.current?.focus({ preventScroll: true })
    }
  }, [letter, expanded])
  function close() {
    if (letter) {
      returnToLetter.current = true
      setLetter(null)
    } else setExpanded(false)
  }
  function onKey(raw: string) {
    if (raw === 'ArrowRight' || raw === 'ArrowDown' || raw === 'PageDown' || raw === ' ') return key('next')
    if (raw === 'ArrowLeft' || raw === 'ArrowUp' || raw === 'PageUp') return key('prev')
    if (raw === 'Home') return key('first')
    if (raw === 'End') return key('last')
    if (raw === 'Escape') return key('escape')
    if (/^[1-9]$/.test(raw)) {
      const screen = Number(raw)
      return screen > chapters.length ? false : key(screen)
    }
    return false
  }
  const shareButton = <button type="button" className="annual-send" aria-label={tr('分享年报')} onClick={share}>
    <Icon name="share" size={16}/><span>{tr('分享')}</span></button>
  const position = `${page}/${chapters.length} · ${chapters[page - 1]}`
  const paper =
    <div className="annual-paper" data-turnable={interactive} data-autofocus={expanded && interactive || undefined} role="group" tabIndex={interactive ? 0 : undefined}
      aria-label={interactive ? position : title} onPointerDown={event => {
        if (!interactive || event.target !== event.currentTarget || !event.isPrimary || event.button !== 0) return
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
        tabIndex={expanded && (!interactive || (page === 6 && readLabel)) ? 0 : -1} referrerPolicy="no-referrer" />
      {!expanded && page === 6 && readLabel && <button ref={readButton} type="button" className="annual-read"
        aria-label={readLabel} onClick={() => port.current?.postMessage('read-letter')} />}
    </div>
  const strip = interactive && (
    <nav className="annual-strip" aria-label={tr('年报章节')}>
      {arrow(-1)}
      <span className="annual-count" role="status" aria-atomic="true">
        <span aria-hidden="true"><b>{page}</b><span>/</span>{chapters.length}</span>
        <span className="annual-live">{position}</span>
      </span>
      {arrow(1)}
    </nav>
  )
  return <section className="annual-reader" data-turnable={interactive} aria-label={title} onKeyDown={event => {
    if (letter || !interactive || event.altKey || event.ctrlKey || event.metaKey) return
    if (event.key === ' ' && event.target instanceof Element &&
      event.target.closest('button, a, input, textarea, select, [role="button"], [contenteditable]')) return
    if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', 'Escape', ' '].includes(event.key)
      && !/^[1-9]$/.test(event.key)) return
    event.preventDefault()
    event.stopPropagation()
    onKey(event.key)
  }}>
    <div className="annual-head">
      <strong>{title}</strong>{shareButton}
      <button type="button" className="annual-expand" aria-label={tr('全屏查看')} title={tr('全屏查看')} onClick={() => setExpanded(true)}>
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5"/></svg>
      </button>
    </div>
    {/* 复用同一个 div，关闭全屏恢复焦点时纸面不会短暂消失、导致聊天滚动位置被重置。 */}
    {expanded ? <div className="annual-placeholder" aria-hidden="true" /> : paper}
    {!expanded && strip}
    {(expanded || letter) && <Dialog title={letter ? letter.title : title} variant={letter ? 'annual-letter' : 'annual-viewer'}
      actions={!letter && shareButton} onClose={close}>
      {expanded && paper}
      {expanded && strip}
      {letter && <article ref={article}>
        <b>FAMILIAR / <time>{letter.date}</time></b>
        {letter.paragraphs.map(({ text, by }, i) => <p key={i} className={by ? 'by' : undefined}>{text}</p>)}
      </article>}
    </Dialog>}
  </section>
}
