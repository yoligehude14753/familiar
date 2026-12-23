// 为聊天时间线整理进行中的动作、已完成的步骤和用时。保留原消息及事件字段。
import type { Message, ToolCall } from './types'
import { silentTool } from './toolStep'
import { t as tr } from './i18n'
import { spanText } from './span'

export interface Reasoning {
  reasoning_id: string
  text: string
  step?: number
  started_at?: number
  ended_at?: number | null // null = 还在想
  duration_ms?: number
}

/** turn.status（以及 agent.status / hello_ok.status 里的 turn）：这一轮此刻在做什么，工具阶段使用可见动作名 */
export interface TurnStatus { phase: 'thinking' | 'writing' | 'tool' | 'approval' | 'idle' | string; text: string; since?: number; tool_call_id?: string }

export type TraceItem = { kind: 'think'; r: Reasoning } | { kind: 'tool'; t: ToolCall }

/** 一条消息自己的思考和工具，按 step 排（同一步里思考在工具前面）；旧 Core 不带 step 时保持到达顺序 */
export function itemsOf(m: Message): TraceItem[] {
  const out: TraceItem[] = [
    ...(m.reasoning || []).filter((r) => r.text || r.ended_at == null).map((r) => ({ kind: 'think' as const, r })),
    ...(m.tools || []).filter((t) => !silentTool(t.name)).map((t) => ({ kind: 'tool' as const, t })),
  ]
  if (!out.every((x) => stepOf(x) != null)) return out
  return out.map((x, i) => ({ x, i })).sort((a, b) => stepOf(a.x)! - stepOf(b.x)! || (a.x.kind === b.x.kind ? a.i - b.i : a.x.kind === 'think' ? -1 : 1)).map((y) => y.x)
}
const stepOf = (x: TraceItem) => (x.kind === 'think' ? x.r.step : x.t.step)

/** 显示出来的助手消息 → 它前面这一段（上一条显示的消息之后、到它为止）的思考和步骤。
 *  实时：每一步挂在那一步的（可能隐藏的）助手消息上；刷新后 chat.history 已把同一轮没正文的中间步并到下一条有正文的回复上，两种都归到同一条 */
export function traceByShown(messages: Message[], shown: (m: Message) => boolean): Map<string, TraceItem[]> {
  const out = new Map<string, TraceItem[]>()
  let acc: TraceItem[] = []
  for (const m of messages) {
    if (m.role === 'user') { acc = []; continue }
    if (m.role === 'assistant') acc = [...acc, ...itemsOf(m)]
    if (shown(m)) { if (acc.length) out.set(m.message_id, acc); acc = [] }
  }
  return out
}

export const toolsOf = (items: TraceItem[]): ToolCall[] => items.flatMap((x) => (x.kind === 'tool' ? [x.t] : []))

/** 用时的写法：「8 秒」「3 分 05 秒」「1 小时 2 分」 */
export const fmtSpan = (ms: number | null | undefined): string => spanText(ms, { round: 'round', min: 1 })

/** 整段过程从第一件开始到最后一件结束用了多久；时间不全（旧历史没有工具时间）时按思考时长加起来，都没有就是 null */
export function spanMs(items: TraceItem[]): number | null {
  const starts: number[] = [], ends: number[] = []
  for (const x of items) {
    const a = x.kind === 'think' ? x.r.started_at : x.t.started_at
    const b = x.kind === 'think' ? x.r.ended_at : x.t.ended_at
    if (typeof a === 'number') starts.push(a)
    if (typeof b === 'number') ends.push(b)
  }
  if (starts.length && ends.length) { const d = Math.max(...ends) - Math.min(...starts); if (d > 0) return d }
  const think = items.reduce((n, x) => n + (x.kind === 'think' && x.r.ended_at != null ? x.r.duration_ms ?? 0 : 0), 0)
  return think > 0 ? think : null
}

/** 思考时间计入整段耗时。不展示模型的内部文本，也不给没有步骤的行加假入口。 */
export function collapsedLine(items: TraceItem[], end?: 'interrupted' | 'failed' | null): string {
  const count = items.filter(x => x.kind === 'tool').length
  const ms = spanMs(items)
  if (!count) return ms ? tr('思考了 {0} 秒', Math.max(1, Math.round(ms / 1000))) : ''
  return [tr('过程'), tr('{0} 步', count), fmtSpan(ms),
    end === 'interrupted' ? tr('已停止') : end === 'failed' ? tr('没做完') : '',
  ].filter(Boolean).join(' · ')
}

export const stepState = (t: ToolCall): 'running' | 'ok' | 'fail' => (t.status === 'running' ? 'running' : t.status === 'ok' ? 'ok' : 'fail')

/** 只用于公开来源标题、搜索词和文件名。工具参数、原始输出及报错不作为展示文字。 */
export function publicTarget(raw: unknown): string {
  if (typeof raw !== 'string') return ''
  const value = raw.trim()
  if (/[{}\r\n]|^\[|\b(?:prompt|\w+_id|(?:job|sip|run|task|msg|call|ses|art|file|node)_[\w-]+|[a-f\d]{12,})\b/i.test(value)) return ''
  return value
}

const ACTIONS: Record<string, string> = {
  cron: tr('定时任务'), tasks: tr('定时任务'), device: tr('设备'), phone: tr('手机'), computer: tr('电脑'),
  memory: tr('记忆'), forget: tr('记忆'), chat: tr('聊天记录'), context: tr('聊天记录'),
  browser: tr('浏览网页'), web_fetch: tr('浏览网页'), web_search: tr('搜索'),
  file: tr('查看文件'), read: tr('读取文件'), write: tr('修改文件'), edit: tr('修改文件'), artifact: tr('文件'),
  widget: tr('卡片'), exec: tr('执行命令'), message: tr('消息'), mail: tr('邮件'), contacts: tr('联系人'),
  calendar: tr('日历'), date: tr('日历'), goal: tr('目标'), user_goal: tr('目标'), idea: tr('点子'), feed: tr('动态'),
  subagent: tr('子任务'), workflow: tr('工作流'), permissions: tr('权限'), brief: tr('简报'), skill: tr('技能'),
  annual_report: tr('年度总结'),
}

/** 同一动作可能来自 cron.view，或来自 cron.use 的 action 字段。不能把 list 误写成已设置。 */
export function stepAction(tool: ToolCall): string {
  const [group, verb] = tool.name.replace(/^pam(?:__|\.)/, '').replace(/^memory_/, 'memory.').split('.')
  const action = tool.args?.action ?? verb
  if (group === 'cron' || group === 'tasks') {
    switch (action) {
      case 'view': case 'get': case 'list': case 'status': return tr('查看定时任务')
      case 'add': case 'create': return tr('设置定时任务')
      case 'update': case 'edit': return tr('调整定时任务')
      case 'delete': case 'remove': return tr('取消定时任务')
      case 'runs': return tr('查看运行记录')
    }
  }
  if (group === 'device' && action === 'list') return tr('查看设备')
  if (group === 'file' && (action === 'write' || action === 'edit')) return tr('修改文件')
  if (group === 'memory' && action === 'search') return tr('搜索记忆')
  if (group === 'annual_report') {
    switch (action) {
      case 'generate': return tr('生成年度总结')
      case 'usage': return tr('统计年度用量')
      case 'latest': return tr('读取年度总结')
      case 'reangle': case 'restyle': return tr('切换年报视角')
    }
  }
  if (group === 'web_search' || tool.web?.kind === 'search' || tool.name === 'browser.search') {
    const query = publicTarget(tool.web?.query ?? tool.args?.query)
    return query ? tr('{0}：{1}', tr('搜索'), query) : tr('搜索')
  }
  if (group === 'read' || tool.name === 'file.read') {
    const filename = publicTarget(tool.args?.path ?? tool.args?.file).split(/[\\/]/).pop()
    return filename ? tr('{0}：{1}', tr('读取文件'), filename) : tr('读取文件')
  }
  return ACTIONS[group] ?? tr('操作')
}

export function stepOutcome(tool: ToolCall): string {
  if (stepState(tool) !== 'fail') return ''
  if (tool.status === 'denied') return tr('已拒绝')
  if (tool.status === 'cancelled') return tr('已停止')
  if (/^(cron|tasks)\b/.test(tool.name) && /没有这个定时任务|找不到这个定时任务|(?:job|task) not found/i.test(tool.label ?? '')) return tr('没有找到这个定时任务')
  return tr('没成功')
}

/** 状态栏只使用阶段、工具活动名和公开文件名，避免把待执行命令或工具内部动作直接发到聊天里。 */
export function statusText(st: TurnStatus | null | undefined, running?: ToolCall, fallback?: (t: ToolCall) => string): string {
  if (st?.phase === 'approval') return tr('等你确认')
  if (st?.phase === 'thinking') return tr('正在思考…')
  if (st?.phase === 'writing') return tr('整理回复')
  if (running) return fallback?.(running) || stepAction(running)
  if (st?.phase === 'tool') return tr('正在处理…')
  return tr('正在思考…')
}
