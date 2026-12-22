// 主聊天的主动卡。与目标列表共用 discoveryCopy，单项不重复消息标签。
// 执行动作前完整显示正文，标题和来源不参与执行；已处理项仍可展开查看。
// 按钮来自 Core，处理结果以回执和 proactive.card.updated 为准。
import { useContext, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Icon } from './Icon'
import { DoneRow } from './DoneRow'
import { go, useCore, useEvents } from '../lib/core'
import { t as tr } from '../lib/i18n'
import type { Presentation } from '../lib/types'
import { actRow, applyCardEvent, canRetry, reviewCard, cardHeading, choiceLine, cardItems, dismissLater, cardRow, chatCardCopy, isExecute, itemNote, sideChat, titleOpenTarget, usePendingDiscovery, type ExitItem } from '../lib/discovery'
import { displayTitle } from '../lib/labelText'
import { openArtifact } from '../lib/artifactNav'
import { actError, followUp, openFirst } from './DiscoveryWindow'
import { LabelCtx } from './MsgLabel'
import { InlineVideo } from './InlineVideo'
import { download, fileUrl } from './FileCard'
import { isInlineVideo } from '../lib/inlineVideo'
import './proactive-card.css'

// 来源行按 URL 片段切分（不引 markdown 解析器）：http(s) 链接单独成 <a>，其余文字原样保留。
// 中文括号、句读不进链接；结尾的 ASCII 标点也剥掉，免得把标点带进 href。
const SRC_URL = /https?:\/\/[^\s<>"'`，。、；：！？（）【】「」《》]+/g
const SRC_TAIL = /[.,;:!?)\]}>]+$/

function sourceParts(line: string) {
  const parts: { text: string; url?: string }[] = []
  let last = 0
  for (const m of line.matchAll(SRC_URL)) {
    const i = m.index ?? 0
    const hit = m[0].replace(SRC_TAIL, '')
    if (i > last) parts.push({ text: line.slice(last, i) })
    if (hit) parts.push({ text: hit, url: hit })
    if (hit.length < m[0].length) parts.push({ text: m[0].slice(hit.length) })
    last = i + m[0].length
  }
  if (last < line.length) parts.push({ text: line.slice(last) })
  return parts
}

/** 显示层统一加「来源：」：原文自带「来自：」/「From:」的先去掉，数据本身（可复制、可回写）不改 */
const sourceOrigin = (line: string) => line.replace(/^(?:来自：|From:)\s*/, '')

export function ProactiveCard({ p }: { p: Presentation }) {
  const [items, setItems] = useState<ExitItem[]>(() => cardItems(p.data))
  useEffect(() => { setItems(cardItems(p.data)) }, [p.data])
  // Core 说这一项变了（菜单里不再提醒 / 别的端处理 / 不用管）：只在事件到了才收起
  useEvents(['proactive.card.updated'], (e) => setItems((cur) => applyCardEvent(cur, e.payload)))
  if (!items.length) return null
  const update = (it: ExitItem) => setItems((cur) => cur.map((x) => (x.item_id === it.item_id ? { ...x, ...it } : x)))
  if (items.length === 1) return <div className="pcard sq pw-card"><ItemBody key={items[0].item_id} it={items[0]} head onUpdate={update} /></div>
  return (
    <div className="pcard sq pw-card">
      <div className="pc-head">
        <span className="pc-icon" aria-hidden><Icon name="sparkle" /></span>
        <span className="grow pc-title">{cardHeading(items.length)}</span>
      </div>
      <ul className="pw-list">{items.map((it) => <li key={it.item_id}><ItemBody it={it} onUpdate={update} /></li>)}</ul>
    </div>
  )
}

function ItemBody({ it, head, onUpdate }: { it: ExitItem; head?: boolean; onUpdate: (it: ExitItem) => void }) {
  const c = useCore()
  const label = useContext(LabelCtx)
  const top = head ? label : null
  const hidden = usePendingDiscovery()
  const [busy, setBusy] = useState(false)
  const [expanded, setExpanded] = useState(false)
  const item = useRef<HTMLDivElement>(null)
  const toggleDetails = () => {
    setExpanded(!expanded)
    if (!expanded) return
    // 收起长文后，仅把已滚出聊天区的这一项移回来，合并卡不跳到第一项。
    requestAnimationFrame(() => {
      const row = item.current
      const thread = row?.closest('.thread')
      if (!row || !thread) return
      const offset = row.getBoundingClientRect().top - thread.getBoundingClientRect().top - 32
      if (offset < 0) thread.scrollTop += offset
    })
  }
  const r = cardRow(it)
  const { title, body, sources } = chatCardCopy(r, top)
  const reopen = it.status === 'acted' && (it.button.action === 'open' || canRetry(it)) // 打开过的还能再打开；没办成的还能再做
  const gone = hidden.has(r.key)
  const done = gone || (it.status !== 'new' && !reopen)
  // 折行取决于卡片可用宽度。确认、重试前始终展示完整的执行内容。
  const summary = useRef<HTMLSpanElement>(null)
  const [clipped, setClipped] = useState(false)
  const clamp = !done && !expanded && !isExecute(it.button.action)
  useLayoutEffect(() => {
    const el = summary.current
    if (!clamp || !el) { setClipped(false); return }
    const measure = () => setClipped(el.scrollHeight > el.clientHeight + 1)
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [body, clamp])
  if (done) {
    const side = gone ? null : sideChat(it)
    return (
      <DoneRow title={title || tr('主动发现')} note={gone ? tr('你说了不要') : itemNote(it)} lines={[body, ...sources, choiceLine(it)]}
        extra={side && <button type="button" className="link-btn" onClick={() => go('chat', { s: side })}><Icon name="discuss" size={14} />{tr('去旁聊看看')}</button>} />
    )
  }
  const primary = async () => {
    setBusy(true)
    const early = openFirst(r) // 〔打开〕先进预览页，「已处理」在后台记；记不上（慢了 / 断了）也不挡着看
    try {
      const res = await actRow(c, r, true)
      if (res.item) onUpdate(res.item)
      if (!early) followUp(r, res)
    } catch (e) { if (!early) actError(e) } finally { setBusy(false) }
  }
  const review = async () => { // 历史卡：先拿 Core 建的第 1 版、在这里重新渲染，再由他点确认
    setBusy(true)
    try { onUpdate((await reviewCard(c, it.item_id)).item) } catch (e) { actError(e) } finally { setBusy(false) }
  }
  const failed = canRetry(it)
  const status = it.status === 'new' ? it.progress?.label || top?.status : itemNote(it)
  // 视频成果：卡上直接内嵌播放器（海报帧 + 播放键，原地播），不再出〔打开〕去预览页；第一次播放时在后台记「已处理」（失败不挡着看）
  const vf = it.button.action === 'open' && isInlineVideo(it.file) ? it.file : null
  const played = () => { if (it.status === 'new') actRow(c, r, true).then((res) => { if (res.item) onUpdate(res.item) }).catch(() => {}) }
  // 做完的卡带着产物：标题点了打开那份产物（模型没写〔打开〕的字时这是唯一入口），已处理在后台记，同视频播放
  const titleTarget = vf ? null : titleOpenTarget(it)
  const titleText = title || displayTitle(titleTarget?.title) || tr('主动发现')
  const openFromTitle = () => {
    if (!titleTarget) return
    openArtifact(titleTarget.id, { title: titleTarget.title, ext: titleTarget.ext })
    if (it.button.action === 'open') played()
  }
  return (
    <div className="pw-body" ref={item}>
      {(titleTarget || title || status) && <div className="pw-heading">
        {titleTarget ? (
          <button type="button" className="link-btn pw-topic pw-topic-open" onClick={openFromTitle}>
            <Icon name="file" size={18} /><span>{titleText}</span>
          </button>
        ) : title && <h3 className="pw-topic">{title}</h3>}
        {status && <span className={failed ? 't-caption pw-error' : 't-caption pw-source'} role={failed ? 'alert' : undefined}>{status}</span>}
      </div>}
      {(body || (expanded && sources.length > 0)) && <div className="pw-lines">
        {body && <span ref={summary} className={clamp ? 'pw-line pw-summary' : 'pw-line'}>{body}</span>}
        {expanded && sources.map(line => (
          <span key={line} className="t-caption pw-source pw-src">
            <span className="pw-src-tag">{tr('来源：')}</span>{sourceParts(sourceOrigin(line)).map((part, k) => part.url
              ? <a key={k} className="pw-src-a" href={part.url} target="_blank" rel="noopener noreferrer">{part.text}</a>
              : <span key={k}>{part.text}</span>)}
          </span>
        ))}
      </div>}
      {vf && <InlineVideo url={fileUrl(vf)} mtime={vf.mtime} title={displayTitle(vf.title) || titleText} onPlay={played} onDownload={() => download(c.httpUrl.bind(c), vf)} />}
      <div className="pw-actions">
        {!vf && it.button.label && r.review && (
          <button type="button" className="btn sm pw-primary" disabled={busy} aria-busy={busy} onClick={review}>{tr('查看最新内容')}</button>
        )}
        {!vf && it.button.label && !r.review && ( // 按钮的字全由模型写：没写就没有这个按钮（也没有兜底字）
          <button type="button" className="btn sm pw-primary" disabled={busy} aria-busy={busy} onClick={primary}>
            {it.button.action === 'open' && <Icon name="file" size={16} />}{r.button.label}
          </button>
        )}
        {it.dismiss?.label && it.status === 'new' && (
          <button type="button" className="btn ghost sm" disabled={busy} onClick={() => dismissLater(c, r, (res) => { if (res.item) onUpdate(res.item) })}>{r.dismiss}</button>
        )}
        {(sources.length > 0 || clipped || expanded) && <button type="button" className="pw-more" aria-expanded={expanded} onClick={toggleDetails}>
          {expanded ? tr('收起') : clipped ? tr('查看全文') : tr('详情')}<Icon name="expand" size={16} />
        </button>}
      </div>
    </div>
  )
}
