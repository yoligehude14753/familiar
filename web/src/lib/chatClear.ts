// 清空对话的确认框正文（chat.clear.preview，docs/design/chat-clear.md）；组件在 components/ClearChat.tsx
import { t as tr } from './i18n'

export interface ClearPreview { busy: boolean; queued: number; open: number }

/** 固定三句 + 按当下情况加的几句（正在回复、排着的）；preview 没取到就只说固定的。清空不再把任何卡带到新界面，open 不再单独说 */
export function clearLines(name: string, p: ClearPreview | null): string[] {
  return [
    tr('清空后这段对话里的消息都会收起，后台还在做的事做完会发到这里；10 分钟内可以撤销'),
    tr('{0} 不再记得这段对话里说过的内容，记忆和目标不受影响', name),
    tr('旧消息不会删除，搜索仍能找到'),
    ...(p?.busy ? [tr('正在回复的这一轮会先停下')] : []),
    ...(p?.queued ? [tr('排着的 {0} 条会在清空后接着发出', p.queued)] : []),
  ]
}

/** 清空后对话顶部那行「已清空 · 撤销」：还在撤销时间内、没在看清空前的、清空后用户还没发过消息（还没办完的事不算）时给 clear_id，否则 null */
export function undoRow(s: { clearId?: string | null; undoUntil?: number; wide?: boolean; messages: { role: string; kept?: boolean }[] }, now = Date.now()): string | null {
  if (!s.clearId || s.wide || !s.undoUntil || s.undoUntil <= now) return null
  return s.messages.some((m) => m.role === 'user' && !m.kept) ? null : s.clearId
}
