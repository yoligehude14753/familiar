// 干什么：手机付款卡的卡名和批后状态按这一下实际做的事（card.stage：review 进结算页核对 / order 下单 / pay 付款），没有 stage 的网页结账卡沿用原说法；商品只读到一部分时卡上注明。
// 怎么跑：web/node_modules/.bin/rolldown web/test/payStage.test.ts --file /tmp/pam-payStage.test.cjs --platform node --format cjs && node --test /tmp/pam-payStage.test.cjs
// 需要：web/node_modules；不连 Core。纯函数与审批卡服务端渲染。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { ApprovalCard } from '../src/components/ApprovalCard'
import { CoreCtx } from '../src/lib/core'
import { payStageText } from '../src/lib/approvalOptions'

test('进结算页核对的卡不说下单、批完不说已批准付款', () => {
  const s = payStageText('review', 'Familiar', '某外卖 App')
  assert.equal(s.cat, '进结算页核对')
  assert.equal(s.head, 'Familiar 想在 某外卖 App 进结算页核对')
  assert.deepEqual([s.expired, s.denied, s.allowed], ['已过期，没有进结算页。', '已拒绝，没有进结算页', '已批准进结算页核对'])
})

test('下单与付款各说各的', () => {
  const o = payStageText('order', 'Familiar', '某外卖 App'), p = payStageText('pay', 'Familiar', '')
  assert.deepEqual([o.cat, o.head, o.allowed], ['下单', 'Familiar 想在 某外卖 App 下单', '已批准下单'])
  assert.deepEqual([p.cat, p.head, p.allowed, p.denied], ['付款', 'Familiar 想付款', '已批准付款', '已拒绝，没有付款'])
})

test('没有 stage 的付款卡（网页结账 / 老 Core）沿用原来的说法', () => {
  const s = payStageText(undefined, 'Familiar', 'shop.example')
  assert.deepEqual([s.cat, s.head, s.expired, s.denied, s.allowed], ['结账', 'Familiar 想在 shop.example 下单', '已过期，没有下单。', '已拒绝，没有下单', '已批准付款'])
})

test('各阶段的卡名和决定状态真实渲染，商品行保留 Core 提醒', () => {
  for (const stage of ['review', 'order', 'pay', undefined]) {
    const expected = payStageText(stage, 'mili', '测试商户')
    for (const [status, text] of [['approved', expected.allowed], ['denied', expected.denied], ['timed_out', expected.expired]]) {
      const a = { approval_id: 'p1', kind: 'payment', status, card: { kind: 'payment', stage, merchant: '测试商户', rows: [{ key: 'items', label: '商品', value: '测试商品', note: '只读到部分商品，请核对' }] } } as any
      const html = renderToStaticMarkup(h(CoreCtx.Provider, { value: { info: { state: 'connected' } } as any }, h(ApprovalCard, { a, onDecide: async () => {} })))
      assert.ok(html.includes(expected.cat + ' · ' + expected.head))
      const row = html.match(/role="status">([\s\S]*?)<\/div>/)
      assert.ok(row)
      assert.equal(row[1].replace(/<[^>]*>/g, ''), text)
      assert.ok(html.includes(a.card.rows[0].note))
    }
  }
})
