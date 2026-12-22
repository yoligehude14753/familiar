// 搜索入口的状态（从 pages/Search.tsx 拆出来）：⌘K 命令面板开关与上次的查询、进搜索页前的来源页、返回恢复用的 key。
// 为什么拆：App 外壳（主包）要用 openSearch / usePaletteOpen，不能为此把整个搜索页及它引用的产物页、点子页拉进主包；搜索页本身（pages/Search.tsx）按需加载。
import { useSyncExternalStore } from 'react'
import { go } from './core'
import { DESKTOP_Q } from './hover'

export const BACK_KEY = 'pam.search_back' // 点结果前记下：查询、滚动位置、展开过的组及条数，返回时恢复（S03）
export const searchState = { origin: '', prevHash: '', curHash: typeof location !== 'undefined' ? location.hash : '' }
if (typeof window !== 'undefined') window.addEventListener('hashchange', () => { searchState.prevHash = searchState.curHash; searchState.curHash = location.hash })
export const isSearch = (h: string) => h.startsWith('#/search')
/** 命令面板（桌面）：开关和上次的查询放这里，外壳挂一个 CommandPalette（按需加载）订阅 */
export const pal = { open: false, q: '' }
const palSubs = new Set<() => void>()
export const palSet = (open: boolean) => { if (pal.open !== open) { pal.open = open; palSubs.forEach((f) => f()) } }
export const usePaletteOpen = () => useSyncExternalStore((f) => { palSubs.add(f); return () => { palSubs.delete(f) } }, () => pal.open)
export const closePalette = () => palSet(false)
export const paletteMode = () => typeof window !== 'undefined' && !!window.matchMedia?.(DESKTOP_Q).matches

/** ⌘K、侧栏胶囊：桌面开关命令面板（已开着再按就收起，同 cmdk）；手机进搜索页——不带 q 时，若刚从某条结果回来（还留着返回状态），接着显示上次的查询和展开的组（S03；macOS 壳没有后退键） */
export function openSearch(q?: string, toggle = false) {
  if (paletteMode() && !isSearch(location.hash)) {
    if (q) pal.q = q
    if (toggle && pal.open) { palSet(false); return }
    if (pal.open) window.dispatchEvent(new Event('pam:search-focus'))
    palSet(true)
    return
  }
  if (!isSearch(location.hash)) searchState.origin = location.hash || '#/chat'
  if (!q) { try { q = (JSON.parse(sessionStorage.getItem(BACK_KEY) || 'null') as { q?: string } | null)?.q || '' } catch { q = '' } }
  go('search', q ? { q } : {})
}

