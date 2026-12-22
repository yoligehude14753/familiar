// 统一卡片外壳（docs/design/unified-card-shell.md）：所有卡——主动卡、审批 / 付款 / 定时任务确认卡、手机任务卡、选项 / 询问卡、点子卡、
// 发现列表和目标页的条目——都套它：内容区（children）+ 主操作区（卡自己的按钮，在 children 里）+ 右上角恒可见的「…」。
// 「…」、右键、触屏长按开的是同一个菜单；菜单项只来自 Core 声明的 menu（lib/cardMenu，点了只调 call），卡上不再自己摆「不再提醒」「删除」。
// 在聊天气泡里（MessageShell 提供了 CardMenuCtx）时「…」开的就是气泡的那份菜单（心情 / 回复 / 复制 + 这些项）；
// 不在气泡里的卡（审批卡、手机卡、列表条目）由这里自己开一份只有这些项（加调用方给的本地项）的菜单。
import { useContext, useRef, useState, type ReactNode } from 'react'
import { LONG_PRESS_MOVE_PX, LONG_PRESS_MS } from '../lib/reactions'
import type { CardMenuItem } from '../lib/cardMenu'
import { t } from '../lib/i18n'
import { Icon } from './Icon'
import { Menu, type MenuItem } from './ui'
import { CardMenuCtx, muteDoneNote, useMenuRunner } from './cardMenuUi'

/** 调用方给的本地项（不是 Core 声明的，比如选项卡上的「回复」）；排在 Core 的项前面 */
export interface LocalMenuItem { label: string; onSelect: () => void }

/** 外壳自己开的菜单里画哪些行：调用方的本地项在前，Core 的项在后（做过的 mute 写成一句说明）；一项都没有写一句没有可用操作 */
export function frameEntries(menu: CardMenuItem[], local: LocalMenuItem[] | undefined, run: (it: CardMenuItem) => void): MenuItem[] {
  const items: MenuItem[] = [
    ...(local ?? []).map((l) => ({ label: l.label, onSelect: l.onSelect })),
    ...menu.map((m) => ({ label: m.done ? muteDoneNote() : m.label, danger: m.danger, onSelect: () => run(m) })),
  ]
  return items.length ? items : [{ label: t('这张卡暂时没有可用的操作'), onSelect: () => {} }]
}

export function CardFrame({ menu, local, onResult, className = '', dots = true, children }: {
  menu: CardMenuItem[]
  local?: LocalMenuItem[]
  /** 菜单项的 call 回了包（主动卡 act 回最新一项）：卡拿它刷新自己；仍然不是先收起 */
  onResult?: (item: CardMenuItem, res: unknown) => void
  className?: string
  /** false：这类卡自己已经有一个「…」（文件卡，它的删除项取 Core 声明的那一项），外壳不再画第二个 */
  dots?: boolean
  children: ReactNode
}) {
  const inBubble = useContext(CardMenuCtx)
  const { run, dialog } = useMenuRunner(onResult)
  const [open, setOpen] = useState(false)
  const [at, setAt] = useState<{ x: number; y: number } | null>(null)
  const press = useRef<{ x: number; y: number; timer: number } | null>(null)
  const close = (v: boolean) => { setOpen(v); if (!v) setAt(null) }
  const shown = frameEntries(menu, local, run)
  // 右键 / 触屏长按：和「…」同一个菜单（在气泡里时由气泡自己接，这里不抢）
  const own = !inBubble && dots
  const onContextMenu = (e: React.MouseEvent) => {
    if (!own || String(window.getSelection?.() ?? '').trim()) return
    e.preventDefault(); setAt({ x: e.clientX, y: e.clientY }); setOpen(true)
  }
  const onPointerDown = (e: React.PointerEvent) => {
    if (!own || e.pointerType !== 'touch' || (e.target as Element)?.closest?.('button,a,input,textarea,select,[role=button]')) return
    const p = { x: e.clientX, y: e.clientY, timer: 0 }
    p.timer = window.setTimeout(() => { press.current = null; setAt({ x: p.x, y: p.y }); setOpen(true) }, LONG_PRESS_MS)
    press.current = p
  }
  const endPress = () => { if (press.current) { clearTimeout(press.current.timer); press.current = null } }
  const onPointerMove = (e: React.PointerEvent) => { const p = press.current; if (p && Math.hypot(e.clientX - p.x, e.clientY - p.y) > LONG_PRESS_MOVE_PX) endPress() }
  return (
    <div className={`card-frame ${dots ? 'has-dots' : ''} ${className}`} onContextMenu={onContextMenu} onPointerDown={onPointerDown} onPointerUp={endPress} onPointerCancel={endPress} onPointerMove={onPointerMove}>
      {children}
      {dots && (inBubble
        ? <button type="button" className="icon-btn card-dots" aria-haspopup="menu" aria-label={t('更多选项')} data-tip={t('更多选项')} onClick={(e) => inBubble.open(e.currentTarget)}><Icon name="more" /></button>
        : <div className="card-dots"><Menu label={t('更多选项')} fixed items={shown} open={open} onOpenChange={close} at={at} /></div>)}
      {dialog}
    </div>
  )
}
