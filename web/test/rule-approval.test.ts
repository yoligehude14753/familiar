// 干什么：规则确认卡（Core 的 permissions.grant 只出卡、点了才记下授权）：认出 card.rule、按规则文案渲染（以后……不用问 / 以后都不做）、
//   说清 what 和范围、按钮用卡上下发的 label、决定回传那个选项的 option_id（不再自己拼范围）；危险命令的类也走这一支。
// 怎么跑（web/ 下）：npx rolldown test/rule-approval.test.ts --file /tmp/rule-approval.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/rule-approval.test.mjs
// 需要：web/node_modules；服务端渲染 + 假 client，不连 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { ApprovalCard, statusLine } from '../src/components/ApprovalCard'
import { CoreCtx } from '../src/lib/core'
import { ChatStore } from '../src/lib/chat'
import { optionIdOf } from '../src/lib/approvalOptions'
import { batchable, ruleButtons, ruleOf, ruleScope, ruleStatusLine, ruleTitle } from '../src/lib/ruleCard'
import type { Approval, ApprovalOption } from '../src/lib/types'

const core = { info: { state: 'connected' } } as any
const render = (a: Approval) => renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, h(ApprovalCard, { a, onDecide: async () => {} })))
const textOf = (html: string) => html.replace(/<[^>]*>/g, '')
const buttons = (html: string) => [...html.matchAll(/<button[^>]*>([^<]*)<\/button>/g)].map((m) => m[1])

const opts: ApprovalOption[] = [
  { id: 'allow_always:recipient', decision: 'allow_always', scope: 'recipient', value: 'Bob', label: '以后发给 Bob 都直接发' },
  { id: 'allow_always:channel', decision: 'allow_always', scope: 'channel', value: 'email', label: '以后所有邮件都直接发' },
  { id: 'deny_always:recipient', decision: 'deny_always', scope: 'recipient', value: 'Bob', label: '以后都不发给 Bob' },
  { id: 'allow_once', decision: 'allow_once', label: '这次允许' },
  { id: 'deny', decision: 'deny', label: '这次不发' },
]

/** Core 的 permissions.grant 出的规则卡：kind 还是 send（危险命令的类是 danger），另带 rule / rule_effect / subject */
const ruleCard = (over: Partial<Approval> = {}, card: Record<string, unknown> = {}): Approval => ({
  approval_id: 'apr_rule', kind: 'send', status: 'pending',
  card: {
    kind: 'send', channel: 'email', recipient: 'bob@example.com', recipient_display: 'Bob', editable: false,
    rule: { effect: 'allow', scope_kind: 'recipient', scope_value: 'Bob', what: '给 bob@example.com 发邮件' },
    rule_effect: 'allow', subject: '给 bob@example.com 发邮件', ...card,
  },
  options: opts, ...over,
})

test('认得出 card.rule；没有 rule（老 Core / 普通卡）就不当规则卡', () => {
  const r = ruleOf(ruleCard().card)!
  assert.deepEqual([r.effect, r.scope_kind, r.scope_value, r.what], ['allow', 'recipient', 'Bob', '给 bob@example.com 发邮件'])
  assert.equal(ruleOf({ kind: 'send', channel: 'email', recipient: 'bob@example.com' }), null)
  assert.equal(ruleOf(undefined), null)
  // 方向认不出（新 Core 以后加的）不硬按规则画：退回普通卡
  assert.equal(ruleOf({ kind: 'send', rule: { effect: 'ask' as any, scope_kind: 'recipient', what: 'x' } }), null)
})

test('标题说「以后……不用问 / 以后都不做」，并把 what 说清楚', () => {
  assert.deepEqual(ruleTitle(ruleOf(ruleCard().card)!), ['以后不用问', '以后「给 bob@example.com 发邮件」不用再问你'])
  const deny = ruleOf(ruleCard({}, { rule: { effect: 'deny', scope_kind: 'recipient', scope_value: 'Bob', what: '给 bob@example.com 发邮件' } }).card)!
  assert.deepEqual(ruleTitle(deny), ['以后都不做', '以后都不做「给 bob@example.com 发邮件」'])
})

test('范围一行说清管到哪儿（收件人 / 渠道 / 网站 / 服务 / 危险命令的类）', () => {
  const of = (scope_kind: string, scope_value = '') => ruleScope({ effect: 'allow', scope_kind, scope_value, what: 'x' })
  assert.equal(of('recipient', 'Bob'), '只对 Bob')
  assert.equal(of('channel', 'email'), '所有邮件')
  assert.equal(of('channel', 'sms'), '所有短信')
  assert.equal(of('domain', 'example.com'), '只在 example.com')
  assert.equal(of('connector_all_actions', 'GitHub'), '「GitHub」的所有操作')
  assert.equal(of('danger_class', 'rm_rf'), '这一类的命令')
  assert.equal(of('recipient'), '')
})

test('按钮怎么摆：和规则同向的当主按钮，别的范围进放权那一行，「这一次」进最后一行', () => {
  const a = ruleCard()
  const { primary, grants, more } = ruleButtons(a, ruleOf(a.card)!)
  assert.equal(primary!.id, 'allow_always:recipient')
  assert.deepEqual(grants.map((o) => o.id), ['allow_always:channel', 'deny_always:recipient'])
  assert.deepEqual(more.map((o) => o.id), ['allow_once', 'deny'])
  // 「以后都不做」的卡：拒绝那一档才是用户要的，当主按钮
  const d = ruleCard({}, { rule: { effect: 'deny', scope_kind: 'recipient', scope_value: 'Bob', what: '发邮件给 Bob' } })
  assert.equal(ruleButtons(d, ruleOf(d.card)!).primary!.id, 'deny_always:recipient')
  // Core 一条放权选项都没下发文字：退回用剩下的当主按钮，卡不至于点不了
  const bare = ruleCard({ options: [opts[3], opts[4]] })
  const b = ruleButtons(bare, ruleOf(bare.card)!)
  assert.equal(b.primary!.id, 'allow_once')
  assert.deepEqual(b.grants, [])
  assert.deepEqual(b.more.map((o) => o.id), ['deny'])
})

test('决定回传卡上下发的那条 option_id（同决定 + 同范围），不自己拼范围', () => {
  const a = ruleCard()
  assert.equal(optionIdOf(a, 'allow_always', 'recipient'), 'allow_always:recipient')
  assert.equal(optionIdOf(a, 'allow_always', 'channel'), 'allow_always:channel')
  assert.equal(optionIdOf(a, 'deny_always', 'recipient'), 'deny_always:recipient')
  assert.equal(optionIdOf(a, 'allow_once'), 'allow_once')
  // 卡上没有这个组合：不发一个必被 Core 拒的 id
  assert.equal(optionIdOf(a, 'allow_always', 'domain'), undefined)
})

test('approval.decide 带 option_id 发出，scope 照旧当声明，不自造 lifetime', async () => {
  const calls: { m: string; p: any }[] = []
  const c: any = {
    on: () => {}, onState: () => () => {}, info: { state: 'connected' }, session: { node_id: 'n', access_token: 'pat' },
    request: async (m: string, p: any) => { calls.push({ m, p }); return { approval: { ...ruleCard({ status: 'approved', decision: 'allow_always' }) } } },
  }
  const store = new ChatStore(c)
  const a = ruleCard()
  await store.decide(a.approval_id, 'allow_always', undefined, 'recipient', undefined, optionIdOf(a, 'allow_always', 'recipient'))
  const call = calls.find((x) => x.m === 'approval.decide')!
  assert.deepEqual(call.p, { approval_id: 'apr_rule', decision: 'allow_always', option_id: 'allow_always:recipient', scope: 'recipient' })
  assert.equal('lifetime' in call.p, false)
})

test('待批：按规则卡渲染，不按渠道拼「想给…发邮件」，按钮就是卡上那几句', () => {
  const html = render(ruleCard())
  const t = textOf(html)
  assert.doesNotMatch(t, /想给 bob@example\.com 发一封邮件/) // 老的发送卡标题（卡片文不对题的那种）
  for (const s of ['以后不用问', '以后「给 bob@example.com 发邮件」不用再问你', '规则', '给 bob@example.com 发邮件', '范围', '只对 Bob', '点了才记下这条规则']) {
    assert.ok(t.includes(s), `缺「${s}」`)
  }
  assert.deepEqual(buttons(html), ['以后发给 Bob 都直接发', '以后所有邮件都直接发', '以后都不发给 Bob', '这次允许', '这次不发'])
})

test('危险命令的类：同一支规则卡，摆命令原文和命中的类，不是「执行前需要你确认」', () => {
  const a = ruleCard({ kind: 'danger', options: [
    { id: 'allow_always:danger_class', decision: 'allow_always', scope: 'danger_class', value: 'rm_rf', label: '这一类以后不用问' },
    { id: 'deny', decision: 'deny', label: '不执行' },
  ] }, {
    kind: 'danger', channel: undefined, recipient: undefined, recipient_display: undefined, editable: false,
    command: 'rm -rf /tmp/build', classes: [{ key: 'rm_rf', label: '递归强制删除', reason: '' }],
    rule: { effect: 'allow', scope_kind: 'danger_class', scope_value: 'rm_rf', what: 'rm -rf /tmp/build' },
  })
  const html = render(a)
  const t = textOf(html)
  assert.doesNotMatch(t, /执行前需要你确认/) // 它记的是「这一类以后不用问」，不是执行这一次
  for (const s of ['以后不用问', '以后「rm -rf /tmp/build」不用再问你', 'rm -rf /tmp/build', '这一类的命令：递归强制删除']) assert.ok(t.includes(s), `缺「${s}」`)
  assert.deepEqual(buttons(html), ['这一类以后不用问', '不执行']) // 文字只来自卡上的选项，不自造
})

test('规则卡不进「全部允许」批量行（kind 也是 send，批量会把它悄悄收掉）', () => {
  assert.equal(batchable(ruleCard()), false)
  assert.equal(batchable(ruleCard({}, { rule: undefined, rule_effect: undefined, subject: undefined })), true) // 普通发送卡照旧能批量
  assert.equal(batchable(ruleCard({ status: 'approved' })), false)
  assert.equal(batchable(ruleCard({ kind: 'payment' })), false)
})

test('决定后的说法：按这条规则记没记下说，不说「已发送」', () => {
  const done = (over: Partial<Approval>) => statusLine(ruleCard(over), 'Familiar')!
  const allow = done({ status: 'approved', decision: 'allow_always', granted: { scope: 'recipient', value: 'Bob', effect: 'allow', text: '以后发给 Bob 都直接发' } })
  assert.deepEqual(allow, { icon: 'check', text: '已记下 · 以后发给 Bob 都直接发' })
  assert.deepEqual(ruleStatusLine(ruleCard({ status: 'approved', decision: 'allow_always' }), ruleOf(ruleCard().card)!),
    { icon: 'check', text: '已记下 · 以后「给 bob@example.com 发邮件」不用再问' })
  const deny = done({ status: 'denied', decision: 'deny_always', granted: { scope: 'recipient', value: 'Bob', effect: 'deny', text: '以后都不发给 Bob' } })
  assert.deepEqual(deny, { icon: 'close', text: '已拒绝 · 以后都不发给 Bob' })
  assert.match(done({ status: 'denied', decision: 'deny' }).text, /没有记下这条规则，以后照常问你/)
  assert.match(done({ status: 'approved', decision: 'allow_once' }).text, /这次没有记下规则/)
  assert.match(done({ status: 'timed_out' }).text, /已过期，这条规则没有记下/)
  // 关掉功能时作废的卡：Core 写好的原因照显示
  assert.deepEqual(done({ status: 'timed_out', stop_reason: '因功能关闭停止' }), { icon: 'clock', text: '因功能关闭停止' })
  assert.equal(done({ status: 'pending' }), null)
})

test('已决定的规则卡：状态行 + 没有按钮', () => {
  const html = render(ruleCard({ status: 'approved', decision: 'allow_always', granted: { scope: 'recipient', value: 'Bob', effect: 'allow', text: '以后发给 Bob 都直接发' }, decided_where: '在 Mac 上批准' }))
  const t = textOf(html)
  assert.ok(t.includes('已记下 · 以后发给 Bob 都直接发 · 在 Mac 上批准'))
  assert.deepEqual(buttons(html), [])
})
