// mock Core：按 proto/CONTRACT.md 回假数据与流式事件，同时托管 web/dist（模拟 Core 的 GET /）
// 运行：cd web && npm run build && node mock/server.mjs   英文版：npm run build:en && MOCK_LANG=en node mock/server.mjs   （PORT 默认 18811；口令 MOCK_PASS 默认 muse）
// 调试：GET /mock/drop?sec=N 断开所有 WS 并拒连 N 秒（看重连条）；GET /mock/login-down?sec=N 登录接口回 500 N 秒（看首次连接中 / 连不上整页态）；MOCK_RPC_FAIL=artifacts.list,feed.list 让这些方法报错（看页面没加载出来）；GET /mock/bot?job= 推一条定时任务结果；GET /mock/role?role=local 让 core.status 报本机角色并断线重连
import http from 'node:http'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { execFileSync } from 'node:child_process'
import { WebSocketServer } from 'ws'
import { applyEnglish } from './seed-en.mjs'

const PORT = Number(process.env.PORT || 18811)
const PASS = process.env.MOCK_PASS ?? 'muse' // MOCK_PASS= 空串：同真 Core [auth] auto_login，空口令免登录
const DIST = process.env.MOCK_DIST ? path.resolve(process.env.MOCK_DIST) : path.join(path.dirname(fileURLToPath(import.meta.url)), '..', process.env.MOCK_LANG === 'en' ? 'dist-en' : 'dist') // MOCK_DIST：托管别的构建目录
const CORE_ID = process.env.MOCK_CORE_ID || 'heyi'
let ROLE = process.env.MOCK_ROLE || 'primary'

const now = Date.now()
const iso = (ms) => new Date(ms).toISOString()
const day = (off = 0) => new Date(now + off * 864e5).toISOString().slice(0, 10)
let idn = 1
const nid = (p) => `${p}_${(idn++).toString(36)}${Math.random().toString(36).slice(2, 6)}`

// ---------- 假数据 ----------
// 跨会话通信 session_comm：MOCK_COMM=off 看模块关着的退化样子（来源条变成「来自 X：」前缀）
const COMM_ON = process.env.MOCK_COMM !== 'off'
const MAIN = 'main' // 同 core agent.MAIN
const sessions = [
  { session_id: MAIN, title: '主要聊天', kind: 'main', updated_at: iso(now - 6e4) },
  { session_id: 'ses_side1', title: '比较两款降噪耳机', kind: 'side', updated_at: iso(now - 3600e3) },
  { session_id: 'ses_disc1', title: 'OpenAI 发布新 agent SDK', kind: 'discuss', updated_at: iso(now - 7200e3) },
  { session_id: 'ses_long', title: '长会话：读书笔记 160 条', kind: 'side', updated_at: iso(now - 9000e3) },
  { session_id: 'ses_report', title: '写周报', kind: 'side', updated_at: iso(now - 120e3) },
  ...(process.env.MOCK_COMM_GONE ? [] : [{ session_id: 'ses_data', title: '查资料', kind: 'side', updated_at: iso(now - 600e3) }]), // MOCK_COMM_GONE=1：来源会话已删除（Figma F6）
]
const clears = new Map() // 清空对话的分界点：sid → { id, at(ms), t, prev }
const undoLeft = (c) => (c ? Math.max(0, c.t + 600_000 - Date.now()) : 0) // 同 Core reply.toml [clear] undo_s
const msOf = (v) => (typeof v === 'number' ? v : Date.parse(v) || 0)
const cm = (from, title, extra = {}) => ({ origin: extra.idle ? 'comm_idle' : 'comm', meta: { comm: { delivery_id: nid('dlv'), from_session: from, from_title: title, from_address: title, hop: 1, ...(extra.idle ? { idle_of: 'dlv_x' } : {}) } } })
const history = {
  [MAIN]: [
    { message_id: 'm1', role: 'user', text: '帮我建一个每天 9 点的 AI agent 简报定时任务', presentations: [], created_at: iso(now - 26 * 3600e3) },
    { message_id: 'm2', role: 'assistant', text: '好的，已建好 **每天 09:00** 的「AI agent 早报」，会搜集前一天的新闻、论文和产品发布，挑 5 条最值得看的发给你。', presentations: [
      { presentation_id: 'p_opt0', kind: 'option', data: { prompt: '要不要顺便关联到目标？', options: [{ text: '关联到「做出个人 AI 助理」' }, { text: '先不用' }] }, state: { selectedText: '关联到「做出个人 AI 助理」' } },
    ], created_at: iso(now - 26 * 3600e3 + 8000) },
    { message_id: 'm3', role: 'assistant', task_id: 'job_brief', task_title: 'AI agent 早报', run_id: 'run_3', text: '**AI agent 早报 · 今日 5 条**\n\n1. **OpenAI 发布 Agents SDK 2.0**：内置多 agent handoff 与 tracing。\n2. **Anthropic 公布 computer use 新基准**，OSWorld 成绩提升明显。\n3. Meta Muse 上线定时任务与审批卡。\n4. 一篇关于 agent 记忆压缩的论文值得一读。\n5. 开源项目 browser-use 发布 1.0。\n\n> 这些是今早搜集时看到的摘要，我没能逐条独立复核，引用前请以原文为准。', presentations: [
      { presentation_id: 'p_letter0', kind: 'letter', data: { artifact_id: 'art_brief', title: 'AI agent 早报', emoji: '📰', byline: '今天 09:00 · 定时任务', body_preview: '今日 5 条：Agents SDK 2.0、computer use 新基准…' } },
    ], created_at: iso(now - 3 * 3600e3) },
    { message_id: 'm4', role: 'user', text: '第一条展开讲讲', presentations: [], reactions: [{ by: 'assistant', emoji: '👍' }], reply_to: { message_id: 'm3', role: 'assistant', excerpt: 'AI agent 早报 · 今日 5 条' }, created_at: iso(now - 3 * 3600e3 + 60e3) },
    { message_id: 'm5', role: 'assistant', text: 'Agents SDK 2.0 的重点是三件事：\n\n- **handoff**：一个 agent 可以把对话交给另一个专长 agent\n- **guardrails**：输入输出的校验可以并行跑\n- **tracing**：每次工具调用都有可视化链路', presentations: [
      { presentation_id: 'p_link0', kind: 'external_link', data: { url: 'https://example.com/agents-sdk', title: 'Agents SDK 2.0 发布说明', description: '官方博客' } },
    ], created_at: iso(now - 3 * 3600e3 + 70e3) },
  ],
  ses_side1: [
    { message_id: 's1', role: 'user', text: 'Sony XM6 和 Bose QC Ultra 哪个降噪好？', presentations: [], created_at: iso(now - 3600e3) },
    { message_id: 's2', role: 'assistant', text: '只看降噪：**Bose QC Ultra 略强**，低频压得更狠；XM6 在通透模式和续航上更好。', presentations: [], created_at: iso(now - 3590e3) },
  ],
  ses_disc1: [],
  // 160 条，测虚拟窗口 + 向上分页（每页 50）
  ses_long: Array.from({ length: 160 }, (_, i) => ({ message_id: `L${i}`, role: i % 2 ? 'assistant' : 'user', text: i % 2 ? `第 ${i} 条回复：这一段是《深度工作》第 ${1 + (i >> 4)} 章的笔记摘要。` : `第 ${i} 条：继续讲第 ${1 + (i >> 4)} 章`, presentations: [], created_at: iso(now - 9000e3 - (160 - i) * 60e3) })),
}
const feed = [
  { edition_id: 'ed_today', kind: 'morning', day: day(0), units: [
    { unit_id: 'u1', layer: 'card', summary: '子 agent 编排少写胶水代码，但 tracing 默认上传到 OpenAI。', points: ['handoff：对话连上下文整体交给另一个 agent', 'guardrails 与主流程并行，失败即中断', '自建时记得关掉 tracing 上传'], tags: ['AI 工具'], title: 'OpenAI 发布 Agents SDK 2.0', body: '新增 **handoff**、并行 guardrails 和内置 tracing；Python 与 TypeScript 同步发布。\n\n- **handoff**：一个 agent 可以把对话整体交给另一个专长 agent，上下文随之转移。\n- **guardrails**：输入输出校验与主流程并行，失败时中断本轮。\n- **tracing**：每次模型调用、工具调用、handoff 都记录成 span，可在控制台回放。\n\n对个人助理的意义：子 agent 编排可以少写很多胶水代码，但 tracing 默认上传到 OpenAI，需要自建时要关掉。', beat: 'AI agent', stake_type: '工具更新', act_by: null, sources: [{ title: 'OpenAI Blog', url: 'https://example.com/a' }, { title: 'Hacker News 讨论', url: 'https://example.com/b' }], why_did_i_see_this: '你在做个人 AI 助理，最近三次聊天都提到 agent 框架选型。', verify_hint: '', reaction: null, seen: false },
    { unit_id: 'u2', layer: 'body', points: [], tags: ['生活事务'], title: '北京个税专项附加扣除确认截止 12 月 31 日', body: '2027 年度专项附加扣除信息需在个税 App 中确认，未确认的将暂停扣除。', beat: '生活事务', stake_type: '截止日期', act_by: '12月31日', sources: [{ title: '国家税务总局', url: 'https://example.com/c' }], why_did_i_see_this: '你的 USER.md 里写了在北京工作。', verify_hint: '日期来自新闻摘要，我没能在官网独立确认，办理前请以官方公告为准。', reaction: 'like', seen: true },
    { unit_id: 'u3', layer: 'body', points: [], tags: [], title: 'Tailscale 推出 Funnel 自定义域名', body: '可以把 tailnet 内服务用自己的域名暴露到公网，带自动证书。', beat: '基础设施', stake_type: '工具更新', sources: [{ title: 'Tailscale Changelog', url: 'https://example.com/d' }], why_did_i_see_this: '你的 Core 跑在 tailnet 里。', verify_hint: '', reaction: null, seen: false },
  ] },
  // 长选题名 + 长正文 + 核对提示：看卡片顶部标签截断、网格等高、核对提示收进详情
  { edition_id: 'ed_today2', kind: 'midday', day: day(0), units: [
    { unit_id: 'u5', layer: 'card', summary: 'AI 代理写代码比 CI 跑得快，主分支成功率跌到五年最低。', points: ['GitHub Actions 分钟数三年涨 4 倍', '覆盖率可能被悄悄删掉的测试撑高'], tags: ['AI 编程', '工程'], title: 'AI 编码代理静默缩减测试套件与 CI 容量危机', body: 'AI 编码代理在长期维护中可能静默缩减测试套件而不触发 CI 失败，导致主分支成功率跌至五年最低。AI 代理写代码的速度超过了 CI 检查的速度，GitHub Actions 的分钟数自 2023 年起增加了 4 倍，Anthropic 表示 CI 成为其最大瓶颈，因为任务量在六个月内增长了 25 倍。这可能导致 AI 生成的测试代码掩盖真实缺陷，覆盖率指标存在误导。', beat: 'AI 编码代理在长期维护中静默缩减测试套件而不触发 CI 失败，以及主分支成功率跌至五年最低', stake_type: 'work', act_by: null, sources: [{ title: 'Apple Podcasts', url: 'https://podcasts.apple.com/x' }], why_did_i_see_this: '你在做的项目 CI 跑在自己的机器上，最近常聊 CI 排队。', verify_hint: '', reaction: null, seen: false },
    { unit_id: 'u6', layer: 'card', summary: '一个 3.4MB 的 Rust 单文件 agent，能在你自己的机器上跑。', points: ['官方技能注册表，社区贡献工具和流程', '内存占用明显低于同类框架', '还没看到长任务可靠性的数据'], tags: ['AI 工具'], title: 'ZeroClaw 轻量级个人 AI 智能体与技能选择架构', body: 'ZeroClaw 是一个极致轻量的 Rust AI 智能体，内存占用为 3.4MB，作为单个 Rust 二进制文件在用户自己的机器上运行。它提供了官方技能注册表，社区贡献了 AI 代理技能、工具和流程。这种轻量级本地 Agent Harness 在内存占用上显著优于其他框架。', beat: '轻量级本地 Agent Harness 基准测试与个人 Agent 技能选择架构研究（Gray, ZeroClaw）', stake_type: 'work', act_by: null, sources: [{ title: 'ZeroClaw', url: 'https://zeroclaw.org/' }, { title: 'zeroclaw.tech', url: 'https://zeroclaw.tech/' }, { title: 'GitHub', url: 'https://github.com/x/zeroclaw' }], why_did_i_see_this: '你在挑本地 agent 框架。', verify_hint: '引用 [c12] 显示内存占用为 3.4MB，引用 [c10] 显示为单个 Rust 二进制文件，引用 [c9] 显示官方技能注册表。', reaction: null, seen: false },
    { unit_id: 'u7', layer: 'card', summary: '去程、回程车票和酒店都还没订，出发那天可能下小雨。', points: ['11-13 晚出发，11-15 中午回程', '两家预报对 11-13 降水说法不一，带伞', '先订 D17 和 G886'], tags: ['出行'], title: '杭州 11-13 到 11-15：小雨到阴转多云，去程购票还没办', body: '你 11-13 晚上出发去杭州、11-15 中午回程，但目标里记着去程 D17 和回程 G886 车票都还没订上，杭州酒店也没订。天气方面，网（杭州）显示 11-13 轻度雾霾转小雨 15–21°C，11-15 阴转多云 17–21°C；weather.com 的十日预报给 11-13 多云为主、降水概率 2%。两边口径不完全一致，按较新的天气网口径准备雨具。', beat: '杭州行天气与出行：11-13 至 11-15', stake_type: 'time', act_by: day(0), sources: [{ title: '天气网', url: 'https://m.tianqi.com/x' }, { title: 'weather.com', url: 'https://weather.com/x' }], why_did_i_see_this: '你的目标里有这趟杭州行。', verify_hint: '天气网与 weather.com 对 11-13 的降水口径不一致（小雨 vs 2%），出发前以临近实时预报为准。', reaction: null, seen: false },
  ] },
  { edition_id: 'ed_yday', kind: 'evening', day: day(-1), units: [
    // 做好的结果同步来的一条（origin=output，output 包 card：打开全文 / 回到对话）
    { unit_id: 'u8', layer: 'card', summary: '两款耳机降噪差距不大，通勤选 Bose，长途选 XM6。', points: ['Bose 低频压得更狠', 'XM6 续航和通透模式更好'], tags: ['购物'], title: '降噪耳机对比：Sony XM6 vs Bose QC Ultra', body: '只看降噪 Bose 略强，XM6 在通透模式和续航上更好。', beat: '购物', stake_type: 'money', act_by: null, sources: [], why_did_i_see_this: '这是你在旁聊里让 Familiar 做的对比。', verify_hint: '', reaction: null, seen: true, origin: 'output', card: { kind: 'letter', presentation_id: 'p_letter0', artifact_id: 'art_brief', source: 'chat', session_id: 'ses_side1', message_id: 's2', main: false } },
    { unit_id: 'u4', layer: 'body', points: [], tags: ['AI agent'], title: 'Anthropic 公布 computer use 新基准', body: 'OSWorld 成绩提升，长任务成功率明显改善。', beat: 'AI agent', stake_type: '研究', sources: [{ title: 'Anthropic', url: 'https://example.com/e' }], why_did_i_see_this: '你关注 agent 执行可靠性。', verify_hint: '', reaction: 'love', seen: true },
  ] },
]
let feedPrompts = [{ name: 'default', prompt: 'AI agent 与个人助理领域的新进展；北京本地生活截止日期；不要融资新闻' }]
let feedMentions = [
  { mention_id: 'fm1', kind: 'interest', what: '端侧模型', topic: 'AI', quote: '我一直挺关注端侧模型的，能在手机上跑的那种', until: null },
  { mention_id: 'fm2', kind: 'avoid', what: '融资新闻', topic: '创业', quote: '最近别再给我推融资新闻了，看着烦', until: null },
  { mention_id: 'fm3', kind: 'watch', what: 'Mistral Large 4 量化版', topic: 'AI', quote: '帮我盯一下 Mistral Large 4 什么时候出量化版', until: Date.now() + 30 * 86400000 },
]
const ideas = [
  { idea_id: 'i1', title: '给早报加一个「本周回顾」', rationale: '你每天都会点开早报，但周末很少看；周日晚上汇总一周最值得记住的 3 条可能更有用。', action: '新建 weekly@sun-20:00 定时任务', lane: '定时任务', scores: { feasibility: 5, personalization: 4, novelty: 3, value: 4, composite: 0.76 }, status: 'new', goal_id: 'g1', expires_at: iso(now + 3 * 864e5) },
  { idea_id: 'i2', title: '把常用的 tailnet 命令整理成速查表', rationale: '最近两周你在聊天里问了 6 次 tailscale 相关命令。', action: '生成一份 markdown 构件', lane: '整理', scores: { feasibility: 5, personalization: 5, novelty: 2, value: 3, composite: 0.71 }, status: 'new', goal_id: null, expires_at: iso(now + 5 * 864e5) },
  { idea_id: 'i3', title: '提醒确认个税专项附加扣除', rationale: '动态里出现了 12 月 31 日截止，你还没有相关提醒。', action: '新建 runonce 提醒', lane: '提醒', scores: { feasibility: 5, personalization: 4, novelty: 2, value: 5, composite: 0.8 }, status: 'new', goal_id: null, expires_at: iso(now + 864e5) },
  { idea_id: 'i4', title: '对比三家 agent 框架的记忆实现', rationale: '你在做记忆压缩，这三家的思路不一样。', lane: '研究', scores: { feasibility: 3, personalization: 4, novelty: 4, value: 4, composite: 0.74 }, status: 'dismissed', goal_id: 'g1', expires_at: null },
]
const goals = [
  { goal_id: 'g1', title: '做出个人 AI 助理', summary: '照搬 Muse：Core + macOS + Android + web 四端', momentum: 'Core 和 web 前端已能联调，Android 还没开始', momentum_status: 'on_track', status: 'active', children: ['g3'], updates: [
    { at: now - 5 * 864e5, title: '确定四端架构', summary: '接口约定 v0 定稿' },
    { at: now - 2 * 864e5, title: 'Core 跑通', summary: '定时任务、动态、点子都能跑' },
    { at: now - 3600e3, title: 'web 前端接上 mock Core', summary: '' },
  ], suggestions: [{ suggestion_id: 'sg1', idea_id: 'i1', title: '给早报加一个「本周回顾」', state: 'open' }, { suggestion_id: 'sg2', idea_id: null, title: '给 roster 加健康检查，切换更快', state: 'open' }], task_ids: ['job_brief'] },
  { goal_id: 'g2', title: '年底前跑完 300 公里', summary: '每周 3 次', momentum: '本月只跑了 42 公里，落后计划 30 公里', momentum_status: 'behind', status: 'active', children: [], updates: [{ at: now - 864e5, title: '上周只跑了 1 次', summary: '' }], suggestions: [{ suggestion_id: 'sg3', idea_id: null, title: '周六早上改成长距离慢跑', state: 'open' }], task_ids: ['job_run'] },
  { goal_id: 'g3', title: '读完《深度工作》', summary: '', momentum: '读到第 5 章', momentum_status: 'at_risk', status: 'active', children: ['g4'], updates: [], suggestions: [], task_ids: [] },
  { goal_id: 'g4', title: '每周写一篇读书笔记', summary: '', momentum: '本周还没写', momentum_status: 'behind', status: 'active', children: [], updates: [], suggestions: [], task_ids: [] },
]
// MOCK_GOAL_SAMPLES=1：把 proto/fixtures/goal_view/goals.json 里的目标（含真实目标 goal_174426dcaae3 的形状）加进列表，截图脚本 goal-detail-shot.mjs 用
if (process.env.MOCK_GOAL_SAMPLES === '1') {
  const fx = JSON.parse(fs.readFileSync(path.join(path.dirname(fileURLToPath(import.meta.url)), '..', '..', 'proto', 'fixtures', 'goal_view', 'goals.json'), 'utf8'))
  const seen = new Set(goals.map((g) => g.goal_id))
  for (const c of fx.cases) {
    if (seen.has(c.goal.goal_id) || c.goal.status === 'retired') continue
    seen.add(c.goal.goal_id)
    goals.unshift({ children: [], updates: [], suggestions: [], task_ids: [], session_id: 'ses_goal_' + c.goal.goal_id, ...c.goal, updated_at: Date.now() - 3 * 3600e3 })
  }
}
// 任务：词表照 Core（tasks-tracking H2）；一个暂停的任务 + 留意清单行，方便截图核对
const tasks = [
  { job_id: 'job_brief', name: 'AI agent 早报', schedule_key: 'daily@09:00', enabled: true, is_heartbeat: false, state: 'active', last_run: { run_id: 'run_3', status: 'succeeded', at: iso(now - 3 * 3600e3) }, goal_id: 'g1' },
  { job_id: 'job_run', name: '跑步提醒', schedule_key: 'weekly@tue,thu,sat-07:00', enabled: true, is_heartbeat: false, state: 'active', last_run: { run_id: 'run_r1', status: 'succeeded', reason_code: 'nothing_to_do', at: iso(now - 864e5) }, goal_id: 'g2' },
  { job_id: 'job_bills', name: '月初账单检查', schedule_key: 'monthly@1-10:00', next_run_at: iso(now + 12 * 864e5), enabled: false, is_heartbeat: false, state: 'paused', last_run: { run_id: 'run_b1', status: 'succeeded', at: iso(now - 9000e3) }, goal_id: null },
  { job_id: 'heartbeat-check', name: '留意清单', schedule_key: 'interval@30m', next_run_at: iso(now + 900e3), enabled: true, is_heartbeat: true, state: 'active', checklist_count: 2, last_run: null, goal_id: null },
]
// 目标和宠物都用设备本地时间。按本次请求的设备日历算下一次，跨天或跨月也不沿用启动时的偏移。
function demoTask(t, timeZone) {
  const schedule = /^(?:daily@|weekly@([a-z,]+)-)(\d{2}):(\d{2})$/.exec(t.schedule_key)
  if (!schedule) return t
  const clock = new Intl.DateTimeFormat('en', { timeZone, year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', minute: 'numeric', hourCycle: 'h23' })
  const local = Object.fromEntries(clock.formatToParts().map(({ type, value }) => [type, Number(value)]))
  const today = Date.UTC(local.year, local.month - 1, local.day, local.hour, local.minute)
  const next = new Date(today)
  next.setUTCHours(Number(schedule[2]), Number(schedule[3]))
  const weekdays = schedule[1]?.split(',').map((d) => ['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'].indexOf(d))
  while (+next <= today || (weekdays && !weekdays.includes(next.getUTCDay()))) next.setUTCDate(next.getUTCDate() + 1)
  // UTC 方法只做日历运算，返回无时区后缀的 ISO，让 when() 在设备当地解析。
  return { ...t, next_run_at: next.toISOString().slice(0, -1) }
}
const checklist = ['快递到哪了', '明天上午的会有没有改时间']
const runs = {
  job_brief: [
    { run_id: 'run_3', trigger: 'scheduled', attempt: 1, status: 'succeeded', scheduled_for: now - 3 * 3600e3, started_at: now - 3 * 3600e3, finished_at: now - 3 * 3600e3 + 40e3, result: '', error: null, session_id: MAIN, message_id: 'm3' },
    { run_id: 'run_2b', trigger: 'retry', attempt: 2, status: 'succeeded', scheduled_for: now - 27 * 3600e3 + 60e3, started_at: now - 27 * 3600e3 + 60e3, finished_at: now - 27 * 3600e3 + 98e3, result: '', error: null, message_id: null },
    { run_id: 'run_2', trigger: 'scheduled', attempt: 1, status: 'failed', scheduled_for: now - 27 * 3600e3, started_at: now - 27 * 3600e3, finished_at: now - 27 * 3600e3 + 5e3, result: '', error: 'x', message_id: null },
    { run_id: 'run_1', trigger: 'scheduled', attempt: 1, status: 'failed', reason_code: 'timeout', scheduled_for: now - 51 * 3600e3, started_at: now - 51 * 3600e3, finished_at: now - 51 * 3600e3 + 5e3, result: '', error: 'timeout', message_id: null },
  ],
  job_run: [{ run_id: 'run_r1', trigger: 'scheduled', attempt: 1, status: 'succeeded', reason_code: 'nothing_to_do', scheduled_for: now - 864e5, started_at: now - 864e5, finished_at: now - 864e5 + 3e3, result: '', error: null, message_id: null }],
  job_bills: [{ run_id: 'run_b1', trigger: 'manual', attempt: 1, status: 'succeeded', scheduled_for: null, started_at: now - 9000e3, finished_at: now - 9000e3 + 12e3, result: '', error: null, session_id: 'ses_long', message_id: 'L7' }],
  'heartbeat-check': [],
}
const trashed = []
const artifacts = [
  { artifact_id: 'art_img', title: '跑步配速图', kind: 'image', created_at: iso(now - 864e5), preview: '近 4 周配速折线图', content: 'data:image/svg+xml;utf8,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="640" height="320"><rect width="640" height="320" fill="#f3f4f5"/><polyline fill="none" stroke="#0064d4" stroke-width="4" points="20,260 120,220 220,240 320,170 420,150 520,110 620,90"/><text x="20" y="40" font-family="system-ui" font-size="22">配速 min/km（越低越好）</text></svg>') },
  { artifact_id: 'art_brief', title: 'AI agent 早报 · 今日', kind: 'letter', created_at: iso(now - 3 * 3600e3), preview: '今日 5 条：Agents SDK 2.0、computer use 新基准、Muse 定时任务…', content: '# AI agent 早报\n\n## 1. OpenAI 发布 Agents SDK 2.0\n内置 **handoff** 与 tracing。\n\n## 2. computer use 新基准\nOSWorld 成绩提升。\n\n| 项目 | 变化 |\n|---|---|\n| 成功率 | +12% |\n| 平均步数 | -18% |\n\n> 引用前请以原文为准。' },
  { artifact_id: 'art_ts', title: 'tailscale 速查表', kind: 'markdown', created_at: iso(now - 2 * 864e5), preview: 'tailscale status / ip / serve / funnel 常用命令', content: '# tailscale 速查\n\n```bash\ntailscale status\ntailscale ip -4\ntailscale serve 18810\n```\n\n- `funnel` 会暴露到公网，谨慎使用' },
  { artifact_id: 'art_html', title: '跑步计划页', kind: 'html', created_at: iso(now - 4 * 864e5), preview: '12 周 300 公里计划（网页）', content: '<!doctype html><html><body style="font-family:system-ui;padding:24px"><h1>12 周跑步计划</h1><p>每周 3 次，周六长距离。</p><ol><li>第 1–4 周：每次 5 km</li><li>第 5–8 周：每次 7 km</li><li>第 9–12 周：每次 9 km</li></ol></body></html>' },
]
// 审批卡（CONTRACT approvals.list 规范视图）；MOCK_APPROVAL=1 开场就有一张待批邮件卡（截桌面 / 手机布局用）
const sendApproval = (sid, mid, card, grants = []) => ({ approval_id: nid('apr'), kind: 'send', status: 'pending', card: { kind: 'send', editable: true, ...card },
  options: [{ id: 'allow_once', decision: 'allow_once', label: '发出去' }, { id: 'deny', decision: 'deny', label: '先别发' }, ...grants.map((g) => ({ id: `allow_always:${g.scope}`, decision: 'allow_always', scope: g.scope, value: g.value, label: `以后${g.scope === 'recipient' ? '发给他' : '这类'}都直接发` }))], source: { kind: 'chat' }, origin: 'user', session_id: sid, message_id: mid, created_at: Date.now() })
let approvals = process.env.MOCK_APPROVAL ? [sendApproval(MAIN, 'm5', { channel: 'email', recipient: 'smoke-mac0391@example.invalid', subject: '测试', body: 'hi' },
  [{ scope: 'recipient', value: 'smoke-mac0391@example.invalid' }, { scope: 'channel', value: 'email' }])] : []
// MOCK_PAY_FIXTURES=1：把付款卡跨端契约样例（proto/fixtures/approval_cards/cards.json）全部挂在主聊天 m5 后面，截两端对比图用（pay-card-shot.mjs）
if (process.env.MOCK_PAY_FIXTURES) approvals.push(...JSON.parse(fs.readFileSync(new URL('../../proto/fixtures/approval_cards/cards.json', import.meta.url), 'utf8')).cases
  .map((c, i) => ({ ...c.approval, session_id: MAIN, message_id: 'm5', created_at: Date.now() - (10 - i) * 1000 })))
const memory = {
  SOUL: '# SOUL\n\n说话直接、简短，不客套。不确定的事明确说不确定。\n',
  MEMORY: '# MEMORY\n\n- 在做 personal-ai-muse，照搬 Meta Muse\n- 偏好简体中文\n- Core 跑在 heyi，tailnet 内\n',
  IDENTITY: '# IDENTITY\n\n我是 mili，你的个人 AI。\n',
  USER: '# USER\n\n- 在北京工作\n- 手机是 Android\n',
}
const devices = [
  { node_id: 'mac-studio', name: 'Mac Studio', device_family: 'computer', platform: 'macos', online: true, last_seen_at: now },
  { node_id: 'pixel-9', name: 'Pixel 9', device_family: 'phone', platform: 'android', online: false, last_seen_at: now - 5400e3 },
]
const hintDismissed = new Set()
const installHint = (want) => {
  const has = !(want === 'phone' && process.env.MOCK_NO_PHONE) && devices.some((d) => (d.platform === 'android') === (want === 'phone'))
  const dismissed = hintDismissed.has(want)
  return { want, has, dismissed, show: !has && !dismissed }
}
const cloudProjects = [
  { id: 'site:art_whack', type: 'site', kind: 'web_app', name: '猫抓板打地鼠', artifact_id: 'art_whack', project_dir: 'sites/Qm9yZWFsTWVvd1doYWNrMjQ/', updated_at: now - 25 * 60e3, versions_total: 5,
    url: '/v1/sites/Qm9yZWFsTWVvd1doYWNrMjQ/index.html', open_url: 'https://familiar.example.org/v1/sites/Qm9yZWFsTWVvd1doYWNrMjQ/index.html' },
  { id: 'project:todo-cli', type: 'project', name: 'todo-cli', project_dir: 'projects/todo-cli/', updated_at: now - 5 * 3600e3, versions_total: 4 },
  { id: 'site:art_trip', type: 'site', kind: 'web_static', name: '五一杭州三日行程（含每天的交通、餐厅和备选方案）', artifact_id: 'art_trip', project_dir: 'sites/VHJpcEhhbmd6aG91M2RheXM/', updated_at: now - 3 * 864e5, versions_total: 1,
    url: '/v1/sites/VHJpcEhhbmd6aG91M2RheXM/index.html', open_url: 'https://familiar.example.org/v1/sites/VHJpcEhhbmd6aG91M2RheXM/index.html' },
]
const browserSessions = [{ browser_task_id: 'bt1', title: '在国家电网平台搜索"公示"', status: 'running', vnc_url: '/v1/browser/vnc?browser_task_id=bt1' }]
// MOCK_LANG=en：英文种子 + 托管 dist-en（global 版；一个 Core 只服务一种语言）
if (process.env.MOCK_LANG === 'en') applyEnglish({ sessions, history, feed, feedPrompts, ideas, goals, tasks, runs, artifacts, memory, browserSessions, MAIN })
// MOCK_FIRST_SCREEN=1：刚装好、主聊天还空着，看装完首屏（MVP A3，home.first_screen；形状照 core/src/pam/chat/first_screen.py）；=none 看没接上数据来源的兜底
const FIRST = process.env.MOCK_FIRST_SCREEN
const fsSrc = (source, label, platform, observations, reading = false) => ({ source, label, platform, observations, state: reading ? 'syncing' : 'idle', reading, last_synced_at: now - 6e4 })
const fsStarter = (id, kind, text, prompt, labels, by = 'rules') => ({ id, kind, text, prompt, by, sources: [], source_labels: labels, refs: by === 'rules' ? [id + '_obs'] : [] })
// 推荐同 Core 默认（[first_screen] picks / meals）：所有人三条，第三条按现在的钟点换成哪一顿
const fsMeal = (h = new Date().getHours()) => (h >= 5 && h < 10 ? '早饭' : h >= 10 && h < 15 ? '午饭' : h >= 15 && h < 21 ? '晚饭' : '夜宵')
const fsPicks = () => ['我这几天都在忙什么？帮我理一理，哪些做到一半还没收尾', '看看我有哪些消息还没回，帮我拟好回复，我确认了再发', `帮我点${fsMeal()}`]
  .map((t, i) => fsStarter(`fs_p${i}`, 'pick', t, t, [], 'pick'))
// MOCK_FIRST_DOING=working：信息卡还在写；默认写好了、列前三条；=off 没有信息卡（动态关着）
const FS_EN = process.env.MOCK_LANG === 'en'
const fsDoing = () => process.env.MOCK_FIRST_DOING === 'off' ? null : process.env.MOCK_FIRST_DOING === 'working'
  ? { kind: 'feed', state: 'working', units: [] }
  : { kind: 'feed', state: 'done', edition_id: 'ed_fs', units: (FS_EN
    ? ['Three ways teams are cutting their meeting time in half, and what they gave up to get there', 'A quick guide to this week\'s rain forecast for your commute', 'What changed in the latest phone OS update']
    : ['三种把会议时间砍掉一半的做法，以及各自放弃了什么——来自几个不同规模团队的复盘', '这周通勤路上的降雨预报，哪几天要带伞', '手机系统这次更新改了什么']).map((title, i) => ({ unit_id: 'u_fs' + i, title })) }
const firstScreen = () => FIRST === 'none'
  ? { state: 'no_sources', sources: [], total: 0, reading: false, refining: false, updated_at: Date.now(), doing: fsDoing(), starters: fsPicks() }
  : { state: 'ready', total: 1689, reading: true, refining: false, updated_at: Date.now(), doing: fsDoing(),
      sources: [fsSrc('android.notifications', '手机通知', 'android', 812), fsSrc('mac.safari_history', 'Safari 浏览记录', 'macos', 436), fsSrc('android.sms', '短信', 'android', 214, true),
        fsSrc('android.contacts', '手机通讯录', 'android', 168), fsSrc('mac.fs', '文件', 'macos', 41), fsSrc('android.calendar', '手机日历', 'android', 12), fsSrc('agent.claude_code', 'Claude Code 会话', 'core', 6)],
      starters: fsPicks() }
// ---------- 事件总线（带 seq，供 last_seq 补推） ----------
const log = []
let seq = 1000
const clients = new Set()
function emit(event, payload) {
  const f = { type: 'event', event, payload, seq: ++seq, ts_ms: Date.now() }
  log.push(f); if (log.length > 2000) log.shift()
  for (const ws of clients) if (ws.authed) ws.send(JSON.stringify(f))
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

// ---------- 任务理解（CONTRACT「任务理解」）----------
// 每条带「清单 / checklist」的输入各有一份理解，回合结束时从会话快照移除。
// 这种回合总共约 MOCK_BRIEF_MS（默认 6000）毫秒，够截图脚本（mock/brief-bar-shot.mjs）展开、点「改一下」。
const active = (sid) => [...streams.values()].filter((s) => s.sid === sid && !s.cancelled)
const snapshot = (sid) => ({ briefs: active(sid).filter((s) => s.brief).map((s) => s.brief) })
const briefsChanged = (sid) => emit('brief.updated', { session_id: sid, ...snapshot(sid) })
const EN = process.env.MOCK_LANG === 'en'
const briefFor = (text) => ({
  kind: 'create', goal: EN ? `A follow-along checklist for: ${text}` : `给出一份照着做的清单：${text}`,
  deliverables: EN ? ['A .docx checklist, one step per line'] : ['一份 docx 清单，一步一行'],
  acceptance: EN ? ['Every step says where to tap and what to fill in'] : ['每一步写清点哪里、填什么'],
  constraints: EN ? ['You do the steps on your own phone'] : ['用户自己在手机上按步骤操作'],
  assumptions: EN ? [{ item: 'Format', default: 'Word document' }] : [{ item: '格式', default: 'Word 文档' }],
  question: null, revision: 1, updated_at: Date.now(), by: 'familiar',
})

// ---------- 流式回复 ----------
const streamEpoch = nid('epoch')
const streams = new Map() // input_message_id → {sid, cancelled, identity?, brief?}
async function streamReply(sid, text, uid = nid('msg'), brief = null) {
  const ctl = { sid, cancelled: false }
  streams.set(uid, ctl)
  history[sid] ??= []
  history[sid].push({ message_id: uid, role: 'user', text, presentations: [], created_at: iso(Date.now()) })
  emit('delta.message_start', { session_id: sid, message_id: uid, role: 'user', text })
  await sleep(Number(process.env.MOCK_THINK_MS || 1500)) // 模拟首 token 延迟，前端显示三点气泡与「努力工作中」
  const mid = nid('msg')
  const identity = { epoch: streamEpoch, session_id: sid, turn_id: uid, message_id: mid, generation: nid('gen') }
  ctl.identity = identity
  const msg = { ...identity, role: 'assistant', streaming: true, text: '', presentations: [], created_at: iso(Date.now()) }
  history[sid].push(msg)
  emit('delta.message_start', { ...identity, role: 'assistant', reply_to: uid })
  let end = 0
  const say = async (s) => {
    for (const ch of s.match(/.{1,3}/gsu) ?? []) {
      if (ctl.cancelled) return false
      const start = end
      end += Buffer.byteLength(ch)
      msg.text += ch
      // 临时帧按 UTF-8 字节定位，只发给已取快照的连接，不占持久事件序号。
      for (const ws of clients) {
        const request_id = ws.streamRequests?.get(mid)
        if (request_id) ws.send(JSON.stringify({ type: 'stream.frame', ...identity, request_id, channel: 'text', start, end, text: ch }))
      }
      await sleep(25)
    }
    return true
  }
  // web / done：联网步骤（CONTRACT「联网步骤」）开始时的 web 和完成时的 { status, web }
  const tool = async (name, args, summary, ms = 900, web, done) => {
    const id = nid('call')
    emit('delta.tool_started', { session_id: sid, message_id: mid, tool_call_id: id, name, args, ...(web ? { web } : {}) })
    await sleep(ms)
    if (ctl.cancelled) return false
    const status = done?.status ?? 'ok', w = done?.web ?? web
    emit('delta.tool_completed', { session_id: sid, message_id: mid, tool_call_id: id, name, status, summary, ...(w ? { web: w } : {}) })
    ;(msg.tools ??= []).push({ name, status, summary, ...(w ? { web: w } : {}) })
    return true
  }
  const present = (kind, data, mk) => {
    const presentation_id = nid('wgt')
    if (mk) data = mk(presentation_id)
    const p = { presentation_id, kind, data, session_id: sid, state: null }
    msg.presentations.push(p)
    emit('delta.presentation', { session_id: sid, host_message_id: mid, presentation_id: p.presentation_id, kind, data, inline: kind === 'option', update: false })
    return presentation_id
  }
  let ok = true
  if (brief && !ctl.cancelled) { ctl.brief = { ...brief, input_message_id: uid }; briefsChanged(sid) }
  if (brief) {
    const ms = Number(process.env.MOCK_BRIEF_MS || 6000) / 3
    ok = (await tool('pam__web.search', { query: text.slice(0, 30) }, '找到 5 条结果', ms)) && (await tool('pam__files.write', { path: 'checklist.docx' }, '已写入', ms))
      && (await sleep(ms), await say(EN ? 'Done. The checklist is in the file above.' : '做好了，清单在上面的文件里。'))
  } else if (/审批|发消息|发送/.test(text)) {
    ok = await say('我拟好了一条消息，发出去之前需要你批准。')
    const aid = nid('apr')
    const a = { ...sendApproval(sid, mid, { channel: 'message', recipient: '张三', recipient_display: '张三（微信）', body: '明天下午 3 点的会改到 4 点，地点不变。' },
      [{ scope: 'recipient', value: '张三（微信）' }, { scope: 'channel', value: 'message' }]), approval_id: aid }
    approvals.push(a); emit('approval.requested', a)
  } else if (/选项|选一个/.test(text)) {
    ok = await say('你更想先做哪个？')
    const pid = present('option', { prompt: '选一个继续', options: [] }, (id) => ({ prompt: '选一个继续', options: ['先写 Android 通知', '先补 Noise 加密', '都先放一放'].map((t, i) => ({ text: t, option_id: `${id}:${i + 1}` })) }))
  } else if (/调研|查资料|research/i.test(text)) {
    const q = '2026 东京 人口'
    ok = (await tool('web_search', { query: q }, '找到 5 条结果', 1500, { kind: 'search', query: q }))
      && (await tool('web_fetch.open', { ref: 'r1' }, '{"page":"p1"…', 1500, { kind: 'open', url: 'https://www.metro.tokyo.lg.jp/english/about/population' },
        { web: { kind: 'open', url: 'https://www.metro.tokyo.lg.jp/english/about/population', title: 'Population of Tokyo - Tokyo Metropolitan Government' } }))
      && (await tool('web_fetch.open', { ref: 'r2' }, '{"error":"抓取失败：ReadTimeout"}', 1200, { kind: 'open', url: 'https://www.stat.go.jp/data/jinsui/index.html' },
        { status: 'error', web: { kind: 'open', url: 'https://www.stat.go.jp/data/jinsui/index.html', error: '抓取失败：ReadTimeout: timed out' } }))
      && (await say('查到了：东京都 2026 年推计人口约 1418 万。'))
  } else if (/卡片|全部/.test(text)) {
    ok = (await tool('pam__web.search', { query: 'agent 记忆压缩 论文' }, '找到 8 条结果')) && (await say('这里是几种卡片：'))
    present('idea', { idea_id: 'i1', title: '给早报加一个「本周回顾」', summary: '周日晚上汇总一周最值得记住的 3 条', date_label: '3 天内有效' })
    present('file', { artifact_id: 'art_ts', title: 'tailscale 速查表', path: 'workspace/notes/tailscale.md', kind: 'markdown', chars: 812 })
    present('letter', { artifact_id: 'art_brief', title: 'AI agent 早报', emoji: '📰', byline: '今天 09:00', body_preview: '今日 5 条：**Agents SDK 2.0**、computer use 新基准…' })
    present('generic_list', { title: '本周待办', items: [{ title: '确认个税扣除', subtitle: '12 月 31 日前' }, { title: '续费域名', subtitle: 'yoliyoli.uk' }, { title: 'Android 通知通道', url: 'https://example.com/x' }] })
    present('external_link', { url: 'https://example.com/paper', title: 'MemGPT 2：分层记忆', description: 'arXiv 论文' })
    present('browser_task', { browser_task_id: 'bt1', title: '在国家电网平台搜索"公示"', status: 'running' })
  } else {
    ok = (await tool('pam__memory.search', { query: text.slice(0, 20) }, '命中 2 条记忆', 600))
      && (await tool('pam__web.search', { query: text.slice(0, 30) }, '找到 5 条结果', 1100))
      && (await say(process.env.MOCK_LANG === 'en' ? `Got it: "${text}".\n\nThis is a streamed reply from the mock Core for checking the client:\n\n- **Text streams in** via \`stream.frame\`\n- The two cards above are tool cards (started → completed)\n- Type "cards" to see every presentation, "approve" for an approval card, "options" for quick options` : `收到：「${text}」。\n\n这是 mock Core 的流式回复，用来检查前端：\n\n- **逐字追加**走 \`stream.frame\`\n- 上面两张是工具卡（started → completed）\n- 输入「卡片」看全部 presentation，「审批」看审批卡，「选项」看一键选项`))
  }
  msg.streaming = false
  msg.status = ctl.cancelled ? 'cancelled' : 'complete'
  for (const ws of clients) ws.streamRequests?.delete(mid)
  emit('delta.message_done', { ...identity, status: msg.status, channel_ends: { text: end }, summary: msg.text.slice(0, 120),
    model: 'qwen3.8-flash-next-gyro-gyro-s', model_source: { id: 'platform', kind: 'platform', name: 'platform', paid: false,
      // 「换来源」：排在前面的共享没用上、这条换了来源答（回复下面唯一会出现的来源说明）
      ...(/换来源|fallback/i.test(text) ? { instead_of: { id: 'sh1', name: '老王', code: 'daily_limit', note: process.env.MOCK_LANG === 'en' ? 'Shared source “Lao Wang” has used up today\'s quota, so the platform model answered this one' : '共享来源「老王」今天的额度用完了，这条改用「平台模型」回答' } } : {}) } })
  streams.delete(uid)
  if (ctl.brief) briefsChanged(sid)
  emit('delta.turn_done', { session_id: sid, turn_id: uid, status: ctl.cancelled ? 'cancelled' : 'done' })
  const s = sessions.find((x) => x.session_id === sid); if (s) s.updated_at = iso(Date.now())
  emit('sessions.updated', { session_id: sid, change: 'turn_done' })
  return ok
}

function botMessage(jobId = 'job_brief', existing) {
  const t = tasks.find((x) => x.job_id === jobId) ?? tasks[0]
  const mid = nid('msg')
  const run = existing ?? { run_id: nid('run'), trigger: 'manual', started_at: Date.now() }
  Object.assign(run, { status: 'succeeded', finished_at: Date.now(), result: '已推送：今天没有需要你处理的新变化', error: null, session_id: MAIN, message_id: mid })
  history[MAIN].push({ message_id: mid, role: 'assistant', task_id: t.job_id, task_title: t.name, run_id: run.run_id, text: '今天没有需要你处理的新变化。', presentations: [], created_at: iso(Date.now()) })
  if (!existing) (runs[t.job_id] ??= []).unshift(run)
  t.last_run = { run_id: run.run_id, status: 'succeeded', at: run.started_at }
  t.state = t.enabled ? 'active' : 'paused'
  emit('bot_message', { session_id: MAIN, message_id: mid, title: 'mili', preview: '今天没有需要你处理的新变化。', source: 'task', job_id: t.job_id, run_id: run.run_id })
  emit('tasks.updated', { job_id: t.job_id, run_id: run.run_id, change: 'run_finished', status: 'succeeded', message_id: mid })
}
// 跨会话消息样例（Figma「7 跨会话通信」F1–F3）
history[MAIN].push(
  { message_id: 'mc0', role: 'user', text: '让写周报和查资料那边一起把周报补完', presentations: [], created_at: iso(now - 15 * 60e3) },
  { message_id: 'mc1', role: 'assistant', text: '好，我分别跟它们说了。', presentations: [], created_at: iso(now - 15 * 60e3 + 5e3) },
  { message_id: 'mc2', role: 'user', text: '第 44 周的数据查完了：活跃用户 +6%，留存持平。', presentations: [], created_at: iso(now - 10 * 60e3), ...cm('ses_data', '查资料') },
  { message_id: 'mc3', role: 'user', text: '数据和风险都写进去了，下周计划还空着。', presentations: [], created_at: iso(now - 9 * 60e3), ...cm('ses_report', '写周报') },
  { message_id: 'mc4', role: 'user', text: '写周报（写周报）已完成，现在空闲。', presentations: [], created_at: iso(now - 9 * 60e3 + 3e3), ...cm('ses_report', '写周报', { idle: true }) },
  { message_id: 'mc5', role: 'assistant', text: '三处都齐了：数据、风险、下周计划。周报在产物里。', presentations: [], created_at: iso(now - 9 * 60e3 + 9e3) },
  { message_id: 'mc6', role: 'user', text: '周报写好了，放在产物「第 44 周周报」。风险那段按你说的加上了。', presentations: [], created_at: iso(now - 2 * 60e3), ...cm('ses_report', '写周报') },
  { message_id: 'mc7', role: 'assistant', text: '周报好了，在产物里，风险那段已经补上。', presentations: [], created_at: iso(now - 2 * 60e3 + 4e3) },
)
history.ses_report = [{ message_id: 'mr1', role: 'user', text: '主要聊天：周报再加一段风险', presentations: [], created_at: iso(now - 20 * 60e3), ...cm(MAIN, '主要聊天') },
  { message_id: 'mr2', role: 'assistant', text: '好，风险那段加上了。', presentations: [], created_at: iso(now - 19 * 60e3) }]
history.ses_data = [{ message_id: 'md1', role: 'assistant', text: '第 44 周的数据查完了。', presentations: [], created_at: iso(now - 10 * 60e3) }]
// 主动产出的素材（C1'-3）：产物登记 + 多步计划；旧的主动产出结果卡及其接口已随 M61 删除，结果统一走下面的 proactive_card / proactive.discover.list
const pwArt = (id, title, ext, preview) => { artifacts.push({ artifact_id: id, title, kind: 'markdown', created_at: iso(now - 2 * 3600e3), preview, content: `# ${title}\n\n${preview}` }); return { artifact_id: id, title, name: `${title}.${ext}`, ext, type: ext === 'md' ? 'doc' : ext, url: '' } }
// 多步的事自动转成的目标（design §6.16）：pw1 是第一步，目标 g1 下挂计划 3 步、已完成 1 步
const pwPlan = { plan_id: 'plan_1', goal_id: 'g1', status: 'running', done: 1, total: 3, session_id: null, next_title: '每段住宿的预订清单', created_at: now - 2 * 3600e3, updated_at: now - 2 * 3600e3,
  steps: [{ title: '川藏线 10 月路况与分段住宿', status: 'done', work_id: 'pw1', sub_goal_id: null, artifact_id: 'art_pw1' }, { title: '每段住宿的预订清单', status: 'running', work_id: 'pw1b', sub_goal_id: null, artifact_id: null }, { title: '高反与应急物品清单', status: 'pending', work_id: null, sub_goal_id: null, artifact_id: null }] }
// 主动出口卡（proactive_card，主动性设计 §3）：今天一张合并卡（做完的 + 差一步的）；目标页「主动发现」三栏读 proactive.discover.list
const pxItem = (id, exit, seen, did, label, action, extra) => ({ item_id: id, exit, seen, did, button: { label, action }, dismiss: exit === 'notice' ? null : { label: '不要' }, why: '', topic: '', kind: '', timely: false, status: 'new', created_at: now - 3600e3, ...extra })
const exits = [
  pxItem('pci_1', 'done', '你下周四飞成都，酒店还没订', '比了春熙路附近 3 家 4 星酒店，整理成一页对比', '打开', 'open', { why: '来自：日历「成都出差」', goal_id: 'g1', file: pwArt('art_px1', '成都春熙路酒店对比', 'md', '三家酒店的价格、到会场距离和退改规则。'), artifact_id: 'art_px1' }),
  pxItem('pci_2', 'one_step', 'LL 在微信说家里没水了', '20L 的水照旧备好了，19 点前下单今天到', '下', 'confirm', { why: '来自：LL 的微信消息', timely: true, created_at: now - 1800e3 }),
  pxItem('pci_3', 'suggest', '你这周三次搜了半马训练计划', '按你的配速排一份 8 周计划', '就这么办', 'go', { why: '来自：浏览器搜索' }),
]
history[MAIN].push({ message_id: 'mpx1', role: 'assistant', source: 'proactive', text: '今天替你办了 2 件事', presentations: [{ presentation_id: 'p_px1', kind: 'proactive_card', data: { day: day(0), items: exits.slice(0, 2) }, state: {} }], created_at: iso(now - 20e3) })
// 只供 polish-shot.mjs 使用。长旁聊列表与单会话的 160 条历史是两个不同的滚动场景。
const polish = process.env.MOCK_POLISH === '1'
if (polish) {
  // MOCK_READING=1 复查长文、编号列表与多行快捷回复，保留原有消息和卡片定位。
  const reading = process.env.MOCK_READING === '1'
  const choices = reading
    ? ['坐早一班', '把两班车的票价和到站时间列成表', '晚饭后再出发', '先不订票']
    : ['先看第一班', '列出两班车的价格和余票', '先不用']
  const destinations = ['苏州', '广州', '武汉', '杭州', '成都', '桂林', '深圳', '大理', '南京', '青岛', '西安', '昆明', '大连', '重庆', '长沙']
  const topics = ['出行清单和当地天气', '周末的徒步路线', '确认返程车票和住宿的取消时间', '展馆附近的住宿', '行李寄存和接站']
  for (let i = 1; i <= 75; i++) {
    const session_id = `ses_polish_${i}`
    sessions.push({ session_id, kind: 'side', title: `${destinations[(i - 1) % destinations.length]} · ${topics[Math.floor((i - 1) / destinations.length)]}`, updated_at: iso(now - i * 1800e3), unread_count: i % 3 === 0 ? 1 : 0 })
    history[session_id] = []
  }
  tasks[0].done_when = '出发前已订好车票和酒店，或本次行程取消'
  const topic = 'staged sip_1d3ac883de8d'
  const why = '你点了我才做；先不给也行'
  const seen = '改定时任务「（这个任务）」'
  const did = '什么时候：每 168 小时\n为什么先问：这一轮没有你的话作依据，先不建；提一个放在这儿，你点了我才做'
  const staged = pxItem('pci_weekly', 'one_step', seen, did, '按这个建', 'confirm', {
    topic, why, dismiss: { label: '先不建' }, card_revision: 1, created_at: now - 10e3,
    action_snapshot: { action: 'confirm', instruction: '每周一次', button_label: '按这个建', seen, did, topic },
  })
  exits.push(staged, pxItem('pci_trip', 'one_step', '周五去苏州，行程还没定下来',
    '我把高铁班次和酒店整理在了一起。去程可以选早上八点出发的直达车，返程有两班晚车可选。车站附近的两家酒店都能在入住前一天取消，其中一家离展馆只有十分钟步程。最终价格以确认时为准。',
    '查看行程', 'confirm', { why: '来自：出行日历', created_at: now - 3e3 }))
  history[MAIN].push(
    { message_id: 'polish_trace', role: 'assistant', source: 'proactive', created_at: iso(now - 10e3), text: '',
      label: { kind: 'proactive', cat: '主动发现', title: topic, status: '等你定', tone: 'warn', from: why, text: topic, open: { type: 'discovery' } },
      reasoning: [{ reasoning_id: 'r1', text: '仅供内部检查', started_at: now - 28e3, ended_at: now - 10e3, step: 0 }],
      tools: [
        { name: 'cron.list', label: '安排了定时任务：list', status: 'ok', step: 0, summary: JSON.stringify({ tasks: [{ job_id: 'job_fixture', prompt: '仅供内部检查' }] }) },
        { name: 'cron.view', label: '定时任务没安排上：view · 没有这个定时任务（cron.list 查 job_id）', status: 'error', step: 1, args: { job_id: 'job_fixture' } },
        { name: 'memory.search', label: '翻了记忆：search', status: 'ok', step: 2 },
      ],
      presentations: [{ presentation_id: 'p_weekly', kind: 'proactive_card', data: { items: [staged] } }] },
    { message_id: 'polish_options', role: 'assistant', created_at: iso(now - 7e3),
      text: reading ? `周五的展会下午四点结束。回程有两班直达车，主要看你想在哪儿吃晚饭。

1. **17:20 出发，18:45 到站。** 散场后就得去车站，最好提前把行李寄存在展馆南门。回到家附近，还赶得上和朋友一起吃晚饭。
2. **19:40 出发，21:05 到站。** 可以先去河边那家面馆吃饭，再沿步道走到地铁站。票价和早一班相同，回家会晚两个多小时。`
        : '返程有两个选择，第二个更晚一些。\n\n1. 下午出发，傍晚到家，留点时间吃饭。\n2. 晚饭后再走，可以多逛一会儿，也不用提前赶回车站。',
      presentations: [{ presentation_id: 'p_trip_choices', kind: 'option', data: { options: choices.map(text => ({ text })) } }] },
    { message_id: 'polish_user', role: 'user', created_at: iso(now - 4e3), text: reading ? '如果讨论拖到四点半，早一班还赶得上吗？' : '写一句十个字左右的问候。', presentations: [] },
    { message_id: 'polish_reply', role: 'assistant', created_at: iso(now - 2e3),
      text: reading ? `只剩 50 分钟，我会选晚一班。最难估的是散场后取行李和排队进站的时间。

1. **从展馆到车站。** 南门取行李按 10 分钟算，步行到地铁站再花 8 分钟。坐地铁还要 24 分钟，顺利的话也要 17:12 才能到车站。
2. **从进站到上车。** 这时离发车只剩 8 分钟，还要过安检、找检票口。要是一定得坐早一班，建议把最后一场讨论改到线上，四点就离开展馆。`
        : '今天也顺利，我在。', presentations: [] },
  )
}
const MODULES = { session_comm: { enabled: COMM_ON, core: false, name: '跨会话通信', summary: '会话之间互相发消息', requires: [], default: false, client: { cards: ['comm_message'], settings: ['linked_sessions'] } },
  agent_ingest: { enabled: true, core: false, name: '读取其他 AI 助手的会话', summary: '持续读取本机 Claude Code、Codex、Cursor 等的会话', requires: [], default: true, client: {} },
  model_sources: { enabled: true, core: true, name: '模型来源', summary: '平台模型 + 自己的 API', requires: [], default: true },
  share_receive: { enabled: true, core: false, name: '用别人分享的算力', summary: '填口令用朋友的模型', requires: [], default: true },
  compute_share: { enabled: true, core: false, name: '分享我的算力', summary: '把这台电脑的模型分给朋友', requires: [], default: false } }
// MOCK_MODULES=full：按注册表的用途组（B 方案）补全功能表，截 设置 › 管理 / 功能详情页用（web/mock/settings-ia-shot.mjs）
if (process.env.MOCK_MODULES === 'full') {
  const m = (enabled, name, summary, group, o = {}) => ({ enabled, core: false, name, summary, requires: [], default: group !== 'experiment', group, experimental: group === 'experiment', ...o })
  Object.assign(MODULES, {
    memory: { ...m(true, '记忆', '记住你说过的事和你的偏好', 'main'), core: true }, artifacts: { ...m(true, '产物', '做好的文档、网页和文件', 'main'), core: true },
    feed: m(true, '动态', '每天替你读新闻、论文和产品发布，挑值得看的', 'main'), feed_stream: m(false, '动态无限流', '动态页往下刷不停', 'experiment'),
    goals: m(true, '目标', '长期要做成的事，助理按目标主动推进', 'main'), ideas: m(false, '点子', '目标页里的建议栏', 'experiment'),
    inspiration: m(true, '灵感', '别人怎么用助理的例子，一键直接用', 'main'), skills: m(true, '技能', '助理学会的做事方法', 'main'),
    relationships: m(true, '人物关系', '记住你提到的人和他们的关系', 'main'), trash: m(true, '回收站', '删掉的产物先放这里 30 天', 'main'),
    search: m(true, '搜索', '搜聊天、产物和记忆', 'main'),
    browser: m(true, '浏览器', '替你在网页上查资料、填表', 'assistant'), connectors: m(true, '服务', '接入邮箱、日历、网盘等', 'assistant'),
    computer_use: m(true, '操作电脑', '在你的电脑上点按钮、开应用', 'assistant'), voice_input: m(true, '语音输入', '按住麦克风说话，文字填进输入框', 'assistant'),
    cron: m(true, '定时任务', '每天、每周按时做的事', 'background'), proactive: m(true, '主动消息', '有值得说的事时主动找你', 'background'),
    im_patrol: m(true, '巡检消息', '看一眼微信等消息里有没有要你处理的', 'background'),
    ingest: m(true, '数据来源', '读取你授权的笔记、文件和聊天记录', 'sources'),
    permissions: m(true, '权限', '哪些事要先问你', 'security'), data_controls: m(true, '数据控制', '下载、恢复和重置你的数据', 'security'),
    soul: m(true, '人格', '助理的性格和说话方式', 'appearance'), companion: m(true, '陪伴与成长', '助理记得你们一起经历的事', 'appearance'),
    pupu_persona: m(false, '人设', '给助理换一个人设', 'experiment'), pupu_avatar: m(!!process.env.MOCK_DEN, '小窝', '点我的头像打开的那一页里，可以摸摸我、逗逗我，也能看到我们有多熟', 'experiment'),
    diaries: m(false, '日记', '每天替你写一篇日记', 'experiment'), workflows: m(false, '工作流', '把一件事拆成几步按顺序做', 'experiment'),
    bots: m(false, '多 Bot', '建几个不同分工的助理', 'experiment'), groups: m(false, '群聊', '几个 Bot 和你在一个群里聊', 'experiment', { requires: ['bots'] }),
  })
  for (const [k, g] of [['agent_ingest', 'sources'], ['share_receive', 'models'], ['compute_share', 'models']]) Object.assign(MODULES[k], { group: g, experimental: false, default: true })
  Object.assign(MODULES.model_sources, { group: 'models' })
}
// 共享算力（设置 › 模型、分享我的算力）：视觉检查用的假数据，覆盖正在用 / 额度用完 / 对方停止 / 已过期几种标
const sec = (off) => Math.floor((now + off * 1e3) / 1000)
const modelSources = [
  { id: 'sh1', kind: 'share', name: '小王的算力', model: 'claude-sonnet-4.5', enabled: true, cooling: false, in_use: true, mode: 'quota', limits: { total_tokens: 10_000_000, daily_tokens: 1_000_000 }, usage: { today: 128_000, total: 2_400_000 }, today_left: 872_000, today_cap: 1_000_000, expires_at: sec(30 * 86400), owner_online: true },
  { id: 'sh2', kind: 'share', name: '老李', model: 'gpt-5', enabled: true, cooling: false, in_use: false, mode: 'seat', limits: { concurrency: 1 }, usage: { today: 0, total: 0 }, state: 'daily_limit' },
  { id: 'sh3', kind: 'share', name: '测试A', model: '', enabled: true, cooling: false, in_use: false, mode: 'unlimited', limits: {}, state: 'revoked', state_msg: '分享方已停止这个共享' },
  { id: 'u1', kind: 'user', name: 'OpenAI', model: 'gpt-5-mini', preset: 'openai', base_url: 'https://api.openai.com/v1', key_hint: '9f3a', has_key: true, enabled: true, cooling: false, in_use: false },
  { id: 'platform', kind: 'platform', name: '平台模型', model: 'qwen3.6-flash', providers: ['a', 'b'], enabled: false, cooling: false, in_use: false },
]
const modelPresets = [{ id: 'openai', name: 'OpenAI', base_url: 'https://api.openai.com/v1', model: 'gpt-5-mini', key_url: 'https://platform.openai.com/api-keys' },
  { id: 'deepseek', name: 'DeepSeek', base_url: 'https://api.deepseek.com/v1', model: 'deepseek-chat', key_url: 'https://platform.deepseek.com/api_keys' }]
// 引擎自动接入（docs/design/onboarding.md §3.1，截图 mock/onboard-shot.mjs）：MOCK_NO_MODEL=1 开场没有可用来源；
// MOCK_AUTOSETUP=ok|choose|choose1|choosebad|none|failed 定 models.autosetup 的结果（默认 choose；choose1 一个候选，choosebad 一个接不上的候选；MOCK_AUTOSETUP_LAN 另定 lan:true 时的结果），
// MOCK_AUTOSETUP_MS 模拟耗时（默认 1200）；MOCK_ENGINES=off 模拟旧 Core（models.list 没有 autosetup，三个方法回 unknown_method）。
// 运行中改：GET /mock/no-model?autosetup=&lan=&ms=&engines=off&running=<毫秒> 清空来源并换成给定的设置（没给的回到环境变量的值；running：Core 自己在找这么久）
if (process.env.MOCK_NO_MODEL) modelSources.splice(0)
const EN_MOCK = process.env.MOCK_LANG === 'en'
const eng = (kind, name, host, port, models, o = {}) => ({ kind, name, base_url: `http://${host}:${port}/v1`, where: host === '127.0.0.1' ? 'local' : 'lan', host, state: 'running', models, model: models[0] ?? null, registered: false, source_id: null, n_ctx: 32768, note: '', ...o })
const engLocal = eng('ollama', 'Ollama', '127.0.0.1', 11434, ['qwen2.5:7b', 'nomic-embed-text'])
const engLan = [eng('vllm', 'vLLM', '192.168.1.20', 8000, ['Qwen/Qwen3-32B-Instruct'], { n_ctx: 131072 }), eng('ollama', 'Ollama', '192.168.1.35', 11434, ['llama3.3:70b', 'bge-m3'])] // 192.168.1.35 这台接不上（看失败说明）
const engStopped = eng('llamacpp', 'llama.cpp', '127.0.0.1', 9931, [], { state: 'stopped', n_ctx: null, note: EN_MOCK ? 'Installed but not running' : '装了，但没在运行' })
const engEnv = () => ({ autosetup: process.env.MOCK_AUTOSETUP || 'choose', lan: process.env.MOCK_AUTOSETUP_LAN || '', ms: Number(process.env.MOCK_AUTOSETUP_MS || 1200), off: process.env.MOCK_ENGINES === 'off' })
let engCfg = engEnv(), engGen = 0 // engGen：/mock/no-model 之后，之前还没回的 autosetup 不再改状态
const engMs = () => sleep(engCfg.ms)
const autosetup = { state: 'idle', last: undefined }
function engReset(q) {
  engGen++; modelSources.splice(0); autosetup.state = 'idle'; autosetup.last = undefined
  engCfg = { ...engEnv(), ...(q.get('autosetup') ? { autosetup: q.get('autosetup') } : {}), ...(q.get('lan') ? { lan: q.get('lan') } : {}), ...(q.get('ms') ? { ms: Number(q.get('ms')) } : {}), ...(q.get('engines') ? { off: q.get('engines') === 'off' } : {}) }
  if (q.get('running')) { const g = engGen; autosetup.state = 'running'; setTimeout(() => { if (g === engGen) autosetup.state = 'idle' }, Number(q.get('running'))) }
  emit('models.updated', {})
}
const modelsList = () => ({ sources: modelSources, in_use: modelSources.find((s) => s.enabled)?.id ?? null, presets: modelPresets, share: { available: true, enabled: true, relay: relayView.current, my_id: 'k3m7x7qap2wd4hrb' },
  ...(engCfg.off ? {} : { autosetup }) })
const registered = (e) => { const s = modelSources.find((x) => x.base_url === e.base_url); return { ...e, registered: !!s, source_id: s?.id ?? null } }
function adoptEngine(base_url, model) {
  const e = [engLocal, ...engLan].find((x) => x.base_url === base_url)
  const m = model || e?.model || ''
  if (!e || e.host === '192.168.1.35' || m.includes('fail')) return { saved: false, error: EN_MOCK ? 'This model does not support tool calls' : '这个模型不支持工具调用', checks: [{ id: 'reply', ok: true, ms: 1200 }, { id: 'tools', ok: false, ms: 640, error: EN_MOCK ? 'This model does not support tool calls' : '这个模型不支持工具调用' }] }
  const id = `eng_${e.kind}_${e.host.replace(/\W/g, '')}`
  if (!modelSources.some((s) => s.id === id)) modelSources.unshift({ id, kind: 'user', name: e.name, model: m, preset: 'custom', base_url, has_key: false, enabled: true, cooling: false, in_use: true })
  emit('models.updated', { order: modelSources.map((s) => s.id) })
  return { saved: true, id, name: e.name, model: m, checks: [{ id: 'reply', ok: true, ms: 1200 }, { id: 'tools', ok: true, ms: 830 }, { id: 'json_schema', ok: true, ms: 910 }] }
}
const engOn = (fn) => (p) => { if (engCfg.off) throw new RpcError('unknown_method', '未知方法'); return fn(p) }
const engineRpc = {
  'models.discover': engOn(async ({ lan } = {}) => {
    await engMs()
    return { engines: [engLocal, engStopped, ...(lan ? engLan : [])].map(registered), machine: { os: 'Ubuntu 24.04', cpu_cores: 16, mem_gb: 64, gpu_info: 'NVIDIA RTX 4090 24 GB', has_nvidia: true }, scanned_lan: !!lan, ms: 1200 }
  }),
  'models.adopt': engOn(async ({ base_url, model }) => { await engMs(); const r = adoptEngine(base_url, model); return { ...r, ...modelsList() } }),
  'models.autosetup': engOn(async ({ lan } = {}) => {
    const gen = engGen
    autosetup.state = 'running'
    await engMs()
    if (gen !== engGen) return { status: 'none', candidates: [], reason: '' }
    const want = modelSources.some((s) => s.enabled) ? 'already' : (lan && engCfg.lan) || engCfg.autosetup
    const r = want === 'ok' ? (({ id, name, model }) => ({ status: 'ok', adopted: { id, name, model, base_url: engLocal.base_url }, candidates: [], reason: '' }))(adoptEngine(engLocal.base_url))
      : want.startsWith('choose') ? { status: 'choose', candidates: want === 'choose1' ? [engLan[0]] : want === 'choosebad' ? [engLan[1]] : engLan, reason: EN_MOCK ? 'Nothing on this machine; found engines on your network' : '这台机器上没有，局域网里找到了模型引擎' }
      : want === 'failed' ? { status: 'failed', candidates: [{ ...engLocal, note: EN_MOCK ? 'qwen2.5:7b does not support tool calls' : 'qwen2.5:7b 不支持工具调用' }], reason: EN_MOCK ? 'qwen2.5:7b does not support tool calls' : 'qwen2.5:7b 不支持工具调用' }
      : want === 'already' ? { status: 'already', candidates: [], reason: '' }
      : { status: 'none', candidates: [], reason: EN_MOCK ? 'No running model engine found' : '没找到在运行的模型引擎' }
    autosetup.state = 'idle'; autosetup.last = { status: r.status, reason: r.reason, at: Date.now() }
    return r
  }),
}
const shares = [
  { share_id: 'shr_q', label: '小王', display_name: 'Yoli', status: 'active', mode: 'quota', scope: 'public', limits: { total_tokens: 10_000_000, daily_tokens: 1_000_000, expires_at: sec(30 * 86400), max_members: 5, concurrency: 3 }, today_tokens: 128_000, total_tokens: 2_400_000, members: 2, active_requests: 1, code_hint: 'FAMILIAR-…-GH78', created_at: sec(-3 * 86400) },
  { share_id: 'shr_s', label: '同事群', status: 'active', mode: 'seat', scope: 'direct', allow: ['k3m7x7qap2wd4hrb'], limits: { max_members: 1, concurrency: 1 }, today_tokens: 0, total_tokens: 56_000, members: 1, active_requests: 0, code_hint: 'FAMILIAR-…-4HRB' },
  { share_id: 'shr_l', label: '共享UI A→B/D 第二份', status: 'revoked', mode: 'quota', scope: 'public', limits: { total_tokens: 1_000_000 }, today_tokens: 102_000, total_tokens: 102_000, members: 0, code_hint: 'FAMILIAR-…-0DYC' },
  { share_id: 'shr_x', label: '旧口令', status: 'expired', mode: 'unlimited', scope: 'public', limits: { expires_at: sec(-86400) }, today_tokens: 0, total_tokens: 900_000, members: 0, code_hint: 'FAMILIAR-…-7KQ2' },
]
const shareMembers = [{ member_id: 'm1', platform: 'Android', device: '3f9c', joined_at: sec(-2 * 86400), today_tokens: 100_000, total_tokens: 1_900_000, last_at: sec(-60), active: true },
  { member_id: 'm2', platform: 'Mac', device: 'a21d', joined_at: sec(-86400), today_tokens: 28_000, total_tokens: 500_000, last_at: sec(-5 * 3600) }]
const relayView = { current: 'https://relay.familiar.example', relays: ['https://relay.familiar.example'], source: 'user', user: 'https://relay.familiar.example', recommended: { url: 'https://relay.familiar.example', name: 'Familiar 官方中继' }, editable: true }

const wfRun = { run_id: 'wr1', session_id: 'ses_wf1', name: 'compare', title: '比较 Sony XM6 和 Bose QC Ultra', description: '', saved: true, status: 'running', phase: '分头查', agents_done: 1, agents_total: 3,
  agents_estimate: 3, args: {}, result: null, summary: '', error: null, resumed_from: null, approval_id: null, created_at: now - 300e3, started_at: now - 290e3, ended_at: null, duration_ms: 290e3 }
const wfSteps = [{ step_id: 's1', seq: 1, phase: '分头查', label: '查 Sony XM6', status: 'done', cached: false, session_id: null, output: null, error: null, duration_ms: 95e3 },
  { step_id: 's2', seq: 2, phase: '分头查', label: '查 Bose QC Ultra', status: 'running', cached: false, session_id: null, output: null, error: null, duration_ms: 80e3 }]

// ---------- 方法 ----------
class RpcError extends Error { constructor(code, message) { super(message); this.code = code } }
const need = (v, what) => { if (v == null) throw new RpcError('not_found', `${what} 不存在`); return v }
if (FIRST) history[MAIN].splice(0) // 上面的主动消息种子也清掉：主聊天一条都没有
if (!polish && !process.env.MOCK_EMPTY) {
  const session_id = 'ses_archived_trip'
  const updated_at = iso(now - 9 * 86400e3)
  sessions.push({ session_id, kind: 'side', title: EN ? 'A quiet weekend in Suzhou' : '苏州周末散步路线', updated_at, archived: true })
  history[session_id] = [
    { message_id: 'trip_question', role: 'user', text: EN ? 'Where can we walk after visiting the museum?' : '逛完博物馆，附近去哪里散步？', presentations: [], created_at: iso(msOf(updated_at) - 6e3) },
    { message_id: 'trip_reply', role: 'assistant', text: EN ? 'Walk along Pingjiang Road and stop for tea by the canal.' : '沿平江路往南走，累了就找家临河的茶馆坐坐。', presentations: [], created_at: updated_at },
  ]
}
// MOCK_EMPTY=1：除主聊天外各列表都空，看空态（web/mock/allpages-shot.mjs）
if (process.env.MOCK_EMPTY) {
  for (const a of [feed, ideas, goals, tasks, artifacts, browserSessions, feedMentions, exits]) a.splice(0)
  memory.USER = '# USER\n'
  memory.MEMORY = '# MEMORY\n'
  sessions.splice(0, sessions.length, ...sessions.filter((s) => s.kind === 'main'))
  for (const k of Object.keys(history)) if (k !== MAIN) delete history[k]
  history[MAIN].splice(0)
}
// 与 Core 的列表和预览共用同一份文件信息。语言和主动发现样例在这里已填好。
for (const a of artifacts) {
  const [type, ext, mime, viewer] = a.kind === 'image' ? ['image', 'svg', 'image/svg+xml', 'image']
    : a.kind === 'html' ? ['web', 'html', 'text/html', 'html'] : ['doc', 'md', 'text/markdown', '']
  if (a.kind === 'image') a.content = decodeURIComponent(a.content.split(',', 2)[1])
  a.file = { artifact_id: a.artifact_id, name: `${a.title}.${ext}`, type, ext, mime, viewer,
    size: Buffer.byteLength(a.content), mtime: Date.parse(a.created_at), url: `/v1/artifacts/${a.artifact_id}/file` }
}
// 演示核按本地日期固定穿搭，同日所有连接实时收到换装事件。
const wardrobe = new Map()
const outfits = ['00-white', '01-bare', '02-dots', '03-sprinkles', '04-gingham', '05-stars', '06-plaid', '07-crayon', '08-monochrome', '09-stickers', '10-leopard', '11-christmas', '12-new-year']
function lookFor(date) {
  const day = Date.parse(date + 'T00:00:00Z') / 864e5
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date) || !Number.isInteger(day) || iso(day * 864e5).slice(0, 10) !== date) throw new RpcError('bad_request', '日期无效')
  if (!wardrobe.has(date)) {
    const index = ((day % 10) + 10) % 10
    const holiday = /-12-2[45]$/.test(date) ? 11 : date.endsWith('-01-01') ? 12 : 0
    const mood = holiday ? 'excited' : ['happy', 'thinking', 'playful', 'proud', 'sleepy', 'excited', 'listening', 'surprised', 'working', 'playful'][index]
    wardrobe.set(date, { date, mood, outfit: outfits[holiday || [2, 4, 3, 5, 0, 7, 6, 9, 8, 10][index]], manual: false, rev: 1 })
  }
  return wardrobe.get(date)
}
const methods = {
  'wardrobe.get': ({ date }) => lookFor(date),
  'wardrobe.wear': ({ date, outfit }) => {
    if (!outfits.includes(outfit)) throw new RpcError('bad_request', '造型无效')
    const last = lookFor(date)
    if (last.manual && last.outfit === outfit) return last
    const look = { ...last, outfit, manual: true, rev: last.rev + 1 }
    wardrobe.set(date, look)
    emit('wardrobe.updated', look)
    return look
  },
  'home.first_screen': () => firstScreen(),
  'proactive.discover.list': ({ exit, goal_id }) => ({ items: exits.filter((x) => x.exit !== 'notice' && (!exit || x.exit === exit) && (!goal_id || x.goal_id === goal_id) && x.status !== 'undone') }),
  'proactive.card.review': ({ item_id }) => {
    const item = need(exits.find(x => x.item_id === item_id), '条目')
    if (item.status !== 'new' || item.card_revision || item.action_snapshot) return { item, reviewed: false }
    const { button, seen, did, topic, exit, status } = item
    item.card_revision = 1
    item.action_snapshot = { action: button.action, instruction: item.do ?? '', button_label: button.label, seen, did, topic, exit }
    emit('proactive.card.updated', { item_id, exit, status })
    return { item, reviewed: true }
  },
  'proactive.card.act': ({ item_id, action }) => {
    const it = need(exits.find((x) => x.item_id === item_id), '条目')
    if (action !== 'no' && action !== it.button.action) throw new RpcError('bad_request', 'action 不是这条的')
    it.status = action === 'no' ? 'declined' : 'acted'; it.acted_at = Date.now()
    emit('proactive.card.updated', { item_id, exit: it.exit, status: it.status })
    return { item: it, ...(action === 'open' ? { file: it.file } : {}), ...(action === 'confirm' || action === 'go' ? { session_id: MAIN } : {}) }
  },
  'proactive.plan.get': ({ goal_id }) => ({ plan: goal_id === pwPlan.goal_id ? pwPlan : null }),
  'chat.stream': ({ text, session_id, side, inspiration_ids }) => {
    let sid = session_id || MAIN
    if (side) {
      sid = nid('ses')
      sessions.push({ session_id: sid, title: String(text).slice(0, 18), kind: 'side', updated_at: iso(Date.now()) })
      history[sid] = []
      emit('sessions.updated', { session_id: sid, change: 'created', kind: 'side' })
    }
    need(history[sid], '会话')
    const uid = nid('msg') // 同真 Core：ack 的 message_id 就是随后 delta.message_start(user) 的 id，端上不会画成两条
    setTimeout(() => streamReply(sid, String(text), uid, !side && !inspiration_ids && /清单|checklist/i.test(String(text)) ? briefFor(String(text)) : null), 10)
    return { message_id: uid, session_id: sid }
  },
  'chat.stream.snapshot': ({ session_id, message_id, request_id }, ws) => {
    if (!session_id || !message_id || !request_id) throw new RpcError('bad_request', '缺少快照参数')
    if (!ws.streamRequests) throw new RpcError('stream_client_required', '需要支持流式回复的连接')
    const msg = need(history[session_id]?.find((m) => m.message_id === message_id && m.role === 'assistant'), '消息')
    const { epoch, turn_id, generation, text } = msg
    const snapshot = { type: 'stream.snapshot', epoch, session_id, turn_id, message_id, generation, request_id }
    const end = Buffer.byteLength(text)
    if (!msg.streaming) return { ...snapshot, state: msg.status ?? 'complete', channels: {}, channel_ends: { text: end } }
    ws.streamRequests.set(message_id, request_id)
    return { ...snapshot, state: 'streaming', channels: { text: { text, end } } }
  },
  'chat.option.select': ({ session_id, presentation_id, index, option_id }) => {
    const pid = presentation_id || String(option_id).split(':').slice(0, -1).join(':')
    let host, pres
    for (const [sid, list] of Object.entries(history)) for (const m of list) for (const p of m.presentations) if (p.presentation_id === pid) { host = { sid, m }; pres = p }
    need(pres, '选项卡')
    if (pres.state?.selectedText) throw new RpcError('bad_request', '这张卡已经选过了')
    const sid = session_id || host.sid
    if (active(sid).length) throw new RpcError('busy', '会话正在回复')
    const opts = pres.data.options || []
    const i = option_id ? opts.findIndex((o) => o.option_id === option_id) : Number(index) - 1
    const o = need(opts[i], '选项')
    const text = typeof o === 'string' ? o : o.text
    pres.state = { selectedText: text, selectedIndex: i + 1, selectedOptionId: o.option_id ?? null, selectedAt: Date.now() }
    emit('delta.presentation', { session_id: sid, host_message_id: host.m.message_id, presentation_id: pid, kind: 'option', data: pres.data, state: pres.state, update: true })
    setTimeout(() => streamReply(sid, text), 10)
    return { message_id: nid('msg'), session_id: sid, text, state: pres.state }
  },
  'chat.cancel': ({ session_id }) => { const s = active(session_id || MAIN).at(-1); if (s) s.cancelled = true; return {} },
  'brief.get': ({ session_id }) => snapshot(session_id || MAIN),
  // 卡上改了理解：停下这一轮，按改过的重来（新一轮里条是「按你改的」）
  'brief.revise': ({ session_id, input_message_id, goal, assumptions, note }) => {
    const sid = session_id || MAIN
    if (!input_message_id) throw new RpcError('bad_request', '缺少输入消息编号')
    const turn = need(active(sid).find((s) => s.brief?.input_message_id === input_message_id), '进行中的任务理解')
    const old = turn.brief
    const b = { ...old, ...(goal ? { goal } : {}), ...(assumptions ? { assumptions } : {}), by: 'user', revision: old.revision + 1, updated_at: Date.now() }
    const text = (EN ? `Redo it with this understanding:\nGoal: ${b.goal}` : `按这个理解重新来：\n目的：${b.goal}`) + (note ? (EN ? `\nAlso: ${note}` : `\n补充：${note}`) : '')
    turn.cancelled = true
    briefsChanged(sid)
    const uid = nid('msg')
    setTimeout(() => streamReply(sid, text, uid, b), 10)
    return { message_id: uid, session_id: sid, user_text: text }
  },
  // 心情（B:react-ui 本地验收用）：只改 by:user 那一项，null 撤销；发 message.reaction 覆盖整组
  'messages.react': ({ message_id, emoji }) => {
    let hit, sid
    for (const [k, list] of Object.entries(history)) for (const m of list) if (m.message_id === message_id) { hit = m; sid = k }
    need(hit, '消息')
    const rs = (hit.reactions || []).filter((r) => r.by !== 'user')
    if (emoji) rs.unshift({ by: 'user', emoji })
    hit.reactions = rs
    emit('message.reaction', { session_id: sid, message_id, message_role: hit.role, by: 'user', emoji: emoji ?? null, reactions: rs })
    return { message_id, reactions: rs }
  },
  'chat.history': ({ session_id, limit = 50, before, cleared }) => {
    const sid = session_id || MAIN
    let list = need(history[sid], '会话')
    const c = clears.get(sid)
    if (before) { const i = list.findIndex((m) => m.message_id === before); list = i >= 0 ? list.slice(0, i) : list }
    const pre = (m) => c && msOf(m.created_at) <= c.at
    const whole = !c || cleared === true || (before && list.length && pre(list[list.length - 1]))
    const out = (whole ? list : list.filter((m) => !pre(m))).slice(-limit).map((m) => (pre(m) ? { ...m, cleared: true } : m))
    return { messages: out, has_more: whole ? list.length > limit : false, cleared_at: c?.at ?? null, clear_id: c?.id ?? null, undo_left_ms: undoLeft(c) }
  },
  // 清空对话（chat.clear，同 Core chat_clear.py 的形状；没办完的事这里不模拟）
  'chat.clear.preview': ({ session_id }) => ({ session_id: session_id || MAIN, busy: active(session_id || MAIN).length > 0, queued: 0, open: 0 }),
  'chat.clear': ({ session_id }) => {
    const sid = session_id || MAIN
    need(history[sid], '会话')
    for (const s of active(sid)) s.cancelled = true
    const last = Math.max(0, ...history[sid].map((m) => msOf(m.created_at)))
    const prev = clears.get(sid)
    const c = { id: nid('clr'), at: Math.max(Date.now(), last + 1), t: Date.now(), prev: prev ? { ...prev, prev: undefined } : null }
    clears.set(sid, c)
    const out = { session_id: sid, clear_id: c.id, cleared_at: c.at, kept: [], undo_left_ms: undoLeft(c) }
    emit('chat.cleared', out); emit('sessions.updated', { session_id: sid, change: 'cleared' })
    return out
  },
  'chat.clear.undo': ({ session_id, clear_id }) => {
    const sid = session_id || MAIN
    const c = clears.get(sid)
    if (!c || c.id !== clear_id) throw new RpcError('not_found', '这次清空已经撤销过')
    if (c.prev) clears.set(sid, c.prev); else clears.delete(sid)
    const out = { session_id: sid, clear_id: c.prev?.id ?? null, cleared_at: c.prev?.at ?? null, kept: [], undo_left_ms: undoLeft(c.prev), undone: true }
    emit('chat.cleared', out); emit('sessions.updated', { session_id: sid, change: 'cleared' })
    return out
  },
  // 跨会话通信 session_comm
  'comm.linked': ({ session_id }) => {
    if (!COMM_ON) throw Object.assign(new Error('跨会话通信没开'), { code: 'module_disabled' })
    const rows = { [MAIN]: [['ses_report', '写周报', 'side', 4, 2], ['ses_data', '查资料', 'side', 2, 10]], ses_report: [[MAIN, '主要聊天', 'main', 4, 2]], ses_data: [[MAIN, '主要聊天', 'main', 2, 10]] }[session_id] || []
    return { sessions: rows.map(([sid, title, kind, count, min]) => ({ session_id: sid, title, kind, address: sid === MAIN ? 'main' : title, archived: false, last_at: now - min * 60e3, count })) }
  },
  // 设置根页行定义：真 Core 读 core/src/pam/modules/settings_rows.toml；mock 用 python 的 tomllib 读同一份，行定义变了截图检查自动跟（没有 python3 就回空，同旧行为）
  'settings.rows': () => {
    try {
      const toml = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', '..', 'core', 'src', 'pam', 'modules', 'settings_rows.toml')
      const py = 'import sys,json,tomllib;d=tomllib.load(open(sys.argv[1],"rb"));print(json.dumps({"sections":[{"id":s["id"],"rows":s["rows"]} for s in d.get("section",[])],"subpages":d.get("subpage",[])}))'
      // 系统 python3 可能是 3.10（没有 tomllib）：先试 Core 自己的 venv，再试 python3.12 / python3
      const root = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', '..')
      for (const py3 of [path.join(root, 'core', '.venv', 'bin', 'python'), 'python3.12', 'python3.13', 'python3']) {
        try { return JSON.parse(execFileSync(py3, ['-c', py, toml], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] })) } catch { /* 下一个 */ }
      }
    } catch { /* 落到下面的空表 */ }
    return { sections: [], subpages: [] }
  },
  'modules.list': () => ({ modules: MODULES }),
  // 技能页、工作流页：视觉检查用的假数据（页头、列表、运行详情）
  'skills.list': () => ({ skills: [
    { name: 'web-research', ui_title: '查资料', ui_summary: '我会先搜几家来源，对照着说结论和出处。', learned: false, builtin: true, amends: null, status: 'active' },
    { name: 'weekly-report', ui_title: '写周报', ui_summary: '我会按你习惯的三段写：做了什么、卡在哪、下周计划。', learned: true, builtin: false, amends: null, status: 'active' },
    { name: 'trip-plan', ui_title: '排行程', ui_summary: '我会先问清日期和预算，再按天排。', learned: false, builtin: false, amends: null, status: 'active' } ] }),
  'workflows.list_saved': () => ({ workflows: [
    { name: 'compare', title: '比较几款产品', description: '分头查每一款，最后汇总成表格', phases: [{ title: '分头查' }, { title: '汇总' }], args: [{ name: 'items', required: true }], agents_estimate: 4, error: null, last_run: { run_id: 'wr1', status: 'done', at: now - 3600e3 } } ] }),
  'workflows.runs': () => ({ runs: [wfRun] }),
  'workflows.run_detail': () => ({ run: wfRun, phases: [{ title: '分头查', steps: wfSteps }, { title: '汇总', steps: [] }], steps: wfSteps, log: '' }),
  // 管理页功能开关：关掉 / 撤销（同 Core modules.set 回包形状，不算依赖）
  'modules.set': ({ id, enabled }) => {
    const m = need(MODULES[id], '模块')
    const changed = m.enabled === enabled ? [] : [id]
    m.enabled = enabled
    if (changed.length) emit('modules.updated', { changed, modules: MODULES })
    return { id, enabled, changed, dependents_disabled: [], requirements_enabled: [], modules: MODULES }
  },
  'sessions.list': ({ limit = 61, archived = false } = {}) => {
    const rows = sessions.filter(s => !!s.archived === archived)
    return { sessions: (polish ? rows.slice(0, limit) : rows).map(x => ({ ...x, is_primary: x.kind === 'main', listed: true })),
      ...(polish ? { truncated: rows.length > limit } : {}) }
  },
  'sessions.get': ({ session_id }) => { const x = need(sessions.find((y) => y.session_id === session_id), '会话'); return { ...x, is_primary: x.kind === 'main', listed: true } }, // sidechat S-18 标题行
  // MOCK_FEED=empty：看空态；MOCK_OLD_CORE=1：不带 deletable，看老 Core 上不出删除
  'feed.list': ({ day: d }) => {
    const editions = process.env.MOCK_FEED === 'empty' ? [] : feed.filter((e) => !d || e.day === d)
      .map((e) => ({ ...e, units: e.units.map((u) => (process.env.MOCK_OLD_CORE ? u : { ...u, deletable: true })) }))
    const byDay = new Map()
    for (const { day, edition_id } of editions) {
      if (!byDay.has(day)) byDay.set(day, [])
      byDay.get(day).push(edition_id)
    }
    const days = [...byDay].sort(([a], [b]) => b.localeCompare(a)).map(([day, edition_ids]) => ({ day, edition_ids }))
    return { editions, days }
  },
  'feed.unit.delete': ({ unit_id }) => {
    for (const e of feed) e.units = e.units.filter((u) => u.unit_id !== unit_id)
    emit('feed.updated', { unit_id, change: 'unit_deleted' })
    return { unit_id }
  },
  'feed.prompt.get': () => ({ prompts: feedPrompts }),
  'feed.prompt.update': ({ name = 'default', prompt }) => { feedPrompts = feedPrompts.map((p) => (p.name === name ? { ...p, prompt } : p)); if (!feedPrompts.some((p) => p.name === name)) feedPrompts.push({ name, prompt }); return { prompts: feedPrompts } },
  'feed.regenerate': async ({ kind = 'manual' }) => {
    // 同真 Core：等生成完才返回（这里 4 s）
    const edition_id = nid('ed')
    emit('feed.updated', { edition_id, status: 'generating' })
    await sleep(Number(process.env.MOCK_REGEN_MS || 4000))
    feed.unshift({ edition_id, kind, day: day(0), units: [{ unit_id: nid('u'), title: '刚刚生成：Muse 桌面端支持旁聊', body: '主要聊天之外可以开多条旁聊，互不干扰。', beat: 'AI agent', stake_type: '产品发布', sources: [{ title: 'Meta Newsroom', url: 'https://example.com/f' }], why_did_i_see_this: '你在照搬 Muse。', verify_hint: '', reaction: null, seen: false }] })
    emit('feed.updated', { change: 'edition_created', edition_id, kind, units: 1, status: 'ready' })
    return { edition_id }
  },
  // 真 Core 用模型解读表情（feed.reaction_read）；mock 按表情给一句固定回执，便于看界面
  'feed.unit.reaction': ({ unit_id, reaction }) => {
    for (const e of feed) for (const u of e.units) if (u.unit_id === unit_id) u.reaction = reaction
    if (!reaction) return { reaction: null }
    const less = ['👎', '🙄', '😴', '🤮'].includes(reaction), neutral = ['😢', '🤔'].includes(reaction)
    const receipt = process.env.MOCK_LANG === 'en' ? (less ? 'Noted: less like this' : neutral ? 'Got it, no change to your feed' : 'Noted: more like this') : (less ? '记下了：这类会少推一些' : neutral ? '收到，不影响推荐' : '记下了：这类会多推一些')
    return { reaction, reading: { signal: less ? 'less' : neutral ? 'neutral' : 'more', target: 'topic', strength: 0.6, meaning: '', receipt } }
  },
  'feed.mentions.list': () => ({ mentions: feedMentions }),
  'feed.mentions.delete': ({ mention_id }) => { feedMentions = feedMentions.filter((m) => m.mention_id !== mention_id); return {} },
  'feed.units.seen': ({ unit_ids = [] }) => { for (const e of feed) for (const u of e.units) if (unit_ids.includes(u.unit_id)) u.seen = true; return {} },
  'feed.unit.discuss': ({ unit_id }) => {
    const u = need(feed.flatMap((e) => e.units).find((x) => x.unit_id === unit_id), '单元')
    const sid = nid('ses')
    sessions.push({ session_id: sid, title: `讨论：${u.title}`, kind: 'discuss', updated_at: iso(Date.now()) })
    history[sid] = [{ message_id: nid('msg'), role: 'assistant', text: `我们来聊聊「**${u.title}**」。\n\n${u.body}\n\n你想从哪个角度看？`, presentations: [], created_at: iso(Date.now()) }]
    emit('sessions.updated', { session_id: sid, change: 'created', kind: 'discuss' })
    return { session_id: sid }
  },
  'ideas.list': () => ({ ideas }),
  'ideas.execute': async ({ idea_id }) => {
    await sleep(Number(process.env.MOCK_EXEC_MS || 0))
    const i = need(ideas.find((x) => x.idea_id === idea_id), '点子'); i.status = 'executed'
    const sid = nid('ses')
    sessions.push({ session_id: sid, title: i.title, kind: 'idea', updated_at: iso(Date.now()) })
    history[sid] = []
    setTimeout(() => streamReply(sid, `执行点子：${i.title}`), 10)
    emit('ideas.updated', { idea_id })
    return { session_id: sid }
  },
  'ideas.feedback': ({ idea_id, kind }) => { const i = need(ideas.find((x) => x.idea_id === idea_id), '点子'); if (kind === 'dismiss') i.status = 'dismissed'; return {} },
  'goals.list': ({ status, source } = {}) => ({ goals: goals.filter((g) => (status === 'all' || (g.status || 'active') === (status || 'active')) && (!source || (g.source || 'user_goal') === source)) }),
  'goals.get': ({ goal_id }) => ({ goals: [need(goals.find((g) => g.goal_id === goal_id), '目标')] }),
  'tasks.list': (_, ws) => ({ tasks: tasks.map((t) => demoTask(t, ws.tz)) }),
  'tasks.runs': ({ job_id }, ws) => {
    const t = demoTask(need(tasks.find((x) => x.job_id === job_id), '任务'), ws.tz)
    return { task: { ...t, ...(t.is_heartbeat ? { checklist } : {}) }, runs: runs[job_id] ?? [] }
  },
  'tasks.update': ({ job_id, enabled }, ws) => {
    const t = need(tasks.find((x) => x.job_id === job_id), '任务')
    if (typeof enabled !== 'boolean') throw new RpcError('bad_request', 'enabled')
    Object.assign(t, { enabled, state: t.state === 'running' ? 'running' : enabled ? 'active' : 'paused' })
    emit('tasks.updated', { job_id, change: 'updated' })
    return { task: demoTask(t, ws.tz) }
  },
  'tasks.run': ({ job_id }) => {
    const t = need(tasks.find((x) => x.job_id === job_id), '任务')
    if (t.state === 'running') throw new RpcError('busy', 'running')
    const run = { run_id: nid('run'), job_id, trigger: 'manual', attempt: 1, status: 'running', scheduled_for: null, started_at: Date.now(), finished_at: null, result: '', error: null, session_id: null, message_id: null }
    ;(runs[job_id] ??= []).unshift(run)
    t.last_run = { run_id: run.run_id, status: 'running', at: run.started_at }
    t.state = 'running'
    emit('tasks.updated', { job_id, run_id: run.run_id, change: 'run_started' })
    setTimeout(() => botMessage(job_id, run), Number(process.env.MOCK_RUN_MS || 3500))
    return { run_id: run.run_id }
  },
  'tasks.delete': ({ job_id }) => { const i = tasks.findIndex((t) => t.job_id === job_id); need(i >= 0 ? 1 : null, '任务'); if (tasks[i].is_heartbeat) throw new RpcError('bad_request', 'builtin'); tasks.splice(i, 1); emit('tasks.updated', { job_id }); return {} },
  'artifacts.list': () => ({ artifacts: artifacts.map(({ content, file, ...a }) => ({ ...a, ...file })) }),
  // 回收站：移进 / 恢复（只在内存里挪，回包同 Core 形状）
  'artifacts.trash': ({ artifact_id }) => { const i = artifacts.findIndex((a) => a.artifact_id === artifact_id); need(i >= 0 ? 1 : null, '构件'); const [a] = artifacts.splice(i, 1); trashed.push(a); emit('artifacts.updated', { artifact_id, change: 'removed' }); return { artifact_id, title: a.title, trashed_at: Date.now(), purge_after: Date.now() + 30 * 86400e3 } },
  'trash.restore': ({ artifact_id }) => { const i = trashed.findIndex((a) => a.artifact_id === artifact_id); need(i >= 0 ? 1 : null, '构件'); artifacts.push(...trashed.splice(i, 1)); emit('artifacts.updated', { artifact_id, change: 'restored' }); return {} },
  'artifacts.get': ({ artifact_id }) => ({ ...need(artifacts.find((a) => a.artifact_id === artifact_id), '构件') }),
  'approvals.list': () => ({ approvals }),
  'approval.decide': ({ approval_id, decision, body }) => {
    const a = need(approvals.find((x) => x.approval_id === approval_id), '审批')
    approvals = approvals.filter((x) => x !== a)
    emit('approval.decided', { ...a, status: decision.startsWith('allow') ? 'approved' : 'denied', decision })
    const sid = a.session_id || MAIN
    const mid = nid('msg')
    const allowed = decision.startsWith('allow')
    const t = allowed ? `已发送${body ? '（按你改过的正文）' : ''}：\n\n> ${body ?? a.card.body}` : '好的，没有发送。'
    history[sid].push({ message_id: mid, role: 'assistant', text: t, presentations: [], created_at: iso(Date.now()) })
    emit('delta.message_start', { session_id: sid, message_id: mid, role: 'assistant' })
    emit('delta.message_done', { session_id: sid, message_id: mid, status: 'complete', text: t })
    emit('delta.turn_done', { session_id: sid, status: 'done' })
    return {}
  },
  'memory.list': () => {
    const text = memory.USER.replace(/^# .*\n/, '').trim()
    const entries = memory.MEMORY.split('\n').flatMap((line, i) => {
      const raw = line.trim()
      return !raw || raw.startsWith('#') ? [] : [{ line: i + 1, raw, text: raw.replace(/^[-*] /, ''), section: '', orphan: false }]
    })
    return { hash: createHash('sha256').update(memory.MEMORY).digest('hex'), profile: { text, empty: !text },
      about: { text: '', updated_at: null, auto: true, sentences: [] }, entries }
  },
  'memory.files.get': ({ name }) => ({ content: need(memory[name], '记忆文件') }),
  'memory.files.put': ({ name, content }) => { need(memory[name], '记忆文件'); memory[name] = content; return {} },
  // 设置 › 添加我的服务器 的「测试并完成」：model 名带 fail 时 tools 失败（看错误展示），否则三项都过
  'models.test': ({ model = '' }) => model.includes('fail')
    ? { ok: false, error: '模型不支持工具调用', checks: [{ id: 'reply', ok: true, ms: 1200 }, { id: 'tools', ok: false, ms: 640, error: '模型不支持工具调用', error_detail: 'HTTP 400 {"error":"tool_choice is not supported"}' }, { id: 'json_schema', ok: true, ms: 900 }] }
    : { ok: true, checks: [{ id: 'reply', ok: true, ms: 1200 }, { id: 'tools', ok: true, ms: 830 }, { id: 'json_schema', ok: true, ms: 910 }] },
  'models.set': ({ model = '' }) => ({ saved: !model.includes('fail'), id: 'u1', ok: true, checks: [] }),
  // MOCK_NO_MODEL=1：没有可用的模型，主聊天输入框上方出「还没有可用的模型」条（mock/brief-bar-shot.mjs 看几条叠在一起）
  'models.list': () => modelsList(),
  ...engineRpc,
  'models.order': () => ({}),
  'models.share_known': () => ({ known: false }),
  'models.share_quota': () => ({}),
  'models.share_redeem': ({ code }) => ({ ok: true, id: 'sh_new', added: true, mode: 'quota', label: 'Yoli', models: ['claude-sonnet-4.5'], limits: { total_tokens: 10_000_000, expires_at: sec(30 * 86400) }, usage: { today: 0 }, today_left: null, owner_online: true, code }),
  'share.list': () => ({ shares, relay: { configured: true, connected: true }, host: { max_shared_concurrency: 3, active_requests: 1 } }),
  'share.usage': () => ({ member_usage: shareMembers }),
  'share.create': ({ mode = 'quota', scope = 'public', limits = {} }) => {
    const s = { share_id: nid('shr'), label: '', status: 'active', mode, scope, limits, today_tokens: 0, total_tokens: 0, members: 0, code_hint: 'FAMILIAR-…-GH78' }
    shares.unshift(s); setTimeout(() => emit('share.updated', {}), 0); return { ...s, code: 'FAMILIAR-AB12-CD34-EF56-GH78' }
  },
  'share.relay.get': () => relayView,
  'share.revoke': ({ share_id }) => { need(shares.find((s) => s.share_id === share_id), '分享').status = 'revoked'; emit('share.updated', {}); return {} },
  'share.kick': ({ member_id }) => { need(shareMembers.find((m) => m.member_id === member_id), '接收方').kicked_at = sec(0); emit('share.updated', {}); return {} },
  'node.register': () => ({}),
  'devices.list': () => ({ devices }),
  // 首屏互装建议（core/src/pam/datalife/install_hint.py）：MOCK_NO_PHONE=1 当作还没有手机，看电脑端那张卡
  'home.install_hint': ({ want }) => installHint(want),
  'home.install_hint.dismiss': ({ want }) => { hintDismissed.add(want); emit('home.updated', { change: 'install_hint' }); return installHint(want) },
  'devices.pairing.create': () => ({ token: 'mock-pair', expires_in: 300, link: 'familiar://join#mock-pair', roster: [{ url: 'http://192.168.1.20:18810', kind: 'lan' }] }),
  // MOCK_AVATAR_OLD=1：模拟还没升级的 Core / 旧覆盖文件——发来的全是旧形象的键（style.name = "pupu" 等），界面应照常显示 mili
  'design.policy.get': (p) => { if (p?.domain !== 'avatar') throw new RpcError('not_found', p?.domain); return { domain: 'avatar', values: process.env.MOCK_AVATAR_OLD ? { style: { name: 'pupu' }, shape: { body_w: 70 }, palette: { light: { body_top: '#FFFFFF' } }, mood: { excited: { fx: 'stars' } } } : {}, source: process.env.MOCK_AVATAR_OLD ? 'override' : 'package', rev: 'mock' } },
  'core.status': () => ({ core_id: CORE_ID, role: ROLE, models: { chat: 'claude-sonnet-4.5', subagent: 'gpt-5-mini', compaction: 'gemini-2.5-flash' }, relay_ok: true, features: { reactions: true }, reactions: { tray: ['👍', '❤️', '😂', '😮', '😢', '🙏'] }, peers: [{ core_id: 'mac-local', role: 'local', url: 'http://127.0.0.1:18810', online: true }] }),
  'browser.sessions': () => ({ sessions: browserSessions }),
  // 云电脑页「项目与网页」（MVP T7-8）：MOCK_EMPTY=1 时没有项目
  'projects.list': () => ({ where: process.env.MOCK_LANG === 'en' ? 'cloud computer' : '云电脑', projects: process.env.MOCK_EMPTY ? [] : cloudProjects }),
  'projects.versions': ({ id }) => {
    const p = need(cloudProjects.find((x) => x.id === id), '项目')
    const n = p.versions_total, tok = p.project_dir.split('/')[1]
    const versions = Array.from({ length: n }, (_, i) => n - i).map((v) => p.type === 'site'
      ? { version: v, at: p.updated_at - (n - v) * 5400e3, kind: v === 1 ? 'created' : v === 3 ? 'reverted' : 'edited', ...(v === 3 ? { reverted_to: 1 } : {}),
          change: v === 1 ? {} : { files: [{ file: v % 2 ? 'style.css' : 'game.js', change: 'modified', added: v + 1, removed: 1 }], files_total: 1 }, ...(v === n ? { current: true } : {}),
          url: `/v1/sites/${tok}/@${v}/index.html`, open_url: `https://familiar.example.org/v1/sites/${tok}/@${v}/index.html` }
      : { version: v, at: p.updated_at - (n - v) * 7200e3, message: ['初始化项目', '加命令行参数', '修好日期解析', '补测试'][v - 1] || `第 ${v} 次提交`, ...(v === n ? { current: true } : {}) })
    return { id, type: p.type, name: p.name, artifact_id: p.artifact_id, total: n, versions }
  },
  'browser_task.takeover': ({ browser_task_id }) => { need(browserSessions.find((b) => b.browser_task_id === browser_task_id), '浏览器任务'); return {} },
  'browser_task.stop': ({ browser_task_id }) => { const b = need(browserSessions.find((x) => x.browser_task_id === browser_task_id), '浏览器任务'); b.status = 'stopped'; return {} },
  'client.invoke.result': () => ({}),
  'onboarding.state': (p) => guideState(p, 'answered'),
  'onboarding.complete': (p) => guideState(p, 'completed'),
  'onboarding.reopen': (p) => guideState(p, 'reopened'),
  // 称呼（naming.py）+ 第一分钟的三个问题（intro.py，docs/design/portrait.md §B）：MOCK_NAMING=1 看首次引导，否则算问过；MOCK_NAMING=old 看老 Core（不回 questions）
  'naming.get': ({ lang, hint = '' } = {}) => namingState(lang, hint),
  'naming.set': ({ lang, hint = '', user_name, assistant_name, answers, device } = {}) => {
    for (const [k, v] of Object.entries(answers ?? {})) { // 同真 Core：问题或选项不认识整份不写
      const q = QUESTIONS.find((x) => x.id === k)
      if (!q || (v !== '' && !q.options.some((o) => o[0] === v))) throw new RpcError('bad_request', `${k} 没有这个选项：${v}`)
    }
    naming.asked = true
    if (user_name !== undefined) naming.user = user_name
    if (assistant_name !== undefined) naming.assistant = assistant_name || 'mili'
    Object.assign(naming.answers, answers ?? {})
    if (device) naming.device = device
    if (process.env.MOCK_LOG) console.log('naming.set', JSON.stringify({ user_name, assistant_name, answers, device }))
    return { ...namingState(lang, hint), changed: [] }
  },
}
const QUESTIONS = [
  { id: 'focus', title: ['最想让我帮你哪类事？', 'What should I help you with most?'], options: [['work', '工作和项目', 'Work and projects'], ['study', '学习和研究', 'Study and research'], ['life', '生活琐事（购物、出行、账单）', 'Everyday life (shopping, trips, bills)'], ['code', '写代码', 'Coding'], ['chat', '先随便聊聊', 'Just chat for now']] },
  { id: 'proactive', title: ['我可以多主动找你？', 'How often may I reach out?'], options: [['more', '有发现就告诉我', 'Tell me whenever you find something'], ['some', '一天几条就好', 'A few a day'], ['few', '少一点', 'Keep it rare'], ['urgent', '只说急事', 'Urgent things only']] },
  { id: 'style', title: ['我回答你的时候', 'When I answer you'], options: [['brief', '简短直接，先说结论', 'Short and direct, conclusion first'], ['detail', '讲清楚来龙去脉', 'Explain the reasoning and background'], ['casual', '轻松一点，像朋友', 'Relaxed, like a friend']] },
]
// 没走首次引导（MOCK_NAMING 没设）时当作之前答过两题，设置 › 称呼 里能看到选中和没选的样子
const naming = { asked: !process.env.MOCK_NAMING, user: '', assistant: 'mili', answers: process.env.MOCK_NAMING ? {} : { focus: 'work', style: 'brief' }, device: null }
// bare 同时承载已完成引导的空态和「重看引导」的称呼页，默认收起。与 Core 一样，重看保留答过的屏。
const guideSteps = ['naming', 'connect', 'model', 'permissions']
const guideAnswers = new Set()
let guideCompletedAt = iso(now)
function guideState({ version = 1, answer, step }, change) {
  if (version !== 1) throw new RpcError('bad_request', '引导版本只能是 1')
  const id = answer ?? step
  const answered = (s) => guideAnswers.has(s) || (s === 'naming' && naming.asked)
  let changed = false
  if (change === 'answered' && id !== undefined) {
    if (!guideSteps.includes(id)) throw new RpcError('bad_request', '未知的引导步骤')
    if (!answered(id)) { guideAnswers.add(id); changed = true }
  } else if (change === 'completed' && !guideCompletedAt) {
    guideCompletedAt = iso(Date.now()); changed = true
  } else if (change === 'reopened' && guideCompletedAt) {
    guideCompletedAt = null; changed = true
  }
  const state = { version, answered: guideSteps.filter(answered), completed: !!guideCompletedAt, completed_at: guideCompletedAt }
  if (changed) emit('onboarding.updated', { ...state, change, ...(change === 'answered' ? { answer: id } : {}) })
  return state
}
function namingState(lang, hint) {
  const en = (lang || process.env.MOCK_LANG) === 'en'
  return { asked: naming.asked, user_name: naming.user, assistant_name: naming.assistant, defaults: { user: hint, assistant: 'mili' },
    suggestions: en ? { user: ['Captain', 'Boss', 'Chief', 'Champ', 'Buddy'], assistant: ['mili', 'Pip', 'Mochi', 'Nova', 'Echo'] }
      : { user: ['老板', '船长', '大侠', '同学', '阿宝'], assistant: ['mili', '栗子', '团子', '布丁', '糯米'] },
    ...(process.env.MOCK_NAMING === 'old' ? {} : { questions: QUESTIONS.map((q) => ({ id: q.id, title: q.title[en ? 1 : 0], options: q.options.map((o) => ({ id: o[0], label: o[en ? 2 : 1] })), answer: naming.answers[q.id] || '' })) }) }
}

// ---------- HTTP ----------
const tokens = new Set()
const MIME = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png', '.webp': 'image/webp', '.json': 'application/json' }
let refuseUntil = 0
let loginDownUntil = 0
const RPC_FAIL = new Set((process.env.MOCK_RPC_FAIL || '').split(',').filter(Boolean))
const json = (res, code, obj) => { res.writeHead(code, { 'content-type': 'application/json; charset=utf-8', 'access-control-allow-origin': '*', 'access-control-allow-headers': 'content-type' }); res.end(JSON.stringify(obj)) }
const body = (req) => new Promise((r) => { let b = ''; req.on('data', (c) => (b += c)); req.on('end', () => { try { r(JSON.parse(b || '{}')) } catch { r({}) } }) })
const issue = () => { const t = { access_token: nid('at'), refresh_token: nid('rt'), expires_in: 3600, owner_id: 'owner_1', roster: [{ core_id: CORE_ID, url: `http://127.0.0.1:${PORT}`, priority: 0 }] }; tokens.add(t.access_token); return t }

const server = http.createServer(async (req, res) => {
  const u = new URL(req.url, 'http://x')
  if (req.method === 'OPTIONS') return json(res, 204, {})
  if (u.pathname === '/v1/health') return json(res, 200, { ok: true, core_id: CORE_ID })
  if (u.pathname === '/v1/auth/login' && req.method === 'POST') {
    if (Date.now() < loginDownUntil) { await body(req); return json(res, 500, { error: { code: 'internal', message: 'mock login down' } }) }
    const b = await body(req)
    if (process.env.MOCK_LOGIN === 'removed' && !b.passphrase) return json(res, 403, { error: { code: 'device_removed', message: '这台设备已被移除' } }) // 看「设备已移除」页
    return b.passphrase === PASS ? json(res, 200, issue()) : json(res, 401, { error: { code: 'bad_passphrase', message: '口令不对' } })
  }
  if (u.pathname === '/v1/auth/refresh' && req.method === 'POST') { await body(req); return json(res, 200, issue()) }
  // 新设备登录：一直等确认（看「在你的其他设备上确认」页）
  if (u.pathname === '/v1/auth/login_request' && req.method === 'POST') { await body(req); return json(res, 200, { request_id: nid('lr'), secret: nid('sec'), code: '482915', expires_in: 300 }) }
  if (u.pathname === '/v1/auth/login_poll' && req.method === 'POST') { await body(req); return json(res, 200, { status: 'pending' }) }
  const raw = u.pathname.match(/^\/v1\/artifacts\/([^/]+)\/(?:raw|file)$/)
  if (raw) {
    const a = artifacts.find((x) => x.artifact_id === decodeURIComponent(raw[1]))
    if (!a) return json(res, 404, {})
    res.writeHead(200, { 'content-type': `${a.file.mime}; charset=utf-8`, 'content-length': a.file.size }); return res.end(a.content)
  }
  // 记忆页「看原图」（GET /v1/ingest/image/{观察 id}，真 Core 回 image/jpeg）：这里画一张带 id 的占位图；id 以 gone 开头的回 404（原图不在了）
  const pic = u.pathname.match(/^\/v1\/ingest\/image\/([^/]+)$/)
  if (pic) {
    const id = decodeURIComponent(pic[1])
    if (!tokens.has(u.searchParams.get('access_token')) && !tokens.has((req.headers.authorization || '').replace(/^Bearer /, ''))) return json(res, 401, { error: { code: 'unauthorized', message: 'token 无效' } })
    if (id.startsWith('gone')) return json(res, 404, { error: { code: 'not_found', message: '原图不在了' } })
    const tall = id.includes('shot') // 截图竖着、照片横着
    const [w, h] = tall ? [540, 1170] : [1200, 800]
    res.writeHead(200, { 'content-type': 'image/svg+xml' })
    return res.end(`<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}"><rect width="100%" height="100%" fill="${tall ? '#eef2f7' : '#dfe9df'}"/><text x="50%" y="50%" text-anchor="middle" font-family="system-ui" font-size="28" fill="#445">mock ${tall ? '截图' : '照片'} · ${id.replace(/[<>&]/g, '')}</text></svg>`)
  }
  if (u.pathname === '/v1/browser/vnc') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' })
    return res.end(`<!doctype html><body style="margin:0;background:#1f1f20;color:#fff;font:14px system-ui;display:grid;place-items:center;height:100vh"><div style="text-align:center"><div style="width:420px;height:240px;background:#fff;color:#111;border-radius:8px;display:grid;place-items:center;margin-bottom:12px">mock noVNC · ${u.searchParams.get('browser_task_id') ?? '云端浏览器'}</div>真 Core 在这里返回 noVNC 页</div></body>`)
  }
  if (u.pathname === '/mock/inspiration-demo.gif') {
    res.writeHead(200, { 'content-type': 'image/gif' })
    return res.end(Buffer.from('R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7', 'base64'))
  }
  if (u.pathname === '/mock/drop') {
    refuseUntil = Date.now() + Number(u.searchParams.get('sec') || 5) * 1000
    for (const ws of clients) ws.terminate()
    return json(res, 200, { dropped: true })
  }
  // GET /mock/role?role=local：core.status 改报这个角色并断开 WS，页面重连后读到 local 才出「由备用设备回答」横条（端上不再监听 core.role_changed，02062c35e）；role=primary 还原（不断线，保持连着）
  if (u.pathname === '/mock/role') { ROLE = u.searchParams.get('role') || 'local'; if (ROLE !== 'primary') { refuseUntil = Date.now() + 1000; for (const ws of clients) ws.terminate() } return json(res, 200, { ok: true, role: ROLE }) }
  if (u.pathname === '/mock/login-down') { loginDownUntil = Date.now() + Number(u.searchParams.get('sec') || 30) * 1000; return json(res, 200, { down: true }) }
  if (u.pathname === '/mock/no-model') { engReset(u.searchParams); return json(res, 200, { ok: true, mock: true }) } // 回到「没有可用来源」并换 autosetup 的设置（onboard-shot.mjs 每张图前调）
  // 推一条指定的 soul.state，看形象的某个 mood（web/mock/avatar-shot.mjs）：GET /mock/soul?mood=happy[&action=nod][&emoji=🎉][&ttl=0]
  if (u.pathname === '/mock/soul') { const q = u.searchParams; emit('soul.state', { session_id: 'main', mood: q.get('mood') || 'idle', intensity: Number(q.get('intensity') || 0.7), ttl_ms: Number(q.get('ttl') || 0), next: 'idle', source: 'reply', ...(q.get('action') ? { action: q.get('action') } : {}), ...(q.get('emoji') ? { emoji: q.get('emoji') } : {}) }); return json(res, 200, { ok: true }) }
  if (u.pathname === '/mock/bot') { botMessage(u.searchParams.get('job') || 'job_brief'); return json(res, 200, { ok: true }) }
  // 静态 dist
  let p = path.join(DIST, decodeURIComponent(u.pathname))
  if (!p.startsWith(DIST)) return json(res, 403, {})
  if (!fs.existsSync(p) || fs.statSync(p).isDirectory()) {
    if (path.relative(DIST, p).split(path.sep).includes('mili')) return json(res, 404, { code: 'not_found' })
    p = path.join(DIST, 'index.html')
  }
  if (!fs.existsSync(p)) { res.writeHead(500); return res.end('先 npm run build') }
  res.writeHead(200, { 'content-type': MIME[path.extname(p)] ?? 'application/octet-stream' })
  fs.createReadStream(p).pipe(res)
})

// ---------- WebSocket ----------
const wss = new WebSocketServer({ noServer: true })
server.on('upgrade', (req, sock, head) => {
  if (new URL(req.url, 'http://x').pathname !== '/v1/ws' || Date.now() < refuseUntil) return sock.destroy()
  wss.handleUpgrade(req, sock, head, (ws) => wss.emit('connection', ws))
})
wss.on('connection', (ws) => {
  clients.add(ws)
  ws.on('close', () => clients.delete(ws))
  ws.on('message', async (raw) => {
    let f; try { f = JSON.parse(raw) } catch { return }
    if (f.type === 'hello') {
      if (!tokens.has(f.access_token)) { ws.send(JSON.stringify({ type: 'error', error: { code: 'unauthorized', message: 'token 无效' } })); return ws.close(4401, 'unauthorized') }
      ws.authed = true
      ws.tz = f.tz
      if (f.connection_role !== 'control' && f.stream_modes?.includes('v2')) ws.streamRequests = new Map()
      const active_streams = [...streams.values()].map((s) => s.identity).filter(Boolean)
      ws.send(JSON.stringify({ type: 'hello_ok', core_id: CORE_ID, epoch: streamEpoch, seq, modules: MODULES, active_streams, soul: { states: [{ session_id: 'main', mood: 'idle', intensity: 0.5, ttl_ms: 0, next: 'idle', source: 'lifecycle' }], seq, typing_ping_ms: 3000 } }))
      for (const e of log) if (e.seq > (f.last_seq || 0)) ws.send(JSON.stringify(e))
      return
    }
    if (!ws.authed) return ws.close(4400, 'hello first')
    if (f.type === 'ping') return ws.send(JSON.stringify({ type: 'pong' }))
    if (f.type !== 'req') return
    const fn = methods[f.method]
    if (process.env.MOCK_LOG) console.log('req', f.method, JSON.stringify(f.params ?? {}).slice(0, 120))
    try {
      if (!fn) throw new RpcError('unknown_method', `未知方法 ${f.method}`)
      if (RPC_FAIL.has(f.method)) throw new RpcError('internal', 'mock rpc fail')
      const result = await fn(f.params || {}, ws)
      ws.send(JSON.stringify({ type: 'res', id: f.id, ok: true, result }))
    } catch (e) {
      ws.send(JSON.stringify({ type: 'res', id: f.id, ok: false, error: { code: e.code || 'internal', message: e.message } }))
    }
  })
})

// MOCK_SOUL=1：每 5 s 换一个 mood 推 soul.state，看形象（B:soul-avatar）
if (process.env.MOCK_SOUL) {
  const seqs = [['thinking', null, null], ['working', 'type', '🔎'], ['happy', 'nod', null], ['excited', 'bounce', '🎉'], ['surprised', null, null], ['concerned', null, null],
    ['sad', null, null], ['sleepy', 'sleep', null], ['proud', 'sparkle', '✨'], ['playful', 'wink', null], ['listening', null, null], ['idle', 'wave', '👋']]
  let i = 0
  setInterval(() => { const [mood, action, emoji] = seqs[i++ % seqs.length]; emit('soul.state', { session_id: 'main', mood, intensity: 0.7, ttl_ms: ['idle', 'thinking', 'working', 'listening', 'sleepy'].includes(mood) ? 0 : 4800, next: 'idle', source: 'reply', ...(action ? { action } : {}), ...(emoji ? { emoji } : {}) }) }, 5000)
}
// 其余页面的读接口（服务、频道、日记、灵感、技能…）在 mock-extra.mjs，只补这里没有的方法
await (await import('./mock-extra.mjs')).extend({ methods, emit, nid, now, iso, day, sessions, history, artifacts, devices, MAIN, RpcError, empty: !!process.env.MOCK_EMPTY })
server.listen(PORT, '127.0.0.1', () => console.log(`mock Core on http://127.0.0.1:${server.address().port}  口令：${PASS}`))
