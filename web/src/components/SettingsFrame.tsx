// 设置域的正文容器（BUG-10 / BUG-33 统一两栏）：目录不在这里画 —— ≥761px 时由外壳的 Sidebar 原地换成 5 组设置目录，
// ＜761px 时目录就是设置根页本身（点了进子页、子页自带返回键）。这里只负责正文版心（.set-pane）和「是不是分类第一层」的标记。
import type { ReactNode } from 'react'
import { go } from '../lib/core'
import { openMemory } from '../lib/memoryNav'
import { isOwnPage } from '../lib/settingsRows'
import { openFromSettings } from '../lib/tabOrder'
import './settings.css'

/** 子页 -> 侧栏目录里高亮的行（不在行表里的子页挂到它的上一级） */
const PARENT: Record<string, string> = { developer: 'about', share: 'model', legal: 'data-controls', 'import-memory': 'data-controls' }
export const settingsSection = (p: string | null) => (p ? PARENT[p] ?? p : null)

/** 设置根页的一行点了去哪：记忆是整页（从设置进，返回也回设置）、能移出主栏的功能进它自己的页面、其余是设置子页 */
export function openSetting(key: string) {
  if (key === 'memory') openMemory('settings')
  else if (isOwnPage(key)) openFromSettings(key)
  else go('settings', { p: key })
}

/** 正文容器：设置根页、设置子页、从设置打开的功能页 / 记忆页都套这一层（.set-pane 下的排版规则都按它落） */
export function SettingsFrame({ top, children }: { top: boolean; children: ReactNode }) {
  return <div className="set-pane" data-top={top ? '' : undefined}>{children}</div>
}
