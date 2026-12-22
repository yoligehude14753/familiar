// 干什么：0.3.8 B1 回归——动态卡提醒框（verify_hint）只是「无 / 没有 / 暂无 / N/A / none / -」这类占位词时不显示，真提醒原样保留。
// 怎么跑（仓库根）：web/test/run_all.sh feedHint
// 需要：web/node_modules；不依赖 React、Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { feedHint } from '../src/lib/feedHint'

test('占位词和空值都当成没有提醒', () => {
  for (const v of [undefined, null, '', '  ', '无', '无。', '（无）', '「无」', '没有', '暂无', '暂无。', '并无', '无需核验', 'N/A', 'n/a', 'NA', 'none', 'None.', '(none)',
    'null', 'Nothing', '-', '—', '--', '/', ' 无 \n']) assert.equal(feedHint(v), '', JSON.stringify(v))
})

test('真正的提醒原样保留（只去两端空白）', () => {
  for (const v of ['需核实 MFlow 的具体技术细节与论文出处', '无法确认发布日期', '没有官方公告，价格待核实', 'None of the benchmarks were reproduced', '- 数字来自二手转述'])
    assert.equal(feedHint(`  ${v} `), v)
})
