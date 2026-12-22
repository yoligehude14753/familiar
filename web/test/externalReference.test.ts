// 验证消息引用的拆分与默认折叠，旧消息保持原文。
// 怎么跑：web/test/run_all.sh externalReference（须先有 web/node_modules）。
// 依赖：已安装的 React / React DOM 和测试构建器。
import './focus-stub'
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { renderToStaticMarkup } from 'react-dom/server'
import { createElement } from 'react'
import { splitExternal, UserText } from '../src/components/ChatMedia'

const quote = '<<<外部内容 id="abcd">>>\n来源：主动卡\n周日下午三点\n<<<外部内容结束 id="abcd">>>'

test('只移除完整引用前的两个分隔换行，保留正文内的空行、缩进和末尾换行', () => {
  const body = '生成我的年度总结\n\n  保留缩进和末尾换行\n'
  assert.deepEqual(splitExternal(body + '\n\n' + quote), [
    { text: body }, { label: '来源：主动卡', text: '周日下午三点' },
  ])
  assert.equal(splitExternal('好\n' + quote)[0].text, '好\n')
})

test('主动卡来源紧接正文且默认折叠，展开可读完整来源和原文链接', () => {
  const url = 'https://example.com/' + 'x'.repeat(80)
  const card = quote.replace('来源：主动卡', '来源：主动卡上要办的事').replace('周日下午三点', `周日下午三点\n${url}`)
  const html = renderToStaticMarkup(createElement(UserText, { text: '生成我的年度总结\n\n' + card }))
  assert.match(html, /生成我的年度总结<\/div><details[^>]*><summary><svg/)
  assert.match(html, /<span class="reference-short">来源<\/span>/)
  assert.match(html, /<span class="reference-label">来源：主动卡上要办的事<\/span>/)
  assert.doesNotMatch(html, /<details[^>]*\bopen(?:=|\s|>)/)
  assert.match(html, /周日下午三点/)
  assert.ok(html.includes(`>${url}</a>`))
  assert.doesNotMatch(html, /id=&quot;abcd/)
})

test('旧消息和不匹配的标记原样显示，多段引用各自折叠', () => {
  assert.deepEqual(splitExternal('原来的字'), [{ text: '原来的字' }])
  const broken = '原来的字\n\n' + quote.replace('结束 id="abcd"', '结束 id="other"')
  assert.deepEqual(splitExternal(broken), [{ text: broken }])
  const english = quote.replace('来源：主动卡', 'Source: Card')
  assert.deepEqual(splitExternal(quote + '\n' + english), [
    { label: '来源：主动卡', text: '周日下午三点' }, { label: 'Source: Card', text: '周日下午三点' },
  ])
})
