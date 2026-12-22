// 干什么：记忆页条目的纯逻辑（lib/memoryPage，docs/design/portrait.md §D.2、§D.4）——推断旁的「几份材料」、来自截图 / 照片的出处和哪些原图还点得开、
//         「最近的变化」一行的两层文案（那句话；八种动作 + 原因）、「我了解的你」怎么分成卡片。
// 怎么跑：web/test/run_all.sh memoryPage
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { changeRow, evidenceLabel, imageOrigin, joinSentences, portraitCards, sectionPreview, sectionRows } from '../src/lib/memoryPage'

const day = (ms: number) => `D${ms}`

test('几份材料：1 份写「只在一个地方看到过」，多份写「在好几个地方看到过」（不写份数）；字段不存在或不是正数不写', () => {
  assert.equal(evidenceLabel(1), '只在一个地方看到过')
  assert.equal(evidenceLabel(3), '在好几个地方看到过')
  assert.equal(evidenceLabel(12), '在好几个地方看到过')
  for (const v of [undefined, null, 0, -1, NaN, '3', {}]) assert.equal(evidenceLabel(v), '', String(v))
})

test('图片出处：一张写截图 / 照片 + 那张图的日期，available 的能点开', () => {
  assert.deepEqual(imageOrigin([{ id: 'o1', at: 5, type: 'chat', shot: true, available: true }], day), { label: '来自截图 · D5', open: ['o1'] })
  assert.deepEqual(imageOrigin([{ id: 'o2', at: 7, type: 'photo', shot: false, available: true }], day), { label: '来自照片 · D7', open: ['o2'] })
  assert.deepEqual(imageOrigin([{ id: 'o3', at: 9, shot: true, available: false }], day), { label: '来自截图 · D9', open: [] })  // 原图不在了
  assert.deepEqual(imageOrigin([{ id: 'o4', shot: true }], day), { label: '来自截图', open: [] })  // 没有时间就不写日期
})

test('图片出处：多张写张数，日期取最近一张，只打开还在的那几张', () => {
  assert.deepEqual(imageOrigin([{ id: 'a', at: 3, shot: true, available: true }, { id: 'b', at: 8, shot: true, available: false }, { id: 'c', at: 5, shot: true, available: true }], day),
    { label: '来自 3 张截图 · D8', open: ['a', 'c'] })
  assert.equal(imageOrigin([{ id: 'a', at: 1, shot: false }, { id: 'b', at: 2, shot: false }], day)!.label, '来自 2 张照片 · D2')
  assert.equal(imageOrigin([{ id: 'a', at: 1, shot: true }, { id: 'b', at: 2, shot: false }], day)!.label, '来自 2 张截图和照片 · D2')
})

test('图片出处：没有 images（不是来自图片的条目、旧 Core）返回 null', () => {
  assert.equal(imageOrigin(undefined, day), null)
  assert.equal(imageOrigin([], day), null)
  assert.equal(imageOrigin([{ id: '' }], day), null)
})

test('最近的变化：一行两层，上面是那句话，下面小字是动作和原因', () => {
  const row = (action: string, reason: string | null = '另一张截图也这么说') => changeRow({ action, display: '你在做 Familiar 发版', reason })
  assert.deepEqual(row('promoted'), { title: '你在做 Familiar 发版', action: '我现在确定了', reason: '另一张截图也这么说' })
  assert.equal(row('corroborated')!.action, '又在别处看到了')
  assert.equal(row('demoted')!.action, '新看到的对不上，我又不确定了')
  assert.equal(row('stale')!.action, '我觉得已经过时了')
  assert.equal(row('superseded')!.action, '换成了新的说法')
  assert.equal(row('expired')!.action, '很久没再看到，我先放下了')
  assert.equal(row('extended')!.action, '又看到了，我接着记着')
  assert.equal(row('merged')!.action, '和重复的合成了一条')
  for (const r of [null, '', '  ']) assert.equal(row('stale', r)!.reason, '')
})

test('最近的变化：不认识的动作只写那句话和原因，不把动作名露出来；那句话是空的这一行不显示', () => {
  assert.deepEqual(changeRow({ action: 'rebalanced', display: ' 你在做 Familiar 发版 ', reason: ' 原因 ' }), { title: '你在做 Familiar 发版', action: '', reason: '原因' })
  assert.equal(changeRow({ action: 'promoted', display: '  ' }), null)
  assert.equal(changeRow({ action: 'promoted' }), null)
})

test('我了解的你：按主题一张卡，句子连起来，依据只算还在页面上的条目', () => {
  const known = new Set(['c1', 'c2', 'c3'])
  const cards = portraitCards({ text: '整段', themes: [
    { key: 'doing', label: '在做的事', sentences: [{ text: '你在做一个个人助理。', claims: ['c1', 'gone'] }, { text: '同时在补跑步的进度。', claims: ['c2', 'c1'] }] },
    { key: 'likes', label: '偏好', sentences: [{ text: '喜欢先看结论。' }] },
    { key: 'empty', label: '空的', sentences: [] },
  ] }, known)
  assert.deepEqual(cards, [
    { key: 'doing', label: '在做的事', text: '你在做一个个人助理。同时在补跑步的进度。', claims: ['c1', 'c2'] },
    { key: 'likes', label: '偏好', text: '喜欢先看结论。', claims: [] },
  ])
})

test('我了解的你：没有主题时合成一张不带主题名的卡（按句 → 整段）；还没写过没有卡', () => {
  const known = new Set(['c1'])
  assert.deepEqual(portraitCards({ text: '整段', sentences: [{ text: '第一句。', claims: ['c1'] }, { text: '第二句。', claims: ['x'] }] }, known),
    [{ key: 'all', label: '', text: '第一句。第二句。', claims: ['c1'] }])
  assert.deepEqual(portraitCards({ text: ' 只有整段的旧画像 ', sentences: [] }, known), [{ key: 'all', label: '', text: '只有整段的旧画像', claims: [] }])
  assert.deepEqual(portraitCards({ text: '', themes: [] }, known), [])
  assert.deepEqual(portraitCards(undefined, known), [])
})

test('句子连起来：英文句子之间补空格，中文直接相连', () => {
  assert.equal(joinSentences(['You like short answers.', 'You run on weekends.']), 'You like short answers. You run on weekends.')
  assert.equal(joinSentences(['你喜欢先看结论。', '周末跑步。']), '你喜欢先看结论。周末跑步。')
  assert.equal(joinSentences(['在用 Familiar', '周末跑步。', ' ', 'OK']), '在用 Familiar 周末跑步。OK')
})

test('一节怎么排：同来源的组收成一行，放在组里最新那条的位置；旧 Core 没有 groups 全是单条', () => {
  const items = [{ claim_id: 'a', text: 'A' }, { claim_id: 's2', text: 'S2', display: '最近在写记账小程序' }, { claim_id: 'b', text: 'B' }, { claim_id: 's1', text: 'S1' }]
  const g = { key: 'screen:mac.screen', from: '屏幕上的应用', count: 2, latest: '最近在写记账小程序', claims: ['s2', 's1'] }
  const rows = sectionRows(items, [g])
  assert.deepEqual(rows.map((r) => (r.kind === 'group' ? `G:${r.items.map((x) => x.claim_id).join(',')}` : r.item.claim_id)), ['a', 'G:s2,s1', 'b'])
  assert.deepEqual(sectionRows(items, undefined).map((r) => r.kind), ['item', 'item', 'item', 'item'])
  // 组里只剩一条（别的被删 / 过期了）：照单条显示
  assert.deepEqual(sectionRows(items.filter((x) => x.claim_id !== 's1'), [g]).map((r) => r.kind), ['item', 'item', 'item'])
  assert.equal(sectionPreview(rows), 'A；最近在写记账小程序')
})

test('同一来源跨页回来两组：按 g.key 聚合，只收成一行，组里是两页都属于它的条目', () => {
  const items = [{ claim_id: 'a', text: 'A' }, { claim_id: 's1', text: 'S1' }, { claim_id: 'b', text: 'B' }, { claim_id: 's2', text: 'S2' }]
  const g1 = { key: 'screen:mac.screen', from: '屏幕上的应用', count: 1, latest: '第一页那句', at: 9, claims: ['s1'] }
  const g2 = { key: 'screen:mac.screen', from: '屏幕上的应用', count: 1, latest: '第二页那句', at: 3, claims: ['s2'] }
  const rows = sectionRows(items, [g1, g2])
  assert.deepEqual(rows.map((r) => (r.kind === 'group' ? `G:${r.items.map((x) => x.claim_id).join(',')}` : r.item.claim_id)), ['a', 'G:s1,s2', 'b'])
  const merged = rows.find((r) => r.kind === 'group')
  assert.ok(merged?.kind === 'group')
  assert.equal(merged.group.count, 2)               // 条数按并起来的算
  assert.equal(merged.group.latest, '第一页那句')   // 最新那句取先看到的那份（上一页比这一页新）
})
