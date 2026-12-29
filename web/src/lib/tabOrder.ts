// 主栏（侧栏选项卡 / 窄屏底栏 / ⌘1…）：放哪几个、什么顺序，存在 Core（nav.bar.get / nav.bar.set，proto/CONTRACT.md「主栏」），所有设备一致；
// 一台改了 Core 发 nav.bar.updated，其它设备跟着变。本机只存上次的结果当缓存（localStorage pam.nav.bar，Mac 壳另存一份，因为壳按线路换地址、localStorage 分开），
// 没连上时用缓存；老 Core 没有 nav.bar 时用默认四个。以前本机存的顺序（pam.tab_order、壳里的旧数组、0.3.9.3 早期的 @pin）不再当来源。
// 「开启功能」和「放到主栏」分开：开着的功能才出现在主栏；主栏最多 MAIN_BAR_MAX 个（含聊天），聊天固定。侧栏和底栏只画主栏；不在主栏的功能从设置里的那一行（或它自己的入口，如灵感的悬浮按钮）进。
// 用法：attachNavBar(c) 挂到连接上（main.tsx）；useNavPinned() 取主栏列表；mainBar(pinned, isOn) 算主栏；togglePin / reorderPinned 算新列表，savePinned 保存；resetPinned() 回到默认。
import { useSyncExternalStore } from 'react'
import { t } from './i18n'
import { nativePost, shellCan } from './bridge'
import { go } from './core'
import { groupEnabled, isGroupPage } from '../config/group'
import type { CoreClient } from './client'

export type NavItem = { page: string; label: string; icon: string }

/** 有自己一整页、能放主栏的功能（顺序 = 默认顺序） */
export const ALL_NAV: NavItem[] = [
  { page: 'chat', label: t('主要聊天'), icon: 'chat' },
  { page: 'feed', label: t('动态'), icon: 'feed' },
  { page: 'goals', label: t('目标'), icon: 'goal' },
  { page: 'memory', label: t('记忆'), icon: 'memory' }, // 人物是记忆页里的分区，放记忆就带上人物
  { page: 'inspiration', label: t('灵感'), icon: 'inspiration' },
  { page: 'skills', label: t('技能'), icon: 'tool' },
  { page: 'browser', label: t('浏览器'), icon: 'globe' },
  { page: 'workflows', label: t('工作流'), icon: 'list' },
  { page: 'projects', label: t('项目'), icon: 'folder' },
]
/** 主栏页 -> 所属功能模块（docs/design/modules.md）；不在表里的是基础功能（聊天、产物、记忆）。点子没有整页：并进目标页「主动发现」的建议栏。
 *  产物、日记（D7）已下线主栏入口：产物从设置 › 产物 进（它自己有一整页），日记整页随 D7 收口；旧 Core 存的这两项由 normPinned 丢掉 */
export const NAV_MODULE: Record<string, string> = { feed: 'feed', goals: 'goals', inspiration: 'inspiration', skills: 'skills', browser: 'browser', workflows: 'workflows', projects: 'project' }
export const MAIN_BAR_MAX = 5
/** 默认主栏锁死 3 栏（D7）：聊天、动态、目标 */
export const DEFAULT_PINNED = ['chat', 'feed', 'goals']
/** 已下线的主栏入口（D7）：主栏里存的旧值读到就丢，不再画，也不再放回去 */
const DROPPED_NAV = new Set(['artifacts', 'diaries'])

const CACHE_KEY = 'pam.nav.bar'
const MARK = '@core' // 缓存数组第一项：只认 Core 给过的结果，旧版本机存的顺序没有这个标记
const KNOWN = new Set(ALL_NAV.map((n) => n.page))

/** 规整：只留字符串、去重、聊天不在就补到最前。不认识的 id（新版加的页面）原样留着，画的时候跳过，存回 Core 时不丢 */
export function normPinned(v: unknown): string[] {
  const a = (Array.isArray(v) ? v : []).filter((x): x is string => typeof x === 'string' && !DROPPED_NAV.has(x)).filter((p, i, arr) => arr.indexOf(p) === i)
  return a.includes('chat') ? a : ['chat', ...a]
}
/** 缓存里读主栏：只认带 @core 标记的（Core 给过的）；旧版本机顺序、坏数据 → null（用默认） */
export function fromCache(v: unknown): string[] | null {
  return Array.isArray(v) && v[0] === MARK ? normPinned(v.slice(1)) : null
}
const readLocal = (): string[] | null => { try { return fromCache(JSON.parse(localStorage.getItem(CACHE_KEY) || 'null')) } catch { return null } }
const inShell = () => shellCan('tab_order')
/** 启动时的主栏：壳里缓存优先（各线路一致），再本机缓存，都没有 = null（默认） */
export function initialPinned(native: unknown, local: string[] | null, shell: boolean): string[] | null {
  return (shell ? fromCache(native) : null) ?? local
}

let cur: string[] | null = initialPinned((globalThis as any).__PAM_NATIVE__?.tab_order, readLocal(), inShell())
let client: CoreClient | null = null
let supported = true // 老 Core 回 unknown_method 后为 false：只在本机内存里改
const subs = new Set<() => void>()
const notify = () => subs.forEach((f) => f())

function setLocal(p: string[] | null) {
  cur = p ? normPinned(p) : null
  const v = cur ? [MARK, ...cur] : null
  try { if (v) localStorage.setItem(CACHE_KEY, JSON.stringify(v)); else localStorage.removeItem(CACHE_KEY) } catch { /* 存不上就只在这次生效 */ }
  if (inShell()) nativePost({ type: 'tab_order.set', order: v })
  notify()
}
/** Core 回来的设置（nav.bar.get / set 的返回、nav.bar.updated 的 payload）：custom=false 时清掉缓存（= 默认） */
export function applyRemote(s: { pinned?: unknown; custom?: boolean } | null | undefined) {
  if (!s || !Array.isArray(s.pinned)) return
  setLocal(s.custom === false ? null : s.pinned)
}

const attached = new WeakSet<CoreClient>()
/** 挂到连接上（main.tsx 里和 attachModules 一起）：每次连上拉一次 nav.bar.get；nav.bar.updated 直接替换 */
export function attachNavBar(c: CoreClient) {
  client = c
  if (attached.has(c)) return
  attached.add(c)
  c.on((e) => {
    if (e.event === '_connected') {
      c.request<{ pinned: string[]; custom: boolean }>('nav.bar.get', {}).then((s) => { supported = true; applyRemote(s) }, (err) => {
        if ((err as { code?: string })?.code === 'unknown_method') { supported = false; setLocal(null) } // 老 Core：用默认；断线、超时不算，留着缓存
      })
    } else if (e.event === 'nav.bar.updated') applyRemote(e.payload as any)
  })
}

export const loadPinned = (): string[] => cur ?? DEFAULT_PINNED
export function useNavPinned(): string[] { return useSyncExternalStore((f) => { subs.add(f); return () => { subs.delete(f) } }, loadPinned) }
/** 先在本机改（界面立刻变），再交给 Core；Core 拒了或没连上就重拉一次，以 Core 为准 */
export function savePinned(next: string[]) {
  setLocal(next)
  if (client && supported) client.request('nav.bar.set', { pinned: cur }).then(applyRemote, () => client?.request('nav.bar.get', {}).then(applyRemote as any, () => {}))
}
export function resetPinned() {
  setLocal(null)
  if (client && supported) client.request('nav.bar.set', { pinned: null }).then(applyRemote, () => {})
}

export type MainBar = { pinned: string[]; bar: NavItem[] }
/** 这份产物里能出现的导航入口：无团队版（VITE_GROUP=0）把 Group 的入口（项目）整条摘掉，
 *  主栏、底栏、⌘1…、设置里「主栏与功能」那张表都从这里取，所以只在这一处收口 */
export const navItems = (group: boolean): NavItem[] => (group ? ALL_NAV : ALL_NAV.filter((n) => !isGroupPage(n.page)))

/** isOn(page)：这个功能开着没有；group：这份产物有没有团队功能（真表由 mainBar 按 groupEnabled 传）。
 *  主栏 = 放了的、开着的、认识的、这份产物里有的入口，最多 MAIN_BAR_MAX 个 */
export function mainBarFor(pinnedIn: string[], isOn: (page: string) => boolean, group: boolean): MainBar {
  const pinned = normPinned(pinnedIn)
  const byPage = new Map(ALL_NAV.map((n) => [n.page, n]))
  const bar = pinned.filter((p) => KNOWN.has(p) && isOn(p) && (group || !isGroupPage(p))).slice(0, MAIN_BAR_MAX).map((p) => byPage.get(p)!)
  return { pinned, bar }
}
export function mainBar(pinnedIn: string[], isOn: (page: string) => boolean): MainBar {
  return mainBarFor(pinnedIn, isOn, groupEnabled)
}

/** 主栏有空位时补上设备，拖过后沿用它在可见项中的位置。已选满五项时仍从设置进入设备。 */
export function visibleMainTabs({ pinned, bar }: MainBar): NavItem[] {
  if (bar.length >= MAIN_BAR_MAX || bar.some(n => n.page === 'devices')) return bar
  const pages = bar.map(n => n.page)
  const saved = pinned.filter(p => p === 'devices' || pages.includes(p)).indexOf('devices')
  const goals = pages.indexOf('goals')
  const at = saved >= 0 ? saved : goals >= 0 ? goals + 1 : bar.length
  return [...bar.slice(0, at), { page: 'devices', label: t('设备'), icon: 'monitor' }, ...bar.slice(at)]
}

/** 放进 / 移出主栏。放进时主栏（开着的）已满回 'full'，不自动挤掉别的；聊天不能移出（回原样）。新放进的接在最后 */
export function togglePin(pinned: string[], isOn: (page: string) => boolean, page: string, on: boolean): string[] | 'full' {
  if (!on) return page === 'chat' ? pinned : pinned.filter((p) => p !== page)
  if (pinned.filter((p) => p !== page && KNOWN.has(p) && isOn(p)).length >= MAIN_BAR_MAX) return 'full'
  return [...pinned.filter((p) => p !== page), page]
}

/** 拖动后：shown 是主栏里看得见的新顺序，看不见的（功能关着、不认识）保留在后面 */
export const reorderPinned = (pinned: string[], shown: string[]) => [...shown, ...pinned.filter((p) => !shown.includes(p))]

/** 从设置里打开的功能页（日记、目标…，lib/settingsRows OWN_PAGE_ROWS）：桌面分栏时套在设置分栏右侧；换到别的页或从主栏进就不再套 */
export const SETTINGS_PAGE_KEY = 'pam.settings.page'
export const openFromSettings = (p: string) => { sessionStorage.setItem(SETTINGS_PAGE_KEY, p); go(p) }
export const settingsOwned = (page: string): string | null => {
  const k = sessionStorage.getItem(SETTINGS_PAGE_KEY)
  return k && (k === page || (k === 'workflows' && page === 'workflow_run')) ? k : null
}

/** 主栏和设置根页里的功能入口怎么打开：记忆从这里进算「别处」（返回回聊天，不套设置分栏）；技能是设置子页 */
export function openNav(p: string) {
  sessionStorage.removeItem(SETTINGS_PAGE_KEY)
  if (p === 'memory') sessionStorage.setItem('pam.memory.from', 'other')
  if (p === 'skills') go('settings', { p: 'skills' })
  else go(p)
}
export const navCurrent = (p: string, page: string, q: URLSearchParams) =>
  p === 'devices' ? devicesNavCurrent(page, q) : p === 'skills' ? page === 'settings' && q.get('p') === 'skills' : p === 'workflows' ? page === 'workflows' || page === 'workflow_run' : page === p
/** 设置内的设备页也高亮同一入口。 */
export const devicesNavCurrent = (page: string, q: URLSearchParams) =>
  page === 'devices' || (page === 'settings' && q.get('p') === 'devices')
