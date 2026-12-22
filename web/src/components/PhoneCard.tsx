// 手机任务卡（docs/design/phone-card.md；照 Mika capsule/CapsuleCardContent.kt 的任务卡片）：Familiar 替你操作手机时，聊天里一张卡说清它在干什么。
// 顶上标题（「美团 · 复购桶装水」）+ 状态 · 用时；左边后台屏小画面（点开放大），右边每步一句话（最近几步，可展开全部）；
// 下面按状态放要你做的事：等你选 → 问题 + 一键选项；等你批 → 嵌同一张审批卡；要你来 → 说清要你做什么 +「好了」；排队 → 前面是什么 + 三个按钮。
// 结束后收成一行结果，「查看过程」展开完整步骤。他在这件事里答过的问题、批过的审批卡进行中和结束后都留在卡上（点开看回原文）。规则在 lib/phoneCard。
// 小画面只在卡在视口里、页面没藏起来时取（phone.tasks.watch 续约，frame_ts 变了才 phone.tasks.frame 取图）；读不到画面时画 App 名占位和原因，
// 画面落后步骤时角上写「N 步前」而不是「实时」。
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Icon } from './Icon'
import { ApprovalCard, DecidedApprovalRow } from './ApprovalCard'
import { toast } from './ui'
import { useCore } from '../lib/core'
import { t as tr } from '../lib/i18n'
import { steerNote } from '../lib/steer'
import { useLayer } from '../lib/useLayer'
import type { Approval, Presentation } from '../lib/types'
import { aheadLine, approvalFor, decidedFor, ended, frameTag, mergeCard, stopAlreadyEnded, noFrameNote, optionIndex, previewAspect, resultLine, shownSteps, showsScreen, subLine, wantsFrames, nearBottom, STEP_LINES, STEPS_SHOWN, type PayKeep, type PhoneCardData, type PhoneStep } from '../lib/phoneCard'

const QUEUE_WAIT = '排队等' // Core phone_use.WAIT：按钮文字是 Core 那张选项卡上的原文，不经 t()
const WATCH_EVERY_MS = 8_000 // Core 一次续约管 phone_card.WATCH_S = 20 秒

export interface PhoneCardActions {
  approvals: Approval[]
  findCard: (pid: string) => Presentation | undefined
  /** 聊天那边这一轮还在回复：卡上的按钮先不响应（同选项卡片的 busy，cards-widgets §4.3） */
  busy?: boolean
  /** 这件事出过的选项卡（答过的留在卡上） */
  cardsOf?: (runId: string) => Presentation[]
  onOption: (pid: string, index: number, text: string) => Promise<void>
  onDecide: (a: Approval, decision: string, body?: string, scope?: string, keep?: PayKeep) => Promise<void>
  onLive?: (d: PhoneCardData) => void
}

/** 卡在不在眼前：进了视口、页面没藏起来（窗口没焦点也算看着） */
function useWatching(ref: React.RefObject<HTMLElement | null>) {
  const [seen, setSeen] = useState(false)
  const [shown, setShown] = useState(() => typeof document === 'undefined' || document.visibilityState === 'visible')
  useEffect(() => {
    const el = ref.current
    if (!el || typeof IntersectionObserver === 'undefined') { setSeen(true); return }
    const io = new IntersectionObserver((es) => setSeen(es.some((e) => e.isIntersecting)), { threshold: 0.2 })
    io.observe(el)
    return () => io.disconnect()
  }, [ref])
  useEffect(() => {
    const upd = () => setShown(document.visibilityState === 'visible')
    document.addEventListener('visibilitychange', upd)
    return () => document.removeEventListener('visibilitychange', upd)
  }, [])
  return [seen, shown] as const
}

function useNow(on: boolean) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    if (!on) return
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [on])
  return now
}

/** 后台屏小画面；没有画面时一块写着 App 名的占位，不留空 */
function MiniScreen({ d, img, onZoom }: { d: PhoneCardData; img: { ts: number; src: string } | null; onZoom: () => void }) {
  // 比例只由画面自己定（无帧用本机型比例）：宽固定、高 = 宽 / 比例，不随旁边步骤文字变高而被撑大
  const [nat, setNat] = useState<{ w: number; h: number } | null>(null)
  const ratio = nat && img ? previewAspect(nat.w, nat.h) : previewAspect(img ? d.frame_w : undefined, img ? d.frame_h : undefined)
  const style = { aspectRatio: String(ratio) }
  if (!img) return (
    <div className="ph-screen ph-screen-empty" style={style} aria-label={tr('手机画面暂时看不到')}>
      <Icon name="phone" size={22} />
      <span className="ph-screen-app">{d.app || tr('手机')}</span>
      <span className="ph-screen-note">{noFrameNote(d)}</span>
    </div>
  )
  return (
    <button className="ph-screen" style={style} onClick={onZoom} aria-label={tr('放大看手机画面')}>
      <img src={img.src} alt={tr('手机后台屏画面')} onLoad={(e) => setNat({ w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight })} />
      <span className="ph-screen-tag">{frameTag(d, img.ts)}</span>
    </button>
  )
}

/** 收着：最近 STEPS_SHOWN 步、每步最多 STEP_LINES 行，和小画面差不多高；展开：全部步骤在限高的框里滚（停在最新一步），卡不再跟着变长 */
function Steps({ d, all, onAll, onFold }: { d: PhoneCardData; all: boolean; onAll: () => void; onFold: () => void }) {
  const { list, hidden } = shownSteps(d, all)
  const scroll = useStickToNewest<HTMLOListElement>(all ? list.length : -1)
  // 不到 STEPS_SHOWN 步但某一步被截成两行：也要给个入口看全，不然那句话就看不到了
  const [clipped, setClipped] = useState(false)
  const box = scroll.ref
  useEffect(() => {
    const el = box.current
    if (all || !el) return
    const measure = () => setClipped([...el.querySelectorAll<HTMLElement>('.ph-step-text')].some((text) => text.scrollHeight > text.clientHeight + 1))
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [all, d.steps, box])
  if (!list.length) return <div className="ph-steps-empty">{tr('正在打开手机上的应用…')}</div>
  const live = d.state === 'working'
  const canFold = all && (d.steps.length > STEPS_SHOWN || clipped)
  return (
    <div className="ph-steps-wrap">
      {hidden > 0 && <button className="link-btn ph-more" aria-expanded={false} onClick={onAll}>{tr('前面还有 {0} 步', hidden)}</button>}
      <ol ref={scroll.ref} onScroll={scroll.onScroll} className={`ph-steps ${all ? 'ph-steps-scroll' : 'ph-steps-clamped'}`} style={{ '--ph-step-lines': STEP_LINES } as React.CSSProperties} tabIndex={all ? 0 : undefined}>
        {list.map((s, i) => {
          const cur = live && i === list.length - 1
          return <li key={`${s.n}-${i}`} className={[cur ? 'cur' : '', s.kind === 'steer' ? 'steer' : ''].filter(Boolean).join(' ')}><span className="ph-dot" aria-hidden /><span className="ph-step-text">{s.text}</span><SteerNote s={s} /></li>
        })}
      </ol>
      {!all && hidden === 0 && clipped && <button className="link-btn ph-more" aria-expanded={false} onClick={onAll}>{tr('展开')}</button>}
      {canFold && <button className="link-btn ph-more" aria-expanded onClick={onFold}>{tr('收起')}</button>}
    </div>
  )
}

/** 限高可滚的步骤框：打开时和来了新步骤时滚到最新一步，但他往上翻着看的时候不拽回去。count < 0 = 不在滚动态（收着），重新打开时回到最新一步 */
function useStickToNewest<T extends HTMLElement>(count: number) {
  const ref = useRef<T>(null)
  const stuck = useRef(true)
  const onScroll = (event: React.UIEvent<T>) => {
    const el = event.currentTarget
    stuck.current = nearBottom(el.scrollTop, el.clientHeight, el.scrollHeight)
  }
  useLayoutEffect(() => {
    const el = ref.current
    if (count < 0) { stuck.current = true; return }
    if (el && stuck.current) el.scrollTop = el.scrollHeight
  }, [count])
  return { ref, onScroll }
}

/** 一段可能很长的说明（问题、要你做什么、结果）：先最多三行，放不下才出「展开」（同 GoalBlurb） */
function ClampedText({ className, children }: { className: string; children: React.ReactNode }) {
  const textRef = useRef<HTMLDivElement>(null)
  const [open, setOpen] = useState(false)
  const [overflowing, setOverflowing] = useState(false)
  useEffect(() => {
    const el = textRef.current
    if (!el || open) return
    const measure = () => setOverflowing(el.scrollHeight > el.clientHeight + 1)
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [children, open])
  return (
    <div className="ph-clamp-wrap">
      <div ref={textRef} className={`${className} ${open ? '' : 'ph-clamped'}`}>{children}</div>
      {(overflowing || open) && <button className="link-btn ph-more" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? tr('收起') : tr('展开')}</button>}
    </div>
  )
}

/** 一排按钮：点的是 Core 给这件事出的选项卡（同一套 chat.option.select，Core 直接送回手机那一页）。
 *  这一轮还在回复（act.busy）时和选项卡片一样先置灰：这时点了 Core 只会把这句话排到下一轮，动作进不了这件任务 */
function Choices({ pid, options, act, primary }: { pid?: string | null; options: string[]; act: PhoneCardActions; primary?: string }) {
  const [sending, setSending] = useState<string | null>(null)
  const p = pid ? act.findCard(pid) : undefined
  const picked = (p?.state as any)?.selectedText as string | undefined
  if (!pid || !options.length) return null
  return (
    <div className="ph-choices" role="group">
      {options.map((o) => (
        <button key={o} className={`btn sm ${o === primary ? 'primary' : ''} ${picked === o ? 'sel' : ''}`} disabled={!!picked || !!sending || !!act.busy}
          onClick={() => { const i = optionIndex(p, o) || options.indexOf(o) + 1; setSending(o); act.onOption(pid, i, o).catch(() => toast(tr('没送出去，稍后再试'), { tone: 'bad' })).finally(() => setSending(null)) }}>
          {o}
        </button>
      ))}
    </div>
  )
}

function StateBlock({ d, act }: { d: PhoneCardData; act: PhoneCardActions }) {
  switch (d.state) {
    case 'choose':
      return <div className="ph-need"><ClampedText className="ph-need-text">{d.question}</ClampedText><Choices pid={d.option_card} options={d.options || []} act={act} /></div>
    case 'approve': {
      const a = approvalFor(d, act.approvals)
      if (!a) return <div className="ph-need"><div className="ph-need-text">{tr('停在「{0}」前，等你批准', d.label || tr('下单'))}</div></div>
      // 付款卡只列商品和总价；店铺、收货地址、送达时间（Core phone_pay.card_args 的 fields）在这里补上，四样一眼看全
      const facts = (a.card.fields || []).filter((f) => f.label && f.value)
      return (
        <div className="ph-approval">
          {facts.length > 0 && <dl className="ap-fields ph-facts">{facts.map((f) => <div key={f.label}><dt>{f.label}</dt><dd>{f.value}</dd></div>)}</dl>}
          <ApprovalCard a={a} onDecide={(dec, body, sc, keep) => act.onDecide(a, dec, body, sc, keep)} />
        </div>
      )
    }
    case 'hands_on':
      return (
        <div className="ph-need">
          <ClampedText className="ph-need-text warn">{tr('要你来：{0}', d.reason || tr('这一步要你自己在手机上做'))}</ClampedText>
          <div className="ph-need-note">{d.foreground ? tr('那一页已经放到手机屏幕上，做完点「好了」我接着做。') : tr('那一页没能挪到手机屏幕上：请在手机上自己打开那个 App 做这一步，做完点「好了」我接着做。')}{d.locked ? tr('手机锁着屏，解锁后就能看到。') : ''}</div>
          <Choices pid={d.option_card} options={d.card_options || []} act={act} primary={d.card_options?.[0]} />
        </div>
      )
    case 'queued':
      return (
        <div className="ph-need">
          <div className="ph-need-text">{aheadLine(d)}</div>
          {d.option_card && <Choices pid={d.option_card} options={d.card_options || []} act={act} primary={QUEUE_WAIT} />}
        </div>
      )
    default:
      return null
  }
}

/** 这件事里他定过的：答过的问题一行一句，批过的审批卡收成一行、点开是整张卡 */
function Decided({ d, act }: { d: PhoneCardData; act: PhoneCardActions }) {
  const { asked, approvals } = decidedFor(d.run_id, act.approvals, act.cardsOf?.(d.run_id) ?? [])
  if (!asked.length && !approvals.length) return null
  return (
    <div className="ph-decided" aria-label={tr('这件事里你定过的')}>
      {asked.map((q, i) => <div key={i} className="ph-asked"><span className="ph-asked-q">{q.prompt}</span><span className="pc-extra">{tr('你选了「{0}」', q.picked)}</span></div>)}
      {approvals.map((a) => <DecidedApprovalRow key={a.approval_id} a={a} />)}
    </div>
  )
}

export function PhoneCard({ data, act }: { data: PhoneCardData; act: PhoneCardActions }) {
  const c = useCore()
  const ref = useRef<HTMLDivElement>(null)
  const [seen, shown] = useWatching(ref)
  const [d, setD] = useState(data)
  useEffect(() => setD((prev) => mergeCard(prev, data)), [data])
  const [all, setAll] = useState(false)
  const [open, setOpen] = useState(false) // 结束后「查看过程」
  const [zoom, setZoom] = useState(false)
  const [img, setImg] = useState<{ ts: number; src: string } | null>(null)
  const done = ended(d)
  const now = useNow(!done && seen)
  const arrived = useRef(Date.now()) // 这份数据到手的时刻：用时 = Core 给的 elapsed_ms + 之后过的这段（一秒一跳）
  const arrivedD = useRef(d)
  if (arrivedD.current !== d) { arrivedD.current = d; arrived.current = Date.now() }
  const since = done ? 0 : Math.max(0, now - arrived.current)
  const watching = wantsFrames(d, seen, shown)
  const onLive = useRef(act.onLive)
  onLive.current = act.onLive

  // 看着的时候续约：Core 只在有人看时让手机传画面；回包顺带是卡此刻的样子（刷新后接上进行中的卡）
  useEffect(() => {
    if (!seen || !shown || done) return
    let stop = false
    const tick = () => c.request<{ phone?: PhoneCardData }>('phone.tasks.watch', { run_id: d.run_id })
      .then((r) => {
        if (stop || !r?.phone) return
        const live = r.phone
        setD((prev) => mergeCard(prev, live))
        onLive.current?.(live) // store 那边同样经 mergeCard，晚到的回包翻不回去
      }).catch(() => {})
    tick()
    const id = setInterval(tick, WATCH_EVERY_MS)
    return () => { stop = true; clearInterval(id) }
  }, [c, d.run_id, seen, shown, done])

  // frame_ts 变了、卡在眼前时才取图
  const fts = d.frame_ts || 0
  useEffect(() => {
    if (!watching || !fts || (img && img.ts >= fts)) return
    let stop = false
    c.request<{ frame_ts: number; jpeg_b64?: string }>('phone.tasks.frame', { run_id: d.run_id })
      .then((r) => { if (!stop && r?.jpeg_b64) setImg({ ts: r.frame_ts, src: 'data:image/jpeg;base64,' + r.jpeg_b64 }) }).catch(() => {})
    return () => { stop = true }
  }, [c, d.run_id, fts, watching, img])

  const stopTask = () => c.request('phone.tasks.stop', { run_id: d.run_id }).catch((e) => { if (!stopAlreadyEnded(e)) toast(tr('没停下来，稍后再试'), { tone: 'bad' }) })
  const live = !done && d.state !== 'stopping' && !(d.state === 'queued' && d.option_card) // 排队卡上有「不做了」，不再放「停止」

  if (done) return (
    <div ref={ref} className={`pcard sq phone-card ended ${d.state === 'done' ? 'ok' : 'bad'}`} data-run={d.run_id}>
      <div className="ph-line">
        <span className="ph-mark" aria-hidden><Icon name={d.state === 'done' ? 'check' : 'warn'} size={14} /></span>
        <span className="ph-line-main"><b>{d.title}</b><span className="ph-line-sub">{subLine(d, since)}</span></span>
        {d.steps.length > 0 && <button className="link-btn ph-toggle" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? tr('收起') : tr('查看过程')}</button>}
      </div>
      <ClampedText className="ph-result">{resultLine(d)}</ClampedText>
      <Decided d={d} act={act} />
      {open && <ol className="ph-steps ph-all ph-steps-scroll" tabIndex={0}>{d.steps.map((s, i) => <li key={`${s.n}-${i}`} className={s.kind === 'steer' ? 'steer' : undefined}><span className="ph-dot" aria-hidden /><span className="ph-step-text">{s.text}</span><SteerNote s={s} /></li>)}</ol>}
    </div>
  )

  return (
    <div ref={ref} className={`pcard sq phone-card st-${d.state}`} data-run={d.run_id}>
      <div className="ph-head">
        <span className="ph-icon" aria-hidden><Icon name="phone" size={16} /></span>
        <span className="ph-titles">
          <span className="ph-title">{d.title}</span>
          <span className={`ph-sub ${['choose', 'approve', 'hands_on'].includes(d.state) ? 'need' : ''}`}>{subLine(d, since)}</span>
        </span>
        {live && <button className="link-btn ph-stop" onClick={stopTask}>{tr('停止')}</button>}
      </div>
      {showsScreen(d) && (
        <div className="ph-body">
          <MiniScreen d={d} img={img} onZoom={() => setZoom(true)} />
          <div className="ph-main"><Steps d={d} all={all} onAll={() => setAll(true)} onFold={() => setAll(false)} /></div>
        </div>
      )}
      <StateBlock d={d} act={act} />
      <Decided d={d} act={act} />
      {zoom && img && <ZoomView src={img.src} steps={d.steps} onClose={() => setZoom(false)} />}
    </div>
  )
}

/** 放大看画面：画面按自己的比例（横屏也照实）+ 全部步骤（跟着新步骤走，往上翻着时不拽回）。
 *  挂到 body：聊天的 .thread 带 mask-image，fixed 的放大层留在里面会被裁（同 ChatMedia ImageViewer）。Esc 归唯一的浮层栈、关闭钮、点画面外都关；焦点进来、关了回到原处 */
function ZoomView({ src, steps, onClose }: { src: string; steps: PhoneStep[]; onClose: () => void }) {
  const layer = useRef<HTMLDivElement>(null)
  // 入栈（kind: viewer）：Esc 只关栈顶这一层，切页按默认 routePolicy='close-on-route' 自动关；
  // 原来自己注册 window capture 的 Esc 监听就是 F-02（一次 Esc 关两层）的根因，已删。返回的 zIndex 给 .ph-zoom
  const zIndex = useLayer(true, { kind: 'viewer', onClose: () => onClose() })
  const scroll = useStickToNewest<HTMLOListElement>(steps.length)
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null
    layer.current?.querySelector<HTMLElement>('.ph-zoom-close')?.focus()
    // 这里只剩 Tab 焦点圈定（方向键 / Esc 都不归本地处理）
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Tab' || !layer.current) return
      const focusable = [...layer.current.querySelectorAll<HTMLElement>('button,[tabindex]:not([tabindex="-1"])')]
      if (!focusable.length) return
      const first = focusable[0], last = focusable[focusable.length - 1]
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus() }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus() }
    }
    window.addEventListener('keydown', onKey, true)
    return () => { window.removeEventListener('keydown', onKey, true); previous?.focus?.() }
  }, [])
  return createPortal(
    <div ref={layer} className="ph-zoom" role="dialog" aria-modal="true" aria-label={tr('手机画面')} style={{ zIndex: zIndex || undefined }} onClick={(event) => { if (event.target === event.currentTarget) onClose() }}>
      <button className="icon-btn ph-zoom-close" onClick={onClose} aria-label={tr('关闭')} title={tr('关闭')}><Icon name="close" /></button>
      <div className="ph-zoom-body" onClick={(event) => { if (event.target === event.currentTarget) onClose() }}>
        <img src={src} alt={tr('手机后台屏画面')} onClick={onClose} />
        {steps.length > 0 && (
          <ol ref={scroll.ref} onScroll={scroll.onScroll} className="ph-zoom-steps" tabIndex={0} aria-label={tr('全部步骤')}>
            {steps.map((s, i) => <li key={`${s.n}-${i}`} className={s.kind === 'steer' ? 'steer' : undefined}>{s.text}<SteerNote s={s} /></li>)}
          </ol>
        )}
      </div>
      <span className="ph-zoom-hint">{tr('点一下回到聊天')}</span>
    </div>,
    document.body,
  )
}

/** 聊天里转给这件任务的话（kind=steer）后面的小字：送没送到，由端按状态写（lib/steer.ts） */
function SteerNote({ s }: { s: PhoneStep }) {
  const note = s.kind === 'steer' && s.state ? steerNote({ target: { kind: 'phone', id: '' }, state: s.state }) : null
  return note ? <span className="ph-steer-state t-caption"> · {note}</span> : null
}
