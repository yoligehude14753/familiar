// 干什么：统一导航原语（lib/router.ts）——buildHash / parseHash 往返（含中文与空格编码）、push / replace 的 __familiarIdx 变化、
// canGoBack 的同会话边界、back 的 history / 兜底两条路径、LeaveGuard 拦截、popstate + hashchange 去重、defaultBack 全部分支、node 里 import 不炸。
// 怎么跑（web/ 下）：npx rolldown test/router.test.ts --file /tmp/router.test.mjs --platform node && node --test /tmp/router.test.mjs
// 需要：web/node_modules；不碰 DOM：history / location / sessionStorage / 事件目标全是假对象（EventTarget 用 node 自带的）。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { buildHash, createRouter, defaultBack, onRouteChange, parseHash, routeKey, router, ROUTER_SESSION_KEY } from '../src/lib/router'
import type { RouteLocation, RouterDeps } from '../src/lib/router'

type Call = { kind: 'push' | 'replace' | 'back'; state?: Record<string, unknown>; url?: string }

/** 假宿主：一条真实语义的历史栈（push 截断前进分支、back 退一条并派发 popstate + hashchange），记录每次调用 */
function fakeNav(hash = '#/chat') {
  const calls: Call[] = []
  let entries: { state: unknown; url: string }[] = [{ state: null, url: hash }]
  let at = 0
  const target = new EventTarget()
  const store = new Map<string, string>()
  const fire = () => {
    target.dispatchEvent(new Event('popstate'))
    target.dispatchEvent(new Event('hashchange'))
  }
  const history = {
    get state(): unknown { return entries[at].state },
    pushState(state: unknown, _title: string, url?: string | null) {
      calls.push({ kind: 'push', state: state as Record<string, unknown>, url: url ?? undefined })
      entries = entries.slice(0, at + 1)
      entries.push({ state, url: url ?? entries[at].url })
      at = entries.length - 1
    },
    replaceState(state: unknown, _title: string, url?: string | null) {
      calls.push({ kind: 'replace', state: state as Record<string, unknown>, url: url ?? undefined })
      entries[at] = { state, url: url ?? entries[at].url }
    },
    back() {
      calls.push({ kind: 'back' })
      if (at > 0) { at -= 1; fire() }
    },
    go(delta: number) {
      calls.push({ kind: 'back' })
      const next = Math.min(entries.length - 1, Math.max(0, at + delta))
      if (next !== at) { at = next; fire() }
    },
  }
  const location = { get hash(): string { return entries[at].url } }
  const sessionStorage = {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => { store.set(k, v) },
  }
  const deps: RouterDeps = { history, location, sessionStorage, events: target }
  return {
    deps, calls, store,
    /** 当前地址 / 当前 state / 历史条数 / 位置 */
    get url() { return entries[at].url },
    get state() { return entries[at].state as Record<string, unknown> },
    get count() { return entries.length },
    get at() { return at },
    /** 地址栏直接改 hash 会新建一条空 state 的记录。 */
    setHash(url: string) {
      entries = entries.slice(0, at + 1)
      entries.push({ state: null, url })
      at += 1
      fire()
    },
    /** 模拟外部跳转：换掉当前条目的地址（不经过 history API），再按浏览器顺序派发两路事件 */
    external(next: string) {
      entries[at] = { state: entries[at].state, url: next }
      fire()
    },
  }
}

test('buildHash / parseHash 往返：中文、空格、& 都还原；undefined 不写进地址', () => {
  assert.equal(buildHash({ page: 'settings', q: { p: 'advanced' } }), '#/settings?p=advanced')
  assert.equal(buildHash({ page: 'settings' }), '#/settings')
  assert.equal(buildHash({ page: 'chat', q: { a: undefined, b: '1' } }), '#/chat?b=1')
  assert.deepEqual(parseHash('#/settings?p=advanced'), { page: 'settings', q: { p: 'advanced' } })
  assert.deepEqual(parseHash(''), { page: 'chat', q: {} })
  assert.deepEqual(parseHash('#/'), { page: 'chat', q: {} })
  assert.deepEqual(parseHash('goals'), { page: 'goals', q: {} })
  // 中文参数按 URLSearchParams 编码（空格 -> '+'），parseHash 还原成原值：往返无损耗
  const cn: RouteLocation = { page: 'workflow_run', q: { r: '运行 1', note: '中文 & 空格', 'x-y': '值' } }
  const h = buildHash(cn)
  assert.equal(h, '#/workflow_run?r=%E8%BF%90%E8%A1%8C+1&note=%E4%B8%AD%E6%96%87+%26+%E7%A9%BA%E6%A0%BC&x-y=%E5%80%BC')
  assert.deepEqual(parseHash(h), cn)
  // 身份键：参数顺序无关、编码方式无关（同一位置同一个键，通知才能去重）
  assert.equal(routeKey(parseHash(h)), routeKey(cn))
  assert.equal(routeKey({ page: 'settings', q: { b: '2', a: '1' } }), routeKey({ page: 'settings', q: { a: '1', b: '2' } }))
  assert.equal(routeKey({ page: 'settings', q: { s: '中 文' } }), routeKey(parseHash('#/settings?s=%E4%B8%AD+%E6%96%87')))
  assert.equal(routeKey({ page: 'chat', q: {} }), 'chat')
})

test('加入链接被擦除时路由已指向聊天，冷启动和热启动均不把载荷当页名', () => {
  const link = '#join=mock_payload-123=='
  const initial = createRouter(fakeNav(link).deps)
  assert.deepEqual(initial.getLocation(), { page: 'chat', q: {} })
  const nav = fakeNav('#/settings?p=devices')
  const r = createRouter(nav.deps)
  nav.setHash(link)
  nav.deps.history.replaceState(null, '', '')
  assert.equal(routeKey(r.getLocation()), 'chat')
  assert.deepEqual(parseHash('#/search?q=join%3Ddemo'), { page: 'search', q: { q: 'join=demo' } })
  assert.equal(parseHash('#/join').page, 'join')
})

test('初始化：replaceState 打本会话 session + idx=0；push 加一层、replace 不动；同一位置重复 push 不留死记录', () => {
  const nav = fakeNav('#/chat')
  const r = createRouter(nav.deps)
  assert.equal(nav.calls[0].kind, 'replace')
  assert.equal(nav.state.__familiarIdx, 0)
  assert.equal(typeof nav.state.__familiarSessionId, 'string')
  assert.equal(nav.store.get(ROUTER_SESSION_KEY), nav.state.__familiarSessionId) // 写进 sessionStorage，刷新还能认回来
  assert.equal(r.canGoBack(), false)

  r.push('settings')
  assert.equal(nav.state.__familiarIdx, 1)
  assert.equal(nav.url, '#/settings')
  assert.equal(r.canGoBack(), true)

  r.push('settings', { p: 'model' })
  assert.equal(nav.state.__familiarIdx, 2)
  assert.equal(nav.url, '#/settings?p=model')

  // replace 保持深度：重定向 / 展开态同步不多出一层历史
  r.replace('settings', { p: 'data-controls' })
  assert.equal(nav.state.__familiarIdx, 2)
  assert.equal(nav.url, '#/settings?p=data-controls')
  assert.equal(nav.count, 3) // chat + settings + settings?p=model
  assert.equal(nav.calls.filter((c) => c.kind === 'push').length, 2)

  // 同一地址再 push：什么都不做（否则返回键要白按一次）
  r.push('settings', { p: 'data-controls' })
  assert.equal(nav.count, 3)
  assert.equal(nav.calls.filter((c) => c.kind === 'push').length, 2)
  r.destroy()
})

test('初始化：刷新回来时同会话 state 里的 idx 沿用（浏览器返回键一层层还能退回来源页）', () => {
  const nav = fakeNav('#/settings?p=model')
  nav.deps.history.replaceState({ __familiarSessionId: 'kept', __familiarIdx: 3 }, '', '#/settings?p=model')
  nav.store.set(ROUTER_SESSION_KEY, 'kept')
  const r = createRouter(nav.deps)
  assert.equal(nav.state.__familiarIdx, 3)
  assert.equal(nav.state.__familiarSessionId, 'kept')
  assert.equal(r.canGoBack(), true)
  // 另一个会话写进来的 state（外部网页 / 另一个标签页 / 旧版本）：当新入口，idx 从 0 起
  const nav2 = fakeNav('#/chat')
  nav2.deps.history.replaceState({ __familiarSessionId: 'other', __familiarIdx: 5 }, '', '#/chat')
  const r2 = createRouter(nav2.deps)
  assert.equal(nav2.state.__familiarIdx, 0)
  assert.notEqual(nav2.state.__familiarSessionId, 'other')
  assert.equal(r2.canGoBack(), false)
  r.destroy(); r2.destroy()
})

test('canGoBack 边界：只认同一个 session 且 idx>0', () => {
  const nav = fakeNav('#/chat')
  const r = createRouter(nav.deps)
  const sid = String(nav.state.__familiarSessionId)
  assert.equal(r.canGoBack(), false) // idx 0
  nav.deps.history.replaceState({ __familiarSessionId: sid, __familiarIdx: 0 }, '', '#/chat')
  assert.equal(r.canGoBack(), false) // 同会话但深度 0
  nav.deps.history.replaceState({ __familiarSessionId: 'session-b', __familiarIdx: 3 }, '', '#/chat')
  assert.equal(r.canGoBack(), false) // 别的会话：按返回键会跳出站点
  nav.deps.history.replaceState(null, '', '#/chat')
  assert.equal(r.canGoBack(), false) // 没有 state（外部网页进来）
  nav.deps.history.replaceState({ __familiarIdx: 2 }, '', '#/chat')
  assert.equal(r.canGoBack(), false) // 有 idx 没 session
  r.push('goals')
  assert.equal(r.canGoBack(), true) // 深度从 0 重新数起
  r.destroy()
})

test('back：有来源历史走 history.back()，浏览器事件回来后再通知一次', () => {
  const nav = fakeNav('#/chat')
  const r = createRouter(nav.deps)
  const keys: string[] = []
  const off = onRouteChange((prev, next) => keys.push(`${prev} -> ${next}`))
  r.push('settings')
  r.push('settings', { p: 'model' })
  assert.deepEqual(keys, ['chat -> settings', 'settings -> settings?p=model'])

  r.back({ page: 'chat' })
  assert.deepEqual(nav.calls.at(-1), { kind: 'back' })
  assert.equal(nav.at, 1)
  assert.equal(r.getLocation().page, 'settings')
  assert.equal(r.getLocation().q?.p, undefined)
  assert.deepEqual(keys.at(-1), 'settings?p=model -> settings')

  r.back({ page: 'chat' })
  assert.equal(r.getLocation().page, 'chat')
  assert.equal(r.canGoBack(), false)
  off(); r.destroy()
})

test('back：没有来源历史（书签 / 新标签直达）兜底 replace(fallback)，不调 history.back、不留空栈', () => {
  const nav = fakeNav('#/settings?p=developer')
  const r = createRouter(nav.deps)
  assert.equal(r.canGoBack(), false)
  const before = nav.calls.length
  r.back({ page: 'settings', q: { p: 'about' } })
  const after = nav.calls.slice(before)
  assert.deepEqual(after.map((c) => c.kind), ['replace'])
  assert.equal(nav.url, '#/settings?p=about')
  assert.equal(nav.state.__familiarIdx, 0) // 兜底不加深历史
  assert.equal(r.getLocation().q?.p, 'about')
  assert.equal(nav.count, 1)
  r.destroy()
})

test('back：任一 LeaveGuard 返回 false 就中止（history.back 与兜底 replace 都不发生）；退订后不再拦；守卫抛错按放行', () => {
  const nav = fakeNav('#/chat')
  const r = createRouter(nav.deps)
  r.push('memory')
  let dirty = true
  const hit: string[] = []
  const off1 = r.registerLeaveGuard(() => { hit.push('a'); return true })
  const off2 = r.registerLeaveGuard(() => { hit.push('b'); return !dirty })

  const n = nav.calls.length
  r.back({ page: 'chat' })
  assert.deepEqual(hit, ['a', 'b'])
  assert.equal(nav.calls.length, n) // 什么都没发生
  assert.equal(r.getLocation().page, 'memory')

  dirty = false
  r.back({ page: 'chat' })
  assert.equal(nav.calls.at(-1)!.kind, 'back')
  assert.equal(r.getLocation().page, 'chat')

  // 退订后不再参与
  off1(); off2()
  hit.length = 0
  dirty = true
  r.push('memory')
  r.back({ page: 'chat' })
  assert.deepEqual(hit, [])
  assert.equal(r.getLocation().page, 'chat')

  // 守卫自己抛错：按放行处理，一个坏守卫不能把返回键永久锁死
  const off3 = r.registerLeaveGuard(() => { throw new Error('boom') })
  r.push('memory')
  r.push('goals')
  r.back({ page: 'chat' })
  assert.equal(nav.calls.at(-1)!.kind, 'back')
  assert.equal(r.getLocation().page, 'memory')
  off3(); r.destroy()
})

test('记忆编辑中离开：设置目录和侧栏导航在写历史前拦截，确认后仅重试选中的目标', () => {
  const nav = fakeNav('#/memory?f=user')
  const r = createRouter(nav.deps)
  const retries: Array<() => void> = []
  let notified = 0
  r.subscribe(() => { notified += 1 })
  const off = r.registerLeaveGuard((retry) => { retries.push(retry); return false })
  r.push('memory', { f: 'user' })
  assert.equal(retries.length, 0)
  r.push('settings', { p: 'model' })
  r.replace('chat', { s: 'side' })
  assert.equal(retries.length, 2)
  assert.equal(nav.url, '#/memory?f=user')
  assert.equal(nav.count, 1)
  assert.equal(r.getLocation().page, 'memory')
  assert.equal(notified, 0)
  off()
  retries[1]()
  assert.equal(nav.url, '#/chat?s=side')
  assert.equal(nav.count, 1)
  assert.equal(notified, 1)
  r.destroy()
})

test('popstate / hashchange 去重：地址没变不通知，同一次返回两路事件只通知一次', () => {
  const nav = fakeNav('#/chat')
  const r = createRouter(nav.deps)
  let n = 0
  const keys: string[] = []
  const offS = r.subscribe(() => { n += 1 })
  const offG = onRouteChange((prev, next) => keys.push(`${prev} -> ${next}`))

  r.push('goals')
  assert.equal(n, 1)
  n = 0
  keys.length = 0

  nav.deps.events!.dispatchEvent(new Event('popstate'))
  assert.equal(n, 0) // 地址没变：不通知

  nav.external('#/feed') // 浏览器后退 / 侧滑到另一条历史：popstate 后紧接 hashchange
  nav.deps.events!.dispatchEvent(new Event('popstate'))
  nav.deps.events!.dispatchEvent(new Event('hashchange'))
  assert.equal(n, 1)
  assert.deepEqual(keys, ['goals -> feed'])
  assert.equal(r.getLocation().page, 'feed')

  // getSnapshot 引用稳定：路由不变时返回同一个对象
  assert.equal(r.getLocation(), r.getLocation())

  r.destroy()
  nav.external('#/memory')
  assert.equal(n, 1) // 销毁后不再监听
  offS(); offG()
})

test('push / replace 补发一次 hashchange：迁移期老代码的 window 监听照常收到，订阅者仍只通知一次', () => {
  const nav = fakeNav('#/chat')
  const r = createRouter(nav.deps)
  let legacy = 0
  nav.deps.events!.addEventListener('hashchange', () => { legacy += 1 })
  let n = 0
  const off = r.subscribe(() => { n += 1 })
  r.push('feed')
  assert.equal(legacy, 1) // 不然 searchNav / artifactNav / GoalDetail 这些老监听在迁移期就聋了
  assert.equal(n, 1) // 自己收到这一发后按 routeKey 去重
  r.replace('feed', { p: 'x' })
  assert.equal(legacy, 2)
  assert.equal(n, 2)
  r.push('feed', { p: 'x' }) // 同一位置：不压栈、也不派发
  assert.equal(legacy, 2)
  assert.equal(n, 2)
  off(); r.destroy()
})

test('defaultBack：settings 嵌套 / admin feature|experiments / admin advanced / workflow_run / 一级页回 chat', () => {
  const d = (page: string, q?: Record<string, string | undefined>) => defaultBack({ page, q })
  // settings 子页
  assert.deepEqual(d('settings', { p: 'developer' }), { page: 'settings', q: { p: 'about' } })
  assert.deepEqual(d('settings', { p: 'import-memory' }), { page: 'settings', q: { p: 'data-controls' } })
  assert.deepEqual(d('settings', { p: 'legal' }), { page: 'settings', q: { p: 'data-controls' } })
  assert.deepEqual(d('settings', { p: 'model' }), { page: 'settings' })
  assert.deepEqual(d('settings', { p: 'skills' }), { page: 'settings' })
  assert.deepEqual(d('settings', { p: '不存在' }), { page: 'settings' }) // 未知 ?p= 的 NotFound 页也有返回键
  assert.deepEqual(d('settings'), { page: 'chat' }) // 设置根页是一级页
  assert.deepEqual(d('settings', { p: '' }), { page: 'chat' })
  // admin：详情页回展开态的高级区，高级区回设置，管理页本身回 chat
  assert.deepEqual(d('admin', { p: 'feature', id: 'skills' }), { page: 'admin', q: { p: 'advanced' } })
  assert.deepEqual(d('admin', { p: 'experiments' }), { page: 'admin', q: { p: 'advanced' } })
  assert.deepEqual(d('admin', { p: 'advanced' }), { page: 'settings' })
  assert.deepEqual(d('admin'), { page: 'chat' })
  assert.deepEqual(d('admin', { p: 'whatever' }), { page: 'chat' })
  // 运行详情挂在工作流页下
  assert.deepEqual(d('workflow_run', { r: 'run-1' }), { page: 'workflows' })
  assert.deepEqual(d('workflow_run'), { page: 'workflows' })
  assert.deepEqual(d('goals', { v: 'discovery' }), { page: 'goals' })
  assert.deepEqual(d('settings', { p: 'devices', d: 'phone' }), { page: 'settings', q: { p: 'devices' } })
  assert.deepEqual(d('settings', { p: 'model', s: 'new' }), { page: 'settings', q: { p: 'model' } })
  assert.deepEqual(d('diaries', { d: 'entry-1' }), { page: 'diaries' })
  // 一级页（含 chat 自己）
  assert.deepEqual(d('chat'), { page: 'chat' })
  assert.deepEqual(d('goals'), { page: 'chat' })
  assert.deepEqual(d('memory'), { page: 'chat' })
  assert.deepEqual(d('workflows'), { page: 'chat' })
  // 兜底树严格向上：defaultBack 的结果再走一次不会回到自己（防返回死循环）
  for (const loc of [{ page: 'settings', q: { p: 'developer' } }, { page: 'admin', q: { p: 'feature' } }, { page: 'workflow_run' }, { page: 'goals' }]) {
    assert.notEqual(routeKey(defaultBack(defaultBack(loc))), routeKey(loc))
  }
})

test('浏览器后退遇到脏记忆编辑时恢复当前地址，确认后再后退', () => {
  const nav = fakeNav('#/memory?f=user')
  const r = createRouter(nav.deps)
  r.push('memory', { f: 'user', edit: '1' })
  let retry: (() => void) | undefined
  const off = r.registerLeaveGuard((again) => { retry = again; return false })
  nav.deps.history.go(-1)
  assert.equal(nav.url, '#/memory?f=user&edit=1')
  assert.equal(r.getLocation().q?.edit, '1')
  assert.ok(retry)
  off(); retry!()
  assert.equal(nav.url, '#/memory?f=user')
  assert.equal(r.getLocation().q?.edit, undefined)
  r.destroy()
})

test('地址栏进记忆页再编辑：拒绝后退不越过原记录，确认后前进后退仍到原页', () => {
  const nav = fakeNav('#/feed')
  const r = createRouter(nav.deps)
  nav.setHash('#/memory')
  assert.equal(nav.state.__familiarIdx, 1)
  r.push('memory', { f: 'user' })
  assert.equal(nav.state.__familiarIdx, 2)
  const retries: Array<() => void> = []
  const off = r.registerLeaveGuard((retry) => { retries.push(retry); return false })
  const routes: string[] = []
  r.subscribe(() => routes.push(buildHash(r.getLocation())))
  nav.deps.history.back()
  assert.equal(nav.url, '#/memory?f=user')
  assert.equal(nav.at, 2)
  assert.equal(retries.length, 1)
  assert.deepEqual(routes, [])
  nav.deps.history.back()
  assert.equal(retries.length, 2)
  off()
  retries[1]()
  assert.equal(nav.url, '#/memory')
  nav.deps.history.go(1)
  nav.deps.history.go(-2)
  assert.deepEqual(routes, ['#/memory', '#/memory?f=user', '#/feed'])
  assert.equal(nav.count, 3)
  r.destroy()
})

test('编辑中直接换 hash 或浏览器前进被拒时，原地址与草稿页一致，重试只前进一条', () => {
  const nav = fakeNav('#/memory?f=user')
  const r = createRouter(nav.deps)
  const retries: Array<() => void> = []
  const off = r.registerLeaveGuard((retry) => { retries.push(retry); return false })
  nav.setHash('#/goals')
  assert.equal(nav.at, 0)
  assert.equal(nav.url, buildHash(r.getLocation()))
  nav.deps.history.go(1)
  assert.equal(nav.at, 0)
  assert.equal(retries.length, 2)
  off()
  retries[1]()
  assert.equal(nav.url, '#/goals')
  assert.equal(nav.state.__familiarIdx, 1)
  assert.equal(nav.count, 2)
  r.destroy()
})

test('node 里 import 不炸：浏览器单例退化成内存历史栈（模块顶层不碰 window / document）', () => {
  assert.equal(typeof window, 'undefined') // 本文件没 import env-stub：确实是没有 DOM 的环境
  assert.equal(typeof router.push, 'function')
  assert.equal(router.getLocation().page, 'chat')
  router.push('settings', { p: 'about' })
  assert.equal(router.getLocation().q?.p, 'about')
  assert.equal(router.canGoBack(), true)
  router.back({ page: 'chat' })
  assert.equal(router.getLocation().page, 'chat')
  assert.equal(buildHash(router.getLocation()), '#/chat')
})
