// 首次打开导览（计划 §三 WP-3、CONTRACT-1plusn §3.2 §3.3 / §7）：**严格 3 步 Spotlight 真实页面跳转 + 页内临时预制效果**。
// 旧的那套 5 屏配置弹窗（naming / connect / model / permissions / try）已经整块删掉——模型配置只归 ModelGate（修 D4：不再盖死闸门、不再二次确认）。
// 现在的行为（effect 顺序就是这份契约的顺序）：
//   ① **这一层不读模型**：装完 Agent Computer 一连上就该走这 3 步，而那一刻用户正卡在 ModelGate 上、一个可用模型都没有；
//      旧判据把 `models.list.usable === true` 当前置锁，导览于是永远不触发（本次修的根因）。锁已经拆掉，
//      所以这里连 models.list 都不再请求 —— 读到的值只影响一个已不被判定的字段，纯属没人读的网路调用。
//   ② 两门（已连上 && 非访客页）过了才 `watchGuideState` 读 onboarding.state（含 onboarding.updated 订阅）。
//   ③ 门禁 ↔ 运行态：三道门（连上 / 非访客 / 未完成）全过才起局；**门禁失效 / 旧 Core / 版本不认识时立刻撤销运行态**（P1-a / P1-c，
//      撤销不等于走完：不写 complete、不弹扫码卡）；层栈里还有没答的 Dialog（典型 `ask_bg_paid`）时等它答完再起局（P1-d）；
//      `done` 只在「重新看一遍」放行（P1-b）。
//  ③b 起局前的顺序（用户实机反馈）：先加入这台电脑（没有会话时这一层根本不挂）→ 主界面稳定上屏（`TOUR_SETTLE_MS`）
//      → 才起局（`gateStart`）。模型**不在这条链上**：它属于走完落回 `#/chat` 之后 ModelGate 的判断。
//      以前「就绪」的同一帧就起局并立刻跳设置页，
//      本机核自连 / 有存下来的会话时首启页根本不出现，用户连主界面都没看清 → 观感是 spotlight 凭空盖上来。
//   ④ 三步真实路由：首跳 push，导览内部翻步 replace；用户按浏览器后退（popstate）= 想离开 → 走收尾（P1-4）。
//   ⑤ 进某一步记一次 answered（data_sources / goals；chat 不写，失败只 warn 一次、不阻塞）（P1-1）。
//   ⑥ 路由与演示目标就位后，在绘制前同步高光与说明卡；页面、目标和卡片的尺寸变化都重新定位。
//  ③c 前台互斥：只要有一个前台主流程在跑（首屏引导 / 推理引擎安装 / 算力接受弹窗 / 换主机搬家 / 任意设置弹窗），
//      lib/onboarding 的 isForegroundIdle 就判成「不空闲」，3 步引导一律挂起让位（唯一仲裁口，不再一条条加布尔补丁）。
//   ⑦ 收尾：开始使用 / 跳过 / Esc → onboarding.complete → 立刻撤掉全部预制态 → **恒落回 `#/chat`**（`landingMode`：
//      已经在 chat 上就 replace，不再压一条同地址的历史），绝不把人留在设置页 / 目标页那种收尾时的临时页；
//      落回之后要是还没有可用模型，就由 Chat 的 ModelGate 顺接「配模型 / 装引擎」——这一层只管把人送到那个可用落点；
//      只有「开始使用」正常走完（+ 桌面端 + 还没绑手机）才由 Chat.tsx 顶部弹扫码加手机轻卡，它就接管了旧的首屏互装卡（P1-6）。
// 这一层不写任何演示数据（写 Core 的只有 onboarding.state(answer) 与 onboarding.complete 两条真契约）。
// 测试：web/test/firstRunGuide.test.ts
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import type { CoreClient } from '../lib/client'
import { CoreCtx, go, replaceRoute, useConn, useRoute } from '../lib/core'
import { LIST_PARAMS } from '../lib/sources'
import { cacheKey, queryCache } from '../lib/jobs'
import { flight } from '../lib/queryFlight'
import { t } from '../lib/i18n'
import { layerManager } from '../lib/layerManager'
import { carryState, subscribeCarry } from '../lib/ownMachine'
import { useLayer } from '../lib/useLayer'
import { useModule } from '../lib/modules'
import { Icon } from './Icon'
import {
  abortTour, backTour, beginTour, canBeginTour, clearGuideReplay, completeOnboarding, currentStep, finishTour,
  gateBeforeState, gateOpen, gateStart, guideReplayPending, installInFlight, isTouring, nextTour, recordStep,
  settledEnough, subscribeGuideReplay, TOUR_SETTLE_MS, tourBlocksUnderlying, tourStepNo, useForeground, useTour, versionOk,
  watchGuideState, watchInstall, type ForegroundFacts, type HostRoute, type OnboardingState, type TourStep,
} from '../lib/onboarding'

/** 锚点元素 → 挖孔矩形（视口坐标） */
type Box = { top: number; left: number; width: number; height: number }

/** ③a 的安装状态：pending = 刚订上、第一拍还没回来（不许用旧结论起局）；busy = 在装；clear = 没在装 */
type InstallAsk = 'pending' | 'busy' | 'clear'

const COMPACT_PAD = { x: 12, y: 12 }
const GAP = 16
const EDGE = 8

/** 两侧取较窄一边的余量。矮窗还要给右侧说明卡和间隔留位置。 */
export function tourPadding(box: Pick<Box, 'left' | 'width'>, viewport: number, sideWidth = 0) {
  const right = viewport - box.left - box.width - (sideWidth ? sideWidth + GAP : 0)
  const pad = viewport > 760 ? { x: 24, y: 20 } : COMPACT_PAD
  return { x: Math.min(pad.x, box.left - EDGE, right - EDGE), y: pad.y }
}

/** 只圈页面内容，说明卡默认与孔等宽。矮窗分栏，长内容在孔内滚动。 */
export function tourPlacement(box: Box, top: number, bottom: number, cardHeight: number, sideWidth = 0, pad = COMPACT_PAD) {
  const left = box.left - pad.x
  const width = box.width + pad.x * 2
  const below = bottom - box.top - pad.y - GAP - cardHeight
  const above = box.top - pad.y - GAP - cardHeight
  const placeAbove = box.height > below && above >= top
  const limit = Math.max(0, sideWidth > 0 || placeAbove ? bottom - box.top - pad.y : below)
  const hole = { top: box.top - pad.y, left, width, height: Math.min(limit, box.height) + pad.y * 2 }
  const card = sideWidth
    ? { top: Math.min(hole.top, bottom - cardHeight), left: left + width + GAP, width: sideWidth }
    : { top: placeAbove ? above : hole.top + hole.height + GAP, left, width }
  return { hole, card, limit }
}

/**
 * 收尾的落点（纯函数，单测直接断言）：**落点恒为 `#/chat`，绝不停在收尾时的临时页**。
 * 第 3 步本身就在 `#/chat`，但「跳过」可能发生在第 1 步（设置 › 数据源）或第 2 步（目标）——
 * 那两页是给导览看的，导览一撤就是空壳，把人留在那儿比什么都不做更糟。
 * 这里只决定用哪种写法落过去：已经在 `#/chat` 上就 `replace`（同地址再 push 一条只会让返回键多出一层空的），
 * 从别的页收尾（跳过 / Esc / 浏览器后退）才 `push`，用户按返回还能回到刚才那一页。
 */
export const landingMode = (page: string, q: URLSearchParams): 'push' | 'replace' =>
  page === 'chat' && [...q.keys()].length === 0 ? 'replace' : 'push'

/**
 * 收尾后本端记下的 onboarding.state（纯函数，单测直接钉）：`completed: true` + `completed_at`。
 * 为什么要先在本地落定：Core 那条 `onboarding.complete` 是异步的（弱网还会失败），这段时间里门禁必须已经判成
 * 「走完了」（`gateOpen` 只在 `completed === false` 时才挂这一层），否则一次迟到的 onboarding.updated 就会把
 * 导览又拉起来。`answered` 原样带着——契约里 complete 只写 completed，不删 answered。
 */
export const markedDone = (prev: OnboardingState | null, at: string): OnboardingState =>
  ({ ...(prev ?? {}), completed: true, completed_at: at })

/** 上一步 / 跳过 / 下一步 / 开始使用 这四颗按钮分别叫什么（CONTRACT §3.3 的按钮列） */
const LABEL = {
  back: t('上一步'),
  skip: t('跳过'),
  next: t('下一步'),
  start: t('开始使用'),
} as const

/**
 * 气泡本体：单测直接 renderToStaticMarkup 就能逐字对账三步的进度 / 标题 / 说明 / 按钮。
 * 它只读 `TOUR_STEPS`（进度 / 正文 / 按钮列），**一个模型字段都不碰**：所以「还没配模型 / 一个可用项都没有」
 * 时三步照样逐字渲染，不会因为取值落空而抛、也不会空转成一个没有按钮的气泡。
 * 按钮顺序照表格：`上一步｜跳过｜下一步`、`上一步｜跳过｜开始使用`。
 *
 * 说明和按钮按卡片可用宽度分栏或换行。
 */
export function GuideBubble({ step, onBack, onSkip, onNext, onStart }: {
  step: TourStep
  onBack: () => void
  onSkip: () => void
  onNext: () => void
  onStart: () => void
}) {
  const act = { back: onBack, skip: onSkip, next: onNext, start: onStart }
  return (
    <div className="tour-bubble tour-card" role="dialog" aria-modal="true" aria-label={t('上手引导')}>
      <div className="tour-card-head">
        <span className="tour-card-ico" aria-hidden="true"><Icon name={step.icon} size={18} /></span>
        <p className="t-body tour-card-title">{step.title}</p>
        <span className="t-caption tour-progress tour-card-pill">{step.progress}</span>
      </div>
      <p className="t-caption tour-card-note">{step.body}</p>
      <div className="tour-actions">
        {step.buttons.map((b) => (
          <button key={b} type="button" className={`btn sm${b === 'next' || b === 'start' ? ' primary' : ''}`}
            onPointerDown={e => { if (e.button === 0) e.currentTarget.setPointerCapture(e.pointerId) }}
            onPointerMove={e => {
              // 按住期间窗口可以换尺寸，主动拖离按钮则仍应取消点击。
              const button = e.currentTarget
              if (button.hasPointerCapture(e.pointerId) && !button.contains(document.elementFromPoint(e.clientX, e.clientY))) {
                button.releasePointerCapture(e.pointerId)
              }
            }}
            onClick={act[b]}>{LABEL[b]}</button>
        ))}
      </div>
    </div>
  )
}

// 引导与设置按连接和绑定隔离。切换时清掉上一台电脑的数据源缓存和在途请求。
let sourceOwner: { client: CoreClient; binding: string } | undefined
export function useSourceSession(client: CoreClient) {
  const binding = () => JSON.stringify([client.session?.host_id || client.info.hostId || client.session?.base, client.session?.owner_id])
  const [owner, setOwner] = useState(sourceOwner)
  useLayoutEffect(() => {
    if (!client?.onState) return
    const sync = () => {
      const id = binding()
      if (sourceOwner?.client !== client || sourceOwner.binding !== id) {
        const key = cacheKey('sources.list', JSON.stringify(LIST_PARAMS))
        queryCache.delete(key)
        flight.forget(key)
        sourceOwner = { client, binding: id }
      }
      setOwner(sourceOwner)
    }
    sync()
    return client.onState(sync)
  }, [client])
  if (!client?.session && !client?.info?.hostId) return ''
  return owner?.client === client && owner.binding === binding() ? owner.binding : null
}

/** 覆盖层入口（main.tsx 挂在主界面之上；在 App 的 CoreCtx.Provider 外面，所以这里自己给上下文） */
export function FirstRunGuide(props: {
  client: CoreClient
  /** 宿主路由分类（lib/onboarding.ts 的 hostRouteOf，main.tsx 按当前路由算好传进来）：guest → 这一层整块不出 */
  hostRoute?: HostRoute
  onClose?: () => void
}) {
  const session = useSourceSession(props.client)
  if (session === null) return null
  return (
    <CoreCtx.Provider value={props.client}>
      <GuideBody key={session} {...props} />
    </CoreCtx.Provider>
  )
}

function GuideBody({ client, hostRoute = 'owner', onClose }: { client: CoreClient; hostRoute?: HostRoute; onClose?: () => void }) {
  const route = useRoute()
  const conn = useConn()
  const up = conn.state === 'connected' || conn.state === 'local'
  const moduleOn = useModule('onboarding')
  // 设置里点了「重新看一遍引导」：这一次忽略 Core 的 completed（其余状态照旧以 Core 为准）
  const replaying = useSyncExternalStore(subscribeGuideReplay, guideReplayPending, guideReplayPending)
  const tour = useTour()
  // 这一层**不读** models.list（也**不读** onboarding.state，直到门禁过了）：模型配没配好不归它管 ——
  // 装完 Agent Computer 一连上就该走这 3 步，配模型是走完落回 #/chat 之后 ModelGate 的事。
  // 以前那次 models.list 只喂给 GateFacts.modelsUsable，而 lib/onboarding 已经不拿它做判定，
  // 于是这条网路请求成了一个没人读的调用（读到的值只影响一个不被看的字段）—— 干脆删掉，
  // 少一条连上就发的请求、少一个 models.updated 就重渲染的订阅。将来要在气泡里展示模型状态，再按展示需要读。
  const [state, setState] = useState<OnboardingState | null>(null)
  const [bad, setBad] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [off, setOff] = useState(false) // 旧 Core 没有 onboarding.* / 版本不认识 v2：整层不出现
  // 上屏稳定窗口（lib/onboarding.ts 的 TOUR_SETTLE_MS）：连上之后再等一窗口才允许起局（模型不在这条链上）
  const [settled, setSettled] = useState(false)
  const [layersOpen, setLayersOpen] = useState(() => layerManager.hasOpenLayers()) // 设置里有没有没答的 Dialog
  const finished = useRef(false) // 本端已经收尾：等「重新看一遍」才允许再起局
  const recorded = useRef(new Set<string>()) // 这一轮已经记过 answered 的步
  const jumped = useRef(false) // 首跳用 push，之后翻步用 replace（不让历史越堆越深）

  // ---- ① 门禁（已连上 && 非访客页）过了才读 onboarding.state（不满足就连这一个请求都不发）----
  // 判据里没有模型：`models.list.usable === true` 那道前置锁已经由 lib/onboarding 拆掉，
  // 所以这里也不传 modelsUsable（GateFacts 里它是可选字段）—— 传了反而像是在说「模型会影响判定」。
  const before = moduleOn && gateBeforeState({ connected: up, hostRoute })

  // ---- ②b 顺序：加入这台电脑（= connected，没有会话时这一层根本挂不上）→ 主界面稳定上屏（TOUR_SETTLE_MS）
  //      → 才起局。用户实机反馈「应该是先加入电脑，后面几步出现这个 spotlight」：
  //      前两步本来就在前面（main.tsx 的 FirstOpen / ReconnectGate 两支先 return），但以前「就绪」的同一帧就起局并
  //      立刻跳到设置页，本机核自连 / 有存下来的会话时首启页根本不出现，用户连主界面都没看清 → 观感是导览凭空盖上来。
  //      这里让主界面先站一会儿；窗口内掉线或变成访客页（before 变 false）就撤掉窗口、从头计时。
  //      模型配好没配好都不动这个窗口：它只认「人已经在主界面上」。
  useEffect(() => {
    setSettled(false)
    if (!before) return
    const readyAt = Date.now()
    const id = window.setTimeout(() => setSettled(settledEnough(readyAt, Date.now())), TOUR_SETTLE_MS)
    return () => window.clearTimeout(id)
  }, [before])

  const readGuide = useCallback(() => {
    if (!before) return
    setBad(false)
    setOff(false)
    const stop = watchGuideState(client, {
      onState: (v) => {
        // Core 还是 v1（回 version:1）时这一端静默不挂：v1 的四屏不能当成 v2 的三步渲染（lead 裁决 §7-3）
        if (!versionOk(v)) { setOff(true); return }
        setBad(false)
        setState(v)
      },
      onOff: () => setOff(true),
      onFail: (e) => {
        setBad(true)
        console.warn('[pam] Could not load onboarding state. Retrying on reconnect:', (e as { code?: string } | null)?.code ?? e)
      },
    })
    const offEvent = client.on((m) => {
      if (m.type !== 'event' || m.event !== 'onboarding.updated') return
      const next = (m.payload ?? {}) as OnboardingState
      setBad(false)
      setState((prev) => ({ ...(prev ?? {}), ...next }))
    })
    return () => { stop(); offEvent() }
  }, [client, before])
  useEffect(readGuide, [readGuide, attempt])
  useEffect(() => {
    if (!moduleOn) {
      setState(null)
      if (replaying) clearGuideReplay()
    }
  }, [moduleOn, replaying])

  // ---- 收尾：立刻卸载全部预制态 → 写 onboarding.complete → 恒落回 #/chat（绝不留在临时页 / 空白页）----
  // 落点见 landingMode：第 3 步本来就在 #/chat，「跳过」却可能发生在第 1、2 步那种只为导览存在的页面上，
  // 收尾时人必须站到主聊天去 —— 那上面要是还没有可用模型，Chat 的 ModelGate 会自己接管「配模型 / 装引擎」，
  // 这一层只负责把人送到那个可用落点，不自己再弹任何东西。
  const finish = useCallback((outcome: 'used' | 'skipped') => {
    if (finished.current) return // 连点 / Esc 与点击同时到：只收一次（重新看一遍会把它清掉）
    finished.current = true
    finishTour(outcome)                           // 先撤预制态（页面同步回到真实数据通路）
    setState((prev) => markedDone(prev, new Date().toISOString())) // 本地先落定 completed：门禁立刻判成「走完」
    void completeOnboarding(client).catch(() => {}) // 唯一的写：契约 onboarding.complete（幂等）
    clearGuideReplay()                            // 这一趟结束了，别再让它重放
    // 落点恒为 #/chat：已经在 chat 上就原地替换（不再压一条同地址的历史），从别的页收尾才正向跳回来
    if (landingMode(route.page, route.q) === 'replace') replaceRoute('chat')
    else go('chat')
    onClose?.()
  }, [client, onClose, route])

  // ---- ③ 门禁 ↔ 运行态（P1-a / P1-b / P1-c / P1-d）----
  const completed = replaying ? false : state?.completed
  // ---- ③a 装推理引擎期间不起局（V5 实机回归：安装被 3 步引导抢视图）----
  // 现场：刚连上、还没配模型的人在 #/chat 上点「安装推理引擎」，进度卡 252ms 就出现，但 5005ms 时导览起局
  // 把路由推到 #/settings?p=data-sources —— 安装还在跑，进度卡被导航带出视野。抢视图的是**起局后的那次导航**，
  // 所以这里只做一件事：把「有没有安装在跑」交给 gateStart 当否决项，起局本身推迟（不在渲染层藏卡）。
  // 信号取自 Core 的安装进度真源（lib/onboarding 的 watchInstall，内部就是进度卡用的那条 engine_progress），
  // 这里只留一个小状态；读不到就当没在装（旧 Core 行为与改动前完全一致）。
  // 只在「这一层真的可能要起局」时问：连上 + 非访客页 + 还没走完 + 导览没在跑。其余时候一个请求都不发。
  // pending = 刚（重新）订上、第一拍还没回来：这一两帧**不许拿上一次的旧结论起局**，
  // 否则「用户刚点了安装 → 1.5s 上屏窗口恰好到期」那一帧照样会放行，进度卡还是会被抢走（轮询间隔里的空档）。
  const tracking = before && !off && completed === false && !isTouring(tour)
  // 渲染时就区分订阅，避免用上一次的 clear 提前开始引导。
  const check = useMemo(() => ({}), [client, tracking, settled])
  const [install, setInstall] = useState<{ check: object; value: InstallAsk }>({ check, value: 'pending' })
  const inst = install.check === check ? install.value : 'pending'
  useEffect(() => {
    if (!tracking) return
    let active = true
    const setInst = (next: InstallAsk | ((prev: InstallAsk) => InstallAsk)) => {
      if (active) setInstall(prev => ({ check, value: typeof next === 'function' ? next(prev.value) : next }))
    }
    setInst((prev) => (prev === 'busy' ? prev : 'pending'))
    const stop = watchInstall(client, {
      onProgress: (p) => setInst(installInFlight(p) ? 'busy' : 'clear'),
      // 读不到就放行（旧 Core 没有这条 RPC / 非主人连接被拒）：拦着反而让 3 步引导永远起不来
      onFail: () => setInst('clear'),
    })
    return () => { active = false; stop() }
    // settled 进依赖：上屏窗口一到期就重新问一次。用户可能在窗口里才点的「安装推理引擎」，
    // 秒级轮询那一拍还没到，只有在这里重订才能立刻看见它。
  }, [client, tracking, check])
  // 两道判据同样不传模型：没配好模型的人这一刻就该看见导览（模型门在 Chat 那边，走完落回 #/chat 才轮到它）
  const open = moduleOn && gateOpen({ connected: up, hostRoute, completed })
  // ---- ③c 前台流程互斥：唯一仲裁口（lib/onboarding 的 isForegroundIdle）----
  // 五个前台主流程各报一条事实，组件里**不再**出现「又一个 if」：
  //   first_open      ← 首屏引导自己 hold（components/FirstOpen.tsx）
  //   engine_install  ← Core 的安装进度真源（inst，见 ③a；读不到就放行）
  //   compute_accept  ← ShareAccept 开着的时候 hold
  //   host_move       ← lib/ownMachine 的 carryState（搬家中 / 切主机中）
  //   settings_dialog ← layerManager 里还没答的层
  // 新增一个前台流程的正确做法是往 FOREGROUND_FLOWS 加成员 + 让那个流程 holdForeground，
  // 不是回来再补一个布尔（过去 48h 三次反复都出在这条路上）。
  const held = useForeground()
  const carry = useSyncExternalStore(subscribeCarry, carryState, carryState)
  const foreground = useMemo<ForegroundFacts>(() => ({
    first_open: held.first_open === true,
    engine_install: inst === 'busy' || held.engine_install === true,
    compute_accept: held.compute_accept === true,
    host_move: held.host_move === true || carry.running || carry.step !== null,
    settings_dialog: layersOpen || held.settings_dialog === true,
  }), [held, inst, carry.running, carry.step, layersOpen])
  // 起局比「挂载」多两条：主界面已经稳定上屏（见 ②b）、前台空闲（见 ③c，仲裁器唯一判据）。
  // inst 一变（装完 / 取消 / 失败 / 第一拍回来）foreground 就变，下面那条 effect 的依赖里有它 → 重新求值、真的会起局。
  const eligible = gateStart({
    connected: up, hostRoute, completed,
    settled: settled && inst !== 'pending', // 窗口过期了、而且安装状态已经问回过一次（pending 那几帧不算准备好）
    foreground,
  })
  // 层栈变化（设置里弹出 / 答完一个 Dialog）：把「有没有没答的层」重新折进仲裁器
  useEffect(() => layerManager.subscribe(() => setLayersOpen(layerManager.hasOpenLayers())), [])
  useEffect(() => {
    // 旧 Core / 版本不认识：连「看不见的导览」都不许起（P1-c）。撤销运行态不写 complete、不弹扫码卡。
    if (off || !open) {
      if (tour.phase === 'running') abortTour()
      return
    }
    if (tour.phase === 'running') return
    // 本端刚收尾过：只有「重新看一遍」才允许再起局（P1-b）。否则 Core 那边一次迟到的 updated 就会把导览又拉起来。
    if (finished.current && !replaying) return
    // 层栈里还有没答的 Dialog（典型：全新 Core 首次存付费 key 后的 ask_bg_paid）：等它答完再起局，
    // 绝不用一次路由跳转把它关掉（那会把用户没答的问题持久化成「不问」）（P1-d）
    if (!canBeginTour({ open: eligible, off, layers: layerManager.hasOpenLayers() })) return
    finished.current = false
    recorded.current.clear()
    jumped.current = false
    beginTour()
  }, [open, eligible, off, tour.phase, replaying, layersOpen])

  const step = moduleOn ? currentStep(tour) : null

  // ---- ④ 跳真实路由：首跳 push、翻步 replace；地址已经对上就什么都不做 ----
  const want = step?.q ?? {}
  const same = route.page === step?.page && Object.keys(want).every((k) => route.q.get(k) === want[k])
    && [...route.q.keys()].every((k) => k in want)
  useLayoutEffect(() => {
    if (off || !step) return
    if (same) { jumped.current = true; return }
    if (jumped.current) replaceRoute(step.page, step.q)
    else { jumped.current = true; go(step.page, step.q) }
  }, [off, step, same])

  // 用户按浏览器后退 / 前进 = 想离开这个导览：视为退出（complete + 卸载），否则下面的路由 effect 会立刻把他推回来（P1-4）
  const finishRef = useRef(finish)
  finishRef.current = finish
  useEffect(() => {
    if (!step || typeof window === 'undefined') return
    const onPop = () => { finishRef.current('skipped') }
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [!!step]) // eslint-disable-line react-hooks/exhaustive-deps

  // ---- ⑤ 进某一步记一次 answered（P1-1：data_sources / goals 写，chat 不写；失败只 warn 一次，不阻塞）----
  useEffect(() => {
    if (!step) return
    if (recorded.current.has(step.id)) return
    recorded.current.add(step.id)
    void recordStep(client, step.id)
  }, [client, step?.id]) // eslint-disable-line react-hooks/exhaustive-deps

  // 每次翻步都换掉覆盖层节点。路由尚未同步或 Suspense 仍在加载时，不给临时位置挂可点击的按钮。
  const rootRef = useRef<HTMLDivElement>(null)
  const keyboardStep = useRef(false)
  const id = useId()
  const z = useLayer(!!step, { id, kind: 'dialog', routePolicy: 'persist', onClose: () => finish('skipped') })
  useLayoutEffect(() => {
    const root = rootRef.current
    const page = document.getElementById('page')
    if (!root || !page || !step || !same) return
    const card = root.querySelector<HTMLElement>('.tour-anchor')!
    const hole = root.querySelector<HTMLElement>('.tour-hole')!
    const buttons = [...card.querySelectorAll<HTMLButtonElement>('.tour-actions button')]
    const topLayer = () => layerManager.getStackSnapshot().at(-1)?.id === id
    let target: HTMLElement | null = null
    let thread: HTMLElement | null = null
    const ro = new ResizeObserver(() => measure())
    const clearLimit = () => {
      target?.style.removeProperty('--tour-available')
      target?.style.removeProperty('--tour-overflow')
    }
    const show = (anchored: boolean) => {
      root.classList.toggle('has-hole', anchored)
      root.classList.toggle('no-hole', !anchored)
      const first = root.classList.contains('is-measuring')
      root.classList.remove('is-measuring')
      if (first && topLayer()) {
        // 浏览器可能把脚本聚焦也判成 :focus-visible。键盘翻步则保留焦点环。
        root.classList.toggle('auto-focus', !keyboardStep.current)
        keyboardStep.current = false
        card.querySelector<HTMLButtonElement>('.primary')?.focus({ preventScroll: true })
      }
    }

    // 直接在绘制前同步这两个覆盖层的几何。先确定宽度，再按当前文案的真实折行高度排版。
    const measure = () => {
      const node = page.querySelector<HTMLElement>(`[data-tour="${step.anchor}"]`)
      const header = page.querySelector<HTMLElement>('.cn-head, .goals-head')
      if (target !== node) {
        clearLimit()
        target = node
        thread?.removeEventListener('scroll', measure)
        thread = node?.closest<HTMLElement>('.tour-thread') ?? null
        thread?.addEventListener('scroll', measure)
        ro.disconnect()
        for (const el of [page, header, thread, node?.parentElement, node, card]) if (el) ro.observe(el)
        hole.scrollTop = 0
      }
      if (!node) {
        // 模块关闭或加载失败时仍保留跳过与下一步。加载占位没有可供定位的内容。
        if (page.querySelector('.empty, .page-state[role="alert"]')) {
          card.removeAttribute('style')
          show(false)
        } else root.classList.add('is-measuring')
        return
      }
      // #page 已经扣除了磁盘条、聊天顶栏与底部导航。sticky 标题是锚点的兄弟，不能沿祖先链查找。
      const view = page.getBoundingClientRect()
      const top = Math.max(0, view.top, header?.getBoundingClientRect().bottom ?? 0) + EDGE
      const bottom = Math.min(window.innerHeight, view.bottom) - EDGE
      const scroll = thread ?? page
      let rect = node.getBoundingClientRect()
      const sideWidth = parseFloat(getComputedStyle(node).getPropertyValue('--tour-side')) || 0
      const pad = tourPadding(rect, window.innerWidth, sideWidth)
      card.style.width = (sideWidth || rect.width + pad.x * 2) + 'px'
      const height = card.getBoundingClientRect().height
      const natural = node.scrollHeight > node.clientHeight ? node.scrollHeight : rect.height
      // 只移动当前内容滚动区，不让 scrollIntoView 连带移动外壳或顶栏。
      const fitsBelow = rect.top + natural + pad.y + GAP + height <= bottom
      const fitsAbove = rect.top - pad.y - GAP - height >= top && rect.top + natural + pad.y <= bottom
      if (rect.top < top + pad.y || (sideWidth ? rect.top + natural + pad.y > bottom : !fitsBelow && !fitsAbove)) {
        const next = Math.max(0, Math.min(scroll.scrollHeight - scroll.clientHeight, scroll.scrollTop + rect.top - top - pad.y))
        if (next !== scroll.scrollTop) {
          scroll.scrollTop = next
          rect = node.getBoundingClientRect()
        }
      }
      const { hole: frame, card: pos, limit } = tourPlacement({
        left: rect.left, top: rect.top, width: rect.width, height: natural,
      }, top, bottom, height, sideWidth, pad)
      if (natural > limit) {
        // 限高和占位一起生效，外层滚动范围不变。否则末组缩短会夹回 scrollTop，反过来改变卡片的上下位置。
        node.style.setProperty('--tour-available', limit + 'px')
        node.style.setProperty('--tour-overflow', (natural - limit) + 'px')
      } else clearLimit()
      // 长列表本体处于 inert 底页。让孔内的透明滚动区接收滚轮、触摸和翻页键，只同步滚动位置。
      const overflow = node.scrollHeight - node.clientHeight
      hole.classList.toggle('scrollable', overflow > 0)
      hole.style.setProperty('--tour-overflow', overflow + 'px')
      Object.assign(hole.style, { top: frame.top + 'px', left: frame.left + 'px', width: frame.width + 'px', height: frame.height + 'px' })
      Object.assign(card.style, { top: pos.top + 'px', left: pos.left + 'px' })
      show(true)
    }

    const key = (e: KeyboardEvent) => {
      if (e.altKey || e.ctrlKey || e.metaKey || !topLayer() || root.classList.contains('is-measuring')) return
      root.classList.remove('auto-focus')
      if (e.key === 'PageUp' || e.key === 'PageDown') {
        e.preventDefault()
        if (target) hole.scrollTop += (e.key === 'PageUp' ? -1 : 1) * target.clientHeight
      }
      if (e.key !== 'Tab') return
      e.preventDefault()
      const i = buttons.findIndex(button => button === document.activeElement)
      const next = i < 0 ? (e.shiftKey ? buttons.length - 1 : 0) : (i + (e.shiftKey ? -1 : 1) + buttons.length) % buttons.length
      buttons[next].focus({ preventScroll: true })
    }
    const syncScroll = () => { if (target) target.scrollTop = hole.scrollTop }
    const mo = new MutationObserver(measure)
    mo.observe(page, { childList: true, subtree: true, attributes: true, attributeFilter: ['data-tour'] })
    window.addEventListener('resize', measure)
    page.addEventListener('scroll', measure)
    hole.addEventListener('scroll', syncScroll)
    window.addEventListener('keydown', key, true)
    measure()
    return () => {
      ro.disconnect()
      mo.disconnect()
      clearLimit()
      window.removeEventListener('resize', measure)
      page.removeEventListener('scroll', measure)
      thread?.removeEventListener('scroll', measure)
      hole.removeEventListener('scroll', syncScroll)
      window.removeEventListener('keydown', key, true)
    }
  }, [id, step, same])

  if (hostRoute === 'guest') return null // 访客 / 分享 / 只读页：这一层连读都不读，DOM 里也不该有
  if (!moduleOn) return null
  if (off) return null
  if (!step && bad) return (
    <div className="toast-pane frg-retry" role="status" style={{ top: 'calc(env(safe-area-inset-top) + 16px)', bottom: 'auto' }}>
      <div className="toast">
        {t('引导没读出来，连上后再试一次')}
        <button className="toast-act" disabled={!up} onClick={() => setAttempt(n => n + 1)}>{t('重试')}</button>
      </div>
    </div>
  )
  if (!step) return null

  return (
    <div key={step.id} ref={rootRef} className="tour-root no-hole is-measuring" data-step={step.id}
      onClickCapture={e => { keyboardStep.current = e.detail === 0 }}
      style={{ zIndex: z }} data-blocking={tourBlocksUnderlying(tour) ? '1' : undefined}>
      <div className="tour-scrim" aria-hidden="true" />
      <div className="tour-hole" aria-hidden="true" tabIndex={-1} />
      <div className="tour-anchor">
        <GuideBubble step={step} onBack={backTour} onSkip={() => finish('skipped')} onNext={nextTour} onStart={() => finish('used')} />
      </div>
    </div>
  )
}

/** 三步导览的进度文本，与步骤表中的 no/total 一致。 */
export const tourProgress = (no: number): string => tourStepNo(no)?.progress ?? ''
