// 干什么：思考和过程展示（design-trace.md）：store 收 reasoning_done / turn.status / 工具 label、step 的回放，和 lib/trace 的排序、折叠、用时、可见步骤。
// 怎么跑（web/ 下）：npx rolldown test/trace.test.ts --file /tmp/trace.test.mjs --platform node && node --test /tmp/trace.test.mjs
// 需要：web/node_modules；不连 Core，用假 client 喂事件（字段照 proto/CONTRACT.md「思考过程与步骤」）。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ChatStore } from '../src/lib/chat'
import { en } from '../src/i18n/en'
import { collapsedLine, fmtSpan, itemsOf, publicTarget, spanMs, statusText, stepAction, stepOutcome, toolsOf, traceByShown, type TraceItem } from '../src/lib/trace'
import type { Message } from '../src/lib/types'
import { thinkingRow, visionRow } from '../src/lib/modelPrefs'
import { headLine, itemLine, itemName, opensInline } from '../src/lib/delegated'

function make(history: any = { messages: [] }) {
  let fn: (e: any) => void = () => {}
  let seq = 0
  const c: any = { on: (f: any) => { fn = f }, request: async (m: string) => (m === 'chat.history' ? history : {}), session: { node_id: 'n' } }
  const store = new ChatStore(c)
  return { store, ev: (event: string, payload: any, ts = 1000) => fn({ event, payload: { session_id: 'main', ...payload }, ts_ms: ts, seq: ++seq }) }
}

test('思考段想完带时长；工具带 label 和 step', () => {
  const { store, ev } = make()
  ev('agent.status', { activity: 'working' })
  ev('delta.message_start', { message_id: 'a1', role: 'assistant' })
  let m = store.get('main').messages[0]
  ev('delta.reasoning_done', { message_id: 'a1', reasoning_id: 'r1', step: 0, started_at: 1000, ended_at: 4200, duration_ms: 3200, chars: 5 })
  ev('delta.message_done', { message_id: 'a1', status: 'tool_calls' })
  ev('delta.tool_started', { message_id: 'a1', tool_call_id: 't1', name: 'web_search', args: { query: '上海天气' }, label: '正在搜索：上海天气', step: 0 }, 4300)
  m = store.get('main').messages[0]
  assert.equal(m.tools![0].label, '正在搜索：上海天气')
  ev('delta.tool_completed', { message_id: 'a1', tool_call_id: 't1', name: 'web_search', status: 'ok', summary: '晴', label: '搜索了：上海天气', step: 0 }, 5300)
  m = store.get('main').messages[0]
  assert.equal(m.reasoning![0].duration_ms, 3200)
  assert.equal(collapsedLine([{ kind: 'think', r: m.reasoning![0] }]), '思考了 3 秒')
  assert.equal(m.tools![0].label, '搜索了：上海天气')
  assert.equal(m.tools![0].step, 0)
})

test('turn.status 驱动状态行，回合结束清掉；agent.status 带 turn 也认', () => {
  const { store, ev } = make()
  ev('agent.status', { activity: 'working' })
  assert.equal(store.turnStatus('main'), null)
  ev('turn.status', { phase: 'tool', text: '正在读：周报.docx', since: 1, tool_call_id: 't1' })
  assert.equal(store.turnStatus('main')!.text, '正在读：周报.docx')
  assert.equal(statusText(store.turnStatus('main')), '正在执行操作…')
  ev('turn.status', { phase: 'idle', text: '' })
  assert.equal(store.turnStatus('main'), null)
  ev('agent.status', { activity: 'working', turn: { phase: 'thinking', text: '正在思考', since: 2 } })
  assert.equal(store.turnStatus('main')!.text, '正在思考')
  ev('delta.turn_done', { status: 'ok' })
  ev('agent.status', { activity: 'idle' })
  assert.equal(store.turnStatus('main'), null)
})

test('分析与生成只看阶段，确认优先于工具，工具优先于分析和生成', () => {
  const exec = { tool_call_id: 't', name: 'pam.exec', status: 'running', args: { command: 'private' } }
  assert.equal(statusText(null), '正在分析需求…')
  assert.equal(statusText({ phase: 'idle', text: '' }), '正在分析需求…')
  assert.equal(statusText({ phase: 'thinking', text: '正在思考' }), '正在分析需求…')
  assert.equal(statusText({ phase: 'writing', text: '正在写回复' }), '正在生成回复…')
  assert.equal(statusText({ phase: 'approval', text: 'private' }, exec), '等你确认')
  assert.equal(en[statusText(null)], 'Analyzing request…')
  assert.equal(en[statusText({ phase: 'writing', text: '' })], 'Writing reply…')
  assert.equal(en[statusText({ phase: 'approval', text: '' })], 'Waiting for your confirmation')
  assert.equal(en[statusText({ phase: 'tool', text: '' })], 'Running action…')
  for (const phase of ['thinking', 'writing', 'tool']) {
    assert.equal(statusText({ phase, text: '正在跑命令：private' }, exec, () => '正在处理…'), '正在执行命令…')
  }
})

test('工具进行时按动作显示，不带参数、标签、文件名或搜索词', () => {
  const cases = [
    ['exec.run', '', '正在执行命令…'], ['calendar.use', 'search', '正在查看日历…'],
    ['calendar.use', 'create', '正在更新日历…'], ['date.now', '', '正在核对日期…'],
    ['artifact.create_file', '', '正在生成文件…'], ['pam.read', '', '正在读取文件…'],
    ['file.use', 'read', '正在读取文件…'], ['file.edit', '', '正在修改文件…'],
    ['browser.search', '', '正在搜索…'], ['web_search', '', '正在搜索…'],
    ['browser.browse', '', '正在浏览网页…'], ['web_fetch.open', '', '正在打开网页…'],
    ['pam__memory_search', '', '正在查询记忆…'], ['memory.get', '', '正在查询记忆…'],
    ['annual_report.generate', '', '正在生成年度总结…'], ['annual_report', 'usage', '正在统计年度用量…'],
    ['annual_report.latest', '', '正在读取年度总结…'], ['annual_report', 'restyle', '正在切换年报视角…'],
    ['cron.use', 'view', '正在查看定时任务…'], ['tasks.add', '', '正在设置定时任务…'],
    ['mail.use', 'draft', '正在写邮件…'], ['mail.use', 'send', '正在发送邮件…'],
    ['contacts.use', 'search', '正在查看联系人…'], ['message.use', 'send', '正在发送消息…'],
    ['unknown_tool', '', '正在执行操作…'],
  ]
  for (const [name, action, expected] of cases) {
    const args = { ...(action && { action }), path: '/private/a.md', query: '私密搜索词', command: 'private' }
    assert.equal(statusText(null, { tool_call_id: 't', name, status: 'running', args, label: 'private', doing: 'private' }), expected, name)
    assert.ok(en[expected]?.endsWith('…'), name)
  }
  assert.equal(statusText(null, { tool_call_id: 't', name: 'widget.create_image', status: 'running' }, () => '正在准备图片…'), '正在准备图片…')
})

test('只有完整的公开动作可从工具阶段恢复，旧工具、参数和内部标识不进入状态行', () => {
  const tool = (text: string) => statusText({ phase: 'tool', text })
  assert.equal(tool('正在搜索…'), '正在搜索…')
  assert.equal(tool('正在核对日期'), '正在核对日期…')
  assert.equal(tool('正在跑命令'), '正在执行命令…')
  assert.equal(tool('正在生成年度总结...'), '正在生成年度总结…')
  assert.equal(tool('读取文件'), '正在读取文件…')
  assert.equal(tool('生成文件'), '正在生成文件…')
  for (const text of ['', '正在处理', '正在搜索：张三', '正在跑命令：cat /tmp/file', '正在执行命令 token=secret',
    '正在读：a.md', '正在做文件：私密标题', 'exec.run', 'job_123', '{"prompt":"内部文本"}']) {
    assert.equal(tool(text), '正在执行操作…', text)
  }
  assert.equal(statusText({ phase: 'tool', text: '正在搜索…', tool_call_id: 'old' },
    { name: 'unknown', tool_call_id: 'new', status: 'running' }), '正在执行操作…')
})

test('回合结束时没等到 reasoning_done 的思考段也收尾', async () => {
  const { store, ev } = make({ messages: [{ message_id: 'a1', role: 'assistant', text: '', presentations: [], created_at: 1, reasoning: [{ reasoning_id: 'r1', text: '嗯', started_at: 1 }] }] })
  await store.load('main')
  ev('agent.status', { activity: 'working' })
  ev('agent.status', { activity: 'idle' })
  assert.notEqual(store.get('main').messages[0].reasoning![0].ended_at, null)
})

test('历史：中间步骤并在有正文的回复上，按 step 排、思考在同一步的工具前', async () => {
  const history = { messages: [
    { message_id: 'u1', role: 'user', text: '查天气', presentations: [], created_at: 1 },
    { message_id: 'a2', role: 'assistant', text: '晴', presentations: [], created_at: 2,
      tools: [{ name: 'web_search', status: 'ok', summary: '晴', label: '搜索了：天气', step: 1 }, { name: 'pam.read', status: 'ok', label: '读了：a', step: 0 }],
      reasoning: [{ reasoning_id: 'r2', text: '再搜', started_at: 30, ended_at: 50, duration_ms: 20, step: 1 }, { reasoning_id: 'r1', text: '先读', started_at: 10, ended_at: 20, duration_ms: 10, step: 0 }] },
  ] }
  const { store } = make(history)
  await store.load('main')
  const msgs = store.get('main').messages
  const tr = traceByShown(msgs, (m) => !!m.text || m.role === 'user')
  const items = tr.get('a2')!
  assert.deepEqual(items.map((x) => (x.kind === 'think' ? 'think:' + x.r.reasoning_id : 'tool:' + x.t.label)), ['think:r1', 'tool:读了：a', 'think:r2', 'tool:搜索了：天气'])
  assert.equal(collapsedLine(items), '过程 · 2 步 · 1 秒')
})

test('实时：每步挂在各自（隐藏）的消息上，归到下一条显示的回复', () => {
  const msgs: Message[] = [
    { message_id: 'u', role: 'user', text: 'x', presentations: [], created_at: 1 },
    { message_id: 's0', role: 'assistant', text: '', presentations: [], created_at: 2, reasoning: [{ reasoning_id: 'r0', text: '想', ended_at: 5 }], tools: [{ tool_call_id: 't0', name: 'pam.read', status: 'ok' }] },
    { message_id: 's1', role: 'assistant', text: '好', presentations: [], created_at: 3, streaming: true, tools: [{ tool_call_id: 't1', name: 'pam.nothing_to_do', status: 'ok' }] },
  ]
  const tr = traceByShown(msgs, (m) => !!m.text)
  assert.equal(tr.get('s1')!.length, 2) // 一闪而过的工具不算步
  assert.equal(tr.has('s0'), false)
})

test('时间线只有一个入口，一次展开可见全部动作，思考正文不进入步骤', () => {
  const tool = (i: number): TraceItem => ({ kind: 'tool', t: { tool_call_id: 't' + i, name: 'pam.read', status: 'ok' } })
  const think: TraceItem = { kind: 'think', r: { reasoning_id: 'r', text: '内部文字', ended_at: 1 } }
  const items = [tool(1), tool(2), think, tool(3), tool(4), tool(5), tool(6)]
  assert.deepEqual(toolsOf(items).map(t => t.tool_call_id), ['t1', 't2', 't3', 't4', 't5', 't6'])
  assert.equal(collapsedLine(items), '过程 · 6 步')
})

test('折叠行：停下 / 出错带结果；用时写法', () => {
  const items: TraceItem[] = [{ kind: 'tool', t: { tool_call_id: 't', name: 'x', status: 'cancelled', started_at: 0, ended_at: 185_000 } }]
  assert.equal(collapsedLine(items, 'interrupted'), '过程 · 1 步 · 3 分 05 秒 · 已停止')
  assert.equal(collapsedLine(items, 'failed'), '过程 · 1 步 · 3 分 05 秒 · 没做完')
  assert.equal(collapsedLine([{ kind: 'think', r: { reasoning_id: 'r', text: 'x' } }]), '')
  assert.equal(fmtSpan(800), '1 秒')
  assert.equal(fmtSpan(3_725_000), '1 小时 2 分')
  assert.equal(spanMs([]), null)
})

test('工具回包、内部动作、任务号和 prompt 不作时间线文案，保留失败结果', () => {
  const t = { tool_call_id: 't', name: 'cron.use', status: 'error', args: { action: 'view', job_id: 'job_123' },
    label: '定时任务没安排上：view · 没有这个定时任务（cron.list 查 job_id）', summary: '{"tasks":[{"prompt":"私有内容"}]}' }
  assert.equal(stepAction(t), '查看定时任务')
  assert.equal(stepAction({ name: 'pam.exec' }), '执行命令')
  assert.equal(stepAction({ name: 'opaque_unknown_tool' }), '操作')
  assert.equal(stepOutcome(t), '没有找到这个定时任务')
  assert.equal(stepOutcome({ ...t, status: 'cancelled' }), '已停止')
  assert.equal(stepOutcome({ ...t, status: 'denied' }), '已拒绝')
  assert.equal(stepAction({ ...t, name: 'cron.list', args: {} }), '查看定时任务')
  assert.equal(stepAction({ ...t, name: 'memory.search', args: {} }), '搜索记忆')
  assert.equal(stepAction({ ...t, name: 'annual_report', args: { action: 'generate' } }), '生成年度总结')
  assert.equal(stepAction({ ...t, name: 'annual_report.usage', args: {} }), '统计年度用量')
  assert.equal(stepAction({ ...t, name: 'annual_report.latest', args: {} }), '读取年度总结')
  assert.equal(stepAction({ ...t, name: 'annual_report', args: { action: 'reangle' } }), '切换年报视角')
  assert.equal(statusText({ phase: 'tool', text: '正在安排定时任务：list' }, { ...t, status: 'running' }), '正在查看定时任务…')
  assert.equal(statusText({ phase: 'approval', text: 'job_123' }), '等你确认')
  assert.equal(publicTarget(t.summary), '')
  assert.equal(publicTarget('staged sip_1d3ac883de8d'), '')
  assert.equal(publicTarget('job_id'), '')
  assert.equal(publicTarget('上海天气'), '上海天气')
  assert.equal(stepAction({ ...t, name: 'web_search', web: { kind: 'search', query: '上海天气' } }), '搜索：上海天气')
})

test('旧 Core 不带 step：保持到达顺序', () => {
  const m: Message = { message_id: 'a', role: 'assistant', text: '', presentations: [], created_at: 1,
    reasoning: [{ reasoning_id: 'r', text: 'x', ended_at: 1 }], tools: [{ tool_call_id: 't', name: 'pam.read', status: 'ok' }] }
  assert.deepEqual(itemsOf(m).map((x) => x.kind), ['think', 'tool'])
})

test('模型编辑页开关：不支持的灰着，关不掉的灰着开，识图不知道时开着、手动定过给「改回自动」', () => {
  assert.deepEqual(thinkingRow({ on: true, available: true }), { checked: true, disabled: false, sub: '让模型先想再答，回答更稳，会多用一些额度' })
  assert.deepEqual(thinkingRow({ on: false, available: false }), { checked: false, disabled: true, sub: '这个模型不支持' })
  assert.equal(thinkingRow({ on: true, available: false, always: true })!.checked, true)
  assert.equal(thinkingRow(undefined), null)
  assert.equal(visionRow({ on: null, auto: null, manual: null })!.checked, true)
  assert.equal(visionRow({ on: false, auto: true, manual: false })!.checked, false)
  assert.equal(visionRow({ on: false, auto: true, manual: false })!.manual, true)
  assert.equal(visionRow({ on: true, auto: true, manual: null })!.manual, false)
})

test('交办的事：一行两行字，排着的不写第几个、不写已做多久', () => {
  const t0 = 1_000_000
  assert.equal(itemName({ kind: 'subagent', title: '查一下天气' }), '子任务 · 查一下天气')
  assert.equal(itemLine({ state: 'running', started_at: t0 }, t0 + 30_000), '刚开始 · 在做')
  assert.equal(itemLine({ state: 'running', started_at: t0 }, t0 + 2 * 60_000), '已做 2 分钟 · 在做')
  assert.equal(itemLine({ state: 'needs_user', started_at: t0 }, t0 + 75 * 60_000), '已做 1 小时 15 分 · 等你处理')
  assert.equal(itemLine({ state: 'queued', started_at: t0 }, t0 + 5 * 60_000), '排着，前面的做完就开始')
  assert.equal(headLine(1), '1 件事在后台做')
  assert.equal(headLine(3), '3 件事在后台做')
  assert.equal(itemName({ kind: 'annual_report', title: '2026 · 正在扫描本机年度记录' }), '年度总结 · 2026 · 正在扫描本机年度记录')
  assert.ok(opensInline('command') && opensInline('subagent') && opensInline('annual_report') && !opensInline('browser'))
})
