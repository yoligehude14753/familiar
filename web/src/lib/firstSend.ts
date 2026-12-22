// 连上之前先说的话（首次体验「先进聊天，手续后补」）：还在连接 / 等别的设备确认时，输入框已经能用（components/PreChat.tsx）。
// 发出的话先排在这里，连上后主聊天自动发出（pages/Chat.tsx）；只打了字没发的，原样放进主聊天输入框的草稿。
// 存 sessionStorage：刷新不丢，关掉标签页就不留。测试 web/test/firstSend.test.ts。
import { MAIN } from './chat'

const KEY = 'pam.first_send'
type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>
const ss = (): Store | null => { try { return sessionStorage } catch { return null } }

/** 排着等发的话；没有就是空串 */
export const queuedFirst = (s: Store | null = ss()): string => { try { return s?.getItem(KEY) ?? '' } catch { return '' } }

/** 再排一句：连上之前发了好几句就按行接在一起，作为一条消息发出 */
export function queueFirst(text: string, s: Store | null = ss()): string {
  const t = text.trim()
  const next = [queuedFirst(s), t].filter(Boolean).join('\n')
  if (t) try { s?.setItem(KEY, next) } catch { /* 存不上：这句只留在这一屏 */ }
  return next
}

/** 取走（只发一次） */
export function takeFirst(s: Store | null = ss()): string {
  const t = queuedFirst(s)
  try { s?.removeItem(KEY) } catch { /* ignore */ }
  return t
}

/** 只打了字还没发：放进主聊天输入框的草稿（Composer 挂载时读 pam.draft.<会话键>） */
export function keepDraft(text: string, s: Store | null = ss()) {
  try { if (text) s?.setItem('pam.draft.' + MAIN, text); else s?.removeItem('pam.draft.' + MAIN) } catch { /* ignore */ }
}
export const savedDraft = (s: Store | null = ss()): string => { try { return s?.getItem('pam.draft.' + MAIN) ?? '' } catch { return '' } }

/** 按时段的一句问候（本地写死，不过模型，零等待） */
export function greeting(hour: number, tr: (s: string) => string): string {
  if (hour < 5) return tr('夜深了')
  if (hour < 11) return tr('早上好')
  if (hour < 13) return tr('中午好')
  if (hour < 18) return tr('下午好')
  return tr('晚上好')
}
