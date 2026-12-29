// 干什么：任务理解条的改动计算（只带改过的字段）（docs/design/intent.md）。
// 怎么跑（仓库根）：web/test/run_all.sh brief
// 需要：web/node_modules；不依赖 React、Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { briefsOf, editOf, revisePatch, type Brief } from '../src/lib/brief'

const B: Brief = {
  input_message_id: 'msg_feed',
  kind: 'dev', goal: '给博客加 RSS', deliverables: ['/rss.xml'], acceptance: ['能被阅读器订阅'], constraints: [],
  assumptions: [{ item: '条目数', default: '最近 20 篇' }, { item: '格式', default: 'RSS 2.0' }], question: null, revision: 1, updated_at: 1, by: 'familiar',
}

test('查询和推送的旧版单条理解或非数组都不显示，新快照保留全部回合', () => {
  const legacyEvent = { session_id: 'main', brief: B }
  for (const r of [undefined, null, { brief: null }, legacyEvent, { briefs: null }, { briefs: B }]) {
    assert.deepEqual(briefsOf(r), [])
  }
  const briefs = [B, { ...B, input_message_id: 'msg_other' }]
  assert.deepEqual(briefsOf({ briefs }), briefs)
})

test('什么都没改：不发 revise', () => {
  assert.equal(revisePatch(B, editOf(B)), null)
  assert.equal(revisePatch(B, { ...editOf(B), goal: '  给博客加 RSS ', note: '   ' }), null)
})

test('只带改过的字段；默认值整份带上，空的回落原值', () => {
  assert.deepEqual(revisePatch(B, { goal: '给博客加 Atom', defaults: ['最近 20 篇', 'RSS 2.0'], note: '' }), { input_message_id: 'msg_feed', goal: '给博客加 Atom' })
  assert.deepEqual(revisePatch(B, { goal: B.goal, defaults: ['全部文章', ' '], note: '标题用中文' }), {
    input_message_id: 'msg_feed', assumptions: [{ item: '条目数', default: '全部文章' }, { item: '格式', default: 'RSS 2.0' }], note: '标题用中文',
  })
  assert.deepEqual(revisePatch(B, { goal: '', defaults: [], note: '' }), null)
})
