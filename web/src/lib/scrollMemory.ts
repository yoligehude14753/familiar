// 主栏列表页的滚动位置记忆（页面切换与加载审计 G9-11）：.page 是同一个滚动容器，切页不会自己归零，回到列表页也不会回到原来看到的位置。
// 规则：只记列表页（动态、目标、产物、日记、点子、灵感）；key = 页面 + 查询里决定内容的参数（详情参数 g/a/i 等不同就是不同的页）；
// 离开页面时记下位置，回来时恢复，没记过就回到顶部；恢复期间的滚动事件不覆盖记录（内容还没撑开时浏览器会把位置夹到 0）。
export const SCROLL_PAGES = new Set(['feed', 'goals', 'artifacts', 'diaries', 'ideas', 'inspiration'])
const MAX = 40

export const scrollKey = (page: string, q: URLSearchParams): string => (SCROLL_PAGES.has(page) ? `${page}?${[...q.entries()].filter(([k]) => k !== 'q').map(([k, v]) => `${k}=${v}`).sort().join('&')}` : '')

export function createScrollMemory() {
  const m = new Map<string, number>()
  return {
    save(key: string, top: number) { if (!key) return; m.delete(key); m.set(key, Math.max(0, Math.round(top))); if (m.size > MAX) m.delete(m.keys().next().value as string) },
    get(key: string): number { return key ? (m.get(key) ?? 0) : 0 },
    size: () => m.size,
  }
}
export const scrollMemory = createScrollMemory()

/** 恢复到 top：内容还没撑开（懒加载页、数据还在取）就隔一帧再试，最多 ~700ms，到位或超时都收手；返回取消函数 */
export function restoreScroll(el: HTMLElement, top: number, onDone?: () => void): () => void {
  let n = 0, stop = false, raf = 0
  const step = () => {
    if (stop) return
    el.scrollTop = top
    if (Math.abs(el.scrollTop - top) <= 1 || top === 0 || ++n > 42) { onDone?.(); return }
    raf = requestAnimationFrame(step)
  }
  step()
  return () => { stop = true; cancelAnimationFrame(raf) }
}
