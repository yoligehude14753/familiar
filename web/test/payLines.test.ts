// 干什么：付款审批卡逐样商品行的金额重算、去留 / 数量规则、批准时 keep 的生成（lib/payLines.ts），并验证发送的 keep 与付款卡控件渲染。
// 怎么跑：web/node_modules/.bin/rolldown web/test/payLines.test.ts --file /tmp/pam-payLines.test.cjs --platform node --format cjs && node --test /tmp/pam-payLines.test.cjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { ApprovalCard } from '../src/components/ApprovalCard'
import { CoreCtx } from '../src/lib/core'
import { ChatStore } from '../src/lib/chat'
import { canUncheck, defaultPicks, keepOf, lineSubtotal, picksTotal, sameAsDefault, setLineQty, toggleLine } from '../src/lib/payLines'
import type { PayLine } from '../src/lib/types'

const line = (over: Partial<PayLine> = {}): PayLine => ({ name: '商品', spec: null, qty: 1, subtotal_minor: 1000, keep: true, note: null, ...over })
// 这次要买的两样 + 购物车里原有的一样（默认不勾）；页面合计 = 3 样全算
const lines = [
  line({ name: '纸巾', qty: 2, subtotal_minor: 2990 }),
  line({ name: '牙膏', qty: 1, subtotal_minor: 1250, spec: '120g' }),
  line({ name: '旧耳机', qty: 1, subtotal_minor: 9900, keep: false, note: '购物车里原有的，不是这次要买的' }),
]
const card = { lines, amount_minor: 4240, page_total_minor: 14140 }

test('默认选择：金额等于 amount_minor，与默认相同', () => {
  const p = defaultPicks(lines)
  assert.deepEqual(p.map((x) => x.keep), [true, true, false])
  assert.equal(picksTotal(card, p), 4240)
  assert.ok(sameAsDefault(lines, p))
})

test('没有 page_total_minor：用 amount_minor 加回默认去掉那几行的小计再算', () => {
  const c = { lines, amount_minor: 4240 }
  assert.equal(picksTotal(c, defaultPicks(lines)), 4240)
  assert.equal(picksTotal(c, toggleLine(lines, defaultPicks(lines), 2)), 14140)
  assert.equal(picksTotal({ lines, amount_minor: null }, defaultPicks(lines)), null)
})

test('去掉一样：减它的小计；加回默认去掉的那样：加它的小计', () => {
  const p = toggleLine(lines, defaultPicks(lines), 1)
  assert.equal(picksTotal(card, p), 2990)
  assert.ok(!sameAsDefault(lines, p))
  assert.deepEqual(keepOf(lines, p), [{ index: 0, qty: 2 }])
  const all = toggleLine(lines, defaultPicks(lines), 2)
  assert.equal(picksTotal(card, all), 14140)
  assert.deepEqual(keepOf(lines, all), [{ index: 0, qty: 2 }, { index: 1, qty: 1 }, { index: 2, qty: 1 }])
})

test('改数量：± 改动件数 × 单价，取整到分；1–99 封顶', () => {
  let p = setLineQty(lines, defaultPicks(lines), 0, 3) // 纸巾单价 1495
  assert.equal(picksTotal(card, p), 4240 + 1495)
  assert.equal(lineSubtotal(lines[0], p[0]), 4485)
  assert.deepEqual(keepOf(lines, p), [{ index: 0, qty: 3 }, { index: 1, qty: 1 }])
  const odd = [line({ qty: 3, subtotal_minor: 1000 })] // 单价 333.33…
  assert.equal(picksTotal({ lines: odd, amount_minor: 1000 }, setLineQty(odd, defaultPicks(odd), 0, 2)), 667)
  assert.equal(lineSubtotal(odd[0], { keep: true, qty: 2 }), 667)
  p = setLineQty(lines, defaultPicks(lines), 0, 0)
  assert.equal(p[0].qty, 1)
  p = setLineQty(lines, defaultPicks(lines), 0, 500)
  assert.equal(p[0].qty, 99)
})

test('数量改回原样仍算与默认相同；去掉的行改过数量不影响', () => {
  let p = setLineQty(lines, defaultPicks(lines), 0, 5)
  p = setLineQty(lines, p, 0, 2)
  assert.ok(sameAsDefault(lines, p))
  p = defaultPicks(lines).map((x, i) => (i === 2 ? { ...x, qty: 7 } : x))
  assert.ok(sameAsDefault(lines, p))
})

test('没有小计的行：不能去掉、不能改数量，金额照算其余行', () => {
  const ls = [line({ name: '赠品', subtotal_minor: null, qty: 1 }), line({ qty: 2, subtotal_minor: 2000 })]
  const p0 = defaultPicks(ls)
  assert.equal(toggleLine(ls, p0, 0), p0)
  assert.equal(setLineQty(ls, p0, 0, 3), p0)
  assert.equal(lineSubtotal(ls[0], p0[0]), null)
  assert.equal(picksTotal({ lines: ls, amount_minor: 2000 }, setLineQty(ls, p0, 1, 3)), 3000)
})

test('至少留一样：最后一样不能取消', () => {
  const ls = [line(), line({ keep: false })]
  const p = defaultPicks(ls)
  assert.ok(!canUncheck(ls, p, 0))
  assert.equal(toggleLine(ls, p, 0), p)
  const both = toggleLine(ls, p, 1)
  assert.ok(canUncheck(ls, both, 0))
  assert.deepEqual(toggleLine(ls, both, 0).map((x) => x.keep), [false, true])
})

test('没有原件数的行：可整行去留、不能改数量，keep 里按 1 件报', () => {
  const ls = [line({ qty: null, subtotal_minor: 500 }), line()]
  const p = defaultPicks(ls)
  assert.equal(setLineQty(ls, p, 0, 3), p)
  assert.deepEqual(keepOf(ls, p), [{ index: 0, qty: 1 }, { index: 1, qty: 1 }])
  assert.equal(picksTotal({ lines: ls, amount_minor: 1500 }, toggleLine(ls, p, 0)), 1000)
})

test('改数量后的 keep 交给 approval.decide，只发选择不发金额', async () => {
  const sent: unknown[] = []
  const c = { on: () => () => {}, session: { node_id: 'n' }, request: async (method: string, params: unknown) => { sent.push([method, params]); return {} } } as any
  const picks = setLineQty(lines, toggleLine(lines, defaultPicks(lines), 1), 0, 3)
  assert.equal(picksTotal(card, picks), 4485)
  await new ChatStore(c).decide('pay1', 'allow_once', undefined, undefined, keepOf(lines, picks))
  assert.deepEqual(sent, [['approval.decide', { approval_id: 'pay1', decision: 'allow_once', keep: [{ index: 0, qty: 3 }] }]])
})

test('付款卡可改时显示商品选择与数量按钮，不可改或已决定时只读', () => {
  for (const [status, editable, controls] of [['pending', true, true], ['pending', false, false], ['approved', true, false]] as const) {
    const a = { approval_id: 'pay1', kind: 'payment', status, card: { kind: 'payment', ...card, currency: 'CNY', lines_editable: editable, rows: [{ key: 'items', label: '商品', value: '' }, { key: 'amount', label: '金额', value: '¥42.40' }] } } as any
    const html = renderToStaticMarkup(h(CoreCtx.Provider, { value: { info: { state: 'connected' } } as any }, h(ApprovalCard, { a, onDecide: async () => {} })))
    for (const l of lines) assert.ok(html.includes(l.name))
    assert.equal(html.includes('type="checkbox"'), controls)
    assert.equal(html.includes('aria-label="「纸巾」多一件"'), controls)
    assert.match(html, /<strong[^>]*>¥42\.40<\/strong>/)
  }
})

test('改单后合计：三端同一份用例 proto/vectors/pay-edited-total.json（.5 进位、不按行取整）', async () => {
  const { existsSync, readFileSync } = await import('node:fs')
  const rel = 'proto/vectors/pay-edited-total.json' // run_all 从仓库根跑，手动可能在 web/ 下跑
  const file = [rel, '../' + rel].find((f) => existsSync(f))!
  const doc = JSON.parse(readFileSync(file, 'utf8'))
  assert.equal(doc.rule, 'pay-edited-total')
  for (const c of doc.cases) {
    const ls = c.input.lines.map((l: { qty: number; subtotal_minor: number }) => line({ qty: l.qty, subtotal_minor: l.subtotal_minor }))
    const kept = new Map<number, number>(c.input.keep.map((k: { index: number; qty: number }) => [k.index, k.qty]))
    const picks = ls.map((l: PayLine, i: number) => ({ keep: kept.has(i), qty: kept.get(i) ?? l.qty }))
    assert.equal(picksTotal({ lines: ls, amount_minor: null, page_total_minor: c.input.page_total_minor }, picks), c.expect, c.name)
  }
})
