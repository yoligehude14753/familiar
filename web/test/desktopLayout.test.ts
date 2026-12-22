// 干什么：桌面版式层（Mac 第四轮 MC3 / MC6 / MC7）：路由归到哪种版式、哪些页挂带形象的工具栏；⌘K 结果摘要里的 HTML 源码转成纯文字、普通文字不动。
// 怎么跑（web/ 下）：npx rolldown test/desktopLayout.test.ts --file /tmp/desktopLayout.test.mjs --platform node && node --test /tmp/desktopLayout.test.mjs
// 需要：web/node_modules；不连 Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { chromeOf, layoutOf } from '../src/lib/layout'
import { plainText } from '../src/lib/plainText'

const q = (s = '') => new URLSearchParams(s)

test('一级列表页都是宽列，推进去的详情是阅读列', () => {
  for (const p of ['feed', 'inspiration', 'goals', 'artifacts', 'ideas', 'trash', 'archived', 'workflows']) assert.equal(layoutOf(p, q()), 'list', p)
  assert.equal(layoutOf('goals', q('g=g1')), 'detail')
  assert.equal(layoutOf('ideas', q('i=i1')), 'detail')
  assert.equal(layoutOf('inspiration', q('i=x')), 'detail')
  assert.equal(layoutOf('artifacts', q('a=art')), 'detail')
  assert.equal(layoutOf('artifacts', q('f=up')), 'detail')
  assert.equal(layoutOf('workflow_run', q()), 'detail')
  assert.equal(layoutOf('search', q('q=x')), 'detail')
  assert.equal(layoutOf('goals', q('job=j1')), 'list') // 追踪任务只是在列表里高亮，不是二级页
})

test('聊天、设置、铺满页各自一种版式', () => {
  assert.equal(layoutOf('chat', q()), 'chat')
  assert.equal(layoutOf('chat', q('s=ses_1')), 'chat')
  assert.equal(layoutOf('newgroup', q()), 'chat')
  for (const p of ['settings', 'admin', 'memory']) assert.equal(layoutOf(p, q('p=about')), 'settings', p)
  assert.equal(layoutOf('browser', q()), 'full')
  assert.equal(layoutOf('diaries', q()), 'full')
})

test('只有聊天挂带形象的工具栏；其他一级页只有页面标题；二级页不挂', () => {
  assert.equal(chromeOf('chat', q()), 'chat')
  for (const p of ['feed', 'ideas', 'goals', 'artifacts', 'diaries']) assert.equal(chromeOf(p, q()), 'page', p)
  assert.equal(chromeOf('inspiration', q()), 'none') // 11-12：灵感列表也是带返回键的二级页，窄屏没有汉堡
  assert.equal(layoutOf('inspiration', q()), 'list')
  assert.equal(chromeOf('goals', q('g=g1')), 'none')
  assert.equal(chromeOf('artifacts', q('a=x')), 'none')
  assert.equal(chromeOf('diaries', q('d=2026-11-10')), 'none')
  for (const p of ['settings', 'search', 'trash', 'archived', 'memory', 'browser']) assert.equal(chromeOf(p, q()), 'none', p)
})

test('HTML 摘要转成文字：标签、样式、脚本、注释去掉，实体解开', () => {
  assert.equal(plainText('<!doctype html><html><body style="padding:24px"><h1>12 周跑步计划</h1><p>每周 3 次，周六长距离。</p></body></html>'), '12 周跑步计划 每周 3 次，周六长距离。')
  assert.equal(plainText('<html><head><style>body{color:red}</style><title>标题</title></head><body><script>alert(1)</script>正文 &amp; 附录&nbsp;A &#x4e00;</body>'), '正文 & 附录 A 一')
  assert.equal(plainText('<div class="card"><!-- 注释 --><span>一</span><br/>二</div>'), '一 二')
  assert.equal(plainText('<section><p>截在半个标签上 <a href="https://exa'), '截在半个标签上')
})

test('普通文字原样：小于号、尖括号、没成对的标签都不动', () => {
  for (const s of ['a < b 且 c > d', 'x<y', '用 <名字> 代替', '1 &lt; 2 只是写法', 'Vec<T> 是泛型', '']) assert.equal(plainText(s), s)
})
