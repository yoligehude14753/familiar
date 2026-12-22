// 干什么：技能页的行（lib/skills，DEC-112）：四种来源分组、mili 装的 / 已下架 / 灵感库关着的小标。
// 怎么跑（仓库根）：web/test/run_all.sh skills
// 需要：web/node_modules；纯函数，不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { groupLabel, skillGroup, skillMarks, type Skill } from '../src/lib/skills'

test('skills grouping and marks', () => {
  const s = (o: Partial<Skill> = {}): Skill => ({ name: 'x', ui_title: 'X', ui_summary: '', learned: false, builtin: false, amends: null, status: 'active', ...o })

  assert.equal(skillGroup(s({ builtin: true })), 'builtin')
  assert.equal(skillGroup(s({ learned: true })), 'learned')
  assert.equal(skillGroup(s()), 'yours')
  assert.equal(skillGroup(s({ source: 'inspiration' })), 'inspiration')
  assert.equal(groupLabel('inspiration'), '从灵感库添加的')
  assert.deepEqual(skillMarks(s({ source: 'inspiration', added_by: 'agent', delisted: true })), ['mili 装的', '已下架'])
  assert.deepEqual(skillMarks(s({ source: 'inspiration', added_by: 'user', module_off: true })), ['灵感库关着'])
  assert.deepEqual(skillMarks(s({ added_by: 'agent' })), [])
})
