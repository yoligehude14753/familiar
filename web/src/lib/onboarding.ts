// 首次打开导览的判定与运行期状态（计划 §三 WP-3、CONTRACT-1plusn §3.2 §3.3）：
// **严格 3 步**：`设置 › 数据源` → `目标（从别的 AI 工具发现的）` → `主要聊天`。
// 旧的 5 屏配置弹窗（naming / connect / model / permissions / try）连同它那张判定表一起删掉了——
// 模型配置是 ModelGate 的唯一职责（D4：弹窗不再盖死 ModelGate，也不再二次确认），进主界面之后只剩这一层导览。
//
// 这一层只负责三件事：
//   ① 挂载门禁（gateBeforeState / gateOpen）：已连上 Core && 非访客页 && onboarding.state(v2).completed === false；
//      前两项任一不满足**连 onboarding.state 都不读**（不产生请求、DOM 里也没有导览节点）。
//      **不再要求 models.list.usable**：新装完 Agent Computer 从这条路进来时正卡在 ModelGate 上，
//      旧判据把「必须先配好模型」当天花板，3 步引导连状态都不读、永远不触发——顺序反了。
//      「必须配完模型才能闲聊」这条约束仍在 ModelGate / composer 那一层，不归导览管（见下面 GateFacts.modelsUsable 的注释）。
//      起局（gateStart）另外要让开「正在跑的一次安装推理引擎」（①c：安装进度卡不能被导览的导航抢出视野）。
//   ② 3 步的路由 / 锚点 / 进度 / 气泡正文 / 按钮（TOUR_STEPS，与 Android 逐字一致，改一个字两边都要改）。
//   ③ 运行期状态机 + 单例订阅（tourState / subscribeTour / useTour）：第一段是纯函数可单测，第二段给页面订阅当前第几步。
// 预制演示数据一律在 lib/tourPreview.ts（纯只读），这一层**不写任何演示记录**；写 Core 的只有 onboarding.complete / onboarding.reopen。
// 测试：web/test/onboarding.test.ts（判定表 + 状态机）、web/test/firstRunGuide.test.ts（门禁矩阵 / 三步 / 收尾）、web/test/tourPreview.test.ts（零写入）。
import { useSyncExternalStore } from 'react'
import '../components/first-run-guide.css'
import { INSTALL_POLL_MS, installPollMs, normalizeProgress, type InstallProgress } from './engineSetup'
import { t } from './i18n'
import { moduleOn, moduleState } from './modules'
import { startPoll } from './poll'

/** onboarding.* 的契约版本（CONTRACT §3.2：VERSION = 2，严格 3 步） */
export const ONBOARDING_VERSION = 2
/** 3 步的 id，顺序即路由顺序；`chat` 不写 answered */
export const GUIDE_STEPS = ['data_sources', 'goals', 'chat'] as const
export type GuideStep = (typeof GUIDE_STEPS)[number]
/** 第 4 步算 bug：长度由这张表和穷举单测一起卡住 */
export const GUIDE_MAX_STEPS = 3

/** 这一层的宿主路由（§2.1）：导览只服务「本机主人首次打开」，访客 / 分享 / 只读路由不该出 */
export type HostRoute = 'owner' | 'guest' | 'unknown'

/**
 * 路由串 → 宿主身份分类。纯函数：不碰 window、不 try/catch（路由读不出来就是 unknown，绝不用宽 catch 把真错误吞掉）。
 * - 访客只读页是 Web 的 `#/shared/<tok>`（pages/SharedProject.tsx：数据只走 GET /v1/shared/<tok>/*，不带登录态），
 *   公开预览 `#/inspiration-public` 同属「不是本机主人」这一类。
 * - 其余一律 owner（含 `#/p/<pid>` 项目页 / 检视报告页：那是主人自己的页面）。
 * - 空串（首帧、路由还没定下来）→ unknown：不当作访客，别让一帧空白把门禁关掉。
 */
export function hostRouteOf(page: string | null | undefined): HostRoute {
  const p = String(page ?? '').replace(/^#/, '').replace(/^\/+/, '').trim()
  if (!p) return 'unknown'
  if (p === 'shared' || p.startsWith('shared/')) return 'guest' // 访客只读页 /shared/<tok>
  if (p === 'inspiration-public') return 'guest' // 公开预览（未登录的整页版本）
  return 'owner'
}

/** onboarding.state 的投影（CONTRACT §3.2：四键，completed 是唯一门禁用到的） */
export type OnboardingState = {
  version?: number
  /** 已经答过的步 id（v2 里只会出现 data_sources / goals；chat 不写 answered） */
  answered?: string[]
  completed?: boolean
  completed_at?: string | null
}

// ---- 3 步的路由 / 锚点 / 进度 / 正文 / 按钮（CONTRACT §3.3 逐字；Web 与 Android 共用这份内容）----

/** 气泡底部的按钮种类：上一步 / 跳过 / 下一步 / 开始使用 */
export type TourButton = 'back' | 'skip' | 'next' | 'start'

/** 卡片顶部的小图标（components/Icon.tsx 的名字，只允许这三颗：数据源 / 目标 / 聊天） */
export type TourIcon = 'feed' | 'goal' | 'chat'
/** P13 的字数上限（卡片化少字）：标题 ≤8 字、说明 ≤25 字 */
export const TOUR_TITLE_MAX = 8
export const TOUR_BODY_MAX = 25

export type TourStep = {
  id: GuideStep
  /** 1 起：进度写在第几步（1/3、2/3、3/3） */
  no: number
  total: number
  /** 真实路由：page + query，`go(page, q)` 一步到位 */
  page: string
  q: Record<string, string>
  /** 路由串（给报告 / 单测逐字对账用） */
  route: string
  /** Spotlight 锚点：页面上那个 `data-tour="…"` 元素 */
  anchor: string
  /** 进度 `1/3`（卡片右上角的步数胶囊） */
  progress: string
  /** 卡片顶部小图标 */
  icon: TourIcon
  /** ≤8 字的粗体短标题（P13：以前没有这一层，一段长文里自己找重点） */
  title: string
  /** ≤25 字的一句说明（P13 字数砍半；旧的长段落正文已删） */
  body: string
  buttons: readonly TourButton[]
}

export const TOUR_STEPS: readonly TourStep[] = [
  {
    id: 'data_sources', no: 1, total: 3,
    page: 'settings', q: { p: 'data-sources' }, route: '#/settings?p=data-sources',
    anchor: 'ds-agents', progress: '1/3',
    icon: 'feed',
    title: t('AI 工具会话'),
    body: t('常用 AI 工具的对话自动汇总'),
    buttons: ['skip', 'next'],
  },
  {
    id: 'goals', no: 2, total: 3,
    page: 'goals', q: { v: 'handoff' }, route: '#/goals?v=handoff',
    anchor: 'goals-handoff', progress: '2/3',
    icon: 'goal',
    title: t('没做完接着做'),
    body: t('上次停下的事会自动继续，需要确认时标「等你定」'),
    buttons: ['back', 'skip', 'next'],
  },
  {
    id: 'chat', no: 3, total: 3,
    page: 'chat', q: {}, route: '#/chat',
    anchor: 'chat-aha', progress: '3/3',
    icon: 'chat',
    title: t('直接说就行'),
    body: t('想查进度、改方向或派新任务，直接发消息'),
    buttons: ['back', 'skip', 'start'],
  },
]

/** 第 no 步（1 起）；越界回 null */
export const tourStepNo = (no: number): TourStep | null => TOUR_STEPS[no - 1] ?? null
/** 按 id 取那一步 */
export const tourStepOf = (id: GuideStep): TourStep | null => TOUR_STEPS.find((s) => s.id === id) ?? null

// ---- ① 挂载门禁（三项，任一不满足 → 不挂载、不读状态、DOM 里没有导览节点）----

export type GateFacts = {
  /** 已连上 Core（client.info.state === 'connected' | 'local'） */
  connected?: boolean
  /**
   * models.list.usable === true（已过 ModelGate）。
   * **留在这个契约里，但不再参与门禁判定**：FirstRunGuide 等调用方仍在传它，删字段等于改签名；
   * 而它一参与判定，没配模型的新用户就永远看不到该先走的 3 步引导（本次修的根因）。
   * 模型是否可用由 ModelGate / composer 自己把关，导览只认「连上了、不是访客页、还没走完」。
   */
  modelsUsable?: boolean | null
  /** 宿主路由（见 hostRouteOf）：guest 时这一层整块不出 */
  hostRoute?: HostRoute
  /** onboarding.state.completed；null / undefined = 还没读到 → 当作不满足 */
  completed?: boolean | null
}

/**
 * 前两门：都满足才**允许读 onboarding.state**（纯函数：不读时钟、不读存储，同一组输入永远同一个结果）。
 * 只留「连上了」+「不是访客页」两条：这两条本身就是「用户此刻真的站在这台机器的主界面上」的最小事实。
 * modelsUsable 曾经是第三门，它退出的理由见 GateFacts.modelsUsable 的注释——它挡住的恰恰是该先出现的引导。
 */
export const gateBeforeState = (f: GateFacts): boolean =>
  f.connected === true && f.hostRoute !== 'guest'

/** 三项门禁全过才挂载：这是唯一判据（三条缺一不可，没有「不确定就挂」的兜底；completed 没读到同样不挂） */
export const gateOpen = (f: GateFacts): boolean => gateBeforeState(f) && f.completed === false

// ---- ①b 起局前还要排出来的顺序（用户实机反馈：「应该是先加入电脑，后面几步出现这个 spotlight」）----
//
// 用户要的顺序：① 先加入电脑（这台设备接上这台 Familiar）→ ② 才出 spotlight 三步。
// 「先过模型那道门」**不再**是导览的前置：ModelGate 是主界面自己的一层，导览必须能在它之前就出现——
// 恰恰是新装完还没配模型的人最需要这 3 步（本次修的就是这条）。
//
// 现状（证据，不是猜）：①② 本来就在导览前面，而且是**结构性**的——
//   · main.tsx 里 `<FirstRunGuide>` 只挂在 `app-stack` 那一支（main.tsx:389）；
//     `if (hold) return <BootHold />`、`if (noCore && !session && !joining) return <FirstOpen …/>`、
//     `if (!client && reconnect) return <ReconnectGate …/>` 三条都在这之前 return。
//     也就是说：没有会话（= 没加入 / 没连上）时导览这一行代码根本不会执行，连 onboarding.state 都不读。
//   · 组件里的 `connected` 就是 `conn.state`（本文件 GateFacts.connected），只在握手成功之后才成立。
//     （`modelsUsable` / `models.list.usable` 以前也在这条判据里，现在退出了，理由见 GateFacts.modelsUsable。）
// 所以缺的不是顺序判据，而是**时间上看得见**：那两条一旦成立，代码就在**同一帧**起局并立刻 push 到
// `#/settings?p=data-sources`。本机核自连（main.tsx 的 needFirstOpen：isNative() 直接 false）、
// 上一次存在会话、`#join=` 刚兑换完这三种情况里，首启分流页根本不出现，用户看到的真实顺序就是
// 「打开 → 主界面一闪 → spotlight 盖上来」，于是反问「我没看到先加入电脑这一步」。
//
// 这一条把顺序在时间上也排出来：连上之后，先让主界面自己站一会儿，再起局。
// 窗口内掉线 / 变成访客页 / 另一端已经走完（completed 变 true）→ readyAt 作废重算
// （组件里 effect 以 gateBeforeState 为依赖），绝不带病起局。

/** 上屏稳定窗口（毫秒）：够短到不烦人，够长到用户能看见「我已经进到主界面了」 */
export const TOUR_SETTLE_MS = 1500

/**
 * 稳定窗口过了没有：`readyAt`（连接就绪的那一刻）为 null / undefined 时恒 false。
 * 纯函数，`now` 由调用方给（组件给 Date.now()，单测给字面量），不在里面读时钟。
 */
export const settledEnough = (readyAt: number | null | undefined, now: number, ms: number = TOUR_SETTLE_MS): boolean =>
  readyAt != null && now - readyAt >= ms

/** 起局那一层的判据（见 gateStart）：比 gateOpen 多「主界面稳定上屏」与「前台空闲」两条 */
export type StartFacts = GateFacts & {
  /** 主界面已经稳定上屏（settledEnough 的结果） */
  settled?: boolean
  /** 前台流程事实（唯一否决口，见 isForegroundIdle）。没给 = 全部空闲 */
  foreground?: ForegroundFacts | null
}

// ---- ①c 前台流程互斥仲裁器（P12：过去 48h 三次反复的起局补丁，在这里收敛成唯一判据）----
//
// 过去的形态：每撞一次「引导抢了谁的视图」就在组件里补一个布尔——
// `installing`（推理引擎安装，V5/UI-06）、`layers`（设置里的待答 Dialog，P1-d），
// 下一个是算力接受弹窗 / 换主机搬家 / 首屏引导…… 每加一个前台流程就要再翻一遍 FirstRunGuide 加一条 if，
// 漏掉一条就是一次新的「spotlight 凭空盖上来」。补丁数量随弹窗数量线性涨，行为随补丁顺序变化 —— 这是结构问题，不是判据问题。
//
// 现在只有**一个**入口：`isForegroundIdle(facts)`。任何前台主流程在跑 → 不空闲 → 3 步引导一律挂起让位。
// 新增一个前台流程的正确做法是往 FOREGROUND_FLOWS 里加一个成员、让那个流程 `holdForeground(kind)`，
// 而不是再往起局判据里塞一个字段（加成员会被穷举单测逼着表态，加 if 不会）。

/**
 * 会抢首屏注意力的前台主流程。**这张表就是契约**：加流程只加成员，不在起局判据里加字段。
 * - first_open：首屏引导（components/FirstOpen.tsx：装本机核 / 填加入链接，整页都是它）
 * - engine_install：推理引擎安装（进度卡；V5 实机回归 UI-06：起局后的导航把进度卡带出视野）
 * - compute_accept：算力接受弹窗（components/ShareAccept.tsx）
 * - host_move：换主机搬家（lib/ownMachine.ts 的 carryState：切 Core = 换会话，页面会被整段重挂）
 * - settings_dialog：任意设置弹窗（lib/layerManager 里还没答的层，典型 ask_bg_paid）
 */
export type ForegroundFlow = 'first_open' | 'engine_install' | 'compute_accept' | 'host_move' | 'settings_dialog'

/** 仲裁器的枚举顺序（报告 / 单测按这个顺序逐字对账） */
export const FOREGROUND_FLOWS: readonly ForegroundFlow[] = ['first_open', 'engine_install', 'compute_accept', 'host_move', 'settings_dialog']

/** 各前台流程此刻在不在跑。没给的键 = 没在跑（读不到 ≠ 在跑，一次读失败不许把引导永远锁在门外） */
export type ForegroundFacts = Partial<Record<ForegroundFlow, boolean>>

/** 此刻挡着 3 步引导的前台流程（空数组 = 空闲）；给报告 / 单测一个能逐条对账的返回值 */
export const foregroundBlockers = (f: ForegroundFacts | null | undefined): ForegroundFlow[] =>
  FOREGROUND_FLOWS.filter((k) => f?.[k] === true)

/**
 * **前台流程互斥仲裁器**：3 步引导只认这一个判据。
 * 返回 true = 全部前台流程都空闲，可以起局；false = 至少一个在跑，一律挂起让位。
 */
export const isForegroundIdle = (f?: ForegroundFacts | null): boolean => foregroundBlockers(f).length === 0

/**
 * **起局**门（比 gateOpen 多两条）：gateOpen 管「这一层该不该挂 / 该不该读状态」，起局再多要
 * 「主界面已经稳定上屏」和「前台空闲」。
 * `settled` 没给 = 不满足（和其余三道门一样，没有「不确定就起」的兜底）。
 * `foreground` 没给 = 空闲（旧 Core 读不到安装进度、也没有任何弹窗时，起局行为必须与改动前一字不差；
 * 而且「读不到」的默认值是**不挡**，否则一次读失败就把引导永远锁在门外）。
 * 起局的门禁链上**没有** `modelsUsable`：起局要的是「人已经在主界面上」，「模型配好了」属于 ModelGate 的判断。
 */
export const gateStart = (f: StartFacts): boolean => gateOpen(f) && f.settled === true && isForegroundIdle(f.foreground)

// ---- ①c.1 前台流程的活体登记处：谁在跑谁自己 hold，读完自己 release ----
//
// 为什么要有这一层：引擎安装有 Core 的真源（models.engine_progress）、设置弹窗有 layerManager，
// 但「算力接受弹窗开着」「首屏引导还挂着」只存在于挂载它的那个组件里。让组件自己声明（holdForeground）
// 比让 FirstRunGuide 去猜每个弹窗的私状态可靠：新弹窗接上这一句就进仲裁器，FirstRunGuide 一行都不用改。
const heldFlows = new Map<ForegroundFlow, number>()
const heldListeners = new Set<() => void>()
let heldSnapshot: ForegroundFacts = {}
let heldSig = ''
function bumpHeld(): void {
  const next: ForegroundFacts = {}
  for (const k of FOREGROUND_FLOWS) if (heldFlows.has(k)) next[k] = true
  const sig = FOREGROUND_FLOWS.filter((k) => next[k]).join(',')
  if (sig === heldSig) return // 计数变了但「在不在跑」没变：不换快照、不惊动订阅者
  heldSig = sig
  heldSnapshot = next
  for (const fn of [...heldListeners]) fn()
}
/**
 * 声明「某个前台流程现在在跑」，返回 release。
 * 重复 hold 同一 kind 会累加（两个算力弹窗重叠时，先关掉一个不该放行）；release 幂等。
 */
export function holdForeground(kind: ForegroundFlow): () => void {
  heldFlows.set(kind, (heldFlows.get(kind) ?? 0) + 1)
  bumpHeld()
  let released = false
  return () => {
    if (released) return
    released = true
    const n = (heldFlows.get(kind) ?? 1) - 1
    if (n > 0) heldFlows.set(kind, n)
    else heldFlows.delete(kind)
    bumpHeld()
  }
}
/** 此刻被登记为「在跑」的前台流程（引用稳定：只在真的变了才换对象） */
export const heldForeground = (): ForegroundFacts => heldSnapshot
export function subscribeForeground(fn: () => void): () => void {
  heldListeners.add(fn)
  return () => { heldListeners.delete(fn) }
}
/** 组件订阅「有没有前台流程在跑」（页内任何弹窗都能靠它让位，不用互相 import） */
export const useForeground = (): ForegroundFacts => useSyncExternalStore(subscribeForeground, heldForeground, heldForeground)
/** 测试用：清掉全部登记（业务代码不调用） */
export function resetForeground(): void { heldFlows.clear(); bumpHeld() }

// ---- ①c.2 装推理引擎的那一条腿：只认 Core 的既有真源（进度卡 EngineInstall 画的也是它）----
//
// 现场（判据 UI-06 的原始记录 ui06_seen=3 ui06_card_visible=1 first_gone_at=5005）：
// 刚连上、还没配模型的人在 `#/chat` 上点「安装推理引擎」，进度卡 252ms 就出现了；
// 但 5005ms 时 3 步引导起局，把路由推到 `#/settings?p=data-sources`，进度卡离开视野——
// 安装还在跑，用户却再也看不见进度。**抢视图的不是遮罩，是起局之后那次真实的 `go('settings', …)` 导航**，
// 所以判据落在起局这一层（仲裁器的 engine_install），而不是在渲染层把进度卡藏一下。
// 规整口径直接复用 lib/engineSetup.normalizeProgress（state / stage / percent 都在那边定死），这里不新造任何安装状态。

/**
 * 安装进行中的判据（纯函数）。state 是 Core 按安装脚本进程算的：idle / running / done / failed
 * （取消也落在 failed，fail_code = cancelled）。
 * - 只有 running 算在跑；idle / done / failed（含取消）都是「已经结束」，起局可以继续；
 * - running 但 stage 已经走到 done（脚本收尾那一瞬）也算结束，不把起局再按几秒。
 */
export const installInFlight = (p: InstallProgress | null | undefined): boolean =>
  p?.state === 'running' && p.stage !== 'done'

/** 读一次安装进度（纯读，重试安全）。超时按「这台机器上一次读」给 15s：进度只是一行日志尾巴，不该等满 ENGINE_MS。 */
export const readInstallProgress = (client: RequestLike): Promise<InstallProgress> =>
  client.request<unknown>('models.engine_progress', {}, 15_000).then((raw) => normalizeProgress(raw))

/**
 * 盯着安装进度：每 ms 读一次（默认 engineSetup.INSTALL_POLL_MS，和进度卡同一个节奏；小于 0.5s 的按 installPollMs 的
 * 规矩抬回 500ms，不把请求打爆），**订阅时立刻读第一拍**（起局窗口只有 TOUR_SETTLE_MS = 1.5s，第一拍晚到就等于没挡）。
 * 两个回调的分工：
 * - onProgress：读到了，按 installInFlight 更新结论；
 * - onFail：这一拍没读到。**调用方要把它当「没在装」放行**，不是继续拦着——旧 Core 没有 models.engine_progress、
 *   非主人的连接会被 owner 拒，这两种情况如果算「在装」，3 步引导就永远起不来（那比抢一下视图糟糕得多）。
 *   注意这是「读不到」的分支，不是「读到了 idle」：后者本来就是 idle，不需要靠失败来放行。
 * 所以正确的用法是：**每次重新订阅都先按「还没问到」挡住起局**（组件里的 pending），回调一落回就按结果放行 ——
 * 这样「刚点了安装、起局窗口恰好到期」那一帧不会用上一次的旧结论把进度卡抢走。
 * 返回取消函数。
 */
export function watchInstall(
  client: RequestLike,
  hooks: { onProgress: (p: InstallProgress) => void; onFail?: () => void },
  ms: number = INSTALL_POLL_MS,
): () => void {
  return startPoll(
    () => readInstallProgress(client).then(hooks.onProgress, () => hooks.onFail?.()),
    installPollMs(ms),
    { immediate: true })
}

// ---- ② 运行期：3 步推进 / 收尾 / 单例订阅（页面据此渲染预制态）----

/** idle = 还没开始（或在等门禁）；running = 导览进行中；done = 已经收尾（预制态必须已经全撤掉） */
export type TourPhase = 'idle' | 'running' | 'done'
/** used = 正常点「开始使用」走完（只有这一种弹扫码加手机卡）；skipped = 跳过 / Esc */
export type TourOutcome = 'used' | 'skipped'

export type TourRun = {
  phase: TourPhase
  /** 当前第几步（0 起；running 时有效） */
  at: number
  outcome: TourOutcome | null
  /** 扫码卡被点掉过 */
  phoneDismissed: boolean
}

export const initialTour: TourRun = { phase: 'idle', at: 0, outcome: null, phoneDismissed: false }

export const tourBegin = (): TourRun => ({ phase: 'running', at: 0, outcome: null, phoneDismissed: false })
/** 下一步：到第 3 步就不再进（收尾走 tourFinish，不能靠越界） */
export const tourNext = (r: TourRun): TourRun => (r.phase === 'running' && r.at < GUIDE_MAX_STEPS - 1 ? { ...r, at: r.at + 1 } : r)
export const tourBack = (r: TourRun): TourRun => (r.phase === 'running' && r.at > 0 ? { ...r, at: r.at - 1 } : r)
/** 收尾：立刻卸载全部预制态（phase = done），停在最后一步的编号上以便统计 */
export const tourFinish = (r: TourRun, outcome: TourOutcome): TourRun => ({ ...r, phase: 'done', at: GUIDE_MAX_STEPS - 1, outcome })
export const tourStopped = (r: TourRun): TourRun => ({ ...r, phase: 'done', at: 0, outcome: 'skipped' })
/**
 * 撤销运行态（复审 P1-a / P1-c）：门禁失效（另一端走完了 / 断线 / 变成访客页）或旧 Core 不认识 v2 时，
 * 覆盖层和页内预制态必须立刻撤掉。**这不是「走完」**：不写 onboarding.complete、不弹扫码卡、不留 outcome。
 */
export const tourAbort = (r: TourRun): TourRun =>
  r.phase === 'running' ? { ...r, phase: 'done', at: 0, outcome: null, phoneDismissed: false } : r
export const isTouring = (r: TourRun): boolean => r.phase === 'running'
/** 当前那一步；没在跑就是 null（预制态只在 running 期间存在） */
export const currentStep = (r: TourRun): TourStep | null => (r.phase === 'running' ? TOUR_STEPS[r.at] ?? null : null)
/** 这一页此刻是不是正在演示：页面用它决定渲染预制数据（false 一律走真实数据通路） */
export const demoAt = (r: TourRun, id: GuideStep): boolean => currentStep(r)?.id === id
/** 扫码加手机卡：只有「开始使用」正常走完 + 桌面端 + 还没有已绑定的手机 + 没点掉过 */
export const phoneCardWanted = (r: TourRun, f: { desktop: boolean; hasPhone: boolean }): boolean =>
  r.phase === 'done' && r.outcome === 'used' && !r.phoneDismissed && f.desktop && !f.hasPhone
export const dismissPhoneCard = (r: TourRun): TourRun => ({ ...r, phoneDismissed: true })
/**
 * 导览接管了「装到手机上」这张卡（lead 裁决 §7.1 / 复审 6）：导览进行中、或者「开始使用」正常走完之后，
 * 旧的首屏互装卡（components/InstallHint.tsx 的 `InstallPhoneHint`）一律不再出现 —— 否则第一条助手回复一到，
 * 两张卡会同时挂在主聊天顶部。用户点掉导览卡（`dismissPhoneCard`）后仍然抑制：那是「这台机器上这件事我已经处理过了」。
 */
export const tourOwnsPhoneCard = (r: TourRun): boolean =>
  r.phase === 'running' || (r.phase === 'done' && r.outcome === 'used')

/**
 * 导览挂载期间底层根节点要 inert（复审 P1-e）：桌面端 Tab 到侧栏后 Alt+↑/↓ 会经 Sidebar → App → lib/tabOrder
 * 真写 `nav.bar.set`，有旁聊的用户还能 Shift+F10 开菜单去置顶 / 归档。inert 让底层整块不可点、不可聚焦，
 * 焦点只留在导览气泡里（气泡是 .app-root 的兄弟节点，不受影响）。main.tsx 用它决定 `inert`。
 */
export const tourBlocksUnderlying = (r: TourRun): boolean => r.phase === 'running'

/** 起局的三个前提（复审 P1-c / P1-d） */
export type BeginFacts = { open?: boolean; off?: boolean; layers?: number | boolean }
/**
 * 能不能起局：
 * - `open !== true` → 不能（门禁没过）；
 * - `off` → 不能（旧 Core / 版本不认识 v2：起了就是个「看不见的导览」，用户被带进只读示例页且没有退出按钮）；
 * - `layers` 为真 → 暂时不能（层栈里还有没答的 Dialog，典型是全新 Core 首次保存付费 key 后的 `ask_bg_paid`：
 *   起局要跳路由，路由一换 LayerManager 就关掉 close-on-route 的层，Models.tsx 会替用户答「不问」并持久化）。
 */
export const canBeginTour = (f: BeginFacts): boolean => f.open === true && f.off !== true && !f.layers

let run: TourRun = initialTour
const tourListeners = new Set<() => void>()
/** 当前快照（稳定引用：给 useSyncExternalStore 的 getSnapshot 用） */
export const tourState = (): TourRun => run
export function subscribeTour(fn: () => void): () => void {
  tourListeners.add(fn)
  return () => { tourListeners.delete(fn) }
}
function commit(next: TourRun): void {
  if (next === run) return
  run = next
  for (const fn of [...tourListeners]) fn()
}
/** 测试用：把单例拨回初始（业务代码只在重新开始时调 tourBegin） */
export function resetTour(): void { commit(initialTour) }
export function beginTour(): void { commit(tourBegin()) }
export function nextTour(): void { commit(tourNext(run)) }
export function backTour(): void { commit(tourBack(run)) }
export function finishTour(outcome: TourOutcome): TourRun { commit(tourFinish(run, outcome)); return run }
export function stopTour(): void { commit(tourStopped(run)) }
export function abortTour(): void { commit(tourAbort(run)) }
export function hidePhoneCard(): void { commit(dismissPhoneCard(run)) }
/** 页面订阅当前导览状态（React hook；SSR / 单测给同一个快照） */
export const useTour = (): TourRun => useSyncExternalStore(subscribeTour, tourState, tourState)

// ---- RPC 参数（CONTRACT §3.2）：complete / reopen 语义不变 ----

/** onboarding.state 的读参数 */
export const stateParams = (): Record<string, unknown> => ({ version: ONBOARDING_VERSION })

/** onboarding.state 的写参数（v2 的导览不再逐步写 answered，留着给契约与回归测试） */
export function answerParams(step: GuideStep, value?: Record<string, unknown>): Record<string, unknown> {
  return value ? { version: ONBOARDING_VERSION, answer: step, value } : { version: ONBOARDING_VERSION, answer: step }
}

// ---- 进某一步就记一次 answered（lead 裁决 §7.2；Android 侧 FirstRunGuide.kt 走同一张表）----
//
// 契约 §3.2：`answered` 里只出现 `data_sources` / `goals`，`chat` 不写（「说一句话」不是配置项）。
// 写是幂等的（同一步重复写不报错、不加第二遍、不发第二个事件，lib/net 的 RESEND_SAFE 里也登记了 onboarding.state），
// 所以「进第 1 步写一次、从第 2 步退回来又写一次」也是安全的；这里再用一个集合保证一次会话里每步只发一条。
const answeredWarned = new Set<string>()

/** 这一步要不要写 answered / 写哪个值：data_sources、goals 各写自己；chat（第 3 步）不写 */
export const answerStep = (id: GuideStep): GuideStep | null => (id === 'chat' ? null : id)

/**
 * 进入某一步时记一次进度。**失败不阻塞导览**（只 console.warn 一次，同一步不刷第二行）：
 * 进度是附带的，用户真正要的是走完这 3 步。
 */
export function recordStep(client: RequestLike, id: GuideStep): Promise<boolean> {
  const key = answerStep(id)
  if (!key) return Promise.resolve(false)
  return client.request<OnboardingState>('onboarding.state', answerParams(key), 8000)
    .then(() => true)
    .catch((e: unknown) => {
      if (!answeredWarned.has(key)) {
        answeredWarned.add(key)
        console.warn('[pam] Could not save onboarding progress:', (e as { code?: string } | null)?.code ?? e)
      }
      return false
    })
}

/** 测试用：清掉 warn 去重（业务代码不调用） */
export function resetAnswerWarned(): void { answeredWarned.clear() }

/** onboarding.complete：只记 completed=true，不删 answered */
export const completeParams = (): Record<string, unknown> => ({ version: ONBOARDING_VERSION })

/** onboarding.reopen：completed 置回 false、completed_at 清掉、answered 原样保留。**有副作用**，不进 lib/net 的幂等白名单 */
export const reopenParams = (): Record<string, unknown> => ({ version: ONBOARDING_VERSION })

/** 旧 Core 没有 onboarding.*：整层不出现 */
const NO_METHOD = new Set(['unknown_method', 'method_not_found', 'not_implemented', 'not_supported'])
/**
 * 「这一端这一次不该出导览」的一族错误：旧 Core 没这个方法，或者 Core 还是 v1、不认识 `version: 2`
 * （合流前的过渡保护，lead 裁决 §7-3：Core 回 bad_request 时**静默不挂**，不白屏、不弹错）。
 * onboarding.state 是纯读，我们只带一个 version 参数，所以这个方法的 bad_request 只可能是版本对不上。
 */
const SILENT_READ = new Set([...NO_METHOD, 'bad_request'])
export const noOnboarding = (e: unknown) => NO_METHOD.has((e as { code?: string } | null)?.code ?? '')

/** 首读失败的分类：'off' = 旧 Core 没有这个方法 / 版本不认识 v2（安静收起）；'retry' = 其余一切（必须看得见、能自愈） */
export type ReadOutcome = 'off' | 'retry'
export function readOutcome(e: unknown): ReadOutcome {
  const code = (e as { code?: string } | null)?.code ?? ''
  // 模块表明确允许引导时，读请求却被拒绝，必须让用户看到失败。
  if (code === 'module_disabled' && moduleState('onboarding') !== 'on') return 'off'
  return SILENT_READ.has(code) ? 'off' : 'retry'
}

/**
 * Core 回的投影是不是 v2（合流前的过渡保护）：Core 还是 v1 时可能回 `{version: 1, …}` 或干脆回 bad_request，
 * 两种情况都当「这一端这次不出导览」——不白屏、不弹错、也不把 v1 的四屏当成 v2 的三步去渲染。
 * 老 Core 的投影里完全没有 version 字段时不拦（契约四键里它本来就有，缺省只是容忍）。
 */
export const versionOk = (s: OnboardingState | null | undefined): boolean =>
  s != null && (typeof s.version !== 'number' || s.version === ONBOARDING_VERSION)

/** 只用到 request 的那点形状（CoreClient 满足它，单测里给一个假的就够） */
export type RequestLike = { request: <T = any>(method: string, params?: Record<string, unknown>, timeoutMs?: number) => Promise<T> }
/** 重连信号：CoreClient.onState 的订阅形状（订阅时会先同步回调一次当前状态） */
export type ConnLike = { onState?: (l: (c: { state: string }) => void) => () => void }

/** 读一次 Core 的投影（纯读：一个字节都不写，重试安全） */
export const readState = (client: RequestLike): Promise<OnboardingState> =>
  client.request<OnboardingState>('onboarding.state', stateParams(), 8000)

/** 收尾：completed=true（幂等写，弱网重放安全） */
export const completeOnboarding = (client: RequestLike): Promise<OnboardingState> =>
  client.request<OnboardingState>('onboarding.complete', completeParams(), 8000)

/**
 * 首读 + 分类 + 重连后自动重试一次。返回取消函数。
 * - 成功：onState(投影)
 * - unknown_method 一族（旧 Core）：onOff()，安静退出，不上屏、不重试
 * - 其余（offline / timeout / 5xx …）：onFail(e)，并在连接重新变成 connected/local 时自己再读一次；
 *   一次会话最多重试一次，免得读失败变成轮询。
 */
export function watchGuideState(client: RequestLike & ConnLike, hooks: {
  onState: (s: OnboardingState) => void
  onOff: () => void
  onFail: (e: unknown) => void
}): () => void {
  let stopped = false
  let armed = false // 有一次失败的读在等着重连补一次
  let retried = false // 这一次会话已经补过了
  const up = (s: string) => s === 'connected' || s === 'local'
  const read = () => {
    void readState(client).then(
      (v) => {
        if (stopped) return
        armed = false
        hooks.onState(v && typeof v === 'object' ? v : {})
      },
      (e) => {
        if (stopped) return
        if (readOutcome(e) === 'off') { hooks.onOff(); return }
        armed = true
        hooks.onFail(e)
      })
  }
  read()
  const off = client.onState?.((c) => {
    if (stopped || !armed || retried || !up(c?.state)) return
    retried = true; armed = false; read()
  })
  return () => { stopped = true; off?.() }
}

/** 设置里读了 Core 的投影之后：导览是否还该出现（completed 为准；「重新看一遍」时忽略它） */
export const guideWanted = (s: OnboardingState | null, replaying = false): boolean =>
  s != null && (replaying || s.completed === false)

// ---- 「重新看一遍」：先走 Core 的真契约 onboarding.reopen，再本地重播 ----
const REPLAY_KEY = 'pam.onboarding.replay'
const replayListeners = new Set<() => void>()
const announceReplay = () => { for (const l of replayListeners) l() }

/** 1 s 内的连点合并成一次：reopen 有副作用，点两下不该写两遍 */
const REOPEN_MERGE_MS = 1_000
let reopenInflight: Promise<OnboardingState | null> | null = null
let reopenAt = 0
let oldCoreWarned = false

/** 测试用：清掉连点窗口与 warn 去重的状态（业务代码不调用） */
export function resetGuideReopen(): void {
  reopenInflight = null
  reopenAt = 0
  oldCoreWarned = false
}

/**
 * 让 Core 把 completed 置回 false（真契约 onboarding.reopen）。返回 Core 的投影；
 * 只有旧 Core 没有这个方法时允许本地重播。其余失败交给设置页提示。
 * 幂等合并：同一时刻只有一个请求在飞，1 s 内的重复点击直接复用 / 丢弃。
 */
export function reopenGuide(client: RequestLike): Promise<OnboardingState | null> {
  if (reopenInflight) return reopenInflight
  const now = Date.now()
  if (reopenAt && now - reopenAt < REOPEN_MERGE_MS) return Promise.resolve(null)
  reopenAt = now
  const p = client.request<OnboardingState>('onboarding.reopen', reopenParams(), 8000)
    .then((v) => (v && typeof v === 'object' ? v : {}))
    .catch((e: unknown) => {
      const code = (e as { code?: string } | null)?.code ?? ''
      if (noOnboarding(e)) {
        if (!oldCoreWarned) {
          oldCoreWarned = true
          console.warn('[pam] onboarding.reopen unavailable, replaying locally:', code || 'unknown')
        }
      } else {
        reopenAt = 0
        throw e
      }
      return null
    })
    .finally(() => { reopenInflight = null })
  reopenInflight = p
  return p
}

/** 本地那一步：记一次重看请求（覆盖层订阅到就重新打开）。旧 Core / 没有 Core 上下文时的降级路径 */
function openReplayLocally(): void {
  try { localStorage.setItem(REPLAY_KEY, '1') } catch { /* 无痕模式：本次会话仍靠内存里的订阅 */ }
  announceReplay()
}

/**
 * 设置里点了「重新看一遍引导」：**先**让 Core 走真契约（onboarding.reopen），成功之后再本地重播；
 * 旧 Core 回 unknown_method 时保留本地降级并 warn 一次。返回 true = 这次是 Core 把 completed 置回 false 的。
 */
export async function requestGuideReplay(client?: RequestLike | null): Promise<boolean> {
  if (!moduleOn('onboarding')) return false
  const viaCore = client ? (await reopenGuide(client)) !== null : false
  if (!moduleOn('onboarding')) return false
  openReplayLocally()
  return viaCore
}

/** 有没有待处理的重看请求 */
export function guideReplayPending(): boolean {
  try { return localStorage.getItem(REPLAY_KEY) === '1' } catch { return false }
}

/** 重看已经生效、或者用户又走完了一遍：清掉请求，别让它无限重放 */
export function clearGuideReplay(): void {
  reopenAt = 0 // 本轮已结束，下一次主动重播不属于上次连点。
  try { localStorage.removeItem(REPLAY_KEY) } catch { /* 无痕模式 */ }
  announceReplay()
}

export function subscribeGuideReplay(fn: () => void): () => void {
  replayListeners.add(fn)
  return () => { replayListeners.delete(fn) }
}
