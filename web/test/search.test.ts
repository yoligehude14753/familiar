// 干什么：验证搜索摘录在窄屏两行截断前把命中词移到前面，并保持 Unicode/NFKC 下标安全。
// 怎么跑（web/ 下）：bash test/run_all.sh search
// 需要：web/node_modules；不连 Core。
import './focus-stub'
import './env-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { focusSearchSnippet, Highlight, SEARCH_MATCH_BEFORE } from '../src/pages/Search'

test('长摘录把命中词放进窄屏前两行', () => {
  const out = focusSearchSnippet('前文'.repeat(80) + '匹配关键词' + '后文'.repeat(80), ['匹配关键词'])
  assert.ok(out.startsWith('…'))
  assert.ok(out.indexOf('匹配关键词') <= SEARCH_MATCH_BEFORE + 1, out)
  assert.ok(out.endsWith('后文'.repeat(80)))
})

test('优先最早命中，已经靠前的摘录不改写', () => {
  assert.equal(focusSearchSnippet('咖啡店今天开门', ['咖啡']), '咖啡店今天开门')
  const out = focusSearchSnippet('无关'.repeat(40) + '第一命中' + '无关'.repeat(40) + '第二命中', ['第二命中', '第一命中'])
  assert.ok(out.indexOf('第一命中') <= SEARCH_MATCH_BEFORE + 1, out)
})

test('NFKC 等长和扩展文字都能聚焦', () => {
  const fullWidth = focusSearchSnippet('前文'.repeat(40) + 'Ｃａｆｅ 拿铁', ['cafe'])
  assert.ok(fullWidth.includes('Ｃａｆｅ'))
  assert.ok(fullWidth.indexOf('ＣＡＦＥ') < 0)
  assert.ok(fullWidth.indexOf('Ｃａｆｅ') <= SEARCH_MATCH_BEFORE + 1, fullWidth)

  const ligature = focusSearchSnippet('前文'.repeat(40) + 'oﬃce', ['office'])
  assert.ok(ligature.startsWith('…'))
  assert.ok(ligature.indexOf('oﬃce') <= SEARCH_MATCH_BEFORE + 1, ligature)
  assert.match(renderToStaticMarkup(h(Highlight, { text: ligature, terms: ['office'] })), /<mark>oﬃce<\/mark>/)

  const expandedLower = focusSearchSnippet('İ'.repeat(30) + 'MATCH keyword tail', ['keyword'])
  assert.ok(expandedLower.indexOf('keyword') <= SEARCH_MATCH_BEFORE + 1, expandedLower)
  assert.match(renderToStaticMarkup(h(Highlight, { text: expandedLower, terms: ['keyword'] })), /<mark>keyword<\/mark>/)

  const decomposed = focusSearchSnippet('前文'.repeat(40) + 'e\u0301clair', ['éclair'])
  assert.ok(decomposed.indexOf('e\u0301clair') <= SEARCH_MATCH_BEFORE + 1, decomposed)
  assert.match(renderToStaticMarkup(h(Highlight, { text: decomposed, terms: ['éclair'] })), /<mark>éclair<\/mark>/)
})

test('聚焦起点不切断 emoji 代理项', () => {
  const out = focusSearchSnippet('🙂'.repeat(20) + '匹配词' + '后文', ['匹配词'])
  assert.doesNotMatch(out, /�/)
  assert.ok(out.includes('匹配词'))
})
