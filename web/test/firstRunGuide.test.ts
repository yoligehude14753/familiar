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
import { FirstRunGuide, GuideBubble, UNIFIED_GAP, UNIFIED_PAD, bubbleWidth, landingMode, markedDone, scrollBlockFor, tourPlacement, unifiedLayout } from '../src/components/FirstRunGuide'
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
  assert.ok(/\[open, startable, off, tour\.phase, replaying, layersOpen\]/.test(guide), '起局 effect 依赖 startable（窗口到了 / 前台空了要重新判定）')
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
  // 安装结束（完成 / 取消 / 失败）后必须真的会起局：foreground 一变 startable 就变，这条 effect 依赖里有它
  assert.ok(/\[open, startable, off, tour\.phase, replaying, layersOpen\]/.test(code), 'startable 变了要重新求值（被挡过一次不会再也不起）')
  assert.ok(code.indexOf('watchInstall(') < code.indexOf('beginTour()'), '先订上安装进度，再谈起局')
})

test('组件级：guest 时服务端渲染输出空串（连那行「没读出来」都没有）', () => {
  const core = { info: { state: 'connected' }, start: noop, stop: noop, on: () => () => {}, onState: () => () => {}, request: async () => ({}) }
  const out = renderToStaticMarkup(h(FirstRunGuide, { client: core as never, hostRoute: 'guest' as HostRoute }))
  assert.equal(out, '', '访客路由上这一层不该出现在任何 DOM 里')
})

// ---------- ② 三步卡片逐字（P13：图标 + 步数胶囊 + ≤8 字粗体标题 + ≤25 字一句说明 + 预览块 + 底部操作栏）----------

test('第 1/3 步：1/3 +「对话汇总在这」+ 一句说明 + 跳过｜下一步（没有上一步）', () => {
  const t = bubble(0)
  assert.ok(t.includes('1/3'), '步数胶囊里是 1/3')
  assert.ok(t.includes('对话汇总在这'), '粗体短标题')
  assert.ok(t.includes('已经连上，Claude Code 的对话都在这'), '一句说明（≤25 字）')
  assert.ok(t.includes('按工具、按天分组'), '预览块的第一条要点')
  assert.ok(t.includes('跳过') && t.includes('下一步'))
  assert.ok(!t.includes('上一步'), '第 1 步没有上一步')
  assert.ok(!t.includes('开始使用'), '「开始使用」只在第 3 步')
})

test('第 2/3 步：2/3 +「没做完接着做」+ 一句说明 + 上一步｜跳过｜下一步', () => {
  const t = bubble(1)
  assert.ok(t.includes('2/3'))
  assert.ok(t.includes('没做完接着做'))
  assert.ok(t.includes('上次没做完的，会自动接着做'))
  assert.ok(t.includes('要你拿主意时标「等你定」'), '预览块把「等你定」这条抓手摆出来')
  assert.ok(t.includes('上一步') && t.includes('跳过') && t.includes('下一步'))
  assert.ok(!t.includes('开始使用'))
})

test('第 3/3 步：3/3 +「直接说就行」+ 一句说明 + 上一步｜跳过｜开始使用', () => {
  const t = bubble(2)
  assert.ok(t.includes('3/3'))
  assert.ok(t.includes('直接说就行'))
  assert.ok(t.includes('想做什么，就在这说一句'))
  assert.ok(t.includes('上一步') && t.includes('跳过') && t.includes('开始使用'))
  assert.ok(!t.includes('下一步'), '最后一步不再有下一步')
})

// 卡片化（P13）不是「换了个 class 名」：结构每一块都得真的在，而且标题必须粗体、说明必须短。
test('卡片化结构：图标 / 步数胶囊 / 粗体短标题 / 一句说明 / 预览块 / 底部操作栏，一个都不少', () => {
  for (let i = 0; i < TOUR_STEPS.length; i++) {
    const step = TOUR_STEPS[i]
    const html = renderToStaticMarkup(h(GuideBubble, { step, onBack: noop, onSkip: noop, onNext: noop, onStart: noop }))
    assert.ok(html.includes('tour-bubble tour-card'), `第 ${i + 1} 步没有卡片根类名`)
    assert.ok(html.includes('tour-card-ico') && html.includes('<svg'), `第 ${i + 1} 步没有顶部小图标`)
    assert.ok(html.includes('tour-card-pill') && html.includes(`>${step.progress}<`), `第 ${i + 1} 步的步数胶囊不对`)
    assert.ok(html.includes('tour-card-title') && html.includes(step.title), `第 ${i + 1} 步没有短标题`)
    assert.ok(html.includes('tour-card-note') && html.includes(step.body), `第 ${i + 1} 步没有一句说明`)
    assert.ok(html.includes('tour-card-points') && html.includes('<li>'), `第 ${i + 1} 步没有预览块`)
    assert.ok(html.includes('tour-actions'), `第 ${i + 1} 步没有底部操作栏`)
    // 字数上限由 lib/onboarding 的常量给出（另一份逐字对账在 test/onboarding.test.ts）
    assert.ok(step.title.length <= TOUR_TITLE_MAX, `第 ${i + 1} 步标题超 ${TOUR_TITLE_MAX} 字`)
    assert.ok(step.body.length <= TOUR_BODY_MAX, `第 ${i + 1} 步说明超 ${TOUR_BODY_MAX} 字`)
  }
  const css = readFileSync('src/components/onboarding.css', 'utf8')
  assert.ok(/\.tour-root \.tour-card-title\s*\{[^}]*font-weight:\s*600/.test(css), '标题是粗体（卡片化要有一眼可见的主次）')
  assert.ok(css.includes('.tour-card-points') && css.includes('.tour-card-pill'), '预览块 / 步数胶囊的样式在 onboarding.css（不改 styles.css）')
})

// 用户实机反馈：「有一个什么『还有 familiar 主机』，这种绝对不应该出现的文本也是无法接受的」。
// 三步卡片是用户第一次读到 Familiar 的地方：标题、说明、要点、气泡 aria 里一个内部词都不许有（docs/design/glossary.md 的「禁用」栏）。
test('三步卡片（标题 + 说明 + 要点 + aria）里没有内部词，且第 1 步先把「已经连上」交代清楚', () => {
  const BANNED = ['主机', 'Core', 'core', '中继', '配对码', '接入码', '本机核', '数据空间', 'token', 'Token']
  for (let i = 0; i < TOUR_STEPS.length; i++) {
    const shown = text(renderToStaticMarkup(h(GuideBubble, { step: TOUR_STEPS[i], onBack: noop, onSkip: noop, onNext: noop, onStart: noop })))
    for (const bad of BANNED) assert.ok(!shown.includes(bad), `第 ${i + 1} 步卡片里出现了内部词「${bad}」：${shown}`)
    for (const bad of BANNED) {
      assert.ok(!TOUR_STEPS[i].body.includes(bad), `第 ${i + 1} 步说明里出现了内部词「${bad}」`)
      assert.ok(!TOUR_STEPS[i].title.includes(bad), `第 ${i + 1} 步标题里出现了内部词「${bad}」`)
      for (const p of TOUR_STEPS[i].points) assert.ok(!p.includes(bad), `第 ${i + 1} 步要点里出现了内部词「${bad}」`)
    }
  }
  // 用户说「应该是先加入电脑，后面几步出现这个 spotlight」：第一句先承认这台已经连上了，导览才有上下文
  assert.ok(TOUR_STEPS[0].body.startsWith('已经连上'), '第 1 步第一句先交代「已经连上」，不让 spotlight 凭空盖上来')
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

test('数据源页：演示态可达的 4 个 Switch 全都带 disabled（含设备行那一个，审计必修 1）', () => {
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
  assert.ok(ds.includes('locked={demo}'), '真实列表在演示态也设成只读')
  assert.ok(ds.includes('locked onRead={() => {}}'), '预制行的手柄是空函数')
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

// ---------- ③.5 气泡落点（审计必修 2：锚点缺失时不能把气泡顶出视口）----------

test('没有锚点 / 锚点在视口外 / 上下都放不下：一律落在视口正中（绝不越界）', () => {
  assert.deepEqual(tourPlacement(null, 1280, 900), { where: 'center' })
  const box = { top: 300, left: 200, width: 400, height: 120 }
  // 锚点整个在视口下方（真实源多时 core 分组被排到下面）：不能贴着它算，否则气泡在屏幕外
  assert.deepEqual(tourPlacement({ ...box, top: 1200 }, 1280, 900), { where: 'center' }, '锚点在视口下方 → center')
  assert.deepEqual(tourPlacement({ ...box, top: -400 }, 1280, 900), { where: 'center' }, '锚点在视口上方 → center')
  // 上下都放不下（气泡约 220 高）：居中看得见可点，好过贴边把按钮切掉
  assert.equal(tourPlacement({ top: 200, left: 20, width: 300, height: 500 }, 1280, 900).where, 'center')
  // 尺寸还没量到（懒加载 / display:none）
  assert.equal(tourPlacement({ top: 300, left: 20, width: 0, height: 0 }, 1280, 900).where, 'center')
  const css = readFileSync('src/styles.css', 'utf8')
  assert.ok(/\.tour-anchor\.center\s*\{[^}]*top:\s*50%/.test(css), 'CSS 里有居中落点（box=null 时全靠它定位）')
})

test('有锚点：贴下沿 / 上沿，水平按锚点中心居中，且始终留在视口内', () => {
  const box = { top: 300, left: 200, width: 400, height: 120 }
  const below = tourPlacement(box, 1280, 900)
  assert.equal(below.where, 'below')
  assert.equal(below.style?.top, 432, '贴着锚点下沿 + 12')
  assert.equal(below.style?.left, 220, '水平居中：锚点中心 400 - 气泡 360/2')
  const nearBottom = tourPlacement({ ...box, top: 700, height: 100 }, 1280, 900)
  assert.equal(nearBottom.where, 'above', '下面放不下 → 改贴上面')
  assert.equal(nearBottom.style?.top, 688, '上面的 top = 锚点上沿 - 12（translateY(-100%) 之后仍在视口内）')
  const edge = tourPlacement({ ...box, left: 1200 }, 390, 844)
  assert.equal(edge.style?.left, 16, '窄屏右边贴边：居中后夹回 16')
  assert.ok((edge.style?.left ?? 0) + bubbleWidth(390) <= 390, '气泡宽度按窄屏算过，不会横着溢出')
})

// ---------- ③.7 W4：第 3/3 步「直接说就行」统一单框 + 呼吸留白 ----------
//
// 用户原话：「这个spotlight 也不太对，就是不要有这种没有 留白的两个框，而是一个框圈出来就行」。
// 旧结构：.tour-hole 只圈住 data-tour="chat-aha" 的示例回复（橙色描边），下方 .tour-anchor > .tour-card
// 是另一个自带边框 + 阴影的独立白卡，两者零间距压边相贴。W4 用 unifiedLayout 把外框扩成
// 「锚点 + UNIFIED_GAP 留白 + 导览区」的唯一连续圆角外框，导览区退化为外框内的下部分区。

test('W4 统一外框：包住示例消息 + 导览区，中间恒留 18px 呼吸间距，且外框只有一个边界', () => {
  assert.equal(UNIFIED_GAP, 18, '留白口径落在 16–20px 区间')
  assert.ok(UNIFIED_GAP >= 16 && UNIFIED_GAP <= 20)
  const box = { top: 120, left: 200, width: 545, height: 260 }
  const layout = unifiedLayout(box, 1440, 900, 205)
  assert.ok(layout, '桌面常规尺寸应得到统一外框布局')
  assert.equal(layout!.where, 'below')
  assert.equal(layout!.gap, UNIFIED_GAP)
  const { frame, card } = layout!
  // 外框是一个连续矩形，完整包住示例消息与导览区
  assert.ok(frame.top <= box.top && frame.left <= box.left, '外框左上包住锚点')
  assert.ok(frame.left + frame.width >= box.left + box.width, '外框右边包住锚点')
  assert.ok(frame.top + frame.height >= card.top + card.height, '外框下边包住导览区')
  assert.ok(card.top - (box.top + box.height) === UNIFIED_GAP, '示例回复与导览区之间是明确的 18px 留白（不贴边）')
  // 导览区是同一外框内的下部分区：左右 / 底部内边距都够，不是第二张独立卡片
  assert.ok(card.left - frame.left >= UNIFIED_PAD, '导览区左侧有外框内边距')
  assert.ok(frame.left + frame.width - (card.left + card.width) >= UNIFIED_PAD, '导览区右侧有外框内边距')
  assert.ok(frame.top + frame.height - (card.top + card.height) >= UNIFIED_PAD, '导览区底部有外框内边距')
  assert.equal(card.width, box.width, '导览区与示例消息同宽（同一容器内的分区）')
  // 视口内不溢屏
  assert.ok(frame.left >= 0 && frame.left + frame.width <= 1440)
  assert.ok(frame.top >= 0 && frame.top + frame.height <= 900)
})

test('W4 统一外框：窄窗自适应内边距 / 宽度且不横向溢屏，导览区按钮完整留在视口内', () => {
  const box = { top: 80, left: 20, width: 330, height: 360 }
  const layout = unifiedLayout(box, 390, 844, 230)
  assert.ok(layout, '390 宽窄窗也能得到统一外框')
  const { frame, card } = layout!
  assert.equal(layout!.where, 'below')
  assert.equal(card.top - (box.top + box.height), UNIFIED_GAP, '窄窗同样保留呼吸留白')
  assert.ok(frame.left >= 0 && frame.left + frame.width <= 390, '外框横向不溢屏')
  assert.ok(frame.top >= 0 && frame.top + frame.height <= 844, '外框纵向不溢屏')
  assert.ok(card.left >= frame.left && card.left + card.width <= frame.left + frame.width, '导览区完全在外框内')
  assert.ok(card.top + card.height <= frame.top + frame.height, '底部按钮不被外框裁掉')
  // 宽锚点贴右：外框夹回视口内仍要包住锚点，同时尽量留边距
  const edge = unifiedLayout({ top: 120, left: 700, width: 80, height: 100 }, 800, 900, 200)
  assert.ok(edge)
  assert.ok(edge!.frame.left >= 0 && edge!.frame.left + edge!.frame.width <= 800, '贴右锚点不外溢')
  assert.ok(edge!.frame.left <= 700 && edge!.frame.left + edge!.frame.width >= 780, '夹紧后仍完整包住锚点')
})

test('W4 统一外框：下方放不下时改放上方（仍是同一外框），顶部条高度也计入', () => {
  const box = { top: 640, left: 200, width: 400, height: 120 }
  const above = unifiedLayout(box, 1440, 900, 200)
  assert.ok(above)
  assert.equal(above!.where, 'above')
  assert.equal(above!.gap, UNIFIED_GAP)
  assert.equal(box.top - (above!.card.top + above!.card.height), UNIFIED_GAP, '上方落点同样有 18px 呼吸留白')
  assert.ok(above!.frame.top >= 0 && above!.frame.top + above!.frame.height <= 900)
  // 顶部条（sticky 页头）压住的区域：外框不许钻进去
  const nearTop = unifiedLayout({ top: 55, left: 100, width: 300, height: 80 }, 1200, 800, 180, 52)
  assert.ok(nearTop)
  assert.ok(nearTop!.frame.top >= 52, '外框下沿不越过顶部条下沿')
  // 锚点缺失 / 完全在视口外：返回 null，调用方回退到原居中落点（不越界）
  assert.equal(unifiedLayout(null, 1280, 900, 200), null)
  assert.equal(unifiedLayout({ top: 1200, left: 20, width: 300, height: 100 }, 1280, 900, 200), null)
  assert.equal(unifiedLayout({ top: -400, left: 20, width: 300, height: 100 }, 1280, 900, 200), null)
  assert.equal(unifiedLayout({ top: 200, left: 20, width: 0, height: 0 }, 1280, 900, 200), null)
})

test('W4 接线：仅第 3/3 步启用统一外框；导览卡去掉独立边框 / 阴影，外层压暗保留', () => {
  const guide = codeOf('src/components/FirstRunGuide.tsx')
  assert.ok(guide.includes("step.id === 'chat' && box ? unifiedLayout("), '只有第 3/3 步走统一外框，第 1/2 步落点保持原样')
  assert.ok(guide.includes('const hole = unified?.frame ??'), '挖孔 / 外框用统一布局的 frame（只有这一个外框）')
  assert.ok(guide.includes("anchorClass = unified ? 'unified' : place.where"), '统一态用 unified 落点，不再叠加 above/below 位移')
  assert.ok(guide.includes("(unified ? ' is-unified' : '')"), '覆盖层根节点带 is-unified 供 CSS 收敛第二层边框')
  assert.ok(guide.includes('UNIFIED_GAP = 18'), '留白常量 18px')
  const css = readFileSync('src/components/onboarding.css', 'utf8')
  const holeRule = /\.tour-root\.is-unified \.tour-hole\s*\{([^}]*)\}/.exec(css)
  assert.ok(holeRule, '统一外框的圆角外框样式在 onboarding.css')
  assert.ok(/border-radius:\s*var\(--r-20/.test(holeRule![1]), '统一外框用连续大圆角')
  const cardRule = /\.tour-root\.is-unified \.tour-bubble\.tour-card\s*\{([^}]*)\}/.exec(css)
  assert.ok(cardRule, '统一态下导览区的去边框样式在 onboarding.css')
  assert.ok(/border:\s*0/.test(cardRule![1]), '导览区不再有自己的边框（避免双层描边）')
  assert.ok(/box-shadow:\s*none/.test(cardRule![1]), '导览区不再有自己的阴影（不再像第二张独立卡片）')
  assert.ok(/padding:\s*0/.test(cardRule![1]), '导览区内边距交给统一外框几何，避免贴边')
  assert.ok(/background:\s*var\(--bg-primary\)/.test(cardRule![1]), '导览区底色与框内底色一致，形成连续一个容器')
  // 外层压暗聚焦效果仍是 tour-hole 的 box-shadow 挖孔（styles.css 未改）
  const styles = readFileSync('src/styles.css', 'utf8')
  assert.ok(/\.tour-hole\s*\{[^}]*box-shadow:\s*0 0 0 200vmax/.test(styles), '外层压暗聚焦保留')
  assert.ok(/\.tour-hole\s*\{[^}]*border:\s*2px solid var\(--accent\)/.test(styles), '唯一外框仍是 accent 描边')
})

// P12 的 102px：第 3/3 步实测锚点 left 652、气泡 544 宽，旧实现（left = clamp(box.left)）让气泡左边缘去贴锚点左边缘，
// 于是气泡中心永远比锚点中心偏 102px。现在按中心对齐 + 夹紧，偏移必然是 0（或被视口夹住时是有意的边界值）。
test('P12：气泡按锚点中心水平居中，102px 固定偏移消失（夹紧只在贴边时发生）', () => {
  const anchor = (left: number, width: number, vw = 1440) => tourPlacement({ top: 200, left, width, height: 120 }, vw, 900)
  const wide = anchor(652, 544)
  assert.equal(wide.where, 'below')
  assert.equal(wide.style?.left, 744, 'left = 锚点中心 924 - 气泡 360/2')
  assert.equal((wide.style?.left ?? 0) + bubbleWidth(1440) / 2, 652 + 544 / 2, '气泡中心与锚点中心重合（偏移 0）')
  assert.notEqual(wide.style?.left, 652, '不再拿气泡左边缘去贴锚点左边缘（那就是 102px 的来源）')
  // 居中之后被视口夹住的两端：夹紧边界是有意为之，不是偏移
  assert.equal(anchor(0, 120).style?.left, 16, '贴左边：夹回 16')
  assert.equal(anchor(1100, 300).style?.left, 1440 - 360 - 16, '贴右边：夹到 vw - 气泡宽 - 16')
  assert.equal(anchor(180, 200, 390).style?.left, 16, '390 宽窄窗：358 宽的气泡居中后夹回 16')
  assert.equal(bubbleWidth(390), 358)
  assert.equal(bubbleWidth(1440), 360, '宽窗封顶 360，与 CSS 的 min(360px, 100vw - 32px) 同口径')
  // 极窄窗：JS 下限 240，CSS 是 100vw-32；夹紧用 max(16, …) 兜住，气泡照样在视口内
  assert.ok((tourPlacement({ top: 100, left: 0, width: 100, height: 60 }, 240, 600).style?.left ?? 0) >= 16)
})

// P12：顶部条（页内 sticky 页头）压住的那一段要算进落点，否则气泡会钻到不透明的页头底下看不见。
test('P12：顶部条高度算进落点（ceiling = topInset + 8；上方放不下就回正中）', () => {
  const box = { top: 120, left: 200, width: 300, height: 100 }
  assert.equal(tourPlacement(box, 1280, 900, 120, 0).style?.top, 232, '没有顶部条：贴锚点下沿 + 12')
  assert.equal(tourPlacement(box, 1280, 900, 120, 52).style?.top, 232, '顶部条更高但没挡住这条锚点时，落点不变')
  // 锚点紧贴顶部条下面：below 的 top 不许被顶进页头里
  const tight = tourPlacement({ top: 60, left: 200, width: 300, height: 8 }, 1280, 900, 120, 52)
  assert.equal(tight.style?.top, 80, 'max(锚点下沿 + 12, 页头下沿 + 8)')
  // 同一格：算上页头之后「上方放不下」→ 回正中；不算页头就会贴上去（藏在页头底下）
  const tall = { top: 180, left: 200, width: 300, height: 600 }
  assert.equal(tourPlacement(tall, 1280, 900, 120, 0).where, 'above', '不算页头时上方放得下')
  assert.equal(tourPlacement(tall, 1280, 900, 120, 52).where, 'center', '算上页头就不够高 → 回正中，别藏在页头底下')
})

test('锚点缺失时的服务端渲染（行为断言）：气泡是居中落点，进度与按钮都在 DOM 里', () => {
  beginTour() // 让覆盖层真的渲染（真实流程里由门禁触发）
  try {
    const core = { info: { state: 'connected' }, start: noop, stop: noop, on: () => () => {}, onState: () => () => {}, request: async () => ({}) }
    const html = renderToStaticMarkup(h(FirstRunGuide, { client: core as never, hostRoute: 'owner' as HostRoute }))
    assert.ok(html.includes('tour-root'), '覆盖层在')
    assert.ok(html.includes('tour-anchor center'), '没有锚点 → center 落点，不是 above')
    assert.ok(!html.includes('tour-anchor above'), '绝不能是 above（translateY(-100%) 会把气泡顶到视口外）')
    assert.ok(!/class="tour-anchor center" style="[^"]*translateY/.test(html), '居中是 CSS 给的，不写内联 top/left')
    const t = text(html)
    assert.ok(t.includes('1/3') && t.includes('跳过') && t.includes('下一步'), '用户看得见进度、也点得到按钮（不会只剩半屏黑遮罩）')
    assert.ok(html.includes('tour-scrim'), '遮罩还在（演示态照样禁点）')
  } finally { resetTour() }
})

// ---------- ③.6 落点用实测气泡高度 + 高锚点贴顶（P3-1 / P3-2）----------

test('P3-1 落点用实测气泡高度：下方余量 234 时，120px 的气泡贴下沿，260px 的才回正中', () => {
  // 1440×900 第 1 步实测：锚点 top:34 h:545、视口 813（下方余量 234，实际气泡只有 ~120）
  const anchor1 = { top: 34, left: 200, width: 900, height: 545 }
  const small = tourPlacement(anchor1, 1440, 813, 120)
  assert.equal(small.where, 'below', '真实高度 120 → 下方放得下，贴下沿（不再压住 DSH 行）')
  assert.equal(small.style?.top, 591, '锚点下沿 579 + 12')
  assert.equal(tourPlacement(anchor1, 1440, 813, 260).where, 'center', '气泡真到 260 时上下都放不下 → 正中')
  // 兜底常量偏大：量之前宁可居中，也不切掉按钮
  assert.equal(tourPlacement(anchor1, 1440, 813).where, 'center', '默认 BUBBLE_H（220）走的是保守分支')
  // 英文文案更长（约 180）+ 窄窗：余量不够就居中
  assert.equal(tourPlacement({ top: 34, left: 20, width: 300, height: 545 }, 800, 620, 180).where, 'center')
  // 同一颗锚点在宽窗里仍贴下沿
  assert.equal(tourPlacement({ top: 34, left: 20, width: 300, height: 545 }, 1440, 900, 180).where, 'below')
})

test('P3-1 接线：组件量真实气泡高度（ref + ResizeObserver），连同顶部条高度一起喂给 tourPlacement', () => {
  const guide = codeOf('src/components/FirstRunGuide.tsx')
  assert.ok(guide.includes('ref={bubbleRef}'), '气泡根节点挂了 ref')
  assert.ok(guide.includes('new ResizeObserver('), '字号 / 文案变化会重量（英文更长、换步文案不同）')
  assert.ok(guide.includes('getBoundingClientRect().height'), '量的是真实高度，不是固定常量')
  assert.ok(guide.includes('tourPlacement(box, vw, vh, bubbleH, topInset)'), '实测高度 + 顶部条高度一起传进落点判定')
  assert.ok(guide.includes('useState(BUBBLE_H)'), '量到之前用常量兜底')
})

// P12 的「换步连跳 3 次」：旧代码 scroll / MutationObserver / resize 各量一次、量到中间态就 setBox。
// 现在只有一个测量管道，而且只提交**收敛后**的矩形。
test('P12 接线：ResizeObserver + MutationObserver + rAF 收敛后只提交一次', () => {
  const guide = codeOf('src/components/FirstRunGuide.tsx')
  assert.ok(guide.includes('window.requestAnimationFrame(') && guide.includes('window.cancelAnimationFrame('), '走 rAF 收敛，卸载时取消')
  assert.ok(guide.includes('sameBox(prev, r)'), '收敛判据 = 连续两帧量到同一矩形（不再每量一次就写坐标）')
  assert.ok(guide.includes('MEASURE_MAX_FRAMES'), '收敛有上限：动画一直在变也要落定，绝不无限等')
  assert.ok(guide.includes('ro.observe(node)'), '锚点自己改尺寸（列表换行 / 字体到位）也重新收敛')
  assert.ok(guide.includes('new MutationObserver(() => schedule(120))'), '页面内容替换（预制行 → 真实列表）重新收敛')
  assert.ok(guide.includes("getElementById('page')"), '只盯页面容器：覆盖层在 #page 外面，不会被自己的渲染惊动')
  assert.ok(guide.includes("window.addEventListener('scroll', onView, true)"), '滚动也重新收敛（捕获阶段，内部滚动容器也算）')
  assert.ok(guide.includes('setTopInset('), '顶部条高度单独量一份')
  assert.ok(guide.includes("(ready ? '' : ' is-measuring')"), '收敛前不上屏（is-measuring），用户看不到「先错位再挪正」')
  assert.ok(guide.includes('MEASURE_FALLBACK_MS'), '锚点一直不出现也要落正中，不让人对着空白遮罩')
  const eff = guide.slice(guide.indexOf('const anchor = step?.anchor'), guide.indexOf('const z = useLayer('))
  assert.equal((eff.match(/setBox\(/g) ?? []).length, 2, `setBox 只该出现在「换步清空」和 resolve 里，实际 ${(eff.match(/setBox\(/g) ?? []).length} 处`)
  assert.ok(eff.includes('if (!node) {'), '找不到锚点时先落正中，再继续等它出现')
  assert.ok(eff.indexOf('setBox(null)') < eff.indexOf('const resolve'), '换步先清旧矩形，再开始量')
})

test('P12：顶部条高度的来源是真贴住视口顶端的那几条 sticky / fixed（普通流顶栏的高度已经在 rect 里，不重复扣）', () => {
  const guide = codeOf('src/components/FirstRunGuide.tsx')
  assert.ok(guide.includes('export function topInsetOf('), '有可测的顶部条测量函数')
  assert.ok(guide.includes("cs.position !== 'sticky' && cs.position !== 'fixed'"), '只认 sticky / fixed')
  assert.ok(guide.includes("parseFloat(cs.top || '0')"), '只有 top ≤ 8 的那几条才算「贴在顶上」')
  assert.ok(guide.includes('getComputedStyle'), '按真实计算样式判断，不写死 .topbar')
})

test('P3-2 高锚点贴顶（start），矮锚点居中；没有锚点不滚', () => {
  assert.equal(scrollBlockFor({ height: 545 }, 513), 'start', '800×600：卡片比视口高 → 贴顶，标题行不会被切掉')
  assert.equal(scrollBlockFor({ height: 200 }, 513), 'center', '矮锚点居中')
  assert.equal(scrollBlockFor({ height: 417 }, 513), 'center', '正好等于 vh-96 不算高（边界取等号）')
  assert.equal(scrollBlockFor({ height: 418 }, 513), 'start', '超过 vh-96 就贴顶')
  assert.equal(scrollBlockFor(null, 513), null, '没有锚点不调用 scrollIntoView')
  assert.equal(scrollBlockFor({ height: 0 }, 513), null, '尺寸还没量到也不滚')
  assert.equal(scrollBlockFor({ height: 300 }, 0), null, '视口高度未知不滚')
  const guide = codeOf('src/components/FirstRunGuide.tsx')
  assert.ok(guide.includes('const block = scrollBlockFor(first, vh)'), '量锚点前先按高度选对齐方式')
  assert.ok(guide.includes('scrollIntoView({ block })'), '用选出来的 block，不再写死 center')
  assert.ok(!guide.includes("scrollIntoView({ block: 'center' })"), '写死的 center 已经去掉')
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
    assert.equal(w.lines.filter((l) => l.includes('导览进度')).length, 1, '同一步只 warn 一次')
  } finally { w.restore() }
  const guide = codeOf('src/components/FirstRunGuide.tsx')
  assert.ok(guide.includes('recordStep(client, step.id)'), '组件在切步时真的调它')
  assert.ok(guide.includes('recorded.current.has(step.id)'), '同一轮同一步不重复写')
})

test('复审 2：换步 / 换锚点先清旧矩形，只有拿到收敛后的真实矩形才写 box', () => {
  const guide = codeOf('src/components/FirstRunGuide.tsx')
  const eff = guide.slice(guide.indexOf('const anchor = step?.anchor'), guide.indexOf('const z = useLayer('))
  assert.ok(eff.indexOf('setBox(null)') < eff.indexOf('const resolve'), '先把旧矩形清掉再开始量')
  assert.ok(eff.includes('if (!node) {'), '找不到锚点也清（否则贴在上一步的坐标上）')
  assert.ok(eff.includes('if (!scrolled &&'), '视口外先滚再量')
  assert.ok(eff.includes('scrollBlockFor(first, vh)'), '按锚点高度选对齐方式（高锚点贴顶、矮锚点居中）')
  assert.ok(eff.includes('scrollIntoView({ block })'), '替用户滚过去（遮罩挡着它自己滚不了）')
  assert.ok(eff.includes('first.top < Math.max(8, inset)'), '「在视口外」也要把顶部条算进去（否则被页头盖住还以为可见）')
  assert.ok(eff.includes('MutationObserver'), '页面内容替换（预制行 → 真实列表）也重量')
  assert.ok(eff.includes("getElementById('page')"), '只盯页面容器：覆盖层在 #page 外面，不会被自己的渲染惊动')
})

test('复审 3：锚点在视口外不会把气泡带出屏幕（纯函数 + SSR）', () => {
  const vw = 1280, vh = 800
  const below = tourPlacement({ top: vh + 400, left: 20, width: 300, height: 100 }, vw, vh)
  assert.deepEqual(below, { where: 'center' }, '锚点在视口下方 → center，不越界')
  const above = tourPlacement({ top: -300, left: 20, width: 300, height: 100 }, vw, vh)
  assert.deepEqual(above, { where: 'center' }, '锚点在视口上方 → center')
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

test('第 1 步：真实源里没有 core 组时仍然走预制行（macOS 上满地浏览器/通讯录源，不能让导览没锚点）', () => {
  const src = codeOf('src/pages/DataSources.tsx')
  assert.ok(src.includes("const hasCoreSources = list.some((s) => s.platform === 'core')"), '判据要按 core 组，不是 list.length')
  assert.ok(src.includes('const preview = demo && !hasCoreSources'), 'preview 要由 hasCoreSources 决定')
  assert.ok(!src.includes('const preview = demo && list.length === 0'), '别退回「有任何真实源就不预演」的老写法')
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

  // 覆盖层消失只有两条理由（访客页 / 旧 Core）：不许再多出「没模型就不出」这种早返回
  const render = guide.slice(guide.indexOf("if (hostRoute === 'guest') return null"))
  const bails = [...render.matchAll(/if \(([^)]+)\) return null/g)].map((m) => m[1].trim())
  assert.deepEqual(bails, ["hostRoute === 'guest'", 'off'], `覆盖层消失的理由只有这两条，实际：${bails.join(' / ')}`)

  // 收尾这条路上一个模型字段都不碰：既不会「没有可用项」时按下标取值抛掉，也没有任何拿模型可用与否做的判定
  assert.ok(!guide.includes('models'), '收尾不看模型：谁都不该在「走完落回哪一页」上掺模型条件')
})
