// 干什么：导览的预制演示数据（src/lib/tourPreview.ts；计划 §三 WP-3 那张表）：
//   ① 数字与标点逐字：1,280 / 690 / 310 / 240、2026-06 / 2026-08 / 2026-10 / 2026-09、更新于 刚刚 / 3 分钟前 / 12 分钟前 / 今天 09:20；
//      第 2 步 3 行目标的状态与「从 {tool} 发现 · {project} · {月日}」；第 3 步 5 段气泡（含 3 条编号事项）；
//   ② 字段与真实组件一致：Source 行能直接喂给 DataSources 的 SourceRow，Goal 行的 LoopMark / handoffLine 走真实格式化函数；
//   ③ 零写入：这个模块没有 client、没有 RPC、没有副作用；把 Core client mock 成「一调就炸」的桩，
//      跑完导览（门禁 → 三步 → 收尾）也只出现 onboarding.complete 那一条写，且预制数据的读取一次都不碰 client。
// 怎么跑（web 下）：bash test/run_all.sh tourPreview
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import {
  TOUR_CHAT_PLACEHOLDER, TOUR_CHAT_REPLY, TOUR_CHAT_USER, TOUR_GOALS, TOUR_GOALS_HEAD, TOUR_PHONE_ACTION, TOUR_PHONE_BODY, TOUR_PHONE_DISMISS,
  TOUR_PHONE_TITLE, TOUR_SAMPLE, TOUR_SOURCE_GROUP, TOUR_SOURCES, tourGoalMark, tourGoalMeta, tourSource, tourUpdatedLine,
} from '../src/lib/tourPreview'
import { completeOnboarding, gateOpen, tourBegin, tourFinish, tourNext, type TourRun } from '../src/lib/onboarding'
import { finishedText, loopLine, loopOn, waitingYou } from '../src/lib/goalLoop'
import { groupSources } from '../src/lib/sources'

// ---------- ① 第 1 步：4 行数据源逐字 ----------

test('第 1 步 4 行：名称 / 「已读 N 个会话，最早到 YYYY-MM」/ 更新于 / 开关全开', () => {
  assert.equal(TOUR_SOURCES.length, 4)
  assert.deepEqual(TOUR_SOURCES.map((r) => r.title), ['Claude Code 会话', 'DSH 会话', 'Antigravity 会话', 'Codex 会话'])
  assert.deepEqual(TOUR_SOURCES.map((r) => r.progress_text), [
    '已读 1,280 个会话，最早到 2026-06',
    '已读 690 个会话，最早到 2026-08',
    '已读 310 个会话，最早到 2026-10',
    '已读 240 个会话，最早到 2026-09',
  ])
  assert.deepEqual(TOUR_SOURCES.map((r) => tourUpdatedLine(r)), [
    '更新于 刚刚',
    '更新于 3 分钟前',
    '更新于 12 分钟前',
    '更新于 今天 09:20',
  ])
  assert.deepEqual(TOUR_SOURCES.map((r) => r.read_enabled), [true, true, true, true], '四行开关都是「开」')
  // 组名不许在导览里另抄一份：它就是数据源页的那一份（lib/sources.ts 的 PLATFORMS），两边按同一个 key 取同一个词
  assert.equal(TOUR_SOURCE_GROUP, groupSources([{ platform: 'core' }])[0].label, '分组标题照 lib/sources.ts 的原生平台分组')
  assert.equal(TOUR_SOURCE_GROUP, '这台电脑上的 Familiar', '术语表口径：要分清机器时写「这台电脑上的 Familiar」')
  assert.ok(!TOUR_SOURCE_GROUP.includes('主机'), '用户实机反馈点名的那句「Familiar 主机」不许再出现')
})

test('字段与真实 SourceRow 一致：platform=core（落「这台电脑上的 Familiar」组）、progress_text 原样、没有 last_synced_at', () => {
  for (const row of TOUR_SOURCES) {
    const s = tourSource(row)
    assert.equal(s.platform, 'core', '分组靠 platform')
    assert.equal(s.progress_text, row.progress_text, '进度直接用 Core 的 progress_text 字段')
    assert.equal(s.last_synced_at, null, '演示行不编时间戳（「更新于 …」用字面量）')
    assert.equal(s.permission, 'not_required', '不会落到「还没有授权」那一支')
    assert.equal(s.state, 'idle', '也不会落到「这台设备上没有」那一支')
    assert.equal(typeof s.label, 'string')
  }
})

// ---------- ② 第 2 步：3 行目标逐字 ----------

test('第 2 步 3 行：标题 / LoopMark（正在做… · 等你定）/ 「从 {tool} 发现 · {project} · {月日}」', () => {
  assert.deepEqual(TOUR_GOALS.map((g) => g.title), ['像素肉鸽数值与存档', '春节关西 6 天行程', '美股定投仓位复盘'])
  assert.deepEqual(TOUR_GOALS.map((g) => tourGoalMark(g.loop)), ['正在做…', '等你定', '正在做…'])
  assert.deepEqual(TOUR_GOALS.map((g) => tourGoalMeta(g.handoff)), [
    '从 Claude Code 发现 · pixel-rogue · 11月28日',
    '从 Antigravity 发现 · kansai-trip · 12月2日',
    '从 DSH 发现 · portfolio-2026 · 11月19日',
  ])
  assert.equal(TOUR_GOALS_HEAD, '从别的 AI 工具发现的', '顶栏照目标页的原生分组名')
})

test('第 2 步的状态字走真实判据：1/3 行 loopLine(running)=正在做…；第 2 行 waitingYou（已停下、等你定）', () => {
  const [pixel, kansai, portfolio] = TOUR_GOALS
  for (const g of [pixel, portfolio]) {
    assert.equal(loopOn(g.loop), true, '开着的持续推进')
    assert.equal(loopLine(g.loop), '正在做…', 'LoopMark 用的就是这一句')
    assert.equal(waitingYou(g.loop), false)
    assert.equal(tourGoalMark(g.loop), '正在做…')
  }
  // 「等你定」= 已停下、把最后一步交回给你的那种状态：LoopMark 走 waitingYou，详情 / 总览里由 finishedText 说同一句话
  assert.equal(waitingYou(kansai.loop), true)
  assert.equal(kansai.loop.display?.finish, 'last_step_waiting')
  assert.equal(finishedText(kansai.loop), '等你定')
  assert.equal(tourGoalMark(kansai.loop), '等你定')
})

// ---------- ③ 第 3 步：5 段气泡逐字 ----------

test('第 3 步：用户气泡 + 5 段 Familiar 气泡（含 3 条编号事项与「不限额」那一句）', () => {
  assert.equal(TOUR_CHAT_USER, '帮我整理一下我最近没做完的想法')
  assert.equal(TOUR_CHAT_REPLY.length, 5)
  assert.equal(TOUR_CHAT_REPLY[0], '翻了你在 Claude Code、Antigravity、Codex 和 DSH 里的记录，有 3 件之前停下的事，我已经在后台接着做了：')
  assert.equal(TOUR_CHAT_REPLY[1], '1. 春节关西 6 天行程（Antigravity · 12月2日）：按地铁换乘和退改政策挑好了 3 家酒店，行程表也排完了，放着等你确认。')
  assert.equal(TOUR_CHAT_REPLY[2], '2. 像素肉鸽数值与存档（Claude Code · 11月28日）：后台正在跑第 11 轮数值模拟和存档测试，跑完把对比表发你。')
  assert.equal(TOUR_CHAT_REPLY[3], '3. 美股定投仓位复盘（DSH · 11月19日）：后台正在拉近 3 年回测数据，做完整理成年度调仓记录。')
  assert.equal(TOUR_CHAT_REPLY[4], '这台电脑的额度不设上限，这三件会一直推完；有哪件想先看或改方向，直接说就行。')
  assert.equal(TOUR_CHAT_PLACEHOLDER, '消息', '演示态输入框仍用真实组件的占位文字')
  assert.deepEqual(TOUR_CHAT_REPLY.filter((x) => /^[123]\. /.test(x)).length, 3, '恰好 3 条编号事项')
})

// ---------- ④ 轻标与扫码卡文案 ----------

test('轻标「示例」（en 是 Sample）与收尾轻卡的标题 / 正文 / 按钮逐字', () => {
  assert.equal(TOUR_SAMPLE, '示例')
  assert.equal(TOUR_PHONE_TITLE, '把 Familiar 装到手机上')
  assert.equal(TOUR_PHONE_BODY, '扫码连上这台 Agent Computer，出门也能接着聊。')
  assert.equal(TOUR_PHONE_ACTION, '扫码装到手机')
  assert.equal(TOUR_PHONE_DISMISS, '不用了')
})

test('同一份数据反复读都一样（纯常量 + 纯函数，没有时间 / 随机 / 网络）', () => {
  assert.deepEqual(TOUR_SOURCES.map((r) => [r.title, r.progress_text, tourUpdatedLine(r)]), TOUR_SOURCES.map((r) => [r.title, r.progress_text, tourUpdatedLine(r)]))
  assert.deepEqual(TOUR_GOALS.map((g) => tourGoalMeta(g.handoff)), TOUR_GOALS.map((g) => tourGoalMeta(g.handoff)))
})

// ---------- ⑤ 零写入 ----------

test('源码级：tourPreview.ts 没有 client / RPC / kv / 任何写方法', () => {
  const src = readFileSync('src/lib/tourPreview.ts', 'utf8')
  for (const forbidden of ['request(', "'sources.set'", "'sources.forget'", "'goals.update'", "'chat.stream'", "'kv.", "from './client'", "from '../lib/client'", "from './core'", 'useQuery', 'localStorage']) {
    assert.ok(!src.includes(forbidden), `tourPreview.ts 里出现了 ${forbidden}（导览的预制数据不许碰 Core）`)
  }
  assert.ok(src.includes('严禁'), '文件头写明这条硬约束')
})

test('运行期：把 Core client mock 成一调就炸的桩，走完三步 + 收尾也只有 onboarding.complete 一条写', async () => {
  const calls: string[] = []
  const boom = async (method: string) => {
    calls.push(method)
    throw Object.assign(new Error('core is a failing stub'), { code: 'offline' })
  }
  const client = { request: <T,>(method: string): Promise<T> => boom(method) as Promise<T>, on: () => () => {}, onState: () => () => {}, info: { state: 'connected' } }

  // 门禁：四项全满足才允许挂（桩连「读」都不该被触发，因为这一层只读一次 state，而这里连读都省掉）
  assert.equal(gateOpen({ connected: true, modelsUsable: true, hostRoute: 'owner', completed: false }), true)

  // 三步：全程只动前端内存态，一个请求都不发
  let run: TourRun = tourBegin()
  assert.deepEqual(calls, [], '开始导览不发请求')
  run = tourNext(run)
  run = tourNext(run)
  assert.deepEqual(calls, [], '推进三步不发请求')
  run = tourFinish(run, 'used')
  assert.equal(run.phase, 'done')
  assert.deepEqual(calls, [], '收尾的状态机本身也不发请求')

  // 收尾那一条写：onboarding.complete（桩会炸，端上照旧要能走完，不能把用户卡在导览里）
  await completeOnboarding(client).catch(() => {})
  assert.deepEqual(calls, ['onboarding.complete'], '整个导览只有这一条写，且不是演示数据')
  for (const write of ['sources.set', 'sources.forget', 'goals.update', 'goals.loop.update', 'chat.stream', 'messages.delete', 'kv.set']) {
    assert.ok(!calls.includes(write), `导览绝不写 ${write}`)
  }

  // 预制数据本身不接 client：读一遍数据，请求数不变
  const before = calls.length
  for (const row of TOUR_SOURCES) tourSource(row)
  for (const g of TOUR_GOALS) { tourGoalMark(g.loop); tourGoalMeta(g.handoff) }
  assert.equal(calls.length, before, '读预制数据不发任何请求')
})
