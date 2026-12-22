// 干什么：付款卡跨端契约（MEITUAN-RUN-1824 第 6 条）：同一组 card JSON（proto/fixtures/approval_cards/cards.json），web 渲染出的卡名、顶上提示、逐行（标签 / 值 / 提醒色 / 小字）、
//   逐样商品、批后状态和样例里的 expect 一样；Android 的 PayCardContractTest 断言同一份 expect，所以两端一致。并渲染 ApprovalCard 核对行序、内容与提示。
// 怎么跑：web/node_modules/.bin/rolldown web/test/payCard.test.ts --file /tmp/pam-payCard.test.cjs --platform node --format cjs && node --test /tmp/pam-payCard.test.cjs
// 需要：web/node_modules；不连 Core。从仓库根跑（读 proto/ 下的样例）。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { ApprovalCard } from '../src/components/ApprovalCard'
import { CoreCtx } from '../src/lib/core'
import { payView } from '../src/lib/payCard'
import type { Approval } from '../src/lib/types'

const fixture = JSON.parse(readFileSync(resolve('proto/fixtures/approval_cards/cards.json'), 'utf8')) as {
  cases: { name: string; approval: Approval; expect: { title: string; notice: string; rows: { key: string; label: string; value: string; tone?: string; note?: string }[]; lines: string[]; status: string } }[]
}

assert.ok(fixture.cases.length > 0, '付款卡契约夹具不能为空')

for (const c of fixture.cases) {
  test(`契约：${c.name}`, () => {
    const v = payView(c.approval, 'mili')
    assert.equal(v.title, c.expect.title)
    assert.equal(v.notice, c.expect.notice)
    assert.deepEqual(v.rows.map((r) => ({ key: r.key, label: r.label, value: r.value, ...(r.tone ? { tone: r.tone } : {}), ...(r.note ? { note: r.note } : {}) })), c.expect.rows)
    assert.deepEqual(v.lines, c.expect.lines)
    assert.equal(v.status, c.expect.status)
  })
}

for (const c of fixture.cases) {
  test(`渲染契约：${c.name}`, () => {
    const html = renderToStaticMarkup(h(CoreCtx.Provider, { value: { info: { state: 'connected' }, httpUrl: (p: string) => p } as any },
      h(ApprovalCard, { a: c.approval, onDecide: async () => {} })))
    const escaped = (text: string) => renderToStaticMarkup(h('span', null, text)).slice(6, -7)
    assert.ok(html.includes(escaped(c.expect.title)))
    assert.ok(html.includes(escaped(c.expect.notice)))
    const rows = [...html.matchAll(/<dt>([^<]*)<\/dt><dd>([\s\S]*?)<\/dd>/g)]
    assert.deepEqual(rows.map((m) => m[1]), c.expect.rows.map((r) => escaped(r.label)))
    for (const [i, row] of c.expect.rows.entries()) {
      if (row.key !== 'items' || !c.expect.lines.length) assert.ok(rows[i][2].includes(escaped(row.value)), row.key)
      if (row.note) assert.ok(rows[i][2].includes(escaped(row.note)), row.key)
    }
    for (const name of c.expect.lines) assert.ok(html.includes(escaped(name)), name)
    if (c.expect.status) assert.ok(html.includes(escaped(c.expect.status)))
  })
}
