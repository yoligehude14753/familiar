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
//   ⑥ 量锚点（P12 重构）：ResizeObserver + MutationObserver + rAF 收敛后再渲染，只提交**收敛后**的矩形（换步不再连跳 3 次）；
//      算进顶部条 / 页内 sticky 页头的高度；气泡按锚点中心水平居中并视口夹紧（消除 652 锚点 vs 544 气泡的 102px 固定偏移）。
//  ③c 前台互斥：只要有一个前台主流程在跑（首屏引导 / 推理引擎安装 / 算力接受弹窗 / 换主机搬家 / 任意设置弹窗），
//      lib/onboarding 的 isForegroundIdle 就判成「不空闲」，3 步引导一律挂起让位（唯一仲裁口，不再一条条加布尔补丁）。
//   ⑦ 收尾：开始使用 / 跳过 / Esc → onboarding.complete → 立刻撤掉全部预制态 → **恒落回 `#/chat`**（`landingMode`：
//      已经在 chat 上就 replace，不再压一条同地址的历史），绝不把人留在设置页 / 目标页那种收尾时的临时页；
//      落回之后要是还没有可用模型，就由 Chat 的 ModelGate 顺接「配模型 / 装引擎」——这一层只管把人送到那个可用落点；
//      只有「开始使用」正常走完（+ 桌面端 + 还没绑手机）才由 Chat.tsx 顶部弹扫码加手机轻卡，它就接管了旧的首屏互装卡（P1-6）。
// 这一层不写任何演示数据（写 Core 的只有 onboarding.state(answer) 与 onboarding.complete 两条真契约）。
// 测试：web/test/firstRunGuide.test.ts
import { useCallback, useEffect, useId, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import type { CoreClient } from '../lib/client'
import { CoreCtx, go, replaceRoute, useConn, useRoute } from '../lib/core'
import { t } from '../lib/i18n'
import { layerManager } from '../lib/layerManager'
import { carryState, subscribeCarry } from '../lib/ownMachine'
import { useLayer } from '../lib/useLayer'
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

/** 锚点测量的收敛上限（帧）：列表进场动画 / 图片回流期间矩形一直在变，超过就按当前值落定，绝不无限等 */
const MEASURE_MAX_FRAMES = 12
/** 锚点一直不出现时的兜底（毫秒）：先把气泡放正中（与改动前一致），不让用户盯着空白遮罩 */
const MEASURE_FALLBACK_MS = 420
/** 两个矩形算不算同一处（0.5px 内视为没动，避免亚像素抖动反复提交） */
const sameBox = (a: Box | null, b: Box | null): boolean =>
  a === b || (!!a && !!b && Math.abs(a.top - b.top) < 0.5 && Math.abs(a.left - b.left) < 0.5
    && Math.abs(a.width - b.width) < 0.5 && Math.abs(a.height - b.height) < 0.5)

/** 气泡大致高度：`below` 用它算「下面放得下吗」，`above` 用它算「上面放得下吗」 */
const BUBBLE_H = 220

/** 气泡宽度：与 CSS 的 `width: min(360px, calc(100vw - 32px))` 同一口径（放宽到 240 是为了极窄窗仍可读） */
export const bubbleWidth = (vw: number): number => Math.min(360, Math.max(240, vw - 32))
/** 视口夹紧（上下界相等也不炸） */
const clamp = (v: number, lo: number, hi: number): number => Math.max(lo, Math.min(v, hi))

/**
 * 气泡落点（纯函数，单测直接断言）：
 * - 没有锚点 → 视口正中（**绝不能**沿用 `above`：那条规则是 `translateY(-100%)`，没有 top/left 时会把气泡顶到视口外，
 *   用户只剩半屏黑遮罩、只能盲按 Esc —— 审计必修 2）；
 * - 锚点整个在视口外（真实源多时 core 分组被排到下面、或页面还没滚动）→ 也走正中，绝不用越界坐标（复审 P1-3）；
 * - 上下都放不下 → 正中；只放得下一边就贴那一边；左右一律夹进视口。
 *
 * **水平（P12 的 102px 根治）**：气泡中心对齐锚点中心，再夹进 [16, vw - width - 16]。
 * 旧版是 `left = clamp(box.left)`（拿气泡左边缘去贴锚点左边缘）：第 3/3 步实测锚点 652、气泡 544，
 * 恒定偏左 102px，看着像「气泡没对准」。居中 + 夹紧之后，宽锚点（数据源卡片 900 宽）也自然落在正中。
 *
 * `bubbleH` 必须是**实测**高度（组件用 getBoundingClientRect + ResizeObserver 量了传进来，量到之前用 BUBBLE_H 兜底）：
 * 固定 220 会把「下方其实放得下」的锚点误判成放不下 → 回退正中 → 气泡压住锚点的第二行（P3-1，1440×900 第 1 步实测）。
 * 英文文案更长、窄窗更矮，只能用真的高度自适应。
 *
 * `topInset` 是**顶部条压住的高度**（`.topbar` / 页内 sticky 页头贴住视口顶部时那段，见 topInsetOf）：
 * 气泡上下边界、以及「上面还放得下吗」都要从这条线往下算，否则气泡会藏在那条不透明的页头下面（P12）。
 */
export type TourPlacement = { where: 'below' | 'above' | 'center'; style?: { top: number; left: number } }
export function tourPlacement(box: Box | null, vw: number, vh: number, bubbleH = BUBBLE_H, topInset = 0): TourPlacement {
  if (!box) return { where: 'center' }
  if (box.height <= 0 || box.width <= 0) return { where: 'center' }
  if (box.top + box.height < 8 || box.top > vh - 8) return { where: 'center' } // 锚点整个在视口外
  const width = bubbleWidth(vw)
  // 按锚点中心居中 + 视口夹紧：不再用 box.left 左对齐（那正是固定偏移 102px 的来源）
  const center = box.left + box.width / 2
  const left = Math.round(clamp(center - width / 2, 16, Math.max(16, vw - width - 16)))
  // 顶部条压住的那一段：气泡的上边界不许越过它（center 落点由 CSS 居中，不受影响）
  const ceiling = Math.round(Math.max(8, topInset + 8))
  const roomBelow = vh - (box.top + box.height)
  const roomAbove = box.top - ceiling
  if (roomBelow > bubbleH + 24) {
    return { where: 'below', style: { top: Math.round(Math.max(box.top + box.height + 12, ceiling)), left } }
  }
  if (roomAbove > bubbleH + 24) return { where: 'above', style: { top: Math.round(box.top - 12), left } }
  return { where: 'center' }
}

/** W4（第 3/3 步「直接说就行」）：示例消息与导览内容合并进同一个连续圆角外框时的留白口径（16–20px 区间） */
export const UNIFIED_GAP = 18
/** 统一外框的内边距（示例消息 / 导览区到外框边框之间） */
export const UNIFIED_PAD = 14
const UNIFIED_BORDER = 2
const UNIFIED_MIN_PAD = 8
const UNIFIED_EDGE = 12
const UNIFIED_MIN_VIEWPORT_EDGE = 8

export type UnifiedLayout = {
  /** 唯一连续圆角外框（视口坐标，含边框）；外层压暗由它的 box-shadow 挖孔完成 */
  frame: Box
  /** 同一外框内的下部分区（导览内容）；不再单独描边 / 投影，作为连续容器的一部分 */
  card: { top: number; left: number; width: number; height: number }
  /** 示例消息与导览区之间的呼吸间距（正常恒为 UNIFIED_GAP） */
  gap: number
  /** below / above = 导览区在示例消息下 / 上；fit = 视口太矮时贴住可用视口的兜底 */
  where: 'below' | 'above' | 'fit'
}

/**
 * 第 3/3 步的统一外框布局（纯函数，单测直接断言）：
 * 旧实现里 `.tour-hole` 只圈住助手示例消息，导览卡是下面另一个独立白框（自己带边框 + 阴影），
 * 两个框零间距压边相贴。这里把外框扩展到「锚点示例消息 + UNIFIED_GAP 留白 + 导览内容区」：
 * - 整个焦点区只有 frame 这一个连续圆角外框；card 是框内下部分区（CSS 去掉第二层边框 / 阴影）；
 * - 导览区与示例消息之间恒留 UNIFIED_GAP（18px）呼吸空间；
 * - 横向自适应内边距并按视口夹紧；纵向优先放下方，下方放不下再放上方，视口太矮时贴底兜底，
 *   保证不横向 / 纵向溢屏、导览区与底部按钮完整可见。
 * 锚点缺失 / 完全在视口外时返回 null，调用方回退到 tourPlacement 的居中落点（与原行为一致）。
 */
export function unifiedLayout(box: Box | null, vw: number, vh: number, cardH = BUBBLE_H, topInset = 0): UnifiedLayout | null {
  if (!box || box.width <= 0 || box.height <= 0 || vw <= 0 || vh <= 0) return null
  if (box.top + box.height < 8 || box.top > vh - 8) return null // 锚点整个在视口外
  const cardHeight = Math.max(80, cardH > 0 ? cardH : BUBBLE_H)
  const edge = vw >= 480 ? UNIFIED_EDGE : UNIFIED_MIN_VIEWPORT_EDGE
  const topFloor = Math.max(edge, Math.round(topInset))
  const bottomCeil = vh - edge

  // 横向：优先 UNIFIED_PAD；窄窗 / 宽锚点按可用宽度收紧内边距，保证外框不横向溢屏
  const maxFrameW = Math.max(0, vw - 2 * edge)
  let pad = UNIFIED_PAD
  const fitPad = Math.floor((maxFrameW - box.width) / 2) - UNIFIED_BORDER
  if (fitPad < pad) pad = Math.max(UNIFIED_MIN_PAD, fitPad)
  const innerAvail = Math.max(0, maxFrameW - 2 * (pad + UNIFIED_BORDER))
  const minCardW = Math.min(bubbleWidth(vw), innerAvail)
  const contentW = Math.max(box.width, minCardW)
  const frameW = Math.round(Math.min(vw, contentW + 2 * (pad + UNIFIED_BORDER)))
  const innerW = Math.max(0, frameW - 2 * (pad + UNIFIED_BORDER))
  const cardW = Math.round(Math.max(0, Math.min(innerW, contentW)))
  const center = box.left + box.width / 2
  // 水平居中 + 视口夹紧：先保证外框完整包住锚点，再尽量留出 edge 边距
  const containLo = Math.max(0, box.left + box.width - frameW)
  const containHi = Math.min(box.left, Math.max(0, vw - frameW))
  const edgeLo = Math.min(edge, containHi)
  const edgeHi = Math.max(containLo, vw - frameW - edge)
  const frameLeft = Math.round(clamp(center - frameW / 2, Math.max(containLo, edgeLo), Math.min(containHi, edgeHi)))
  const cardLeft = Math.round(frameLeft + (frameW - cardW) / 2)

  const build = (side: 'below' | 'above', padNow: number): UnifiedLayout | null => {
    const inset = padNow + UNIFIED_BORDER
    let top: number
    let bottom: number
    let cardTop: number
    if (side === 'below') {
      cardTop = Math.round(box.top + box.height + UNIFIED_GAP)
      top = Math.round(Math.max(topFloor, box.top - inset))
      bottom = Math.round(cardTop + cardHeight + inset)
    } else {
      cardTop = Math.round(box.top - UNIFIED_GAP - cardHeight)
      top = Math.round(cardTop - inset)
      bottom = Math.round(Math.min(bottomCeil, box.top + box.height + inset))
    }
    // 外框必须完整包住锚点 + 整张导览区，且上下都不越界（不钻到顶部条下面、不切掉底部按钮）
    if (top < topFloor || bottom > bottomCeil || top > box.top || bottom < box.top + box.height) return null
    if (cardTop < top + inset || cardTop + cardHeight > bottom - inset) return null
    return {
      where: side,
      gap: UNIFIED_GAP,
      frame: { top, left: frameLeft, width: frameW, height: bottom - top },
      card: { top: cardTop, left: cardLeft, width: cardW, height: cardHeight },
    }
  }

  for (const padNow of [pad, Math.max(6, pad - 6)]) {
    const below = build('below', padNow)
    if (below) return below
    const above = build('above', padNow)
    if (above) return above
  }

  // 兜底：视口太矮、示例消息 + 导览区确实放不下时，外框贴住可用视口，导览区完整贴底
  //（按钮不被切掉、不溢屏；整个焦点区仍只有一个连续外框，只是示例消息与导览区的间距被压到最小）。
  const inset = Math.max(6, UNIFIED_MIN_PAD - 2) + UNIFIED_BORDER
  const frameTop = Math.round(Math.max(topFloor, box.top - inset))
  const frameBottom = Math.round(bottomCeil)
  const cardMaxTop = frameBottom - inset - cardHeight
  if (cardMaxTop < frameTop + inset) return null
  const cardTop = Math.max(frameTop + inset, Math.min(cardMaxTop, Math.round(box.top + box.height + UNIFIED_GAP)))
  return {
    where: 'fit',
    gap: Math.max(0, Math.round(cardTop - (box.top + box.height))),
    frame: { top: frameTop, left: frameLeft, width: frameW, height: frameBottom - frameTop },
    card: { top: cardTop, left: cardLeft, width: cardW, height: cardHeight },
  }
}

/**
 * 顶部条压住的高度（视口坐标里的下沿）：锚点自己和它的祖先里，凡是 `position: sticky|fixed` 且 `top ≤ 8`
 * （= 现在真的贴在视口顶上）的那些元素，取它们下沿的最大值。
 * 为什么不用 `.topbar` 的死值：`.topbar` 是普通流里的 flex item（高度已经算进 rect 了，不能重复扣），
 * 真正会盖住锚点的是页内那些 `top: 0` 的 sticky 页头（`.as-bar` / `.idd-top` / `.ap-top`）。
 * 读不到布局（单测 / SSR / 老 WebView）时返回 0，落点退回改动前的行为。
 */
export function topInsetOf(el: Element | null): number {
  if (!el || typeof getComputedStyle !== 'function') return 0
  let inset = 0
  for (let node: Element | null = el; node; node = node.parentElement) {
    const cs = getComputedStyle(node)
    if (cs.position !== 'sticky' && cs.position !== 'fixed') continue
    if ((parseFloat(cs.top || '0') || 0) > 8) continue // 只有贴住视口顶端的那几条才算
    const r = node.getBoundingClientRect()
    if (r.height <= 0 || r.bottom <= 0) continue
    inset = Math.max(inset, r.bottom)
  }
  return Math.round(inset)
}

/** scrollIntoView 的对齐方式（P3-2）：锚点比视口还高时居中会把顶部切掉（800×600 里 545px 的卡片滚完 top:-16，
 *  「Claude Code 会话」那一行就没了），所以高锚点贴顶（start），矮锚点才居中。返回 null = 不该滚（没有锚点）。 */
export function scrollBlockFor(rect: { height: number } | null, vh: number): ScrollLogicalPosition | null {
  if (!rect || rect.height <= 0 || vh <= 0) return null
  return rect.height > vh - 96 ? 'start' : 'center'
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
 * 气泡本体（纯展示，无 DOM 依赖）：单测直接 renderToStaticMarkup 就能逐字对账三步的进度 / 标题 / 说明 / 要点 / 按钮。
 * 它只读 `TOUR_STEPS`（进度 / 正文 / 按钮列），**一个模型字段都不碰**：所以「还没配模型 / 一个可用项都没有」
 * 时三步照样逐字渲染，不会因为取值落空而抛、也不会空转成一个没有按钮的气泡。
 * 按钮顺序照表格：`上一步｜跳过｜下一步`、`上一步｜跳过｜开始使用`。
 *
 * P13 卡片化（告别大段纯文本）：小图标 + 步数胶囊 + ≤8 字粗体短标题 + 1 句 ≤25 字说明 +
 * 轻量预览块（≤2 条要点）+ 底部操作栏。层级靠 CSS（components/onboarding.css 的 `.tour-card*`）。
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
        <span className="t-caption tour-progress tour-card-pill">{step.progress}</span>
      </div>
      <p className="t-body tour-card-title">{step.title}</p>
      <p className="t-caption tour-card-note">{step.body}</p>
      {step.points.length > 0 && (
        <ul className="tour-card-points">
          {step.points.map((p) => <li key={p}>{p}</li>)}
        </ul>
      )}
      <div className="tour-actions">
        {step.buttons.map((b) => (
          <button key={b} type="button" className={`btn sm${b === 'next' || b === 'start' ? ' primary' : ''}`} onClick={act[b]}>{LABEL[b]}</button>
        ))}
      </div>
    </div>
  )
}

/** 覆盖层入口（main.tsx 挂在主界面之上；在 App 的 CoreCtx.Provider 外面，所以这里自己给上下文） */
export function FirstRunGuide(props: {
  client: CoreClient
  /** 宿主路由分类（lib/onboarding.ts 的 hostRouteOf，main.tsx 按当前路由算好传进来）：guest → 这一层整块不出 */
  hostRoute?: HostRoute
  onClose?: () => void
}) {
  return (
    <CoreCtx.Provider value={props.client}>
      <GuideBody {...props} />
    </CoreCtx.Provider>
  )
}

function GuideBody({ client, hostRoute = 'owner', onClose }: { client: CoreClient; hostRoute?: HostRoute; onClose?: () => void }) {
  const route = useRoute()
  const conn = useConn()
  const up = conn.state === 'connected' || conn.state === 'local'
  // 设置里点了「重新看一遍引导」：这一次忽略 Core 的 completed（其余状态照旧以 Core 为准）
  const replaying = useSyncExternalStore(subscribeGuideReplay, guideReplayPending, guideReplayPending)
  const tour = useTour()
  // 这一层**不读** models.list（也**不读** onboarding.state，直到门禁过了）：模型配没配好不归它管 ——
  // 装完 Agent Computer 一连上就该走这 3 步，配模型是走完落回 #/chat 之后 ModelGate 的事。
  // 以前那次 models.list 只喂给 GateFacts.modelsUsable，而 lib/onboarding 已经不拿它做判定，
  // 于是这条网路请求成了一个没人读的调用（读到的值只影响一个不被看的字段）—— 干脆删掉，
  // 少一条连上就发的请求、少一个 models.updated 就重渲染的订阅。将来要在气泡里展示模型状态，再按展示需要读。
  const [state, setState] = useState<OnboardingState | null>(null)
  const [bad, setBad] = useState(false) // 读状态失败（不是旧 Core）：一行小字，重连后自己再试一次
  const [off, setOff] = useState(false) // 旧 Core 没有 onboarding.* / 版本不认识 v2：整层不出现
  // 上屏稳定窗口（lib/onboarding.ts 的 TOUR_SETTLE_MS）：连上之后再等一窗口才允许起局（模型不在这条链上）
  const [settled, setSettled] = useState(false)
  const [box, setBox] = useState<Box | null>(null)
  // 气泡的实测高度（P3-1）：固定 220 会把「下方其实放得下」的锚点误判成放不下，回退正中就会压住锚点。
  // 量到之前先用 BUBBLE_H 兜底（偏大 = 偏向「正中」，宁可居中也不切掉按钮）。
  const [bubbleH, setBubbleH] = useState(BUBBLE_H)
  const bubbleRef = useRef<HTMLDivElement | null>(null)
  // 气泡还没量到收敛位置的那几帧：先不画（否则会从正中「跳」到锚点旁边，换步连跳 3 次就是这么来的）
  const [ready, setReady] = useState(false)
  // 顶部条压住的高度（P12）：页内 sticky 页头 / 顶部条贴住视口顶部时那一段，落点要往下让
  const [topInset, setTopInset] = useState(0)
  const [layersOpen, setLayersOpen] = useState(() => layerManager.hasOpenLayers()) // 设置里有没有没答的 Dialog
  const finished = useRef(false) // 本端已经收尾：等「重新看一遍」才允许再起局
  const recorded = useRef(new Set<string>()) // 这一轮已经记过 answered 的步
  const jumped = useRef(false) // 首跳用 push，之后翻步用 replace（不让历史越堆越深）

  // ---- ① 门禁（已连上 && 非访客页）过了才读 onboarding.state（不满足就连这一个请求都不发）----
  // 判据里没有模型：`models.list.usable === true` 那道前置锁已经由 lib/onboarding 拆掉，
  // 所以这里也不传 modelsUsable（GateFacts 里它是可选字段）—— 传了反而像是在说「模型会影响判定」。
  const before = gateBeforeState({ connected: up, hostRoute })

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

  useEffect(() => {
    if (!before) return
    const stop = watchGuideState(client, {
      onState: (v) => {
        // Core 还是 v1（回 version:1）时这一端静默不挂：v1 的四屏不能当成 v2 的三步渲染（lead 裁决 §7-3）
        if (!versionOk(v)) { setOff(true); return }
        setBad(false); setState(v)
      },
      onOff: () => setOff(true),
      onFail: (e) => {
        console.warn('[pam] 导览状态没读出来，连上后再试一次：', (e as { code?: string } | null)?.code ?? e)
        setBad(true)
      },
    })
    const offEvent = client.on((m) => {
      if (m.type !== 'event' || m.event !== 'onboarding.updated') return
      const next = (m.payload ?? {}) as OnboardingState
      setState((prev) => ({ ...(prev ?? {}), ...next }))
    })
    return () => { stop(); offEvent() }
  }, [client, before])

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
  const [inst, setInst] = useState<InstallAsk>('clear')
  const tracking = before && !off && completed === false && !isTouring(tour)
  useEffect(() => {
    if (!tracking) { setInst('clear'); return }
    setInst((prev) => (prev === 'busy' ? prev : 'pending'))
    return watchInstall(client, {
      onProgress: (p) => setInst(installInFlight(p) ? 'busy' : 'clear'),
      // 读不到就放行（旧 Core 没有这条 RPC / 非主人连接被拒）：拦着反而让 3 步引导永远起不来
      onFail: () => setInst('clear'),
    })
    // settled 进依赖：上屏窗口一到期就重新问一次。用户可能在窗口里才点的「安装推理引擎」，
    // 秒级轮询那一拍还没到，只有在这里重订才能立刻看见它。
  }, [client, tracking, settled])
  // 两道判据同样不传模型：没配好模型的人这一刻就该看见导览（模型门在 Chat 那边，走完落回 #/chat 才轮到它）
  const open = gateOpen({ connected: up, hostRoute, completed })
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
  const startable = gateStart({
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
    if (!canBeginTour({ open: startable, off, layers: layerManager.hasOpenLayers() })) return
    finished.current = false
    recorded.current.clear()
    jumped.current = false
    beginTour()
  }, [open, startable, off, tour.phase, replaying, layersOpen])

  const step = currentStep(tour)

  // ---- ④ 跳真实路由：首跳 push、翻步 replace；地址已经对上就什么都不做 ----
  const want = step?.q ?? {}
  const qs = route.q.toString()
  useEffect(() => {
    if (off || !step) return
    const same = route.page === step.page && Object.keys(want).every((k) => route.q.get(k) === want[k])
      && [...route.q.keys()].every((k) => k in want)
    if (same) return
    if (jumped.current) replaceRoute(step.page, step.q)
    else { jumped.current = true; go(step.page, step.q) }
    // want 是 step.q 的引用：跟着 step 变（route 变了要重算）
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [off, step?.id, step?.page, qs, route.page])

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

  // ---- ⑤.5 量气泡自己的高度（P3-1：真实高度喂给 tourPlacement，窄窗 / 长文案 / 英文长句都自适应）----
  useEffect(() => {
    const el = bubbleRef.current
    if (!el || typeof el.getBoundingClientRect !== 'function') return
    const take = () => {
      const h = el.getBoundingClientRect().height
      if (h > 0) setBubbleH((prev) => (Math.abs(prev - h) < 1 ? prev : h)) // 差不到 1px 不动，避免无谓重渲染
    }
    take()
    if (typeof ResizeObserver !== 'function') return // 老环境：只量这一次，够用
    const ro = new ResizeObserver(take)
    ro.observe(el)
    return () => ro.disconnect()
  }, [step?.id])

  // ---- ⑥ 量锚点（P12 重构）：ResizeObserver + MutationObserver + rAF 收敛后**一次**渲染 ----
  //
  // 旧实现的病灶：滚动一次量一次、MutationObserver 每来一批 DOM 又量一次、resize / scroll 监听各量一次 ——
  // 每次量到不同中间态就 setBox，于是换 3/3 步时气泡连跳 3 下（用户看到的是「每次都错位后又挪一下」）。
  // 现在只有一个测量管道：任何失效信号（RO / MO / resize / scroll）→ 标脏 → 下一帧起连续量到**两帧同一矩形**才提交；
  // 提交前气泡不显示（.is-measuring），所以用户看到的是「一次到位」，看不到中间态。
  // 顶部条（页内 sticky 页头）高度用 topInsetOf 单独量一份交给 tourPlacement，气泡不钻到页头底下。
  const anchor = step?.anchor
  useEffect(() => {
    setBox(null) // 换步 / 换锚点：旧坐标立刻作废，别让气泡贴在上一步的位置
    setReady(false)
    if (!anchor || typeof document === 'undefined') { setReady(true); return }
    let stopped = false
    let raf = 0
    let timer = 0
    let tries = 0
    let scrolled = false
    let frames = 0
    let prev: Box | null = null
    let resolved = false
    let observed: Element | null = null
    const ro = typeof ResizeObserver === 'function' ? new ResizeObserver(() => schedule()) : null
    /** 落定：只在这里写 box / topInset，并放行渲染（一次在屏，不闪中间态） */
    const resolve = (next: Box | null) => {
      resolved = true
      setBox((old) => (sameBox(old, next) ? old : next))
      setReady(true)
    }
    /** 标脏：清掉上一轮的收敛状态，下一帧重新量（同一帧里来一百条失效信号也只量一轮） */
    function schedule(wait = 0): void {
      if (stopped) return
      prev = null
      frames = 0
      if (wait > 0) {
        window.clearTimeout(timer)
        timer = window.setTimeout(() => { if (!stopped) schedule() }, wait)
        return
      }
      if (raf) return
      raf = window.requestAnimationFrame(tick)
    }
    function tick(): void {
      raf = 0
      if (stopped) return
      const node = document.querySelector(`[data-tour="${anchor}"]`) as HTMLElement | null
      if (!node) {
        // 元素还没出现（懒加载 / 模块被关 / 真实列表把预制行替掉了）：先落正中，随后继续等它出现
        if (!resolved) resolve(null)
        if (tries++ < 80) { window.clearTimeout(timer); timer = window.setTimeout(() => schedule(), 50) }
        return
      }
      if (ro && observed !== node) {
        if (observed) ro.unobserve(observed)
        observed = node
        ro.observe(node) // 锚点自己改尺寸（列表换行 / 字体到位）也要重量
      }
      const vh = window.innerHeight
      const inset = topInsetOf(node)
      const first = node.getBoundingClientRect()
      // 锚点在视口外 / 被顶部条压住：遮罩挡着用户自己滚，这里替它滚过去（高锚点贴顶、矮锚点居中，见 scrollBlockFor）
      const block = scrollBlockFor(first, vh)
      if (!scrolled && block && (first.top < Math.max(8, inset) || first.top + first.height > vh - 8)) {
        scrolled = true
        if (typeof node.scrollIntoView === 'function') node.scrollIntoView({ block })
        window.clearTimeout(timer)
        timer = window.setTimeout(() => schedule(), 60)
        return
      }
      const r = { top: first.top, left: first.left, width: first.width, height: first.height }
      // 收敛：连续两帧量到同一处才提交（列表动画 / 图片回流期间的变化不提交，从根上消灭连跳）
      if (!sameBox(prev, r) && frames++ < MEASURE_MAX_FRAMES) {
        prev = r
        raf = window.requestAnimationFrame(tick)
        return
      }
      setTopInset((old) => (old === inset ? old : inset))
      resolve(r)
    }
    schedule()
    // 兜底：锚点一直不出现（页面根本没这一块）也不能让用户对着空白遮罩 —— 先放正中（与改动前一致）
    timer = window.setTimeout(() => { if (!stopped && !resolved) resolve(null) }, MEASURE_FALLBACK_MS)
    const onView = () => schedule() // 滚动 / 尺寸变了：按新布局重新收敛（同一帧多来几次也只量一轮）
    window.addEventListener('resize', onView)
    window.addEventListener('scroll', onView, true)
    // 页面内容替换（预制行被真实列表替掉 / 列表晚到）：只盯页面容器，覆盖层在 #page 外面，不会被自己的渲染惊动
    const page = document.getElementById('page')
    const mo = page && typeof MutationObserver === 'function' ? new MutationObserver(() => schedule(120)) : null
    mo?.observe(page as Node, { childList: true, subtree: true })
    return () => {
      stopped = true
      if (raf) window.cancelAnimationFrame(raf)
      window.clearTimeout(timer)
      ro?.disconnect()
      mo?.disconnect()
      window.removeEventListener('resize', onView)
      window.removeEventListener('scroll', onView, true)
    }
  }, [anchor])

  const id = useId()
  const z = useLayer(!!step, { id, kind: 'dialog', routePolicy: 'persist', onClose: () => finish('skipped') })

  // macOS 默认的 Tab 导航会跳过按钮。底页 inert 后焦点可能一直留在 body，
  // 所以每步先聚焦主操作，Tab 在本步按钮间循环。Esc 仍由 LayerManager 统一分发。
  useEffect(() => {
    const el = bubbleRef.current
    if (!ready || !step || !el) return
    const top = () => layerManager.getStackSnapshot().at(-1)?.id === id
    const buttons = [...el.querySelectorAll<HTMLButtonElement>('.tour-actions button')]
    if (top()) el.querySelector<HTMLButtonElement>('.tour-actions .primary')?.focus({ preventScroll: true })
    const key = (e: KeyboardEvent) => {
      if (e.key !== 'Tab' || e.altKey || e.ctrlKey || e.metaKey || !top() || !buttons.length) return
      e.preventDefault()
      const i = buttons.findIndex(button => button === document.activeElement)
      const next = i < 0 ? (e.shiftKey ? buttons.length - 1 : 0) : (i + (e.shiftKey ? -1 : 1) + buttons.length) % buttons.length
      buttons[next].focus({ preventScroll: true })
    }
    window.addEventListener('keydown', key, true)
    return () => window.removeEventListener('keydown', key, true)
  }, [id, ready, step])

  if (hostRoute === 'guest') return null // 访客 / 分享 / 只读页：这一层连读都不读，DOM 里也不该有
  if (off) return null
  if (!step) return bad ? <p className="frg-retry" role="status">{t('引导没读出来，连上后再试一次')}</p> : null

  const vw = typeof window === 'undefined' ? 0 : window.innerWidth
  const vh = typeof window === 'undefined' ? 0 : window.innerHeight
  // 落点：实测气泡高度 + 顶部条压住的高度，水平按锚点中心居中并夹紧（P12 的 102px 就在这一行里根治）
  const place = tourPlacement(box, vw, vh, bubbleH, topInset)
  // W4：第 3/3 步「直接说就行」把示例消息 + 留白 + 导览内容收进同一个连续圆角外框；
  // 不再出现「上方橙色高亮框 + 下方独立白色导览卡」两个框紧贴。其余步骤 / 锚点缺失时保持原落点。
  const unified = step.id === 'chat' && box ? unifiedLayout(box, vw, vh, bubbleH, topInset) : null
  const hole = unified?.frame ?? (box ? { top: box.top - 6, left: box.left - 6, width: box.width + 12, height: box.height + 12 } : null)
  const anchorClass = unified ? 'unified' : place.where
  const anchorStyle = unified
    ? { top: unified.card.top, left: unified.card.left, width: unified.card.width }
    : place.style
  return (
    // inert 由 main.tsx 给底层根节点加（tourBlocksUnderlying）：这里只保证覆盖层自己可点、底层不可点不可聚焦
    <div
      className={'tour-root ' + (box ? 'has-hole' : 'no-hole') + (unified ? ' is-unified' : '') + (ready ? '' : ' is-measuring')}
      style={{ zIndex: z }}
      data-blocking={tourBlocksUnderlying(tour) ? '1' : undefined}
    >
      {/* 遮罩吃点击：演示态下页面里的开关 / 按钮一律点不动（除了导览按钮），也绝不往 Core 写演示记录 */}
      <div className="tour-scrim" aria-hidden="true" />
      {hole && <div className="tour-hole" aria-hidden="true" style={{ top: hole.top, left: hole.left, width: hole.width, height: hole.height }} />}
      <div ref={bubbleRef} className={'tour-anchor ' + anchorClass} style={anchorStyle}>
        <GuideBubble step={step} onBack={backTour} onSkip={() => finish('skipped')} onNext={nextTour} onStart={() => finish('used')} />
      </div>
    </div>
  )
}

/** 第 3 步气泡里那 5 段文案的进度记号（给单测用：3 步的 no/total 与表格逐字） */
export const tourProgress = (no: number): string => tourStepNo(no)?.progress ?? ''
