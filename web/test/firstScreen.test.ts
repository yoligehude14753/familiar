// 干什么：首屏三条固定入口（lib/firstScreen.ts + components/FirstScreen.tsx）——三条文案与顺序、年报 trigger 点选带 first_screen_id
// 而另两条 pick 不带、最多只画三条且没有「再看几条」；顺带守住何时画、重拉事件、doing 卡可缺省。
// 怎么跑（web/ 下）：npx rolldown test/firstScreen.test.ts --file /tmp/firstScreen.test.mjs --platform node --module-types .css=empty && node --test /tmp/firstScreen.test.mjs
// 需要：web/node_modules；不连 Core（假 client + 预填 queryCache，服务端渲染）。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { CoreCtx } from '../src/lib/core'
import { cacheKey, queryCache } from '../src/lib/jobs'
import { FirstScreen } from '../src/components/FirstScreen'
import { FIRST_SCREEN_EVENTS, STARTERS_SHOWN, runParams, showFirstScreen, shownStarters, type FirstScreenData, type FirstScreenStarter } from '../src/lib/firstScreen'

// Core [first_screen] 的三条（year 取 2026，文案与 core/src/pam/chat/first_screen.py 一致）
const annual: FirstScreenStarter = { id: 'annual-2026', kind: 'annual_report', text: '帮我生成 2026 AI 年报', prompt: '帮我生成 2026 AI 年报', by: 'trigger', sources: [], source_labels: [], refs: [] }
const recentDays: FirstScreenStarter = { id: 'recent-days', kind: 'recent_activity', text: '我这几天忙了啥，帮我梳理一下', prompt: '我这几天忙了啥，帮我梳理一下', by: 'pick', sources: [], source_labels: [], refs: [] }
const rememberMe: FirstScreenStarter = { id: 'remember-me', kind: 'memory_review', text: 'Familiar 眼中的你——你记得我什么？', prompt: 'Familiar 眼中的你——你记得我什么？', by: 'pick', sources: [], source_labels: [], refs: [] }
/** Core 不该给的第四条：就算它冒出来，首屏也不画 */
const overflow: FirstScreenStarter = { ...rememberMe, id: 'overflow', text: '不应出现在首屏的第四条', prompt: '第四条' }
const data = (over: Partial<FirstScreenData>): FirstScreenData => ({ starters: [], refining: false, updated_at: 0, ...over })

const fakeCore = () => ({
  info: { state: 'connected' },
  session: { owner_id: 'first_screen_owner' },
  on: () => () => {},
  onState: () => () => {},
  request: async () => ({}),
})
const FIRST_SCREEN_KEY = cacheKey('home.first_screen', '{}')
/** 预填缓存再服务端渲染：useQuery 的首帧读 queryCache，effect 在 SSR 不跑，于是不发请求 */
function renderStarters(starters: FirstScreenStarter[]): string {
  queryCache.set(FIRST_SCREEN_KEY, data({ starters }))
  try {
    return renderToStaticMarkup(h(CoreCtx.Provider, { value: fakeCore() } as never, h(FirstScreen, { onRun: () => {} })))
  } finally {
    queryCache.delete(FIRST_SCREEN_KEY)
  }
}
/** 只取按钮里那三段文案，按渲染顺序 */
const starterTexts = (html: string) => [...html.matchAll(/<span class="fs-text">([^<]*)<\/span>/g)].map((m) => m[1])

test('只在主聊天、不是群、加载完且没有消息时画', () => {
  assert.equal(showFirstScreen({ isMain: true, group: false, loaded: true, count: 0 }), true)
  assert.equal(showFirstScreen({ isMain: true, group: false, loaded: false, count: 0 }), false)
  assert.equal(showFirstScreen({ isMain: true, group: false, loaded: true, count: 1 }), false)
  assert.equal(showFirstScreen({ isMain: false, group: false, loaded: true, count: 0 }), false)
  assert.equal(showFirstScreen({ isMain: true, group: true, loaded: true, count: 0 }), false)
})

test('首屏三条：文案与顺序照 Core 给的三条固定入口', () => {
  const texts = starterTexts(renderStarters([annual, recentDays, rememberMe]))
  assert.deepEqual(texts, ['帮我生成 2026 AI 年报', '我这几天忙了啥，帮我梳理一下', 'Familiar 眼中的你——你记得我什么？'])
})

test('年报 trigger 点选带 first_screen_id，另外两条首屏 prompt 不带', () => {
  assert.deepEqual(runParams(annual), { first_screen_id: 'annual-2026' })
  assert.deepEqual(runParams(recentDays), {})
  assert.deepEqual(runParams(rememberMe), {})
  // Core 给年报的真实 id 带 fs_annual_ 前缀；by 被降为 pick 时绝不能带专用 trigger 参数。
  const annualCore = { ...annual, id: 'fs_annual_2026deadbeef' }
  assert.deepEqual(runParams(annualCore), { first_screen_id: 'fs_annual_2026deadbeef' })
  assert.deepEqual(runParams({ ...annualCore, by: 'pick' }), {})
  assert.deepEqual(runParams({ ...recentDays, by: 'fallback' }), {})
})

test('三条只显示一次：发出第一条后隐藏；Core 消费完返回空 starters 时前端不复活本地默认项', () => {
  // 首屏条件要求主聊为空；第一条用户消息落库（count=1）后立刻收起，清空/重进也不在端上伪造入口。
  assert.deepEqual([0, 1, 2, 9].map((count) => showFirstScreen({ isMain: true, group: false, loaded: true, count })),
    [true, false, false, false])
  const empty = renderStarters([])
  assert.doesNotMatch(empty, /fs-starter/)
  assert.doesNotMatch(empty, /帮我生成 2026 AI 年报|我这几天忙了啥|Familiar 眼中的你/)
  assert.ok(!empty.includes('再看几条'))
})

test('最多三条：第四条不画，也没有「再看几条」的展开入口', () => {
  assert.equal(STARTERS_SHOWN, 3)
  const html = renderStarters([annual, recentDays, rememberMe, overflow])
  assert.equal((html.match(/class="fs-starter(?: fallback)?"/g) ?? []).length, 3)
  assert.deepEqual(starterTexts(html), [annual.text, recentDays.text, rememberMe.text])
  assert.ok(!html.includes(overflow.text), '第四条不画')
  assert.ok(!html.includes('再看几条'), '不留展开入口')
  assert.equal(shownStarters([annual, recentDays, rememberMe, overflow]).length, 3)
  assert.equal(shownStarters(Array.from({ length: 8 }, (_, i) => ({ ...rememberMe, id: 'p' + i }))).length, 3)
})

test('「正在为你做的事」：动态写好 / 这一轮结束都会重拉首屏；doing 可缺省（旧 Core）', () => {
  for (const e of ['home.updated', 'feed.updated', 'workflow.updated']) assert.ok(FIRST_SCREEN_EVENTS.includes(e))
  assert.ok(FIRST_SCREEN_EVENTS.includes('onboarding.updated'), '首屏三条跟着引导完成走：onboarding.updated 也要重拉')
  assert.equal(data({}).doing, undefined)
  const d = data({ doing: { kind: 'feed', state: 'done', edition_id: 'ed_1', units: [{ unit_id: 'u1', title: '今天值得看的一条' }] } })
  assert.equal(d.doing?.units[0].title, '今天值得看的一条')
})
