// 手机任务卡（docs/design/phone-card.md，proto/CONTRACT.md「手机任务卡」）的纯逻辑：状态说法、用时、显示哪几步、
// 同一件事（run_id）一个会话里只画最新那张，以及哪些审批卡 / 选项卡已经收进手机卡里（不再单独画）。组件在 components/PhoneCard.tsx。
import { t as tr } from './i18n'
import { spanText } from './span'
import type { Approval, Message, Presentation, SteerState, ToolCall } from './types'

export type PhoneState = 'working' | 'choose' | 'approve' | 'hands_on' | 'queued' | 'stopping' | 'done' | 'not_done'
/** Core 给的统一状态词（jobs/registry.py）和没做成的结局：端上只照它们选文案，不自己从 state / outcome / held 推 */
export type PhoneTaskState = 'queued' | 'running' | 'paused' | 'awaiting_user' | 'succeeded' | 'failed' | 'cancelled'
export type PhoneOutcomeKind = 'stopped' | 'interrupted' | 'uncertain' | 'failed'

/** kind=steer：聊天里转给这件任务的一句话（Core task_steer），不是手机走的一步；state 是这句话送没送到（queued / delivered / …），字由端按状态写（lib/steer.ts） */
export interface PhoneStep { n: number; text: string; ts_ms?: number | null; kind?: 'steer'; as?: 'steer' | 'stop'; state?: SteerState }

/** Core phone_card.view：卡此刻的样子 */
export interface PhoneCardData {
  run_id: string
  /** Core 声明的「…」菜单（任务结束了才有删除项）；没有这个字段 = 旧 Core */
  menu?: unknown
  title: string
  app?: string | null
  state: PhoneState
  /** Core 算好的展示字段（M30）：状态词、是否结束、用时、要不要画小画面、没做成的结局、手机走过的步数 */
  task_state: PhoneTaskState
  ended: boolean
  elapsed_ms: number
  shows_screen: boolean
  outcome_kind: PhoneOutcomeKind | null
  steps_total: number
  started_ms: number
  ended_ms?: number
  steps: PhoneStep[]
  frame_ts?: number
  frame_w?: number
  frame_h?: number
  /** 没有画面时的原因（在手机屏幕前台做、后台屏还没出画面）；旧 Core 不给 */
  frame_note?: string
  /** choose：问题和选项；option_card 是 Core 出的那张选项卡（点按钮走同一套 chat.option.select） */
  question?: string
  options?: string[]
  option_card?: string | null
  /** queued / hands_on：那张选项卡上的按钮（排队的三按钮、好了 / 不做了） */
  card_options?: string[]
  /** hands_on：要你做什么；foreground：那一页已经放到手机屏幕上 */
  reason?: string
  foreground?: boolean
  /** hands_on：手机锁着屏 / 黑着屏 */
  locked?: boolean
  /** approve：等批的那张审批卡和按钮上的字 */
  approval_id?: string | null
  label?: string
  /** queued：排第几、前面是谁交办的哪件 */
  position?: number
  ahead?: { session?: string; goal?: string; doing?: string } | null
  /** done / not_done：结果一句话 */
  line?: string
}

/** 进行中最多先列几步（更早的点「前面还有 N 步」展开）。收着时每步最多 STEP_LINES 行，三步加起来和小画面差不多高（Mika 的卡片和小画面一样高）；
 *  展开后步骤栏限高、在卡里往上滚，卡本身不再跟着变长。Android 同名同值 PhoneCards.STEPS_SHOWN / STEP_LINES */
export const STEPS_SHOWN = 3
export const STEP_LINES = 2

export const ended = (d: PhoneCardData) => d.ended

/** 新旧两份卡合并（同 Android PhoneCardLogic.merge）：结束是终态，晚到的 watch 回包不能把已结束的卡翻回「进行中」（S14-F2） */
export const mergeCard = (prev: PhoneCardData | null | undefined, next: PhoneCardData): PhoneCardData =>
  prev && prev.ended && !next.ended ? prev : next

/** 卡顶上那行小字的状态说法（Mika CapsuleCards.status）：按 Core 的 task_state / outcome_kind 取界面文案；等你的三种（选 / 批 / 来）和排队、正在停下是业务阶段，看 state */
export function stateLabel(d: PhoneCardData): string {
  switch (d.task_state) {
    case 'paused': return tr('已暂停后台')
    case 'succeeded': return tr('已完成')
    case 'failed': case 'cancelled':
      return d.outcome_kind === 'stopped' ? tr('已停下') : d.outcome_kind === 'interrupted' ? tr('中断了') : d.outcome_kind === 'uncertain' ? tr('不确定做没做成') : tr('没做成')
    case 'queued': return d.position ? tr('排队中 · 第 {0} 个', d.position) : tr('排队中')
    case 'awaiting_user': return d.state === 'choose' ? tr('等你选') : d.state === 'approve' ? tr('等你批') : tr('要你来')
    default: return d.state === 'stopping' ? tr('正在停下') : tr('进行中')
  }
}

/** 用时：「12 秒」「3 分 05 秒」「1 小时 2 分」 */
export const elapsed = (ms: number | null | undefined): string => spanText(ms)

/** since：这份数据到手之后又过了多久（进行中的卡一秒一跳；结束的传 0）。用时的底数是 Core 给的 elapsed_ms */
export const subLine = (d: PhoneCardData, since = 0) => [stateLabel(d), elapsed(d.elapsed_ms + since)].filter(Boolean).join(' · ') // 旧 Core 没给 elapsed_ms：只写状态，不写 NaN

/** 卡上列哪几步：收着时最近 STEPS_SHOWN 步（旧的在上），展开时全部 */
export function shownSteps(d: PhoneCardData, all: boolean): { list: PhoneStep[]; hidden: number } {
  const steps = d.steps || []
  if (all || steps.length <= STEPS_SHOWN) return { list: steps, hidden: 0 }
  return { list: steps.slice(-STEPS_SHOWN), hidden: steps.length - STEPS_SHOWN }
}

/** 步骤框离底不到这么多 px 算「停在最新一步」：来了新步骤才跟着滚到底；他往上翻过就不拽回去。Android 同名 PhoneCards.STICK_SLACK_PX */
export const STICK_SLACK_PX = 24
export const nearBottom = (scrollTop: number, clientHeight: number, scrollHeight: number) => scrollHeight - clientHeight - scrollTop <= STICK_SLACK_PX

/** 这时候要不要小画面和步骤：进行中、等你都放（读不到画面时画占位）；排队的还没开始、结束后收成一行，都不放 */
export const showsScreen = (d: PhoneCardData) => d.shows_screen

/** 小画面的宽高比（宽/高）。无帧用本机型 2312DRA50C 的 1080×2400，不撑满；有帧用帧自己的尺寸（竖/横都照实），夹在 [0.3, 2] 防坏数据。
 *  卡上小画面的宽固定、高 = 宽 / 这个比，不跟旁边步骤文字的高度走（旁边变高只留白在下面，不撑大画面）。Android 同名同式 PhoneCards.previewAspect */
export const DEVICE_ASPECT = 1080 / 2400
export function previewAspect(w?: number | null, h?: number | null): number {
  if (!w || !h || !(w > 0) || !(h > 0)) return DEVICE_ASPECT
  return Math.min(2, Math.max(0.3, w / h))
}

/** 这时候要不要取画面：卡在视口里、页面没藏起来（窗口没焦点也算：用户常一边看手机一边看这里）、任务在手机上走着（排队的还没有画面） */
export const wantsFrames = (d: PhoneCardData, visible: boolean, shown: boolean) => visible && shown && d.shows_screen

/** 画面角上的字：这一帧之后手机走过的步数不超过 FRAME_BEHIND_OK 为「实时」，再多写「N 步前」（都按 Core 的时间比，不受本机时钟影响） */
export function frameTag(d: PhoneCardData, frameTs: number): string {
  const behind = (d.steps || []).filter((s) => s.kind !== 'steer' && (s.ts_ms || 0) > frameTs + FRAME_SLACK_MS).length
  return behind > FRAME_BEHIND_OK ? tr('{0} 步前', behind) : tr('实时')
}

/** 一步报上来和那一步的画面之间差这么一点不算落后 */
const FRAME_SLACK_MS = 1500
/** 截图模式的画面是做这一步之前看的那张，下一张要等下一步看屏幕时才有，所以落后一步是常态 */
const FRAME_BEHIND_OK = 1

/** 没有画面时占位上写的话 */
export const noFrameNote = (d: PhoneCardData) => d.frame_note || tr('画面稍后出现')

export const isPhoneTool = (t: ToolCall) => t.name === 'phone.use' && !!t.phone?.run_id

/**
 * 一个会话里每件手机任务只画最新那次 phone.use 的卡（run / reply / status 都可能带着同一个 run_id）：
 * 返回 run_id → 那次调用的 tool_call_id。
 */
export function latestPhoneCards(messages: Message[]): Map<string, string> {
  const out = new Map<string, string>()
  for (const m of messages) for (const t of m.tools || []) if (isPhoneTool(t)) out.set(t.phone!.run_id, t.tool_call_id)
  return out
}

/** 这条消息里要画手机卡的那几次调用 */
export const phoneToolsOf = (m: Message, latest: Map<string, string>) =>
  (m.tools || []).filter((t) => isPhoneTool(t) && latest.get(t.phone!.run_id) === t.tool_call_id)

/** 手机任务出的选项卡（排队三按钮 / 问你 / 交给你）：卡上已经有同样的按钮，单独那张不画 */
export const optionInPhoneCard = (p: Presentation, runs: Map<string, string>) => {
  const rid = (p.data as any)?.phone?.run_id
  return p.kind === 'option' && typeof rid === 'string' && runs.has(rid)
}

/** 手机任务等批的那张审批卡：嵌在手机卡里画，单独那张不画 */
export const approvalInPhoneCard = (a: Approval, runs: Map<string, string>) => {
  const rid = (a.card as any)?.phone_run
  return typeof rid === 'string' && runs.has(rid)
}

/** 这件事里他已经定过的：答过的问题（手机任务出的选项卡，选了哪个）和批过 / 拒过 / 过期的审批卡（按时间）。
 *  这些卡不单独画、嵌在手机卡里，所以卡进行中和结束后都要留着，点开能看回原文 */
export function decidedFor(runId: string, approvals: Approval[], cards: Presentation[]) {
  const asked = cards.filter((p) => p.kind === 'option' && (p.data as any)?.phone?.run_id === runId && (p.state as any)?.selectedText)
    .map((p) => ({ prompt: String((p.data as any)?.prompt || ''), picked: String((p.state as any).selectedText) }))
  const decided = approvals.filter((a) => (a.card as any)?.phone_run === runId && a.status !== 'pending')
    .sort((x, y) => Number(x.created_at ?? 0) - Number(y.created_at ?? 0))
  return { asked, approvals: decided }
}

/** 这张手机卡里该嵌哪张审批卡：Core 给了 approval_id 用它，没给按 phone_run 找待批的 */
export function approvalFor(d: PhoneCardData, list: Approval[]): Approval | undefined {
  if (d.state !== 'approve') return undefined
  const id = d.approval_id
  return (id ? list.find((a) => a.approval_id === id) : undefined) ?? list.find((a) => (a.card as any)?.phone_run === d.run_id && a.status === 'pending')
}

export type PayKeep = { index: number; qty: number }[]

/** 嵌在手机卡里的审批卡点了决定：去掉的商品、改的数量（keep）和独立卡一样随批准交给 Core，不然会按整单付 */
export const decideInPhone = (store: { decide: (id: string, decision: string, body?: string, scope?: string, keep?: PayKeep) => Promise<void> }) =>
  (a: Approval, decision: string, body?: string, scope?: string, keep?: PayKeep) => store.decide(a.approval_id, decision, body, scope, keep)

/** 选项卡上点的那一下：presentation 里第几个（1 起）；找不到返回 0 */
export function optionIndex(p: Presentation | undefined, text: string): number {
  const opts = ((p?.data as any)?.options || []) as { text?: string }[]
  return opts.findIndex((o) => (o?.text ?? '') === text) + 1
}

/** 收起后那一行：结果的一句话 */
export const resultLine = (d: PhoneCardData) => d.line || (d.state === 'done' ? tr('做完了') : d.outcome_kind === 'stopped' ? tr('停下了') : tr('没做成'))

/** 排队时那一句：前面是谁交办的哪件、做到哪 */
export function aheadLine(d: PhoneCardData): string {
  const a = d.ahead
  if (!a?.goal) return tr('手机上有别的事在做，前面的做完就开始')
  const who = a.session ? tr('{0}交办的', a.session) : ''
  return tr('手机正在做{0}「{1}」（{2}），这件排在后面', who, a.goal, a.doing || tr('刚开始'))
}

/** 点「停止」回了错：not_found = 这件早已结束（Core 已把卡收成终态并广播），不当成「没停下来」；其余才是真失败 */
export const stopAlreadyEnded = (e: unknown) => (e as { code?: string } | null)?.code === 'not_found'
