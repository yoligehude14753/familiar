// 干什么：动态卡片字少（用户 11-12）——卡片要点只取正文开头一两句且不超过 60 字、候选编号「引用 [c12] 显示」不上卡、
//         类目从不截成半个词（旧栏目名太长就不上卡，卡上一行放不下的整个藏起来）、按日期分组不再分早报 / 午报 / 晚报；
//         有「给用户看的那层」（结论 + 要点 + 短类目）就只排这层，旧帖照旧兜底。规则与 core/src/pam/feeds/feed.py card_summary 一致（core/tests/test_feed_refresh.py 同样例）。
// 怎么跑（仓库根）：web/test/run_all.sh feedCard
// 需要：web/node_modules；不依赖 React、Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { hasCardLayer, plainText, stripCites, unitSummary, unitTags } from '../src/lib/feedCard'

test('要点去掉 Markdown 记号和候选编号', () => {
  assert.equal(plainText('## 标题\n- **加粗** 和 [链接](https://x.y)\n> 引用 `code`'), '标题 加粗 和 链接 引用 code')
  assert.equal(stripCites('引用 [c12] 显示内存占用为 3.4MB，引用 [c10, c9] 显示为单个二进制'), '内存占用为 3.4MB，为单个二进制')
  assert.equal(stripCites('据【c3】称已发布'), '已发布')
})

test('卡片要点：照 Core 给的 summary 显示（去掉漏写的候选编号），不从正文里算', () => {
  assert.equal(unitSummary({ summary: 'Core 算好的要点' }), 'Core 算好的要点')
  assert.equal(unitSummary({ summary: '引用 [c12] 显示内存占用为 3.4MB。' }), '内存占用为 3.4MB。')
  assert.equal(unitSummary({ summary: '' }), '')
})

test('类目：Core 给的 tags 原样用（可以是空），不再用栏目名兜底', () => {
  assert.deepEqual(unitTags({ tags: ['AI 工具', 'Engineering'] }), ['AI 工具', 'Engineering'])
  assert.deepEqual(unitTags({ tags: [] }), [])
  assert.deepEqual(unitTags({}), [])
})

test('有给用户看的那层才按结论 + 要点排详情，旧帖照旧显示全文', () => {
  assert.equal(hasCardLayer({ layer: 'card' }), true)
  assert.equal(hasCardLayer({ layer: 'body' }), false)
  assert.equal(hasCardLayer({}), false)
})
