// 干什么：记忆页「圈子」「人物」两节「接着往后取」的拼接（lib/peopleGroups）：点「更多」取回来的一页拼到后面、还收着几个、某个圈子的人接着取；
//         以及顶上那一问「是不是同一个人」最多一条、必须带理由、点「不是」立刻消失且多出来的不排队（askSlot / withoutAsk / 渲染 AskSlot）。
//         分组、排序、搜索都在 Core（people.page，core/tests/test_people_graph.py），这里不测。
// 怎么跑（web/ 下）：npx rolldown test/peopleGroups.test.ts --file /tmp/peopleGroups.test.mjs --platform node --module-types .css=empty && node --test /tmp/peopleGroups.test.mjs
// 需要：web/node_modules；不连 Core（渲染 AskSlot 走的也是它自己的 props）。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { append, appendMembers, askSlot, rest, withoutAsk, type Ask, type CircleRow, type Home, type Paged, type RosterRow } from '../src/lib/peopleGroups'
import { CoreCtx } from '../src/lib/core'
import { cacheKey, queryCache } from '../src/lib/jobs'
import { AskSlot, PeopleHits, PeopleSection, visibleRosterRow } from '../src/pages/People'

const person = (slug: string): RosterRow => ({ kind: 'person', slug, display_name: slug, nickname: '', first_name: '', summary: '' })
const page = (slugs: string[], total: number): Paged<RosterRow> => ({ rows: slugs.map(person), total })
const ask = (pair_id: string, why: string, a = 'zhou-qing', b = 'qing-work'): Ask => ({ id: pair_id, pair_id, why, a: person(a), b: person(b) })
const firstScreen = (asks: Ask[]): Home => ({ circles: { rows: [], total: 0 }, loose: { rows: [], total: 0 }, folded: false, ask: asks })
const slotCount = (html: string) => (html.match(/pp-ask-slot/g) ?? []).length

test('记忆搜索按真实类型分组，只有圈子时不画人物标题，过滤旧本人页后不占命中数', () => {
  const render = (rows: RosterRow[]) => renderToStaticMarkup(createElement(PeopleHits, { rows: rows.filter(visibleRosterRow), q: 'crossdive' }))
  const group: RosterRow = { ...person('crossdive'), kind: 'group', display_name: 'crossdive 的 X 曝光计划' }
  const me = { ...person('真名'), summary: '你本人（长期记忆与近况里记的名字）。' }
  const other = { ...person('同事'), summary: '和你本人一起开会' }
  assert.deepEqual([me, person('你本人')].filter(visibleRosterRow), [])
  assert.equal(render([me, person('你本人')]), '')
  assert.match(render([group]), />圈子<.*crossdive 的 X 曝光计划/s)
  assert.doesNotMatch(render([group, me]), />人物<|真名/)
  assert.match(render([other, group]), />圈子<.*曝光计划.*>人物<.*同事.*和你本人一起开会/s)
  assert.doesNotMatch(render([other]), />圈子</)
})

test('本人不出现在首页人物、圈子联系人或合并提问中，更多人数仍按原始分页计算', () => {
  const key = cacheKey('people.page', '{"part":"home"}')
  const me = { ...person('本人姓名'), summary: '你本人（记忆中记录的名字）。' }
  const view = firstScreen([{ ...ask('a', '同名'), a: me }])
  view.loose = { rows: [me], total: 1 }
  const render = () => {
    queryCache.set(key, view)
    return renderToStaticMarkup(createElement(CoreCtx.Provider, { value: { info: { state: 'connected' } } as never }, createElement(PeopleSection)))
  }
  try {
    assert.match(render(), /暂无人物/)
    view.circles = { rows: [{ ...person('小组'), kind: 'group', members: { rows: [me, person('小周')], total: 4 } }], total: 1 }
    const html = render()
    assert.doesNotMatch(html, /本人姓名|你本人|同一个人|>人物</)
    assert.match(html, /小周.*更多（还有 2 人）/s)
  } finally { queryCache.delete(key) }
})
/** 渲染出来的元素树里的点击回调，按出现顺序（AskSlot 不用 hook，可以直接当函数调） */
function clicks(node: unknown, out: Array<() => void> = []): Array<() => void> {
  if (!node || typeof node !== 'object') return out
  if (Array.isArray(node)) { node.forEach((n) => clicks(n, out)); return out }
  const p = (node as { props?: Record<string, unknown> }).props ?? {}
  if (typeof p.onClick === 'function') out.push(p.onClick as () => void)
  clicks(p.children, out)
  return out
}

test('还收着几个 = 总数减去已经取回来的；没有数据当 0', () => {
  assert.equal(rest(page(['a', 'b', 'c'], 12)), 9)
  assert.equal(rest(page(['a'], 1)), 0)
  assert.equal(rest(undefined), 0)
})

test('接着取回来的一页拼到后面，已经有的不重复放，总数以新取回来的为准', () => {
  const got = append(page(['a', 'b', 'c'], 30), page(['c', 'd', 'e'], 31)) // 中间名单多了一个人、有一个重了
  assert.deepEqual(got.rows.map((r) => r.slug), ['a', 'b', 'c', 'd', 'e'])
  assert.equal(got.total, 31)
  assert.equal(rest(got), 26)
})

test('什么都没取回来（名单中途变短了）就当到头了，「更多」不再出现', () => {
  const got = append(page(['a', 'b'], 9), page([], 9))
  assert.equal(rest(got), 0)
  const dup = append(page(['a', 'b'], 9), page(['a', 'b'], 9)) // 取回来的全是已经有的
  assert.equal(rest(dup), 0)
})

test('一个圈子的人接着取：只动这个圈子，别的圈子和不在圈子里的人不变', () => {
  const circle = (slug: string, slugs: string[], total: number): CircleRow => ({ ...person(slug), kind: 'group', size: total, members: page(slugs, total) })
  const home: Home = { circles: { rows: [circle('run', ['a', 'b', 'c'], 8), circle('team', ['x'], 1)], total: 2 }, loose: page(['z'], 1), folded: true, ask: [] }
  const next = appendMembers(home, 'run', page(['d', 'e'], 8))
  assert.deepEqual(next.circles.rows[0].members.rows.map((r) => r.slug), ['a', 'b', 'c', 'd', 'e'])
  assert.equal(rest(next.circles.rows[0].members), 3)
  assert.equal(next.circles.rows[1], home.circles.rows[1])
  assert.equal(next.loose, home.loose)
})

test('多于一条时只渲染第一条，且一定带着理由', () => {
  // 旧 Core 的 people_same.state='ask' 是一整把历史行：多出来的直接忽略，不排队、不轮流
  const three = [ask('ps_1', '你在两处都写到全名「周晴」'), ask('ps_2', '两页都记载姓名李明'), ask('ps_3', '同群出现')]
  assert.equal(askSlot(three)?.ask.pair_id, 'ps_1')
  assert.equal(askSlot(three)?.why, '你在两处都写到全名「周晴」')
  const html = renderToStaticMarkup(createElement(AskSlot, { asks: three, onAnswer: () => {} }))
  assert.equal(slotCount(html), 1)                                   // 页上就一条
  assert.match(html, /你在两处都写到全名「周晴」/)                     // 理由文案在
  assert.match(html, /理由：/)                                        // 「理由」这一行的标签
  assert.doesNotMatch(html, /两页都记载姓名李明|同群出现/)              // 第二条起不渲染
  assert.equal(askSlot([]), null)
  assert.equal(AskSlot({ asks: [], onAnswer: () => {} }), null)       // 一条没有就整块不出现
})

test('没有理由的不问：说不出依据的候选宁可不展示', () => {
  assert.equal(askSlot([ask('ps_1', '   ')]), null)
  assert.equal(askSlot([{ ...ask('ps_1', 'x'), why: undefined as unknown as string }]), null)
  assert.equal(askSlot([{ ...ask('', '两页都记载姓名周晴') }]), null)   // 没有 id 的没法接受/拒绝
  assert.equal(askSlot(undefined), null)
})

test('Core 的 id 与 pair_id 同值；people.updated 校正后只来一条新的才显示', () => {
  const a = ask('ps_1', '你在两处都写到全名「周晴」')
  assert.equal(a.id, a.pair_id)
  // people.updated 之前：旧数组里被点掉的第一条不复活，第二条不补位
  const stale = [a, ask('ps_2', '两页都记载姓名李明')]
  assert.equal(askSlot(stale, ['ps_1']), null)
  // people.updated 之后 Core 重新给一条（新的单条）：正常显示，说明页面等待事件校正而不是永远钉死
  const fresh = [ask('ps_3', '两页都记载昵称老李')]
  assert.equal(askSlot(fresh, ['ps_1'])?.ask.id, 'ps_3')
  assert.match(renderToStaticMarkup(createElement(AskSlot, { asks: fresh, dismissed: ['ps_1'], onAnswer: () => {} })), /两页都记载昵称老李/)
})

test('点「不是」立刻从页上消失，重拉回来的旧数据不能把它顶回来，第二条也不顶上来', () => {
  const three = [ask('ps_1', '你在两处都写到全名「周晴」'), ask('ps_2', '两页都记载姓名李明')]
  // 1) 数据里拿掉：第一屏的 ask 直接空掉（后面的人不补位）
  assert.deepEqual(withoutAsk(firstScreen(three), 'ps_1').ask, [])
  assert.deepEqual(withoutAsk(firstScreen(three), 'ps_9').ask, three)  // 不是这条 id 就不动
  // 2) 页上立刻没有
  assert.equal(renderToStaticMarkup(createElement(AskSlot, { asks: withoutAsk(firstScreen(three), 'ps_1').ask, dismissed: ['ps_1'], onAnswer: () => {} })), '')
  // 3) people.updated 还没到、重拉回来还是旧数据：被点掉的那条不复活，ps_2 也不排上来
  assert.equal(askSlot(three, ['ps_1']), null)
  assert.equal(renderToStaticMarkup(createElement(AskSlot, { asks: three, dismissed: ['ps_1'], onAnswer: () => {} })), '')
})

test('两个按钮都把这一条交给调用方（本地移除由页面做，不等 Core）', () => {
  const seen: string[] = []
  const el = AskSlot({ asks: [ask('ps_1', '你在两处都写到全名「周晴」')], onAnswer: (a, same) => seen.push(`${a.pair_id}:${same}`) })
  const buttons = clicks(el)
  assert.equal(buttons.length, 2)
  buttons[0]()                                                        // 「不是」
  buttons[1]()                                                        // 「是同一个人」
  assert.deepEqual(seen, ['ps_1:false', 'ps_1:true'])
})
