// 干什么：技能页「最近变化」（lib/skillChanges，DEC-113）：每种变化的说法、认不出的不显示。
// 怎么跑（仓库根）：web/test/run_all.sh skillChanges
// 需要：web/node_modules；纯函数，不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { changeLabel, changeLine, visibleChanges } from '../src/lib/skillChanges'

test('skillChanges labels and filtering', () => {
  assert.equal(changeLabel('added'), '新学会')
  assert.equal(changeLabel('rewritten'), '改写了做法')
  assert.equal(changeLabel('retired'), '不再用了')
  assert.equal(changeLabel('kept_local'), '自带的升级了，你改过的那份另存着')
  assert.equal(changeLabel('removed'), '新版本不再自带')
  const at = new Date(2026, 10, 10, 3, 12).getTime()
  assert.match(changeLine({ at, kind: 'added', name: 'x', ui_title: '订餐厅' }), /03:12 · 新学会$/)
  assert.equal(changeLine({ at, kind: 'whatever', name: 'x', ui_title: 'x' }), '')
  assert.deepEqual(visibleChanges([{ at, kind: 'added', name: 'a', ui_title: 'a' }, { at, kind: 'zzz', name: 'b', ui_title: 'b' }]).map((c) => c.name), ['a'])
})
