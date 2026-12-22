// 能否悬停（A:shell SH-10）：鼠标等能悬停的设备才给图标按钮加 title 悬停提示，触屏不加（读屏仍用 aria-label）
// 用法：const canHover = useCanHover(); <button title={canHover ? label : undefined}>
// 监听 (hover: hover) 变化：iPad 接鼠标、桌面切触屏模式时随之更新
// 桌面布局（useDesktop）：鼠标 / 触控板 + 侧栏常驻的宽度（同 styles.css 的 761 断点）；手机、平板触屏、Android WebView 都不算。
// styles.css 里的「桌面」媒体查询必须与 DESKTOP_Q 同式。
// 设置域（BUG-10 / BUG-33）：≥761px 侧栏常驻，进设置域时侧栏原地换成 5 组设置目录（不再有 1420px 三栏 / 180px 目录栏）
import { useSyncExternalStore } from 'react'

export const DESKTOP_Q = '(hover: hover) and (pointer: fine) and (min-width: 761px)'
/** 侧栏常驻的宽度（同 styles.css 的 761 断点）：设置域里侧栏换成设置目录，设置根页也默认打开第一项 */
export const SETTINGS_DIR_Q = '(min-width: 761px)'

/** 侧栏提示和快捷键帮助共用平台按键名称，实际按键同时接受 Meta 和 Ctrl。 */
export const modKeys = (k: string) => (/Mac|iPhone|iPad/.test(navigator.platform) ? k : k.replace(/⌘⇧/g, 'Ctrl+Shift+').replace(/⌘/g, 'Ctrl+'))

const subs = new Map<string, { mq: MediaQueryList | null; sub: (f: () => void) => () => void }>()
function entry(q: string) {
  let e = subs.get(q)
  if (!e) {
    const mq = typeof window !== 'undefined' && window.matchMedia ? window.matchMedia(q) : null
    e = { mq, sub: (f) => { mq?.addEventListener('change', f); return () => mq?.removeEventListener('change', f) } }
    subs.set(q, e)
  }
  return e
}
export function useMedia(q: string) {
  const e = entry(q)
  return useSyncExternalStore(e.sub, () => !!e.mq?.matches, () => false)
}
export const useCanHover = () => useMedia('(hover: hover)')
export const useDesktop = () => useMedia(DESKTOP_Q)
export const useSettingsDirectory = () => useMedia(SETTINGS_DIR_Q)
