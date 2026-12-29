// 干什么：目标「持续推进」的人话（lib/goalLoop + clock.schedule）：列表状态行、下次运行、为什么醒、这一圈结果（partial 不算失败）、
//         系统预设目标按段拼进度、内置作业名映射（ingest 看 job_id）、用量写法、schedule_key 转人话、runs.status 的模型排队一句话。
// 怎么跑（web/ 下）：npx rolldown test/goalLoop.test.ts --file /tmp/goalLoop.test.mjs --platform node && node --test /tmp/goalLoop.test.mjs
// 需要：web/node_modules；纯函数，不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { schedule } from '../src/lib/clock'
import { failedText, gateLine, sourceLine, runButton, waitLine, waitedText, bgHeld, canResume, canRunNow, capOptions, doneToast, endedText, everyText, finishedText, haltedName, handoffLine, handoffItemLine, handoffProjectRows, jobRowName, jobRowNote, goalDiscoveryItems, goalDiscoveryParams, GOAL_DISCOVERY_METHOD, jobStopParams, lastStepDoParams, lastStepExecutable, lastStepResult, lastStepRetry, lastStepRows, waitingYou, jobName, jobRunText, loopLine, loopOn, loopProgress, loopTone, modelLine, nextAt, nextText, runName, runResult, runningName, runState, segmentList, segmentName, tokens, triggerText, usageText, type GoalLoop, type LoopDisplay, type LoopNext } from '../src/lib/goalLoop'

const NOW = new Date(2026, 10, 11, 10, 0).getTime()
const at = (d: number, h: number, m = 0) => new Date(2026, 10, 11 + d, h, m).getTime()
/** 测试里照 Core 的 loop.display 算法（core/src/pam/loops 的 display）造 display：只在测试夹具里出现，端上不算 */
const nextOf = (ms: number): LoopNext => {
  const d = new Date(ms), n = new Date(NOW)
  const day = d.toDateString() === n.toDateString() ? 'today' : d.toDateString() === new Date(2026, 10, 12).toDateString() ? 'tomorrow' : 'later'
  const p2 = (v: number) => String(v).padStart(2, '0')
  return { at_ms: ms, local_date: `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())}`, local_time: `${p2(d.getHours())}:${p2(d.getMinutes())}`, day, due: ms <= NOW }
}
const displayOf = (l: GoalLoop): LoopDisplay => {
  const on = l.status !== 'finished'
  const state = !on ? 'off' : l.status === 'paused' ? 'paused' : l.status === 'stalled' ? 'stalled' : l.status === 'failing' ? 'failing'
    : l.bg_paused ? 'bg_held' : l.running ? 'running' : l.held ? 'spend_held' : l.next_run_at ? (l.next_run_at <= NOW ? 'due' : 'scheduled') : l.waiting_for === 'new_data' ? 'waiting_new_data' : 'active'
  const ls = l.last_step?.state
  const finish = on ? null : ls === 'waiting' ? 'last_step_waiting' : ls === 'taken' ? 'last_step_taken' : ls === 'declined' ? 'last_step_declined'
    : (['done', 'deadline', 'goal_done'].includes(l.reason ?? '') ? l.reason : 'stopped') as LoopDisplay['finish']
  return { on, state, tone: state === 'failing' ? 'bad' : state === 'stalled' ? 'warn' : on && state !== 'paused' && state !== 'off' ? 'ok' : 'none',
    can_resume: ['paused', 'stalled', 'failing'].includes(state), can_run_now: on && !['paused', 'stalled', 'failing'].includes(state) && state !== 'running',
    next: l.next_run_at ? nextOf(l.next_run_at) : null, finish, waiting_you: ls === 'waiting' }
}
const loop = (x: Partial<GoalLoop> = {}): GoalLoop => { const l = { status: 'active', ...x } as GoalLoop; return { ...l, display: displayOf(l) } }

test('没开 / 已结束：不标', () => {
  assert.equal(loopOn(null), false)
  assert.equal(loopOn(loop({ status: 'finished', reason: 'done' })), false)
  assert.equal(loopLine(loop({ status: 'finished' })), '')
  assert.equal(loopLine(undefined), '')
  assert.equal(loopOn(loop()), true)
})

test('状态行：正在做 / 下次 / 在等新内容 / 暂停 / 两种自己停下', () => {
  assert.equal(loopLine(loop({ running: true, next_run_at: at(0, 14, 30) })), '正在做…')
  assert.equal(loopLine(loop({ next_run_at: at(0, 14, 30) })), '持续推进中 · 下次 14:30')
  assert.equal(loopLine(loop({ next_run_at: at(1, 0, 5), held: 'spend' })), '持续推进中 · 今天云端 key 花到你定的上限了，我明天接着做')
  assert.equal(loopLine(loop({ next_run_at: at(1, 9) })), '持续推进中 · 下次 明天 09:00')
  assert.equal(loopLine(loop({ next_run_at: at(0, 9) })), '持续推进中 · 马上开始')
  assert.equal(loopLine(loop({ next_run_at: null, waiting_for: 'new_data' })), '在等新内容')
  assert.equal(loopLine(loop()), '持续推进中')
  assert.equal(loopLine(loop({ status: 'paused', reason: 'user' })), '已暂停')
  assert.equal(loopLine(loop({ status: 'stalled', reason: 'no_progress' })), '我卡住了，卡在哪看详情')
  assert.equal(loopLine(loop({ status: 'failing', reason: 'boom' })), '我这边一直出错，原因看详情')
})

test('后台总暂停时，推进中的不再说下次几点；自己停下的照旧说原因', () => {
  assert.equal(loopLine(loop({ next_run_at: at(0, 14), bg_paused: true })), '持续推进中 · 后台已暂停')
  assert.equal(loopLine(loop({ status: 'stalled', bg_paused: true })), '我卡住了，卡在哪看详情')
})

test('按钮可用性与配色', () => {
  assert.equal(canResume(loop({ status: 'paused' })), true)
  assert.equal(canResume(loop({ status: 'stalled' })), true)
  assert.equal(canResume(loop({ status: 'failing' })), true)
  assert.equal(canResume(loop()), false)
  assert.equal(canRunNow(loop()), true)
  assert.equal(canRunNow(loop({ running: true })), false)
  assert.equal(canRunNow(loop({ status: 'paused' })), false)
  assert.deepEqual([loopTone(loop()), loopTone(loop({ status: 'stalled' })), loopTone(loop({ status: 'failing' })), loopTone(loop({ status: 'paused' }))], ['ok', 'warn', 'bad', ''])
})

test('下次运行那一格：停着的不写', () => {
  assert.equal(nextText(loop({ running: true })), '正在做…')
  assert.equal(nextText(loop({ next_run_at: at(0, 14, 5) })), '下次 14:05')
  assert.equal(nextText(loop({ waiting_for: 'new_data' })), '在等新内容')
  assert.equal(nextText(loop({ status: 'paused', next_run_at: at(0, 14) })), '')
  assert.equal(nextText(loop({ next_run_at: at(0, 9) })), '马上开始')
  assert.equal(nextAt(nextOf(at(0, 14, 5))), '14:05')
  assert.equal(nextAt(nextOf(at(1, 9))), '明天 09:00')
  assert.match(nextAt(nextOf(at(3, 9))), /11月14日 09:00/)
})

test('为什么醒：七种 trigger，认不出的不写', () => {
  assert.deepEqual(['start', 'schedule', 'wake', 'continue', 'retry', 'resume', 'manual'].map(triggerText),
    ['开始', '到了约定时间', '等的新内容来了', '接着上一圈', '上一圈出错后重试', '重启后接着做', '手动'])
  assert.equal(triggerText('dependency_probe'), '试运行')
  assert.equal(triggerText('whatever'), '')
})

test('这一圈的结果：partial 是「下一圈接着做」不是失败', () => {
  assert.deepEqual(runResult('succeeded', null, 'partial'), ['这一圈没做完，下一圈接着做', ''])
  assert.deepEqual(runResult('failed'), ['出错了', 'bad'])
  assert.deepEqual(runResult('succeeded'), ['做完了', 'ok'])
  assert.equal(runResult('succeeded', null, 'quiet')[0], '查过了，没有新东西')
  assert.equal(runResult('cancelled')[0], '已中断')
  assert.equal(runResult('running')[1], 'accent')
})

test('做到哪：有 progress 用它；系统预设目标没有就按段拼，认得的段名换成人话', () => {
  assert.equal(loopProgress(loop({ progress: '看完 3 家', segments: { images: { progress: 'x' } } })), '看完 3 家')
  const l = loop({ segments: { images: { progress: '读到 10月', next: '接着读 11月', updated_at: 1 }, mystery: { progress: '第 2 批' }, notes: { progress: '' } } })
  assert.equal(loopProgress(l), '截图和照片：读到 10月；其他内容：第 2 批')
  assert.deepEqual(segmentList(l).map((s) => s.name), ['截图和照片', '其他内容', '笔记'])
  assert.equal(loopProgress(null), '')
})

test('内置作业名：按 kind；ingest 看 job_id；认不出退回 name', () => {
  assert.equal(jobName({ kind: 'feed', job_id: 'j1', name: 'feed-daily' }), '动态更新')
  assert.equal(jobName({ kind: 'memory_portrait', job_id: 'j2', name: 'x' }), '「我了解的你」')
  assert.equal(jobName({ kind: 'ingest', job_id: 'ingest-summarize', name: 'x' }), '读手机和电脑上的新内容')
  assert.equal(jobName({ kind: 'ingest', job_id: 'ingest-ttl', name: 'x' }), '清理过期记录')
  assert.equal(jobName({ kind: 'ingest', job_id: 'ingest-other', name: '内部名' }), '内部名')
  assert.equal(jobName({ kind: 'new_kind', job_id: 'j3', name: '新作业' }), '新作业')
  assert.deepEqual(jobRunText('failed', null, 'timeout'), ['超时', 'bad'])
  assert.equal(jobRunText('succeeded', null, 'nothing_to_do')[0], '无事可做')
})

test('用量：万 / 亿，今天与累计', () => {
  assert.equal(tokens(800), '800 额度')
  assert.equal(tokens(12_345), '1.2 万 额度')
  assert.equal(tokens(null), '0 额度')
  assert.equal(usageText(loop({ tokens_today: 12_000, tokens_total: 300_000 })), '今天 1.2 万 额度 · 累计 30 万 额度')
})

test('schedule_key 转人话：interval / daily / hourly，认不出不露原文', () => {
  assert.equal(schedule('interval@5m'), '每 5分钟') // 单位由 Intl.NumberFormat unit 给，中文不带空格
  assert.equal(schedule('interval@2h'), '每 2小时')
  assert.equal(schedule('daily@03:00'), '每天 03:00')
  assert.equal(schedule('hourly@50'), '每小时第 50 分')
  assert.equal(schedule('hourly'), '每小时')
  assert.equal(schedule('cron:* * *'), '自定义频率')
  assert.equal(everyText(null), '它自己定')
  assert.equal(everyText('daily@09:00'), '每天 09:00')
})

test('runs.status：模型排队一句话', () => {
  const z = { user: 0, delegated: 0, scheduled: 0, background: 0 }
  assert.equal(modelLine({ backends: [], queued: z, preempted: 0 }), '')
  const b = { backend: 'own', kind: 'own', capacity: 2, in_flight: { ...z, user: 1, scheduled: 1 }, queued: { ...z, background: 3 }, cooling_s: 4.2, errors: 1, preempted: 0 }
  assert.equal(modelLine({ backends: [b], queued: { ...z, background: 3 }, preempted: 0 }), '模型正在算 2 个请求 · 排队：后台整理 3 个 · 模型服务有点忙，后台的活 5 秒后再接着')
})

test('任务准入闸门：等算力 / 排队的状态、等了多久、能取消的写「取消」、排队一句话、没处理成', () => {
  assert.equal(waitedText(20), '不到 1 分钟')
  assert.equal(waitedText(125), '2 分钟')
  assert.equal(waitedText(5 * 3600 + 10), '5 小时')
  assert.equal(waitedText(3 * 86400), '3 天')
  assert.equal(gateLine({ total_cap: 8, in_flight: 8, queued: 2, waiting_compute: 1, enabled: true }), '排队中 2 个 · 等算力 1 个 · 同时在做 8 件，上限 8 件')
  assert.equal(gateLine({ total_cap: 8, in_flight: 3, queued: 0, waiting_compute: 0, enabled: true }), '')
  assert.equal(gateLine(undefined), '')
  const act = { mine: 3, friends: 1, prefill: 1, streaming: 3, cap: 8, slots: 4, starting: 0, computing: 3, parked: 2, waiting_mine: 0, waiting_friends: 0 }
  assert.equal(gateLine({ total_cap: 8, in_flight: 5, queued: 1, waiting_compute: 0, enabled: true, active: act }), '活跃 3 / 名额 8 / 总任务 5 / 排队 1 · 朋友在用 1 个 · 2 件在等工具、审批或手机，不占模型')
  assert.equal(gateLine({ total_cap: 8, in_flight: 0, queued: 0, waiting_compute: 0, enabled: true, active: { ...act, mine: 0, friends: 0, parked: 0 } }), '')
  assert.equal(sourceLine({ total_cap: 8, in_flight: 0, queued: 0, waiting_compute: 0, enabled: true, sources: [{ backend: 'x', kind: 'own', slots: 4, active: { mine: 3, friends: 1 } }, { backend: 'y', kind: 'paid', slots: 8, active: { mine: 0, friends: 0 } }] }), '本机模型：我的 3 个、朋友的 1 个，名额 4')
  assert.equal(failedText({ title: '订桶装水', reason: '没处理成：模型没交出结果' }), '订桶装水：没处理成：模型没交出结果')
})

test('云端 key 每日上限的几档：当前值不在档里就补进去，不限排最后', () => {
  assert.deepEqual(capOptions(2_000_000), [500_000, 1_000_000, 2_000_000, 5_000_000, 10_000_000, 0])
  assert.deepEqual(capOptions(3_000_000), [500_000, 1_000_000, 2_000_000, 3_000_000, 5_000_000, 10_000_000, 0])
  assert.deepEqual(capOptions(0), [500_000, 1_000_000, 2_000_000, 5_000_000, 10_000_000, 0])
})

test('预设卡的段名：agent_sessions 显示成人话，认不出的回退通用人话、不原样上屏技术 key', () => {
  assert.equal(segmentName('agent_sessions'), 'AI 工具里的会话')
  assert.equal(segmentName('xyz'), '其他内容')
})

test('后台总暂停只标 Familiar 自己的目标：Core 的 display.state=bg_held 才写后台已暂停', () => {
  assert.equal(bgHeld(loop({ bg_paused: false })), false)
  assert.equal(loopLine(loop({ bg_paused: false, next_run_at: at(0, 14, 30) })), '持续推进中 · 下次 14:30')
  assert.equal(loopLine(loop({ bg_paused: true })), '持续推进中 · 后台已暂停')
  assert.equal(bgHeld(loop({ bg_paused: true })), true)
})

test('被总暂停停下的那次：作业和这一圈都写「已暂停后台」', () => {
  assert.deepEqual(jobRunText('cancelled', 'paused'), ['已暂停后台', ''])
  assert.deepEqual(jobRunText('cancelled'), ['已取消', ''])
  assert.deepEqual(runResult('partial', 'paused'), ['已暂停后台', ''])
  assert.deepEqual(runResult('succeeded', null, 'partial'), ['这一圈没做完，下一圈接着做', ''])
})

test('暂停时停下的活：类别 · 名字，认不出的类别只写名字', () => {
  assert.equal(haltedName({ kind: 'browser', name: '查天气' }), '浏览器任务 · 查天气')
  assert.equal(haltedName({ kind: 'phone', name: '看订单' }), '手机任务 · 看订单')
  assert.equal(haltedName({ kind: 'x', name: '别的' }), '别的')
})

test('目标完成时一起结束的：完成提示列出来；什么都没挂只说已完成', () => {
  assert.equal(endedText(null), '')
  assert.equal(endedText({ loop: false, tasks: [], plans: 0, sub_goals: [] }), '')
  assert.equal(endedText({ loop: true, tasks: [{ job_id: 'j', title: '每天看房源' }], sub_goals: [{ goal_id: 'g', title: '找房' }] }),
    '一起结束了：持续推进、定时任务「每天看房源」、子目标「找房」')
  assert.equal(doneToast('搬家', { loop: true }), '已完成「搬家」。一起结束了：持续推进')
  assert.equal(doneToast('搬家'), '已完成「搬家」')
  assert.equal(finishedText(loop({ status: 'finished', reason: 'goal_done' })), '目标结束时一起停了')
})

test('从别的 AI 工具发现的目标：开做了才是目标，状态行照普通持续推进写，不写排第几', () => {
  assert.equal(loopLine(loop({ origin: 'agent_history', next_run_at: at(0, 14, 30) })), '持续推进中 · 下次 14:30')
  assert.equal(nextText(loop({ origin: 'agent_history', running: true })), '正在做…')
})

test('等你最后一步（T-079）：出处一行、四行、定了之后的结果行，不写「已结束：做到了」', () => {
  assert.equal(handoffLine(null), '')
  assert.equal(handoffLine({ tool: 'Claude Code', project: 'bookkeeping', since: new Date(2026, 10, 3).getTime() }), '从 Claude Code 发现 · bookkeeping · 11月3日')
  assert.equal(handoffLine({ tool: '', project: 'x' }), '从别的 AI 工具发现 · x')
  const ls = { did: '加好了导出', where: 'export 分支', step: '合进主分支', effect: '主分支多一个导出', state: 'waiting' as const }
  assert.deepEqual(lastStepRows(ls).map(([k]) => k), ['做了什么：', '产物在哪：', '最后一步是什么：', '点了会发生什么：'])
  assert.deepEqual(lastStepRows({ ...ls, where: '', effect: '' }).map(([k]) => k), ['做了什么：', '最后一步是什么：'])
  const fin = (x: object) => loop({ status: 'finished', reason: 'last_step', origin: 'agent_history', last_step: { ...ls, ...x } })
  assert.equal(waitingYou(fin({})), true)
  assert.equal(finishedText(fin({})), '等你定')
  assert.equal(loopOn(fin({})), false)
  assert.equal(finishedText(fin({ state: 'declined' })), '你说不要，这件事不做了')
  assert.equal(finishedText(fin({ state: 'taken', progress: { state: 'running', label: '在做' } })), '替你做最后一步 · 在做')
  assert.equal(waitingYou(fin({ state: 'taken' })), false)
  assert.equal(lastStepRetry({ ...ls, state: 'taken', active_attempt_id: 'att-1', progress: { state: 'failed', label: '没办成：网络断了' } }), true)
  assert.equal(lastStepRetry({ ...ls, state: 'taken', progress: { state: 'failed', label: '没办成：网络断了' } }), false) // 没有可引用的失败尝试不给重试
  const shown = { ...ls, item_id: 'pci_1', card_revision: 2, action_snapshot: { instruction: '发出去' } }
  assert.equal(lastStepExecutable(shown), true)
  assert.equal(lastStepExecutable({ ...shown, card_revision: 0, action_snapshot: null }), false) // 历史卡：先看新版再点
  assert.deepEqual(lastStepDoParams('g1', shown, 'req-1'), { goal_id: 'g1', action: 'do', item_id: 'pci_1', card_revision: 2, request_id: 'req-1' })
  assert.deepEqual(lastStepDoParams('g1', { ...shown, state: 'taken', active_attempt_id: 'att-1', progress: { state: 'failed', label: '没办成' } }, 'req-2'),
    { goal_id: 'g1', action: 'do', item_id: 'pci_1', card_revision: 2, request_id: 'req-2', retry_of: 'att-1' })
  assert.equal(lastStepRetry({ ...ls, state: 'taken', progress: { state: 'done', label: '办成了' } }), false)
  assert.equal(lastStepResult(ls), '')
  for (const st of ['waiting', 'taken', 'declined'] as const) assert.doesNotMatch(finishedText(fin({ state: st })), /做到了/)
})

// 运行中心统一行（runs.status.jobs_ui，步 10）：话都是 Core 写好的，端上只拼
test('统一行：名字是「类 · 阶段或标题」，小字是调序说明 / 为什么在等，正在做的不写小字', () => {
  const base = { kind_label: '生成卡片', stage_label: '在判断要不要提醒你', title: '王总的消息', state: 'queued', why: '排队中，前面还有 1 件', pin_text: '你把它提前了', waited_s: 720 }
  assert.equal(jobRowName(base), '生成卡片 · 在判断要不要提醒你')
  assert.equal(jobRowName({ ...base, stage_label: '' }), '生成卡片 · 王总的消息')
  assert.equal(jobRowNote(base), '你把它提前了 · 排队中，前面还有 1 件')
  assert.equal(jobRowNote({ ...base, pin_text: '' }), '排队中，前面还有 1 件')
  assert.equal(jobRowNote({ ...base, state: 'running', why: '正在做', pin_text: '' }), '')
})

test('统一行：取消沿用 runs.stop 的 kind / key，并带 job_id', () => {
  assert.deepEqual(jobStopParams({ stop: { kind: 'loop', key: 'q1' }, job_id: 'loop_round:q1' }), { kind: 'loop', key: 'q1', job_id: 'loop_round:q1' })
})

test('目标详情「Familiar 主动做的」：调 proactive.discover.list 带 goal_id；只列没处理的、不列通知和最后一步、撤销期内藏起来的不列', () => {
  assert.equal(GOAL_DISCOVERY_METHOD, 'proactive.discover.list')
  assert.deepEqual(goalDiscoveryParams('g1'), { goal_id: 'g1' })
  const it = (id: string, over: Record<string, unknown> = {}) => ({ item_id: id, exit: 'done', seen: '', did: '做了 ' + id, button: { label: '', action: 'open' }, status: 'new', ...over }) as any
  const items = [it('a'), it('b', { status: 'acted' }), it('c', { exit: 'notice' }), it('d', { kind: 'last_step' }), it('e')]
  assert.deepEqual(goalDiscoveryItems(items).map((x) => x.item_id), ['a', 'e'])
  assert.deepEqual(goalDiscoveryItems(items, new Set(['card:a'])).map((x) => x.item_id), ['e'])
  assert.deepEqual(goalDiscoveryItems(null), [])
})

test('接过来的事：候选一行带「差什么」，项目现状只列有内容的几行', () => {
  assert.equal(handoffItemLine({ title: '补测试', missing: '登录页' }), '补测试（登录页）')
  assert.equal(handoffItemLine({ title: '补测试', missing: '' }), '补测试')
  const p = { name: 'app', goal: '做登录页', progress: '', blocker: ' 测试没过 ', next: '', tools: [], last_at: 0, open: [] }
  assert.deepEqual(handoffProjectRows(p, { goal: '要做', progress: '做到', blocker: '卡在', next: '下一步' }), [['要做', '做登录页'], ['卡在', '测试没过']])
})
