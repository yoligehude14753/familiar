// 干什么：「主动消息」设置页 T-205 的纯逻辑（lib/proactiveText）——从哪些地方主动的六个来源（iPhone 不显示「别人发来的消息」）、
// 「你说过不要的事」每行的灰字（这一类 / 只这一件 · 哪天说的 · 到哪天 + 他的原话）、撤回后的提示。
// 怎么跑（web/ 下）：bash test/run_all.sh proactiveDont
// 需要：web/node_modules；不连 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { dontMeta, sourceLabel, visibleSources, withdrawnToast, type DontRow, type SourceRow } from '../src/lib/proactiveText'
import { nextProactiveExpiry, visibleDont } from '../src/pages/ProactiveSettings'

const NOW = new Date(2026, 10, 12, 10).getTime()
const day = (m: number, d: number) => new Date(2026, m - 1, d, 9).getTime()
const all: SourceRow[] = (['message', 'order', 'file', 'photo', 'calendar', 'outside'] as const).map((key) => ({ key, enabled: true }))

test('六个来源的名字和顺序', () => {
  assert.deepEqual(visibleSources(all, false).map((r) => sourceLabel(r.key)), ['别人发来的消息', '订单', '新文件', '相册', '日程', '外部信息'])
})

test('iPhone 上不显示「别人发来的消息」；不认识的键和旧 Core 没有字段都不显示', () => {
  assert.deepEqual(visibleSources(all, true).map((r) => r.key), ['order', 'file', 'photo', 'calendar', 'outside'])
  assert.deepEqual(visibleSources([...all, { key: 'weather' as any, enabled: true }], false).length, 6)
  assert.deepEqual(visibleSources(undefined, false), [])
})

test('按类的一行：这一类 · 哪天说的，不到期就不写到哪天；原话带引号', () => {
  const r: DontRow = { id: 'a', what: '快递催单', scope: 'kind', said: '快递的事别管了', type: 'said', at: day(11, 2), until: null }
  assert.deepEqual(dontMeta(r, NOW), ['这一类 · 11月2日', '「快递的事别管了」'])
})

test('只这一件 / 👎：写到哪天；👎 写成「点了 👎」；没原话第二行空', () => {
  const one: DontRow = { id: 'b', what: '周末菜单', scope: 'one', said: '这个不用', type: 'declined', at: day(11, 8), until: day(12, 8) }
  assert.deepEqual(dontMeta(one, NOW), ['只这一件 · 11月8日 · 到 12月8日', '「这个不用」'])
  const thumbs: DontRow = { id: 'c', what: '订单和快递', scope: 'kind', said: '👎', type: 'thumbs', at: day(11, 10), until: day(11, 24) }
  assert.deepEqual(dontMeta(thumbs, NOW), ['这一类 · 11月10日 · 到 11月24日', '点了 👎'])
  assert.equal(dontMeta({ ...one, said: '' }, NOW)[1], '')
})

test('不是今年说的带年份', () => {
  const r: DontRow = { id: 'd', what: '旧事', scope: 'kind', said: '', type: 'never', at: new Date(2025, 11, 30).getTime(), until: null }
  assert.equal(dontMeta(r, NOW)[0], '这一类 · 2025年12月30日')
})

test('撤回后的提示写明以后可以再提', () => {
  assert.equal(withdrawnToast({ id: 'a', what: '快递催单', scope: 'kind', said: '', type: 'said', at: null, until: null }), '已撤回「快递催单」，以后可以再提这类事。')
})

test('页面不显示已到期的不要事项，未到期和永久项照常显示', () => {
  const row = (id: string, until: number | null): DontRow => ({ id, what: id, scope: 'kind', said: '', type: 'thumbs', at: null, until })
  assert.deepEqual(visibleDont([row('zero', 0), row('expired', NOW - 1), row('boundary', NOW), row('future', NOW + 1), row('forever', null)], NOW).map((r) => r.id), ['future', 'forever'])
  assert.equal(nextProactiveExpiry({ snooze_until: new Date(NOW + 500).toISOString(), dont: [row('sooner', NOW + 200), row('past', NOW - 1)] }, NOW), NOW + 200)
  assert.equal(nextProactiveExpiry({ snooze_until: new Date(NOW + 500).toISOString(), dont: [] }, NOW), NOW + 500)
  assert.equal(nextProactiveExpiry({ snooze_until: '', dont: [row('past', NOW)] }, NOW), null)
})
