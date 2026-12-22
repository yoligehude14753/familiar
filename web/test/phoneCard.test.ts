// 干什么：聊天里的手机任务卡（docs/design/phone-card.md）——状态说法和用时、只列最近几步、同一件事只画最新那次 phone.use、
//   收进卡里的选项卡 / 审批卡不再单独画；store 收 delta.tool_progress 的 phone 字段（这次调用回了之后也跟着变）、phone.tasks.watch 回包换卡。
// 怎么跑（web/ 下）：npx rolldown test/phoneCard.test.ts --file /tmp/phoneCard.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/phoneCard.test.mjs
// 需要：web/node_modules；不连 Core，用假 client。
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ChatStore, MAIN } from '../src/lib/chat'
import {
  aheadLine, approvalFor, approvalInPhoneCard, decidedFor, decideInPhone, elapsed, latestPhoneCards, optionInPhoneCard, optionIndex, phoneToolsOf, resultLine,
  shownSteps, STEPS_SHOWN, STEP_LINES, previewAspect, DEVICE_ASPECT, stateLabel, subLine, wantsFrames, frameTag, noFrameNote, stopAlreadyEnded, nearBottom, STICK_SLACK_PX, type PhoneCardData,
} from '../src/lib/phoneCard'

// 夹具：照 Core phone_card.display 给的字段造一张卡（state + outcome + held 在这里一次推出展示字段；端上的代码不再推）
type Fix = Partial<PhoneCardData> & { outcome?: string; held?: string }
const TASK: Record<string, PhoneCardData['task_state']> = { working: 'running', stopping: 'running', choose: 'awaiting_user', approve: 'awaiting_user', hands_on: 'awaiting_user', queued: 'queued', done: 'succeeded' }
const card = (x: Fix = {}): PhoneCardData => {
  const { outcome, held, ...rest } = x
  const state = rest.state ?? 'working'
  const ended = state === 'done' || state === 'not_done'
  const kind = state === 'not_done' ? ((['stopped', 'interrupted', 'uncertain', 'failed'].includes(outcome ?? '') ? outcome : 'failed') as PhoneCardData['outcome_kind']) : null
  const task = state === 'not_done' ? (kind === 'stopped' || kind === 'interrupted' ? 'cancelled' : 'failed') : held && !ended ? 'paused' : (TASK[state] ?? 'running')
  const started = rest.started_ms ?? 1_000
  return { run_id: 'prun_1', title: '外卖 · 复购桶装水', app: '外卖', state, started_ms: started, steps: [], task_state: task, ended, elapsed_ms: ((rest.ended_ms ?? started) - started), shows_screen: !ended && state !== 'queued', outcome_kind: kind, steps_total: 0, ...rest }
}
const steps = (n: number) => Array.from({ length: n }, (_, i) => ({ n: i + 1, text: `第 ${i + 1} 步` }))

test('状态说法：进行中 / 等你选 / 等你批 / 要你来 / 排队第几个 / 已完成 / 已停下 / 没做成', () => {
  assert.equal(stateLabel(card()), '进行中')
  assert.equal(stateLabel(card({ state: 'choose' })), '等你选')
  assert.equal(stateLabel(card({ state: 'approve' })), '等你批')
  assert.equal(stateLabel(card({ state: 'hands_on' })), '要你来')
  assert.equal(stateLabel(card({ state: 'queued', position: 2 })), '排队中 · 第 2 个')
  assert.equal(stateLabel(card({ state: 'done' })), '已完成')
  assert.equal(stateLabel(card({ state: 'not_done', outcome: 'stopped' })), '已停下')
  assert.equal(stateLabel(card({ state: 'not_done', outcome: 'failed' })), '没做成')
  assert.equal(stateLabel(card({ state: 'not_done', outcome: 'interrupted' })), '中断了') // Core 重启接不回（T-281）
  assert.equal(stateLabel(card({ state: 'not_done', outcome: 'uncertain' })), '不确定做没做成')
})

test('用时：秒 / 分秒 / 时分；结束了用结束时刻算', () => {
  assert.equal(elapsed(12_400), '12 秒')
  assert.equal(elapsed(185_000), '3 分 05 秒')
  assert.equal(elapsed(3_720_000), '1 小时 2 分')
  assert.equal(subLine(card({ state: 'done', ended_ms: 31_000 })), '已完成 · 30 秒')
  assert.equal(subLine(card({ elapsed_ms: 12_000 })), '进行中 · 12 秒')
  assert.equal(subLine(card({ elapsed_ms: 12_000 }), 3_000), '进行中 · 15 秒') // 数据到手后又过了 3 秒
})

test('步骤：收着只列最近 3 步（每步最多 2 行，和小画面差不多高），展开全部', () => {
  const d = card({ steps: steps(7) })
  const s = shownSteps(d, false)
  assert.equal(STEPS_SHOWN, 3)
  assert.equal(STEP_LINES, 2)
  assert.equal(s.hidden, 4)
  assert.deepEqual(s.list.map((x) => x.n), [5, 6, 7])
  assert.equal(shownSteps(d, true).list.length, 7)
  assert.equal(shownSteps(card({ steps: steps(3) }), false).hidden, 0)
})

test('画面只在卡在视口里、页面没藏起来、任务在手机上走着时取（窗口没焦点不管）', () => {
  assert.equal(wantsFrames(card(), true, true), true)
  assert.equal(wantsFrames(card(), false, true), false)
  assert.equal(wantsFrames(card(), true, false), false)
  assert.equal(wantsFrames(card({ state: 'queued' }), true, true), false)
  assert.equal(wantsFrames(card({ state: 'done' }), true, true), false)
  assert.equal(wantsFrames(card({ state: 'choose' }), true, true), true)
})

test('画面角标：这帧之后走过不超过一步写「实时」，再多写「N 步前」；只按 Core 的时间比', () => {
  const at = (ts: number[]) => card({ steps: ts.map((t, i) => ({ n: i + 1, text: `第 ${i + 1} 步`, ts_ms: t })) })
  assert.equal(frameTag(at([1_000, 2_000]), 2_000), '实时')
  assert.equal(frameTag(at([1_000, 5_000]), 2_000), '实时')
  assert.equal(frameTag(at([3_000, 5_000, 9_000]), 1_000), '3 步前')
  const steer = card({ steps: [{ n: 1, text: 'a', ts_ms: 5_000 }, { n: 2, text: '说一句', ts_ms: 6_000, kind: 'steer' }, { n: 3, text: 'b', ts_ms: 7_000 }] })
  assert.equal(frameTag(steer, 1_000), '2 步前')
})

test('没画面时写 Core 给的原因，旧 Core 没给照旧「画面稍后出现」', () => {
  assert.equal(noFrameNote(card()), '画面稍后出现')
  assert.equal(noFrameNote(card({ frame_note: '后台屏还没有画面' })), '后台屏还没有画面')
})

test('结果一句 / 排队那句', () => {
  assert.equal(resultLine(card({ state: 'done', line: '下好单了，明天上午送到' })), '下好单了，明天上午送到')
  assert.equal(resultLine(card({ state: 'done' })), '做完了')
  assert.equal(resultLine(card({ state: 'not_done', outcome: 'stopped' })), '停下了')
  assert.equal(aheadLine(card({ state: 'queued' })), '手机上有别的事在做，前面的做完就开始')
  assert.equal(aheadLine(card({ state: 'queued', ahead: { session: '旁聊「周末」', goal: '订电影票', doing: '第 3 步' } })),
    '手机正在做旁聊「周末」交办的「订电影票」（第 3 步），这件排在后面')
})

test('同一件事只画最新那次 phone.use；收进卡里的选项卡、审批卡不单独画', () => {
  const t = (id: string, run = 'prun_1') => ({ tool_call_id: id, name: 'phone.use', status: 'ok', phone: card({ run_id: run }) })
  const msgs: any[] = [
    { message_id: 'm1', role: 'assistant', text: '', presentations: [], tools: [t('c1')], created_at: 1 },
    { message_id: 'm2', role: 'assistant', text: '要几桶？', presentations: [], tools: [t('c2'), t('c3', 'prun_2'), { tool_call_id: 'w', name: 'web.search', status: 'ok' }], created_at: 2 },
  ]
  const latest = latestPhoneCards(msgs)
  assert.deepEqual([...latest], [['prun_1', 'c2'], ['prun_2', 'c3']])
  assert.deepEqual(phoneToolsOf(msgs[0], latest), [])
  assert.deepEqual(phoneToolsOf(msgs[1], latest).map((x) => x.tool_call_id), ['c2', 'c3'])
  const opt = (rid: string): any => ({ presentation_id: 'p', kind: 'option', data: { phone: { run_id: rid }, options: [{ text: '2 桶' }, { text: '3 桶' }] }, state: {} })
  assert.equal(optionInPhoneCard(opt('prun_1'), latest), true)
  assert.equal(optionInPhoneCard(opt('prun_9'), latest), false)
  assert.equal(optionInPhoneCard({ presentation_id: 'q', kind: 'option', data: { options: [] }, state: {} } as any, latest), false)
  assert.equal(optionIndex(opt('prun_1'), '3 桶'), 2)
  assert.equal(optionIndex(undefined, '3 桶'), 0)
  const apr: any = { approval_id: 'a1', status: 'pending', card: { phone_run: 'prun_1' } }
  assert.equal(approvalInPhoneCard(apr, latest), true)
  assert.equal(approvalInPhoneCard({ ...apr, card: {} }, latest), false)
  assert.equal(approvalFor(card({ state: 'approve' }), [apr])?.approval_id, 'a1')
  assert.equal(approvalFor(card({ state: 'approve', approval_id: 'a2' }), [apr, { ...apr, approval_id: 'a2' }])?.approval_id, 'a2')
  assert.equal(approvalFor(card(), [apr]), undefined)
})

function make() {
  localStorage.removeItem('pam.main_session')
  let fn: (e: any) => void = () => {}
  const c: any = {
    on: (f: any) => { fn = f }, onState: () => () => {}, info: { state: 'connected' }, session: { node_id: 'n', access_token: 'pat' },
    request: async (m: string) => (m === 'chat.history' ? { messages: [] } : m === 'sessions.list' ? { sessions: [] } : m === 'approvals.list' ? { approvals: [] } : {}),
  }
  const store = new ChatStore(c)
  const ev = (event: string, payload: any) => fn({ type: 'event', event, payload, seq: 0, ts_ms: Date.now() })
  return { store, ev }
}

test('store：tool_progress 的 phone 跟到工具卡上（调用回了之后也跟）；完成时保留；watch 回包换到最新那张', () => {
  const { store, ev } = make()
  const sid = store.key(MAIN)
  ev('delta.message_start', { session_id: sid, message_id: 'm1', role: 'assistant' })
  ev('delta.tool_started', { session_id: sid, message_id: 'm1', tool_call_id: 'c1', name: 'phone.use', args: {} })
  ev('delta.tool_progress', { session_id: sid, message_id: 'm1', tool_call_id: 'c1', doing: '第 1 步 · 点了「订单」', phone: card({ steps: steps(1) }) })
  const tool = () => store.get(sid).messages.find((m) => m.message_id === 'm1')!.tools![0]
  assert.equal(tool().phone?.steps.length, 1)
  assert.equal(tool().doing, '第 1 步 · 点了「订单」')
  ev('delta.tool_completed', { session_id: sid, message_id: 'm1', tool_call_id: 'c1', name: 'phone.use', status: 'ok', summary: '要你选' })
  assert.equal(tool().phone?.steps.length, 1)
  ev('delta.tool_progress', { session_id: sid, message_id: 'm1', tool_call_id: 'c1', phone: card({ state: 'choose', steps: steps(2), question: '要几桶？' }) })
  assert.equal(tool().phone?.state, 'choose')
  store.phoneCard(sid, card({ state: 'approve', steps: steps(3) }))
  assert.equal(tool().phone?.state, 'approve')
  assert.equal(tool().phone?.steps.length, 3)
})

test('后台总暂停扣着的手机任务：卡顶写「已暂停后台」，结束了照常', () => {
  assert.equal(stateLabel(card({ state: 'queued', position: 1, held: '已暂停后台' })), '已暂停后台')
  assert.equal(stateLabel(card({ state: 'working', held: '已暂停后台' })), '已暂停后台')
  assert.equal(stateLabel(card({ state: 'done', held: '已暂停后台' })), '已完成')
})

test('手机卡里的付款卡：去掉的商品和改的数量随批准交给 Core（approval.decide 带 keep），不按整单付', async () => {
  localStorage.removeItem('pam.main_session')
  const sent: any[] = []
  const c: any = {
    on: () => {}, onState: () => () => {}, info: { state: 'connected' }, session: { node_id: 'n', access_token: 'pat' },
    request: async (m: string, p: any) => { if (m === 'approval.decide') sent.push(p); return {} },
  }
  const onDecide = decideInPhone(new ChatStore(c))
  const a = { approval_id: 'apr_1', status: 'pending', card: { phone_run: 'prun_1' } } as any
  await onDecide(a, 'allow_once', undefined, undefined, [{ index: 0, qty: 2 }])
  await onDecide(a, 'deny')
  assert.deepEqual(sent, [{ approval_id: 'apr_1', decision: 'allow_once', keep: [{ index: 0, qty: 2 }] }, { approval_id: 'apr_1', decision: 'deny' }])
})

test('这件事里定过的：答过的问题、批过的审批卡（按时间）留在卡上；没答的、待批的、别的任务的不算', () => {
  const opt = (pid: string, run: string, sel?: string) => ({ presentation_id: pid, kind: 'option', data: { prompt: '问 ' + pid, options: [{ text: '甲' }, { text: '乙' }], phone: { run_id: run } }, state: sel ? { selectedText: sel } : {} } as any)
  const apr = (id: string, status: string, at: number, run = 'prun_1') => ({ approval_id: id, kind: 'send', status, session_id: 'main', created_at: at, card: { kind: 'send', channel: 'app', body: '原文 ' + id, phone_run: run } } as any)
  const r = decidedFor('prun_1', [apr('a3', 'approved', 30), apr('a1', 'approved', 10), apr('a2', 'pending', 20), apr('a4', 'denied', 5, 'prun_2'), apr('a5', 'timed_out', 40)],
    [opt('p1', 'prun_1', '乙'), opt('p2', 'prun_1'), opt('p3', 'prun_2', '甲'), { presentation_id: 'p4', kind: 'letter', data: { phone: { run_id: 'prun_1' } }, state: { selectedText: 'x' } } as any])
  assert.deepEqual(r.asked, [{ prompt: '问 p1', picked: '乙' }])
  assert.deepEqual(r.approvals.map((a) => a.approval_id), ['a1', 'a3', 'a5'])
  assert.deepEqual(decidedFor('prun_9', [], []), { asked: [], approvals: [] })
})

test('小画面比例：无帧用本机型 1080×2400，有帧照帧自己的宽高（竖/横），坏数据夹住；与旁边步骤多高无关', () => {
  assert.equal(previewAspect(), DEVICE_ASPECT)
  assert.equal(previewAspect(0, 0), DEVICE_ASPECT)
  assert.equal(previewAspect(NaN, 2400), DEVICE_ASPECT)
  assert.equal(previewAspect(1080, 2400), 0.45)
  assert.equal(previewAspect(1200, 1200), 1)
  assert.equal(previewAspect(2000, 1080), 2000 / 1080) // 横屏照实
  assert.equal(previewAspect(10, 10000), 0.3)
  assert.equal(previewAspect(10000, 10), 2)
  // 固定宽 68：高只由比例定，步骤从 2 行变 12 行高度不变
  assert.equal(Math.round(68 / previewAspect(1080, 2400)), 151)
})

test('停止回 not_found = 这件早已结束，不报「没停下来」；别的错才算失败', () => {
  assert.equal(stopAlreadyEnded({ code: 'not_found' }), true)
  assert.equal(stopAlreadyEnded({ code: 'timeout' }), false)
  assert.equal(stopAlreadyEnded(new Error('x')), false)
  assert.equal(stopAlreadyEnded(null), false)
})

test('结束是终态：晚到的 watch 回包不把已结束的卡翻回进行中（S14-F2，同 Android PhoneCardLogic.merge）', async () => {
  const { mergeCard } = await import('../src/lib/phoneCard')
  const doneCard = card({ state: 'done', line: '做完了' })
  const lateLive = card({ state: 'working' })
  assert.equal(mergeCard(doneCard, lateLive), doneCard)
  assert.equal(mergeCard(lateLive, doneCard), doneCard)
  assert.equal(mergeCard(undefined, lateLive), lateLive)
  const newer = card({ state: 'choose' })
  assert.equal(mergeCard(lateLive, newer), newer)
})

test('步骤框跟着最新一步：停在底部附近才跟着滚，往上翻过就不拽回去', () => {
  assert.equal(nearBottom(256, 144, 400), true)
  assert.equal(nearBottom(256 - STICK_SLACK_PX, 144, 400), true)
  assert.equal(nearBottom(256 - STICK_SLACK_PX - 1, 144, 400), false)
  assert.equal(nearBottom(0, 144, 100), true)
})
