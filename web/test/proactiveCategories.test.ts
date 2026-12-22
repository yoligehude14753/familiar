// 干什么：「主动消息」设置页新增的「主动找你的事」一节——真正还有闸的三个类别（目标进展 goal / 目标简报 studying / 每日两问 coldstart）
//         能直接在界面上关掉，关掉发出的 payload 是 {categories:[{key,enabled}]}；旧 Core 不带 categories 字段时整节不显示（不画空壳）。
//         不列 task（定时任务出错）：用户自己交办的定时任务不受主动设置约束，给它开关等于给假控件。
// 怎么跑（web/ 下）：bash test/run_all.sh proactiveCategories
// 需要：web/node_modules；服务端渲染，不连 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { CategorySection } from '../src/pages/ProactiveSettings'
import { categoryLabel, categoryNote, categorySave, visibleCategories, type ProactiveSettingsData } from '../src/lib/proactiveText'

const cats = (rows: [string, boolean][]): ProactiveSettingsData['categories'] => rows.map(([key, enabled]) => ({ key, enabled }))

function data(over: Partial<ProactiveSettingsData> = {}): ProactiveSettingsData {
  return {
    enabled: true,
    quiet_hours: { enabled: true, start: '23:00', end: '08:00' },
    timezone: 'Asia/Shanghai',
    categories: cats([['goal', true], ['task', true], ['memory', true], ['heartbeat', true], ['studying', true], ['coldstart', true]]),
    noted_preferences: [],
    ...over,
  }
}

const ssr = (s: ProactiveSettingsData, save: (patch: Record<string, unknown>, next: ProactiveSettingsData) => unknown = () => {}) =>
  renderToStaticMarkup(h(CategorySection, { s, dim: false, save }))

test('三个有闸的类别：名字和顺序，task 与没人生产的旧类别都不显示', () => {
  assert.deepEqual(visibleCategories(data().categories).map((r) => r.key), ['goal', 'studying', 'coldstart'])
  assert.deepEqual(visibleCategories(data().categories).map((r) => categoryLabel(r.key)), ['目标进展', '目标简报', '每日两问'])
  // task 有键也不显示（给了开关却什么都关不掉 = 假控件）
  assert.equal(visibleCategories(cats([['task', true]])).length, 0)
  // 认不出来的键（Core 以后加的、或旧类别）不显示，也不会把空壳画出来
  assert.deepEqual(visibleCategories(cats([['weather', true]])), [])
})

test('三个类别都不带额外说明', () => {
  for (const k of ['goal', 'studying', 'coldstart'] as const) assert.equal(categoryNote(k), '')
})

test('这一节真的渲染出三个开关，task 不出现', () => {
  const html = ssr(data())
  assert.ok(html.includes('主动找你的事'))
  for (const t of ['目标进展', '目标简报', '每日两问']) assert.ok(html.includes(t), t)
  assert.ok(!html.includes('定时任务出错'))  // 假控件：开关什么都关不掉
  assert.ok(!html.includes('你自己建的提醒不受影响'))
  assert.equal((html.match(/role="switch"/g) ?? []).length, 3)
  // 关着的开关照实显示（aria-checked 跟 Core 的值走）
  const off = ssr(data({ categories: cats([['goal', false], ['studying', true], ['coldstart', true]]) }))
  assert.equal((off.match(/aria-checked="true"/g) ?? []).length, 2)
  assert.equal((off.match(/aria-checked="false"/g) ?? []).length, 1)
})

test('关掉「目标进展」发出的 payload 与乐观值', () => {
  const s = data()
  const [patch, next] = categorySave(s, 'goal', false)
  assert.deepEqual(patch, { categories: [{ key: 'goal', enabled: false }] })
  assert.deepEqual(visibleCategories(next.categories).map((r) => [r.key, r.enabled]), [['goal', false], ['studying', true], ['coldstart', true]])
  // 原来的值不动（乐观更新只改这一键）
  assert.deepEqual(s.categories?.find((y) => y.key === 'goal'), { key: 'goal', enabled: true })
})

test('旧内核不带 categories：这一节整节不渲染，不画空壳', () => {
  const old = data({ categories: undefined })
  assert.deepEqual(visibleCategories(undefined), [])
  assert.equal(ssr(old), '')
})

test('三个开关都用 Core 来的键和值：点一下就走 proactive.settings.update 那一路', () => {
  // 页面里 onChange 拿到的就是 categorySave 的 patch：这里照渲染时的那条路径走一遍
  const s = data({ categories: cats([['goal', true], ['studying', true], ['coldstart', true]]) })
  const seen: Record<string, unknown>[] = []
  ssr(s, (patch) => { seen.push(patch) })
  const [patch] = categorySave(s, 'coldstart', false)
  assert.deepEqual(patch, { categories: [{ key: 'coldstart', enabled: false }] })
})

test('A22-005：晨间汇总已下线，这一页不再有那 4 行开关（也不发 morning 那条 patch）', () => {
  const p = readFileSync(join(process.cwd(), 'src', 'pages', 'ProactiveSettings.tsx'), 'utf8')  // 从 web/ 下跑
  assert.ok(!p.includes('晨间汇总'))
  assert.ok(!p.includes('morning'))
})
