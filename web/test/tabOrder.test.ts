// 干什么：主栏（放哪几个、上限、跨设备同步与缓存、旧本机顺序不当来源、拖动）、灵感「显示哪些」分组与灵感整页导航：详情返回 / 深链回退。
// 怎么跑（web/ 下）：npx rolldown test/tabOrder.test.ts --file /tmp/tabOrder.test.mjs --platform node && node --test /tmp/tabOrder.test.mjs
// 需要：web/node_modules；不依赖 React、Core。
import './env-stub'
import './dom-stub'
import './nav-stub' // 假 history / location（R2 之后 go / replaceRoute 走 lib/router，见该文件头）
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ALL_NAV, DEFAULT_PINNED, MAIN_BAR_MAX, NAV_MODULE, applyRemote, attachNavBar, fromCache, loadPinned, mainBar, normPinned, openFromSettings, openNav, reorderPinned, resetPinned, savePinned, settingsOwned, togglePin } from '../src/lib/tabOrder'
import { visibilityGroups } from '../src/lib/inspirationVisibility'
import { closeInspiration, closeInspirationDetail, closeVisibility, leaveToSide, openInspiration, openVisibility, openInspirationDetail, restoreInspirationScroll, startInspiration } from '../src/lib/inspirationNav'
import { navHost } from './nav-stub'
import { DEFAULT_OFF } from '../src/lib/modules'
import { inspirationUseText } from '../src/lib/inspiration'
import { isOwnPage, rowOn, searchSettings, visibleGroups } from '../src/lib/settingsRows'
import { coreRows, seedRows } from './rowsFixture'

seedRows()  // Core 的 settings.rows 回答（fixture）

test('能放主栏的有页面功能（含浏览器、工作流、项目）；默认主栏锁死聊天、动态、目标三栏（D7）', () => {
  // 项目页是 Group 版的一级页（App.tsx 的 isGroupPage、提交 8cef24f0 加进 ALL_NAV），能放主栏
  // D7：产物、日记不再能放主栏（产物从 设置 › 产物 进，日记整页随 D7 收口）
  assert.deepEqual(ALL_NAV.map((n) => n.page), ['chat', 'feed', 'goals', 'memory', 'inspiration', 'skills', 'browser', 'workflows', 'projects'])
  assert.ok(!ALL_NAV.some((n) => n.page === 'artifacts' || n.page === 'diaries'))
  assert.deepEqual(DEFAULT_PINNED, ['chat', 'feed', 'goals'])
  assert.equal(MAIN_BAR_MAX, 5)
  assert.equal(NAV_MODULE.inspiration, 'inspiration')
  assert.equal(NAV_MODULE.workflows, 'workflows')
  assert.equal(NAV_MODULE.memory, undefined) // 记忆是基础功能，不能关
  assert.equal(DEFAULT_OFF.has('inspiration'), false)
  assert.equal(DEFAULT_OFF.has('ideas'), true)
})

test('缓存只认 Core 给过的（@core）；旧版本机顺序、@pin 都不当来源；聊天总在', () => {
  assert.equal(fromCache(['chat', 'feed', 'goals', 'artifacts', 'diaries']), null)
  assert.equal(fromCache(['@pin', 'chat', 'diaries']), null)
  assert.equal(fromCache('x'), null)
  assert.deepEqual(fromCache(['@core', 'memory', 'memory', 3]), ['chat', 'memory'])
  assert.deepEqual(normPinned(['feed', 'future_page']), ['chat', 'feed', 'future_page'])
})

test('主栏只有放进来的、开着的；没有「更多」区；关着的不出现；不认识的 id 跳过但保留；下线的入口读到就丢', () => {
  const on = (off: string[]) => (p: string) => !off.includes(p)
  const mb = mainBar(DEFAULT_PINNED, on(['goals', 'workflows']))
  assert.deepEqual(mb.bar.map((n) => n.page), ['chat', 'feed'])
  assert.deepEqual(Object.keys(mb).sort(), ['bar', 'pinned'])
  const all = mainBar(['chat', 'future_page', 'workflows'], on([]))
  assert.deepEqual(all.bar.map((n) => n.page), ['chat', 'workflows'])
  assert.deepEqual(all.pinned, ['chat', 'future_page', 'workflows'])
  // D7：Core 里存的旧值还带着产物 / 日记时，读到就丢掉（既不再画，也不再存回去）
  const old = mainBar(['chat', 'artifacts', 'diaries', 'feed'], on([]))
  assert.deepEqual(old.bar.map((n) => n.page), ['chat', 'feed'])
  assert.deepEqual(old.pinned, ['chat', 'feed'])
})

test('开启和放主栏分开：最多 5 个，满了不挤掉别的；关着的不占名额、保留位置；聊天移不走', () => {
  const on = (off: string[]) => (p: string) => !off.includes(p)
  let pinned = [...DEFAULT_PINNED]
  let r = togglePin(pinned, on(['workflows']), 'memory', true)
  assert.notEqual(r, 'full'); pinned = r as string[]
  r = togglePin(pinned, on(['workflows']), 'skills', true)
  assert.notEqual(r, 'full'); pinned = r as string[]
  assert.deepEqual(mainBar(pinned, on(['workflows'])).bar.map((n) => n.page), ['chat', 'feed', 'goals', 'memory', 'skills'])
  assert.equal(togglePin(pinned, on([]), 'inspiration', true), 'full')
  assert.notEqual(togglePin(['chat', 'feed', 'goals', 'future_page'], on([]), 'skills', true), 'full') // 不认识的不占名额
  r = togglePin(pinned, on(['feed']), 'inspiration', true)
  assert.notEqual(r, 'full'); pinned = r as string[]
  assert.deepEqual(mainBar(pinned, on(['feed'])).bar.map((n) => n.page), ['chat', 'goals', 'memory', 'skills', 'inspiration'])
  const back = mainBar(pinned, on([]))
  assert.deepEqual(back.bar.map((n) => n.page), ['chat', 'feed', 'goals', 'memory', 'skills'])
  assert.equal(back.bar.some((n) => n.page === 'inspiration'), false)
  pinned = togglePin(pinned, on([]), 'skills', false) as string[]
  assert.equal(pinned.includes('skills'), false)
  assert.deepEqual(togglePin(pinned, on([]), 'chat', false), pinned)
})

test('拖动只排主栏里看得见的，关着的保留在后面', () => {
  assert.deepEqual(reorderPinned(['chat', 'diaries', 'feed', 'goals'], ['goals', 'chat', 'feed']), ['goals', 'chat', 'feed', 'diaries'])
})

test('跨设备同步：连上拉 nav.bar.get，nav.bar.updated 直接替换；改了交给 Core；老 Core 用默认；断线留缓存', async () => {
  type H = (e: { event: string; payload?: unknown }) => void
  const fake = (get: () => Promise<unknown>) => {
    const hs: H[] = []; const calls: [string, unknown][] = []
    const c = { on: (h: H) => { hs.push(h); return () => {} }, request: (m: string, p: unknown) => { calls.push([m, p]); return m === 'nav.bar.get' ? get() : Promise.resolve({ pinned: (p as any).pinned ?? DEFAULT_PINNED, custom: (p as any).pinned != null }) } }
    return { c: c as any, calls, emit: (e: { event: string; payload?: unknown }) => hs.forEach((h) => h(e)) }
  }
  const tick = () => new Promise((r) => setTimeout(r, 0))
  const a = fake(async () => ({ pinned: ['chat', 'memory', 'goals'], custom: true }))
  attachNavBar(a.c)
  a.emit({ event: '_connected' }); await tick()
  assert.deepEqual(loadPinned(), ['chat', 'memory', 'goals'])
  assert.equal(JSON.parse(localStorage.getItem('pam.nav.bar')!)[0], '@core')
  // 别的设备改了
  a.emit({ event: 'nav.bar.updated', payload: { pinned: ['chat', 'workflows'], custom: true } })
  assert.deepEqual(loadPinned(), ['chat', 'workflows'])
  // 别的设备给的还是旧清单（带产物 / 日记）：D7 之后读到就丢
  a.emit({ event: 'nav.bar.updated', payload: { pinned: ['chat', 'artifacts', 'diaries', 'feed'], custom: true } })
  assert.deepEqual(loadPinned(), ['chat', 'feed'])
  // 本机改：先变，再交给 Core
  savePinned(['chat', 'feed', 'skills']); await tick()
  assert.deepEqual(loadPinned(), ['chat', 'feed', 'skills'])
  assert.deepEqual(a.calls.at(-1), ['nav.bar.set', { pinned: ['chat', 'feed', 'skills'] }])
  // 恢复默认 = 发 null，缓存清掉
  resetPinned(); await tick()
  assert.deepEqual(a.calls.at(-1), ['nav.bar.set', { pinned: null }])
  assert.deepEqual(loadPinned(), DEFAULT_PINNED)
  assert.equal(localStorage.getItem('pam.nav.bar'), null)
  // 断线、超时：留着缓存
  applyRemote({ pinned: ['chat', 'memory'], custom: true })
  const b = fake(() => Promise.reject(Object.assign(new Error('timeout'), { code: 'timeout' })))
  attachNavBar(b.c); b.emit({ event: '_connected' }); await tick()
  assert.deepEqual(loadPinned(), ['chat', 'memory'])
  // 老 Core 没有 nav.bar：用默认，改了只在本机，不发 nav.bar.set
  const old = fake(() => Promise.reject(Object.assign(new Error('no'), { code: 'unknown_method' })))
  attachNavBar(old.c); old.emit({ event: '_connected' }); await tick()
  assert.deepEqual(loadPinned(), DEFAULT_PINNED)
  savePinned(['chat', 'memory']); await tick()
  assert.deepEqual(loadPinned(), ['chat', 'memory'])
  assert.equal(old.calls.some(([m]) => m === 'nav.bar.set'), false)
})

test('灵感「显示哪些」按分类分组，组和组内保持原顺序；筛选按名字、说明、分类', () => {
  const e = (id: string, cat: string, name = id) => ({ id, name, summary: '', market_category: cat, adoption: null })
  const list = [e('a', '生产力'), e('b', '生活'), e('c', '生产力', '会议纪要'), e('d', '')]
  assert.deepEqual(visibilityGroups(list, '', '其他').map((g) => [g.category, g.entries.map((x) => x.id)]), [['生产力', ['a', 'c']], ['生活', ['b']], ['其他', ['d']]])
  assert.deepEqual(visibilityGroups(list, '会议', '其他').map((g) => g.category), ['生产力'])
  assert.deepEqual(visibilityGroups(list, '生活', '其他').map((g) => g.entries.map((x) => x.id)), [['b']])
})

test('灵感整页详情回列表恢复滚动；深链返回列表；直接用保留详情历史', () => {
  const g = globalThis as any
  const previous = { getElementById: g.document.getElementById, requestAnimationFrame: g.requestAnimationFrame, startViewTransition: g.document.startViewTransition }
  navHost.reset('#/chat') // 假地址栏回到 '#/chat'（router 与 location 共用这条栈，见 test/nav-stub.ts）
  const stack = navHost.stack
  const page = { scrollTop: 420 }
  let frame: (() => void) | undefined
  g.document.getElementById = (id: string) => id === 'page' ? page : null
  g.document.startViewTransition = undefined
  g.requestAnimationFrame = (callback: () => void) => { frame = callback; return 1 }
  try {
    openInspiration()
    assert.equal(g.location.hash, '#/inspiration')
    openInspirationDetail('sample / id')
    assert.equal(g.location.hash, '#/inspiration?i=sample+%2F+id')
    closeInspirationDetail()
    assert.deepEqual(stack, ['#/chat', '#/inspiration'])
    page.scrollTop = 0
    restoreInspirationScroll(); frame?.()
    assert.equal(page.scrollTop, 420)

    for (let i = 0; i < 2; i++) {
      g.location.hash = '#/inspiration?i=sample+%2F+id'
      page.scrollTop = 0
      g.history.back()
      restoreInspirationScroll(); frame?.()
      assert.equal(page.scrollTop, 420)
    }

    openInspirationDetail('sample')
    leaveToSide('new')
    assert.deepEqual(stack.slice(-2), ['#/inspiration?i=sample', '#/chat?s=new'])
    g.history.back()
    closeInspirationDetail()
    assert.equal(g.location.hash, '#/inspiration')

    navHost.reset('#/inspiration?i=deep-link')
    closeInspirationDetail()
    assert.deepEqual(stack, ['#/inspiration'])

    navHost.reset('#/inspiration-public')
    openInspirationDetail('from-outside')
    closeInspirationDetail()
    assert.equal(g.location.hash, '#/inspiration')

    // 11-12：列表是带返回键的二级页。从主聊天悬浮按钮进，返回回主聊天（退历史，不新推一条）
    navHost.reset('#/chat?s=abc')
    openInspiration()
    closeInspiration()
    assert.deepEqual(stack, ['#/chat?s=abc'])
    // 列表 → 详情 → 返回列表 → 再返回：仍回到进来之前那一页
    openInspiration(); openInspirationDetail('x'); closeInspirationDetail(); closeInspiration()
    assert.deepEqual(stack, ['#/chat?s=abc'])
    // 从点子详情进灵感详情：返回回点子详情
    navHost.reset('#/goals', '#/ideas?i=idea-1')
    openInspirationDetail('cat-1')
    closeInspirationDetail()
    assert.deepEqual(stack, ['#/goals', '#/ideas?i=idea-1'])
    // 深链直接落到列表：没有可退的历史，换成主聊天，不退出应用
    navHost.reset('#/inspiration')
    closeInspiration()
    assert.deepEqual(stack, ['#/chat'])
    // 「显示哪些」子页：从列表进，返回退回列表；深链直接落到子页，返回换成列表
    navHost.reset('#/chat', '#/inspiration')
    openVisibility()
    assert.equal(g.location.hash, '#/inspiration?p=visibility')
    closeVisibility()
    assert.deepEqual(stack, ['#/chat', '#/inspiration'])
    navHost.reset('#/inspiration?p=visibility')
    closeVisibility()
    assert.deepEqual(stack, ['#/inspiration'])
  } finally {
    g.document.getElementById = previous.getElementById
    g.requestAnimationFrame = previous.requestAnimationFrame
    g.document.startViewTransition = previous.startViewTransition
  }
})

test('直接用：先添加 / 启用，再进新旁聊并带着这条灵感发出第一条；添加失败不跳转，发送失败留给草稿页重发', async () => {
  const g = globalThis as any
  navHost.reset('#/inspiration')
  const stack = navHost.stack
  {
    const calls: string[] = []
    const core = { request: async <T,>(method: string, params?: Record<string, unknown>) => { calls.push(`${method}:${params?.catalog_id}${params?.enabled === true ? ':on' : ''}`); return {} as T } }
    const sent: [string, string[], string][] = []
    const send = async (text: string, ids: string[]) => { sent.push([text, ids, g.location.hash]) }
    const text = inspirationUseText('销售商机诊断师')
    assert.match(text, /^用「销售商机诊断师」帮我做。/) // 旁聊标题取第一句
    assert.match(text, /缺什么/) // 缺的材料或授权让 Familiar 在旁聊里说，不在列表上拦

    // 没添加过、且详情写着「需要：…」的条目：只添加，不查前置、不弹确认，发出时已经在新旁聊
    await startInspiration(core, { id: 'a-004', name: '销售商机诊断师', adoption: null }, 'new', text, send)
    assert.deepEqual(calls, ['inspiration.add:a-004'])
    assert.deepEqual(sent, [[text, ['a-004'], '#/chat?s=new']])
    assert.deepEqual(stack, ['#/inspiration', '#/chat?s=new']) // 推一条历史：返回回到灵感页

    // 停用的先启用；已启用的不多发请求
    await startInspiration(core, { id: 'b', name: 'B', adoption: { enabled: false } }, 'new', 'x', send)
    await startInspiration(core, { id: 'c', name: 'C', adoption: { enabled: true } }, 'new', 'x', send)
    assert.deepEqual(calls.slice(1), ['inspiration.set_enabled:b:on'])
    assert.equal(sent.length, 3)

    // 添加失败：报给调用方（提示），不跳转、不发
    navHost.reset('#/inspiration')
    const failing = { request: async <T,>(): Promise<T> => { throw new Error('offline') } }
    await assert.rejects(startInspiration(failing, { id: 'd', name: 'D' }, 'new', 'x', send))
    assert.deepEqual(stack, ['#/inspiration'])
    assert.equal(sent.length, 3)

    // 第一条没发出去：不抛（气泡留在草稿页，带「重发」）
    await startInspiration(core, { id: 'c', name: 'C', adoption: { enabled: true } }, 'new', 'x', async () => { throw new Error('send failed') })
    assert.equal(g.location.hash, '#/chat?s=new')
  }
})

test('能移出主栏的功能在设置首页有行，并映射到独立页面', () => {
  const main = coreRows.sections.find((s) => s.id === 'main')!.rows.map((r) => r.key)
  for (const k of ['memory', 'skills', 'artifacts', 'connectors', 'feed', 'goals', 'workflows']) assert.ok(main.includes(k), k)
  assert.ok(!main.includes('diaries'), 'D7：日记不再是设置根页的一行')
  const mod = (k: string) => coreRows.sections.flatMap((s) => s.rows).find((r) => r.key === k)?.module
  assert.equal(mod('workflows'), 'workflows')
  assert.equal(mod('feed'), 'feed')
  assert.equal(mod('connectors'), 'connectors')
  assert.deepEqual(coreRows.sections.flatMap((s) => s.rows).filter((r) => isOwnPage(r.key)).map((r) => r.key).sort(), ['artifacts', 'feed', 'goals', 'workflows'])
})

test('设置首页的功能行：在主栏里不显示，移出主栏才出现，功能关着不显示；记忆、技能、产物常驻；搜索同一条规则', () => {
  const keys = () => visibleGroups().flat().map((r) => r.key)
  resetPinned()
  let k = keys()
  for (const x of ['memory', 'skills']) assert.ok(k.includes(x), x)
  // D7：产物不再能放主栏，所以它的设置行常驻（和记忆、技能一样，不再是「在主栏里就藏起来」）
  assert.ok(k.includes('artifacts'), '产物已不在主栏，设置里要一直能进')
  for (const x of ['feed', 'goals']) assert.ok(!k.includes(x), x + ' 在主栏里还显示了')
  for (const x of ['diaries', 'workflows']) assert.ok(!k.includes(x), x + ' 默认关着还显示了')
  assert.deepEqual(searchSettings('动态', 'zh').filter((h) => h.key === 'feed'), [])
  savePinned(['chat', 'goals'])
  k = keys()
  assert.ok(k.includes('feed') && !k.includes('goals') && k.includes('artifacts'))
  assert.deepEqual(searchSettings('动态', 'zh').map((h) => h.key).filter((x) => x === 'feed'), ['feed'])
  savePinned(['chat', 'feed', 'goals'])
  assert.ok(!keys().includes('feed'), '放回主栏后这一行应消失')
  resetPinned()
})

test('从设置打开的功能页套设置分栏：日记和它的详情、工作流和运行页算；别的页、从主栏进不算', () => {
  openFromSettings('diaries')
  assert.equal(settingsOwned('diaries'), 'diaries')
  assert.equal(settingsOwned('goals'), null)
  openFromSettings('workflows')
  assert.equal(settingsOwned('workflow_run'), 'workflows')
  openNav('workflows')
  assert.equal(settingsOwned('workflows'), null)
})
