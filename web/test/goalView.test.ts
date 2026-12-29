// 干什么：目标列表卡片 / 详情页的「看得懂」推导（lib/goalView）：状态、一句话标题、摘要（去掉（on_track）尾巴）、描述折叠、
//         「差一步」短卡（做了什么 / 产物 / 最后一步 / 点了会发生什么，各自标题一行、细节折叠）；并和 Android 共用 proto/fixtures/goal_view/goals.json 逐例对账。
// 怎么跑：web/node_modules/.bin/rolldown web/test/goalView.test.ts --file /tmp/pam-goalView.test.cjs --platform node --format cjs && node --test /tmp/pam-goalView.test.cjs
// 需要：web/node_modules；纯函数，不连 Core。从仓库根跑（读 proto/ 下的样例）。
import './env-stub'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { Blurb, GoalStateLine } from '../src/components/GoalParts'
import { goalText, handoffLine } from '../src/lib/goalLoop'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { blurb, cardStatus, cleanMomentum, descFold, goalState, goalTitle, headline, oneLine, stateLabel, stateTone, stepCards, widthOf } from '../src/lib/goalView'
import type { Goal } from '../src/lib/types'

type Case = { name: string; goal: Goal; expect?: Summary }
type Summary = {
  headline: string; fullTitle: boolean; state: string; label: string; tone: string; blurb: { text: string; more: string }
  desc: { inline: string; folded: boolean }; cards: { key: string; icon: string; title: string; status: string; tone: string }[]
}
const fixture = JSON.parse(readFileSync(resolve('proto/fixtures/goal_view/goals.json'), 'utf8')) as { cases: Case[] }

test('目标摘要、来源和历史尝试保留具体事实，不露工具调用和对话编号', () => {
  const raw = 'DSH 会话 session-d7e3b115 的评审意见'
  const g = { title: 'Puse设备接入', summary: raw, momentum: 'memory.search 未命中' } as Goal
  assert.equal(goalTitle(g), 'Familiar设备接入')
  assert.deepEqual(blurb(g), { text: 'DSH 对话的评审意见', more: '搜索记忆 未命中' })
  assert.equal(handoffLine({ tool: 'DSH', project: '会话 session-d7e3b115' }), '从 DSH 发现 · 对话')
  for (const meta of [undefined, raw]) {
    const html = renderToStaticMarkup(h(GoalStateLine, { g, meta, subs: true }))
    assert.match(html, /DSH 对话的评审意见/)
    assert.doesNotMatch(html, /session-|memory\.search/)
  }
  assert.equal(goalText('context.agent_sessions 查了近 300 小时，未找到记录'), '查询历史对话 查了近 300 小时，未找到记录')
  assert.equal(goalText('exec.run（device_id=mac-c060d1e0）被守卫拦下，没执行'), '执行命令因权限限制未执行')
  assert.equal(goalText('device||fs.read README.md 找不到文件'), '读取文件 README.md 找不到文件')
  assert.equal(goalText('device.invoke describe(mac-c060d1e0) 被守卫拦'), '查看设备信息 因权限限制未执行')
  assert.equal(goalText('session-storage 与 Puseless'), 'session-storage 与 Puseless')
  assert.equal(goalText('Puse147 和 PuseStrataTunnel 的 goal.history'), 'Familiar147 和 FamiliarStrataTunnel 的 目标历史')
  const steps = stepCards({ state: 'waiting', step: 'exec.run', effect: raw, did: '', where: '' })
  assert.deepEqual(steps.map(s => [s.title, s.detail]), [['执行命令', '执行命令'], ['DSH 对话的评审意见', 'DSH 对话的评审意见']])
  assert.equal(blurb({ description: raw }).text, 'DSH 对话的评审意见')
  assert.equal(g.summary, raw)
})

test('长标题、摘要、进展和说明合用一个全文按钮，短摘要无按钮', () => {
  const html = renderToStaticMarkup(h(Blurb, { text: '摘要', more: '最近进展', title: '完整标题', description: '完整描述' }))
  assert.equal(html.match(/<button/g)?.length, 1)
  assert.match(html, /aria-expanded="false">查看全文/)
  assert.doesNotMatch(html, /最近进展|完整标题|完整描述|>展开</)
  assert.doesNotMatch(renderToStaticMarkup(h(Blurb, { text: '短摘要', more: '', description: '' })), /<button/)
})

test('目标标题区分导入的目录前缀、真实名称与内部编号', () => {
  const title = 'Users-guest-Documents-my-project：录制演示'
  assert.equal(goalTitle({ title, origin: 'agent_history' }), 'my-project：录制演示')
  assert.equal(goalTitle({ title: '/home/guest/demo: check', origin: 'agent_history' }), 'demo: check')
  assert.equal(goalTitle({ title }), title)
  assert.equal(goalTitle({ title: 'goal_0123456789ab' }), '目标')
})

const summarize = (g: Goal): Summary => ({
  headline: headline(g.title), fullTitle: headline(g.title) !== g.title, state: goalState(g), label: stateLabel(goalState(g)), tone: stateTone(g), blurb: blurb(g),
  desc: descFold(g.description), cards: stepCards(g.loop?.last_step).map(({ key, icon, title, status, tone }) => ({ key, icon, title, status, tone })),
})

test('跨端契约：fixture 里每个目标推出的视图和约定一致（Android GoalViewTest 读同一份）', () => {
  assert.ok(fixture.cases.length >= 6)
  for (const c of fixture.cases) {
    assert.ok(c.expect, `${c.name} 没有 expect；实际是 ${JSON.stringify(summarize(c.goal))}`)
    assert.deepEqual(summarize(c.goal), c.expect, c.name)
  }
})

test('真实目标 goal_174426dcaae3：一句话标题、状态、差一步四张短卡，每张标题一行', () => {
  const c = fixture.cases.find((x) => x.name === 'real_waiting')!
  const s = summarize(c.goal)
  assert.equal(s.state, 'waiting')
  assert.equal(s.label, '等你定')
  assert.equal(s.headline, '回收站功能缺口收尾')
  assert.deepEqual(s.cards.map((x) => x.key), ['did', 'where', 'step', 'effect'])
  for (const x of s.cards) assert.ok(widthOf(x.title) <= 18 + 1, `${x.key} 标题太长：${x.title}`)
  assert.ok(!s.blurb.text.includes('on_track') && !s.blurb.more.includes('on_track'))
  assert.equal(s.desc.folded, true) // 2000 多字的描述折叠成「查看全文」
  assert.equal(s.cards.find((x) => x.key === 'where')!.title, 'trash-gap-check-2026-11-13.md')
})

test('oneLine：短的原样；去括号、去「你点头后：」引子、取第一句、逗号处断（加…）、硬截不切开英文词', () => {
  assert.equal(oneLine('回收站功能缺口收尾', 26), '回收站功能缺口收尾')
  assert.equal(oneLine('你定一件事：要不要跑一次真实验证（在你本地跑 test_trash.py），或者直接按这份核对把这件事算完成。', 18), '要不要跑一次真实验证…')
  assert.equal(oneLine('我在云端复制一份仓库副本跑 core/tests/test_trash.py 给你看结果', 18), '我在云端复制一份仓库副本跑…')
  assert.equal(oneLine('一二三四五六七八九十一二三四五六七八九十', 10), '一二三四五六七八九…')
  assert.equal(oneLine('', 10), '')
  assert.equal(oneLine(null, 10), '')
  assert.equal(oneLine('  a   b \n c ', 10), 'a b c')
})

test('cleanMomentum：去掉模型带的状态尾巴，别处的括号不动', () => {
  assert.equal(cleanMomentum('验证留给他定。（on_track）'), '验证留给他定。')
  assert.equal(cleanMomentum('落后了 (behind) 一点 (at_risk)'), '落后了 (behind) 一点')
  assert.equal(cleanMomentum('读到第 5 章（共 8 章）'), '读到第 5 章（共 8 章）')
  assert.equal(cleanMomentum(undefined), '')
})

test('blurb：summary 优先、进展放展开里；没有 summary 用进展；都没有取描述第一行', () => {
  assert.deepEqual(blurb({ summary: '一句话', momentum: '进展（on_track）' }), { text: '一句话', more: '进展' })
  assert.deepEqual(blurb({ summary: '同一句', momentum: '同一句' }), { text: '同一句', more: '' })
  assert.deepEqual(blurb({ summary: '', momentum: '只有进展' }), { text: '只有进展', more: '' })
  assert.deepEqual(blurb({ description: '\n  第一行  \n第二行' }), { text: '第一行', more: '' })
  assert.deepEqual(blurb({}), { text: '', more: '' })
})

test('descFold：一行短描述直接放；多行或超过 60 字折叠；空的不出', () => {
  assert.deepEqual(descFold('每周日 20:00 整理'), { inline: '每周日 20:00 整理', folded: false })
  assert.deepEqual(descFold('第一行\n第二行'), { inline: '', folded: true })
  assert.deepEqual(descFold('字'.repeat(61)), { inline: '', folded: true })
  assert.deepEqual(descFold('  '), { inline: '', folded: false })
  assert.deepEqual(descFold(undefined), { inline: '', folded: false })
})

test('状态：完成 > 等你定 > 你说不要 / 已放弃 > 进行中；进行中的持续推进出错时变色', () => {
  const ls = (state: string) => ({ status: 'finished', loop: { status: 'finished', display: { on: false, state: 'off', tone: 'none', can_resume: false, can_run_now: false, next: null, finish: 'stopped', waiting_you: state === 'waiting' }, last_step: { did: '', where: '', step: 's', effect: '', state } } })
  assert.equal(goalState({ status: 'completed', loop: null }), 'done')
  assert.equal(goalState(ls('waiting') as never), 'waiting')
  assert.equal(goalState(ls('declined') as never), 'closed')
  assert.equal(goalState({ status: 'retired' }), 'closed')
  assert.equal(goalState(ls('taken') as never), 'doing')
  assert.equal(goalState({ status: 'active', loop: null }), 'doing')
  const cf = (on: boolean) => ({ status: 'active', loop: { status: 'finished', display: { on: false, state: 'off', tone: 'none', can_resume: false, can_run_now: false, next: null, finish: 'done', waiting_you: false, waiting_confirm: on } } })
  assert.equal(goalState(cf(true) as never), 'confirm') // 自己的目标到点 / 做完：待确认
  assert.equal(stateLabel('confirm'), '待确认')
  assert.equal(goalState(cf(false) as never), 'doing') // 没标待确认的不误伤
  assert.equal(goalState({ ...cf(true), status: 'completed' } as never), 'done') // 他确认完成后是已完成
  assert.equal(stateTone({ status: 'active', loop: { status: 'failing', display: { on: true, state: 'failing', tone: 'bad', can_resume: true, can_run_now: false, next: null, finish: null, waiting_you: false } } }), 'bad')
  assert.equal(stateTone({ status: 'active', loop: { status: 'stalled', display: { on: true, state: 'stalled', tone: 'warn', can_resume: true, can_run_now: false, next: null, finish: null, waiting_you: false } } }), 'warn')
  assert.equal(stateTone({ status: 'active', loop: null }), 'accent')
  assert.equal(stateTone({ status: 'completed' }), 'ok')
  assert.deepEqual([stateLabel('waiting'), stateLabel('doing'), stateLabel('done'), stateLabel('closed')], ['等你定', '进行中', '已完成', '已结束'])
})

test('差一步卡：替我做了之后只留前三张，状态跟着 Core 写的进度；没写进度时是「在做」', () => {
  const base = { did: '做了 A', where: 'a/b/c.md（说明）', step: '你定', effect: '点了会怎样' }
  const taken = stepCards({ ...base, state: 'taken', progress: { state: 'done', label: '办成了' } })
  assert.deepEqual(taken.map((c) => [c.key, c.status, c.tone]), [['did', 'done', 'ok'], ['where', 'ready', 'ok'], ['step', 'text:办成了', 'ok']])
  assert.equal(cardStatus(taken[2]), '办成了')
  assert.equal(cardStatus(stepCards({ ...base, state: 'taken', progress: null })[2]), '在做')
  const waiting = stepCards({ ...base, state: 'waiting' })
  assert.deepEqual(waiting.map((c) => cardStatus(c)), ['做完了', '备好了', '等你定', '点了才做'])
  assert.equal(waiting[1].title, 'c.md')
  assert.deepEqual(stepCards({ ...base, state: 'declined' }).map((c) => cardStatus(c)), ['做完了', '备好了', '你说不要'])
  assert.deepEqual(stepCards({ did: '', where: '', step: '', effect: '', state: 'waiting' }), [])
  assert.deepEqual(stepCards(null), [])
})
