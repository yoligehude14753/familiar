// 干什么：layerManager（唯一浮层栈 + 唯一 Esc 分发器，spec §2 / 契约 §1）的单测。覆盖 F-02（Esc 一次关两层）/ F-03（关错层）/ F-08（切页层残留）+ IME 盲区 + zIndex 与逻辑栈序一致。
//   1) 单层 Esc 关一次、两层只关栈顶；2) window 上只挂一个 capture 监听，旧的组件级监听被 stopImmediatePropagation 挡住，一次 Esc 只关一层；
//   3) beforeClose 返回 false 时不关但仍算消费；4) isComposing / keyCode 229 不关层；5) notifyRouteChange 关 close-on-route、保留 persist；6) zIndex 递增与重排。
// 怎么跑（web/ 下）：npx rolldown test/layerManager.test.ts --file /tmp/layerManager.test.mjs --platform node && node --test --test-force-exit /tmp/layerManager.test.mjs
// 怎么跑（一条命令）：bash test/run_all.sh layerManager
// 需要：web/node_modules；纯逻辑 + 假事件对象，不依赖 DOM（**故意不 import env-stub**：node 里必须没有 window，靠测试自己给假 window 验「只装一个监听」）。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { BASE_Z_INDEX, createLayerManager, layerManager } from '../src/lib/layerManager'

/** 假 keydown：只有 dispatchEscape 会读的字段，preventDefault / stopImmediatePropagation 计数 */
const escKey = (o: { key?: string; isComposing?: boolean; keyCode?: number } = {}) => {
  const hits = { prevented: 0, stopped: 0 }
  const e = {
    key: o.key ?? 'Escape',
    isComposing: o.isComposing ?? false,
    keyCode: o.keyCode ?? 27,
    preventDefault: () => { hits.prevented++ },
    stopImmediatePropagation: () => { hits.stopped++ },
  }
  return { e, hits }
}
const press = (m: ReturnType<typeof createLayerManager>, o?: { key?: string; isComposing?: boolean; keyCode?: number }) => {
  const k = escKey(o)
  const handled = m.dispatchEscape(k.e as unknown as KeyboardEvent)
  return { handled, hits: k.hits }
}

test('单层：一次 Esc 关一次；栈空了就交回页面返回（不 preventDefault）', () => {
  const m = createLayerManager()
  const closed: string[] = []
  m.register({ id: 'help', kind: 'dialog', onClose: (r) => { closed.push(`${r}`) } })

  const first = press(m)
  assert.equal(first.handled, true)
  assert.deepEqual(closed, ['esc'], 'Esc 得用 esc 原因关一层')
  assert.equal(first.hits.prevented, 1)
  assert.equal(first.hits.stopped, 1, '必须 stopImmediatePropagation，旧监听器才不会再关一层')
  assert.equal(m.hasOpenLayers(), false)

  const second = press(m)
  assert.equal(second.handled, false, '没层了要返回 false，交给页面 back')
  assert.equal(second.hits.prevented, 0)
  assert.deepEqual(closed, ['esc'], '第二次 Esc 不能再触发 onClose')
})

test('两层：一次 Esc 只关栈顶，下层留到下一次', () => {
  const m = createLayerManager()
  const closed: string[] = []
  m.register({ id: 'help', kind: 'dialog', onClose: () => { closed.push('help') } })
  m.register({ id: 'zoom', kind: 'viewer', onClose: () => { closed.push('zoom') } })

  press(m)
  assert.deepEqual(closed, ['zoom'], 'T-LYR-01：手机放大在上，先关放大')
  assert.deepEqual(m.getStackSnapshot().map((s) => s.id), ['help'], '帮助 Dialog 还在栈里')

  press(m)
  assert.deepEqual(closed, ['zoom', 'help'])
  assert.equal(m.hasOpenLayers(), false)
})

test('IME：isComposing 或 keyCode 229 时一次 Esc 都不关（不消费，也不拦页面）', () => {
  const m = createLayerManager()
  let n = 0
  m.register({ id: 'help', kind: 'dialog', onClose: () => { n++ } })

  const composing = press(m, { isComposing: true })
  assert.equal(composing.handled, false)
  assert.equal(composing.hits.prevented, 0, '组合输入中连 preventDefault 都不要做')
  assert.equal(composing.hits.stopped, 0)

  // Safari / 旧 WebKit 组合输入只报 keyCode 229，key 仍是 Escape
  const legacyIme = press(m, { keyCode: 229 })
  assert.equal(legacyIme.handled, false)
  assert.equal(legacyIme.hits.prevented, 0)

  assert.equal(n, 0, '输入法取消候选词不能关弹层')
  assert.equal(m.hasOpenLayers(), true)
})

test('beforeClose 返回 false：不关层，但这次 Esc 仍算被消费（不穿透到页面返回）', () => {
  const m = createLayerManager()
  let dirty = true
  let n = 0
  m.register({
    id: 'editor',
    kind: 'dialog',
    beforeClose: (reason) => (reason === 'esc' ? !dirty : true),
    onClose: () => { n++ },
  })

  const blocked = press(m)
  assert.equal(blocked.handled, true, '挡下也得吃键，否则 Esc 会同时触发页面返回')
  assert.equal(blocked.hits.prevented, 1)
  assert.equal(blocked.hits.stopped, 1)
  assert.equal(n, 0)
  assert.equal(m.hasOpenLayers(), true)

  dirty = false
  press(m)
  assert.equal(n, 1, '脏数据确认完再按 Esc 就正常关')
  assert.equal(m.hasOpenLayers(), false)
})

test('closeOnEsc:false 的层只吃 Esc 不关，也不把页面返回放出去', () => {
  const m = createLayerManager()
  let n = 0
  m.register({ id: 'guide', kind: 'panel', closeOnEsc: false, onClose: () => { n++ } })
  const r = press(m)
  assert.equal(r.handled, true)
  assert.equal(n, 0)
  assert.equal(m.hasOpenLayers(), true)
})

test('EscapeConsumer（P1）先于浮层栈：返回 true 就停在编辑态，返回 false 继续关栈顶', () => {
  const m = createLayerManager()
  const order: string[] = []
  m.register({ id: 'dialog', kind: 'dialog', onClose: () => { order.push('dialog') } })

  let editing = true
  const off = m.registerEscapeConsumer({ id: 'card-body', handleEscape: () => { if (!editing) return false; order.push('exit-edit'); return true } })

  assert.equal(press(m).handled, true)
  assert.deepEqual(order, ['exit-edit'], 'T-LYR-04：编辑态先退出编辑，不关外层 Dialog')
  assert.equal(m.hasOpenLayers(), true)

  editing = false
  press(m)
  assert.deepEqual(order, ['exit-edit', 'dialog'], '编辑态退出后，Esc 才轮到浮层栈顶')
  off()
})

test('多个 EscapeConsumer 逆序：后注册的先有消费机会，注销后不再参与', () => {
  const m = createLayerManager()
  const order: string[] = []
  const offOuter = m.registerEscapeConsumer({ id: 'outer', handleEscape: () => { order.push('outer'); return true } })
  m.registerEscapeConsumer({ id: 'inner', handleEscape: () => { order.push('inner'); return true } })

  press(m)
  assert.deepEqual(order, ['inner'], '内层（后注册）拿第一次')

  offOuter()
  press(m) // inner 还在
  assert.deepEqual(order, ['inner', 'inner'])
  assert.equal(m.hasOpenLayers(), false)
})

test('notifyRouteChange：自顶向下关 close-on-route，persist 的自愿留着；同 key 不动', () => {
  const m = createLayerManager()
  const closed: string[] = []
  m.register({ id: 'help', kind: 'dialog', onClose: (r) => { closed.push(`help:${r}`) } })
  // 强制登录审批 / 全局错误弹窗：切页必须保留（调用处须注释原因）
  m.register({ id: 'login-approval', kind: 'dialog', routePolicy: 'persist', onClose: (r) => { closed.push(`login:${r}`) } })
  m.register({ id: 'viewer', kind: 'viewer', onClose: (r) => { closed.push(`viewer:${r}`) } })

  m.notifyRouteChange('chat', 'chat')
  assert.deepEqual(closed, [], '同一个 key 不算切页')

  m.notifyRouteChange('chat', 'goals')
  assert.deepEqual(closed, ['viewer:route-change', 'help:route-change'], 'T-LYR-03：自顶向下关，persist 不关')
  assert.deepEqual(m.getStackSnapshot().map((s) => s.id), ['login-approval'])
  assert.equal(m.getZIndex('login-approval'), BASE_Z_INDEX, '关层后 zIndex 要重算')
})

test('zIndex：按栈序 1000 + index*10 递增，同 id 重注册移到栈顶，注销后重算', () => {
  const m = createLayerManager()
  m.register({ id: 'a', kind: 'dialog', onClose: () => {} })
  const offB = m.register({ id: 'b', kind: 'menu', onClose: () => {} })
  m.register({ id: 'c', kind: 'popover', onClose: () => {} })

  assert.equal(m.getZIndex('a'), 1000)
  assert.equal(m.getZIndex('b'), 1010)
  assert.equal(m.getZIndex('c'), 1020)
  assert.equal(m.getZIndex('nope'), 0, '没入栈返回 0')

  // 同 id 再打开 = 移到栈顶并重算（不做特判就会「逻辑在栈顶、视觉被压在下面」）
  m.register({ id: 'a', kind: 'dialog', onClose: () => {} })
  assert.deepEqual(m.getStackSnapshot().map((s) => s.id), ['b', 'c', 'a'])
  assert.equal(m.getZIndex('a'), 1020)
  assert.equal(m.getZIndex('b'), 1000)
  assert.equal(m.getZIndex('c'), 1010)
  assert.equal(m.getStackSnapshot().length, 3, '同 id 不能重复入栈')

  offB()
  assert.deepEqual(m.getStackSnapshot().map((s) => s.id), ['c', 'a'])
  assert.equal(m.getZIndex('c'), 1000)
  assert.equal(m.getZIndex('a'), 1010)
  offB()
  assert.equal(m.getStackSnapshot().length, 2, '注销函数重复调用不能误删其它层')
})

test('getStackSnapshot 返回副本：改返回值不影响内部栈', () => {
  const m = createLayerManager()
  m.register({ id: 'a', kind: 'dialog', onClose: () => {} })
  const snap = m.getStackSnapshot() as Array<{ id: string; kind: string; zIndex: number }>
  snap[0].id = 'hacked'
  snap.push({ id: 'ghost', kind: 'dialog', zIndex: 1 })
  assert.deepEqual(m.getStackSnapshot().map((s) => s.id), ['a'])
  assert.equal(m.hasOpenLayers(), true)
})

test('baseZ 可注入：单测 / 嵌入式宿主用别的基线，步长仍是 10', () => {
  const m = createLayerManager({ baseZ: 5000 })
  m.register({ id: 'a', kind: 'dialog', onClose: () => {} })
  m.register({ id: 'b', kind: 'dialog', onClose: () => {} })
  assert.equal(m.getZIndex('a'), 5000)
  assert.equal(m.getZIndex('b'), 5010)
})

test('非 Esc 的键不参与：单例监听器把全部 keydown 都丢进来，别的键必须原样放行', () => {
  const m = createLayerManager()
  let n = 0
  m.register({ id: 'a', kind: 'dialog', onClose: () => { n++ } })
  const r = press(m, { key: 'a', keyCode: 65 })
  assert.equal(r.handled, false)
  assert.equal(r.hits.prevented, 0)
  assert.equal(n, 0)
})

test('subscribe：入栈 / 注销 / 路由关层都通知（useLayer 靠它把 zIndex 重新对齐）', () => {
  const m = createLayerManager()
  let calls = 0
  const offSub = m.subscribe(() => { calls++ })
  const offA = m.register({ id: 'a', kind: 'dialog', onClose: () => {} })
  assert.equal(calls, 1, '入栈通知一次')
  offA()
  assert.equal(calls, 2, '注销通知一次')
  m.register({ id: 'b', kind: 'dialog', onClose: () => {} })
  m.notifyRouteChange('chat', 'goals')
  assert.equal(calls, 4, '入栈 + 路由关层各一次')
  offSub()
  m.register({ id: 'c', kind: 'dialog', onClose: () => {} })
  assert.equal(calls, 4, '退订后不再被通知')
})

test('window 上只挂一个 capture 监听器；旧组件级监听被挡，一次 Esc 只关一层（F-02 根因）', () => {
  // 假 window：按 DOM 语义派发——某个监听器 stopImmediatePropagation 之后，后面的监听器不再执行
  const makeWindow = () => {
    const listeners: Array<{ type: string; fn: (e: unknown) => void; capture: boolean }> = []
    return {
      listeners,
      addEventListener(type: string, fn: (e: unknown) => void, capture?: boolean) { listeners.push({ type, fn, capture: Boolean(capture) }) },
      removeEventListener(type: string, fn: (e: unknown) => void, capture?: boolean) {
        const i = listeners.findIndex((l) => l.type === type && l.fn === fn && l.capture === Boolean(capture))
        if (i >= 0) listeners.splice(i, 1)
      },
      dispatch(key: string) {
        const seen = { prevented: false, stopped: false, ran: [] as string[] }
        const ev = {
          key,
          isComposing: false,
          keyCode: key === 'Escape' ? 27 : 65,
          preventDefault: () => { seen.prevented = true },
          stopImmediatePropagation: () => { seen.stopped = true },
        }
        for (const l of listeners.slice()) {
          if (l.type !== 'keydown') continue
          l.fn(ev)
          if (seen.stopped) break
        }
        return seen
      },
    }
  }
  const win = makeWindow()
  ;(globalThis as unknown as { window: unknown }).window = win

  const closed: string[] = []
  const offHelp = layerManager.register({ id: 'help-dialog', kind: 'dialog', onClose: () => { closed.push('help') } })
  const offZoom = layerManager.register({ id: 'phone-zoom', kind: 'viewer', onClose: () => { closed.push('zoom') } })

  assert.equal(win.listeners.length, 1, 'LayerManager 全应用只允许一个 window keydown 监听')
  assert.equal(win.listeners[0].type, 'keydown')
  assert.equal(win.listeners[0].capture, true, '必须是 capture 阶段，否则元素级 onKeyDown 先跑')

  // 迁移前遗留写法：组件自己在 window capture 上关层（PhoneCard.tsx:317 / ui.tsx:80 那一套）
  let legacy = 0
  win.addEventListener('keydown', () => { legacy++; closed.push('legacy') }, true)

  const first = win.dispatch('Escape')
  assert.deepEqual(closed, ['zoom'], '一次 Esc 只关栈顶一层')
  assert.equal(legacy, 0, 'stopImmediatePropagation 后旧监听器不再执行（不再互相影响）')
  assert.equal(first.prevented, true)

  win.dispatch('Escape')
  assert.deepEqual(closed, ['zoom', 'help'])

  // 原文案：加第三层后照样只有一个监听器，且一次只关一层
  const offMenu = layerManager.register({ id: 'ctx-menu', kind: 'menu', onClose: () => {} })
  assert.equal(win.listeners.length, 2, '只有 LayerManager 那个 + 测试自己塞的旧监听，再开层不会多挂监听')
  assert.equal(layerManager.hasOpenLayers(), true)

  // 收拾干净，别把单例状态留给后面的用例
  offMenu(); offZoom(); offHelp()
  assert.equal(layerManager.hasOpenLayers(), false)
  delete (globalThis as unknown as { window?: unknown }).window
})
