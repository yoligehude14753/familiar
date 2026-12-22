// 干什么：审批卡上的放权按钮（以后发给 X 都直接发 / 以后所有邮件都直接发 / 这个网站 / 这个服务）、决定后的说法、权限页「记住的选择」的文案。
// 怎么跑：web/node_modules/.bin/rolldown web/test/approvalOptions.test.ts --file /tmp/pam-approvalOptions.test.cjs --platform node --format cjs && node --test /tmp/pam-approvalOptions.test.cjs
// 需要：web/node_modules；不连 Core。渲染审批卡，并调用权限页实际使用的授权文案函数。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { ApprovalCard, ApprovalBatch } from '../src/components/ApprovalCard'
import { CoreCtx } from '../src/lib/core'
import { grantLabel, grantDetail, type Grant } from '../src/pages/Permissions'
import { batchLabel, grantOptions, grantedText, moreOptions, optionOf, optionsOf, phoneGrantText } from '../src/lib/approvalOptions'
import type { Approval } from '../src/lib/types'

const core = { info: { state: 'connected' } } as any
const render = (a: Approval) => renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, h(ApprovalCard, { a, onDecide: async () => {} })))
const textOf = (html: string) => html.replace(/<[^>]*>/g, '')

const send = (over: Partial<Approval> = {}, card: Record<string, unknown> = {}): Approval => ({
  approval_id: 'apr_1', kind: 'send', status: 'pending',
  card: { kind: 'send', channel: 'email', recipient: 'bob@example.com', recipient_display: 'Bob', body: 'hi', ...card },
  ...over,
} as Approval)

test('手机 App 卡：显示 App 和动作，Core 没给范围就没有放权按钮', () => {
  const a = send({ options: [opt('allow_once', '执行这次'), opt('deny', '取消这次')] }, { channel: 'app', recipient: 'com.xunmeng.pinduoduo', recipient_display: '拼多多', intent: '提交评价', body: '宝贝很好' })
  const html = render(a)
  for (const text of ['在手机 App 里操作', '拼多多', '提交评价', '宝贝很好']) assert.ok(textOf(html).includes(text))
  assert.deepEqual([...html.matchAll(/<button[^>]*>([^<]*)<\/button>/g)].map((m) => m[1]), ['取消这次', '执行这次'])
  assert.doesNotMatch(html, /ap-grants|更多选项/)
})

test('命令访问内网卡：显示访问内网标题、地址和命令，不给放权按钮', () => {
  const a = send({}, { channel: 'local_net', recipient: '127.0.0.1', recipient_display: '127.0.0.1', body: 'curl http://127.0.0.1:18810/', editable: false })
  const html = render(a)
  assert.match(html, /<h3[^>]*>[^<]*访问内网[^<]*127\.0\.0\.1<\/h3>/)
  assert.match(html, /<dt>地址<\/dt><dd>127\.0\.0\.1<\/dd>/)
  assert.match(html, /<dt>命令<\/dt><dd><div[^>]*>curl http:\/\/127\.0\.0\.1:18810\/<\/div>/)
  assert.doesNotMatch(html, /ap-grants|更多选项/)
})

test('决定后的说法：按 Core 回的 granted', () => {
  const done = (granted: Approval['granted']) => send({ status: 'approved', decision: 'allow_always', granted })
  assert.equal(grantedText(done({ scope: 'channel', value: 'email', effect: 'allow', text: '以后所有邮件都直接发' })), '以后所有邮件都直接发')
  assert.equal(grantedText(done({ scope: 'recipient', value: 'Bob', effect: 'allow', text: '以后发给 Bob 都直接发' })), '以后发给 Bob 都直接发')
  assert.equal(grantedText(done({ scope: 'channel', value: 'email', effect: 'allow' })), null)  // Core 没给句子：不显示，端上不补
  assert.equal(grantedText(done(null)), null)
  assert.equal(grantedText(send()), null)
})

test('放权按钮直接在卡上，文字来自 Core，打开更多选项前即可看到', () => {
  const html = render(send({ options: [opt('allow_once', '只发这封'), opt('allow_always:recipient', '以后直接发给 Bob', { scope: 'recipient' }), opt('deny_always:recipient', '不再发给 Bob', { scope: 'recipient' })] }))
  assert.match(html, /<div class="ap-grants"><button[^>]*>以后直接发给 Bob<\/button><\/div>/)
  assert.ok(textOf(html).includes('只发这封'))
  assert.ok(textOf(html).includes('更多选项'))
  assert.ok(!textOf(html).includes('不再发给 Bob'), '拒绝的更多选项初始收起')
})

test('权限页授权文案认得渠道、服务和工作流范围', () => {
  const grant = (scope_kind: string, scope_value: string): Grant => ({ grant_id: 'g1', tool: 'message.send', effect: 'allow', lifetime: 'durable', scope_type: null, scope_kind, scope_value })
  for (const [kind, value, expected] of [['channel', 'email', '所有邮件'], ['channel', 'sms', '所有短信'], ['connector_all_actions', '日历服务', '日历服务'], ['workflow', '每日汇总@v2', '每日汇总']]) {
    const label = grantLabel(grant(kind, value))
    assert.ok(label.includes(expected), label)
    assert.ok(label.includes('允许'), label)
    assert.ok(!label.includes('@v2'))
  }
})

// 手机 App 卡（channel=app）：Core 给三档 batch / app / kind，risk 是 outbound（发送）或 destructive（删除）
const tap = (risk: string, over: Partial<Approval> = {}, card: Record<string, unknown> = {}) => send({ ...over }, { channel: 'app', recipient: 'com.tencent.mm', recipient_display: '微信', intent: '发送', phone_risk: risk, ...card })

test('手机 App 卡决定后：状态行显示 Core 给的 granted.text；batch 没有 granted 也写清', () => {
  const done = (g: Approval['granted'], risk = 'outbound', decision = 'allow_always') => tap(risk, { status: g?.effect === 'deny' ? 'denied' : 'approved', decision, granted: g })
  assert.equal(grantedText(done({ scope: 'app', value: '微信', effect: 'allow', text: '以后在 微信 里发送都直接做' })), '以后在 微信 里发送都直接做')
  assert.equal(grantedText(done({ scope: 'kind', value: 'destructive', effect: 'allow', text: '以后手机上删除都直接做' }, 'destructive')), '以后手机上删除都直接做')
  assert.equal(grantedText(done({ scope: 'app', value: '微信', effect: 'deny', text: '以后在 微信 里不再删除' }, 'destructive', 'deny_always')), '以后在 微信 里不再删除')
  assert.equal(grantedText(done({ scope: 'kind', value: 'outbound', effect: 'deny', text: '以后手机上不再发送' }, 'outbound', 'deny_always')), '以后手机上不再发送')
  assert.equal(grantedText(done(null)), null)
  assert.equal(phoneGrantText(null, 'money', 'allow'), '')
})

test('权限页文案函数：手机授权按 App / 手机写，不显示原始包名、风险值和工具名', () => {
  assert.equal(phoneGrantText('微信', 'outbound', 'allow'), '以后在 微信 里发送都直接做')
  assert.equal(phoneGrantText(null, 'destructive', 'allow'), '以后手机上删除都直接做')
  assert.equal(phoneGrantText('微信', 'destructive', 'deny'), '以后在 微信 里不再删除')
  assert.equal(phoneGrantText(null, 'outbound', 'deny'), '以后手机上不再发送')
  const g: Grant = { grant_id: 'g1', tool: 'channel:app', effect: 'allow', lifetime: 'durable', scope_type: null, scope_kind: 'app', scope_value: 'com.tencent.mm:outbound', phone: { app: '微信', risk: 'outbound' } }
  assert.equal(grantLabel(g), phoneGrantText('微信', 'outbound', 'allow'))
  assert.match(grantDetail(g), /手机 App/)
  for (const value of [grantLabel(g), grantDetail(g)]) assert.doesNotMatch(value, /com\.tencent\.mm|outbound|channel:app/)
})

test('付款卡按 Core rows 的顺序显示，商品行渲染列表', () => {
  const a = { approval_id: 'pay1', kind: 'payment', status: 'pending', card: { kind: 'payment', currency: 'CNY', amount_minor: 1200, rows: [
    { key: 'address', label: '配送位置', value: '测试地址' },
    { key: 'items', label: '这次商品', value: '不应代替逐样列表' },
    { key: 'amount', label: '本次金额', value: '¥12' },
  ], lines: [{ name: '测试商品', qty: 2, subtotal_minor: 1200, keep: true }], lines_editable: true } } as Approval
  const html = render(a)
  assert.deepEqual([...html.matchAll(/<dt>([^<]*)<\/dt>/g)].map((m) => m[1]), ['地址', '商品', '金额'])
  assert.match(html, /<ul[^>]*aria-label="商品"[^>]*>[\s\S]*测试商品[\s\S]*<\/ul>/)
  assert.ok(!textOf(html).includes('不应代替逐样列表'))
  assert.match(html, /<strong[^>]*>¥12<\/strong>/)
})

test('已决定卡状态显示决定位置，过期卡不显示', () => {
  for (const status of ['approved', 'denied', 'timed_out'] as const) {
    const html = render(send({ status, decided_where: '在测试 Mac 上批准' }))
    const row = html.match(/role="status">([\s\S]*?)<\/div>/)
    assert.ok(row, status)
    assert.equal(textOf(row[1]).includes('在测试 Mac 上批准'), status !== 'timed_out')
  }
})

test('功能关闭作废卡显示 Core 的停止原因', () => {
  const html = render(send({ status: 'timed_out', stop_reason: '因测试功能关闭停止' }))
  const row = html.match(/role="status">([\s\S]*?)<\/div>/)
  assert.ok(row)
  assert.equal(textOf(row[1]), '因测试功能关闭停止')
})

const opt = (id: string, label: string, extra: Record<string, unknown> = {}) => ({ id, decision: id.split(':')[0], label, ...extra })

test('选项只显示 Core 给了文字的；没有 label 的不显示、也不补默认文字', () => {
  const a = send({ options: [opt('allow_once', '发出去'), opt('deny', ''), { id: 'allow_session', decision: 'allow_session' } as never, opt('allow_always:recipient', '以后都发给 Bob', { scope: 'recipient', value: 'Bob' }), opt('deny_always:recipient', '别再发给 Bob', { scope: 'recipient' })] })
  assert.equal(optionOf(a, 'allow_once')?.label, '发出去')
  assert.equal(optionOf(a, 'deny'), undefined)
  assert.deepEqual(optionsOf(a).map((o) => o.id), ['allow_once', 'allow_always:recipient', 'deny_always:recipient'])
  assert.deepEqual(grantOptions(a).map((o) => [o.scope, o.label]), [['recipient', '以后都发给 Bob']])
  assert.deepEqual(moreOptions(a).map((o) => o.id), ['deny_always:recipient'])
  assert.deepEqual(optionsOf(send()), [])  // 老 Core / 模型没给：没有选项
})

test('批量行和「不用了」的字只来自各卡自己的 options（端上不写死「全部允许 / 不用了」）', () => {
  const o = (id: string, label: string) => ({ id, decision: id, label })
  const a = send({ options: [o('allow_once', '都发出去'), o('deny', '都不发'), o('dismiss', '先不管')] as Approval['options'] })
  const b = send({ options: [o('allow_once', '都发出去'), o('deny', '都不发')] as Approval['options'] })
  assert.equal(batchLabel([a, b], 'allow_once'), '都发出去')
  assert.equal(batchLabel([a, b], 'deny'), '都不发')
  assert.equal(optionOf(a, 'dismiss')?.label, '先不管')
  assert.deepEqual(moreOptions(a).map((x) => x.id), [])  // dismiss 不进「更多选项」
  const c = send({ options: [o('allow_once', '发了吧'), o('deny', '都不发')] as Approval['options'] })
  assert.equal(batchLabel([a, c], 'allow_once'), null)  // 字不一致：不出批量按钮
  assert.equal(batchLabel([a, send()], 'allow_once'), null)  // 有一张没给字：端上不补
  assert.equal(batchLabel([], 'deny'), null)
  const html = renderToStaticMarkup(h(ApprovalBatch, { items: [a, b], onDecide: async () => {} }))
  assert.ok(textOf(html).includes('都发出去') && textOf(html).includes('都不发'))
  assert.doesNotMatch(textOf(html), /全部允许|全部拒绝|不用了/)
})
