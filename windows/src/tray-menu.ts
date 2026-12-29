// 托盘：图标文件、菜单文案和菜单项转给页面的脚本。纯函数，测试直接调；建托盘在 tray.ts。
// 菜单同 macOS 菜单栏（MenuBar.swift / Shell.swift）：打开 / 新旁聊 / 设置… / 退出；分流页没有旁聊和设置，两项置灰。
import * as path from 'node:path'

/** nativeImage 只在 Windows 上读得了 .ico；其它平台（本机跑 smoke）用 tray.png，@2x 由 nativeImage 自己挑 */
export function trayIconFile(resources: string, platform: NodeJS.Platform): string {
  return path.join(resources, platform === 'win32' ? 'icon.ico' : 'tray.png')
}

export interface TrayLabels { open: string; newSide: string; settings: string; quit: string; update: (v: string) => string }

/** 菜单项的作用域：'core' 每一包都有；'group' 只在有团队功能的包里注册（无团队档整项不出现，不是置灰） */
export type TrayScope = 'core' | 'group'

export interface TrayItem {
  id: string
  label: string
  scope: TrayScope
  /** 这一项前面先来一条分隔线 */
  separator?: boolean
  /** false = 置灰（分流页上没有旁聊 / 设置）；缺省可点 */
  enabled?: boolean
}

/** 团队 / 项目入口（Group 计划）。这一版还没有团队菜单项，所以是空表；将来加项只要 scope: 'group'，
 *  无团队档由 trayItems 直接丢掉 —— 过滤位置已经就位，测试用注入表证明这一步真的在过。 */
export const GROUP_ITEMS: readonly TrayItem[] = []

/** 托盘菜单模板（数据驱动，tray.ts 只负责把它变成 Electron 的菜单项）：group=false 时 scope 'group' 的项一个都不注册 */
export function trayItems(o: {
  labels: TrayLabels
  /** 窗口里是入口页面（http/https）：旁聊 / 设置可点 */
  onEntry: boolean
  /** 下好等重启的新版；null = 没有更新项 */
  update?: string | null
  group: boolean
  /** 团队项（测试注入用；缺省 GROUP_ITEMS） */
  groupItems?: readonly TrayItem[]
}): TrayItem[] {
  const l = o.labels
  const head: TrayItem[] = [
    ...(o.update ? [{ id: 'update', label: l.update(o.update), scope: 'core' as const, separator: true }] : []),
    { id: 'open', label: l.open, scope: 'core' },
  ]
  const mid: TrayItem[] = [
    { id: 'newSide', label: l.newSide, scope: 'core', separator: true, enabled: o.onEntry },
    { id: 'settings', label: l.settings, scope: 'core', enabled: o.onEntry },
  ]
  const group = (o.group ? [...(o.groupItems ?? GROUP_ITEMS)] : []).map((it, i) => (i === 0 ? { ...it, separator: true } : it))
  return [...head, ...mid, ...group, { id: 'quit', label: l.quit, scope: 'core', separator: true }]
}

/** locale：包内 Core 的 locale 文件（package_core.mjs --locale）优先，没有就用系统语言 */
export function trayLabels(locale: string | undefined): TrayLabels {
  return /^en/i.test(locale ?? '')
    ? { open: 'Open Familiar', newSide: 'New Side Chat', settings: 'Settings…', quit: 'Quit', update: (v) => `Restart to update to ${v}` }
    : { open: '打开 Familiar', newSide: '新旁聊', settings: '设置…', quit: '退出', update: (v) => `重启并更新到 ${v}` }
}

/** 新旁聊：页面的 Ctrl+N 快捷键（web App.tsx）就是新旁聊，派发同一个按键 */
export const NEW_SIDE_SCRIPT = "window.dispatchEvent(new KeyboardEvent('keydown', { key: 'n', ctrlKey: true, bubbles: true, cancelable: true })); 1"
export const SETTINGS_SCRIPT = "location.hash = '#/settings'; 1"
