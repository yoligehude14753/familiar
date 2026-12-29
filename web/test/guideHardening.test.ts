// 干什么：导览的加固证据（guide-audit 的 G2 / ⑨ ⑩，v2 语义）：
//   ① G2 首读失败分类：只有 unknown_method（旧 Core）安静；module_disabled / 断线 / 超时 / 5xx 一律 onFail + 重连后自动重试一次（只一次）；
//   ② 读是纯读：onboarding.state 只有那一条请求，带 version:2（端上不写演示数据）；
//   ③ 幂等写与白名单：onboarding.state 登记在 lib/net 的 RESEND_SAFE；onboarding.reopen 有副作用，**不在**白名单；
//   ④ ⑨ 重新看一遍：设置页入口 → 本地重播标记 → 覆盖层订阅到；走完清掉不会无限重放；
//   ⑤ ⑩ 重新看一遍走真契约 onboarding.reopen：completed 由 Core 归 false、answered 一条不少；旧 Core 回 unknown_method 时本地降级并 warn 一次；
//      1 s 内的连点合并成一次。
// 怎么跑（web 下）：bash test/run_all.sh guideHardening
// 需要：web/node_modules；不连 Core（mock client 按 proto/CONTRACT.md 的语义实现 onboarding.state / complete / reopen）。
import './env-stub'
import { test, beforeEach } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import {
  ONBOARDING_VERSION, clearGuideReplay, completeOnboarding, completeParams, guideReplayPending, readOutcome, readState, requestGuideReplay,
  resetGuideReopen, subscribeGuideReplay, watchGuideState, type OnboardingState,
} from '../src/lib/onboarding'
import { setModuleTable } from '../src/lib/modules'
import { resendSafe } from '../src/lib/net'

type Call = { method: string; params: any }

/** 按 guide-contract §1 实现的假 Core：读纯、写幂等、complete / reopen 幂等；顺带记下每次调用 */
function mockCore(opts: { failFirst?: unknown; failAlways?: unknown; noReopen?: boolean } = {}) {
  const state: OnboardingState = { version: ONBOARDING_VERSION, answered: [], completed: false, completed_at: null }
  const calls: Call[] = []
  let events = 0
  const conn: Array<(c: { state: string }) => void> = []
  let failFirst = opts.failFirst
  const client = {
    calls,
    get events() { return events },
    get completed() { return state.completed === true },
    get answered() { return [...(state.answered ?? [])] },
    onState(l: (c: { state: string }) => void) {
      conn.push(l); l({ state: 'connected' })
      return () => { const i = conn.indexOf(l); if (i >= 0) conn.splice(i, 1) }
    },
    reconnect() { for (const l of [...conn]) l({ state: 'reconnecting' }); for (const l of [...conn]) l({ state: 'connected' }) },
    async request<T>(method: string, params?: any): Promise<T> {
      calls.push({ method, params })
      if (method === 'onboarding.state') {
        if (opts.failAlways) throw opts.failAlways
        if (failFirst) { const e = failFirst; failFirst = undefined; throw e }
        const p = params ?? {}
        const step = p.answer
        if (step !== undefined) {
          assert.ok(['data_sources', 'goals'].includes(step), `v2 只答这两步：${step}`) // chat 不写 answered
          const has = (state.answered ?? []).includes(step)
          if (!has) { state.answered = [...(state.answered ?? []), step]; events++ }
        }
        return { ...state } as T
      }
      if (method === 'onboarding.complete') {
        if (!state.completed) { state.completed = true; state.completed_at = '2026-12-15T02:00:00Z'; events++ }
        return { ...state } as T
      }
      if (method === 'onboarding.reopen') {
        if (opts.noReopen) throw Object.assign(new Error('unknown_method'), { code: 'unknown_method' })
        if (state.completed) { state.completed = false; state.completed_at = null; events++ }
        return { ...state } as T
      }
      throw Object.assign(new Error('unknown_method'), { code: 'unknown_method' })
    },
  }
  return client
}

const err = (code: string) => Object.assign(new Error(code), { code })
const reads = (c: { calls: Call[] }) => c.calls.filter((x) => x.method === 'onboarding.state').length

/** 抓 console.warn：返回收集数组 + 还原函数（降级路径必须留痕，且只留一次） */
function captureWarn(): { lines: string[]; restore: () => void } {
  const lines: string[] = []
  const old = console.warn
  console.warn = (...a: unknown[]) => { lines.push(a.map((x) => String(x)).join(' ')) }
  return { lines, restore: () => { console.warn = old } }
}

beforeEach(() => {
  clearGuideReplay()
  resetGuideReopen()
  setModuleTable({ onboarding: { enabled: true } })
})

// ── ① G2：首读失败分类 + 重连后自动重试一次 ──────────────────────────────

test('G2 分类：只有「旧 Core 没有这个方法」算安静退出，其余都要看得见', () => {
  for (const code of ['unknown_method', 'method_not_found', 'not_implemented', 'not_supported']) assert.equal(readOutcome(err(code)), 'off', `${code} 应该安静（旧 Core）`)
  for (const code of ['module_disabled', 'timeout', 'overloaded', 'too_large', 'internal', 'offline', 'bad_gateway', '']) assert.equal(readOutcome(err(code)), 'retry', `${code || '(无 code)'} 必须走重试`)
  assert.equal(readOutcome(new TypeError('Failed to fetch')), 'retry', '断网的 TypeError 也要重试')
  assert.equal(readOutcome(null), 'retry')
})

test('G2 旧 Core：unknown_method 安静退出，不上屏、不重试', async () => {
  const core = mockCore({ failAlways: err('unknown_method') })
  let offs = 0, fails = 0, states = 0
  const stop = watchGuideState(core, { onState: () => { states++ }, onOff: () => { offs++ }, onFail: () => { fails++ } })
  await new Promise((r) => setTimeout(r, 10))
  assert.deepEqual([offs, fails, states], [1, 0, 0], '旧 Core：安静收起，既不上屏也不重试')
  core.reconnect()
  await new Promise((r) => setTimeout(r, 10))
  assert.equal(reads(core), 1, '安静退出之后不再读第二次')
  stop()
})

test('G2 module_disabled：上屏提示，并且重连成功后自动重试一次', async () => {
  const core = mockCore({ failFirst: err('module_disabled') })
  const seen: OnboardingState[] = []
  let offs = 0
  const fails: string[] = []
  const stop = watchGuideState(core, { onState: (s) => seen.push(s), onOff: () => { offs++ }, onFail: (e) => fails.push((e as { code?: string }).code ?? '') })
  await new Promise((r) => setTimeout(r, 10))
  assert.deepEqual(fails, ['module_disabled'], '1) 失败要有回调（调用方据此 warn + 上屏一行小字）')
  assert.equal(offs, 0, 'module_disabled 不是「旧 Core」，不许当安静退出')
  assert.equal(seen.length, 0)
  core.reconnect()
  await new Promise((r) => setTimeout(r, 10))
  assert.equal(reads(core), 2, '重连后补读一次')
  assert.equal(seen.length, 1, '补读成功就把投影交给界面')
  stop()
})

test('G2 断网 / 超时同样是「可重试」，且一次会话最多补一次（不变成轮询）', async () => {
  const core = mockCore({ failAlways: err('timeout') })
  const fails: string[] = []
  const stop = watchGuideState(core, { onState: () => {}, onOff: () => {}, onFail: (e) => fails.push((e as { code?: string }).code ?? '') })
  await new Promise((r) => setTimeout(r, 10))
  core.reconnect(); await new Promise((r) => setTimeout(r, 10))
  core.reconnect(); await new Promise((r) => setTimeout(r, 10))
  assert.equal(fails.length, 2, '两次失败各报一次（用户看得见）')
  assert.equal(reads(core), 2, '首读 + 重连补读一次 = 2，第二次重连不再补')
  stop()
})

// ── ② 读是纯读：只有那一条请求，且带 version:2 ────────────────────────

test('读一次状态只有 onboarding.state 一条，参数 {version:2}（端上不写演示数据）', async () => {
  const core = mockCore()
  const s = await readState(core)
  assert.equal(s.completed, false)
  assert.deepEqual(core.calls.map((c) => c.method), ['onboarding.state'])
  assert.deepEqual(core.calls[0].params, { version: 2 })
  assert.deepEqual(core.answered, [], '读不写 answered')
})

test('收尾只写 onboarding.complete：重复调不报错、不发第二个事件（幂等）', async () => {
  const core = mockCore()
  await completeOnboarding(core)
  await completeOnboarding(core)
  assert.equal(core.completed, true)
  assert.equal(core.events, 1, '只发一个 onboarding.updated')
  assert.deepEqual(core.calls.map((c) => c.method), ['onboarding.complete', 'onboarding.complete'])
  assert.deepEqual(completeParams(), { version: 2 })
})

// ── ③ 白名单 ────────────────────────────────────────────────────────

test('onboarding.state 在幂等白名单里；onboarding.reopen 有副作用，不许补发', () => {
  assert.ok(resendSafe('onboarding.state'), '同屏重复写幂等，断线换路允许补发一次')
  assert.ok(!resendSafe('onboarding.reopen'), 'onboarding.reopen 会写 completed_at：换路补发就是重复写')
  const net = readFileSync('src/lib/net.ts', 'utf8')
  assert.ok(/'onboarding\.state'/.test(net), '网络层的白名单里登记了 onboarding.state')
  assert.ok(!/RESEND_SAFE = new Set\(\[[^\]]*'onboarding\.reopen'/.test(net), 'lib/net 的 RESEND_SAFE 里没有 reopen')
})

// ── ④ ⑨ 重新看一遍（端上那一步）─────────────────────────────────────

test('⑨ 重看请求：设置页写一次、覆盖层订阅到、走完就清掉（不会无限重放）', async () => {
  let hits = 0
  const off = subscribeGuideReplay(() => { hits++ })
  assert.equal(guideReplayPending(), false)
  await requestGuideReplay()
  assert.equal(guideReplayPending(), true, '请求存住了（重开也还在）')
  assert.equal(hits, 1, '覆盖层订阅得到通知，立刻重新打开')
  clearGuideReplay()
  assert.equal(guideReplayPending(), false, '走完 / 清掉之后不再重放')
  assert.equal(hits, 2)
  off()
  await requestGuideReplay()
  assert.equal(hits, 2, '退订之后不再打扰')
  clearGuideReplay()
})

// ── ⑤ ⑩ 重新看一遍走真契约：onboarding.reopen ───────────────────────────

test('⑩ 重看走真契约：先调 onboarding.reopen，completed 由 Core 归 false、answered 一条不少', async () => {
  const core = mockCore()
  assert.equal(await requestGuideReplay(core), true, 'Core 把 completed 置回 false')
  const reread = await readState(core)
  assert.equal(reread.completed, false)
  assert.equal(reread.completed_at, null)
  assert.deepEqual(reread.answered, [])
  const sent = core.calls.filter((c) => c.method === 'onboarding.reopen')
  assert.equal(sent.length, 1, '真发了 onboarding.reopen')
  assert.deepEqual(sent[0].params, { version: 2 }, '参数照契约 {version:2}')
})

test('⑩ 旧 Core 没有 onboarding.reopen：保留本地降级，warn 只打一次', async () => {
  const core = mockCore({ noReopen: true })
  await completeOnboarding(core)
  const w = captureWarn()
  try {
    const viaCore = await requestGuideReplay(core)
    assert.equal(viaCore, false, '旧 Core：走端上本地降级')
    assert.equal(guideReplayPending(), true, '本地重播照旧生效（用户点了按钮不能没反应）')
    assert.equal(core.completed, true, '旧 Core 的状态没被改')
    assert.equal(w.lines.filter((l) => l.includes('onboarding.reopen')).length, 1, '降级要看得见：warn 一次')
    await new Promise((r) => setTimeout(r, 1_100))
    await requestGuideReplay(core)
    assert.equal(w.lines.filter((l) => l.includes('onboarding.reopen')).length, 1, 'warn 只打一次')
    assert.equal(guideReplayPending(), true, '两次都仍然落在本地重播上')
  } finally { w.restore() }
})

test('⑩ 幂等：连点两次只发一次 onboarding.reopen（1 s 内合并）', async () => {
  const core = mockCore()
  await completeOnboarding(core)
  const [a, b] = await Promise.all([requestGuideReplay(core), requestGuideReplay(core)])
  assert.equal(a, true)
  assert.equal(b, true, '第二次复用第一次那次请求（不并发写两遍）')
  assert.equal(core.calls.filter((c) => c.method === 'onboarding.reopen').length, 1, '连点两次只发一次')
  await requestGuideReplay(core)
  assert.equal(core.calls.filter((c) => c.method === 'onboarding.reopen').length, 1, '1 s 内的重复点击被合并掉')
  assert.equal(core.completed, false)
  await completeOnboarding(core)
  clearGuideReplay()
  assert.equal(await requestGuideReplay(core), true, '本轮结束后立即重看也要让其他设备收到重播')
  assert.equal(core.calls.filter((c) => c.method === 'onboarding.reopen').length, 2)
})

// ── 接线守卫：上面这些真的被组件 / 设置页用到（不是只在测试里成立） ────────

test('关闭引导后不请求重播，也不留下等下次开启才触发的本地标记', async () => {
  const core = mockCore()
  setModuleTable({ onboarding: { enabled: false } })
  assert.equal(await requestGuideReplay(core), false)
  assert.deepEqual(core.calls, [])
  assert.equal(guideReplayPending(), false)
  assert.equal(readOutcome(err('module_disabled')), 'off')
})

test('开启时重播被拒绝，连续点击也不能变成本地成功', async () => {
  const core = { request: async () => { throw err('module_disabled') } }
  for (let i = 0; i < 2; i++) {
    await assert.rejects(requestGuideReplay(core), { code: 'module_disabled' })
    assert.equal(guideReplayPending(), false)
  }
})

test('接线：首读失败可见、能重试，关于页只在模块开启时显示重播', () => {
  const guide = readFileSync('src/components/FirstRunGuide.tsx', 'utf8')
  assert.ok(guide.includes('watchGuideState'), '首读走带分类与重连重试的读（G2）')
  assert.ok(guide.includes('role="status"') && guide.includes('frg-retry'), '读失败上屏一条不打扰的提示')
  assert.ok(guide.includes('setBad(true)') && guide.includes("t('重试')") && guide.includes('setAttempt(n => n + 1)'))
  assert.ok(guide.includes("useModule('onboarding')"), 'onboarding 模块关掉时整层不出')
  assert.ok(guide.includes('clearGuideReplay'), '⑨ 走完清掉重播标记')
  const lib = readFileSync('src/lib/onboarding.ts', 'utf8')
  assert.ok(lib.includes("'onboarding.state'") && lib.includes("'onboarding.complete'"), 'RPC 名字照契约')
  assert.ok(lib.includes("'onboarding.reopen'"), '真契约的方法名照 proto/methods.json')
  const settings = readFileSync('src/pages/Settings.tsx', 'utf8')
  assert.ok(settings.includes('requestGuideReplay(c)'), '⑨ 设置里能主动「重新看一遍引导」，且把 Core client 传进去')
  assert.ok(settings.includes('重新看一遍引导'))
  assert.ok(settings.includes("const onboardingOn = useModule('onboarding')") && settings.includes('{onboardingOn && <button'))
  assert.ok(!settings.includes('引导会在主界面上再出现一次'))
  assert.ok(!readFileSync('test/firstRunGuide_e2e.mjs', 'utf8').includes('frame.modules'))
})
