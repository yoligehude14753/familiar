// 干什么：主聊天页的渲染优先级（src/pages/Chat.tsx 的 ①②③ 三条 early return）——Spotlight 第 3 步「预制气泡」
//   与模型闸门 ModelGate 的先后。背景：lib/onboarding.ts 里「必须先有可用模型」那道前置锁撤掉之后，走到第 3 步的
//   用户本来就可能是「已连上 Familiar、还没配模型」；这时 Chat 若先渲染 ModelGate，TourChat 永远显示不出来，
//   Spotlight 打在第 3 步的气泡没有落点，3 步等于白走。
//   锁住的 4 件事：
//     ① touring === true 且 modelsUsable === false → 走 TourChat，不是 ModelGate（本次核心回归）；
//     ② touring === false 且 modelsUsable === false → 走 ModelGate（闸门是**期望**行为，不许为了「看起来顺」被藏掉）；
//     ③ touring 由真变假的那一刻，落点从 tour 切到 gate；模型可用了再切到 chat；
//     ④ 演示态不触发任何「要模型 / 要会话」的初始化：models.discover 一句都没有，chat.history / approvals.list
//        两处会话数据在 touring 时都跳过；models.list 这一条读**故意**不按 touring 关掉（收尾那一帧要用它决定落哪儿），
//        reply.prefs.get 那个本地偏好读也**故意**不动（不需要模型、不碰会话，真输入框收尾就要用）。
// 为什么是「结构闸 + 真实判据函数」而不是「真渲染整页再断言 DOM」：Chat 的 import 图经 pages/lazy 拖进 .svg，
//   test/run_all.sh 只给 `--module-types .css=empty`（仓库里所有页面级单测都绕开这类模块，见 lib/settingsRows.ts:19）；
//   走 App 又拉不起来 —— Shell 用了没有 server snapshot 的 useSyncExternalStore。所以这里：
//   · 判据侧用**真实**函数（lib/onboarding 的 demoAt / 单例状态机、lib/modelSetup 的 needsModel）跑，不另写一套模型判定；
//   · 接线侧把页面那三行的**顺序与条件原文**钉住（① 无条件、② 闸门分支在它之后）——两者合起来才等于「渲染的是 TourChat」。
//   下面的 screenOf 是这三行优先级的一份等价表达，它的可信度来自 ① 里对页面原文的断言，不是测试自说自话。
// 怎么跑（web/ 下）：bash test/run_all.sh chatTourPriority
// 需要：web/node_modules；不连 Core，不用浏览器。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { needsModel, type ModelsView } from '../src/lib/modelSetup'
import { beginTour, demoAt, finishTour, gateStart, nextTour, resetTour, stopTour, tourState, type HostRoute, type TourRun } from '../src/lib/onboarding'

const SRC = readFileSync(resolve(process.cwd(), 'src/pages/Chat.tsx'), 'utf8')
/** 剥掉注释再断言：同行注释也能满足 includes / 顺序判据，源码闸一律先剥注释（同 web/test/firstRunGuide.test.ts） */
const strip = (src: string) => src.replace(/\/\*[\s\S]*?\*\//g, '').split('\n').map((l) => l.replace(/(^|\s)\/\/.*$/, '')).join('\n')
const code = strip(SRC)
const lines = code.split('\n')
const lineOf = (needle: string) => {
  const hit = lines.filter((l) => l.includes(needle))
  assert.equal(hit.length, 1, `页面里 ${needle} 应该只有一处，实际 ${hit.length} 处`)
  return hit[0]
}
const MODULE_OFF = 'if (moduleOff) return <ModuleOff />'
const TOUR = 'if (touring) return <TourChat />'
const GATE = '<ModelGate />'
const NO_MODEL: ModelsView = { usable: false, sources: [] }
const HAS_MODEL: ModelsView = { usable: true, sources: [{ kind: 'platform', enabled: true, providers: ['anthropic'] }] }

/** 页面 ①②③ 的等价表达（可信度来自下面 ① 对原文的断言）：模块关闭 > 演示态 > 闸门 > 普通聊天 */
const screenOf = (tour: TourRun, models: ModelsView | null) => {
  if (demoAt(tour, 'chat')) return 'tour'
  return needsModel(models) ? 'gate' : 'chat'
}
/** 把导览单例真的推到第 3 步（#/chat 那一屏），返回它此刻的快照 */
const atChatStep = () => { resetTour(); beginTour(); nextTour(); nextTour(); return tourState() }

test('① 第 3 步 + 没有可用模型：走 TourChat，不是 ModelGate（核心回归）', () => {
  const tour = atChatStep()
  assert.equal(demoAt(tour, 'chat'), true, '导览没停在第 3 步，这条用例就没在测它该测的东西')
  assert.equal(needsModel(NO_MODEL), true, '前提：models.list.usable === false 时本该出现闸门')
  assert.equal(screenOf(tour, NO_MODEL), 'tour', '没有模型时闸门抢在了演示态前面：TourChat 永远看不见，3 步白走')
  // 接线的原文（这才是「渲染的是 TourChat」的证据，不是上面那行等价表达自己说了算）：
  assert.equal(lineOf('return <TourChat />').trim(), TOUR, '演示态的 return 变成了带条件的：不许在这里看 gate / modelsUsable')
  assert.ok(!lineOf('return <TourChat />').includes('gate'), 'TourChat 被 gate 挡住了')
  assert.ok(code.indexOf(TOUR) < code.indexOf(GATE), '闸门排在 TourChat 前面：这正是本次要修的那个顺序')
})

test('② 导览不在跑 + 没有可用模型：照常落到 ModelGate（闸门不许被藏掉）', () => {
  resetTour()
  assert.equal(demoAt(tourState(), 'chat'), false)
  assert.equal(needsModel(NO_MODEL), true, '前提：没有可用模型就该要闸门')
  assert.equal(screenOf(tourState(), NO_MODEL), 'gate', '把闸门藏掉就等于放人进空聊天：一句都发不出去')
  assert.equal(screenOf(tourState(), HAS_MODEL), 'chat', '有模型时不该有任何闸门')
  assert.equal(screenOf(tourState(), null), 'chat', '模型清单还没读到（null）时不闪闸门，同 needsModel 的旧约定')
  // 闸门分支本身没被顺手改掉（GatedComposer 还得跟 ModelGate 摆在一起，见 web/test/modelGateComposer.test.ts）
  assert.match(code, /const gate = isMain && needsModel\(modelsQ\.data\)/, 'gate 的判据变了')
  assert.match(code, /\{gate && !editing \? <><ModelGate \/><GatedComposer \/><\/>/, '闸门分支变了：闸门卡或灰着的输入框被拿掉了')
})

test('③ touring 由真变假：tour → gate → chat 三段切换，无空档', () => {
  assert.equal(screenOf(atChatStep(), NO_MODEL), 'tour', '第 3 步进行中：预制气泡')
  // 点「开始使用」：预制态先撤（phase 立刻变 done），再谈模型
  finishTour('used')
  assert.equal(demoAt(tourState(), 'chat'), false, '收尾后演示态必须已经撤掉')
  assert.equal(screenOf(tourState(), NO_MODEL), 'gate', '收尾后仍没有可用模型 → 该看到闸门')
  assert.equal(screenOf(tourState(), HAS_MODEL), 'chat', '收尾后配好了模型 → 直接进真实聊天')
  // 「跳过」是另一条收尾路径：同样立刻撤预制态，同样不许停在 tour 上
  assert.equal(screenOf(atChatStep(), NO_MODEL), 'tour')
  stopTour()
  assert.equal(screenOf(tourState(), NO_MODEL), 'gate', '「跳过」之后也得回到闸门，不能卡在预制页')
  // 演示态撤掉后 effect 要重跑：两条会话取数的依赖里都带 touring（否则历史/审批永远不加载）
  assert.match(code, /\[online, sid, st\.loaded, store, loadTry, isDraft, touring\]/, 'chat.history 那条 effect 的依赖里没有 touring')
  assert.match(code, /\[online, sid, store, isDraft, touring\]/, 'approvals 那条 effect 的依赖里没有 touring')
})

test('④ 优先级在页面里只写一处：模块关闭 > 演示态 > 真实聊天（闸门在里面）', () => {
  const off = code.indexOf(MODULE_OFF)
  const tour = code.indexOf(TOUR)
  const gate = code.indexOf(GATE)
  assert.ok(off > 0, '「此功能已关闭」的分支不见了')
  assert.ok(tour > 0, 'TourChat 的 early return 不见了')
  assert.ok(gate > 0, 'ModelGate 分支不见了（那 ② 就无从谈起）')
  assert.ok(off < tour, '顺序反了：模块关闭要排在演示态前面')
  assert.ok(tour < gate, '闸门分支排到了 TourChat 前面')
  // 两条 early return 连着写（中间没插别的分支），顺序才不会在后续改动里被悄悄调换
  const between = code.slice(off, tour)
  assert.equal(between.trim(), MODULE_OFF, `两条 early return 之间混进了别的东西：${between.trim()}`)
})

test('⑤ 演示态不触发任何要模型 / 要会话的初始化（预制页不许偷偷发请求）', () => {
  assert.ok(!code.includes('models.discover'), 'Chat 自己发起模型探测：演示态会连带跑它，违反「TourChat 不依赖模型」')
  assert.ok(!code.includes('heartbeat'), 'Chat 里起了 heartbeat：演示态不该有后台心跳')
  const history = code.slice(code.indexOf('const [loadTry, setLoadTry]'), code.indexOf('useEffect(() => setQuote(null)'))
  assert.match(history, /if \(touring\) return[\s\S]{0,200}store\.load\(sid\)/, 'chat.history 没按演示态跳过')
  assert.match(code, /if \(online && !isDraft && !touring\) store\.loadApprovals\(sid\)/, 'approvals.list 没按演示态跳过')
  // 反面：models.list 这一读**故意**不按 touring 关掉（关掉的话收尾那一帧读不到清单，会先闪一下白聊天再被闸门盖住）
  assert.match(code, /useQuery<ModelsView>\('models\.list', \{\}, \['models\.updated'\]\)/, 'models.list 被加了 enabled 条件：收尾那一帧拿不到清单')
  // 本地偏好读（reply.prefs.get）也不需要模型、不碰会话：按原样保留，不为演示态多一次状态来回
  assert.match(code, /useEffect\(\(\) => \{ store\.loadBusySend\(\) \}, \[store\]\)/, 'loadBusySend 被改成按 touring 开关了（它只是本地偏好读）')
})

test('⑥ TourChat 本体纯只读：不查数据、不碰 store、不摆闸门', () => {
  const start = code.indexOf('function TourChat()')
  assert.ok(start > 0, 'TourChat 还在')
  const body = code.slice(start, code.indexOf('\nfunction ', start + 1))
  for (const forbidden of ['useQuery', 'ModelGate', 'store.', 'core.', 'fetch(']) {
    assert.ok(!body.includes(forbidden), `TourChat 里出现了 ${forbidden}：预制态得能脱网、脱模型、脱会话单独成立`)
  }
  assert.ok(body.includes('data-tour="chat-aha"'), '第 3 步的 Spotlight 锚点没了')
  assert.doesNotMatch(body, /TOUR_SAMPLE|tour-chip|TOUR_CHAT_HEAD|TOUR_CHAT_REPLY\.join|onClick|onKeyDown/)
  assert.match(body, /data-tour="chat-aha"[\s\S]*TOUR_CHAT_USER[\s\S]*TOUR_CHAT_REPLY[\s\S]*TOUR_GOALS\.map/)
  for (const part of ['card-slot', 'bubble card-host', 'pcard sq file-card', '<FileBadge', 'file-name', 'card.status']) {
    assert.ok(body.includes(part), '只读卡缺少 ' + part)
  }
  const styles = readFileSync(resolve(process.cwd(), 'src/styles.css'), 'utf8')
  assert.doesNotMatch(styles, /tour-chip|tour-card-points|tour-card-note[^}]*display:\s*none/)
  assert.ok(!styles.includes('body:has(.tour-chat)'), '说明随当前步骤变化，不依赖上一页是否卸载')
  assert.match(styles, /\.tour-chat \.tour-bubble-text\s*\{[^}]*animation: none;/, '示例文字使用静态布局')
  assert.ok(body.includes('readOnly') && body.includes('disabled'), '演示态输入框必须只占位')
})

// ⑦ V5 实机回归：安装进行中不许被引导打断（ui06_card_visible=1 first_gone_at=5005 —— 进度卡 5 秒后被抢出视野）。
// 这条同时钉住「修复没有动渲染优先级」：Chat 一个字都没改，判据落在起局那一层（仲裁器的 engine_install 腿），
// 所以安装期间 `if (touring) return <TourChat />` 根本不会成立，页面留在放进度卡的那一屏。
test('⑦ 安装进行中：起局被挡 → touring 必须为假，页面留在安装卡所在的闸门', () => {
  resetTour()
  const facts = { connected: true, hostRoute: 'owner' as HostRoute, completed: false, settled: true }
  assert.equal(gateStart(facts), true, '前提：没有安装时该起局（②的判定表不变）')
  assert.equal(gateStart({ ...facts, foreground: { engine_install: true } }), false, '安装在跑时不许起局')
  // 起局被挡 = 没有 beginTour = 没有那次 go(settings) 导航 → Chat 里 touring 为假
  assert.equal(demoAt(tourState(), 'chat'), false, '安装进行中不许有演示态：有演示态就等于把放进度卡的那一屏换掉')
  assert.equal(screenOf(tourState(), NO_MODEL), 'gate', '页面留在闸门（进度卡 .inst-card 就在闸门里），不导航去设置页')
  // 安装结束后同一组事实重新求值：真的起局，落到第 3 步演示态
  assert.equal(gateStart({ ...facts, foreground: { engine_install: false } }), true, '安装一结束就要放行（不能挡过一次就再也不起）')
  beginTour(); nextTour(); nextTour()
  assert.equal(screenOf(tourState(), NO_MODEL), 'tour', '安装结束后导览照常起局')
  resetTour()
  // 结构面：Chat 不知道「安装」这回事（判据全在起局那一层），所以这里连一条安装相关的读都没有
  assert.ok(!code.includes('engine_progress'), 'Chat 自己去读安装进度：抢视图的是起局后的导航，不该在渲染层兜')
  assert.ok(!code.includes('installing'), 'Chat 里出现了安装判据：它只该认 touring（起局那一层已经挡过）')
})
