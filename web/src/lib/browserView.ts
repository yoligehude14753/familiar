// 云浏览器查看器顶部那行连接提示（pages/Browser.tsx，vnc 页 postMessage 的 conn / reason，CONTRACT「vnc 页参数」）。
// conn 以第一帧像素画到画布为准：握手完成前后都是 connecting；8 s 没画面 slow（vnc 页自己垫了最近一张截图）；
// 30 s 还没有 failed + reason=no_frame，要说清「实时画面一直没传过来」而不是「连接已断开」（0.3.7 A7：慢公网链路上以前是纯黑屏、没任何提示）。
// 用法：connNote(m.conn, m.reason) → 文字 | undefined（不显示）；failed 时宿主另加「重新连接」按钮。canTakeover(bt)：卡片和查看器要不要给「接管」
import { t } from './i18n'
import type { BrowserTaskRecord } from './types'

export function connNote(conn: string | undefined, reason?: string): string | undefined {
  switch (conn) {
    case 'connecting': return t('正在连接…')
    case 'reconnecting': return t('正在重新连接…')
    case 'slow': return t('实时画面还没传过来，先显示截图…')
    case 'failed': return reason === 'no_frame' ? t('实时画面一直没传过来，可能是网络太慢') : t('连接已断开')
    case 'gone': return t('这个浏览器已经关闭')
    default: return undefined
  }
}

// 能接管的显示态（同 Core manager.TAKEOVER_STATES、Android BrowserTask.LIVE）。含 completed：任务做完但窗口还开着时，用户打开它多半是想接着自己操作，
// 以前这时一个接管入口都没有（bugs-0.3.9 A2）。老 Core 对已完成的任务回 takeover_allowed=false，照样不显示
const TAKEOVER_STATES = new Set(['working', 'waiting', 'needs_you', 'paused', 'failed', 'completed'])

/** 接管：可预览、Core 允许、显示态可接管（手动窗口除外）、有实时画面（vnc_available=false 时没有输入通道，BU-12）、不在用户控制中 */
export const canTakeover = (bt: BrowserTaskRecord) =>
  !!bt.preview_available && !!bt.takeover_allowed && (TAKEOVER_STATES.has(bt.display_status || '') || bt.owner_kind === 'user') && bt.vnc_available !== false && bt.control_owner !== 'user'
