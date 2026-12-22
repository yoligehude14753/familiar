// 审批卡在聊天里的位置（cards-approval CA-04，与 Android ApprovalRows.build 同一规则）：插在发起它的那条助手消息后面（那条没显示就挂到它前面最近一条显示的消息）；
// 历史不含没正文的工具步（chat.history 跳过）、定时任务等送审的卡没有 message_id：都按时间挂到它之前最近一条显示的消息后，和实时时位置一致。
// 比显示出来的消息都早的：待批的放末尾（要用户处理）；已决定的到顶了放最前，没到顶先不画，往上翻到那里再出现（0.3.9.1 冒烟 A8：旧卡堆在末尾、盖住最新消息）。
import type { Approval, Message } from './types'

/** 同 format.toDate 的口径（小于 1e12 的数按秒），这里只要毫秒数；不引 format（它带 DOMPurify） */
export const epochMs = (v: string | number | null | undefined) => (v == null ? 0 : +new Date(typeof v === 'number' && v < 1e12 ? v * 1000 : v) || 0)

/** 清空对话之后还画不画这张审批卡：等批的照画（要用户处理），清空前已决定的不画；clearedAt 为空（没清空过 / 正在看清空前的消息）全画 */
export const showAfterClear = (a: Approval, clearedAt: number | null | undefined) => !clearedAt || a.status === 'pending' || epochMs(a.created_at) > clearedAt

export function anchorApprovals(visible: Message[], messages: Message[], cards: Approval[], atTop: boolean) {
  const vis = new Set(visible.map((m) => m.message_id))
  const at = new Map<string, string>()
  let lastVis: string | null = null
  for (const m of messages) { if (vis.has(m.message_id)) lastVis = m.message_id; else if (lastVis) at.set(m.message_id, lastVis) }
  const by = new Map<string, Approval[]>(); const head: Approval[] = []; const tail: Approval[] = []
  const byTime = (v?: number) => {
    const ts = epochMs(v)
    if (!ts) return undefined
    let h: string | undefined
    for (const m of visible) { if (epochMs(m.created_at) <= ts) h = m.message_id; else break }
    return h
  }
  for (const a of cards) {
    const host = a.message_id && vis.has(a.message_id) ? a.message_id : (a.message_id && at.get(a.message_id)) || byTime(a.created_at)
    if (host) by.set(host, [...(by.get(host) ?? []), a])
    else if (a.status === 'pending' || !a.created_at) tail.push(a)
    else if (atTop) head.push(a)
  }
  return { by, head, tail }
}
