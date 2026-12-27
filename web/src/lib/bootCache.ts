// 冷启动首屏：主聊天最近的消息、会话列表存在本机（localStorage，按账号），重启后连上 Core 之前先显示，连上后被 chat.history / sessions.list 覆盖。
// 这里没有身份名：顶栏胶囊离线兜底用的名字在 localStorage 'pam.identity'（lib/core.tsx 的 useIdentity / readIdentityCache），
// 本文件的每一格都只是 {owner, main, sessions}——查「顶栏为什么显示旧名」不用看这里（2026-12-09 真机定位结论）。
// 只存已写完的消息（最多 BOOT_MSGS 条）、会话列表前 BOOT_SESSIONS 条；整体超过 MAX_CHARS 不存；换了账号不读上一个账号的；被移除、退出登录时整份删掉（bootClear）。
import type { Message, Session } from './types'

export const BOOT_CACHE_KEY = 'pam.boot.v1'
export const KEY = BOOT_CACHE_KEY
export const BOOT_MSGS = 30
export const BOOT_SESSIONS = 80
const MAX_CHARS = 400_000

interface Boot { owner: string; main?: Message[]; sessions?: Session[] }
type Slot = 'main' | 'sessions'

function read(owner: string | undefined): Boot | null {
  if (!owner) return null
  try {
    const b = JSON.parse(localStorage.getItem(KEY) || 'null') as Boot | null
    return b && b.owner === owner ? b : null
  } catch { return null }
}

export function bootGet(owner: string | undefined, slot: 'main'): Message[] | null
export function bootGet(owner: string | undefined, slot: 'sessions'): Session[] | null
export function bootGet(owner: string | undefined, slot: Slot): Message[] | Session[] | null {
  const v = read(owner)?.[slot]
  return Array.isArray(v) && v.length ? v : null
}

/** 写一格；另一格沿用同账号已存的 */
export function bootSet(owner: string | undefined, slot: Slot, v: Message[] | Session[]) {
  if (!owner) return
  const next: Boot = { ...(read(owner) ?? { owner }), owner, [slot]: slot === 'main' ? bootMessages(v as Message[]) : (v as Session[]).slice(0, BOOT_SESSIONS) }
  try {
    const s = JSON.stringify(next)
    if (s.length <= MAX_CHARS) localStorage.setItem(KEY, s)
  } catch { /* 无痕模式 / 存满 */ }
}

/** 这台设备被移除、退出登录（回分流页换入口）时清掉：被移除的设备上不留聊天内容（原则 28） */
export function bootClear(): boolean {
  try {
    localStorage.removeItem(KEY)
    return localStorage.getItem(KEY) === null
  } catch { return false }
}
/** Whether boot cache key currently exists (logout parity assertions). */
export function bootCachePresent(): boolean {
  try { return localStorage.getItem(BOOT_CACHE_KEY) !== null } catch { return false }
}

/** 要存的消息：去掉流式中 / 工具还在跑 / 发送失败的、还没等到 ack 的用户消息（正文可能还是 Core 要隐去的原文），留最后 BOOT_MSGS 条，本地状态字段不存 */
export function bootMessages(ms: Message[]): Message[] {
  return ms.filter((m) => !m.streaming && !m.stepping && !m.error && !(m.role === 'user' && m.message_id.startsWith('local_'))).slice(-BOOT_MSGS)
    .map(({ key: _k, fail_reason: _r, fail_detail: _d, no_resend: _n, ...m }) => m)
}
