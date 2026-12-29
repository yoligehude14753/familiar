// 干什么：目标页按项目分组的纯逻辑（lib/goalGroups）：归得出的按整条链分段、同一件大事下面的挨着、归不出的原样留着；「放到哪个项目」的请求参数。
// 怎么跑（web/ 下）：npx rolldown test/goalGroups.test.ts --file /tmp/goalGroups.test.mjs --platform node && node --test /tmp/goalGroups.test.mjs
// 需要：web/node_modules；纯函数，不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { NEW_GROUP, chainText, groupKey, moveParams, sectionFor, splitByProject } from '../src/lib/goalGroups'
import { projectCount } from '../src/lib/goalLoop'

const A = { node_id: 'a', name: '记账应用' }, B = { node_id: 'b', name: '导出功能' }, C = { node_id: 'c', name: '搬家' }
const g = (id: string, under?: { node_id: string; name: string }[] | null) => ({ goal_id: id, under })

test('项目目录不报分页中的临时数字，取齐后只数可见的项目组', () => {
  const rows = [5, 1, 2, 14, 7, 2, 4, 5, 1, 35, 18].flatMap((n, i) =>
    Array.from({ length: n }, (_, j) => g(`${i}-${j}`, [{ node_id: String(i), name: `项目${i}` }])))
  const rest = Array.from({ length: 396 }, (_, i) => g(`other-${i}`))
  const all = [...rest, ...rows]
  const first = all.slice(0, 400)
  const page = { goals: first, total: all.length, next_cursor: '50' }
  assert.equal(projectCount(page, splitByProject(first).sections), null)
  assert.equal(rows.length, 94)
  assert.equal(projectCount({ ...page, goals: all }, splitByProject(all).sections), 11)
  assert.equal(projectCount({ goals: rest, total: rest.length }, splitByProject(rest).sections), 0)
})

test('归得出的按整条链分段，归不出的原样留着', () => {
  const { sections, rest } = splitByProject([g('1', [A, B]), g('2'), g('3', [C]), g('4', [A]), g('5', [A, B]), g('6', null), g('7', [])])
  assert.deepEqual(rest.map((x) => x.goal_id), ['2', '6', '7'])
  assert.deepEqual(Object.fromEntries(sections.map((s) => [chainText(s.chain), s.goals.map((x) => x.goal_id)])),
    { '搬家': ['3'], '记账应用': ['4'], '记账应用 › 导出功能': ['1', '5'] })
  const tops = sections.map((s) => s.chain[0].name)
  assert.equal(tops.indexOf('记账应用') + 1, tops.lastIndexOf('记账应用')) // 同一件大事下面的两段挨着
})

test('没有任何目标归到项目下面：不出分组', () => {
  const { sections, rest } = splitByProject([g('1'), g('2')])
  assert.equal(sections.length, 0)
  assert.deepEqual(rest.map((x) => x.goal_id), ['1', '2'])
})

test('同名的两个项目是两段', () => {
  const { sections } = splitByProject([g('1', [{ node_id: 'x', name: '同名' }]), g('2', [{ node_id: 'y', name: '同名' }])])
  assert.deepEqual(sections.map((s) => s.key), ['x', 'y'])
})

test('放到哪个项目：现有的 / 新起一个 / 不放进任何项目', () => {
  assert.deepEqual(moveParams('g1', 'a', ''), { goal_id: 'g1', node_id: 'a' })
  assert.deepEqual(moveParams('g1', NEW_GROUP, '  装修 '), { goal_id: 'g1', name: '装修' })
  assert.equal(moveParams('g1', NEW_GROUP, '   '), null)
  assert.deepEqual(moveParams('g1', '', '没用上'), { goal_id: 'g1' })
})

test('聊天里标签链上点一层：去目标页那一组，这一层自己没挂目标就去它下面的第一组', () => {
  const chain = [A, B, { goal_id: 'g9', name: '挂着任务的目标' }]
  assert.deepEqual([groupKey(chain, 0), groupKey(chain, 1), groupKey(chain, 2)], ['a', 'a/b', 'a/b'])
  const { sections } = splitByProject([g('1', [A, B]), g('3', [C])])
  assert.equal(sectionFor(sections, 'a/b')?.key, 'a/b')
  assert.equal(sectionFor(sections, 'a')?.key, 'a/b') // 「记账应用」自己下面没有目标：落到它下面的那一组
  assert.equal(sectionFor(sections, 'x'), undefined)
  assert.equal(sectionFor(sections, null), undefined)
  assert.equal(sectionFor(splitByProject([g('1', [{ node_id: 'ab', name: '别的' }])]).sections, 'a'), undefined) // 只认整段 id，不认前几个字
})
