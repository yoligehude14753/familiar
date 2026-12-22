// 干什么：设置 › 管理 › 功能详情页的数据（lib/featureDetail.ts）：哪些功能能放主栏、每个功能的设置去处都是存在的设置子页。
// 怎么跑（web/ 下）：bash test/run_all.sh featureDetail
// 需要：web/node_modules；不依赖 React、Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { featureLinks, navPageOf } from '../src/lib/featureDetail'
import { CHILD_OF, PLAIN_CHILD, childrenOf } from '../src/lib/moduleGroups'
import { coreRows } from './rowsFixture'

test('有页面的功能对应主栏页，没页面的为空', () => {
  assert.equal(navPageOf('feed'), 'feed')
  assert.equal(navPageOf('workflows'), 'workflows')
  assert.equal(navPageOf('memory'), 'memory')
  // 产物不是主栏功能：tabOrder 的 DROPPED_NAV 会把 artifacts 从主栏丢掉，也画不出入口；登记成主栏页 =
  // 详情页多一个永远拨不动的「在主栏显示」假开关（旧断言 assert 成 'artifacts' 就是把这条缺陷写成了期望）
  assert.equal(navPageOf('artifacts'), null)
  assert.equal(navPageOf('proactive'), null)
  assert.equal(navPageOf('connectors'), null)
})

test('设置去处都指向设置根页里有的行或已知子页', () => {
  const rows = new Set(coreRows.sections.flatMap((s) => s.rows.map((r) => r.key)))
  const extra = new Set(['share', 'naming'])
  for (const id of ['feed', 'skills', 'proactive', 'ingest', 'model_sources', 'compute_share', 'connectors', 'permissions', 'data_controls', 'bots', 'app_lock', 'soul']) {
    const links = featureLinks(id)
    assert.ok(links.length > 0, id)
    for (const l of links) if (l.page === 'settings') assert.ok(rows.has(l.q!.p) || extra.has(l.q!.p), `${id} -> ${l.q!.p}`)
  }
  assert.deepEqual(featureLinks('inspiration')[0].q, { p: 'visibility' })
})

test('灵感库详情里有「运行演示」一行：挂在灵感库下，只有行名，打开不弹实验确认', () => {
  assert.deepEqual(childrenOf('inspiration'), ['inspiration_demo_run'])
  assert.ok(PLAIN_CHILD.has('inspiration_demo_run'))
  assert.equal(featureLinks('inspiration').length, 1) // 「灵感库显示哪些」仍在，开关行排在它下面
})

test('子功能自己没有设置去处（都在所属功能的详情页里开关）', () => {
  for (const c of Object.keys(CHILD_OF)) assert.deepEqual(featureLinks(c), [], c)
})
