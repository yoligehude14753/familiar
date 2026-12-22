// 干什么：选项卡的自由输入形态（Core 的 data.free_input）web 真渲染测试——有兜底按钮时按钮照画、下面补一行输入框；
//         没有可点选项也留卡（不再整张消失）；手机任务卡（data.phone 是对象）不画输入框；optionFreeInput() 真值表。
// 怎么跑（web/ 下）：bash test/run_all.sh optionFreeInput
// 需要：web/node_modules（npm ci，或软链到别的 worktree 的）；不连 Core。
import './focus-stub'
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { CoreCtx } from '../src/lib/core'
import { PresentationCard } from '../src/components/Cards'
import { optionFreeInput } from '../src/lib/widgetCards'
import type { Presentation } from '../src/lib/types'
import fixture from '../../proto/fixtures/option_cards/cards.json'

const core = { request: async () => ({}), on: () => () => {}, info: { state: 'connected' } } as any
const render = (p: Presentation, busy = false) => renderToStaticMarkup(h(CoreCtx.Provider, { value: core },
  h(PresentationCard, { p, busy, onOption: async () => {}, onOptionText: async () => {}, onList: async () => {} })))
/** 可点选项的行数（className 是 `opt sq …`） */
const btns = (html: string) => (html.match(/class="opt sq/g) ?? []).length
/** 自由输入框的行数 */
const inputs = (html: string) => (html.match(/class="opt-free-in"/g) ?? []).length

const card = (id: string, data: unknown, state: unknown = {}): Presentation => ({ presentation_id: id, kind: 'option', data, state } as Presentation)

test('free_input 卡：兜底按钮照画，下面多一行输入框', () => {
  const html = render(card('p_free', { prompt: '去哪儿吃', free_input: true, options: [{ text: '继续' }, { text: '取消' }] }))
  assert.equal(btns(html), 2, '两个兜底按钮都画出来')
  assert.equal(inputs(html), 1, '补一个自由输入框')
  assert.ok(html.includes('继续') && html.includes('取消'), '按钮文字是 Core 给的')
  assert.ok(html.includes('在这儿回一句…'), '输入框有提示语')
  assert.ok(html.includes('发送'), '有发送按钮')
  assert.ok(html.includes('role="group"') && html.includes('aria-label="去哪儿吃"'), '还是同一个可点组')
})

test('普通选项卡（没有 free_input）：有按钮、没有输入框', () => {
  const html = render(card('p_plain', { prompt: '要哪种？', options: [{ text: '甲' }, { text: '乙' }] }))
  assert.equal(btns(html), 2)
  assert.equal(inputs(html), 0, '老 Core 没这个字段就不画输入框')
  assert.ok(!html.includes('在这儿回一句…'))
})

test('free_input 卡没有可点选项：卡还在，只有一个输入框（不再整张消失）', () => {
  const html = render(card('p_empty', { prompt: '想说什么都行', free_input: true, options: [] }))
  assert.equal(btns(html), 0, '没有按钮')
  assert.equal(inputs(html), 1, '卡没消失，输入框在')
  assert.ok(html.includes('role="group"'), '卡片本体还在')
})

test('手机任务卡（data.phone 是对象）：不出输入框，按钮照常', () => {
  const html = render(card('p_phone', { phone: { run_id: 'prun_1' }, free_input: true, options: [{ text: '继续' }] }))
  assert.equal(btns(html), 1)
  assert.equal(inputs(html), 0, '手机任务卡的自由回答照常走聊天输入框')
})

test('optionFreeInput 真值表', () => {
  assert.equal(optionFreeInput({ free_input: true }), true)
  assert.equal(optionFreeInput({ free_input: true, options: [{ text: '继续' }] }), true)
  assert.equal(optionFreeInput({ options: [{ text: '甲' }] }), false, '缺字段 = 老 Core，不画')
  assert.equal(optionFreeInput({ free_input: false }), false)
  assert.equal(optionFreeInput({ free_input: 'true' }), false, '只认布尔 true，字符串不算')
  assert.equal(optionFreeInput(undefined), false)
  assert.equal(optionFreeInput(null), false)
  assert.equal(optionFreeInput({ free_input: true, phone: { run_id: 'prun_1' } }), false, '手机任务卡不参与')
  assert.equal(optionFreeInput({ free_input: true, phone: 'prun_1' }), true, 'phone 不是对象就不算手机任务卡')
})

// 三端共读的契约样例（proto/fixtures/option_cards/cards.json）：端上画出来的按钮数、有没有输入框、整张卡画不画，
// 必须和 Core / Android 读同一份文件得出的结论一致（Core 侧见 core/tests/test_option_card_contract.py）。
test('fixture 里每个 case 都按 expect 画', () => {
  for (const c of (fixture as any).cases) {
    const html = render(card('p_fx', c.data))
    const b = btns(html)
    // 按钮：手机卡的 option 带 action，端上照样是 `opt sq`；这里按文字顺序核，避免依赖结构
    assert.equal(b, c.expect.buttons.length, `${c.name}: 按钮数`)
    for (const t of c.expect.buttons) assert.ok(html.includes(t), `${c.name}: 按钮「${t}」`)
    assert.equal(inputs(html), c.expect.free_input_box ? 1 : 0, `${c.name}: 输入框`)
    assert.equal(html.length > 0, c.expect.card, `${c.name}: 整张卡画不画`)
  }
})
