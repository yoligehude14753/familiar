// 干什么：M20——目标页列表分页取、详情页不拉全量。请求参数带 view:"lite" 和 limit；下一页用上一页的 next_cursor；进详情页不发 goals.list、不发候选上级查询；打开选择器才发。
// 怎么跑（web/ 下）：npx rolldown test/goalPages.test.ts --file /tmp/goalPages.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/goalPages.test.mjs
// 需要：web/node_modules；不连 Core，用假请求。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { GOAL_PAGE, loadRest, pageParams } from '../src/lib/goalPages'
import { loadParentCandidates } from '../src/lib/parentCandidates'
import './env-stub'
import { projectCount } from '../src/lib/goalLoop'

const src = (p: string) => readFileSync(join(process.cwd(), 'src', p), 'utf8')  // 从 web/ 下跑

test('项目和其他 AI 工具一起等待列表取齐，导览区只显示一次标题', () => {
  const goals = src('pages/Goals.tsx')
  assert.equal(projectCount({ goals: Array(197), total: 578, next_cursor: '197' }, []), null)
  assert.equal(projectCount({ goals: Array(578), total: 578, next_cursor: '197' }, []), 0)
  assert.match(goals, /view: 'handoff', icon: 'link', count: projects === null \? null : handoff\.length/)
  const tour = goals.slice(goals.indexOf('function TourGoals()'), goals.indexOf('function CompletedDialog'))
  assert.equal(tour.match(/<h[12]\b/g)?.length, 1)
  assert.match(tour, /id="tour-goals-title"[^>]*>\{TOUR_GOALS_HEAD\}/)
  assert.match(tour, /data-tour="goals-handoff" aria-labelledby="tour-goals-title"/)
})

test('目标详情页标题可以在返回和菜单按钮之间换行，不继承单行省略', () => {
  const heading = src('pages/GoalDetail.tsx').match(/<h1 [^>]*gd-title[^>]*>.*?<\/h1>/)?.[0]
  assert.ok(heading)
  assert.match(heading, /whiteSpace: 'normal'/)
  assert.match(heading, /title=\{title\}>\{headline\(title\)\}/)
})

test('首屏请求带 view:lite 和 limit，筛选条件原样保留', () => {
  assert.deepEqual(pageParams(), { view: 'lite', limit: 50 })
  assert.deepEqual(pageParams({ status: 'completed' }), { status: 'completed', view: 'lite', limit: 50 })
  assert.equal(GOAL_PAGE.limit, 50)
})

test('其余页按 next_cursor 一页页取到取完，参数里仍有 view / limit', async () => {
  const calls: any[] = []
  const pages: Record<string, any> = { '50': { goals: [{ id: 'b' }], next_cursor: '100' }, '100': { goals: [{ id: 'c' }], next_cursor: null } }
  const req: any = async (m: string, p: any) => { calls.push([m, p]); return pages[p.cursor] }
  const got: any[] = []
  const done = await loadRest<any>(req, { source: 'system' }, { goals: [{ id: 'a' }], next_cursor: '50' }, (r) => got.push(...r), () => true)
  assert.equal(done, true)
  assert.deepEqual(got, [{ id: 'b' }, { id: 'c' }])
  assert.deepEqual(calls.map((c) => c[0]), ['goals.list', 'goals.list'])
  assert.deepEqual(calls.map((c) => c[1]), [{ source: 'system', view: 'lite', limit: 50, cursor: '50' }, { source: 'system', view: 'lite', limit: 50, cursor: '100' }])
})

test('第一页就是全部：不再发请求；参数换了（live 变 false）就停', async () => {
  let n = 0
  const req: any = async () => { n++; return { goals: [], next_cursor: '1' } }
  assert.equal(await loadRest<any>(req, {}, { goals: [], next_cursor: null }, () => {}, () => true), true)
  assert.equal(n, 0)
  let alive = true
  const r2: any = async () => { n++; alive = false; return { goals: [{}], next_cursor: '9' } }
  assert.equal(await loadRest<any>(r2, {}, { goals: [], next_cursor: '1' }, () => {}, () => alive), false)
  assert.equal(n, 1)
})

test('候选上级：只发 goals.parent_candidates，用它返回的结果', async () => {
  const calls: any[] = []
  const r = await loadParentCandidates(async (m, p) => { calls.push([m, p]); return { goals: [{ goal_id: 'x', title: 'X' }] } }, 'g1')
  assert.deepEqual(calls, [['goals.parent_candidates', { goal_id: 'g1' }]])
  assert.deepEqual(r, [{ goal_id: 'x', title: 'X' }])
})

test('详情页不再拉全量：没有 goals.list / status:all，选择器才调候选上级查询', () => {
  const d = src('pages/GoalDetail.tsx')
  assert.ok(!/status:\s*['"]all['"]/.test(d) && !d.includes("'goals.list'"))
  const menu = d.slice(d.indexOf('function GoalMenu'), d.indexOf('function NestDialog'))
  assert.ok(!menu.includes('loadParentCandidates'))  // 菜单本身（进详情页就渲染）不取
  assert.ok(d.slice(d.indexOf('function NestDialog'), d.indexOf('function TextDialog')).includes('loadParentCandidates'))
})

test('目标页三处 goals.list 都走分页 hook，没有裸的 goals.list', () => {
  const g = src('pages/Goals.tsx')
  assert.ok(!g.includes("'goals.list'"))
  assert.equal((g.match(/usePagedGoals</g) ?? []).length, 3)
})
