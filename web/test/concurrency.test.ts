// 干什么：验证来源和模型的并发文案、降档说明、后台和朋友上限的手动与自动模式。
// 怎么跑（web/ 下）：npx rolldown test/concurrency.test.ts --file /tmp/concurrency.test.mjs --platform node && node --test /tmp/concurrency.test.mjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { CONC_TITLE, RESET_AUTO, SOURCE_CAP_TITLE, concDefaultLine, concDownLine, concOptions, derivedOptions, derivedRows, maxInflightOptions, resourceLine, type Conc } from '../src/lib/concurrency'

const base: Conc = { value: null, auto: null, set: 2, now: 2, why: null, min: 1, max: 16 }

test('选项 1–16，设定值比上限还大时也列出来', () => {
  assert.deepEqual(concOptions(base), Array.from({ length: 16 }, (_, i) => i + 1))
  assert.equal(concOptions({ ...base, set: 20 }).at(-1), 20)
})

test('没改过：说现在按的是模型报的还是先按的；改过就不说', () => {
  assert.equal(concDefaultLine(base), '你没改过，现在先按 2 个')
  assert.equal(concDefaultLine({ ...base, auto: 8, set: 4 }), '你没改过，现在按模型那边报的 4 个')
  assert.equal(concDefaultLine({ ...base, value: 6, set: 6 }), null)
})

test('降下来时那一句照原文，回到设定的数就不说', () => {
  assert.equal(concDownLine({ ...base, set: 6, now: 3, why: 'error' }), '刚才模型那边报错了，我先改成同时处理 3 个，10 分钟后再试着加回去。')
  assert.equal(concDownLine({ ...base, set: 6, now: 3, why: 'slow' }), '刚才模型那边变慢了，我先改成同时处理 3 个，10 分钟后再试着加回去。')
  assert.equal(concDownLine({ ...base, set: 6, now: 6, why: null }), null)
})

test('跟着变的两件事；只有 1 个时不分；写死的说明不跟着变', () => {
  const [bg, fr] = derivedRows({ main: 'platform', background: 3, friends: 1 })
  assert.equal(bg.value, '3 件')
  assert.equal(bg.sub, '跟着实际模型容量自动调整，不会超过总容量')
  assert.equal(fr.value, '1 个')
  assert.equal(derivedRows({ main: 'platform', background: 3, friends: 0 })[1].value, '不分')
  assert.equal(derivedRows({ main: 'platform', background: 3, friends: null })[1].value, '不限')
  const fixed = derivedRows({ main: 'platform', background: 4, friends: 1, fixed: { background: true } })
  assert.equal(fixed[0].value, '4 件')
  assert.equal(fixed[0].sub, '已单独设置，不随模型并发数变化')
  assert.equal(fixed[1].sub, '按分享模型并发数的一半自动分配，只有 1 个时不分')
})

test('模型并发为 2 时仍显示独立的 4 件后台任务和 3 个朋友请求上限，允许分别恢复自动计算', () => {
  assert.equal(CONC_TITLE, '当前模型并发数')
  assert.equal(SOURCE_CAP_TITLE, '该来源并发上限')
  assert.equal(RESET_AUTO, '恢复自动计算')
  const v = { main: 'platform', total: 2, background: 4, friends: 3, fixed: { background: true, friends: true }, editable: { background: true, friends: true }, min: 1, max: 16 }
  const [bg, fr] = derivedRows(v)
  assert.deepEqual([bg.label, fr.label], ['后台任务上限（件）', '朋友共享请求上限（个）'])
  assert.deepEqual([bg.value, fr.value], ['4 件', '3 个'])
  assert.equal(fr.sub, '已单独设置，不随模型并发数变化')
  assert.deepEqual([bg.key, bg.n, bg.fixed, bg.editable], ['background', 4, true, true])
  assert.deepEqual([fr.key, fr.n, fr.fixed, fr.editable], ['friends', 3, true, true])
  assert.deepEqual(derivedOptions(v, 4), Array.from({ length: 16 }, (_, i) => i + 1))
  assert.equal(derivedOptions(v, 20).at(-1), 20)
  const free = derivedRows({ ...v, friends: 0, fixed: {} })[1]
  assert.deepEqual([free.n, free.value, free.fixed], [null, '不分', false])
  assert.equal(derivedRows({ ...v, editable: { background: true, friends: false } })[1].editable, false)
  assert.equal(derivedRows({ main: 'platform', background: 3, friends: 1 })[0].editable, false)  // 旧 Core 不带 editable：只显示
})

test('动态后台并发按总容量收敛：没单独定过不显示比总容量还多；单独定过的保留用户值', () => {
  const [clamped] = derivedRows({ main: 'platform', background: 3, friends: 1, total: 1 })
  assert.equal(clamped.value, '1 件')
  assert.equal(clamped.n, 1)
  const [normal] = derivedRows({ main: 'platform', background: 4, friends: 2, total: 4 })
  assert.equal(normal.value, '4 件')
  const [fixed] = derivedRows({ main: 'platform', background: 6, friends: 2, total: 4, fixed: { background: true } })
  assert.equal(fixed.value, '6 件')
  assert.equal(fixed.sub, '已单独设置，不随模型并发数变化')
})

test('并发上限行：不暴露内部 resource_id，只说明上限 / 自动上限；没有资源不显示', () => {
  assert.equal(resourceLine({ resource: { resource_id: 'engine:local', max_inflight: 4 } }), '共用该来源的模型合计最多同时处理 4 个请求')
  assert.equal(resourceLine({ resource: { resource_id: 'engine:local', max_inflight: 2, auto: true } }), '自动（当前 2 个）')
  assert.doesNotMatch(resourceLine({ resource: { resource_id: 'engine:local', max_inflight: 4 } }), /engine:local|物理资源/)
  assert.equal(resourceLine({ resource: null }), '')
  assert.equal(resourceLine(null), '')
  assert.equal(maxInflightOptions(4).length, 4096)
  assert.equal(maxInflightOptions(4)[0], 1)
  assert.equal(maxInflightOptions(4).at(-1), 4096)
  assert.equal(maxInflightOptions(5000).at(-1), 5000)
})
