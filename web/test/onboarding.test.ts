// 干什么：导览判定表与运行期状态机（src/lib/onboarding.ts；计划 §三 WP-3、CONTRACT-1plusn §3.2 §3.3）：
//   ① 契约版本 v2、严格 3 步（data_sources / goals / chat），旧的 naming / connect / model / permissions / try 一个都不剩；
//   ② 挂载门禁三项的穷举：已连上 Core && 非访客页 && completed === false，缺一项就不挂；
//      前两项任一不满足时**不许读 onboarding.state**（gateBeforeState 是读状态的前置）；
//      models.list.usable **不在**这张判定表里（它挡住了新装用户的 3 步引导，详见 lib/onboarding.ts 的 GateFacts.modelsUsable）；
//      另有一条专门的断言证明它退出了判定：同一组 connected/hostRoute/completed 下，modelsUsable 取什么都得到同一个结果。
//   ③ 3 步的路由 / 锚点 / 进度 / 气泡正文 / 按钮与 CONTRACT §3.3 逐字一致；
//   ④ 状态机：下一步 / 上一步 / 收尾（立刻撤预制态）/ 扫码卡只在「开始使用」出现；
//   ⑤ RPC 参数照契约（version:2）、旧 Core 的「没有这个方法」、首读失败分类、重连补读一次、「重新看一遍」的本地重播。
// 怎么跑（web 下）：bash test/run_all.sh onboarding
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test, beforeEach } from 'node:test'
import assert from 'node:assert/strict'
import {
  FOREGROUND_FLOWS, GUIDE_MAX_STEPS, GUIDE_STEPS, ONBOARDING_VERSION, TOUR_BODY_MAX, TOUR_STEPS, TOUR_TITLE_MAX,
  backTour, beginTour, clearGuideReplay, completeOnboarding, completeParams,
  currentStep, demoAt, dismissPhoneCard, gateBeforeState, gateOpen, guideReplayPending, guideWanted, hostRouteOf, initialTour, noOnboarding,
  foregroundBlockers, gateStart, heldForeground, holdForeground, installInFlight, isForegroundIdle, readInstallProgress, resetForeground, settledEnough,
  subscribeForeground, TOUR_SETTLE_MS, watchInstall,
  phoneCardWanted, readOutcome, readState, requestGuideReplay, resetGuideReopen, resetTour, stateParams, subscribeGuideReplay, subscribeTour, tourBack, tourBegin, versionOk,
  tourFinish, tourNext, tourState, tourStepNo, tourStepOf, useTour, watchGuideState, type HostRoute, type OnboardingState, type TourRun,
} from '../src/lib/onboarding'
import type { InstallProgress } from '../src/lib/engineSetup'

beforeEach(() => { clearGuideReplay(); resetGuideReopen(); resetTour() })

// ---------- ① 契约版本与步数 ----------

test('契约版本 v2、严格 3 步，顺序固定（不含旧 5 屏的任何一步）', () => {
  assert.equal(ONBOARDING_VERSION, 2, 'CONTRACT §3.2：VERSION = 2')
  assert.deepEqual([...GUIDE_STEPS], ['data_sources', 'goals', 'chat'])
  assert.equal(GUIDE_MAX_STEPS, 3, '第 4 步算 bug')
  assert.equal(TOUR_STEPS.length, 3)
  for (const gone of ['naming', 'connect', 'model', 'permissions', 'try', 'feed']) {
    assert.ok(!(GUIDE_STEPS as readonly string[]).includes(gone), `旧屏 ${gone} 必须已经删掉`)
  }
  assert.deepEqual(TOUR_STEPS.map((s) => s.no), [1, 2, 3])
  assert.deepEqual(TOUR_STEPS.map((s) => s.total), [3, 3, 3])
})

// ---------- ② 挂载门禁（三项穷举 + modelsUsable 已退出判定） ----------

test('门禁三项穷举 2^3：只有「连上 && 非访客 && completed=false」这一种组合挂载', () => {
  let mounted = 0
  for (let mask = 0; mask < 8; mask++) {
    const facts = {
      connected: !!(mask & 1),
      hostRoute: (mask & 2 ? 'guest' : 'owner') as HostRoute,
      completed: !!(mask & 4),
    }
    const open = gateOpen(facts)
    const want = facts.connected && facts.hostRoute !== 'guest' && facts.completed === false
    assert.equal(open, want, `组合 ${mask.toString(2).padStart(3, '0')} 判错`)
    if (open) mounted++
    // 前两门：门禁在「挂载」之前还决定能不能读 onboarding.state
    const before = gateBeforeState(facts)
    assert.equal(before, facts.connected && facts.hostRoute !== 'guest')
    if (!before) assert.equal(open, false, '前两门不过就不该挂载（更不该读状态）')
  }
  assert.equal(mounted, 1, '8 种组合里只有 1 种能挂')
})

// 核心回归用例（本次修的根因）：新装完 Agent Computer、从那条路第一次进来时，模型还没配（models.list.usable === false），
// 但用户已经连上这台 Familiar、停在主人页、onboarding.state.completed === false。
// 旧判据在这里返回 false → 3 步引导连 onboarding.state 都不读、永远不触发，用户必须先配好模型才看得见本该先走的引导。
test('核心回归：连上了 + 非访客 + 没走完 + modelsUsable === false → gate 必须开（新装 Agent Computer 那条用户路径）', () => {
  const facts = { connected: true, modelsUsable: false, hostRoute: 'owner' as HostRoute, completed: false }
  assert.equal(gateBeforeState(facts), true, '没配模型也必须允许读 onboarding.state；否则导览连状态都看不到')
  assert.equal(gateOpen(facts), true, '没配模型也必须挂载：3 步引导不能等过完 ModelGate 才出现')
})

test('门禁保留的三条否决：没连上 / 访客页 / 已完成，任一条就不开（modelsUsable 已经管不着这三条）', () => {
  const ok = { connected: true, modelsUsable: false, hostRoute: 'owner' as HostRoute, completed: false }
  assert.equal(gateOpen({ ...ok, connected: false }), false, '没连上 Core 不开')
  assert.equal(gateOpen({ ...ok, connected: undefined }), false, '连接状态还没读到也不开')
  assert.equal(gateOpen({ ...ok, hostRoute: 'guest' }), false, '访客只读页不开')
  assert.equal(gateOpen({ ...ok, completed: true }), false, '另一端已经走完，不再开')
})

// 证明 modelsUsable 真的退出了判定：同一组 (connected, hostRoute, completed) 下，把它换成 true / false / null / undefined /
// 干脆不传，两个门禁函数的结果必须逐个相同。任何一格不同，说明它又偷偷回到了判定里。
test('modelsUsable 已退出判定：true / false / null / undefined / 不传，结果与门禁无关', () => {
  const routes: HostRoute[] = ['owner', 'guest', 'unknown']
  const variants: Array<boolean | null | undefined> = [true, false, null, undefined]
  for (const connected of [true, false, undefined]) {
    for (const hostRoute of routes) {
      for (const completed of [true, false, null, undefined]) {
        const base = { connected, hostRoute, completed }
        const openWant = gateOpen(base)
        const beforeWant = gateBeforeState(base)
        for (const modelsUsable of variants) {
          assert.equal(gateOpen({ ...base, modelsUsable }), openWant,
            `modelsUsable=${String(modelsUsable)} 改变了 gateOpen（connected=${String(connected)} hostRoute=${hostRoute} completed=${String(completed)}）`)
          assert.equal(gateBeforeState({ ...base, modelsUsable }), beforeWant,
            `modelsUsable=${String(modelsUsable)} 改变了 gateBeforeState（connected=${String(connected)} hostRoute=${hostRoute}）`)
        }
      }
    }
  }
  // 顺带把「不传」这一支的真值点住：不传 modelsUsable 时，连上 + 主人页 + 没走完照样开门
  assert.equal(gateOpen({ connected: true, hostRoute: 'owner', completed: false }), true)
})

test('没读到事实一律按「不满足」：undefined / null 不当作可用（models 除外，它不参与判定）', () => {
  assert.equal(gateOpen({ connected: true, hostRoute: 'owner', completed: null }), false, 'completed 还没读到 = 不满足')
  assert.equal(gateOpen({ connected: undefined, hostRoute: 'owner', completed: false }), false, '没连上 = 不满足')
  assert.equal(gateBeforeState({ connected: true, hostRoute: undefined }), true, '首帧 unknown 不该把门关掉')
  assert.equal(gateBeforeState({ connected: true, hostRoute: 'guest' }), false, '访客页连状态都不读')
  assert.equal(gateOpen({ connected: true, hostRoute: 'unknown', completed: false }), true, 'unknown 照常挂')
})

// ---------- ②b 起局前的顺序（用户实机反馈：「应该是先加入电脑，后面几步出现这个 spotlight」）----------

// 真实的顺序必须排得出来：① 加入这台电脑（= 已连上，有会话）→ ② 主界面稳定上屏 → ③ 才起局。
// ① 本来就是 gateOpen 的门（connected 只会在拿到会话、握手成功之后才成立，见 main.tsx 的
// FirstOpen / ReconnectGate 两个独占分支先 return）；② 以前没有，导致「刚连上那一帧」就 push 到设置页，
// 用户根本没看到主界面，观感就是导览凭空盖上来。gateStart 就是这条顺序的唯一判据。
// 「先过模型那道门」不在其中：ModelGate 是主界面自己的一层，导览要能先于它出现（否则新用户永远看不到引导）。
test('起局门 = 三道门 + 上屏稳定：没连上 / 访客 / 已完成 / 窗口没过，一个都不许起局；配没配模型不影响起局', () => {
  const ok = { connected: true, modelsUsable: true, hostRoute: 'owner' as HostRoute, completed: false, settled: true }
  assert.equal(gateStart(ok), true, '全满足才起局')
  assert.equal(gateStart({ ...ok, connected: false }), false, '还没加入这台电脑（没连上）不许起局')
  assert.equal(gateStart({ ...ok, connected: undefined }), false, '连接状态还没读到 = 不许起局')
  assert.equal(gateStart({ ...ok, hostRoute: 'guest' }), false, '访客页不许起局')
  assert.equal(gateStart({ ...ok, completed: true }), false, '已完成不再起局')
  assert.equal(gateStart({ ...ok, completed: null }), false, '状态还没读到 = 不许起局')
  assert.equal(gateStart({ ...ok, settled: false }), false, '主界面还没稳定上屏，不许起局')
  assert.equal(gateStart({ ...ok, settled: undefined }), false, '没给 settled 也不许（不许「不确定就起」）')
  // modelsUsable 退出了起局门：没配模型 / models.list 还没读到，都照样起局（这就是本次要的那个用户路径）
  assert.equal(gateStart({ ...ok, modelsUsable: false }), true, '没配模型也要起局：新装用户正是这个时候最需要引导')
  assert.equal(gateStart({ ...ok, modelsUsable: null }), true, 'models.list 还没读到不影响起局')
})

test('上屏稳定窗口：要真的等够 TOUR_SETTLE_MS，差 1 ms 都不算过；没就绪永远不算过', () => {
  assert.equal(settledEnough(null, 10_000), false, '还没就绪')
  assert.equal(settledEnough(undefined, 10_000), false, '没读到就绪时刻')
  assert.equal(settledEnough(1_000, 1_000 + TOUR_SETTLE_MS - 1), false, '差 1 ms 也不算过')
  assert.equal(settledEnough(1_000, 1_000 + TOUR_SETTLE_MS), true)
  // 掉线 → 重连：readyAt 换成新的时刻（组件里 effect 以 gateBeforeState 为依赖重跑），窗口从头算
  assert.equal(settledEnough(9_000, 9_000 + TOUR_SETTLE_MS - 1), false, '重连后窗口重新计时')
})

test('首次加入流程中间不许弹导览：连接只认 connected / local —— connecting / reconnecting / idle 都不算加入完成', () => {
  // 组件把 conn.state 折成一个布尔 `up` 交给门禁；这里是那份折叠的真值表（FirstRunGuide.tsx 的 up）。
  const up = (state: string) => state === 'connected' || state === 'local'
  for (const s of ['idle', 'connecting', 'reconnecting']) assert.equal(up(s), false, `${s} 不算加入完成，不许起局`)
  for (const s of ['connected', 'local']) assert.equal(up(s), true, `${s} 才是真的接上了这台 Familiar`)
  const ok = { connected: true, modelsUsable: true, hostRoute: 'owner' as HostRoute, completed: false, settled: true }
  assert.equal(gateStart({ ...ok, connected: up('connecting') }), false, '首次加入 / 重连中间那几帧不许弹')
})

// ---------- ②c 前台流程互斥仲裁器（P12：过去三次反复的起局补丁在这里收敛成唯一判据）----------
//
// 现场（判据 UI-06 的原始记录 ui06_seen=3 ui06_card_visible=1 first_gone_at=5005）：刚连上、还没配模型的人点
// 「安装推理引擎」，进度卡 252ms 就出现，5 秒后导览起局把路由推到 `#/settings?p=data-sources`，安装还在跑而进度卡
// 已经离开视野。抢视图的是**起局之后那次真实导航**，所以判据落在起局这一层（仲裁器的 engine_install）。
//
// 过去的形态是每撞一次补一个布尔（installing / layers / …）：补丁数量随弹窗数量线性涨，漏一个就是一次新的抢视图。
// 现在只有一个入口 isForegroundIdle(facts)，五类前台主流程（首屏引导 / 推理引擎安装 / 算力接受弹窗 / 换主机搬家 /
// 任意设置弹窗）任一在跑 → 起局一律挂起。加流程只往 FOREGROUND_FLOWS 加成员，不许再往判据里加字段。

test('仲裁器：五类前台主流程任一在跑就不空闲（枚举顺序即契约，报告与单测逐字对账）', () => {
  assert.deepEqual(FOREGROUND_FLOWS, ['first_open', 'engine_install', 'compute_accept', 'host_move', 'settings_dialog'])
  assert.equal(isForegroundIdle({}), true, '什么都没在跑 = 空闲')
  assert.equal(isForegroundIdle(undefined), true, '没给事实 = 空闲（读不到 ≠ 在跑，一次读失败不许把引导永远锁在门外）')
  assert.equal(isForegroundIdle(null), true)
  for (const k of FOREGROUND_FLOWS) {
    assert.deepEqual(foregroundBlockers({ [k]: true }), [k], `${k} 在跑就该被列出来`)
    assert.equal(isForegroundIdle({ [k]: true }), false, `${k} 在跑时不许判空闲`)
    assert.equal(isForegroundIdle({ [k]: false }), true, `${k} 明确不在跑 = 空闲`)
  }
  assert.deepEqual(foregroundBlockers({ settings_dialog: true, first_open: true }), ['first_open', 'settings_dialog'],
    '多个在跑时按枚举顺序列全（报告里一眼看出是谁挡的）')
})

test('起局门：五类前台流程任一在跑，一律不许起局', () => {
  const ok = { connected: true, hostRoute: 'owner' as HostRoute, completed: false, settled: true }
  assert.equal(gateStart(ok), true, '前提：全部空闲时该起局（②b 那张判定表不变）')
  for (const k of FOREGROUND_FLOWS) {
    assert.equal(gateStart({ ...ok, foreground: { [k]: true } }), false,
      `${k} 在跑时不许起局：起局后的导航会把它抢出视野`)
  }
  // 两道否决叠着也还是不起局（settled 没到 + 前台在跑）
  assert.equal(gateStart({ ...ok, settled: false, foreground: { engine_install: true } }), false)
})

test('安装那条腿：各阶段算「在跑」，装完之后重新求值就真的放行', () => {
  const ok = { connected: true, hostRoute: 'owner' as HostRoute, completed: false, settled: true }
  for (const stage of ['detect', 'plan', 'download', 'model', 'unit', 'wait'] as const) {
    const p = { state: 'running' as const, step: stage, text: '正在装', stage }
    assert.equal(installInFlight(p), true, `${stage} 阶段算「安装进行中」`)
    assert.equal(gateStart({ ...ok, foreground: { engine_install: installInFlight(p) } }), false,
      `${stage} 阶段不许起局：安装还在跑，起局后的导航会把进度卡带出视野`)
  }
  const ended: InstallProgress[] = [
    { state: 'done', step: 'wait', text: '推理引擎装好了，正在接上', stage: 'done', percent: 100 },
    { state: 'failed', step: 'cancelled', text: '已取消安装', fail_code: 'cancelled' }, // 取消也落在 failed
    { state: 'failed', step: 'download', text: '下载没完成', fail_code: 'network' },
    { state: 'idle', step: '', text: '' },                                            // 没装过 / 已经收干净
    { state: 'running', step: 'wait', text: '收尾', stage: 'done' },                   // 脚本走到 done 那一段
  ]
  for (const p of ended) {
    const engineInstall = installInFlight(p)
    assert.equal(engineInstall, false, `${JSON.stringify(p)} 不该算「安装进行中」`)
    assert.equal(gateStart({ ...ok, foreground: { engine_install: engineInstall } }), true,
      '安装一结束，同一组事实重新求值就要真的起局（不能挡过一次就再也不起）')
  }
  assert.equal(installInFlight(null), false, '还没读到安装进度 = 没在装（旧 Core 没有这条 RPC，行为与改动前一字不差）')
  assert.equal(installInFlight(undefined), false)
})

test('没有前台流程在跑时，起局判据与改动前完全一致（仲裁器只有否决，不参与正向判定）', () => {
  const routes: HostRoute[] = ['owner', 'guest', 'unknown']
  for (const connected of [true, false, undefined]) {
    for (const hostRoute of routes) {
      for (const completed of [true, false, null, undefined]) {
        for (const settled of [true, false, undefined]) {
          const base = { connected, hostRoute, completed, settled }
          const want = connected === true && hostRoute !== 'guest' && completed === false && settled === true
          const at = `${JSON.stringify(base)}`
          assert.equal(gateStart(base), want, `不传 foreground 时判据变了：${at}`)
          assert.equal(gateStart({ ...base, foreground: {} }), want, `空事实必须与不传等价：${at}`)
          assert.equal(gateStart({ ...base, foreground: { engine_install: false } }), want, `明确 false 也必须与不传等价：${at}`)
          assert.equal(gateStart({ ...base, foreground: { engine_install: true } }), false, `在跑是一次否决，没有例外：${at}`)
        }
      }
    }
  }
  // modelsUsable 仍然不参与（上一轮刚把它摘出去，这次别又加回来）
  const ok = { connected: true, hostRoute: 'owner' as HostRoute, completed: false, settled: true }
  for (const modelsUsable of [true, false, null, undefined]) {
    assert.equal(gateStart({ ...ok, modelsUsable, foreground: {} }), true, `modelsUsable=${String(modelsUsable)} 又参与起局判定了`)
  }
})

test('活体登记处：hold / release 计数（重叠不误放行），订阅只在「在不在跑」真的变了才通知', () => {
  resetForeground()
  const seen: string[] = []
  const off = subscribeForeground(() => seen.push(JSON.stringify(heldForeground())))
  try {
    assert.deepEqual(heldForeground(), {}, '起手什么都没有')
    const a = holdForeground('compute_accept')
    assert.deepEqual(heldForeground(), { compute_accept: true }, '算力弹窗一开就进仲裁器')
    assert.equal(isForegroundIdle(heldForeground()), false)
    const b = holdForeground('compute_accept')
    a()
    assert.deepEqual(heldForeground(), { compute_accept: true }, '两个弹窗重叠时先关一个不许放行')
    b(); b() // release 幂等：重复调用不会把计数弄成负数
    assert.deepEqual(heldForeground(), {}, '全关掉才回到空闲')
    assert.equal(isForegroundIdle(heldForeground()), true)
    assert.equal(seen.length, 2, `只在「在不在跑」真的变了才通知（实际通知了 ${seen.length} 次）`)
  } finally { off(); resetForeground() }
})

test('安装进度的真源是 models.engine_progress（进度卡读的同一条），规整复用 engineSetup.normalizeProgress', async () => {
  const calls: { method: string; params: unknown; ms?: number }[] = []
  const raw = { state: 'running', stage: 'download', percent: '130', done_gb: '20', total_gb: 10, text: '下载引擎和模型' }
  const client = {
    request: async <T,>(method: string, params?: Record<string, unknown>, ms?: number): Promise<T> => {
      calls.push({ method, params, ms })
      return raw as T
    },
  }
  const p = await readInstallProgress(client)
  assert.deepEqual(calls.map((c) => c.method), ['models.engine_progress'], '不另造安装状态：进度卡读哪条，这里就读哪条')
  assert.deepEqual(calls[0].params, {}, '纯读：一个参数都不带')
  assert.equal(p.state, 'running')
  assert.equal(p.stage, 'download')
  assert.equal(p.percent, 100, '规整走 engineSetup.normalizeProgress：130% 夹到 100，不在导览里另算一套')
  assert.equal(p.done_gb, 10, 'done > total 时按 total 封顶（同一份口径）')

  const seen: InstallProgress[] = []
  const stop = watchInstall(client, { onProgress: (x) => seen.push(x) })
  await new Promise((r) => setTimeout(r, 10))
  stop()
  assert.equal(seen.length, 1, '起手立刻读一拍：等 2.5s 的周期会错过 1.5s 的起局窗口')
  assert.equal(installInFlight(seen[0]), true)

  // 读失败：走 onFail，不冒充「读到了 idle」。调用方把 onFail 当「没在装」放行——
  // 旧 Core 没有这条 RPC / 非主人连接被 owner 拒时，如果算「在装」，3 步引导就永远起不来
  const bad = { request: async (): Promise<never> => { throw Object.assign(new Error('offline'), { code: 'offline' }) } }
  const none: InstallProgress[] = []
  let fails = 0
  const stop2 = watchInstall(bad, { onProgress: (x) => none.push(x), onFail: () => { fails++ } })
  await new Promise((r) => setTimeout(r, 10))
  stop2()
  assert.equal(none.length, 0, '读失败不许冒充「读到了」')
  assert.equal(fails, 1, '读失败要能看见（调用方据此放行，不能把引导永久锁在门外）')
})

// 时序上跑一遍本次回归的现场：安装跑着的整段时间里起局一直是假（所以没有那次导航），
// Core 一报装完，同一套订阅自己把起局翻真 —— 不需要重新挂载这一层，也不会「被挡过一次就再也不起」。
test('时序：安装跑着时起局一直为假，装完那一拍自己翻真（订阅到信号就重新求值）', async () => {
  const facts = { connected: true, hostRoute: 'owner' as HostRoute, completed: false, settled: true }
  let raw: Record<string, unknown> = { state: 'running', stage: 'download', percent: 40 }
  const client = { request: async <T,>(): Promise<T> => raw as T }
  let installing = false
  const stop = watchInstall(client, { onProgress: (p) => { installing = installInFlight(p) } }, 500)
  const gates: boolean[] = []
  const frame = () => { gates.push(gateStart({ ...facts, foreground: { engine_install: installing } })) }
  await new Promise((r) => setTimeout(r, 10)) // 第一拍是立刻发的，但它是个 promise：等它落回
  frame()
  assert.equal(installing, true, '第一拍就看见了「在装」（等一个周期会错过 1.5s 的起局窗口）')
  assert.equal(gateStart({ ...facts, foreground: { engine_install: installing } }), false, '起局被挡：进度卡还在跑')
  // 装的过程中每一帧都不许起局（V5 现场那 5005ms 就是其中一帧）
  raw = { state: 'running', stage: 'model', percent: 70 }
  await new Promise((r) => setTimeout(r, 600))
  frame()
  assert.equal(gates.every((g) => g === false), true, `安装跑着时有任何一帧放行：${JSON.stringify(gates)}`)
  // Core 报装完
  raw = { state: 'done', stage: 'done', percent: 100 }
  await new Promise((r) => setTimeout(r, 600))
  stop()
  frame()
  assert.equal(installing, false, '装完之后订阅把结论翻成「没在装」')
  assert.equal(gates[gates.length - 1], true, '装完那一拍就真的起局（同一个 effect 重新求值，不用重挂这一层）')
})

test('hostRouteOf 分类表：#/shared/<tok> 与公开预览判 guest，其余 owner，首帧空路由 unknown', () => {
  for (const p of ['shared/8f3a2b', 'shared/', 'shared', '#/shared/8f3a2b', '/shared/8f3a2b', '  shared/8f3a2b  ', 'inspiration-public', '#/inspiration-public']) {
    assert.equal(hostRouteOf(p), 'guest', `该判访客：${JSON.stringify(p)}`)
  }
  for (const p of ['chat', '#/chat', 'settings', 'settings?p=data-sources', 'goals', 'p/prj_1', 'sharedness', 'inspiration', 'admin']) {
    assert.equal(hostRouteOf(p), 'owner', `该判主人：${JSON.stringify(p)}`)
  }
  for (const p of ['', '/', '#/', '   ', null, undefined]) assert.equal(hostRouteOf(p as string), 'unknown', `首帧空路由：${JSON.stringify(p)}`)
})

// ---------- ③ 3 步的路由 / 锚点 / 进度 / 文案 / 按钮（CONTRACT §3.3 逐字）----------

test('3 步的路由、锚点、进度、卡片文案逐字（CONTRACT §3.3 + P13 卡片化）', () => {
  assert.deepEqual(TOUR_STEPS.map((s) => s.route), ['#/settings?p=data-sources', '#/goals?v=handoff', '#/chat'])
  assert.deepEqual(TOUR_STEPS.map((s) => s.page), ['settings', 'goals', 'chat'])
  assert.deepEqual(TOUR_STEPS.map((s) => s.q), [{ p: 'data-sources' }, { v: 'handoff' }, {}])
  assert.deepEqual(TOUR_STEPS.map((s) => s.anchor), ['ds-agents', 'goals-handoff', 'chat-aha'])
  assert.deepEqual(TOUR_STEPS.map((s) => s.progress), ['1/3', '2/3', '3/3'])
  assert.deepEqual(TOUR_STEPS.map((s) => s.body), [
    '常用 AI 工具的对话自动汇总',
    '上次停下的事会自动继续，需要确认时标「等你定」',
    '想查进度、改方向或派新任务，直接发消息',
  ])
  assert.deepEqual(TOUR_STEPS.map((s) => s.title), ['AI 工具会话', '没做完接着做', '直接说就行'])
  assert.deepEqual(TOUR_STEPS.map((s) => s.icon), ['feed', 'goal', 'chat'])
  for (const step of TOUR_STEPS) {
    assert.equal('points' in step, false)
    assert.doesNotMatch(step.title + step.body, /已经连上|按天|原文|点一下|示例|演示|仅用于展示|Sample|preview/i)
  }
})

// P13：卡片化就是「少字」——字数上限必须被单测卡住，否则下一次改文案会悄悄长回去
test('卡片化字数上限：标题 ≤8 字、说明 ≤25 字（每步都查）', () => {
  for (const s of TOUR_STEPS) {
    assert.ok(s.title.length <= TOUR_TITLE_MAX, `第 ${s.no} 步标题 ${s.title.length} 字 > ${TOUR_TITLE_MAX}：${s.title}`)
    assert.ok(s.title.length > 0, `第 ${s.no} 步没有标题`)
    assert.ok(s.body.length <= TOUR_BODY_MAX, `第 ${s.no} 步说明 ${s.body.length} 字 > ${TOUR_BODY_MAX}：${s.body}`)
    assert.ok(s.body.length > 0, `第 ${s.no} 步没有说明`)
  }
  // 旧的长段落正文（一句 40+ 字）不许回来
  const oldBodies = ['已经连上 Familiar 了。你在 Claude Code、Codex 这些 AI 工具里的对话，会自动汇总到这里。']
  for (const s of TOUR_STEPS) for (const old of oldBodies) assert.notEqual(s.body, old, '长段落正文又回来了')
})

test('按钮照表格：1/3 跳过｜下一步；2/3 上一步｜跳过｜下一步；3/3 上一步｜跳过｜开始使用', () => {
  assert.deepEqual(TOUR_STEPS[0].buttons, ['skip', 'next'])
  assert.deepEqual(TOUR_STEPS[1].buttons, ['back', 'skip', 'next'])
  assert.deepEqual(TOUR_STEPS[2].buttons, ['back', 'skip', 'start'])
  assert.equal(TOUR_STEPS[2].buttons.includes('start'), true, '只有第 3 步有「开始使用」')
  assert.equal(tourStepNo(1)?.id, 'data_sources')
  assert.equal(tourStepNo(4), null, '没有第 4 步')
  assert.equal(tourStepOf('goals')?.progress, '2/3')
})

// ---------- ④ 状态机：推进 / 收尾 / 扫码卡 ----------

test('推进与回退夹在 1..3 之间，走到第 3 步不再自己前进', () => {
  assert.deepEqual(initialTour, { phase: 'idle', at: 0, outcome: null, phoneDismissed: false })
  let r: TourRun = tourBegin()
  assert.equal(currentStep(r)?.id, 'data_sources')
  r = tourNext(r); assert.equal(currentStep(r)?.id, 'goals')
  r = tourNext(r); assert.equal(currentStep(r)?.id, 'chat')
  assert.equal(tourNext(r), r, '第 3 步之后 tourNext 不再前进（收尾只能走 tourFinish）')
  assert.equal(tourBack(r).at, 1, '上一步回第 2 步')
  assert.equal(tourBack(tourBack(tourBegin())).at, 0, '第 1 步之前夹住')
})

test('收尾：phase=done 立刻撤掉全部预制态（demoAt 全 false），currentStep 为 null', () => {
  for (const outcome of ['used', 'skipped'] as const) {
    const done = tourFinish(tourNext(tourNext(tourBegin())), outcome)
    assert.equal(done.phase, 'done')
    assert.equal(done.outcome, outcome)
    assert.equal(currentStep(done), null, '收尾后没有「当前那一步」')
    for (const id of GUIDE_STEPS) assert.equal(demoAt(done, id), false, `收尾后 ${id} 不该再渲染预制数据`)
  }
})

test('预制态只在 running 的那一页存在：demoAt 只对当前步为真', () => {
  const r = tourNext(tourBegin()) // 第 2 步
  assert.deepEqual(GUIDE_STEPS.map((id) => demoAt(r, id)), [false, true, false])
  assert.equal(demoAt(initialTour, 'data_sources'), false, '还没开始就没有预制态')
})

test('扫码卡：只有「开始使用」正常走完 + 桌面端 + 还没绑手机 + 没点掉过才出现', () => {
  const used = tourFinish(tourNext(tourNext(tourBegin())), 'used')
  const skipped = tourFinish(tourNext(tourNext(tourBegin())), 'skipped')
  assert.equal(phoneCardWanted(used, { desktop: true, hasPhone: false }), true)
  assert.equal(phoneCardWanted(skipped, { desktop: true, hasPhone: false }), false, '跳过不弹')
  assert.equal(phoneCardWanted(used, { desktop: false, hasPhone: false }), false, '手机上不弹')
  assert.equal(phoneCardWanted(used, { desktop: true, hasPhone: true }), false, '已经有手机就不弹')
  assert.equal(phoneCardWanted(used, { desktop: true, hasPhone: false }) && phoneCardWanted(dismissPhoneCard(used), { desktop: true, hasPhone: false }), false, '点掉之后不再出现')
  assert.equal(phoneCardWanted(tourBegin(), { desktop: true, hasPhone: false }), false, '还没收尾就不弹')
})

test('单例订阅：页面订阅得到每一步与收尾（useTour 的 getSnapshot 就是 tourState）', () => {
  const seen: number[] = []
  const off = subscribeTour(() => seen.push(tourState().at))
  beginTour()
  assert.equal(seen.length, 1, 'beginTour 通知一次')
  backTour()
  assert.equal(tourState().at, 0)
  off()
  const n = seen.length
  beginTour()
  assert.equal(seen.length, n, '退订之后不再通知')
})

// ---------- ⑤ RPC 参数 / 旧 Core / 首读失败 / 重连补读 / 重新看一遍 ----------

const err = (code: string) => Object.assign(new Error(code), { code })

function mockCore(opts: { failFirst?: unknown; failAlways?: unknown; completed?: boolean } = {}) {
  const state: OnboardingState = { version: ONBOARDING_VERSION, answered: [], completed: opts.completed ?? false, completed_at: null }
  const calls: { method: string; params: unknown }[] = []
  const conn: Array<(c: { state: string }) => void> = []
  let failFirst = opts.failFirst
  const client = {
    calls,
    get completed() { return state.completed === true },
    onState(l: (c: { state: string }) => void) { conn.push(l); l({ state: 'connected' }); return () => { const i = conn.indexOf(l); if (i >= 0) conn.splice(i, 1) } },
    reconnect() { for (const l of [...conn]) l({ state: 'reconnecting' }); for (const l of [...conn]) l({ state: 'connected' }) },
    async request<T>(method: string, params?: unknown): Promise<T> {
      calls.push({ method, params })
      if (method === 'onboarding.state') {
        if (opts.failAlways) throw opts.failAlways
        if (failFirst) { const e = failFirst; failFirst = undefined; throw e }
        return { ...state } as T
      }
      if (method === 'onboarding.complete') {
        if (!state.completed) { state.completed = true; state.completed_at = '2026-12-15T02:00:00Z' }
        return { ...state } as T
      }
      if (method === 'onboarding.reopen') {
        if (state.completed) { state.completed = false; state.completed_at = null }
        return { ...state } as T
      }
      throw Object.assign(new Error('unknown_method'), { code: 'unknown_method' })
    },
  }
  return client
}
const reads = (c: { calls: { method: string }[] }) => c.calls.filter((x) => x.method === 'onboarding.state').length

test('RPC 参数照契约：state 读带 version:2、complete 只带 version、reopen 有副作用（不在幂等白名单）', () => {
  assert.deepEqual(stateParams(), { version: 2 })
  assert.deepEqual(completeParams(), { version: 2 })
})

test('收尾只写一条 onboarding.complete，状态机自己不写任何演示数据', async () => {
  const core = mockCore()
  const done = await completeOnboarding(core)
  assert.equal(core.completed, true)
  assert.equal(done.completed, true)
  assert.deepEqual(core.calls.map((c) => c.method), ['onboarding.complete'], '只有这一条写')
})

test('旧 Core 没有 onboarding.*：安静退出（off），不是错误', () => {
  for (const code of ['unknown_method', 'method_not_found', 'not_implemented', 'not_supported']) assert.equal(readOutcome(err(code)), 'off')
  assert.equal(readOutcome(err('module_disabled')), 'off', '功能模块关掉时静默收起，不弹错误条')
  for (const code of ['timeout', 'offline', 'internal', '']) assert.equal(readOutcome(err(code)), 'retry')
  assert.equal(noOnboarding(null), false)
})

test('版本容错（合流前的过渡保护）：Core 还是 v1 时静默不挂，不白屏、不弹错', () => {
  // ① Core 直接回 bad_request（不认识 version:2）：按「这一端这次不出导览」处理，不是要重试的错误
  assert.equal(readOutcome(err('bad_request')), 'off', 'bad_request 静默（onboarding.state 是纯读，只会因为版本对不上被拒）')
  // ② Core 回了 v1 的投影：不把四屏当三步渲染
  assert.equal(versionOk({ version: 1, completed: false }), false, 'v1 投影不认')
  assert.equal(versionOk({ version: 2, completed: false }), true)
  assert.equal(versionOk({ completed: false }), true, '老投影里没有 version 字段时容忍')
  assert.equal(versionOk(null), false, '还没读到就是没有')
  assert.equal(versionOk(undefined), false)
})

test('首读失败分类 + 重连后自动补读一次（不变成轮询）', async () => {
  const core = mockCore({ failFirst: err('timeout') })
  const seen: OnboardingState[] = []
  const fails: string[] = []
  let offs = 0
  const stop = watchGuideState(core, { onState: (s) => seen.push(s), onOff: () => { offs++ }, onFail: (e) => fails.push((e as { code?: string }).code ?? '') })
  await new Promise((r) => setTimeout(r, 10))
  assert.deepEqual(fails, ['timeout'], '读失败要看得见')
  assert.equal(offs, 0, '不是旧 Core，不许安静退出')
  core.reconnect()
  await new Promise((r) => setTimeout(r, 10))
  assert.equal(reads(core), 2, '重连后补读一次')
  assert.equal(seen.length, 1)
  core.reconnect()
  await new Promise((r) => setTimeout(r, 10))
  assert.equal(reads(core), 2, '只补一次')
  stop()

  const old = mockCore({ failAlways: err('unknown_method') })
  let off2 = 0
  const stop2 = watchGuideState(old, { onState: () => {}, onOff: () => { off2++ }, onFail: () => {} })
  await new Promise((r) => setTimeout(r, 10))
  assert.equal(off2, 1, '旧 Core：安静收起')
  old.reconnect()
  await new Promise((r) => setTimeout(r, 10))
  assert.equal(reads(old), 1, '安静退出后不再读')
  stop2()

  const disabled = mockCore({ failAlways: err('module_disabled') })
  let off3 = 0, fail3 = 0
  const stop3 = watchGuideState(disabled, { onState: () => {}, onOff: () => { off3++ }, onFail: () => { fail3++ } })
  await new Promise((r) => setTimeout(r, 10))
  assert.deepEqual([off3, fail3], [1, 0], 'module_disabled 静默退出，不报错')
  assert.equal(reads(disabled), 1)
  stop3()
})

test('是否还该出现：completed=false 才出；「重新看一遍」时忽略 completed', () => {
  assert.equal(guideWanted({ version: 2, completed: false }), true)
  assert.equal(guideWanted({ version: 2, completed: true }), false)
  assert.equal(guideWanted(null), false, '还没读到就不出')
  assert.equal(guideWanted({ version: 2, completed: true }, true), true, '点重看时照旧出（忽略 completed）')
})

test('「重新看一遍」：本地重播标记 + 订阅通知 + 走完清掉；有 Core 时先走真契约 onboarding.reopen', async () => {
  let hits = 0
  const off = subscribeGuideReplay(() => { hits++ })
  assert.equal(guideReplayPending(), false)
  await requestGuideReplay()
  assert.equal(guideReplayPending(), true, '没有 Core 也不该没反应')
  assert.equal(hits, 1, '覆盖层订阅得到通知')
  clearGuideReplay()
  assert.equal(guideReplayPending(), false)

  const core = mockCore({ completed: true })
  const viaCore = await requestGuideReplay(core)
  assert.equal(viaCore, true, 'Core 把 completed 置回 false')
  assert.equal(core.completed, false)
  assert.deepEqual(core.calls.map((c) => c.method), ['onboarding.reopen'])
  off()
  clearGuideReplay()
})

test('读一次状态是纯读：只有 onboarding.state 一条，不写', async () => {
  const core = mockCore()
  const s = await readState(core)
  assert.equal(s.completed, false)
  assert.deepEqual(core.calls.map((c) => c.method), ['onboarding.state'])
  assert.deepEqual(core.calls[0].params, { version: 2 })
})

test('useTour 与 tourState 是同一份快照（页面订阅的就是导览状态本身，没有第二套状态机）', () => {
  assert.equal(typeof useTour, 'function')
  assert.equal(tourState(), initialTour)
  beginTour()
  assert.equal(tourState().phase, 'running')
})
