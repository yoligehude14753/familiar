// 一步回复的工具步状态（与 Android ChatLogic live / runningTool / settle 同规则）：Core 先发 message_done(status=tool_calls) 再逐个执行工具，
// 正文写完（streaming 收起）后这一步还在跑工具，用 stepping 单独记，活动行看它；回合结束 / 停止 / Core 确认空闲时收起。chat.history 不带 stepping
import type { Message, ToolCall } from './types'
import { t as tr } from './i18n'

/** 一闪而过、不值得说的工具（点表情、什么都不做、换形象状态）：不出活动行；avatar.* 同 Core QUIET_TOOLS */
export const silentTool = (name: string) => /(nothing_to_do|chat\.react)$/.test(name) || /^avatar\./.test(name)

/** 这条还在这一轮里进行：正文在写，或正文写完、这一步的工具还在跑 */
export const live = (m: Message) => !!m.streaming || !!m.stepping

/** 正在跑、要显示活动行的工具（chat-status S05）；浏览器执行卡已经出现时不再重复（卡片有自己的副标题，S05-5） */
export const runningTool = (m: Message): ToolCall | undefined => {
  if (!live(m)) return undefined
  const running = [...(m.tools || [])].reverse().find((t) => t.status === 'running')
  if (!running || silentTool(running.name)) return undefined
  if (/browse$/.test(running.name) && m.presentations.some((p) => p.kind === 'browser_task')) return undefined
  return running
}

/** 没有正文的工具步：工具跑着时显示（只剩活动行） */
export const stepShown = (m: Message) => !!m.stepping && (m.tools || []).some((t) => t.status === 'running')

/** 回合结束 / Core 确认空闲：不再流式、不再跑工具；没等到 reasoning_done 的思考段也算想完了 */
export const settle = (m: Message): Message => (live(m) ? { ...m, streaming: false, stepping: false, ...(m.reasoning?.some((r) => r.ended_at == null) ? { reasoning: m.reasoning.map((r) => (r.ended_at == null ? { ...r, ended_at: Date.now() } : r)) } : {}) } : m)

/** 手机任务卡（工具带 phone.run_id）不在点停止的瞬间自己画成已停：Core 会把这一轮派出的手机任务一起停，卡跟着 Core 推来的任务状态变，不记成「没拿到结果」 */
const stoppable = (t: ToolCall) => t.status === 'running' && !(t.name === 'phone.use' && t.phone?.run_id)

/** 被停下（本端点停止 / turn_done=cancelled）：还在跑的工具没跑完，记成 cancelled，不当成成功（K9，同 Core chat.history） */
export const stopTools = (m: Message): Message => (m.tools?.some(stoppable)
  ? { ...m, tools: m.tools.map((t) => (stoppable(t) ? { ...t, status: 'cancelled', summary: t.summary || tr('已停止，没拿到结果') } : t)) } : m)

/** 助手下一步开始（message_start）：Core 一步的工具全跑完才开下一步，前面还挂着的工具步收起（漏了 tool_completed 也不留着转） */
export const stepStarted = (list: Message[], mid: string): Message[] => list.map((m) => (m.message_id === mid || !m.stepping ? m
  : { ...m, stepping: false, tools: (m.tools || []).map((t) => (t.status === 'running' ? { ...t, status: 'ok' } : t)) }))
