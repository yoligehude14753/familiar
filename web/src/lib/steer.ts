// 给在途的一轮 / 任务说话的小字（CONTRACT chat.steer.updated；M39 排队 / 插入、M46 给任务补充的话）：状态由 Core 推，字由端按状态写。
// 对象是正在跑的这一轮（target.kind=turn）用「插入」造句；对象是手机 / 浏览器任务说「送达」。用词见 docs/design/glossary.md「插入」。
import { t as tr } from './i18n'
import type { Steer, SteerState } from './types'

export const STEER_STATES: SteerState[] = ['queued', 'delivered', 'queued_for_next_turn', 'cancelled', 'rejected']

/** 这条话下面的小字；没有对象信息（只有 rejected）按「插入」说 */
export function steerNote(s: Steer | null | undefined): string | null {
  if (!s) return null
  // 任务补充：手机 / 浏览器 / 本机子任务都按「送达」说（不是并进当前这一轮）
  const task = s.target?.kind === 'phone' || s.target?.kind === 'browser' || s.target?.kind === 'subagent'
  switch (s.state) {
    case 'queued': return task ? tr('待送达') : tr('将插入当前这一轮')
    case 'delivered': return task ? tr('已送达') : tr('已插入')
    case 'queued_for_next_turn': return task ? tr('留给下一件') : tr('留到下一轮')
    case 'cancelled': return task ? tr('任务已停，没送达') : tr('没有插入')
    case 'rejected': return task ? tr('没送达') : tr('没能插入')
    default: return null
  }
}

/** 发送方式：设置里的两个选项、托盘每行的标记、修饰键发送的提示共用一套字 */
export type BusySend = 'queue' | 'steer'
export const busySendLabel = (b: BusySend) => (b === 'steer' ? tr('插入') : tr('排队'))
export const otherBusySend = (b: BusySend): BusySend => (b === 'steer' ? 'queue' : 'steer')
