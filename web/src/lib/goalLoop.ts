// 目标的「持续推进」（proto/CONTRACT.md goals.loop.update / goals.loop.runs / background.status，「loop 与系统预设目标」）：
// 数据形状、目标页 / 详情 / 后台总览共用的状态行、为什么醒、这一圈结果、内置作业名、用量的人话写法。
// 界面在 pages/Goals.tsx（列表行、「Familiar 自己在做的事」）、pages/GoalDetail.tsx（持续推进卡）、components/BackgroundPanel.tsx（后台总览）。
// 不依赖 DOM，测试：web/test/goalLoop.test.ts
import { lang, t as tr } from './i18n'
import { schedule, toDate, when } from './clock'
import type { BgPaid } from './bgPaid'
import type { EnvsStatus } from './runtimeEnv'
import type { ExitItem } from './discovery'
import type { GoalsPage } from './goalPages'
import type { ProjectSection } from './goalGroups'

const actionText: Record<string, string> = {
  'context.agent_sessions': lang === 'en' ? 'Search past chats' : '查询历史对话',
  'memory.search': tr('搜索记忆'),
  'exec.run': tr('执行命令'), 'system.run': tr('执行命令'),
  'fs.read': lang === 'en' ? 'Read file' : '读取文件', 'fs.write': lang === 'en' ? 'Write file' : '写入文件',
  'device.invoke': lang === 'en' ? 'Use device' : '操作设备',
  'goal.history': lang === 'en' ? 'Goal history' : '目标历史', 'chat.history': lang === 'en' ? 'Chat history' : '聊天记录',
  'chat.stream': lang === 'en' ? 'Message streaming' : '消息实时传输', 'chat.vet': lang === 'en' ? 'Message review' : '消息审核',
  'browser.browse': lang === 'en' ? 'Browse web pages' : '浏览网页', 'browser.submit': lang === 'en' ? 'Submit web form' : '提交网页表单',
  'phone.task.tap': lang === 'en' ? 'Tap phone screen' : '点击手机屏幕',
}
const actionToken = new RegExp('\\x60?\\b(?:device\\|\\|)?(' + Object.keys(actionText).map(key => key.replaceAll('.', '\\.')).join('|') + ')\\b\\x60?', 'g')
export const familiarName = (s: string) => s.replace(/\bPuse(?=\b|[A-Z0-9_])/g, 'Familiar')

/** 旧目标的进展、摘要和尝试记录包含工具调用原文。仅处理展示副本。 */
export function goalText(text: string): string {
  return familiarName(text)
    .replace(/(?:会话\s*|对话\s*|session\s+)?\x60?\bsession-[0-9a-f]+(?:-[0-9a-f]+)*\b\x60?(?: +(?=[\u4e00-\u9fff]))?/gi, lang === 'en' ? 'chat' : '对话')
    .replace(/device\.invoke describe\([^)]+\)/g, lang === 'en' ? 'View device information' : '查看设备信息')
    .replace(/[（(]device_id=[\w.-]+[）)]/g, '')
    .replace(actionToken, (_, name) => actionText[name])
    .replace(/往工作区外 exec/g, tr('在工作区外执行命令'))
    .replace(/被守卫拦下?(?:，没执行)?/g, tr('因权限限制未执行'))
}

/** 目录和二级页都按可见项目分组计数。分页未取齐时，后面的目标可能补入新组或改变父子关系。 */
export function projectCount(page: GoalsPage<unknown> | null, sections: ProjectSection<unknown>[]): number | null {
  if (page && page.total != null && page.goals.length < page.total) return null
  return sections.length
}

export type LoopStatus = 'active' | 'paused' | 'stalled' | 'failing' | 'finished'
export type LoopRunStatus = 'running' | 'succeeded' | 'failed' | 'cancelled' // 统一词（M44）；这一圈没做完 / 查过没有新东西在 reason_code（partial / quiet）
export type LoopTrigger = 'start' | 'schedule' | 'wake' | 'continue' | 'retry' | 'resume' | 'manual'
export type LoopOp = 'start' | 'pause' | 'resume' | 'stop' | 'run'
export type LoopSegment = { progress?: string; next?: string; cursor?: unknown; updated_at?: number | null }
/** Core 算好的展示字段（goals.get / goals.list 的 loop、background.status.loops[].loop，CONTRACT 的 loop.display）：端上只照它显示，不再从 status / running / next_run_at 自己判 */
export type LoopDisplayState = 'off' | 'paused' | 'stalled' | 'failing' | 'bg_held' | 'running' | 'spend_held' | 'scheduled' | 'due' | 'waiting_new_data' | 'active'
export type LoopFinish = 'done' | 'deadline' | 'goal_done' | 'stopped' | 'last_step_waiting' | 'last_step_taken' | 'last_step_declined'
export interface LoopNext { at_ms: number; local_date: string; local_time: string; day: 'today' | 'tomorrow' | 'later'; due: boolean }
export interface LoopDisplay { on: boolean; state: LoopDisplayState; tone: 'ok' | 'warn' | 'bad' | 'none'; can_resume: boolean; can_run_now: boolean; next: LoopNext | null; finish: LoopFinish | null; waiting_you: boolean; waiting_confirm?: boolean }
export interface GoalLoop {
  display?: LoopDisplay
  status: LoopStatus | string; reason?: string | null
  done_when?: string; until_at?: number | null; every?: string | null; on_new?: string[]; continuous?: boolean
  progress?: string; next?: string; tried?: string[]; segments?: Record<string, LoopSegment> | null
  rounds?: number; running?: boolean; next_run_at?: number | null; waiting_for?: string | null
  last_run?: { run_id: string; trigger: string; status: string; reason_code?: string | null; at: number; finished_at?: number | null; note?: string; error?: string | null; tokens?: number } | null
  tokens_today?: number; tokens_total?: number; stall?: number
  /** spend：用的是按量计费的云端 key，今天后台合计到了用户设的上限（明天再接着）；本机 / 自己的服务器 / 朋友分享的算力没有这个上限 */
  held?: 'spend' | null
  /** 从别的 AI 工具接过来、已经开做的目标：agent_history（还没开做的是后台候选，不是目标） */
  origin?: string | null
  /** 后台总暂停正管着它（只管 Familiar 自己的目标：系统预设、它自己建的跟进、从别的 AI 工具接过来的）；你自己开的目标恒为 false */
  bg_paused?: boolean
  /** 接过来的目标从哪来：工具、项目（目录名）、接过来的时间 */
  handoff?: Handoff | null
  /** 接过来的目标做到只差最后一步（reason=last_step）：等你定的四样和定了之后的结果 */
  last_step?: LastStep | null
}
export interface Handoff { tool: string; project: string; path?: string; since?: number | null }
/** state：waiting 等你定 / taken 替你做了 / declined 你说不要；progress 是卡上那一行（在做 / 办成了 / 没办成：原因），Core 写好的整句 */
export interface LastStep {
  did: string; where: string; step: string; effect: string
  /** 卡上两个按钮的字（模型交出时写的；空 = 没有这个按钮） */
  button?: string; no?: string; at?: number | null; item_id?: string | null; taken_at?: number | null
  state: 'waiting' | 'taken' | 'declined' | string
  progress?: { state: string; note?: string | null; label: string } | null
  /** 这张卡现在的版本与可见快照、当前尝试（goals.last_step 的 do 要带上它们） */
  card_revision?: number | null; action_snapshot?: unknown | null; active_attempt_id?: string | null
}
/** background.status.budget：own 本机或自己的服务器 / cloud 按量计费的云端 key / shared 朋友分享 / none */
/** bg_paid：「后台也用付费 key」开没开、今天用了多少（约多少钱）、到没到上限（lib/bgPaid，同 设置 › 模型）；tokens_today 是后台在付费 key 上今天的用量 */
export interface BgBudget { billing: 'own' | 'cloud' | 'shared' | 'none' | string; cloud_daily_tokens: number; cloud_default: number; tokens_today: number; bg_paid?: BgPaid }
export interface LoopRun { run_id: string; trigger: string; status: string; reason_code?: string | null; segment?: string | null; started_at: number; finished_at?: number | null; note?: string; error?: string | null; tokens?: number }
export interface BgJob {
  job_id: string; kind: string; name: string; schedule_key: string; next_run_at?: number | null; enabled?: boolean; running?: boolean
  last_run?: { status: string; reason_code?: string | null; at: number; error?: string | null } | null; bg_paused?: boolean
}
/** 这次暂停停下的一件（background.status halted）：kind ∈ job / loop / proactive / subagent / browser / command / phone */
export interface BgHalted { kind: string; name: string }
export interface HandoffCandidate { cand_id: string; name: string; tool: string; last_at: number; count: number; items: { title: string; missing: string }[] }
export interface HandoffProject { name: string; goal: string; progress: string; blocker: string; next: string; tools: string[]; last_at: number; open: string[] }
export interface Handoff { candidates: HandoffCandidate[]; projects: HandoffProject[] }
/** 候选里一件事的一行：标题，差什么写在后面 */
export const handoffItemLine = (x: { title: string; missing?: string }) => (x.missing ? `${x.title}${tr('（')}${x.missing}${tr('）')}` : x.title)
/** 项目现状里有内容的几行（目标、进展、卡点、下一步），空的不出；label 由调用方翻译 */
export function handoffProjectRows(p: HandoffProject, label: Record<'goal' | 'progress' | 'blocker' | 'next', string>): [string, string][] {
  return (['goal', 'progress', 'blocker', 'next'] as const).filter((k) => p[k]?.trim()).map((k) => [label[k], p[k].trim()] as [string, string])
}
export interface BgStatus {
  paused: boolean; foreground?: boolean; capacity?: number
  running: { kind: string; key: string; name?: string; started_at?: number }[]
  loops: { goal_id: string; title: string; system?: boolean; loop: GoalLoop | null; preset?: string | null; origin?: string | null; bg_paused?: boolean }[]
  jobs: BgJob[]
  budget?: BgBudget
  /** 从别的 AI 工具理出来、还没开做的后台候选有几件（不进目标页） */
  candidates?: number
  /** 理出来的产出：还在排的候选（每件几条事）和项目现状；用户能在这里看，也能说「不用接」（background.candidate_drop） */
  handoff?: Handoff
  /** 暂停时停什么、不停什么（Core 按实例语言给） */
  scope?: { stopped: string[]; kept: string[] }
  halted?: BgHalted[]
}

/** 这一项此刻被后台总暂停停着（Core 的 loop.display.state） */
export const bgHeld = (l: GoalLoop | null | undefined) => l?.display?.state === 'bg_held'

const HALT_KIND: Record<string, string> = {
  job: tr('后台作业'), loop: tr('持续推进'), proactive: tr('主动准备'), subagent: tr('子任务'), browser: tr('浏览器任务'), command: tr('后台命令'), phone: tr('手机任务'),
}
/** 停下的一件：「浏览器任务 · 查明天的天气」 */
export const haltedName = (h: BgHalted) => [HALT_KIND[h.kind] ?? '', h.name].filter(Boolean).join(' · ')

/** 云端 key 每日上限的几档（token；0 = 不限）：当前值不在里面就补进去 */
export function capOptions(cur: number): number[] {
  const opts = [500_000, 1_000_000, 2_000_000, 5_000_000, 10_000_000, 0]
  return opts.includes(cur) ? opts : [...opts.slice(0, -1), cur, 0].sort((a, b) => (a || Infinity) - (b || Infinity))
}

/** 开着的持续推进（Core 的 display.on；结束了的当没开：列表不标、详情给「让 Familiar 持续推进」入口） */
export const loopOn = (l?: GoalLoop | null): l is GoalLoop => !!l?.display?.on
/** 停下来的（自己停的也算），详情里「恢复」按钮出现 */
export const canResume = (l: GoalLoop) => !!l.display?.can_resume
/** 立即跑一圈：在推进中且这会儿没在跑 */
export const canRunNow = (l: GoalLoop) => !!l.display?.can_run_now

/** 下次运行的短写法：Core 按用户时区算好 day / local_date / local_time；今天「14:30」、明天「明天 09:00」、更远「11月14日 09:00」 */
export function nextAt(n: LoopNext): string {
  if (n.day === 'today') return n.local_time
  if (n.day === 'tomorrow') return tr('明天 {0}', n.local_time)
  const [, m, d] = n.local_date.split('-').map(Number)
  return `${tr('{0}月{1}日@@md', m, d, MONTH_EN[(m || 1) - 1])} ${n.local_time}`
}
const MONTH_EN = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** 下次运行那一格：正在做 / 下次 X / 在等新内容；停着的不写 */
export function nextText(l: GoalLoop): string {
  const d = l.display
  switch (d?.state) {
    case 'running': return tr('正在做…')
    case 'spend_held': return tr('今天云端 key 花到你定的上限了，我明天接着做')
    case 'scheduled': return d.next ? tr('下次 {0}', nextAt(d.next)) : ''
    case 'due': return tr('马上开始')
    case 'waiting_new_data': return tr('在等新内容')
    default: return ''
  }
}

/** 列表行 / 总览里的一行状态：按 Core 的 display.state 取界面文案 */
export function loopLine(l: GoalLoop | null | undefined): string {
  const d = l?.display
  if (!d?.on) return ''
  switch (d.state) {
    case 'paused': return tr('已暂停@@loop')
    case 'stalled': return tr('我卡住了，卡在哪看详情')
    case 'failing': return tr('我这边一直出错，原因看详情')
    case 'bg_held': return tr('持续推进中 · 后台已暂停')
    case 'running': return tr('正在做…')
    case 'spend_held': return tr('持续推进中 · 今天云端 key 花到你定的上限了，我明天接着做')
    case 'scheduled': return d.next ? tr('持续推进中 · 下次 {0}', nextAt(d.next)) : tr('持续推进中')
    case 'due': return tr('持续推进中 · 马上开始')
    case 'waiting_new_data': return tr('在等新内容')
    default: return tr('持续推进中')
  }
}
/** 状态行配色（.chip 的 ok / warn / bad，空 = 灰）：Core 的 display.tone */
export const loopTone = (l: GoalLoop): '' | 'ok' | 'warn' | 'bad' => (l.display && l.display.tone !== 'none' ? l.display.tone : '')

/** 结束了的说明（详情里没开时不出卡，这句给后台总览和刚停下时用）：按 Core 的 display.finish */
export function finishedText(l: GoalLoop): string {
  switch (l.display?.finish) {
    case 'last_step_waiting': return tr('等你定')
    case 'last_step_taken': case 'last_step_declined': return l.last_step ? lastStepResult(l.last_step) : ''
    case 'done': return tr('已结束：做到了')
    case 'deadline': return tr('已结束：到了截止时间')
    case 'goal_done': return tr('目标结束时一起停了')
    default: return tr('已停止持续推进')
  }
}

// ---------- 接过来的目标（T-079）：从哪来、等你最后一步 ----------
/** 「从 Claude Code 接过来 · bookkeeping · 11月3日」；没记工具的写「从别的 AI 工具接过来」 */
export function handoffLine(h?: Handoff | null): string {
  if (!h) return ''
  const d = toDate(h.since ?? null)
  const day = d && !isNaN(+d) ? d.toLocaleDateString(lang === 'zh' ? 'zh-CN' : 'en-US', { month: 'short', day: 'numeric' }) : ''
  return goalText([h.tool ? tr('从 {0} 发现', h.tool) : tr('从别的 AI 工具发现'), h.project, day].filter(Boolean).join(' · '))
}
/** 还在等你定（目标页、列表行上出按钮 / 标记） */
export const waitingConfirm = (l?: GoalLoop | null): boolean => !!l?.display?.waiting_confirm
export const waitingYou = (l?: GoalLoop | null): boolean => !!l?.display?.waiting_you
/** 等你定的四行：[标签, 内容]，空的不列 */
export function lastStepRows(ls: LastStep): [string, string][] {
  return ([[tr('做了什么：'), ls.did], [tr('产物在哪：'), ls.where], [tr('最后一步是什么：'), ls.step], [tr('点了会发生什么：'), ls.effect]] as [string, string][])
    .filter(([, v]) => !!v)
}
/** 定了之后那一行：替你做了 → 卡上的进度（在做 / 办成了 / 没办成）；不要 → 结束。不写「已结束：做到了」 */
export function lastStepResult(ls: LastStep): string {
  if (ls.state === 'declined') return tr('你说不要，这件事不做了')
  if (ls.state === 'taken') return goalText([tr('替你做最后一步'), ls.progress?.label].filter(Boolean).join(' · '))
  return ''
}
/** 替你做了但没办成：按钮还在，再点一次就再做一次（同主动卡） */
export const lastStepRetry = (ls: LastStep): boolean => ls.state === 'taken' && ls.progress?.state === 'failed' && !!ls.active_attempt_id
/** 详情里这一版能执行：有卡、版本 ≥ 1、有快照 */
export const lastStepExecutable = (ls: LastStep): boolean =>
  !!ls.item_id && typeof ls.card_revision === 'number' && ls.card_revision >= 1 && !!ls.action_snapshot
/** goals.last_step 的 do：带详情快照里那张卡的身份；request_id 是这一次点击（网络重传复用） */
export function lastStepDoParams(goalId: string, ls: LastStep, requestId: string): Record<string, unknown> {
  return { goal_id: goalId, action: 'do', item_id: ls.item_id, card_revision: ls.card_revision, request_id: requestId,
    ...(lastStepRetry(ls) ? { retry_of: ls.active_attempt_id } : {}) }
}

/** goals.update 回的 ended（目标完成 / 放弃时一起结束的）：完成提示里的后半句；什么都没挂返回空 */
export interface GoalEnded { loop?: boolean; tasks?: { job_id: string; title: string }[]; plans?: number; sub_goals?: { goal_id: string; title: string }[] }
export function endedText(e?: GoalEnded | null): string {
  if (!e) return ''
  const q = (xs: { title: string }[]) => xs.map((x) => tr('「{0}」', x.title)).join(lang === 'zh' ? '' : ', ')
  const parts = [
    e.loop ? tr('持续推进') : '',
    e.tasks?.length ? tr('定时任务{0}@@ended', q(e.tasks)) : '',
    e.plans ? tr('分步计划') : '',
    e.sub_goals?.length ? tr('子目标{0}', q(e.sub_goals)) : '',
  ].filter(Boolean)
  return parts.length ? tr('一起结束了：{0}', parts.join(lang === 'zh' ? tr('、') : '; ')) : ''
}
/** 勾完成后的提示：「已完成「X」。一起结束了：…」 */
export const doneToast = (title: string, e?: GoalEnded | null) =>
  [tr('已完成「{0}」', title), endedText(e)].filter(Boolean).join(lang === 'zh' ? tr('。') : '. ')

// 系统预设目标的工作段：段名是 Core 登记时起的（register_segment），认得的换成人话，认不出的原样显示
const SEG: Record<string, string> = {
  images: tr('截图和照片'), photos: tr('照片'), review: tr('复核'), chats: tr('聊天'), chat: tr('聊天'), notes: tr('笔记'), memory: tr('记忆'), diary: tr('日记'),
  agent_sessions: tr('AI 工具里的会话'), files: tr('文件'), calendar: tr('日历'), contacts: tr('联系人'), messages: tr('短信'), sms: tr('短信'), browser: tr('浏览记录'), web: tr('浏览记录'),
}
export const segmentName = (k: string) => SEG[k] ?? tr('其他内容')
export const segmentList = (l?: GoalLoop | null) =>
  Object.entries(l?.segments ?? {}).map(([k, s]) => ({ key: k, name: segmentName(k), progress: s?.progress ?? '', next: s?.next ?? '', updated_at: s?.updated_at ?? null }))

/** 做到哪：自己写的 progress；系统预设目标没有就把各段的 progress 拼起来 */
export function loopProgress(l?: GoalLoop | null): string {
  if (!l) return ''
  if (l.progress) return l.progress
  return segmentList(l).filter((s) => s.progress).map((s) => `${s.name}${lang === 'zh' ? tr('：') : ': '}${s.progress}`).join(lang === 'zh' ? tr('；') : '; ')
}

/** 为什么醒（goals.loop.runs / task_runs 的 trigger）：进度圈与定时任务共用同一张表 */
export function triggerText(tg: string): string {
  switch (tg) {
    case 'start': return tr('开始')
    case 'schedule': return tr('到了约定时间')
    case 'wake': return tr('等的新内容来了')
    case 'continue': return tr('接着上一圈')
    case 'retry': return tr('上一圈出错后重试')
    case 'resume': return tr('重启后接着做')
    case 'dependency_probe': return tr('试运行')
    case 'manual': return tr('手动@@loop')
    default: return ''
  }
}

/** 运行记录里那一行的触发方式（task_runs.trigger）：手动 / 第 n 次重试 / 试运行；定时（'scheduled'）照常不写 */
export function runTriggerText(tg: string | null | undefined, attempt?: number | null): string {
  if (tg === 'retry') return tr('第 {0} 次重试', Math.max(1, (attempt ?? 2) - 1))
  return triggerText(String(tg ?? ''))
}

/** 这一圈出错 / 没做完的原因（goal_loop_runs.error）：内部原因码换人话，异常原文不上屏 */
export function runErrorText(error?: string | null): string {
  const code = String(error ?? '').trim()
  if (!code) return ''
  switch (code) {
    case 'paused': return tr('已暂停后台')
    case 'interrupted': return tr('重启打断了这一圈，稍后接着做')
    case 'stopped': return tr('这一圈提前停下了')
    case 'switched_off': return tr('功能被关了，这一圈提前停下')
    case 'time_up': return tr('这一圈时间用完了，下一圈接着做')
    case 'timeout': return tr('超时')
    case 'cancelled': return tr('已取消')
    default: return tr('出了点问题')
  }
}

/** 这一圈的结果：[文案, .chip 配色]；status 是统一词，succeeded 的细分在 reason_code（partial 没做完、quiet 没新东西），都不是失败 */
export function runResult(s: string, error?: string | null, reason?: string | null): [string, '' | 'ok' | 'warn' | 'bad' | 'accent'] {
  if (error === 'paused') return [tr('已暂停后台'), '']
  if (s === 'succeeded' && reason === 'partial') return [tr('这一圈没做完，下一圈接着做'), '']
  if (s === 'succeeded' && reason === 'quiet') return [tr('查过了，没有新东西'), '']
  switch (s) {
    case 'running': return [tr('正在做'), 'accent']
    case 'succeeded': return [tr('做完了'), 'ok']
    case 'failed': return [tr('出错了'), 'bad']
    case 'cancelled': return [tr('已中断'), '']
    default: return [tr('未知@@task'), '']
  }
}

/** 用量：「1.2 万 额度」/「12K credits」，写法同共享算力（lib/shareCode fmtTokens） */
export function tokens(n: number | null | undefined): string {
  const v = Math.max(0, n ?? 0)
  const s = lang === 'en' ? (v >= 1e6 ? `${+(v / 1e6).toFixed(1)}M` : v >= 1e3 ? `${+(v / 1e3).toFixed(1)}K` : String(v))
    : v >= 1e8 ? `${+(v / 1e8).toFixed(1)} 亿` : v >= 1e4 ? `${+(v / 1e4).toFixed(1)} 万` : String(v)
  return tr('{0} 额度', s)
}
export const usageText = (l: GoalLoop) => tr('今天 {0} · 累计 {1}', tokens(l.tokens_today), tokens(l.tokens_total))

/** 节奏（every）：interval@2h / daily@09:00 → 人话；没定 = 它自己定 */
export const everyText = (every?: string | null) => (every ? schedule(every) : tr('它自己定'))
/** 开持续推进表单里的节奏预设 */
export const EVERY_PRESETS: { value: string; label: string }[] = [
  { value: '', label: tr('让它自己定') },
  { value: 'interval@2h', label: schedule('interval@2h') },
  { value: 'daily@09:00', label: schedule('daily@09:00') },
]

// 内置后台作业（background.status jobs）：name 是内部名，按 kind（ingest 再看 job_id）换成人话，认不出才退回 name
const JOB: Record<string, string> = {
  feed: tr('动态更新'), ideas: tr('点子'), memory: tr('记忆整理'), proactive: tr('主动消息'), relationships: tr('人物关系'),
  alignment: tr('夜间复盘'), studying: tr('夜间学习'), skill_audit: tr('技能检查'), diary: tr('日记'), trash_purge: tr('回收站清理'),
  memory_portrait: tr('「我了解的你」'), quiet_moment: tr('空闲时整理'), goals_bookkeeping: tr('目标进展整理'),
}
export function jobName(j: Pick<BgJob, 'kind' | 'job_id' | 'name'>): string {
  if (j.kind === 'ingest') {
    if (j.job_id.includes('summarize')) return tr('读手机和电脑上的新内容')
    if (j.job_id.includes('ttl')) return tr('清理过期记录')
  }
  return JOB[j.kind] ?? j.name
}
// 运行中心（runs.status）：此刻在跑 / 排队的所有事，和模型那边各档排了多少
export type RunTier = 'user' | 'delegated' | 'scheduled' | 'background'
export type TierCount = Record<RunTier, number>
/** runs.status.gate：同时在做的事的上限和现状；failed：最近没处理成的主动判断（终态，不占名额） */
export interface RunActive { mine: number; friends: number; prefill: number; streaming: number; cap: number; slots: number; starting: number; computing: number; parked: number; waiting_mine: number; waiting_friends: number }
export interface RunSource { backend: string; kind: string; slots: number; active: { mine: number; friends: number } }
export interface RunGate { total_cap: number; in_flight: number; queued: number; waiting_compute: number; enabled: boolean; active?: RunActive; sources?: RunSource[] }
export interface RunFailed { kind: string; key: string; title: string; state: string; reason: string; at: number }
export interface ModelBackend { backend: string; kind: string; capacity: number; in_flight: TierCount; queued: TierCount; cooling_s: number; errors: number; preempted: number }
/** runs.status.jobs_ui（始终带）：运行中心的行，每行的话、能做的操作都由 Core 按实例语言写好；端上只读它。 */
export type JobPin = 'front' | 'back' | 'none'
export interface JobAction { id: JobPin | 'cancel'; label: string }
export interface JobRow {
  job_id: string; kind: string; key: string; stop: { kind: string; key: string }; title: string; kind_label: string; stage_label: string
  state: string; state_label?: string; why: string; pin: JobPin; pin_text: string; position: number; ahead: number; owner: string; delegated: boolean
  parent?: string | null; session_id?: string | null; started_at?: number | null; waited_s: number; merged_n: number; actions: JobAction[]
}
export interface JobsCardGen { label: string; running: number; queued: number; waiting: number; text: string; items: JobRow[] }
export interface JobsUi { rows: JobRow[]; card_gen: JobsCardGen | null; paused: boolean }
export interface RunsStatus { jobs_ui: JobsUi; model: { backends: ModelBackend[]; queued: TierCount; preempted: number }; paused: boolean; gate?: RunGate; failed?: RunFailed[]; envs?: EnvsStatus }

/** 统一行的名字：「类 · 阶段或标题」（生成卡片：「生成卡片 · 在判断要不要提醒你」）；类和阶段都是 Core 写好的 */
export const jobRowName = (r: Pick<JobRow, 'kind_label' | 'stage_label' | 'title'>) => [r.kind_label, r.stage_label || r.title].filter(Boolean).join(' · ')
/** 统一行的小字：你调过的顺序 · 为什么在等；正在做的不写（Android 同这一句，等了多久在 waited_s 里备用） */
export const jobRowNote = (r: Pick<JobRow, 'state' | 'why' | 'pin_text'>) =>
  [r.pin_text, r.state === 'running' || r.state === 'starting' ? '' : r.why].filter(Boolean).join(' · ')
/** 这一行的取消参数：沿用 runs.stop 的 kind / key，再带上 job_id（Core 的登记表按它认） */
export const jobStopParams = (r: Pick<JobRow, 'stop' | 'job_id'>) => ({ kind: r.stop.kind, key: r.stop.key, job_id: r.job_id })
/** 等了多久：「3 分钟」「5 小时」「2 天」；不到一分钟写「不到 1 分钟」 */
export function waitedText(sec: number): string {
  if (!Number.isFinite(sec)) return '' // 没给时间就不写「NaN 天」
  const m = Math.floor(sec / 60)
  if (m < 1) return tr('不到 1 分钟')
  if (m < 60) return tr('{0} 分钟', m)
  const h = Math.floor(m / 60)
  return h < 48 ? tr('{0} 小时', h) : tr('{0} 天', Math.floor(h / 24))
}
/** 同时在做的事的一句话：有排队才说（「排队中 3 个」），带上限和在做几件 */
export function gateLine(g?: RunGate): string {
  if (!g || !g.enabled) return ''
  const a = g.active
  if (a && (a.mine || a.friends || a.parked || g.queued || g.waiting_compute)) {
    // 活跃 = 此刻真在占模型的请求（我的）；名额 = 我这边现在最多同时算几个；总任务 = 在办的任务数（含等工具、审批、手机的）；排队 = 还没轮到的
    return [
      tr('活跃 {0} / 名额 {1} / 总任务 {2} / 排队 {3}', a.mine, a.cap, g.in_flight, g.queued),
      a.friends ? tr('朋友在用 {0} 个', a.friends) : '',
      a.parked ? tr('{0} 件在等工具、审批或手机，不占模型', a.parked) : '',
      g.waiting_compute ? tr('等算力 {0} 个', g.waiting_compute) : '',
    ].filter(Boolean).join(' · ')
  }
  if (!g.queued && !g.waiting_compute) return ''
  return [g.queued ? tr('排队中 {0} 个', g.queued) : '', g.waiting_compute ? tr('等算力 {0} 个', g.waiting_compute) : '', tr('同时在做 {0} 件，上限 {1} 件', g.in_flight, g.total_cap)].filter(Boolean).join(' · ')
}
const SOURCE_NAME: Record<string, string> = { own: tr('本机模型'), share: tr('朋友分享的模型'), paid: tr('云端模型') }
/** 每个模型来源的活跃数：本机、朋友分享、云端分开说；没有在用的来源不列 */
export function sourceLine(g?: RunGate): string {
  const rows = (g?.sources ?? []).filter((s) => s.active.mine || s.active.friends)
  return rows.map((s) => {
    const name = SOURCE_NAME[s.kind] ?? s.backend
    return s.active.friends ? tr('{0}：我的 {1} 个、朋友的 {2} 个，名额 {3}', name, s.active.mine, s.active.friends, s.slots) : tr('{0}：活跃 {1} 个，名额 {2}', name, s.active.mine, s.slots)
  }).join(' · ')
}
/** 没处理成的一条：「标题：没处理成：原因」；原因已经自带「没处理成」就不再重复 */
export const failedText = (f: Pick<RunFailed, 'title' | 'reason'>) => [f.title, f.reason].filter(Boolean).join(tr('：'))

/** 模型那边的一句话：在算几个、谁在排队、是否在等模型服务缓一缓；什么都没有返回空 */
export function modelLine(m: RunsStatus['model']): string {
  const busy = m.backends.reduce((n, b) => n + Object.values(b.in_flight).reduce((a, x) => a + x, 0), 0)
  const q = m.queued
  const waiting = [
    q.delegated ? tr('交办的事 {0} 个', q.delegated) : '',
    q.scheduled ? tr('定时和目标 {0} 个', q.scheduled) : '',
    q.background ? tr('后台整理 {0} 个', q.background) : '',
  ].filter(Boolean)
  const cool = Math.max(0, ...m.backends.map((b) => b.cooling_s))
  return [
    busy ? tr('模型正在算 {0} 个请求', busy) : '',
    waiting.length ? tr('排队：{0}', waiting.join(tr('、'))) : '',
    cool > 0 ? tr('模型服务有点忙，后台的活 {0} 秒后再接着', Math.ceil(cool)) : '',
  ].filter(Boolean).join(' · ')
}

/** 内置作业上次运行的结果（task_runs.status，统一词；无事可做是 succeeded + reason_code nothing_to_do） */
export function jobRunText(s: string, error?: string | null, reason?: string | null): [string, '' | 'ok' | 'bad' | 'accent'] {
  if (error === 'paused') return [tr('已暂停后台'), '']
  if (s === 'succeeded' && reason === 'nothing_to_do') return [tr('无事可做'), '']
  if (s === 'failed' && reason === 'timeout') return [tr('超时'), 'bad']
  switch (s) {
    case 'succeeded': return [tr('成功'), 'ok']
    case 'failed': return [tr('失败'), 'bad']
    case 'running': return [tr('正在运行'), 'accent']
    case 'cancelled': return [tr('已取消'), '']
    case 'queued': return [tr('排队中'), '']
    default: return [tr('未知@@task'), '']
  }
}

/** 截止时间（until_at）：「11月20日 18:00 前」 */
export const untilText = (ms?: number | null) => (ms ? tr('{0} 前', when(ms)) : '')

// ---- 目标详情「Familiar 主动做的」：读 proactive.discover.list，按 goal_id 过滤（旧的主动结果卡接口已随 M61 删除）
export const GOAL_DISCOVERY_METHOD = 'proactive.discover.list'
export const goalDiscoveryParams = (goalId: string) => ({ goal_id: goalId })
/** 取回的条目里这一栏要列的：没处理的（Core 已按目标过滤）、不是通知、不是目标详情里单独定的「最后一步」、不在撤销期内藏起来的 */
export const goalDiscoveryItems = (items: ExitItem[] | null | undefined, hidden: ReadonlySet<string> = new Set()): ExitItem[] =>
  (items ?? []).filter((x) => x.exit !== 'notice' && x.status === 'new' && x.kind !== 'last_step' && !hidden.has('card:' + x.item_id))
