// 通用小组件：toast、对话框、空状态
import { Fragment, useEffect, useId, useLayoutEffect, useRef, useState, useSyncExternalStore, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { Icon } from './Icon'
import { t } from '../lib/i18n'
import { userMessage } from '../lib/errors'
import { useCanHover } from '../lib/hover'
import { SoulAvatar } from './soul/SoulAvatar'
import { useModulesKnown } from '../lib/modules'
import { isDevMode } from '../lib/devMode'
import { LOAD, type LoadPhase } from '../lib/loadGuard'
import { go } from '../lib/core'
import { onRouteChange } from '../lib/router'
import { createToastClock } from '../lib/toastClock'
import { useLayer } from '../lib/useLayer'
import { layerManager } from '../lib/layerManager'
import './overlays.css'

type ToastItem = { id: number; text: string; tone?: 'ok' | 'bad'; action?: { label: string; run: () => void }; ms: number; onClose?: (acted: boolean) => void }
let toasts: ToastItem[] = []
const tsubs = new Set<() => void>()
// 没有操作的提示条自己那一个消失定时器：同一句话再来一次要重置它（只 Date.now()+Math.random() 的 id 新开一条，就成三条一样的红条）
const plainTimers = new Map<number, number>()
const tset = (l: ToastItem[]) => {
  for (const x of toasts) if (!l.includes(x)) {
    const h = plainTimers.get(x.id) // 到点、被新的挤掉、外部关掉：都算没点操作
    if (h != null) { clearTimeout(h); plainTimers.delete(x.id) }
    clock.remove(x.id); x.onClose?.(false)
  }
  toasts = l; tsubs.forEach((f) => f())
}
// 带操作的提示条：悬停 / 焦点在里面 / 窗口不在前台时暂停倒计时（lib/toastClock）
const clock = createToastClock((id) => dismissToast(id), () => tset([...toasts]),
  { set: (f, ms) => setTimeout(f, ms) as unknown as number, clear: (h) => clearTimeout(h), now: () => Date.now() })
const isAway = () => typeof document !== 'undefined' && (document.visibilityState === 'hidden' || (typeof document.hasFocus === 'function' && !document.hasFocus()))
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function' && typeof document !== 'undefined') {
  const away = () => clock.setAway(isAway())
  window.addEventListener('blur', away); window.addEventListener('focus', away); document.addEventListener?.('visibilitychange', away)
}
export function dismissToast(id: number) { tset(toasts.filter((t) => t.id !== id)) }
export const currentToasts = (): readonly ToastItem[] => toasts
/** 清掉所有临时提示条（保留带操作按钮的，比如「撤销」）：路由切换、弹层打开、模型恢复成功时用，
 *  避免旧的红色报错条跟着用户跨页 / 压在 QuotaPanel 这类底部弹层上。 */
export function clearStatusToasts() {
  const keep = toasts.filter((t) => !!t.action)
  if (keep.length !== toasts.length) tset(keep)
}
/** 只清红色报错条（保留成功回执和可撤销提示）：模型已就绪 / 新一操作成功时用。 */
export function clearErrorToasts() {
  const keep = toasts.filter((t) => t.tone !== 'bad' || !!t.action)
  if (keep.length !== toasts.length) tset(keep)
}
export function clearAllToasts() {
  if (toasts.length) tset([])
}
// 路由切换后旧页面的状态 / 错误提示条不再保留；可撤销提示条留给用户点「撤销」。
onRouteChange(() => { clearStatusToasts() })
/** 没有操作的提示条：给它挂一个消失定时器；同一条又被说一次就从头计时（旧的先撤掉，否则它会把新的这条提前关掉） */
function armPlain(id: number, ms: number) {
  const old = plainTimers.get(id)
  if (old != null) clearTimeout(old)
  plainTimers.set(id, setTimeout(() => { plainTimers.delete(id); dismissToast(id) }, ms) as unknown as number)
}
/** toast('文字') 或 toast('已忽略', { action: { label: '撤销', run }, ms: 5000 })；返回 id。onClose(acted)：提示条没了时调一次，acted = 点了操作 */
export function toast(text: string, o: { tone?: 'ok' | 'bad'; action?: ToastItem['action']; ms?: number; onClose?: ToastItem['onClose'] } = {}) {
  const ms = o.ms ?? (o.action ? 5000 : 2600)
  // 同一句话、同一个语气已经在板上（连点三次「保存」）：不追加第三条，只把这一条重新计时
  // 带操作的提示条不去重：每一条背后是不同的操作（撤销 A / 撤销 B），合成一条就撤错了
  const same = o.action ? undefined : toasts.find((x) => x.text === text && (x.tone ?? '') === (o.tone ?? ''))
  if (same) {
    same.ms = ms
    tset([...toasts])
    armPlain(same.id, ms)
    return same.id
  }
  const id = Date.now() + Math.random()
  tset([...toasts.slice(-3), { id, text, tone: o.tone, action: o.action, ms, onClose: o.onClose }])
  if (o.action) { clock.setAway(isAway()); clock.add(id, ms) } else armPlain(id, ms)
  return id
}
/** 点提示条上的操作：执行、回 onClose(true)、关掉 */
export function runToastAction(id: number) {
  const x = toasts.find((t) => t.id === id)
  if (!x?.action) return
  const close = x.onClose
  x.onClose = undefined
  x.action.run(); close?.(true); dismissToast(id)
}
export function Toasts() {
  const list = useSyncExternalStore((f) => { tsubs.add(f); return () => { tsubs.delete(f) } }, () => toasts)
  return (
    <div className="toast-pane" role="status" aria-live="polite">
      {list.map((t) => (
        <div key={t.id} className={`toast ${t.tone ?? ''}${t.action && clock.paused(t.id) ? ' paused' : ''}`} style={{ ['--ms' as any]: t.ms + 'ms' }}
          onMouseEnter={() => clock.hold(t.id, 'hover', true)} onMouseLeave={() => clock.hold(t.id, 'hover', false)}
          onFocus={() => clock.hold(t.id, 'focus', true)} onBlur={() => clock.hold(t.id, 'focus', false)}>
          {t.tone === 'bad' && <Icon name="warn" size={16} />}{t.tone === 'ok' && <Icon name="check" size={16} />}
          <span>{t.text}</span>
          {t.action && <button className="toast-act" onClick={() => runToastAction(t.id)}>{t.action.label}</button>}
          {t.action && <i className="toast-timer" aria-hidden="true" />}
        </div>
      ))}
    </div>
  )
}

/** 弹层：入栈到唯一 LayerManager（spec §2.4），Esc / 遮罩 / 路由切换一律收敛到同一个 onClose；本组件只管焦点进出与 Tab 圈在内部 */
/** actions：标题栏右侧额外按钮（如灵感弹层的搜索）；variant 自行决定标题栏排法 */
export function Dialog({ title, onClose, children, wide, side, variant, actions }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean; side?: boolean; variant?: string; actions?: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null)
  const closeLabel = useCanHover() ? t('关闭（Esc）') : t('关闭') // 触屏没有 Esc 键
  const id = useId()
  // 弹层打开时收起底层页面的临时状态 / 错误提示条，别让旧 toast 压在弹层底部（如运行中心的 QuotaPanel）上。
  useEffect(() => { clearStatusToasts() }, [])
  // React 子控件的 autoFocus 会先于父组件的 layout effect 执行，需在挂载前记住入口。
  const [opener] = useState(() => typeof document === 'undefined' ? null : document.activeElement as HTMLElement | null)
  const z = useLayer(true, {
    id, kind: 'dialog', onClose,
    // 忙碌中的确认框可以拒绝关闭。由卸载时的清理出栈，避免 Esc 使仍显示的弹窗丢失层级。
    beforeClose: () => { onClose(); return false },
  })
  const top = () => layerManager.getStackSnapshot().at(-1)?.id === id
  useLayoutEffect(() => {
    const el = ref.current!
    const controls = () => [...el.querySelectorAll<HTMLElement>('button,a[href],input,textarea,select,iframe,summary,[tabindex],[contenteditable="true"]')]
      .filter(n => n.tabIndex >= 0 && !n.matches(':disabled') && !n.closest('[inert],[aria-hidden="true"]') && n.getClientRects().length && getComputedStyle(n).visibility === 'visible')
    if (!el.contains(document.activeElement)) {
      const f = controls()
      const initial = f.find(n => n.matches('[data-autofocus],[autofocus]')) ?? f.find(n => n.matches('textarea,input')) ?? f[0] ?? el
      // 关闭键排在首位时先聚焦弹窗，首次 Tab 再进入关闭键。
      ;(initial.classList.contains('dialog-close') ? el : initial).focus()
    }
    const key = (e: KeyboardEvent) => {
      if (e.key !== 'Tab' || !top()) return
      const f = controls(), active = document.activeElement
      if (!el.contains(active) || active === el || !f.length || active === (e.shiftKey ? f[0] : f.at(-1))) {
        e.preventDefault()
        ;((e.shiftKey ? f.at(-1) : f[0]) ?? el).focus()
      }
    }
    window.addEventListener('keydown', key, true)
    return () => {
      window.removeEventListener('keydown', key, true)
      if (opener?.isConnected && (el.contains(document.activeElement) || document.activeElement === document.body)) opener.focus({ preventScroll: true })
    }
  }, [id, opener])
  const overlay = (
    <div className={`overlay dialog-overlay ${side ? 'side' : ''} ${variant ?? ''}`} style={{ zIndex: z || undefined }}
      onMouseDown={(e) => { if (e.button === 0 && e.target === e.currentTarget && top()) { e.preventDefault(); onClose() } }}>
      <div ref={ref} className={`dialog sq ${wide ? 'wide' : ''} ${side ? 'side' : ''} ${variant ?? ''}`} role="dialog" aria-modal="true" aria-label={title} tabIndex={-1}>
        <div className="row dialog-head">
          <h2 className="grow" style={{ margin: 0 }}>{title}</h2>
          {actions}
          <button type="button" className="icon-btn dialog-close" onClick={onClose} aria-label={closeLabel} title={closeLabel}><Icon name="close" /></button>
        </div>
        {children}
      </div>
    </div>
  )
  return typeof document !== 'undefined' && document.body ? createPortal(overlay, document.body) : overlay
}

/** 空态（onboarding-empty §6.1）：照 Muse 一行居左灰字；可选标题；最多一个动作放说明下方。icon 参数保留但不渲染 */
export function Empty({ text, children, title }: { icon?: string; text: string; children?: ReactNode; title?: string }) {
  return (
    <div className="empty">
      {title && <div className="t-card-title">{title}</div>}
      <div className="t-body empty-text">{text}</div>
      {children && <div className="empty-act">{children}</div>}
    </div>
  )
}

/** 单选行左侧的标记（styles.css .radio-mark）：未选空心圆，选中 accent 圆环 + 圆点；行本身是 role="radio" + aria-checked。
 *  原生 <input type="radio"> 直接加 className="radio-mark"，选中态认 :checked。 */
export function RadioMark({ on }: { on: boolean }) {
  return <span className={`radio-mark${on ? ' on' : ''}`} aria-hidden="true" />
}

/** 模块关着时「去打开」去哪（CORE-271）：已开开发者模式直达「关于 › 开发者选项」；
 *  没开就先去「关于」——开发者选项要先在那连点版本号 7 次才出现（pages/Settings.tsx 的 About），直接送进去是死链。
 *  判开关复用 lib/devMode（localStorage 的 pam.dev），不另造键。 */
export function moduleOffTarget(): { p: 'developer' | 'about' } {
  return { p: isDevMode() ? 'developer' : 'about' }
}

/** 深链 / 旧路由进了关着的功能模块（docs/design/modules.md）：同空态，一行说明，不报错。
 *  功能开关在 设置 › 关于 › 开发者选项 ›「功能模块」（D7：管理页下线后回到开发者选项） */
export function ModuleOff() {
  // 模块表还不知道（无缓存、服务端没回）：默认关的模块深链先显示加载中，不先说「已关闭」再出内容
  if (!useModulesKnown()) return <LoadingPage />
  const dev = isDevMode()
  return (
    <div className="page-inner">
      <Empty
        title={t('此功能已关闭')}
        text={dev ? t('可以在「关于 › 开发者选项」的「功能模块」里打开。') : t('可以在「关于 › 开发者选项」的「功能模块」里打开。开发者选项要先在「设置 › 关于」连点版本号 7 次才会出现。')}
      >
        <button className="btn sm" onClick={() => go('settings', moduleOffTarget())}>{dev ? t('去打开') : t('去关于页')}</button>
      </Empty>
    </div>
  )
}

/** 整页 / 整个内容区的状态（三端统一规范，onboarding-empty §8、chat-status S10）：水平+垂直居中，内容列 ≤320 居中。
 *  形象 72（soul 形象 idle 的脸）→16→标题 card-title→4→说明 body 次要色→16→Secondary 按钮（36 高、最小宽 96）。
 *  connecting：形象下三点脉冲，role=status；stuck / offline / error：形象 opacity .6、无三点，role=alert。
 *  过场：先等 graceMs（默认 300）宽限，期间卸载就什么都不显示；出现 opacity+scale .95→1 / 300ms ease-out；kind/标题变了内容 150ms crossfade。
 *  leaving：外层淡出 300ms ease-in（main.tsx 连接遮罩退场用）。减弱动态时只做 opacity（styles.css .page-state 段）。
 *  fill：'screen' 占满视口（首次连接、设备移除、登录确认），'area' 占满所在内容区（页面级没加载出来） */
export type PageStateKind = 'connecting' | 'stuck' | 'offline' | 'error' | 'info'
export function PageState({ kind, title, text, action, onAction, actionBusy, graceMs = 300, leaving, fill = 'area', alert, children }: {
  /** alert：info 态也按 role=alert 念（设备被移除这类要马上知道的） */
  alert?: boolean
  kind: PageStateKind; title: string; text?: string; action?: string; onAction?: () => void; actionBusy?: boolean
  graceMs?: number; leaving?: boolean; fill?: 'screen' | 'area'; children?: ReactNode
}) {
  const [shown, setShown] = useState(graceMs <= 0)
  useEffect(() => { if (shown) return; const h = setTimeout(() => setShown(true), graceMs); return () => clearTimeout(h) }, [])
  if (!shown) return null
  const busy = kind === 'connecting'
  const dim = kind === 'stuck' || kind === 'offline' || kind === 'error'
  const polite = !alert && (busy || kind === 'info')
  return (
    <div className={`page-state ${fill}${leaving ? ' out' : ''}`} role={polite ? 'status' : 'alert'} aria-live={polite ? 'polite' : 'assertive'}>
      <div className="page-state-col" key={`${kind}|${title}`}>
        <span className={`page-state-fig${dim ? ' dim' : ''}`} aria-hidden="true"><SoulAvatar size={72} idle={busy} /></span>
        {busy && <span className="dots page-state-dots" aria-hidden="true"><span /><span /><span /></span>}
        <div className="t-card-title page-state-title">{title}</div>
        {text && <div className="t-body page-state-text">{text}</div>}
        {children}
        {action && onAction && <button className="btn page-state-btn" disabled={actionBusy} onClick={onAction}>{action}</button>}
      </div>
    </div>
  )
}

/** navigator.onLine：没联网时整页态 / 连接条显示「没有联网」（§8.1 S4） */
export function useOffline() {
  return useSyncExternalStore((f) => { window.addEventListener('online', f); window.addEventListener('offline', f); return () => { window.removeEventListener('online', f); window.removeEventListener('offline', f) } }, () => !navigator.onLine, () => false)
}

/** 页面级加载占位（懒加载页面、模块表没到）：和 PageState connecting 一样，但等超过 LOAD.slowMs 说「网络有点慢」，超过 LOAD.failMs 换成「没加载出来 + 重试」。
 *  重试 = 整页刷新（登录状态存在本机，刷新后回到同一页；懒加载的脚本卡住时重新请求只有刷新管用，同 AppErrorBoundary） */
export function LoadingPage() {
  const [phase, setPhase] = useState<LoadPhase>('loading')
  useEffect(() => {
    const a = setTimeout(() => setPhase('slow'), LOAD.slowMs)
    const b = setTimeout(() => setPhase('failed'), LOAD.failMs)
    return () => { clearTimeout(a); clearTimeout(b) }
  }, [])
  if (phase === 'failed') return <PageState kind="error" graceMs={0} title={t('没加载出来')} text={t('网络可能不通，或者连接太慢。')} action={t('重试@@加载')} onAction={() => location.reload()} />
  return <PageState kind="connecting" title={t('加载中…')} text={phase === 'slow' ? t('网络有点慢，还在加载。') : undefined} />
}

/** 统一错误态：「没加载出来」+ 用户文案（不接收 Core 原文，调用方用 userError / q.error）+ 重试。
 *  page：整个内容区都没加载出来时用整页居中态（PageState），分区内 / 列表内的保持居左（onboarding-empty §6.1） */
export function ErrorState({ text, onRetry, page, compact }: { text?: string; onRetry?: () => void; page?: boolean; compact?: boolean }) {
  if (page) return <PageState kind="error" title={t('没加载出来')} text={text || t('出了点问题，再试一次。')} action={onRetry && t('重试@@加载')} onAction={onRetry} />
  // 页面里的一个小节：一行说明 + 重试，不再起一个比小节标题还大的标题
  if (compact) return (
    <div className="err-inline sq" role="alert">
      <span className="t-body grow">{text || t('这部分没加载出来。')}</span>
      {onRetry && <button className="btn sm" onClick={onRetry}>{t('重试@@加载')}</button>}
    </div>
  )
  return (
    <div className="empty" role="alert">
      <div className="t-card-title">{t('没加载出来')}</div>
      <div className="t-body empty-text">{text || t('出了点问题，再试一次。')}</div>
      {onRetry && <div className="empty-act"><button className="btn sm" onClick={onRetry}>{t('重试@@加载')}</button></div>}
    </div>
  )
}

/** 失败原因的原始报错：收在「查看详情」里（分类原因 + 下一步在上面一行，这里只给要把内容发给我们时用） */
export function FailDetails({ detail }: { detail?: string | null }) {
  if (!detail) return null
  return (
    <details className="t-caption" style={{ color: 'var(--text-secondary)' }}>
      <summary style={{ cursor: 'pointer' }}>{t('查看详情')}</summary>
      <pre style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-all', margin: '4px 0 0' }}>{detail}</pre>
    </details>
  )
}

/** 行内加载：三点放内容栏左边缘（页面级加载用 Skeleton） */
export function Loading({ label = t('正在加载') }: { label?: string }) {
  return <div className="loading-inline" role="status"><span className="dots" aria-hidden="true"><span /><span /><span /></span><span className="sr-only">{label}</span></div>
}

/** 判登录态前的中性占位（线上冒烟 B6：未登录刷新先闪出聊天首屏「晚上好 / 正在连接…」再切登录页）：和 web/index.html 的首屏占位同一组 .boot-hold 样式（样式在 index.html 里内联），
 *  所以从白屏到占位到登录页看起来是一件事。没有任何聊天内容、没有输入框 */
export function BootHold() {
  return <div className="boot-hold" role="status" aria-label="Familiar"><img src="./mili/logo.svg" width="148" height="32" alt="Familiar" /><span aria-hidden="true"><i /><i /><i /></span></div>
}

/** 骨架屏：n 张卡，每张几行灰条 */
export function Skeleton({ n = 3, lines = 3, grid }: { n?: number; lines?: number; grid?: string }) {
  return (
    <div className={grid ?? 'stack'} aria-hidden="true">
      {Array.from({ length: n }, (_, i) => (
        <div key={i} className="card sq skel-card" style={{ animationDelay: i * 60 + 'ms' }}>
          <i className="skel" style={{ width: '30%' }} /><i className="skel h" style={{ width: '80%' }} />
          {Array.from({ length: lines }, (_, j) => <i key={j} className="skel" style={{ width: `${90 - j * 15}%` }} />)}
        </div>
      ))}
    </div>
  )
}

/** 下拉菜单：按钮触发，↑↓ 选、Enter 执行、Esc 关（Esc 由 LayerManager 分发，本组件只注册入栈）。checked 有值时是可勾选项（radio 为单选组里的一项），sep 在该项上方画分隔线，heading 在该项上方加一行小标题 */
export type MenuItem = { label: string; onSelect: () => void; danger?: boolean; hint?: string; checked?: boolean; radio?: boolean; sep?: boolean; heading?: string }
export function Menu({ label, icon = 'more', items, btnClass = 'icon-btn', text, open: openProp, onOpenChange, at, fixed, above }: {
  label: string; icon?: string; btnClass?: string; text?: string
  items: (MenuItem | null | false | undefined)[]
  /** 受控打开（右键行打开同一菜单用）；不传则自己管 */
  open?: boolean; onOpenChange?: (open: boolean) => void
  /** 右键打开时的鼠标位置（视口坐标）：菜单挂到 body 上、从这一点弹出并收在视口内；不传则按按钮位置定位 */
  at?: { x: number; y: number } | null
  /** 外层容器滚动时关闭，适用于旁聊行等可滚动列表；默认随按钮移动 */
  fixed?: boolean
  /** 向上翻转时的基准线（视口 Y，返回 null 表示没有）：菜单底边不越过这条线。
   *  输入框里的入口传所在 .composer 上沿，翻上去只落在输入框上方，不压住编辑区和操作行 */
  above?: () => number | null
}) {
  const canHover = useCanHover() // 触屏不加 title 悬停提示（A:shell SH-10）
  const [openSelf, setOpenSelf] = useState(false)
  const list = items.filter(Boolean) as MenuItem[]
  const open = (openProp ?? openSelf) && list.length > 0
  const setOpen = (v: boolean) => { if (openProp === undefined) setOpenSelf(v); onOpenChange?.(v) }
  const [i, setI] = useState(0)
  const trigger = useRef<HTMLButtonElement>(null)
  const pop = useRef<HTMLDivElement>(null)
  // 基准线随渲染变化（composer 高度、滚动位置），place() 每次现取，不进 effect 依赖
  const aboveRef = useRef(above)
  aboveRef.current = above
  const id = useId()
  const checkable = list.some((it) => it.checked !== undefined)
  const close = () => { trigger.current?.focus({ preventScroll: true }); setOpen(false) }
  const z = useLayer(open, { id, kind: 'popover', onClose: reason => reason === 'esc' ? close() : setOpen(false) })
  // 所有菜单都挂在 body，避免被滚动区、圆角和工具栏的层叠上下文裁切。
  useLayoutEffect(() => {
    const el = pop.current, button = trigger.current
    if (!open || !el || !button) { setI(0); return }
    const place = () => {
      const b = button.getBoundingClientRect(), m = 8
      const x = at?.x ?? b.right - el.offsetWidth
      let y = at?.y ?? b.bottom + 4
      if (y + el.offsetHeight + m > innerHeight) {
        const line = aboveRef.current?.()
        // 翻转基准：调用方给的线（如输入框整体上沿）> trigger 上沿
        y = (at?.y ?? (typeof line === 'number' && Number.isFinite(line) ? line : b.top - 4)) - el.offsetHeight
      }
      el.style.left = Math.max(m, Math.min(x, innerWidth - el.offsetWidth - m)) + 'px'
      el.style.top = Math.max(m, Math.min(y, innerHeight - el.offsetHeight - m)) + 'px'
    }
    place()
    const outside = (e: PointerEvent) => {
      if (button.contains(e.target as Node) || el.contains(e.target as Node) || layerManager.getStackSnapshot().at(-1)?.id !== id) return
      // 菜单先收到 pointerdown。阻止同一次操作产生的 mousedown 再把底下的弹窗关掉。
      if (e.target instanceof Element && e.target.matches('.dialog-overlay')) { e.preventDefault(); close() }
      else setOpen(false)
    }
    const scroll = (e: Event) => { if (!el.contains(e.target as Node)) { if (fixed || at) setOpen(false); else place() } }
    document.addEventListener('pointerdown', outside, true)
    window.addEventListener('scroll', scroll, true)
    window.addEventListener('resize', place)
    return () => {
      document.removeEventListener('pointerdown', outside, true)
      window.removeEventListener('scroll', scroll, true)
      window.removeEventListener('resize', place)
    }
  }, [open, at, fixed, list.length, id])
  useLayoutEffect(() => {
    if (!open) return
    if (i >= list.length) { setI(list.length - 1); return }
    pop.current?.querySelectorAll<HTMLElement>('[role^=menuitem]')[i]?.focus()
  }, [open, i, list.length])
  const key = (e: React.KeyboardEvent) => {
    if (!open) return
    if (e.key === 'ArrowDown') setI((i + 1) % list.length)
    else if (e.key === 'ArrowUp') setI((i - 1 + list.length) % list.length)
    else if (e.key === 'Home') setI(0)
    else if (e.key === 'End') setI(list.length - 1)
    else if (e.key === 'Tab') {
      // 此次 Tab 捕获阶段菜单仍在栈顶，父弹窗尚未接管焦点循环。
      if (trigger.current?.closest('[aria-modal="true"]')) e.preventDefault()
      close(); return
    }
    else return
    e.preventDefault(); e.stopPropagation()
  }
  const menu = (
    <div ref={pop} id={id} className="menu sq at" role="menu" aria-label={label} style={{ zIndex: z || undefined }}>
      {list.map((it, k) => (
        <Fragment key={k}>
          {it.sep && <div className="menu-sep" role="separator" />}
          {it.heading && <div className="menu-heading t-caption" role="presentation">{it.heading}</div>}
          <button type="button" role={it.checked === undefined ? 'menuitem' : it.radio ? 'menuitemradio' : 'menuitemcheckbox'} aria-checked={it.checked}
            tabIndex={k === i ? 0 : -1} className={`${it.danger ? 'danger' : ''} ${it.radio ? 'menu-indent' : ''}`} onMouseEnter={() => setI(k)}
            onClick={() => { close(); it.onSelect() }}>
            <span className="grow"><span className="menu-label">{it.label}</span>{it.hint && it.hint !== it.label && <span className="t-caption menu-hint">{it.hint}</span>}</span>
            {checkable && <span className="menu-check" aria-hidden="true">{it.checked && <Icon name="check" size={16} />}</span>}
          </button>
        </Fragment>
      ))}
    </div>
  )
  return (
    <div className="menu-wrap" onKeyDown={key}>
      <button ref={trigger} type="button" className={btnClass} disabled={!list.length} aria-haspopup="menu" aria-expanded={open} aria-controls={open ? id : undefined} aria-label={label} title={canHover ? label : undefined}
        onClick={() => setOpen(!open)} onKeyDown={(e) => {
          if (!open && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
            e.preventDefault(); e.stopPropagation(); setI(e.key === 'ArrowUp' ? list.length - 1 : 0); setOpen(true)
          }
        }}>
        <Icon name={icon} size={text ? 16 : undefined} />{text}
      </button>
      {open && (typeof document !== 'undefined' && document.body ? createPortal(menu, document.body) : menu)}
    </div>
  )
}

export const reducedMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches

/** 路由立即更新，连续点击时不排队等待浏览器截图或入场动画。 */
export function transition(f: () => void) { f() }

/** 动作按钮：执行中禁用，失败 toast */
export function useAction() {
  const [busy, setBusy] = useState<string | null>(null)
  const run = async (key: string, f: () => Promise<unknown>, ok?: string) => {
    setBusy(key)
    try { await f(); if (ok) toast(ok, { tone: 'ok' }) } catch (e) { toast(userMessage(e), { tone: 'bad' }) } finally { setBusy(null) }
  }
  return { busy, run }
}

/** 开关：全应用唯一的实现（role=switch，样式 .switch）。设置各页、模块卡、技能、设备、数据源都用它，别再写内联 button.switch */
export function Switch({ on, label, disabled, onChange }: { on: boolean; label: string; disabled?: boolean; onChange: (v: boolean) => void }) {
  return (
    <button type="button" role="switch" aria-checked={on} aria-label={label} title={label} disabled={disabled}
      className={`switch ${on ? 'on' : ''}`} onClick={(e) => { e.stopPropagation(); onChange(!on) }}><span className="switch-knob" aria-hidden="true" /></button>
  )
}
