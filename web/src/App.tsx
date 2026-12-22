// 外壳：桌面常驻侧栏（Sidebar，照 Muse 抽屉）/ 窄屏侧栏改为汉堡打开的抽屉 + 只有图标的底部 tab；顶层页顶上是 TopBar（A:shell），其下连接状态条；选项卡顺序本机保存，⌘1…、底栏、横扫同序
import { createContext, Fragment, lazy, Suspense, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from 'react'
import { webUpdateStore, type CoreClient } from './lib/client'
import { CONN_UI, connStuck } from './lib/net'
import { ChatStore, DRAFT } from './lib/chat'
import { CoreCtx, go, replaceRoute, useConn, useCore, useEvents, useQuery, useRoute } from './lib/core'
import { evictFiles } from './lib/fileFetch'
import { Icon } from './components/Icon'
import { Dialog, LoadingPage, ModuleOff, PageState, transition, useOffline } from './components/ui'
import { useModule, useModules, moduleOn } from './lib/modules'
import { diskHint, useDiskLevel } from './lib/disk'
import { depsHint, useDepsOk } from './lib/deps'
import { PageHeadCtx, PageMenuCtx, TopBar, type PageHead } from './components/TopBar'
import { modKeys, useCanHover, useDesktop, useMedia } from './lib/hover'
import { chromeOf, isSubPage, layoutOf } from './lib/layout'
import { Sidebar } from './components/Sidebar'
import { SettingsFrame, settingsSection } from './components/SettingsFrame'
import { NAV_MODULE, SETTINGS_PAGE_KEY, mainBar, navCurrent, openNav, reorderPinned, savePinned, settingsOwned, useNavPinned, type NavItem } from './lib/tabOrder'
import { Chat, openDraft } from './pages/Chat'
import { openSearch, usePaletteOpen } from './lib/searchNav'
import { restoreScroll, scrollKey, scrollMemory } from './lib/scrollMemory'
import { useLayer } from './lib/useLayer'
import { layerManager } from './lib/layerManager'
import { defaultBack, router } from './lib/router'
import { DataConfirmPrompt } from './components/DataConfirmPrompt'
import { ReconnectGate } from './components/ReconnectGate'
import { silentNaming } from './components/Naming'
import { WrongCore } from './components/WrongCore'
import { NEW_GROUP } from './lib/bots'
import { t } from './lib/i18n'
import { isMacShell, isNative, noteItems } from './lib/bridge'
import { ConnExits } from './components/OtherEntry'
import * as Lazy from './pages/lazy'
import { isEnterprise } from './config/edition'
import { groupEnabled, isGroupPage } from './config/group'
import { adminRouteOf } from '@enterprise-routes'

// Familiar Group 的 7 个路由（Group 计划 §3.5）：/projects、/p/:pid、/p/:pid/i/:it、/p/:pid/i/:it/review、
// /p/:pid/s/:sid、/p/:pid/members、/shared/:tok。地址是 #/ 后面的路径段（page 里带 /），集合见 config/group.ts 的 GROUP_ROUTES；
// 分发不在 App.tsx（写在 pages/Projects.tsx 的 GroupRoutePage），这样首包不因为多这 7 个路由而变大。
// 无团队版（VITE_GROUP=0）：@group-pages 别名指 group/pages-stub.tsx（渲染 null），那一族页面与 lib/group.ts 不进包。
import { GroupRoutePage } from '@group-pages'
// 企业版管理页（WP-01）：走 @enterprise-console 别名 —— enterprise 构建指向 enterprise/AdminConsole.tsx，
// standard 构建指向只有三行的 console-stub.tsx（渲染 null），所以 standard 产物里没有 Admin Console 的代码块和文案。
const AdminConsole = lazy(() => import('@enterprise-console').then((m) => ({ default: m.AdminConsole })))

const StoreCtx = createContext<ChatStore | null>(null)
export function useChat() {
  const s = useContext(StoreCtx)!
  useSyncExternalStore(s.subscribe, () => s.version)
  return s
}

/** 只拿 store 去发消息、不订阅消息流（灵感页「直接用」：别让别的会话的流式输出带着整页卡片重渲染） */
export function useChatStore() { return useContext(StoreCtx)! }

// 页面 -> 所属功能模块（docs/design/modules.md）：模块关着时导航不显示、路由显示「此功能已关闭」
const PAGE_MODULE: Record<string, string> = { ...NAV_MODULE, inspiration: 'inspiration', search: 'search', browser: 'browser', trash: 'trash', workflows: 'workflows', workflow_run: 'workflows', [NEW_GROUP]: 'groups' }
const pageOn = (page: string) => !PAGE_MODULE[page] || moduleOn(PAGE_MODULE[page])
// 主栏（lib/tabOrder.ts，存 Core、所有设备一致）：放进主栏且开着的功能，最多 5 个，侧栏 / 底栏只画这些；没放的从设置里进。可选功能按 hello_ok.modules 判断（日记默认关）；旧 Core 没有模块表时日记仍看 core.status.features.diaries
function useNavItems(): { nav: NavItem[]; on: (page: string) => boolean; reorder: (pages: string[]) => void } {
  const mods = useModules()
  const q = useQuery<{ features?: { diaries?: boolean }; modules?: unknown }>('core.status', {})
  const legacyDiaries = q.data && !q.data.modules ? q.data.features?.diaries === true : null
  const pinned = useNavPinned()
  const on = useMemo(() => (p: string) => (p === 'diaries' && legacyDiaries !== null ? legacyDiaries : p === 'diaries' ? mods.diaries?.enabled === true : pageOn(p)), [mods, legacyDiaries])
  const mb = useMemo(() => mainBar(pinned, on), [pinned, on])
  // 只改主栏里看得见的入口的相对顺序，功能关着的保留在后面
  const reorder = (pages: string[]) => savePinned(reorderPinned(mb.pinned, pages))
  return { nav: mb.bar, on, reorder }
}

export function App({ client, store: injected }: { client: CoreClient; /** main.tsx 建好的那一份 store：首次引导第 5 屏要用同一个实例发消息 */ store?: ChatStore }) {
  const store = useMemo(() => injected ?? new ChatStore(client), [injected, client])
  return (
    <CoreCtx.Provider value={client}>
      <StoreCtx.Provider value={store}>
        <RemovedGate><Shell /></RemovedGate><DataConfirmPrompt /><SilentNaming />
      </StoreCtx.Provider>
    </CoreCtx.Provider>
  )
}

/** 连上后静默告诉 Core「称呼问过了、用默认」（components/Naming.tsx silentNaming）：整屏的称呼阻断页已删，首启直达第一个 token */
function SilentNaming() {
  const c = useCore()
  const info = useConn()
  const up = info.state === 'connected' || info.state === 'local'
  useEffect(() => { if (up) void silentNaming(c) }, [c, up])
  return null
}

/** 令牌续不上、这台设备被移除、公网入口没有凭据：都收口到同一个整屏门 ReconnectGate（粘贴加入链接 / 去下载页）。
 *  6 位跨设备确认和登录口令已物理删除，这里没有「重新申请」「用口令登录」这类出口。 */
function RemovedGate({ children }: { children: ReactNode }) {
  const c = useCore()
  const info = useConn()
  if (info.error === 'removed' || info.error === 'needs_join') return <ReconnectGate removed={info.error === 'removed'} onDone={(s) => c.adopt(s)} />
  if (info.error === 'client_too_old' || info.error === 'core_too_old') return <VersionMismatch side={info.error === 'client_too_old' ? 'client' : 'core'} onRetry={() => c.retryNow(true)} />
  if (info.error === 'wrong_core') return <WrongCore client={c} />
  return <>{children}</>
}

/** 协议版本对不上（proto/CONTRACT.md「协议版本」）：说清该升级哪一端。浏览器里网页由 Core 提供，太旧就刷新拿新网页；App 里要升级 App */
function VersionMismatch({ side, onRetry }: { side: 'client' | 'core'; onRetry: () => void }) {
  if (side === 'core') return <PageState fill="screen" kind="info" alert graceMs={0} title={t('Familiar 服务器版本太旧')} text={t('这个 App 比 Familiar 服务器新，连不上。请先升级 Familiar 服务器（自己的服务器在服务器上更新 Familiar，用朋友共享的请让对方更新），再点重试。')} action={t('重试')} onAction={onRetry} />
  if (!isNative()) return <PageState fill="screen" kind="info" alert graceMs={0} title={t('界面版本太旧')} text={t('Familiar 服务器已经升级，刷新一下就能用上新网页。')} action={t('刷新')} onAction={() => location.reload()} />
  return <PageState fill="screen" kind="info" alert graceMs={0} title={t('这个 App 版本太旧')} text={t('Familiar 服务器已经升级，这个 App 连不上了。请先把 App 升级到最新版，再点重试。')} action={t('重试')} onAction={onRetry} />
}

/** 管理页已下线（D7 15 项 5 组）：老链接 / 老入口（#/admin）落到 设置 › 关于 › 开发者选项 的「功能模块」，不留白屏 */
function AdminMoved() {
  useEffect(() => { replaceRoute('settings', { p: 'developer' }) }, [])
  return null
}

function Shell() {
  useEvents(['files.deleted'], (e) => evictFiles((e.payload as { file_ids?: string[] })?.file_ids ?? []))
  const { page: rawPage } = useRoute()
  // 版本门控（WP-01）：enterprise 下 #/admin/* 归企业版管理页（见下面的 adminRoute）；
  // standard 下这些 page 一律不可达 —— 直接当默认页（聊天）处理，既不渲染 AdminConsole，也不给它们注册模块 id
  const page0 = isEnterprise() ? rawPage : rawPage.startsWith('admin/') ? 'chat' : rawPage
  // 团队门控（变体契约）：无团队版（VITE_GROUP=0）下 Group 页面（config/group.ts 的 GROUP_ROUTES）同样一律不可达 ——
  // 深链落回聊天，不报错、不白屏；要渲染的那一类页面在下面用同一个常量收口
  const page = !groupEnabled && isGroupPage(page0) ? 'chat' : page0
  const adminRoute = adminRouteOf(page)
  const { nav: NAV, on: navOn, reorder } = useNavItems()
  const paletteOpen = usePaletteOpen()
  const skey = scrollKey(page, useRoute().q)
  // 切页：先停写回，恢复这个页面上次的位置（没记过回顶部），恢复完再开始记（G9-11）
  useLayoutEffect(() => {
    const el = document.getElementById('page')
    setScrollKey(skey)
    if (!el || !skey) return
    setScrollSettling(true)
    return restoreScroll(el, scrollMemory.get(skey), () => setScrollSettling(false))
  }, [skey])
  const modules = useModules()
  const searchOn = modules.search?.enabled !== false
  const projectOff = (page === 'projects' || page.startsWith('p/')) && modules.project?.enabled === false
  const store = useChat()
  const pending = store.pendingApprovals()
  const canHover = useCanHover()
  const [help, setHelp] = useState(false)
  const route = useRoute()
  // 页面 ⋯ 菜单（SH-06）：当前页登记的取项函数；函数放在对象里，避免被 setState 当成更新器调用
  const [menuReg, setMenuReg] = useState<{ g: (() => any[]) | null }>({ g: null })
  const menuRef = useRef(menuReg); menuRef.current = menuReg
  const reg = useMemo(() => ({ set: (g: (() => any[]) | null) => setMenuReg({ g }), get: () => menuRef.current.g }), [])
  // 桌面工具栏（TopBar desk）：页面报的标题 + 工具槽（usePageHead）
  const [head, setHead] = useState<PageHead | null>(null)
  const [tools, setTools] = useState<HTMLElement | null>(null)
  const headReg = useMemo(() => ({ tools, set: setHead }), [tools])
  // 窄屏抽屉（SH-02）：汉堡打开侧栏；Esc、切页、点遮罩关闭；打开时焦点进侧栏，关闭后回汉堡。
  // Esc 与切页关闭都交给唯一的浮层栈（lib/layerManager）：抽屉入栈后一次 Esc 只关它，切页按默认 routePolicy='close-on-route' 自动关，
  // 这里不再自己注册 window keydown，也不再手写「路由变化关抽屉」的 effect（F-02 / F-08 的根因）
  const narrow = useMedia('(max-width: 760px)')
  const [drawerOpen, setDrawer] = useState(false)
  const drawer = narrow && drawerOpen
  const hamburger = useRef<HTMLElement | null>(null)
  const sideWrap = useRef<HTMLDivElement>(null)
  const closeDrawer = () => setDrawer(false)
  const drawerZ = useLayer(drawer, { kind: 'drawer', id: 'app-drawer', onClose: closeDrawer })
  useLayoutEffect(() => {
    if (!narrow) { hamburger.current = null; setDrawer(false); return }
    if (drawer) { sideWrap.current?.querySelector<HTMLElement>('button:enabled, [href], input:enabled')?.focus(); return }
    const trigger = hamburger.current
    hamburger.current = null
    if (trigger && (document.activeElement === document.body || sideWrap.current?.contains(document.activeElement))) {
      const target = trigger.isConnected && trigger.getClientRects().length ? trigger : document.getElementById('page')
      target?.focus({ preventScroll: true })
    }
  }, [drawer, narrow])
  const openDrawer = () => {
    if (!narrow) return
    hamburger.current = document.querySelector<HTMLElement>('.nav-menu, .tb-hamburger')
    setDrawer(true)
  }
  // 胶囊第二行（SH-05，文案归 A:chat-status）：聊天页看当前会话，其他页看主聊天；草稿页没有
  const sid = page === 'chat' ? route.q.get('s') : null
  const busy = sid === DRAFT ? 'idle' : store.busy(sid)
  const activity = busy === 'needs_approval' ? t('等你确认') : busy === 'working' ? (store.waitNote(sid) || t('努力工作中')) : null
  // 仅聊天展示助手状态栏。其他页面的标题和操作由页面本身提供。
  const desk = useDesktop()
  const layout = layoutOf(page, route.q)
  const chrome = chromeOf(page, route.q)
  const topLevel = chrome === 'chat'
  // 在旁聊 / 草稿页里点「主要聊天」（底栏、⌘1）也回主聊天（sidechat S-06）
  const groupsOn = useModule('groups')
  const nav = (p: string) => { if (!navCurrent(p, page, route.q) || isSubPage(page, route.q) || p === 'chat') transition(() => openNav(p)) }
  // 从设置里打开的功能页（日记、目标…）套设置分栏，点开详情也留在右栏；离开这一页就不再套
  const owned = settingsOwned(page)
  useEffect(() => { if (!owned) sessionStorage.removeItem(SETTINGS_PAGE_KEY) }, [owned])
  const inSettings = (node: ReactNode) => (owned ? <SettingsFrame top={![...route.q.keys()].length}>{node}</SettingsFrame> : node)
  // 设置域的侧栏（BUG-10 / BUG-33 统一两栏）：设置本身 / 从设置打开的功能页 / 从设置进的记忆页，≥761px 时侧栏原地换成 5 组设置目录
  const settingsDir = page === 'settings' ? settingsSection(route.q.get('p'))
    : page === 'memory' ? (sessionStorage.getItem('pam.memory.from') === 'settings' ? 'memory' : null)
    : owned
  // 页面级返回（⌘[ / Esc）：有浮层就让浮层栈去关（layerManager 的 capture 监听已经先接过那次 Esc，这里只是兜底，不重复返回），
  // 没有浮层就走唯一导航原语 router.back：本会话还有来源历史就 history.back()，直接进深链就用 defaultBack 的静态父页兜底。
  // 不再用 document.querySelector('.overlay, .cmdk-overlay, [role="menu"]') 猜有没有弹层，也不再去点页头上那个「返回」按钮（F-04 / F-05 / F-09）
  const pageBack = (): boolean => {
    if (layerManager.hasOpenLayers()) return false
    // 迁移期 useRoute 的 q 还是 URLSearchParams：构 RouteLocation 时转成普通对象（重复 key 后一个为准，与 parseHash 同一宽容度）
    router.back(defaultBack({ page, q: Object.fromEntries(route.q) }))
    return true
  }
  useEffect(() => {
    const k = (e: KeyboardEvent) => {
      const mod = e.metaKey || e.ctrlKey
      const typing = !!(e.target as HTMLElement).closest?.('input,textarea,[contenteditable]')
      // ⌘K / Ctrl+K：桌面开关命令面板，手机进搜索页并聚焦；已在搜索页就全选输入框（不关闭）。macOS 原生菜单“搜索…”也转发到这里
      if (mod && e.key.toLowerCase() === 'k' && searchOn) { e.preventDefault(); if (page === 'search') window.dispatchEvent(new Event('pam:search-focus')); else openSearch(undefined, true); return }
      // ⌘[ / Esc：返回上一级（同 macOS 的后退）。Esc 只在没有弹层、不在输入框、不在聊天里时生效（聊天里 Esc 留给关引用 / 菜单）；
      // 弹层开着时这次 Esc 已经被 layerManager 吃掉，到不了这里
      if ((mod && e.key === '[') || (e.key === 'Escape' && !mod && !typing && !e.defaultPrevented && layout !== 'chat')) {
        if (e.isComposing) return
        if (pageBack()) { e.preventDefault() }
        return
      }
      // ⌘A 不在输入框里：只选当前这段正文（光标所在的消息 / 文档），不把侧栏、按钮一起选成蓝色（Mac MC4）
      if (mod && e.key.toLowerCase() === 'a' && !typing && desk) { e.preventDefault(); selectHere(); return }
      // ⌘⇧N 新建群聊（groups 模块开着时，照 Grok sand.newGroupChat）
      if (mod && e.shiftKey && e.key.toLowerCase() === 'n' && groupsOn) { e.preventDefault(); transition(() => go(NEW_GROUP)); return }
      // ⌘N 浏览器会拦成新窗口；WKWebView / 桌面壳里能拿到。⌘⇧O 作备用
      if (mod && (e.key.toLowerCase() === 'n' || (e.shiftKey && e.key.toLowerCase() === 'o'))) { e.preventDefault(); newSide(); return }
      if (mod && /^[1-9]$/.test(e.key) && +e.key <= NAV.length) { e.preventDefault(); nav(NAV[+e.key - 1].page); return }
      if (!typing && !mod && e.key === '?') { e.preventDefault(); setHelp(true) }
    }
    window.addEventListener('keydown', k); return () => window.removeEventListener('keydown', k)
  })
  const newSide = () => transition(() => openDraft()) // 新旁聊草稿页（sidechat S-01/S-02）
  // 桌面：点在不可选的界面上（空白、侧栏行、页头）清掉正文里的选区，同原生 App；按钮、链接、菜单不清（复制等操作要用到选区）
  useEffect(() => {
    if (!desk) return
    const down = (e: MouseEvent) => {
      if (e.button !== 0 || (e.target as Element).closest?.(`${SELECTABLE}, input, textarea, [contenteditable="true"], button, a, [role="menu"], [role="option"]`)) return
      getSelection()?.removeAllRanges()
    }
    document.addEventListener('mousedown', down)
    return () => document.removeEventListener('mousedown', down)
  }, [desk])
  // 窄屏：主内容区左右快速横扫切换入口（聊天页里不启用，避免和抽屉/选择文字冲突）
  const sw = useRef<{ x: number; y: number; t: number } | null>(null)
  const onTouchStart = (e: React.TouchEvent) => {
    sw.current = null
    if (!narrow || page === 'chat' || e.touches.length !== 1 || e.defaultPrevented || layerManager.hasOpenLayers()) return
    const target = e.target as Element
    if (target.closest('input, textarea, select, [contenteditable], [role="slider"], [role="dialog"], [role="menu"]')) return
    for (let el: Element | null = target; el && el !== e.currentTarget; el = el.parentElement) {
      if (el.scrollWidth > el.clientWidth && /^(auto|scroll|overlay)$/.test(getComputedStyle(el).overflowX)) return
    }
    sw.current = { x: e.touches[0].clientX, y: e.touches[0].clientY, t: Date.now() }
  }
  const onTouchEnd = (e: React.TouchEvent) => {
    const s0 = sw.current; sw.current = null
    if (!s0 || !narrow || e.touches.length || e.defaultPrevented || layerManager.hasOpenLayers()) return
    const dx = e.changedTouches[0].clientX - s0.x, dy = e.changedTouches[0].clientY - s0.y
    if (Math.abs(dx) < 70 || Math.abs(dy) > 40 || Date.now() - s0.t > 500) return
    const i = NAV.findIndex((n) => navCurrent(n.page, page, route.q)); if (i < 0) return
    const j = i + (dx < 0 ? 1 : -1); if (j >= 0 && j < NAV.length) nav(NAV[j].page)
  }
  return (
    <div className="shell" data-window={isNative() ? undefined : true}>
      <a className="skip" inert={drawer} href="#page" onClick={(e) => { e.preventDefault(); document.getElementById('page')?.focus() }}>{t('跳到主要内容')}</a>
      {/* 抽屉与遮罩的层号由浮层栈给（drawerZ）：遮罩低一层，保持原 CSS calc(--z-side - 1) 的关系；
          同一个 z 的话 DOM 靠后的遮罩会盖住抽屉本身 */}
      <div className={'side-wrap' + (drawer ? ' open' : '')} ref={sideWrap} inert={narrow && !drawer}
        role={drawer ? 'dialog' : undefined} aria-modal={drawer || undefined} aria-label={drawer ? t('主导航') : undefined} style={{ zIndex: drawerZ }}>
      <Sidebar onNavigate={drawer ? closeDrawer : undefined} nav={NAV} mainId={store.mainId} pending={pending} onReorder={reorder} onNewSide={newSide} onSearch={searchOn ? () => (page === 'search' ? window.dispatchEvent(new Event('pam:search-focus')) : openSearch()) : undefined}
        onArchive={() => transition(() => go('archived'))}
        settings={settingsDir !== null ? { active: settingsDir, back: () => router.back({ page: 'chat' }) } : undefined} />
      </div>
      {drawer && <div className="side-scrim" onClick={closeDrawer} aria-hidden="true" style={{ zIndex: drawerZ - 1 }} />}
      {/* 窄屏底部 tab（桌面隐藏，用上面的侧栏）：照 Muse 只有图标，选中实心，没有角标（同 Android、Muse M11/M12；待批准看胶囊「需要你批准」和抽屉里的计数）；设置从抽屉底部进（SH-07、SH-10） */}
      <nav className="nav" inert={drawer} aria-label={t('主导航')}>
        {narrow && !topLevel && <button className="nav-item nav-menu" onClick={openDrawer} aria-label={t('打开菜单')} aria-haspopup="dialog" aria-expanded={drawer}><Icon name="menu" size={24} /></button>}
        {NAV.map((n) => {
          const on = navCurrent(n.page, page, route.q)
          return (
            <button key={n.page} className="nav-item" aria-current={on ? 'page' : undefined} onClick={() => nav(n.page)} aria-label={n.label} title={canHover ? n.label : undefined}>
              <Icon name={n.icon} size={26} fill={on} />
            </button>
          )
        })}
      </nav>
      <div className="main" inert={drawer}>
        {/* 横条在顶栏之上：放在顶栏和旁聊页头之间会把页头和顶栏劈开（SV9） */}
        <ConnBar />
        <UpdateBanner />
        <DiskBar />
        <DepsBar />
        {topLevel && <TopBar activity={activity} status={busy} background={store.get(sid === DRAFT ? null : sid).background ?? 0} pending={pending} needsApproval={pending > 0 && busy !== 'needs_approval'} onMenu={openDrawer} menu={menuReg.g} head={head} toolsRef={setTools} />}
        <main className="page" id="page" tabIndex={-1} onTouchStart={onTouchStart} onTouchEnd={onTouchEnd} onTouchCancel={() => { sw.current = null }} onScroll={onPageScroll}>
          <PageMenuCtx.Provider value={reg}>
          <PageHeadCtx.Provider value={topLevel ? headReg : null}>
          <div className="page-anim" key={page} data-layout={layout}>
            {projectOff ? (
              <PageState kind="info" graceMs={0} title={t('此功能已关闭')} action={t('功能模块')}
                onAction={() => go('settings', { p: 'developer' })} />
            ) : !(page === 'diaries' ? navOn('diaries') : pageOn(page)) ? <ModuleOff /> : <>
            <Suspense fallback={<LoadingPage />}>
            {page === 'chat' && <Chat />}
            {/* 企业版管理页：只有 enterprise 构建的 ADMIN_ROUTES 才可能命中（standard 下 adminRoute 恒 null，这段永远不挂） */}
            {adminRoute && <AdminConsole />}
            {page === 'feed' && inSettings(<Lazy.Feed />)}
            {page === 'ideas' && <Lazy.Ideas />}
            {page === 'inspiration' && <Lazy.Inspiration />}
            {page === 'goals' && inSettings(<Lazy.Goals />)}
            {page === 'artifacts' && inSettings(<Lazy.Artifacts />)}
            {page === 'diaries' && inSettings(<Lazy.Diaries />)}
            {page === 'settings' && <Lazy.Settings />}
            {page === 'memory' && (sessionStorage.getItem('pam.memory.from') === 'settings' ? <SettingsFrame top={![...route.q.keys()].length}><Lazy.Memory /></SettingsFrame> : <Lazy.Memory />)}
            {/* #/admin 已随 D7 收口下线（功能开关回到 设置 › 关于 › 开发者选项）：别处还有 go('admin', …) 的老入口，落回设置里的开关页，不留白屏 */}
            {page === 'admin' && <AdminMoved />}
            {page === 'search' && <Lazy.Search />}
            {page === 'archived' && <Lazy.Archived />}
            {page === 'trash' && <Lazy.Trash />}
            {page === 'browser' && <Lazy.Browser />}
            {(page === 'workflows' || page === 'workflow_run') && inSettings(<Lazy.Workflows />)}
            {page === NEW_GROUP && <Lazy.NewGroup />}
            {/* Group 页面（团队项目那一族）：无团队版下不注册、也不进包（@group-pages 指空壳），这条恒不成立 */}
            {groupEnabled && isGroupPage(page) && <GroupRoutePage page={page} />}
            </Suspense>
            </>}
          </div>
          </PageHeadCtx.Provider>
          </PageMenuCtx.Provider>
        </main>
      </div>
      {help && <Dialog title={t('快捷键')} onClose={() => setHelp(false)}>
        <dl className="keys">
          {[['⌘K', t('搜索')], [t('⌘[ 或 Esc'), t('返回上一级')], [t('⌘N（备用 ⌘⇧O）'), t('新旁聊')], ...(groupsOn ? [['⌘⇧N', t('新建群聊')]] : []), [`⌘1 … ⌘${NAV.length}`, NAV.map((n) => n.label).join(' / ')], ...(isMacShell() ? [['⌘,', t('设置')]] : []), ['Enter / Shift+Enter', t('发送 / 换行')], ['/', t('输入框里：斜杠命令；产物页：搜索')], ['↑ ↓ Tab', t('斜杠命令与菜单里选择')], ['Esc', t('关闭弹层、抽屉、引用')], ['?', t('显示本帮助')]].map(([k, v]) => <Fragment key={k}><dt><kbd>{modKeys(k)}</kbd></dt><dd>{v}</dd></Fragment>)}
        </dl>
      </Dialog>}
      {paletteOpen && <Suspense fallback={null}><Lazy.CommandPalette /></Suspense>}
    </div>
  )
}

/** 当前页的返回键改由 <Shell> 里的 pageBack 统一处理（layerManager.hasOpenLayers + router.back），不再查 DOM */
const SELECTABLE = '.bubble, .ap-doc, .ap-pv-text, .ap-code-body, .selectable'
function selectHere() {
  const sel = getSelection(); if (!sel) return
  const n = sel.anchorNode
  const host = (n instanceof Element ? n : n?.parentElement)?.closest(SELECTABLE)
  if (!host) { sel.removeAllRanges(); return }
  const r = document.createRange(); r.selectNodeContents(host); sel.removeAllRanges(); sel.addRange(r)
}
let scrollSettling = false // 切页后恢复位置期间，滚动事件不写回记录
let curScrollKey = ''
export const setScrollKey = (k: string) => { curScrollKey = k }
export const setScrollSettling = (v: boolean) => { scrollSettling = v }
/** 页头吸顶后下沿画分隔线：滚离顶部时给 .page 打 data-scrolled（desktop.css） */
function onPageScroll(e: React.UIEvent<HTMLElement>) {
  const el = e.currentTarget, on = el.scrollTop > 2
  if (on !== el.hasAttribute('data-scrolled')) el.toggleAttribute('data-scrolled', on)
  if (!scrollSettling) scrollMemory.save(curScrollKey, el.scrollTop)
}

/** 普通浏览器：Core 换了新的 web 构建后，顶部横幅「已更新到新版本，点击刷新」+ 这次更新的条目（lib/client.ts checkWebBuild）；样式同连接条。壳内由原生提示，不出现 */
function UpdateBanner() {
  const u = useSyncExternalStore(webUpdateStore.subscribe, webUpdateStore.get)
  if (!u) return null
  const items = noteItems(u.notes)
  return (
    <div className="connbar local update-banner t-caption" role="status">
      <span className="dot info" />
      <div className="grow">
        <div>{u.version ? t('已更新到新版本 {0}，点击刷新', u.version) : t('已更新到新版本，点击刷新')}</div>
        {items.length > 0 && <ul className="update-notes">{items.map((x, i) => <li key={i}>{x}</li>)}</ul>}
      </div>
      <button onClick={() => location.reload()}>{t('刷新')}</button>
    </div>
  )
}

/** 磁盘低水位提示（lib/disk.ts，docs/design/storage.md）：样式同连接条，ok 不出 */
function DiskBar() {
  const msg = diskHint(useDiskLevel())
  return msg ? <div className="connbar t-caption" role="status"><span className="dot warn" /><span className="grow">{msg}</span></div> : null
}

/** 本机核新依赖没装上、用上一版环境起（lib/deps.ts，docs/design/deps-mirror.md）：样式同磁盘条，装好了不出 */
function DepsBar() {
  const msg = depsHint(useDepsOk())
  return msg ? <div className="connbar t-caption" role="status"><span className="dot warn" /><span className="grow">{msg}</span></div> : null
}

/** 顶部连接条（onboarding-empty §8.1/§8.2，A:chat-status S10）：横条居左，文字 span.grow 占满剩余宽度、「立即重试」在行尾，两者间距 ≥12；
 *  已连接不显示；5 s 内连上不显示；没联网单独说；连不上（30 s 或连续 5 次失败，lib/net.ts CONN_UI）才给重试。不出现 Core、地址、id、秒数、次数 */
function ConnBar() {
  const c = useCore()
  const info = useConn()
  const offline = useOffline()
  const up = info.state === 'connected' || info.state === 'local'
  const [, tick] = useState(0)
  // 没连上时每秒重算一次（同 Android ConnBanner）。「等了多久」从 c.downSince 算：回前台 / 切网 / 点「立即重试」时重新起算，门槛见 lib/net.ts CONN_UI
  // manual：点过「立即重试」，本轮不再给安静期，条立刻回到「正在连接…」作为反馈（不消失，免得像是已连上）
  const manual = useRef(false)
  useEffect(() => { if (up) { manual.current = false; return } const h = setInterval(() => tick((n) => n + 1), 1000); return () => clearInterval(h) }, [up])
  // S7 切回云端：同一页里从本机切回，或原生换页时带来的 back_on_cloud 时间戳（macOS），显示 8 s
  const prev = useRef(info.state)
  const [backAt, setBackAt] = useState<number>(() => Number((window as any).__PAM_NATIVE__?.back_on_cloud) || 0)
  useEffect(() => { if (prev.current === 'local' && info.state === 'connected') setBackAt(Date.now()); prev.current = info.state }, [info.state])
  const backLeft = backAt + 8000 - Date.now()
  useEffect(() => { if (backLeft <= 0) return; const h = setTimeout(() => tick((n) => n + 1), backLeft + 50); return () => clearTimeout(h) }, [backAt])
  const restartBar = <div className="connbar t-caption" role="status"><span className="dot info" /><span className="grow">{t('服务即将重启，正在做的事会在重启后接着做。')}</span></div>
  if (info.state === 'connected' && info.restarting) return restartBar
  if (info.state === 'connected')
    return backLeft > 0 ? <div className="connbar ok t-caption" role="status"><span className="dot ok" /><span className="grow">{t('已切回云端。')}</span></div> : null
  if (info.state === 'local' && info.restarting) return restartBar
  if (info.state === 'local') {
    const by = c.answeredBy()
    const msg = by === 'mac' ? t('云端暂时连不上，现在由这台 Mac 回答。云端恢复后会自动切回。')
      : by === 'phone' ? t('云端暂时连不上，现在由这部手机回答。云端恢复后会自动切回。')
      : by === 'computer' ? t('云端暂时连不上，现在由这台电脑回答。云端恢复后会自动切回。')
      : t('云端暂时连不上，现在由备用设备回答。云端恢复后会自动切回。')
    return <div className="connbar local t-caption" role="status"><span className="dot info" /><span className="grow">{msg}</span></div>
  }
  const waited = c.downSince ? Date.now() - c.downSince : 0
  if (offline) return <div className="connbar t-caption" role="status"><span className="dot bad" /><span className="grow">{t('你现在没有联网，联网后会自动重新连接。')}</span></div>
  // 计划内重启断开的这段（CONN_UI.upgradeMs 内）不算连不上
  if (info.restarting === 'now' && waited < CONN_UI.upgradeMs) return <div className="connbar t-caption" role="status"><span className="dot info" /><span className="grow">{t('Familiar 正在升级，马上回来。')}</span></div>
  if (waited < CONN_UI.quietMs && !manual.current) return null
  const stuck = connStuck(waited, info.fails, info.error)
  // 只允许局域网 / 尝试太频繁：照实说，照常退避重试；登录类失败（auth）另给「重新登录」
  const why = info.error === 'lan_only' ? t('这台 Familiar 只允许局域网连接，回到同一个局域网后会自动重新连接。')
    : info.error === 'too_many' ? t('登录尝试太频繁，过几分钟会自动再试。') : null
  if (stuck || why)
    return (
      <div className="connbar t-caption" role="status">
        <span className="dot bad" /><span className="grow">{why ?? t('暂时连不上 Familiar，正在重试。')}</span>
        <button onClick={() => { manual.current = true; c.retryNow(true); tick((n) => n + 1) }}>{t('立即重试')}</button>
        {info.error === 'auth' && <button onClick={() => { manual.current = true; void c.relogin(); tick((n) => n + 1) }}>{t('重新登录')}</button>}
        <ConnExits />
      </div>
    )
  return <div className="connbar t-caption" role="status"><span className="dot warn" /><span className="grow">{info.state === 'reconnecting' ? t('正在重新连接…') : t('正在连接…')}</span></div>
}
