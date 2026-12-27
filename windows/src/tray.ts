import { Tray, Menu, app, BrowserWindow, nativeImage } from 'electron'
import type { MenuItemConstructorOptions } from 'electron'
import * as path from 'path'
import { logLine } from './exit-log'
import { FIRST_OPEN_URL } from './host'
import { VARIANT } from './variant'
import { GROUP_ENABLED } from './features'
import { NEW_SIDE_SCRIPT, SETTINGS_SCRIPT, trayIconFile, trayItems, trayLabels, type TrayItem } from './tray-menu'

let tray: Tray | null = null
let win: BrowserWindow | null = null
let locale: string | undefined
let menu: Menu | null = null
/** 下好、等你重启装上的新版：托盘菜单顶上多一项，常驻托盘不看窗口的人也看得到。
 *  只有真下好了一版（Updater.ready）才有这一项；off（这条路上没有更新服务）/ failed（连不上）/ latest 都没有更新项：
 *  托盘里本来就没有「检查更新」入口，于是也不会出现「检查更新失败」「已是最新」这种误导菜单项，
 *  没有更新服务这件事只在「设置 › 关于」上说一句（web lib/aboutUpdate.ts 按 state + reason）。 */
let pendingUpdate: { version: string; install: () => void } | null = null

export function setTrayUpdate(u: { version: string; install: () => void } | null): void {
  pendingUpdate = u
  refreshTrayMenu()
}

function reveal(w: BrowserWindow): void {
  if (w.isMinimized()) w.restore()
  w.show()
  w.focus()
}

// 首启和已连接页面共用同一 URL。只有已绑定的首页才接收菜单动作。
let hasSession = () => false
const onEntryPage = (url: string): boolean => url.split(/[?#]/, 1)[0] === FIRST_OPEN_URL && hasSession()

function toPage(script: string): void {
  const w = win
  if (!w || w.isDestroyed()) return
  reveal(w)
  if (onEntryPage(w.webContents.getURL())) void w.webContents.executeJavaScript(script).catch(() => {})
}

/** 换页后重建菜单：分流页上「新旁聊 / 设置…」置灰 */
export function refreshTrayMenu(): void {
  if (!tray || !win || win.isDestroyed()) return
  const w = win
  const l = trayLabels(locale)
  const onEntry = onEntryPage(w.webContents.getURL())
  // 模板是数据（tray-menu.ts 的 trayItems）：无团队档里 scope 'group' / 团队 / 项目项一个都不注册
  const click = (it: TrayItem): (() => void) => {
    switch (it.id) {
      case 'open': return () => reveal(w)
      case 'newSide': return () => toPage(NEW_SIDE_SCRIPT)
      case 'settings': return () => toPage(SETTINGS_SCRIPT)
      case 'quit': return () => { logLine('quit requested: tray menu'); app.quit() }
      default: return () => pendingUpdate?.install()
    }
  }
  const template: MenuItemConstructorOptions[] = []
  for (const it of trayItems({ labels: l, onEntry, update: pendingUpdate?.version ?? null, group: GROUP_ENABLED })) {
    if (it.separator) template.push({ type: 'separator' })
    template.push({ label: it.label, enabled: it.enabled ?? true, click: click(it) })
  }
  menu = Menu.buildFromTemplate(template)
  tray.setContextMenu(menu)
}

/** 返回托盘是否建成（图标缺失时会失败） */
export function createTray(mainWindow: BrowserWindow, opts: { locale?: string; hasSession: () => boolean }): boolean {
  const icon = nativeImage.createFromPath(trayIconFile(path.join(__dirname, '..', 'resources'), process.platform))
  // 空图标也能建出托盘，但看不见，关窗收进去就再也点不回来
  if (icon.isEmpty()) return false

  try {
    tray = new Tray(icon)
    win = mainWindow
    locale = opts.locale
    hasSession = opts.hasSession
    tray.setToolTip(VARIANT.productName)
    refreshTrayMenu()
    tray.on('click', () => reveal(mainWindow))
    return true
  } catch (err) {
    console.warn('Failed to create tray icon:', err)
    tray = null
    return false
  }
}

export function destroyTray(): void {
  if (tray) {
    tray.destroy()
    tray = null
  }
  win = null
  menu = null
}

/** smoke 用：托盘没建成时为 null */
export function trayMenu(): Menu | null {
  return tray ? menu : null
}
