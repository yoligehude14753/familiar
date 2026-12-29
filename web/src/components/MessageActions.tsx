// 消息操作入口（B:react-ui RU-W1–W4 RU-M3 RU-M4）：气泡旁边只有一条栏、里面只有一个「⋯」（更多选项）——桌面和触屏都一样，
// 心情 / 回复 / 复制都在这个菜单里，不再外露 ☺ / ↩；卡自己带恒显「…」（framed）时整条栏不画（D7）；
// 右键 / ContextMenu 键 / Shift+F10 菜单，触屏长按 700ms 开同一份（压暗只露气泡可见部分，心情胶囊贴在上方、菜单卡贴在下方，
// 放不下时两者叠在同一侧，互不覆盖，FocusPops）。菜单里 心情 / 回复 / 复制（Familiar 的）、回复 / 复制（用户的），
// 最后一项「删除」（msg-delete，红字）→ 确认弹层；悬停栏不放删除
import { createContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { t } from '../lib/i18n'
import { COLLISION_PAD, COMPACT_ENTER, COMPACT_EXIT, LONG_PRESS_MOVE_PX, LONG_PRESS_MS, copyPlain, menuTime, nextReaction } from '../lib/reactions'
import { md } from '../lib/format'
import { copyNow } from '../lib/clipboard'
import { Icon } from './Icon'
import { FullPicker, QuickReactions } from './ReactionPicker'
import { Dialog, toast } from './ui'
import { DoingLine } from './SessionActions'
import { CardMenuCtx, muteDoneNote, useMenuRunner } from './cardMenuUi'
import { deleteText, type CardMenuItem } from '../lib/cardMenu'
import { errorText } from '../lib/errors'
import { useLayer } from '../lib/useLayer'

/** 聊天区是否窄屏：≤480 进、≥496 出（回滞，Muse B7） */
export const CompactCtx = createContext(false)
export function useCompact(ref: React.RefObject<HTMLElement | null>) {
  const [c, setC] = useState(false)
  useEffect(() => {
    const el = ref.current; if (!el || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(([e]) => { const w = e.contentRect.width; setC((v) => (v ? w < COMPACT_EXIT : w <= COMPACT_ENTER)) })
    ro.observe(el); return () => ro.disconnect()
  }, [ref])
  return c
}

/** 复制（RU-C1）：Familiar 的去 markdown 记号 + 额外写 text/html；用户的复制原文。成功「已复制到剪贴板」，失败「未能复制到剪贴板」。
 *  走 lib/clipboard（同步 execCommand 优先，macOS App 连局域网 http Core 时也能复制，MC-01） */
export async function copyMessage(text: string, rich: boolean): Promise<boolean> {
  const plain = rich ? copyPlain(text) : text
  try { await copyNow(plain, rich ? md(text) : undefined); toast(t('已复制到剪贴板')); return true }
  catch { toast(t('未能复制到剪贴板'), { tone: 'bad' }); return false }
}

export interface MsgActs {
  role: 'user' | 'assistant'
  time: string | number
  canReact: boolean; canReply: boolean; canCopy: boolean
  reaction: string | null
  onReact: (emoji: string | null) => void
  onReply: () => void
  onCopy: () => Promise<boolean>
  canDelete?: boolean // 只管「这条文字消息」能不能删（lib/reactions canDeleteMsg）；卡上的删除 / 不再提醒不在这里，由 Core 的 menu 给（下面 menu）
  onDelete?: () => Promise<void>
  deletePreview?: () => Promise<string[]> // 删除确认里「还在做：…」那一行
  name?: string // 助手名（IDENTITY），删除确认里用
  source?: string // 这条回复用的模型来源（lib/modelSource sourceLine），只在菜单里完整显示
  /** Core 声明的菜单项（lib/cardMenu：卡上的「删除」「不再提醒」，旧 Core 回退也走同一形状）：画在菜单心情 / 回复 / 复制之后，点了只调 call，卡怎么变等 Core 事件 */
  menu?: CardMenuItem[]
  /** 这张卡自己带恒显的「…」（CardFrame）：悬停栏里不再重复放一个 ⋯ */
  framed?: boolean
  onMenuResult?: (item: CardMenuItem, res: unknown) => void
}

/** 卡片自己的 ⋯ 菜单（文件卡）要出「删除」时调它：就是 Core 在 menu 里给的那一项（弹 Core 的确认框、只调它的 call）；menu 里没有删除项就是 null */
export const CardDeleteCtx = createContext<(() => void) | null>(null)

/** 删除确认弹层（msg-delete）：标题、说明、取消 / 删除（红） */
function DeleteConfirm({ name, preview, onClose, onConfirm }: { name: string; preview?: () => Promise<string[]>; onClose: () => void; onConfirm: () => void }) {
  const [doing, setDoing] = useState<string[]>([])
  useEffect(() => { let on = true; preview?.().then((d) => { if (on) setDoing(d) }); return () => { on = false } }, [preview])
  return (
    <Dialog title={t('删除这条消息？')} onClose={onClose}>
      <p className="t-body">{t('删除后无法恢复，{0} 也不会再看到这条消息。它带的附件一起删掉，从它记下的记忆会移到记忆页的「已撤回」，可以恢复。', name)}</p>
      <DoingLine doing={doing} />
      <div className="row" style={{ justifyContent: 'flex-end' }}>
        <button className="btn" onClick={onClose}>{t('取消')}</button>
        <button className="btn danger" onClick={onConfirm}>{t('删除')}</button>
      </div>
    </Dialog>
  )
}

export type Rect = { top: number; left: number; right: number; bottom: number; width: number; height: number }
type Corners = { tl: string; tr: string; br: string; bl: string }
// more = 从完整选择器 Esc 回来，焦点放到「+」上；full.back = Esc 时回到哪一层
type Open =
  | { kind: 'quick'; at: Rect; more?: boolean }
  | { kind: 'full'; at: Rect; back: Exclude<Open, null | { kind: 'full' }> }
  | { kind: 'menu'; at: Rect; point?: boolean; more?: boolean }
  | { kind: 'focus'; frame: Rect; area: { top: number; bottom: number }; radius: Corners; more?: boolean }
  | null
/** 挖空的圆角：逐角读计算样式（四角相同时 border-radius 简写只给一个值），被截断那一侧的两个角归 0（Muse B8） */
export function cutCorners(cs: Pick<CSSStyleDeclaration, 'borderTopLeftRadius' | 'borderTopRightRadius' | 'borderBottomRightRadius' | 'borderBottomLeftRadius'>, cutTop: boolean, cutBottom: boolean): Corners {
  return {
    tl: cutTop ? '0' : cs.borderTopLeftRadius, tr: cutTop ? '0' : cs.borderTopRightRadius,
    br: cutBottom ? '0' : cs.borderBottomRightRadius, bl: cutBottom ? '0' : cs.borderBottomLeftRadius,
  }
}
export const rectOf = (r: DOMRect): Rect => ({ top: r.top, left: r.left, right: r.right, bottom: r.bottom, width: r.width, height: r.height })

/** 浮层：贴在 at 的上 / 下，放不下就翻面；左右夹在屏内 8px；area = 上下边界（长按时是聊天列表可见区，不压顶栏和输入框，RU-A1-4/5），缺省是整个窗口 */
export function Floating({ at, side, align, offset = 8, children, onClose, closeOnScroll = true, className = '', area }: {
  at: Rect; side: 'top' | 'bottom'; align: 'start' | 'end'; offset?: number; children: ReactNode; onClose: (why?: 'esc') => void; closeOnScroll?: boolean; className?: string; area?: { top: number; bottom: number }
}) {
  const ref = useRef<HTMLDivElement>(null)
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null)
  // 浮层栈里的 menu 层（契约 §2）：本组件只在打开时挂载，固定 open=true；Esc 由 LayerManager 统一派发（'esc' 让上层决定是关全部还是回退一层）
  const zIndex = useLayer(true, { kind: 'menu', onClose: reason => onClose(reason === 'esc' ? 'esc' : undefined) })
  useLayoutEffect(() => {
    const el = ref.current; if (!el) return
    const bounds = area && area.bottom - area.top >= 128 ? area : null
    const lo = Math.max(0, bounds?.top ?? 0) + COLLISION_PAD, hi = Math.min(window.innerHeight, bounds?.bottom ?? window.innerHeight) - COLLISION_PAD
    el.style.setProperty('--menu-room', `${hi - lo}px`)
    const w = el.offsetWidth, h = el.offsetHeight, vw = window.innerWidth
    let top = side === 'top' ? at.top - offset - h : at.bottom + offset
    if (side === 'top' && top < lo) top = at.bottom + offset
    if (side === 'bottom' && top + h > hi) top = at.top - offset - h
    let left = align === 'start' ? at.left : at.right - w
    left = Math.min(Math.max(COLLISION_PAD, left), vw - w - COLLISION_PAD)
    setPos({ top: Math.max(lo, Math.min(top, hi - h)), left })
  }, [at, side, align, offset, area?.top, area?.bottom])
  useEffect(() => {
    const down = (e: PointerEvent) => { if (!(e.target as Element)?.closest?.('.floating')) onClose() }
    const scroll = (e: Event) => { if (closeOnScroll && !ref.current?.contains(e.target as Node)) onClose() }
    const t0 = setTimeout(() => document.addEventListener('pointerdown', down, true), 0)
    const resize = () => onClose()
    window.addEventListener('scroll', scroll, true); window.addEventListener('resize', resize)
    return () => { clearTimeout(t0); document.removeEventListener('pointerdown', down, true); window.removeEventListener('scroll', scroll, true); window.removeEventListener('resize', resize) }
  }, [onClose, closeOnScroll])
  return createPortal(
    <div ref={ref} className={`floating ${className}`} style={{ top: pos?.top ?? -9999, left: pos?.left ?? -9999, zIndex }}>{children}</div>,
    document.body,
  )
}

/** 长按的两个浮层（心情胶囊 + 菜单卡）合起来排一次（IX-02，Muse B8 胶囊在上、菜单在下、互不覆盖）：
 *  首选 胶囊在气泡上方 12、菜单在气泡下方 8；菜单下方放不下 → 两个都叠到气泡上方（菜单贴气泡、胶囊在菜单上方 8）；
 *  胶囊上方放不下 → 两个都叠到气泡下方（胶囊贴气泡、菜单在胶囊下方 8）；都放不下 → 选空间大的一侧叠放，整组夹进可见区。
 *  左右各自按对齐方式夹在屏内 8px；点外面 / Esc 关闭（同 Floating） */
function FocusPops({ frame, area, align, pill, menu, onClose }: {
  frame: Rect; area: { top: number; bottom: number }; align: 'start' | 'end'; pill?: ReactNode; menu?: ReactNode; onClose: (why?: 'esc') => void
}) {
  const pr = useRef<HTMLDivElement>(null), mr = useRef<HTMLDivElement>(null)
  const [pos, setPos] = useState<{ pill?: { top: number; left: number }; menu?: { top: number; left: number } } | null>(null)
  // 长按的胶囊 + 菜单是同一组：只注册一层（两个 portal 共用这个 zIndex），这样一次 Esc 整组关掉，不会只关上面那张卡
  const zIndex = useLayer(true, { kind: 'menu', onClose: () => onClose('esc') })
  useLayoutEffect(() => {
    const P = pr.current, M = mr.current, vw = window.innerWidth
    const PG = 12, MG = 8, GAP = 8 // 胶囊离气泡 12、菜单离气泡 8、两者之间 8
    const ph = P?.offsetHeight ?? 0
    // 软键盘把聊天区挤到不足一项高度时，临时按整个可视窗口放置菜单。
    const fits = area.bottom - area.top >= ph + GAP + 44 + 2 * COLLISION_PAD
    const lo = (fits ? Math.max(0, area.top) : 0) + COLLISION_PAD
    const hi = (fits ? Math.min(window.innerHeight, area.bottom) : window.innerHeight) - COLLISION_PAD
    M?.style.setProperty('--menu-room', `${hi - lo - (P ? ph + GAP : 0)}px`)
    const mh = M?.offsetHeight ?? 0
    let pt = 0, mt = 0
    // 叠放：from = 叠在气泡哪一侧，返回两者的 top；整组夹进 [lo, hi]
    const stack = (from: 'above' | 'below') => {
      const total = (P ? ph : 0) + (M ? mh : 0) + (P && M ? GAP : 0)
      let top = from === 'above' ? frame.top - (M ? MG : PG) - total : frame.bottom + (P ? PG : MG)
      top = Math.max(lo, Math.min(top, hi - total))
      pt = top; mt = top + (P ? ph + GAP : 0) // 两侧都是胶囊在上、菜单在下：上方时菜单贴气泡，下方时胶囊贴气泡
    }
    const pAbove = frame.top - PG - ph, mBelow = frame.bottom + MG
    const pillOk = !P || pAbove >= lo, menuOk = !M || mBelow + mh <= hi
    if (pillOk && menuOk) { pt = pAbove; mt = mBelow }
    else if (pillOk && P && M && frame.top - MG - mh - GAP - ph >= lo) stack('above')
    else if (!pillOk && M && P && frame.bottom + PG + ph + GAP + mh <= hi) stack('below')
    else if (!P || !M) { // 只有一个浮层：照旧翻面后夹取
      if (P) pt = Math.max(lo, Math.min(pillOk ? pAbove : frame.bottom + PG, hi - ph))
      if (M) mt = Math.max(lo, Math.min(menuOk ? mBelow : frame.top - MG - mh, hi - mh))
    } else stack(frame.top - lo >= hi - frame.bottom ? 'above' : 'below')
    const clampX = (w: number, l: number) => Math.min(Math.max(COLLISION_PAD, l), vw - w - COLLISION_PAD)
    setPos({
      pill: P ? { top: pt, left: clampX(P.offsetWidth, frame.left) } : undefined,
      menu: M ? { top: mt, left: clampX(M.offsetWidth, align === 'start' ? frame.left : frame.right - M.offsetWidth) } : undefined,
    })
  }, [frame, area.top, area.bottom, align, !!pill, !!menu])
  useEffect(() => {
    const down = (e: PointerEvent) => { if (!(e.target as Element)?.closest?.('.floating')) onClose() }
    const t0 = setTimeout(() => document.addEventListener('pointerdown', down, true), 0)
    return () => { clearTimeout(t0); document.removeEventListener('pointerdown', down, true) }
  }, [onClose])
  const at = (p?: { top: number; left: number }) => ({ top: p?.top ?? -9999, left: p?.left ?? -9999, zIndex })
  return <>
    {pill && createPortal(<div ref={pr} className="floating pill" style={at(pos?.pill)}>{pill}</div>, document.body)}
    {menu && createPortal(<div ref={mr} className="floating pop" style={at(pos?.menu)}>{menu}</div>, document.body)}
  </>
}

/** 菜单（RU-M4）：时间行 → 来源行（Familiar 的回复，「来自 X」）→ 快捷心情行（只 Familiar 的）→ 分隔线 → 回复 → 复制 → 删除（msg-delete） */
export function MenuCard({ a, quick, onClose, onMore, onDelete, onItem, focusMore }: { a: MsgActs; quick: boolean; onClose: () => void; onMore: (r: Rect) => void; onDelete: () => void; onItem?: (it: CardMenuItem) => void; focusMore?: boolean }) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => { if (!focusMore) ref.current?.querySelector<HTMLElement>('[role=menuitem]')?.focus() }, [focusMore])
  // 方向键在 快捷心情（含「+」）和菜单项之间按顺序循环，键盘也能点心情（RU-W3：同一份菜单）；左右键在心情行内移动
  const key = (e: React.KeyboardEvent) => {
    const items = [...(ref.current?.querySelectorAll<HTMLElement>('.mm-quick .qr-btn, [role=menuitem]') ?? [])]
    const i = items.indexOf(document.activeElement as HTMLElement)
    const inQuick = !!(document.activeElement as HTMLElement)?.closest?.('.mm-quick')
    const step = e.key === 'ArrowDown' || (inQuick && e.key === 'ArrowRight') ? 1 : e.key === 'ArrowUp' || (inQuick && e.key === 'ArrowLeft') ? -1 : 0
    if (step) { e.preventDefault(); items[(i + step + items.length) % items.length]?.focus() }
    else if (e.key === 'Tab') onClose()
  }
  return (
    <div className="msg-menu" role="menu" aria-label={t('更多选项')} ref={ref} onKeyDown={key}>
      <div className="mm-time t-caption" role="presentation">{menuTime(a.time)}</div>
      {a.source && <div className="mm-time mm-source t-caption" role="presentation">{a.source}</div>}
      {quick && a.canReact && <>
        <div className="mm-quick"><QuickReactions current={a.reaction} onPick={(e) => { onClose(); a.onReact(nextReaction(a.reaction, e)) }} onMore={(r) => onMore(rectOf(r))} focusMore={focusMore} /></div>
        <div className="menu-sep" role="separator" />
      </>}
      {a.canReply && <button type="button" role="menuitem" onClick={() => { onClose(); a.onReply() }}><Icon name="reply" /><span>{t('回复')}</span></button>}
      {a.canCopy && <button type="button" role="menuitem" onClick={() => { onClose(); a.onCopy() }}><Icon name="copy" /><span>{t('复制')}</span></button>}
      {(a.menu ?? []).map((it) => (it.done
        ? <div key={it.id} className="mm-time mm-note t-caption" role="status">{muteDoneNote()}</div>
        : <button key={it.id} type="button" role="menuitem" className={it.danger ? 'danger' : undefined} onClick={() => { onClose(); onItem?.(it) }}><Icon name={it.id === 'delete' ? 'trash' : 'bell'} /><span>{it.label}</span></button>))}
      {a.canDelete && <button type="button" role="menuitem" className="danger" onClick={() => { onClose(); onDelete() }}><Icon name="trash" /><span>{t('删除')}</span></button>}
    </div>
  )
}

const interactive = 'a,button,input,textarea,select,summary,iframe,video,audio,[contenteditable],[role="button"],[role="link"]'
const isBubbleText = (target: Element) => !!target.closest('.bubble-wrap > .bubble:not(.card-host)') && !target.closest(interactive)

/** 包住气泡（或卡片 / 图片）：气泡 + 旁边的操作栏；右键、键盘、长按都从这里打开菜单。
 *  wide：图片 / 附件这种自身按气泡最大宽排的，外壳先占满最大宽（否则百分比宽度在收缩的外壳里塌掉）。
 *  一条消息只出一个栏（Muse B5）：同一条里正文气泡、卡片各有一个壳，只有第一个 rail=true；菜单和长按每个壳都有。 */
export function MessageShell({ a, children, after, rail: showRail = true, wide }: { a: MsgActs; children: ReactNode; after?: ReactNode; rail?: boolean; wide?: boolean }) {
  const [open, setOpen] = useState<Open>(null)
  const [revealed, setRevealed] = useState(false)
  const [asking, setAsking] = useState(false) // 删除确认弹层
  const wrap = useRef<HTMLDivElement>(null)
  const box = useRef<HTMLDivElement>(null) // .bubble-wrap：可聚焦，菜单关闭后焦点回到这里（RU-W3）
  const trigger = useRef<HTMLElement | null>(null)
  const items = a.menu ?? []
  const any = a.canReact || a.canReply || a.canCopy || !!a.canDelete || items.length > 0
  const hasRail = showRail && !a.framed && (a.canReact || a.canReply || a.canCopy)
  const { run: runItem, dialog: itemDialog } = useMenuRunner(a.onMenuResult)
  const delItem = items.find((x) => x.id === 'delete')
  const remove = async () => {
    setAsking(false)
    try { await a.onDelete?.() } catch (e: any) { toast(errorText(e, t('没能删除，稍后再试'), deleteText()), { tone: 'bad' }) }
  }
  const restore = () => { const el = trigger.current; trigger.current = null; if (el && document.contains(el)) el.focus({ preventScroll: true }) }
  const close = () => { setOpen(null); restore() }
  // 完整选择器：Esc 回到打开它的那一层，焦点落在「+」；点外面 / 滚动直接全关
  const closeFull = (why?: 'esc') => { if (why === 'esc' && open?.kind === 'full') setOpen({ ...open.back, more: true }); else close() }
  const openFull = (at: Rect) => setOpen((o) => (o && o.kind !== 'full' ? { kind: 'full', at, back: o } : o))
  const pick = (e: string) => { setOpen(null); restore(); a.onReact(nextReaction(a.reaction, e)) }
  // 悬停栏 / ⋯ / 右键打开的胶囊和菜单也夹在聊天列表可见区里，不压顶栏和输入框（与长按、Android 同，RU-A1-4/5）
  const threadArea = () => { const r = wrap.current?.closest('.thread')?.getBoundingClientRect(); return r ? { top: r.top, bottom: r.bottom } : undefined }
  const center = () => {
    const r = box.current!.getBoundingClientRect()
    const cx = r.left + r.width / 2, cy = r.top + r.height / 2
    return { top: cy, bottom: cy, left: cx, right: cx, width: 0, height: 0 }
  }

  // 只有点开的那条消息监听收起。点同一气泡由抬手切换，点 ⋯ 要等按钮收到 click。
  useEffect(() => {
    if (!revealed) return
    const hide = () => setRevealed(false)
    const down = (e: PointerEvent) => {
      const target = e.target as Element
      if (wrap.current?.contains(target) && (isBubbleText(target) || target.closest('.msg-rail'))) return
      hide()
    }
    const selection = () => { if (window.getSelection()?.isCollapsed === false) hide() }
    document.addEventListener('pointerdown', down, true)
    document.addEventListener('selectionchange', selection)
    window.addEventListener('scroll', hide, true)
    window.addEventListener('blur', hide)
    return () => {
      document.removeEventListener('pointerdown', down, true)
      document.removeEventListener('selectionchange', selection)
      window.removeEventListener('scroll', hide, true)
      window.removeEventListener('blur', hide)
    }
  }, [revealed])

  // 右键：有选中文字时不拦截（保留系统「拷贝」）；触屏长按引起的 contextmenu 交给长按
  const press = useRef<{ x: number; y: number; timer: number; fired: boolean } | null>(null)
  const onContextMenu = (e: React.MouseEvent) => {
    if (!any) return
    if (String(window.getSelection() ?? '').trim()) return
    if (press.current || (e.nativeEvent as PointerEvent).pointerType === 'touch') {
      if (!(e.target as Element).closest(interactive)) e.preventDefault()
      return
    }
    e.preventDefault(); e.stopPropagation()
    trigger.current = box.current
    setOpen({ kind: 'menu', at: { top: e.clientY, bottom: e.clientY, left: e.clientX, right: e.clientX, width: 0, height: 0 }, point: true })
  }
  // 键盘：焦点在气泡或栏内时，ContextMenu 键 / Shift+F10 从气泡中心打开同一份菜单；关闭后焦点回到气泡
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (!any || !(e.key === 'ContextMenu' || (e.key === 'F10' && e.shiftKey))) return
    if ((e.target as HTMLElement).closest('.bubble-row') !== wrap.current) return
    e.preventDefault(); e.stopPropagation()
    trigger.current = box.current
    setOpen({ kind: 'menu', at: center(), point: true })
  }
  // 长按（RU-W4，参数同 Muse B8）
  const openFocus = () => {
    const b = box.current?.firstElementChild as HTMLElement | null; if (!b) return
    const r = b.getBoundingClientRect()
    const scroller = b.closest('.thread')?.getBoundingClientRect() ?? new DOMRect(0, 0, window.innerWidth, window.innerHeight)
    const top = Math.max(r.top, scroller.top), bottom = Math.min(r.bottom, scroller.bottom)
    if (bottom <= top) return
    navigator.vibrate?.(10)
    setOpen({ kind: 'focus', frame: { top, bottom, left: r.left, right: r.right, width: r.width, height: bottom - top }, area: { top: scroller.top, bottom: scroller.bottom }, radius: cutCorners(getComputedStyle(b), top > r.top, bottom < r.bottom) })
  }
  const onPointerDown = (e: React.PointerEvent) => {
    if (e.pointerType !== 'touch' || !e.isPrimary || !any) return
    const target = e.target as Element
    if (!box.current?.contains(target) || target.closest(interactive) || window.getSelection()?.isCollapsed === false) return
    const p = { x: e.clientX, y: e.clientY, fired: false, timer: 0 }
    p.timer = window.setTimeout(() => {
      if (window.getSelection()?.isCollapsed === false) return
      p.fired = true
      setRevealed(false)
      openFocus()
    }, LONG_PRESS_MS)
    press.current = p
  }
  const endPress = (e: React.PointerEvent) => {
    const p = press.current
    if (!p || !e.isPrimary) return
    clearTimeout(p.timer)
    press.current = null
    if (e.type === 'pointerup' && !p.fired && hasRail && isBubbleText(e.target as Element) && window.getSelection()?.isCollapsed !== false) {
      setRevealed(v => !v)
    }
  }
  const onPointerMove = (e: React.PointerEvent) => { const p = press.current; if (p && !p.fired && Math.hypot(e.clientX - p.x, e.clientY - p.y) > LONG_PRESS_MOVE_PX) { clearTimeout(p.timer); press.current = null } }

  // 长按浮层：滚动、窗口变化、切后台、失焦都关闭
  const focusOpen = open?.kind === 'focus' || (open?.kind === 'full' && open.back.kind === 'focus')
  useEffect(() => {
    if (!focusOpen) return
    const off = () => setOpen(null)
    const vis = () => { if (document.hidden) off() }
    window.addEventListener('resize', off); window.addEventListener('blur', off); document.addEventListener('visibilitychange', vis)
    const th = wrap.current?.closest('.thread'); th?.addEventListener('scroll', off); th?.addEventListener('wheel', off)
    return () => { window.removeEventListener('resize', off); window.removeEventListener('blur', off); document.removeEventListener('visibilitychange', vis); th?.removeEventListener('scroll', off); th?.removeEventListener('wheel', off) }
  }, [focusOpen])

  const isA = a.role === 'assistant'
  // 消息操作只留一个「⋯」（更多选项）：心情 / 回复 / 复制都在菜单里，桌面和触屏同一条栏，不再外露 ☺ / ↩。
  // 卡自己带恒显的「…」（framed）时整条栏不画——菜单照样能开：右键 / ContextMenu 键 / Shift+F10 / 长按
  const rail = hasRail && (
    <div className={`msg-rail${open ? ' open' : revealed ? ' revealed' : ''}`} role="toolbar" aria-label={t('消息操作')}>
      <button type="button" className="icon-btn" aria-label={t('更多选项')} aria-haspopup="menu" aria-expanded={open?.kind === 'menu'}
        onClick={e => {
          trigger.current = e.currentTarget
          setRevealed(false)
          setOpen({ kind: 'menu', at: rectOf(e.currentTarget.getBoundingClientRect()) })
        }}><Icon name="more" /></button>
    </div>
  )
  const align = isA ? 'start' : 'end'
  // 长按浮层的遮罩和挖空：从它点「+」打开完整选择器时也保留，不闪（与 Android 底部弹层带遮罩一致）
  const dim = open?.kind === 'focus' ? open : open?.kind === 'full' && open.back.kind === 'focus' ? open.back : null
  return (
    <div className={`bubble-row ${wide ? 'wide' : ''}`} ref={wrap} onContextMenu={onContextMenu} onKeyDown={onKeyDown} onPointerDown={onPointerDown} onPointerUp={endPress} onPointerCancel={endPress} onPointerMove={onPointerMove}>
      <div className="bubble-wrap" ref={box} tabIndex={any ? 0 : undefined}><CardMenuCtx.Provider value={{ open: (el) => { trigger.current = el; setOpen({ kind: 'menu', at: rectOf(el.getBoundingClientRect()) }) } }}><CardDeleteCtx.Provider value={delItem ? () => runItem(delItem) : null}>{children}</CardDeleteCtx.Provider></CardMenuCtx.Provider>{after}</div>
      {rail}
      {open?.kind === 'quick' && (
        <Floating at={open.at} area={threadArea()} side="top" align={isA ? 'start' : 'end'} onClose={close} className="pill">
          <QuickReactions current={a.reaction} onPick={pick} onMore={(r) => openFull(rectOf(r))} focusMore={open.more} />
        </Floating>
      )}
      {open?.kind === 'full' && <Floating at={open.at} area={open.back.kind === 'focus' ? open.back.area : threadArea()} side="top" align="start" onClose={closeFull} closeOnScroll={open.back.kind !== 'focus'} className="pop"><FullPicker current={a.reaction} onPick={pick} /></Floating>}
      {open?.kind === 'menu' && (
        <Floating at={open.at} area={threadArea()} side="bottom" align={open.point ? 'start' : align} offset={open.point ? 2 : 4} onClose={close} className="pop">
          <MenuCard a={a} quick onClose={() => { setOpen(null); restore() }} onMore={openFull} onDelete={() => setAsking(true)} onItem={runItem} focusMore={open.more} />
        </Floating>
      )}
      {dim && <>
        {createPortal(<div className="focus-scrim" onPointerDown={() => setOpen(null)} />, document.body)}
        {createPortal(<div className="focus-frame" style={{ top: dim.frame.top, left: dim.frame.left, width: dim.frame.width, height: dim.frame.height, borderTopLeftRadius: dim.radius.tl, borderTopRightRadius: dim.radius.tr, borderBottomRightRadius: dim.radius.br, borderBottomLeftRadius: dim.radius.bl }} />, document.body)}
      </>}
      {open?.kind === 'focus' && <FocusPops frame={open.frame} area={open.area} align={align} onClose={() => setOpen(null)}
        pill={isA && a.canReact ? <QuickReactions current={a.reaction} onPick={pick} onMore={(r) => openFull(rectOf(r))} focusMore={open.more} /> : undefined}
        menu={a.canReply || a.canCopy || a.canDelete || items.length ? <MenuCard a={a} quick={false} onClose={() => setOpen(null)} onMore={() => {}} onDelete={() => setAsking(true)} onItem={runItem} focusMore={open.more} /> : undefined} />}
      {asking && <DeleteConfirm name={a.name || 'mili'} preview={a.deletePreview} onClose={() => setAsking(false)} onConfirm={remove} />}
      {itemDialog}
    </div>
  )
}
