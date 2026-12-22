// 干什么：Core headline 优先于渠道标题，且不重复显示服务行。
// 怎么跑：web/test/run_all.sh approvalHeadline
// 需要：web/node_modules；服务端渲染，不连 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { ApprovalCard, titleOf } from '../src/components/ApprovalCard'
import { CoreCtx } from '../src/lib/core'
import type { ApprovalCardData } from '../src/lib/types'

const card: ApprovalCardData = { kind: 'send', channel: 'connector', recipient: 'Familiar', headline: '明天早上提醒我', category: '定时提醒' }

test('titleOf 优先使用 Core 的 headline 和类别，缺类别时回退服务操作', () => {
  assert.deepEqual(titleOf(card, '助手'), ['定时提醒', card.headline])
  assert.deepEqual(titleOf({ ...card, category: undefined }, '助手'), ['服务操作', card.headline])
  assert.notEqual(titleOf({ ...card, headline: undefined }, '助手')[1], card.headline)
})

test('有 headline 的卡不重复列服务行，普通服务卡仍有服务行', () => {
  const render = (c: ApprovalCardData) => renderToStaticMarkup(h(CoreCtx.Provider, { value: { info: { state: 'connected' } } as any },
    h(ApprovalCard, { a: { approval_id: 'a1', kind: 'send', status: 'pending', card: c } as any, onDecide: async () => {} })))
  const html = render(card)
  assert.ok(html.includes(card.headline!))
  assert.doesNotMatch(html, /<dt>服务<\/dt>/)
  assert.match(render({ ...card, headline: undefined }), /<dt>服务<\/dt><dd>Familiar<\/dd>/)
})
