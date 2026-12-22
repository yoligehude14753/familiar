// 动态里「做好的结果」那条（unit.card，docs/design/cards.md）：回到对话跳哪、打开全文开哪个产物。纯逻辑，node 单测直接 import。
import type { FeedOutputCard } from './types'

/** 回到对话的路由：主聊天只带消息 id，旁聊带会话 id；缺消息 id 就只回会话 */
export function backRoute(c: FeedOutputCard): { page: 'chat'; q: Record<string, string> } | null {
  if (!c.session_id) return null
  const m: Record<string, string> = c.message_id ? { m: c.message_id } : {}
  return { page: 'chat', q: c.main ? m : { s: c.session_id, ...m } }
}

export const canOpen = (c: FeedOutputCard) => !!c.artifact_id
