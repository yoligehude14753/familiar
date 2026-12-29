// 桌面常驻侧栏与移动端抽屉共用主栏、助手、旁聊和设置入口。
// 主栏排序由 Core 同步，保留鼠标拖动、触屏长按和 Alt+方向键三种操作。
import { useEffect, useRef, useState, type PointerEvent as RPointerEvent } from 'react'
import { flushSync } from 'react-dom'
import { go, useRoute } from '../lib/core'
import { isMacShell } from '../lib/bridge'
import type { Session } from '../lib/types'
import { t } from '../lib/i18n'
import { Icon } from './Icon'
import { Menu, transition } from './ui'
import { sessionMenuItems, useSessionActions, useSessionList } from './SessionActions'
import { UpdateMark } from './UpdateMark'
import { BotAvatar, StackAvatars } from './BotAvatar'
import { NEW_GROUP, useBots, useGroups, useMerged, type Bot, type Group } from '../lib/bots'
import { dragStep, press, type Press } from '../lib/tabDrag'
import { useEscapeConsumer } from '../lib/useLayer'
import { layerManager } from '../lib/layerManager'
import { isSubPage } from '../lib/layout'
import './sidebar.css'
import { modKeys, useDesktop, useSettingsDirectory } from '../lib/hover'
import { openSetting } from './SettingsFrame'
import { useRowDefs, visibleSections } from '../lib/settingsRows'
import { useModules } from '../lib/modules'
import { useNavPinned } from '../lib/tabOrder'

export type NavItem = { page: string; label: string; icon: string }

import { navCurrent, openNav } from '../lib/tabOrder'
import { ADMIN_ROUTES } from '@enterprise-routes'

// 搜索胶囊的快捷键帽：Mac 显示 ⌘K，其他平台 Ctrl+K（同快捷键帮助，app-search S01）
const SEARCH_KEY = modKeys('⌘K')

export function Sidebar({ nav, mainId, pending, onReorder, onNewSide, onSearch, onArchive, onNavigate, settings }: {
  nav: NavItem[]; mainId: string | null; pending: number; onReorder: (pages: string[]) => void
  onNewSide: () => void; onSearch?: () => void; onArchive?: () => void; onNavigate?: () => void
  /** 在设置域里时（设置 / 从设置打开的功能页 / 从设置进的记忆页）：≥761px 侧栏原地换成 5 组设置目录 + 「← 返回」（BUG-10 / BUG-33） */
  settings?: { active: string | null; back: () => void }
}) {
  const { page, q } = useRoute()
  const wide = useSettingsDirectory()
  const dir = wide ? settings ?? null : null
  // 目录要 Core 的行定义、模块开关和主栏（功能已经在主栏里时，设置里不再出这一行，同 lib/settingsRows 的 shown）
  useRowDefs(); useModules(); useNavPinned()
  const dirSections = dir ? visibleSections() : []
  const sid = page === 'chat' ? q.get('s') : null
  const onSide = !!sid && sid !== mainId
  const open = (p: string, query: Record<string, string> = {}) => { onNavigate?.(); transition(() => go(p, query)) }
  // 同页重开搜索或新旁聊会同步聚焦输入框，先让抽屉关闭、正文解除 inert。
  const focusContent = (action: () => void) => {
    if (onNavigate) flushSync(onNavigate)
    action()
  }
  const sessions = useSessionList(false, mainId)
  const act = useSessionActions()
  const desktop = useDesktop() // 鼠标设备按住拖动、触屏长按：读屏说明跟着说
  const sidesRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const el = sidesRef.current
    if (!el) return
    const edges = () => {
      el.toggleAttribute('data-above', el.scrollTop > 1)
      el.toggleAttribute('data-below', el.scrollHeight - el.clientHeight - el.scrollTop > 1)
    }
    edges()
    const size = new ResizeObserver(edges)
    size.observe(el)
    el.addEventListener('scroll', edges)
    return () => { size.disconnect(); el.removeEventListener('scroll', edges) }
  }, [sessions.rows.length])

  // 排序：鼠标按住并移开一段才开始拖（阈值见 lib/tabDrag.ts）；触屏长按 350ms 开始拖；Alt+↑/↓ 键盘移动
  const [drag, setDrag] = useState<string | null>(null)
  const st = useRef<Press | null>(null)
  const timer = useRef<number | undefined>(undefined)
  const dragged = useRef(false) // 刚拖完：吞掉紧跟着的那次 click
  const listRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const list = listRef.current
    // 短划交给滚动容器。只有长按已进入排序时，才拦住手指带动列表滚动。
    const hold = (e: TouchEvent) => { if (st.current?.on && e.cancelable) e.preventDefault() }
    list?.addEventListener('touchmove', hold, { passive: false })
    return () => list?.removeEventListener('touchmove', hold)
  }, [])
  const focusPage = useRef<string | null>(null)
  useEffect(() => {
    if (!focusPage.current) return
    listRef.current?.querySelector<HTMLElement>(`[data-page="${focusPage.current}"]`)?.focus()
    focusPage.current = null
  }, [nav])
  const pages = nav.map((n) => n.page)
  const moveTo = (p: string, to: number) => {
    const from = pages.indexOf(p); if (from < 0 || to < 0 || to >= pages.length || to === from) return
    const next = [...pages]; next.splice(from, 1); next.splice(to, 0, p); onReorder(next)
  }
  const begin = () => { const s = st.current; if (!s || s.on) return; s.on = true; setDrag(s.page); navigator.vibrate?.(10) }
  // 按压期间在 window 上听移动和松开，不用 setPointerCapture：松开事件没到时捕获不会释放，之后的点击全被改投到这一行
  const live = useRef({ move: (_e: PointerEvent) => {}, finish: () => {} })
  const win = useRef({ move: (e: PointerEvent) => live.current.move(e), up: () => live.current.finish() }).current
  const UP = ['pointerup', 'pointercancel', 'mouseup', 'blur'] as const
  const finish = () => {
    clearTimeout(timer.current)
    window.removeEventListener('pointermove', win.move); UP.forEach((n) => window.removeEventListener(n, win.up))
    if (st.current?.on) { dragged.current = true; setTimeout(() => { dragged.current = false }, 0) }
    st.current = null; setDrag(null)
  }
  const onDown = (e: React.PointerEvent, p: string) => {
    if (e.button !== 0) return
    finish()
    st.current = press(p, e)
    window.addEventListener('pointermove', win.move); UP.forEach((n) => window.addEventListener(n, win.up))
    if (!st.current.mouse) timer.current = window.setTimeout(begin, 350)
  }
  const onMove = (e: PointerEvent) => {
    const s = st.current; if (!s) return
    const step = dragStep(s, e)
    if (step === 'ignore') return
    if (step === 'end') { finish(); return }
    begin()
    const rows = [...(listRef.current?.querySelectorAll<HTMLElement>('[data-page]') ?? [])]
    const over = rows.findIndex((r) => { const b = r.getBoundingClientRect(); return e.clientY >= b.top && e.clientY < b.bottom })
    if (over >= 0) moveTo(s.page, over)
  }
  live.current = { move: onMove, finish }
  useEffect(() => () => live.current.finish(), [])
  const onKey = (e: React.KeyboardEvent, p: string) => {
    if (!e.altKey || (e.key !== 'ArrowUp' && e.key !== 'ArrowDown')) return
    e.preventDefault()
    const to = pages.indexOf(p) + (e.key === 'ArrowUp' ? -1 : 1)
    if (to < 0 || to >= pages.length) return
    focusPage.current = p
    moveTo(p, to)
  }
  const current = (p: string) => p === 'chat' ? page === 'chat' && !onSide : navCurrent(p, page, q)
  const openTab = (p: string) => {
    onNavigate?.()
    if (!current(p) || p === 'chat' || p === 'devices' || isSubPage(page, q)) transition(() => openNav(p))
  }
  // 菜单、确认框自行处理 Tab。只在抽屉位于栈顶时把首尾两个焦点连起来。
  const drawerTab = (e: React.KeyboardEvent<HTMLElement>) => {
    if (!onNavigate || e.key !== 'Tab' || e.defaultPrevented || layerManager.getStackSnapshot().at(-1)?.kind !== 'drawer') return
    const items = [...e.currentTarget.querySelectorAll<HTMLElement>('button:enabled, input:enabled, a[href]')]
      .filter((el) => el.tabIndex >= 0 && el.getClientRects().length)
    if (!items.length) return
    const first = items[0], last = items[items.length - 1]
    if (e.shiftKey && e.target === first) { e.preventDefault(); last.focus() }
    else if (!e.shiftKey && e.target === last) { e.preventDefault(); first.focus() }
  }

  return (
    <aside className="sidebar" data-mac={isMacShell() || undefined} aria-label={t('主导航')} onKeyDown={drawerTab}>
      {/* 主聊天（!dir）不再放搜索：桌面端没有 .sb-top，移动端抽屉只保留关闭按钮。
          设置域（dir）把返回和搜索一起固定在顶区，目录独立滚动，滚到「关于」返回也不消失。 */}
      {(dir || onNavigate) && <div className="sb-top">
        {dir && <button className="sb-row sq sb-set-back" onClick={dir.back}>
          <Icon name="back" /><span className="t-body grow">{t('返回')}</span>
        </button>}
        {dir && onSearch && <button className="sb-search t-body" onClick={() => focusContent(onSearch)} aria-current={page === 'search' ? 'page' : undefined} title={t('搜索（{0}）', SEARCH_KEY)}>
          <Icon name="search" size={20} /><span className="grow ellipsis">{t('搜索')}</span>{desktop && <kbd className="xs">{SEARCH_KEY}</kbd>}
        </button>}
        {onNavigate && <button className="icon-btn sb-close" onClick={onNavigate} aria-label={t('关闭')}><Icon name="close" /></button>}
      </div>}
      {dir && <nav className="sb-navigation sb-set-dir sb-tabs" aria-label={t('设置目录')}>
        {dirSections.map((sec) => (
          <div key={sec.id} className="sb-set-group sb-tabs" role="group" aria-label={sec.title}>
            <div className="t-caption sb-set-title">{sec.title}</div>
            {sec.rows.map((r) => (
              <button key={r.key} className="sb-row sq" title={r.label} aria-current={dir.active === r.key ? 'page' : undefined} onClick={() => openSetting(r.key)}>
                <Icon name={r.icon} /><span className="t-body grow ellipsis">{r.label}</span>
              </button>
            ))}
          </div>
        ))}
      </nav>}
      {!dir && <div className="sb-navigation">
        <p className="sr-only" id="sb-reorder-hint">{desktop ? t('你可以拖动来重新排序') : t('你可以长按来重新排序')}</p>
        <div className="sb-tabs" ref={listRef}>
          {nav.map((n, i) => (
            <button key={n.page} data-page={n.page} className={'sb-row sq' + (drag === n.page ? ' dragging' : '')}
              aria-current={current(n.page) ? 'page' : undefined} aria-describedby="sb-reorder-hint" aria-keyshortcuts="Alt+ArrowUp Alt+ArrowDown"
              title={modKeys(t('{0}（⌘{1}）', n.label, i + 1))}
              onClick={() => { finish(); if (dragged.current) return; openTab(n.page) }}
              onPointerDown={(e) => onDown(e, n.page)}
              onContextMenu={(e) => { if (st.current) e.preventDefault() }} onKeyDown={(e) => onKey(e, n.page)}>
              <Icon name={n.icon} /><span className="t-body grow">{n.label}</span>
              {n.page === 'chat' && pending > 0 && <span className="sb-badge" aria-label={t('{0} 项待批准', pending)}>{pending}</span>}
            </button>
          ))}
        </div>
        <BotsGroups sid={sid} page={page} open={open} />
      </div>}
      {!dir && <div className="sb-side-head">
        <h2 id="sb-side-title" className="t-section grow">{t('旁聊@@section')}</h2>
        {onArchive && <button className="icon-btn" onClick={() => { onNavigate?.(); onArchive() }} aria-current={page === 'archived' ? 'page' : undefined} aria-label={t('已归档的聊天')} title={t('已归档的聊天')}><Icon name="archive" /></button>}
        <button className="icon-btn" onClick={() => focusContent(onNewSide)} aria-label={t('新建旁聊')} title={modKeys(t('新建旁聊（⌘N）'))}><Icon name="plus" /></button>
      </div>}
      {!dir && <div className="sb-sides" ref={sidesRef} role="region" aria-labelledby="sb-side-title">
        {sessions.rows.map((s) => <SideRow key={s.session_id} s={s} current={s.session_id === sid} act={act} onOpen={() => open('chat', { s: s.session_id })} />)}
        {sessions.next}
        {!sessions.data && sessions.loading && <p className="t-caption sb-empty" role="status">{t('加载中…')}</p>}
        {!sessions.data && sessions.error && !sessions.loading && <div className="sb-empty t-caption" role="status">
          {sessions.error} <button className="link-btn" onClick={() => void sessions.refetch()}>{t('重试')}</button>
        </div>}
        {sessions.data && sessions.rows.length === 0 && <p className="t-caption sb-empty">{t('还没有旁聊')}</p>}
      </div>}
      {act.dialog}
      <UpdateMark />
      {/* 企业版入口组（WP-01，规范契约 D）：只有 enterprise 构建的 ADMIN_ROUTES 非空；
          standard 下它是空数组，这一段一条都不画 —— 侧栏里不会出现「实例」「审计」「管理」。样式复用 sb-row / sb-bottom / sb-tabs，未加新 CSS */}
      {ADMIN_ROUTES.length > 0 && (
        <div className="sb-bottom">
          <div className="sb-tabs grow">
            {ADMIN_ROUTES.map((r) => (
              <button key={r.page} className="sb-row sq" aria-current={page === r.page ? 'page' : undefined}
                onClick={() => open(r.page)} title={r.label}>
                <Icon name={r.icon} /><span className="t-body grow">{r.label}</span>
              </button>
            ))}
          </div>
        </div>
      )}
      {!dir && <div className="sb-bottom">
        <button className="sb-row sb-settings" aria-current={page === 'settings' && !nav.some((n) => current(n.page)) ? 'page' : undefined} onClick={() => open('settings')} aria-label={t('设置')} title={t('设置')}><Icon name="settings" /><span className="t-body">{t('设置')}</span></button>
      </div>}
    </aside>
  )
}

/** 旁聊行：点开会话；悬停/聚焦出 ⋯，右键打开同一菜单；重命名时行内变输入框（Enter 保存、Esc 取消、失焦保存） */
function SideRow({ s, current, act, onOpen }: { s: Session; current: boolean; act: ReturnType<typeof useSessionActions>; onOpen: () => void }) {
  const [menu, setMenu] = useState(false)
  const [edit, setEdit] = useState<string | null>(null)
  // 触屏长按 500ms 打开同一菜单（iOS Safari 不发 contextmenu）；长按后吞掉这次点击
  const press = useRef<{ t: number; x: number; y: number; fired: boolean } | null>(null)
  const pressEnd = () => { if (press.current) clearTimeout(press.current.t) }
  useEffect(() => pressEnd, [])
  const pressStart = (e: RPointerEvent) => {
    pressEnd()
    press.current = null
    if (e.pointerType !== 'touch' || !e.isPrimary) return
    const r = { t: 0, x: e.clientX, y: e.clientY, fired: false }
    r.t = window.setTimeout(() => { r.fired = true; navigator.vibrate?.(10); setMenu(true) }, 500)
    press.current = r
  }
  const pressMove = (e: RPointerEvent) => {
    const r = press.current
    if (r && Math.hypot(e.clientX - r.x, e.clientY - r.y) > 8) pressEnd()
  }
  const unread = (s.unread_count ?? 0) > 0
  const title = s.title || t('未命名')
  const row = useRef<HTMLButtonElement>(null)
  const restoreFocus = useRef(false)
  useEffect(() => {
    if (edit === null && restoreFocus.current) { restoreFocus.current = false; row.current?.focus() }
  }, [edit])
  const done = (save: boolean, keyboard = false) => {
    restoreFocus.current = keyboard
    setEdit(null)
    if (save && edit != null) void act.rename(s, edit)
  }
  useEscapeConsumer(edit != null, () => { done(false, true); return true })
  if (edit != null) return (
    <div className="sb-row sq sb-edit">
      <input className="t-body grow" autoFocus value={edit} aria-label={t('旁聊名称')} placeholder={t('旁聊名称')} maxLength={60}
        onFocus={(e) => e.currentTarget.select()} onChange={(e) => setEdit(e.target.value)} onBlur={() => done(true)}
        onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); done(true, true) } }} />
    </div>
  )
  return (
    <div className={'sb-side-row' + (menu ? ' open' : '')} onContextMenu={(e) => { e.preventDefault(); setMenu(true) }}>
      <button ref={row} className="sb-row sq" title={title} aria-current={current ? 'page' : undefined}
        onKeyDown={(e) => { if (e.key === 'ContextMenu' || (e.shiftKey && e.key === 'F10')) { e.preventDefault(); setMenu(true) } }}
        onPointerDown={pressStart} onPointerMove={pressMove} onPointerUp={pressEnd} onPointerCancel={pressEnd} onPointerLeave={pressEnd}
        onClick={(e) => { if (e.detail && press.current?.fired) { press.current = null; return } onOpen() }}>
        <span className="t-body grow ellipsis">{title}</span>
        {s.pinned && <span className="sb-pin" role="img" aria-label={t('已置顶')} title={t('已置顶')}><Icon name="pin" size={12} /></span>}
        {unread && <><i className="sb-unread" aria-hidden /><span className="sr-only">{t('未读')}</span></>}
      </button>
      <div className="sb-row-more">
        <Menu fixed label={t('「{0}」的更多操作', title)} open={menu} onOpenChange={setMenu} items={sessionMenuItems(s, act, () => setEdit(s.title || ''))} />
      </div>
    </div>
  )
}

/** 「Bot」区（bots 模块，非主 Bot，点进单聊）和「群聊」区（groups 模块，栏头「新建群聊」）；设置里勾了合并显示就并成「Bot 与群聊」一区（collab §3.7）。模块关着整区不画 */
function BotsGroups({ sid, page, open }: { sid: string | null; page: string; open: (p: string, q?: Record<string, string>) => void }) {
  // 顺序照 Figma「8b Bot 与群聊」D1/D2：选项卡下面先「Bot」再「群聊」；合并时栏头 + 弹「新建 Bot / 新建群聊」
  const bots = useBots()
  const groups = useGroups()
  const [merged] = useMerged()
  const others = (bots.data ?? []).filter((b) => !b.is_main && !b.archived)
  const gs = (groups.data ?? []).filter((g) => !g.archived)
  if (!bots.on && !groups.on) return null
  const newBot = () => open('settings', { p: 'bots', b: 'new' })
  const newGroup = groups.on ? (
    <button className="icon-btn" onClick={() => open(NEW_GROUP)} aria-label={t('新建群聊')} title={modKeys(t('新建群聊（⌘⇧N）'))}
      aria-current={page === NEW_GROUP ? 'page' : undefined}><Icon name="plus" /></button>
  ) : null
  const botRows = bots.on && others.map((b) => <BotRow key={b.bot_id} b={b} current={b.session_id === sid} onOpen={() => open('chat', { s: b.session_id })} />)
  const groupRows = groups.on && gs.map((g) => <GroupRow key={g.group_id} g={g} current={g.session_id === sid} onOpen={() => open('chat', { s: g.session_id })} />)
  if (merged && bots.on && groups.on) return (
    <section className="sb-bg" aria-label={t('Bot 与群聊')}>
      <hr className="sb-sep" />
      <div className="sb-side-head"><h2 className="t-section grow">{t('Bot 与群聊')}</h2>
        <Menu fixed label={t('新建 Bot 或群聊')} icon="plus" items={[{ label: t('新建 Bot'), onSelect: newBot }, { label: t('新建群聊'), onSelect: () => open(NEW_GROUP) }]} />
      </div>
      <div className="sb-bg-list">
        {botRows}{groupRows}
        {groups.data && bots.data && !gs.length && !others.length && <p className="t-caption sb-empty">{t('还没有群聊，也没有别的 Bot')}</p>}
      </div>
    </section>
  )
  return (
    <>
      {bots.on && (
        <section className="sb-bg" aria-label={t('Bot')}>
          <hr className="sb-sep" />
          <div className="sb-side-head"><h2 className="t-section grow">{t('Bot')}</h2>
            <button className="icon-btn" onClick={newBot} aria-label={t('新建 Bot')} title={t('新建 Bot')}><Icon name="plus" /></button>
          </div>
          <div className="sb-bg-list">
            {botRows}
            {bots.data && !others.length && <p className="t-caption sb-empty">{t('除了主 Bot 还没有别的 Bot')}</p>}
          </div>
        </section>
      )}
      {groups.on && (
        <section className="sb-bg" aria-label={t('群聊')}>
          <hr className="sb-sep" />
          <div className="sb-side-head"><h2 className="t-section grow">{t('群聊')}</h2>{newGroup}</div>
          <div className="sb-bg-list">
            {groupRows}
            {groups.data && !gs.length && <p className="t-caption sb-empty">{t('还没有群聊')}</p>}
          </div>
        </section>
      )}
    </>
  )
}

function BotRow({ b, current, onOpen }: { b: Bot; current: boolean; onOpen: () => void }) {
  return (
    <button className="sb-row sq sb-bot-row" title={b.name} aria-current={current ? 'page' : undefined} onClick={onOpen}>
      <BotAvatar botId={b.bot_id} name={b.name} avatar={b.avatar} size="md" />
      <span className="t-body ellipsis">{b.name}</span>
      {b.label && <span className="t-caption sb-bot-label ellipsis">{b.label}</span>}
    </button>
  )
}

function GroupRow({ g, current, onOpen }: { g: Group; current: boolean; onOpen: () => void }) {
  const unread = (g.unread_count ?? 0) > 0
  return (
    <button className="sb-row sq sb-group-row" aria-current={current ? 'page' : undefined} onClick={onOpen}>
      {g.avatar ? <BotAvatar name={g.display_name} avatar={g.avatar} size="md" /> : <StackAvatars members={g.members} />}
      <span className="grow sb-group-text">
        <span className="t-body ellipsis">{g.display_name}</span>
        {g.snippet && <span className="t-caption ellipsis">{g.snippet}</span>}
      </span>
      {unread && <><i className="sb-unread" aria-hidden /><span className="sr-only">{t('未读')}</span></>}
    </button>
  )
}
