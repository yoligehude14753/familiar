// 干什么：3 步 Spotlight 导览的覆盖层（src/components/FirstRunGuide.tsx；计划 §三 WP-3、CONTRACT §3.3）：
//   ① 门禁三条件的矩阵：只有「连上 && 非访客页 && completed === false」才挂；
//      **models.list.usable 不再是门**（装完 Agent Computer 连上是没有可用模型的，旧判据把 3 步引导挡到了 ModelGate 后面）；
//      组件连 models.list 都不再请求（读到的值只喂一个已不被判定的字段 → 没人读的网路调用），读状态也只在门禁过了才发生；
//      guest 先于覆盖层返回；
//   ② 三步气泡：进度 / 正文 / 按钮逐字照 §3.3（服务端渲染，逐条对账）；
//   ③ 三步的真实路由与页内锚点：data-tour 与 TOUR_STEPS 的 anchor 一一对得上（页面源码里真的挂着）；
//   ④ 收尾：finishTour 先撤预制态 → 再写 onboarding.complete → 停在 #/chat；扫码卡只有「开始使用」这一路才要；
//   ⑤ 旧的 5 屏配置弹窗（naming / connect / model / permissions / try）一个都不剩（D4：不再盖死 ModelGate、不再二次确认）；
//   ⑥ 没有可用模型这条路：三步照样渲染 / 推进 / 走完，收尾后 completed 落定、落点恒为 #/chat、覆盖层不再显示。
// 怎么跑（web 下）：bash test/run_all.sh firstRunGuide
// 需要：web/node_modules；服务端渲染，不连 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import {
  GUIDE_STEPS, TOUR_STEPS, answerStep, backTour, beginTour, canBeginTour, completeOnboarding, currentStep, demoAt, finishTour, gateBeforeState, gateOpen, gateStart,
  nextTour, phoneCardWanted, recordStep, resetAnswerWarned, resetForeground, resetTour, TOUR_BODY_MAX, TOUR_TITLE_MAX, tourAbort, tourBack, tourBegin,
  tourBlocksUnderlying, tourFinish, tourNext,
  tourOwnsPhoneCard, tourState,
} from '../src/lib/onboarding'
import { FirstRunGuide, GuideBubble, landingMode, markedDone, tourPadding, tourPlacement } from '../src/components/FirstRunGuide'
import { DataSources } from '../src/pages/DataSources'
import { CoreCtx } from '../src/lib/core'
import { cacheKey, queryCache } from '../src/lib/jobs'
import { LIST_PARAMS } from '../src/lib/sources'
import type { HostRoute } from '../src/lib/onboarding'

const noop = () => {}
const text = (html: string) => html.replace(/<[^>]*>/g, '')
/** 剥掉注释后的源码：审计指出「同行注释也能满足 includes」，所以源码断言一律先剥注释再判 */
const strip = (src: string) => src.replace(/\/\*[\s\S]*?\*\//g, '').split('\n').map((l) => l.replace(/(^|\s)\/\/.*$/, '')).join('\n')
const codeOf = (p: string) => strip(readFileSync(p, 'utf8'))
/** 从源码里抠出某个顶层函数的体（到下一个顶层 `function ` 或文件尾） */
const bodyOf = (src: string, decl: string) => {
  const at = src.indexOf(decl)
  if (at < 0) return ''
  const rest = src.slice(at + decl.length)
  const end = rest.search(/\nfunction |\n\/\/ ----------/)
  return end < 0 ? rest : rest.slice(0, end)
}
/** 抠出源码里所有 `<Name ...>` 标签（跨行也认；遇到 `/>` 或闭合标签就收） */
const jsxTags = (src: string, name: string) => {
  const out: string[] = []
  const lines = src.split('\n')
  const open = new RegExp(`<${name}\\b`)
  for (let i = 0; i < lines.length; i++) {
    if (!open.test(lines[i])) continue
    let buf = ''
    for (let j = i; j < lines.length; j++) {
      buf += lines[j] + '\n'
      if (/\/>|<\/\w+>/.test(lines[j])) break
    }
    out.push(buf)
  }
  return out
}
const bubble = (i: number) => text(renderToStaticMarkup(h(GuideBubble, { step: TOUR_STEPS[i], onBack: noop, onSkip: noop, onNext: noop, onStart: noop })))

// ---------- ① 门禁 ----------

// 判定表变了：models.list.usable 退出了门禁（见 lib/onboarding.ts 的 GateFacts.modelsUsable）。
// 旧表要求「必须配好模型才挂」，结果新装完 Agent Computer 的用户永远等不到这 3 步引导。
test('门禁矩阵：三项缺一不可（连上 / 非访客 / 未完成），modelsUsable 不再参与', () => {
  const ok = { connected: true, modelsUsable: true, hostRoute: 'owner' as HostRoute, completed: false }
  assert.equal(gateOpen(ok), true, '三项全满足才挂')
  assert.equal(gateOpen({ ...ok, connected: false }), false, '没连上 Core 不挂')
  assert.equal(gateOpen({ ...ok, modelsUsable: false }), true, '没配好模型也要挂：3 步引导要能在 ModelGate 之前出现')
  assert.equal(gateOpen({ ...ok, modelsUsable: null }), true, '还没读到 models.list 不影响挂载')
  assert.equal(gateOpen({ ...ok, hostRoute: 'guest' }), false, '访客页不挂')
  assert.equal(gateOpen({ ...ok, hostRoute: 'unknown' }), true, '首帧 unknown 照旧挂')
  assert.equal(gateOpen({ ...ok, completed: true }), false, '已完成不再挂')
  assert.equal(gateOpen({ ...ok, completed: null }), false, '还没读到状态也不挂')
  // 前两门决定「能不能读 onboarding.state」
  assert.equal(gateBeforeState({ ...ok, completed: undefined }), true, 'completed 未知不影响「可以读」')
  assert.equal(gateBeforeState({ ...ok, hostRoute: 'guest' }), false)
  assert.equal(gateBeforeState({ ...ok, modelsUsable: false }), true, '没配模型也必须允许读 onboarding.state')
})

test('接线：这一层不读模型、不过门就不读状态，guest 早返回，门禁与收尾走 lib/onboarding 的同一套', () => {
  const guide = readFileSync('src/components/FirstRunGuide.tsx', 'utf8')
  const code = codeOf('src/components/FirstRunGuide.tsx')
  assert.ok(guide.includes('watchGuideState('), '状态还读')
  // models.list 那次请求原来只喂给 GateFacts.modelsUsable，而判定已经不看它 → 没人读的网路调用，删掉了。
  // 用剥注释后的源码判：注释里解释「为什么不再读 models.list」不算读。
  assert.ok(!code.includes('models'), '这一层不读模型：不给 models.list 发一条没人判定的请求，也不留模型相关的取值')
  assert.ok(!code.includes('ModelsView'), 'modelSetup 的类型也不再引入（没有要看的读数）')
  assert.ok(guide.includes('gateBeforeState(') && guide.includes('gateOpen('), '门禁走 lib/onboarding 的纯函数，不在组件里另写一套判据')
  const guard = guide.indexOf("if (hostRoute === 'guest') return null")
  assert.ok(guard > 0, 'guest 早返回')
  assert.ok(guard < guide.indexOf('className="tour-scrim"'), 'guest 早返回必须在渲染遮罩之前（DOM 里连 scrim 都不该有）')
  assert.ok(guide.includes('[client, before]'), '读状态的 effect 依赖 gateBeforeState 的结果：门禁变了会重新判定')
  assert.ok(guide.includes('versionOk('), 'Core 还是 v1（version:1 / bad_request）时静默不挂（lead 裁决 §7-3）')
  // 起局前的顺序（用户实机反馈「应该是先加入电脑，后面几步出现这个 spotlight」）：起局用 gateStart（三道门 + 上屏稳定），
  // 不再拿 gateOpen 单飞；稳定窗口用 lib/onboarding 的常量，窗口到了能重新判定。
  assert.ok(guide.includes('gateStart('), '起局走 gateStart：三道门之外再要「主界面稳定上屏」')
  assert.ok(guide.includes('TOUR_SETTLE_MS') && guide.includes('settledEnough('), '稳定窗口用 lib/onboarding 的常量与纯函数，不在组件里另写一套')
  assert.ok(/\[open, eligible, off, tour\.phase, replaying, layersOpen\]/.test(guide), '窗口到期或前台空闲时重新判定能否开始')
  assert.ok(guide.includes('completeOnboarding(') && guide.includes("go('chat')"), '收尾写 onboarding.complete 并回主聊天')
  assert.ok(guide.indexOf('finishTour(') < guide.indexOf('completeOnboarding('), '先撤预制态，再写 Core（D4 的「立刻卸载」）')
  assert.ok(guide.includes("kind: 'dialog'") && guide.includes("routePolicy: 'persist'"), 'Esc 走统一的浮层栈（交给 LayerManager）')
})

// V5 实机回归：刚连上、还没配模型的人在 #/chat 上点「安装推理引擎」，进度卡 252ms 就出现，
// 5 秒后 3 步引导起局把路由推到 #/settings?p=data-sources —— 安装还在跑，进度卡被导航带出视野。
// 判据只能落在起局那一层（仲裁器的 engine_install）：抢视图的是起局之后那次真实导航，渲染层藏卡没用。
// 这一节钉的是**接线**（判定本身在 web/test/onboarding.test.ts 的 ②c 逐格测过）。
test('接线：安装 / 弹窗 / 搬家 / 首屏任一在跑先不起局（判定在 lib/onboarding，起局把 foreground 交给 gateStart）', () => {
  const code = codeOf('src/components/FirstRunGuide.tsx')
  assert.ok(code.includes('watchInstall('), '安装进度的订阅走 lib/onboarding 的 watchInstall（内部就是进度卡读的那条 engine_progress）')
  assert.ok(code.includes('installInFlight('), '「在不在装」的判定走 lib/onboarding 的纯函数，不在组件里另写一套 state / stage 判据')
  assert.ok(/const tracking = before && !off && completed === false && !isTouring\(tour\)/.test(code),
    '只在「真的可能起局」时问安装进度：连上 + 非访客 + 没走完 + 导览没在跑，其余时候一个请求都不发')
  assert.ok(/\[client, tracking, settled\]/.test(code),
    '订阅依赖 tracking + settled：换 Core / 门禁变了会重订，上屏窗口一到期也重订（用户可能正好在窗口里点的安装）')
  assert.ok(/setInst\(\(prev\) => \(prev === 'busy' \? prev : 'pending'\)\)/.test(code),
    '每次重订先回到 pending：第一拍没回来之前不许拿旧结论起局（否则窗口到期那一帧照样把进度卡抢走）')
  assert.ok(/onFail: \(\) => setInst\('clear'\)/.test(code), '读不到就放行：老 Core 没有这条 RPC 时行为与改动前一致')
  assert.ok(/engine_install: inst === 'busy'/.test(code), '起局把「在装」折成仲裁器的 engine_install 一条腿：挡在起局这一层，不在渲染层藏进度卡')
  assert.ok(code.includes('foreground,'), '起局把整份前台事实交给 gateStart（唯一仲裁口，不再一条条 if）')
  assert.ok(/settled: settled && inst !== 'pending'/.test(code), 'pending 那几帧不算「准备好起局」')
  assert.ok(code.includes('gateStart('), '起局仍走 lib/onboarding 的 gateStart')
  assert.equal((code.match(/beginTour\(/g) ?? []).length, 1, '起局只有一个入口，没有旁路能绕过仲裁器')
  // 安装结束后 foreground 改变，必须按 gateStart 的新结果重新判定。
  assert.ok(/\[open, eligible, off, tour\.phase, replaying, layersOpen\]/.test(code), 'eligible 变了要重新求值（被挡过一次不会再也不起）')
  assert.ok(code.indexOf('watchInstall(') < code.indexOf('beginTour()'), '先订上安装进度，再谈起局')
})

test('组件级：guest 时服务端渲染输出空串（连那行「没读出来」都没有）', () => {
  const core = { info: { state: 'connected' }, start: noop, stop: noop, on: () => () => {}, onState: () => () => {}, request: async () => ({}) }
  const out = renderToStaticMarkup(h(FirstRunGuide, { client: core as never, hostRoute: 'guest' as HostRoute }))
  assert.equal(out, '', '访客路由上这一层不该出现在任何 DOM 里')
})

// ---------- ② 三步卡片逐字（P13：图标 + 步数胶囊 + ≤8 字粗体标题 + ≤25 字一句说明 + 底部操作栏）----------

test('第 1/3 步：1/3 +「AI 工具会话」+ 一句说明 + 跳过｜下一步（没有上一步）', () => {
  const t = bubble(0)
  assert.ok(t.includes('1/3'), '步数胶囊里是 1/3')
  assert.ok(t.includes('AI 工具会话'), '粗体短标题')
  assert.ok(t.includes('常用 AI 工具的对话自动汇总'), '一句说明（≤25 字）')
  assert.ok(t.includes('跳过') && t.includes('下一步'))
  assert.ok(!t.includes('上一步'), '第 1 步没有上一步')
  assert.ok(!t.includes('开始使用'), '「开始使用」只在第 3 步')
})

test('第 2/3 步：2/3 +「没做完接着做」+ 一句说明 + 上一步｜跳过｜下一步', () => {
  const t = bubble(1)
  assert.ok(t.includes('2/3'))
  assert.ok(t.includes('没做完接着做'))
  assert.ok(t.includes('上次停下的事会自动继续，需要确认时标「等你定」'))
  assert.ok(t.includes('上一步') && t.includes('跳过') && t.includes('下一步'))
  assert.ok(!t.includes('开始使用'))
})

test('第 3/3 步：3/3 +「直接说就行」+ 一句说明 + 上一步｜跳过｜开始使用', () => {
  const t = bubble(2)
  assert.ok(t.includes('3/3'))
  assert.ok(t.includes('直接说就行'))
  assert.ok(t.includes('想查进度、改方向或派新任务，直接发消息'))
  assert.ok(t.includes('上一步') && t.includes('跳过') && t.includes('开始使用'))
  assert.ok(!t.includes('下一步'), '最后一步不再有下一步')
})

// 卡片化（P13）不是「换了个 class 名」：结构每一块都得真的在，而且标题必须粗体、说明必须短。
test('卡片化结构：图标 / 步数胶囊 / 粗体短标题 / 一句说明 / 底部操作栏，一个都不少', () => {
  for (let i = 0; i < TOUR_STEPS.length; i++) {
    const step = TOUR_STEPS[i]
    const html = renderToStaticMarkup(h(GuideBubble, { step, onBack: noop, onSkip: noop, onNext: noop, onStart: noop }))
    assert.ok(html.includes('tour-bubble tour-card'), `第 ${i + 1} 步没有卡片根类名`)
    assert.ok(html.includes('tour-card-ico') && html.includes('<svg'), `第 ${i + 1} 步没有顶部小图标`)
    assert.ok(html.includes('tour-card-pill') && html.includes(`>${step.progress}<`), `第 ${i + 1} 步的步数胶囊不对`)
    assert.ok(html.includes('tour-card-title') && html.includes(step.title), `第 ${i + 1} 步没有短标题`)
    assert.ok(html.includes('tour-card-note') && html.includes(step.body), `第 ${i + 1} 步没有一句说明`)
    assert.doesNotMatch(html, /tour-card-points|<li>|示例|演示|仅用于展示|Sample|preview/i)
    assert.equal(html.split('tour-card-note').length - 1, 1)
    assert.ok(html.includes('tour-actions'), `第 ${i + 1} 步没有底部操作栏`)
    // 字数上限由 lib/onboarding 的常量给出（另一份逐字对账在 test/onboarding.test.ts）
    assert.ok(step.title.length <= TOUR_TITLE_MAX, `第 ${i + 1} 步标题超 ${TOUR_TITLE_MAX} 字`)
    assert.ok(step.body.length <= TOUR_BODY_MAX, `第 ${i + 1} 步说明超 ${TOUR_BODY_MAX} 字`)
  }
  const css = readFileSync('src/components/onboarding.css', 'utf8')
  assert.ok(/\.tour-root \.tour-card-title\s*\{[^}]*font-weight:\s*600/.test(css), '标题是粗体（卡片化要有一眼可见的主次）')
  assert.ok(css.includes('.tour-card-pill') && !css.includes('.tour-card-points'))
})

// 用户实机反馈：「有一个什么『还有 familiar 主机』，这种绝对不应该出现的文本也是无法接受的」。
// 三步卡片是用户第一次读到 Familiar 的地方：标题、说明、气泡 aria 里一个内部词都不许有（docs/design/glossary.md 的「禁用」栏）。
test('三步卡片（标题 + 说明 + aria）只讲功能，无内部词或演示说明', () => {
  const BANNED = ['主机', 'Core', 'core', '中继', '配对码', '接入码', '本机核', '数据空间', 'token', 'Token']
  for (let i = 0; i < TOUR_STEPS.length; i++) {
    const shown = text(renderToStaticMarkup(h(GuideBubble, { step: TOUR_STEPS[i], onBack: noop, onSkip: noop, onNext: noop, onStart: noop })))
    for (const bad of BANNED) assert.ok(!shown.includes(bad), `第 ${i + 1} 步卡片里出现了内部词「${bad}」：${shown}`)
    for (const bad of BANNED) {
      assert.ok(!TOUR_STEPS[i].body.includes(bad), `第 ${i + 1} 步说明里出现了内部词「${bad}」`)
      assert.ok(!TOUR_STEPS[i].title.includes(bad), `第 ${i + 1} 步标题里出现了内部词「${bad}」`)
    }
  }
  const first = renderToStaticMarkup(h(GuideBubble, { step: TOUR_STEPS[0], onBack: noop, onSkip: noop, onNext: noop, onStart: noop }))
  assert.ok(first.includes('aria-label="上手引导"'), '气泡的 aria 叫「上手引导」，与设置里「重新看一遍引导」同一个词')
  assert.ok(!first.includes('aria-label="功能导览"'), '旧的「功能导览」不再出现')
})

// ---------- ③ 三步的真实路由与页内锚点 ----------

test('三步的锚点真的挂在对应页面上（data-tour 与 TOUR_STEPS 一一对得上）', () => {
  const pageOf: Record<string, string> = { 'ds-agents': 'src/pages/DataSources.tsx', 'goals-handoff': 'src/pages/Goals.tsx', 'chat-aha': 'src/pages/Chat.tsx' }
  for (const step of TOUR_STEPS) {
    const file = pageOf[step.anchor]
    assert.ok(file, `没登记 ${step.anchor} 属于哪一页`)
    const src = readFileSync(file, 'utf8')
    assert.ok(src.includes(`data-tour="${step.anchor}"`), `${file} 里缺锚点 data-tour="${step.anchor}"`)
    assert.doesNotMatch(src, /TOUR_SAMPLE|tour-chip/)
    assert.ok(src.includes('demoAt('), `${file} 按 demoAt 决定是否渲染预制态`)
    assert.ok(src.includes("from '../lib/tourPreview'"), `${file} 的预制数据来自 lib/tourPreview.ts（纯只读）`)
  }
})

test('三步路由就是真实路由：settings?p=data-sources / goals?v=handoff / chat', () => {
  const guide = readFileSync('src/components/FirstRunGuide.tsx', 'utf8')
  assert.ok(guide.includes('go(step.page, step.q)'), '据 TOUR_STEPS 跳真实路由（不是新开一页假页面）')
  assert.ok(!/from '\.\.\/lib\/router'/.test(guide), '导览不是路由：不直接碰 router')
  assert.deepEqual(TOUR_STEPS.map((s) => s.route), ['#/settings?p=data-sources', '#/goals?v=handoff', '#/chat'])
})

test('数据源页：每类开关都支持禁用，演示行锁定且不接入任何写操作', () => {
  const ds = codeOf('src/pages/DataSources.tsx')
  const switches = jsxTags(ds, 'Switch')
  assert.ok(switches.length >= 4, `至少 4 个开关（来源行 / 设备行 / 读图 / 录音转文字），实际 ${switches.length}`)
  for (const tag of switches) {
    assert.ok(/\bdisabled=/.test(tag), `这个 Switch 在演示态还点得动（Tab + Space 就能改 Core）：${tag.replace(/\s+/g, ' ').trim()}`)
  }
  const device = switches.find((x) => x.includes('onDeviceRead'))
  assert.ok(device, '设备行开关还在')
  assert.ok(device!.includes('disabled={locked}'), '设备行开关必须吃演示态锁（遮罩只吃鼠标，挡不住键盘）')
  const row = switches.find((x) => x.includes('onRead('))
  assert.ok(row!.includes('disabled={locked ||'), '来源行开关同样吃锁')
  const forget = jsxTags(ds, 'button').find((x) => x.includes('onForget'))
  assert.ok(forget && forget.includes('locked'), '「删除读到的内容」在演示态也禁用（它的 onClick 会发 sources.forget）')
  assert.match(ds, /!locked && \(hasRead\(s\) \|\| !!s\.items_count\)/, '锁定时不显示删除按钮')
  assert.ok(ds.includes('locked onRead={() => {}} onDeviceRead={() => {}} onForget={() => {}}'), '演示行的所有写操作都是空函数')
})

test('目标页 / 聊天页的演示态按钮与输入框全部禁用（不靠遮罩，键盘也走不动）', () => {
  const goals = bodyOf(codeOf('src/pages/Goals.tsx'), 'function TourGoals()')
  assert.ok(goals.length > 0, 'TourGoals 还在')
  for (const tag of jsxTags(goals, 'button')) assert.ok(/\bdisabled\b/.test(tag), `演示态按钮没禁用：${tag.replace(/\s+/g, ' ').trim()}`)
  const chat = bodyOf(codeOf('src/pages/Chat.tsx'), 'function TourChat()')
  assert.ok(chat.length > 0, 'TourChat 还在')
  for (const tag of jsxTags(chat, 'button')) assert.ok(/\bdisabled\b/.test(tag), `演示态按钮没禁用：${tag.replace(/\s+/g, ' ').trim()}`)
  const area = jsxTags(chat, 'textarea')[0]
  assert.ok(area && /\breadOnly\b/.test(area) && /\bdisabled\b/.test(area), '演示态输入框只占位、不接收输入')
})

// 高光、正文、说明卡在同一视口内。坐标按 CSS 像素保留小数，避免半像素边缘漂移。
for (const [vw, vh, pageTop, pageBottom, x, y, width, heights, cards] of [
  [1440, 900, 45, 888, 460, 153, 760, [299, 223.5, 339], [94, 94, 94]],
  [1280, 800, 45, 788, 380, 153, 760, [299, 223.5, 339], [94, 94, 94]],
  [1280, 760, 45, 748, 380, 153, 760, [299, 223.5, 339], [94, 94, 94]],
  [1024, 700, 45, 688, 284, 153, 696, [239, 223.5, 321], [94, 94, 94]],
  [393, 851, 33, 795, 20, 125, 353, [299, 250.5, 339], [140, 140, 140]],
  [320, 568, 33, 512, 20, 125, 280, [400, 282, 363], [180, 180, 160]],
] as const) {
  test(`Spotlight ${vw}×${vh}：三步不压住正文、不越过顶栏或底部导航，左右边缘精确对齐`, () => {
    for (const i of [0, 1, 2]) {
      const chat = i === 2
      const w = chat ? Math.min(680, width) : width
      const box = { left: x + (width - w) / 2, top: chat ? (vw > 760 ? 125 : 153) : y, width: w, height: heights[i] }
      const { hole, card, limit } = tourPlacement(box, pageTop + (chat ? 92 : 44), pageBottom - 8, cards[i], 0, tourPadding(box, vw))
      const [px, py] = vw > 760 ? [24, 20] : [12, 12]
      assert.equal(hole.top, box.top - py)
      assert.equal(hole.left, box.left - px)
      assert.equal(hole.width, w + 2 * px)
      assert.equal(hole.height, Math.min(heights[i], limit) + 2 * py)
      if (vw >= 393) assert.ok(limit >= heights[i], '三步原文应能完整展示')
      assert.ok(hole.left >= 8 && hole.left + hole.width <= vw - 8)
      assert.ok(hole.top >= pageTop && hole.height > 2 * py)
      assert.equal(card.top - (hole.top + hole.height), 16)
      assert.equal(card.left, hole.left)
      assert.equal(card.width, hole.width)
      assert.ok(card.top + cards[i] <= pageBottom - 8)
    }
  })
}

test('左右空间不等时按较窄的一边收敛，仍与说明卡齐边，保留 8px 屏幕边距', () => {
  for (const [left, width, padX] of [[20, 700, 12], [46, 700, 14], [21.5, 700, 13.5]]) {
    const box = { top: 153, left, width, height: 216 }
    const { hole, card } = tourPlacement(box, 129, 680, 117, 0, tourPadding(box, 768))
    assert.equal(hole.left, left - padX)
    assert.equal(hole.width, width + 2 * padX)
    assert.ok(hole.left >= 8 && hole.left + hole.width <= 760)
    assert.equal(card.left, hole.left)
    assert.equal(card.width, hole.width)
  }
})

test('低磁盘条消失时正文与高光同时上移 33px，顶栏高度只计一次', () => {
  const at = (dy: number) => {
    const box = { top: 125 + dy, left: 420, width: 680, height: 339 }
    return tourPlacement(box, 97 + dy, 740, 94, 0, tourPadding(box, 1280))
  }
  for (const dy of [-33, 32, 0]) {
    assert.equal(at(dy).hole.top, 105 + dy)
    assert.equal(at(dy).card.top, 500 + dy)
  }
})

test('下方不够时可放在上方，与高光仍隔 16px，不挤进 sticky 页头', () => {
  const box = { top: 285, left: 20, width: 353, height: 238 }
  const above = tourPlacement(box, 84, 560, 160)
  assert.equal(above.card.top + 160 + 16, above.hole.top)
  assert.equal(above.hole.height, 262)
  const tight = tourPlacement(box, 130, 560, 160)
  assert.equal(tight.card.top, tight.hole.top + tight.hole.height + 16)
  assert.equal(tight.card.top + 160, 560)
})

test('实测高度变化只影响可展示高度，卡片永远在高光之外', () => {
  const box = { top: 122.25, left: 41.5, width: 610.75, height: 332.5 }
  for (const h of [80, 120.5, 205, 260]) {
    const { hole, card } = tourPlacement(box, 80, 692, h, 0, tourPadding(box, 1024))
    assert.equal(hole.top, 102.25)
    assert.equal(card.top, Math.min(490.75, 692 - h))
    assert.equal(card.left, 17.5)
    assert.equal(card.width, 658.75)
  }
})

test('首帧未测量时隐藏按钮，气泡和高光都没有坐标过渡', () => {
  beginTour()
  try {
    const { core } = noModelCore()
    const html = renderToStaticMarkup(h(FirstRunGuide, { client: core as never }))
    assert.match(html, /class="tour-root no-hole is-measuring"/)
    assert.ok(text(html).includes('1/3') && text(html).includes('下一步'))
    const css = codeOf('src/styles.css')
    assert.match(css, /\.tour-root\.is-measuring [^{]*\{ visibility: hidden;/)
    assert.match(css, /\.tour-hole \{[^}]*box-shadow: 0 0 0 200vmax[^}]*border: 2px solid var\(--accent\)/)
    assert.doesNotMatch(css, /\.tour-(?:hole|anchor)\s*\{[^}]*transition:/)
  } finally { resetTour() }
})

test('矮窗右侧停靠，卡片和长列表之间保留 16px', () => {
  const box = { left: 20, top: 109, width: 252, height: 400 }
  const { hole, card, limit } = tourPlacement(box, 85, 256, 143, 260, tourPadding(box, 568, 260))
  assert.equal(card.left, hole.left + hole.width + 16)
  assert.equal(card.left + card.width, 560)
  assert.equal(hole.top + hole.height, 256)
  assert.ok(limit > 100)
  assert.ok(card.top >= 85 && card.top + 143 <= 256)
})

// ---------- ④ 收尾与扫码卡 ----------

test('收尾：tourFinish 立刻卸载全部预制态（三步的 demoAt 全 false）', () => {
  const running = tourNext(tourNext(tourBegin()))
  assert.deepEqual(GUIDE_STEPS.map((id) => (running.phase === 'running' && running.at === 2 && id === 'chat')), [false, false, true])
  const done = tourFinish(running, 'used')
  assert.equal(done.phase, 'done')
  assert.equal(done.outcome, 'used')
})

test('扫码卡只在「开始使用」出现：跳过 / Esc 一律不弹', () => {
  const used = tourFinish(tourNext(tourNext(tourBegin())), 'used')
  const skipped = tourFinish(tourNext(tourNext(tourBegin())), 'skipped')
  assert.equal(phoneCardWanted(used, { desktop: true, hasPhone: false }), true)
  assert.equal(phoneCardWanted(skipped, { desktop: true, hasPhone: false }), false)
  const chat = readFileSync('src/pages/Chat.tsx', 'utf8')
  assert.ok(chat.includes("tour.outcome === 'used'"), 'Chat 只认 used 这一路')
  assert.ok(chat.includes('phoneCardWanted('), '判据走 lib/onboarding（桌面端 / 没绑手机 / 没点掉过）')
  assert.ok(chat.includes('fs-doing fs-hint'), '轻卡复用 InstallPhoneHint 的样式')
  assert.ok(chat.includes('hidePhoneCard'), '「不用了」只记本机，不写 Core')
  assert.ok(!/deviceFamily\(\) === 'phone' && phoneCardWanted/.test(chat))
})

test('扫码卡不借 InstallPhoneHint 的门禁（lead 裁决 §7-1）：自己按本地状态触发，不读 home.install_hint', () => {
  const chat = readFileSync('src/pages/Chat.tsx', 'utf8')
  const start = chat.indexOf('function TourPhoneCard')
  assert.ok(start > 0, 'TourPhoneCard 在 Chat.tsx 里')
  const body = chat.slice(start, chat.indexOf('function VisionTip'))
  for (const borrowed of ['install_hint', 'InstallPhoneHint', 'home.install_hint.show', 'hintWant(']) {
    assert.ok(!body.includes(borrowed), `TourPhoneCard 不该借 ${borrowed}（它的三重门禁在干净空聊天里天然不满足）`)
  }
  assert.ok(body.includes('hidePhoneCard()'), '「不用了」只动本地状态')
})

test('Esc / 跳过 / 开始使用走同一条收尾（都是 finish + onboarding.complete）', () => {
  const guide = readFileSync('src/components/FirstRunGuide.tsx', 'utf8')
  assert.equal((guide.match(/finish\('skipped'\)/g) ?? []).length >= 2, true, '跳过与 Esc 都走 skipped')
  assert.ok(guide.includes("finish('used')"), '开始使用走 used')
  assert.ok(guide.includes('onClose: () => finish('), 'Esc 由 layerManager 的 onClose 收尾')
})

// ---------- ④.5 复审 6 条 + P1 五条（codex 逐行看合并 diff）----------

/** 抓 console.warn：返回收集数组 + 还原函数 */
function captureWarn(): { lines: string[]; restore: () => void } {
  const lines: string[] = []
  const old = console.warn
  console.warn = (...a: unknown[]) => { lines.push(a.map((x) => String(x)).join(' ')) }
  return { lines, restore: () => { console.warn = old } }
}

test('复审 1：进第 1、2 步各写一次 answered，第 3 步不写；写失败只 warn 一次、不阻塞', async () => {
  assert.equal(answerStep('data_sources'), 'data_sources')
  assert.equal(answerStep('goals'), 'goals')
  assert.equal(answerStep('chat'), null, 'chat 不写 answered（「说一句话」不是配置项）')
  resetAnswerWarned()
  const calls: { method: string; params: unknown }[] = []
  const client = { request: async <T,>(method: string, params?: unknown): Promise<T> => { calls.push({ method, params }); return {} as T } }
  assert.equal(await recordStep(client, 'data_sources'), true)
  assert.deepEqual(calls[0], { method: 'onboarding.state', params: { version: 2, answer: 'data_sources' } }, '幂等写：走 onboarding.state 的 answer')
  assert.equal(await recordStep(client, 'chat'), false)
  assert.equal(calls.length, 1, '第 3 步一个请求都不发')

  const w = captureWarn()
  try {
    const bad = { request: async (): Promise<never> => { throw Object.assign(new Error('offline'), { code: 'offline' }) } }
    assert.equal(await recordStep(bad, 'goals'), false, '写失败不抛（不阻塞导览）')
    assert.equal(await recordStep(bad, 'goals'), false)
    assert.deepEqual(w.lines, ['[pam] Could not save onboarding progress: offline'], '同一步只 warn 一次，并保留失败原因')
  } finally { w.restore() }
  const guide = codeOf('src/components/FirstRunGuide.tsx')
  assert.ok(guide.includes('recordStep(client, step.id)'), '组件在切步时真的调它')
  assert.ok(guide.includes('recorded.current.has(step.id)'), '同一轮同一步不重复写')
})

test('翻步按实际按钮序列双向穿过三页，每一步只有一个演示目标', () => {
  resetTour()
  try {
    beginTour()
    const moves = [noop, nextTour, nextTour, backTour, backTour, nextTour, nextTour]
    const expected = [0, 1, 2, 1, 0, 1, 2]
    moves.forEach((move, i) => {
      move()
      const step = currentStep(tourState())!
      assert.equal(step, TOUR_STEPS[expected[i]])
      assert.equal(step.progress, (expected[i] + 1) + '/3')
      assert.deepEqual(GUIDE_STEPS.filter(id => demoAt(tourState(), id)), [step.id])
    })
  } finally { resetTour() }
})

test('只测当前路由、当前页锚点，换步不继承旧坐标、不写 padding 或滚动整页', () => {
  const guide = codeOf('src/components/FirstRunGuide.tsx')
  assert.match(guide, /key=\{step.id\} ref=\{rootRef\}/)
  assert.match(guide, /if \(!root \|\| !page \|\| !step \|\| !same\) return/)
  assert.doesNotMatch(guide, /\.style\.paddingTop|\.scrollIntoView\(|unifiedLayout|sourceGuideLayout|setBubbleH/)
  assert.match(guide, /new MutationObserver\(measure\)/)
  assert.match(guide, /ro\.disconnect\(\)/)
  assert.match(guide, /mo\.disconnect\(\)/)
})

test('复审 4：浏览器后退视为退出（popstate → 收尾），导览内部翻步用 replace 不堆历史', () => {
  const guide = codeOf('src/components/FirstRunGuide.tsx')
  assert.ok(guide.includes("window.addEventListener('popstate'"), '监听用户的后退 / 前进')
  assert.ok(guide.includes("const onPop = () => { finishRef.current('skipped') }"), '后退 = 收尾（complete + 卸载），不然路由 effect 会把他推回来')
  assert.ok(guide.indexOf("const onPop = () => { finishRef.current('skipped') }") < guide.indexOf("window.addEventListener('popstate'"), 'handler 先写好，再挂监听')
  assert.ok(guide.includes('replaceRoute(step.page, step.q)'), '翻步用 replace')
  assert.ok(guide.includes('jumped.current = true; go(step.page, step.q)'), '首跳才 push（这样「后退」才有东西可退）')
})

test('复审 5：演示态不消费 PreChat 暂存的那条消息（否则真发 chat.stream）', () => {
  const chat = codeOf('src/pages/Chat.tsx')
  const at = chat.indexOf('takeFirst()')
  assert.ok(at > 0, 'takeFirst 还在')
  const effect = chat.slice(chat.indexOf("const touring = demoAt(tour, 'chat')"), at)
  assert.ok(effect.includes('if (touring) return'), '演示态直接 return，不去 takeFirst')
  assert.ok(chat.indexOf("const touring = demoAt(tour, 'chat')") < at, 'touring 在这条 effect 之前就算好')
  assert.ok(chat.includes('[isMain, online, st.loaded, touring, gate, modelsQ.data, modelsQ.error, modelsQ.status]'), '演示态 / 模型状态结束后 effect 重跑：暂存还在且模型就绪才照常发')
})

test('复审 6：导览卡接管后旧卡不再出现（两种顺序都不重复弹）', () => {
  // 顺序 A：先走完导览（used）→ 之后才有第一条助手回复
  const afterUsed = tourFinish(tourNext(tourNext(tourBegin())), 'used')
  assert.equal(tourOwnsPhoneCard(afterUsed), true, 'A：导览卡期间抑制旧卡')
  // 顺序 B：先有助手回复（旧卡本来会出）→ 用户又走了一遍导览
  const running = tourBegin()
  assert.equal(tourOwnsPhoneCard(running), true, 'B：导览进行中旧卡就收起')
  assert.equal(tourOwnsPhoneCard(tourFinish(running, 'used')), true, 'B：走完之后仍然抑制')
  // 点掉导览卡之后也抑制（这台机器上这件事已经处理过）
  assert.equal(tourOwnsPhoneCard({ ...afterUsed, phoneDismissed: true }), true)
  // 跳过 / Esc / 门禁撤销：旧卡照旧归 Core 管（不越权关掉它）
  assert.equal(tourOwnsPhoneCard(tourFinish(tourBegin(), 'skipped')), false)
  assert.equal(tourOwnsPhoneCard(tourAbort(tourBegin())), false)
  assert.equal(tourOwnsPhoneCard(tourState() === tourState() ? { phase: 'idle', at: 0, outcome: null, phoneDismissed: false } : tourAbort(tourBegin())), false)
  const hint = codeOf('src/components/InstallHint.tsx')
  assert.ok(hint.includes('tourOwnsPhoneCard(tour)'), '旧卡自己查这条判据')
  assert.ok(hint.indexOf('tourOwnsPhoneCard(tour)') < hint.indexOf('hintWant(deviceFamily())'), '先判导览卡，再判原有门禁')
})

test('P1-a：门禁失效立刻撤销运行态，且**不写** complete、不弹扫码卡', () => {
  const running = tourNext(tourBegin())
  assert.equal(demoAt(running, 'goals'), true, '先确认它在演示')
  const aborted = tourAbort(running)
  assert.equal(aborted.phase, 'done')
  assert.equal(aborted.outcome, null, '撤销不是「走完」')
  for (const id of GUIDE_STEPS) assert.equal(demoAt(aborted, id), false, `撤销后 ${id} 不该再渲染预制数据`)
  assert.equal(phoneCardWanted(aborted, { desktop: true, hasPhone: false }), false, '不弹扫码卡')
  assert.equal(tourAbort({ ...tourBegin(), phase: 'done' }).phase, 'done', '幂等')
  const guide = codeOf('src/components/FirstRunGuide.tsx')
  assert.ok(guide.includes('if (off || !open) {') && guide.includes('abortTour()'), '门禁失效 / off 都撤销')
  const at = guide.indexOf('abortTour()')
  assert.ok(!guide.slice(Math.max(0, at - 300), at).includes('completeOnboarding'), '撤销那条路一个字都不写')
})

test('P1-b：「重新看一遍」能把 done 拉回新的一局（不用刷新）', () => {
  const done = tourFinish(tourNext(tourNext(tourBegin())), 'used')
  assert.equal(done.phase, 'done')
  beginTour() // = 设置页 reopen 成功后组件重新起局
  assert.equal(tourState().phase, 'running')
  assert.equal(tourState().at, 0, '从第 1 步重新开始')
  resetTour()
  const guide = codeOf('src/components/FirstRunGuide.tsx')
  assert.ok(!guide.includes("tour.phase === 'idle'"), '不再只允许 idle 起局（否则 done 之后点重看毫无反应）')
  assert.ok(guide.includes('if (tour.phase === \'running\') return') && guide.includes('if (finished.current && !replaying) return'),
    'running 不重起；本端刚收尾时只有 replaying 才放行')
})

test('P1-c：旧 Core / 版本不认识（off）时不起局、不跳路由、也不清重看标记', () => {
  assert.equal(canBeginTour({ open: true, off: true, layers: false }), false, 'off 时不许起「看不见的导览」')
  assert.equal(canBeginTour({ open: true, off: false, layers: false }), true)
  assert.equal(canBeginTour({ open: false, off: false, layers: false }), false, '门禁没过不起局')
  const guide = codeOf('src/components/FirstRunGuide.tsx')
  assert.ok(guide.includes('if (off || !open) {'), 'off 走的是撤销分支，不是起局分支')
  const routeEff = guide.slice(guide.indexOf('const want = step?.q ?? {}'), guide.indexOf('const finishRef = useRef(finish)'))
  assert.ok(routeEff.includes('if (off || !step) return'), 'off 时不产生任何路由副作用')
})

test('P1-d：层栈里有没答的 Dialog 时不起局、不跳路由（别替用户回答付费确认）', () => {
  assert.equal(canBeginTour({ open: true, off: false, layers: true }), false, '有待答 Dialog → 先等')
  assert.equal(canBeginTour({ open: true, off: false, layers: 2 }), false, '层数也算')
  assert.equal(canBeginTour({ open: true, off: false, layers: 0 }), true)
  const guide = codeOf('src/components/FirstRunGuide.tsx')
  assert.ok(guide.includes('layerManager.hasOpenLayers()'), '起局前查层栈')
  assert.ok(guide.indexOf('layerManager.hasOpenLayers()') < guide.indexOf('beginTour()'), '查在 beginTour 之前（跳路由会关掉 close-on-route 的 Dialog）')
  assert.ok(guide.includes('layerManager.subscribe('), '层栈变了再试一次（答完就该起局）')
})

test('P1-e：导览挂载期间底层根节点 inert（键盘也走不动），卸载后移除', () => {
  assert.equal(tourBlocksUnderlying(tourBegin()), true)
  assert.equal(tourBlocksUnderlying(tourFinish(tourBegin(), 'used')), false, '收尾后立刻放开')
  assert.equal(tourBlocksUnderlying(tourAbort(tourBegin())), false, '撤销后也放开')
  const main = codeOf('src/main.tsx')
  assert.ok(/<div className="app-root" inert=\{tourBlocksUnderlying\(tourRun\) \? true : undefined\}>/.test(main),
    'main.tsx 给 .app-root 声明式加 inert（真值才写，收尾即消失）')
  assert.ok(main.includes('const tourRun = useTour()'), 'inert 跟着导览运行态走')
  const guide = codeOf('src/components/FirstRunGuide.tsx')
  assert.ok(guide.includes('tourBlocksUnderlying(tour)'), '覆盖层自己也标了 data-blocking（便于排查）')
})

// ---------- ⑤ 旧 5 屏彻底删除（D4） ----------

test('旧的 5 屏配置弹窗一个都不剩：没有 NamingForm / ModelScreen / PermissionScreen / TryScreen / ConnectScreen', () => {
  const guide = readFileSync('src/components/FirstRunGuide.tsx', 'utf8')
  for (const gone of ['NamingForm', 'NamingScreen', 'ConnectScreen', 'ModelScreen', 'PermissionScreen', 'TryScreen', 'PasteAny', 'EngineInstall', 'TRY_TEXT', 'stepList']) {
    assert.ok(!guide.includes(gone), `FirstRunGuide.tsx 里还留着旧 5 屏的 ${gone}`)
  }
  const lib = readFileSync('src/lib/onboarding.ts', 'utf8')
  for (const gone of ["'naming'", "'connect'", "'permissions'", "'try'", 'CAPABILITIES', 'browserCapabilities', 'requestCapability']) {
    assert.ok(!lib.includes(gone), `lib/onboarding.ts 里还留着只服务旧 5 屏的 ${gone}`)
  }
  const main = readFileSync('src/main.tsx', 'utf8')
  assert.ok(/<FirstRunGuide client=\{client\} hostRoute=\{hostRouteOf\(route\.page\)\} \/>/.test(main), 'main.tsx 只传 client + hostRoute（旧 5 屏的 store / bound 已经不需要）')
})

test('第 1 步：换电脑的首帧就有四行只读会话，不能显示上一台的缓存', () => {
  const key = cacheKey('sources.list', JSON.stringify(LIST_PARAMS))
  const client = { session: { host_id: 'b' }, info: { state: 'connected' }, onState: () => noop }
  queryCache.set(key, { sources: [{ source: 'agent.codex', label: 'A 的会话', platform: 'core' }] })
  beginTour()
  try {
    const html = renderToStaticMarkup(h(CoreCtx.Provider, { value: client as never }, h(DataSources)))
    assert.doesNotMatch(html, /A 的会话|删除读到的内容/)
    assert.match(html, /data-tour="ds-agents"/)
    assert.equal((html.match(/class="set-row ds-row"/g) ?? []).length, 4)
    assert.equal((html.match(/role="switch"[^>]*disabled/g) ?? []).length, 4)
  } finally { queryCache.delete(key); resetTour() }
})

test('第 1 步：引导条件满足即开始，数据源请求和推送刷新只在设置页生效', () => {
  const guide = codeOf('src/components/FirstRunGuide.tsx')
  assert.match(guide, /const eligible = gateStart\(/)
  assert.match(guide, /canBeginTour\(\{ open: eligible, off, layers: layerManager\.hasOpenLayers\(\) \}\)/)
  assert.doesNotMatch(guide, /prepareSources|sourceError|useQuery\(|没能读到数据源/)
  assert.match(guide, /引导没读出来，连上后再试一次/)
  const ds = codeOf('src/pages/DataSources.tsx')
  assert.ok(ds.includes("useQuery<SourcesPage>('sources.list', LIST_PARAMS, [], !demo)"))
  assert.match(ds, /useEvents\(SOURCES_UPDATED, .*if \(!demo && alive\.current\)/)
  assert.doesNotMatch(ds, /tourSourceView|hasCoreSources|latched/)
})

// ---------- ⑤.5 挂载顺序：先加入电脑 / 连已有电脑，才轮到导览 ----------

// 用户问「spotlight 的三项不应该和首次加入电脑或者模式的串起来吗？」。事实是串着的，只是串在 main.tsx 的
// 三个**独占分支**里：BootHold / FirstOpen（加入电脑）/ ReconnectGate（连已有的电脑）都先 return，导览只在
// app-stack 那一支挂。这条断言把这个顺序钉住 —— 以后谁把导览提到分支外面（比如为了「更快出引导」），这里先红。
test('挂载顺序（main.tsx）：首启分流页 / 加入页 / 连不上页都先 return，导览只挂在主界面那一支', () => {
  const main = codeOf('src/main.tsx')
  const hold = main.indexOf('if (hold) return <BootHold />')
  const firstOpen = main.indexOf('if (noCore && !session && !joining) return <><FirstOpen')
  const reconnect = main.indexOf('if (!client && reconnect) return')
  const guide = main.indexOf('<FirstRunGuide')
  assert.ok(hold > 0 && firstOpen > 0 && reconnect > 0 && guide > 0, '四个落点都在')
  assert.ok(hold < guide && firstOpen < guide && reconnect < guide, '加入电脑 / 连已有电脑 / 连接中，都在导览之前 return')
  assert.ok(main.includes("hostRoute={hostRouteOf(route.page)}"), '导览的 hostRoute 跟着真实路由算（访客页整层不出）')
})

// ---------- ⑥ 没有可用模型也能走完（本轮修的根因） ----------
//
// 用户装完 Agent Computer 一装上就连上了，但一个模型都还没配 —— 这时候主聊天正卡在 ModelGate 上。
// 修前 `models.list.usable === true` 是导览的前置锁，于是最该先走的那 3 步永远不出现（顺序反了）。
// 这一节钉的是：**「没有可用模型」这条路上，三步能渲染、能推进、能走完，走完落在可用的 #/chat 上**。

/** 新装完 Agent Computer 的样子：连上了、一个可用模型都没有（models.list 回 usable:false + 空来源），其余方法回空投影。
 *  导览这一层现在根本不问 models.list，但夹具照样按最坏情况给 —— 哪天有人又把模型读回来，这个桩仍是那条路径上的真值。 */
function noModelCore() {
  const seen: string[] = []
  const core = {
    info: { state: 'connected' },
    start: noop,
    stop: noop,
    on: () => () => {},
    onState: () => () => {},
    request: async (m: string) => { seen.push(m); return m === 'models.list' ? { usable: false, sources: [] } : {} },
  }
  return { core, seen }
}

test('无可用模型：三步都能渲染、能逐步推进、能回头（服务端渲染逐帧对账）', () => {
  const { core } = noModelCore()
  const frame = () => {
    const html = renderToStaticMarkup(h(FirstRunGuide, { client: core as never, hostRoute: 'owner' as HostRoute }))
    return { html, t: text(html) }
  }
  resetTour()
  try {
    beginTour()
    const one = frame()
    assert.ok(one.html.includes('tour-root'), '一个可用模型都没有时覆盖层照样渲染（旧判据在这一格上什么都不出）')
    assert.ok(one.t.includes('1/3') && one.t.includes(TOUR_STEPS[0].body), '第 1 步的进度与正文都在，没有退化成空态')
    assert.ok(one.t.includes('跳过') && one.t.includes('下一步'), '按钮都在（不是一屏点不动的黑遮罩）')
    assert.ok(one.html.includes('tour-scrim'), '遮罩照旧（演示态仍然禁点）')

    nextTour()
    const two = frame()
    assert.ok(two.t.includes('2/3') && two.t.includes(TOUR_STEPS[1].body), '第 2 步照常推进')
    assert.ok(two.t.includes('上一步') && two.t.includes('跳过') && two.t.includes('下一步'))

    nextTour()
    const three = frame()
    assert.ok(three.t.includes('3/3') && three.t.includes(TOUR_STEPS[2].body), '第 3 步照常推进')
    assert.ok(three.t.includes('开始使用') && !three.t.includes('下一步'), '最后一步是「开始使用」')

    backTour()
    assert.equal(currentStep(tourState())?.id, 'goals', '没有模型也不影响「上一步」往回翻')
    assert.ok(frame().t.includes('2/3'))
  } finally { resetTour() }
})

test('走完（开始使用 / 跳过）：completed 落定、落点恒为 #/chat、覆盖层不再显示', async () => {
  const { core, seen } = noModelCore()

  // ① 本地落定 completed：门禁立刻判成「走完了」→ 这一层不会再挂（模型有没有都一样）
  const after = markedDone({ version: 2, answered: ['data_sources', 'goals'] }, '2026-12-16T00:00:00.000Z')
  assert.equal(after.completed, true)
  assert.equal(after.completed_at, '2026-12-16T00:00:00.000Z', 'completed_at 跟着写：以后排查「什么时候走完的」有据可查')
  assert.deepEqual(after.answered, ['data_sources', 'goals'], 'complete 只写 completed，answered 原样留着')
  assert.equal(after.version, 2, '版本号不被顺手抹掉（Core 按 v2 投影）')
  for (const modelsUsable of [false, true, null]) {
    assert.equal(gateOpen({ connected: true, modelsUsable, hostRoute: 'owner', completed: after.completed }), false,
      '走完之后这一层不再挂（模型可用与否都不影响，不重复弹）')
  }

  // ② 落盘走的是现有契约路径 onboarding.complete（幂等写），没有另造一套信号
  await completeOnboarding(core as never)
  assert.ok(seen.includes('onboarding.complete'), '收尾真的把 completed 写去了 Core')

  // ③ 落点恒为 #/chat：三种收尾姿势都落在主聊天，绝不留在只给导览用的临时页
  assert.equal(landingMode('chat', new URLSearchParams()), 'replace', '第 3 步本来就在 #/chat：原地替换，不再压一条同地址的历史')
  assert.equal(landingMode('settings', new URLSearchParams('p=data-sources')), 'push', '第 1 步跳过：从设置页跳回主聊天')
  assert.equal(landingMode('goals', new URLSearchParams('v=handoff')), 'push', '第 2 步跳过：从目标页跳回主聊天')
  assert.equal(landingMode('chat', new URLSearchParams('s=sess_1')), 'push', '旁聊上收尾也要回主聊天（#/chat 不带 s）')

  // ④ 覆盖层不再显示：收尾后 SSR 一行 DOM 都没有（两条收尾姿势都一样）；运行态是 done，Chat 那条路能观察到
  const frame = () => renderToStaticMarkup(h(FirstRunGuide, { client: core as never, hostRoute: 'owner' as HostRoute }))
  resetTour()
  try {
    beginTour(); nextTour(); nextTour()
    assert.ok(frame().includes('tour-root'), '先确认它真在跑')
    finishTour('used')
    assert.equal(tourState().phase, 'done', '运行态落到 done（Chat 的扫码卡认 outcome）')
    assert.equal(tourState().outcome, 'used')
    assert.equal(frame(), '', '开始使用之后覆盖层不再显示（不重复弹）')
    assert.equal(currentStep(tourState()), null, '没有当前步：页内预制态跟着撤了')
    for (const id of GUIDE_STEPS) assert.equal(demoAt(tourState(), id), false, `${id} 的预制态不该留着`)

    resetTour(); beginTour(); finishTour('skipped') // 第 1 步就跳过：同样收尾
    assert.equal(frame(), '', '跳过之后覆盖层也不再显示')
    assert.equal(tourState().phase, 'done')
    assert.equal(tourState().outcome, 'skipped')
  } finally { resetTour() }
})

test('收尾接线：先撤预制态 → 本地 completed → 写 onboarding.complete → 落回 #/chat（顺序钉死）', () => {
  const guide = codeOf('src/components/FirstRunGuide.tsx')
  const at = guide.indexOf('const finish = useCallback(')
  assert.ok(at > 0, 'finish 还在')
  const body = guide.slice(at, guide.indexOf('// ---- ③ 门禁 ↔ 运行态', at))
  assert.ok(body.length > 0, '找到 finish 的函数体')
  assert.ok(body.includes('if (finished.current) return'), '连点 / Esc 与点击同时到只收一次')
  assert.ok(body.indexOf('finishTour(outcome)') < body.indexOf('markedDone('), '先撤预制态，再本地落定 completed')
  assert.ok(body.indexOf('markedDone(') < body.indexOf('completeOnboarding('), '本地落定先于落盘：Core 那一写慢 / 失败也不影响这一帧判成走完')
  assert.ok(body.indexOf('completeOnboarding(') < body.indexOf('landingMode('), '落点在落盘之后：落点判定不等 Core')
  assert.ok(body.includes("replaceRoute('chat')") && body.includes("go('chat')"),
    '两种落法都指向 #/chat，绝不停在设置页 / 目标页 / 空白页')
  assert.ok(body.includes('clearGuideReplay()'), '走完就清「重新看一遍」的标记，别再重放')

  // 覆盖层消失只有这些理由（访客页 / 模块关闭 / 旧 Core）：不许再多出「没模型就不出」这种早返回
  const render = guide.slice(guide.indexOf("if (hostRoute === 'guest') return null"))
  const bails = [...render.matchAll(/if \(([^)]+)\) return null/g)].map((m) => m[1].trim())
  assert.deepEqual(bails, ["hostRoute === 'guest'", '!moduleOn', 'off', '!step'], `覆盖层消失的理由只有这四条，实际：${bails.join(' / ')}`)
  assert.ok(guide.includes("useModule('onboarding')"), 'onboarding 模块关掉时整层不出')

  // 收尾这条路上一个模型字段都不碰：既不会「没有可用项」时按下标取值抛掉，也没有任何拿模型可用与否做的判定
  assert.ok(!guide.includes('models'), '收尾不看模型：谁都不该在「走完落回哪一页」上掺模型条件')
})
