// 点子忽略的撤销计时（规格 ideas-detail D16）：详情页 ⋯ → 忽略，立刻返回并藏起该卡，5 秒内可撤销（悬停、窗口不在前台时暂停），提示条关掉才发 ideas.feedback dismiss。
// 提交挂在全局提示条上（onClose），离开详情页、切到别的页都照常提交；目标页「主动发现」的建议栏用 usePendingDismiss() 过滤。
import { useSyncExternalStore } from 'react'
import type { CoreClient } from './client'
import { toast } from '../components/ui'
import { t as tr } from './i18n'

const UNDO_MS = 5000
let pending: ReadonlySet<string> = new Set()
const subs = new Set<() => void>()
const set = (f: (s: Set<string>) => void) => { const n = new Set(pending); f(n); pending = n; subs.forEach((s) => s()) }

export const usePendingDismiss = () => useSyncExternalStore((s) => { subs.add(s); return () => { subs.delete(s) } }, () => pending)

export function dismissIdea(c: CoreClient, idea_id: string, title: string) {
  if (pending.has(idea_id)) return
  set((s) => s.add(idea_id))
  // 提示条关掉时才提交：它悬停 / 窗口不在前台时会暂停，单独计时会出现「点了撤销但其实已经忽略了」
  toast(tr('已忽略「{0}」', title.slice(0, 16)), {
    ms: UNDO_MS,
    action: { label: tr('撤销'), run: () => set((s) => s.delete(idea_id)) },
    onClose: (acted) => {
      if (acted) return
      c.request('ideas.feedback', { idea_id, kind: 'dismiss' })
        .catch(() => toast(tr('没能忽略，稍后再试'), { tone: 'bad' }))
        .finally(() => set((s) => s.delete(idea_id)))
    },
  })
}
