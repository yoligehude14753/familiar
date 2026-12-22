// 3 步导览里的**预制演示数据**（计划 §三 WP-3 那张表逐字；CONTRACT §3.3）：
// 纯前端只读常量 + 纯函数，一个字节都不写 Core ——
//   **严禁** import `lib/client` / `lib/core`、严禁调用任何 RPC / kv / sources.set / goals.update / chat.stream；
//   这里没有 client 参数、没有副作用、没有网络，只有「和真实组件同字段形状」的行数据与文案。
// 页面只在前端内存态里渲染它（lib/onboarding.ts 的 demoAt），导览一收尾（tourFinish）立刻回到真实数据通路。
// 数字与标点必须与计划表格逐字一致：1,280 / 690 / 310 / 240、2026-06 / 2026-08 / 2026-10 / 2026-09、11月28日 / 12月2日 / 11月19日。
// 测试：web/test/tourPreview.test.ts（零写入 + 文案/数字逐字快照）。
import { t } from './i18n'
import { handoffLine, loopLine, loopOn, waitingYou, type GoalLoop, type Handoff } from './goalLoop'
import { groupSources, type Source } from './sources'

/** 页内顶部统一轻标（en: Sample） */
export const TOUR_SAMPLE = t('示例')

// ---------- 第 1 步：#/settings?p=data-sources ----------

/** 一行演示来源：字段与 DataSources 的 SourceRow 对齐（名称 / progress_text / 更新于 / 开关） */
export type TourSourceRow = {
  source: string
  /** 行首图标（lib/sources.ts 的 sourceIcon 认 agent_runtime: → code） */
  origin: string
  title: string
  /** Core 拼好的那一行进度（原生格式「已读 N 个会话，最早到 YYYY-MM」） */
  progress_text: string
  /** 「更新于 …」里那半句（真实行由 when(last_synced_at) 算，演示态直接给字面量） */
  updated_text: string
  read_enabled: boolean
}

export const TOUR_SOURCE_GROUP_KEY = 'core'
/**
 * 分组标题：**直接用数据源页的那一份**（lib/sources.ts 的 PLATFORMS 平台分组），不在这里另抄一个字面量。
 * 以前这里手抄了一份组名字面量，改词时两处各写一套 → 导览第 1 步的组名和真实数据源页对不上，
 * 而且「主机」不是用户词（docs/design/glossary.md §1：指 Familiar 本体只写「Familiar」，
 * 要分清是哪台机器才写「这台电脑上的 Familiar」）。现在只有 sources.ts 一处可改，两边永远同口径。
 */
export const TOUR_SOURCE_GROUP = groupSources([{ platform: TOUR_SOURCE_GROUP_KEY }])[0]?.label ?? t('这台电脑上的 Familiar')

export const TOUR_SOURCES: readonly TourSourceRow[] = [
  {
    source: 'agent.claude_code.sessions', origin: 'agent_runtime:claude_code', title: t('{0} 会话', 'Claude Code'),
    progress_text: t('已读 {0} 个会话，最早到 {1}', '1,280', '2026-06'), updated_text: t('刚刚'), read_enabled: true,
  },
  {
    source: 'agent.dsh.sessions', origin: 'agent_runtime:dsh', title: t('{0} 会话', 'DSH'),
    progress_text: t('已读 {0} 个会话，最早到 {1}', '690', '2026-08'), updated_text: t('{0} 分钟前', 3), read_enabled: true,
  },
  {
    source: 'agent.antigravity.sessions', origin: 'agent_runtime:antigravity', title: t('{0} 会话', 'Antigravity'),
    progress_text: t('已读 {0} 个会话，最早到 {1}', '310', '2026-10'), updated_text: t('{0} 分钟前', 12), read_enabled: true,
  },
  {
    source: 'agent.codex.sessions', origin: 'agent_runtime:codex', title: t('{0} 会话', 'Codex'),
    progress_text: t('已读 {0} 个会话，最早到 {1}', '240', '2026-09'), updated_text: t('今天 {0}', '09:20'), read_enabled: true,
  },
]

/** 演示行 → 真实 Source 形状（同一套 SourceRow 渲染，只是开关禁用、updated 用字面量） */
export function tourSource(row: TourSourceRow): Source {
  return {
    source: row.source, platform: TOUR_SOURCE_GROUP_KEY, origin: row.origin, label: row.title,
    state: 'idle', permission: 'not_required', read_enabled: row.read_enabled,
    last_synced_at: null, items_count: 0, observations: 0, pending: 0, error: null, progress: null,
    progress_text: row.progress_text, devices: [], notes: [],
  }
}

/** 「更新于 …」整句（和 DataSources.tsx 里 `t('更新于 {0}', when(…))` 同一个句式） */
export const tourUpdatedLine = (row: TourSourceRow): string => t('更新于 {0}', row.updated_text)

// ---------- 第 2 步：#/goals?v=handoff ----------

/** Core 侧的 loop.display（LoopMark 只看 display.on / state / waiting_you，与真实行同字段） */
const loopRunning = (): GoalLoop => ({
  status: 'active',
  display: { on: true, state: 'running', tone: 'ok', can_resume: false, can_run_now: false, next: null, finish: null, waiting_you: false },
})
const loopWaitingYou = (): GoalLoop => ({
  status: 'active',
  display: { on: true, state: 'scheduled', tone: 'warn', can_resume: false, can_run_now: false, next: null, finish: 'last_step_waiting', waiting_you: true },
})

/** 一条演示目标：标题 + LoopMark 那半句 + handoffLine 那半句（= GoalParts.tsx + lib/goalLoop.ts 的原生组合） */
export type TourGoalRow = {
  goal_id: string
  title: string
  loop: GoalLoop
  handoff: Handoff
}

/** 接过来的时间只取「月日」参与展示，年份不参与（handoffLine 用 toLocaleDateString(month:'short', day:'numeric')） */
const md = (month: number, day: number): number => new Date(2026, month - 1, day).getTime()
/** GoalLoop 里 `Handoff` 有同名两份声明（目标的 handoff 和后台总览的 handoff），合并后的类型要求后台那两份字段；
 *  这里只造目标行真正会读到的三个字段（tool / project / since），运行时 handoffLine 也只读这几个。 */
const hand = (tool: string, project: string, since: number): Handoff => ({ tool, project, since } as unknown as Handoff)

export const TOUR_GOALS: readonly TourGoalRow[] = [
  {
    goal_id: 'tour-goal-pixel-rogue', title: t('像素肉鸽数值与存档'), loop: loopRunning(),
    handoff: hand('Claude Code', 'pixel-rogue', md(11, 28)),
  },
  {
    goal_id: 'tour-goal-kansai-trip', title: t('春节关西 6 天行程'), loop: loopWaitingYou(),
    handoff: hand('Antigravity', 'kansai-trip', md(12, 2)),
  },
  {
    goal_id: 'tour-goal-portfolio', title: t('美股定投仓位复盘'), loop: loopRunning(),
    handoff: hand('DSH', 'portfolio-2026', md(11, 19)),
  },
]

/** 行上那一行状态（LoopMark 的文案：等你定 / 正在做…）：和组件同一个判据，避免两处各写一份字面量 */
export const tourGoalMark = (l: GoalLoop): string => (waitingYou(l) ? t('等你定') : loopOn(l) ? loopLine(l) : '')
/** 「从 {tool} 发现 · {project} · {月日}」（handoffLine 原文，不在演示数据里重写一份） */
export const tourGoalMeta = (h: Handoff): string => handoffLine(h)

// ---------- 第 3 步：#/chat ----------

/** 1 条用户气泡 + 1 条 Familiar 气泡（计划表格逐字照抄；5 段，含 3 条编号事项） */
export const TOUR_CHAT_USER = t('帮我整理一下我最近没做完的想法')
export const TOUR_CHAT_REPLY: readonly string[] = [
  t('翻了你在 Claude Code、Antigravity、Codex 和 DSH 里的记录，有 3 件之前停下的事，我已经在后台接着做了：'),
  t('1. 春节关西 6 天行程（Antigravity · 12月2日）：按地铁换乘和退改政策挑好了 3 家酒店，行程表也排完了，放着等你确认。'),
  t('2. 像素肉鸽数值与存档（Claude Code · 11月28日）：后台正在跑第 11 轮数值模拟和存档测试，跑完把对比表发你。'),
  t('3. 美股定投仓位复盘（DSH · 11月19日）：后台正在拉近 3 年回测数据，做完整理成年度调仓记录。'),
  t('这台电脑的额度不设上限，这三件会一直推完；有哪件想先看或改方向，直接说就行。'),
]
/** 演示态下输入框仍然用真实组件的占位文字 */
export const TOUR_CHAT_PLACEHOLDER = t('消息')
/** 演示态顶栏左侧那一行 */
export const TOUR_CHAT_HEAD = 'mili'
/** 第 2 步演示页顶栏 */
export const TOUR_GOALS_HEAD = t('从别的 AI 工具发现的')

// ---------- 收尾：扫码加手机轻卡（只复用 Chat.tsx 现有 InstallPhoneHint 的样式，不写 Core）----------
export const TOUR_PHONE_TITLE = t('把 Familiar 装到手机上')
export const TOUR_PHONE_BODY = t('扫码连上这台 Agent Computer，出门也能接着聊。')
export const TOUR_PHONE_ACTION = t('扫码装到手机')
export const TOUR_PHONE_DISMISS = t('不用了')
