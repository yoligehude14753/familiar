// 干什么：全应用唯一的浮层栈 + 唯一的 Esc 分发器（spec §2 R1 / 契约 §1）。77 个 Dialog 与 8 个自定义层（drawer / cmdk / phone-zoom / image-viewer / lightbox / panel / menu / popover）
// 全部注册到这一个栈里：一次 Esc 只关栈顶一层（`stopImmediatePropagation` 挡住一切旧监听），zIndex 由栈序推导（1000 + index*10），逻辑栈序 = 视觉层级。
// 纯逻辑不碰 DOM：`createLayerManager` 只建栈不装监听（node 单测直接 import）；浏览器单例 `layerManager` 在第一次 register 时挂唯一的 `window` keydown **capture** 监听。
// 怎么跑（web/ 下）：npx rolldown test/layerManager.test.ts --file /tmp/layerManager.test.mjs --platform node && node --test --test-force-exit /tmp/layerManager.test.mjs

/** 浮层种类：只用于快照与调试，不参与关闭逻辑 */
export type LayerKind = 'dialog' | 'drawer' | 'palette' | 'viewer' | 'lightbox' | 'panel' | 'menu' | 'popover'

/** 关闭原因：透传给 onClose / beforeClose（'esc' 之外的都是程序化关闭） */
export type CloseReason = 'esc' | 'backdrop' | 'route-change' | 'button' | 'programmatic'

/** 路由切换策略：默认 close-on-route；只有强制登录审批 / 全局阻塞弹窗这类跨页持久态才用 persist（须在调用处写明原因） */
export type RoutePolicy = 'close-on-route' | 'persist'

/** 一个浮层的注册参数：id 全应用唯一（useLayer 未显式给时用 React useId 生成） */
export interface LayerRegistration {
  id: string
  kind: LayerKind
  /** 默认 'close-on-route' */
  routePolicy?: RoutePolicy
  /** 默认 true；显式 false 表示这一层只吃 Esc 不关（例如只读引导层） */
  closeOnEsc?: boolean
  /** 返回 false 可阻止关闭（脏数据二次确认）；被阻止时这次 Esc 仍然算被浮层系统消费，不会穿透到页面返回 */
  beforeClose?: (reason: CloseReason) => boolean
  onClose: (reason: CloseReason) => void
}

/** 栈快照的一行（getStackSnapshot 每次返回新对象，外部改不到内部栈） */
export interface LayerSnapshot { id: string; kind: LayerKind; zIndex: number }

/** 局部编辑态（如 ApprovalCard 正文编辑、Memory 编辑器）先于浮层栈消费 Esc：返回 true 表示已消费，不再往上关层 */
export interface EscapeConsumer {
  id: string
  handleEscape: (e: KeyboardEvent) => boolean
}

/** dispatchEscape 只读这几个字段：node 单测传假事件对象即可，不需要真 KeyboardEvent */
export type EscapeKeyEvent = Pick<KeyboardEvent, 'key' | 'isComposing' | 'keyCode' | 'preventDefault' | 'stopImmediatePropagation'>

export interface LayerManagerAPI {
  /** 入栈（同 id 再注册移到栈顶并重算 zIndex）；返回注销函数，重复调用安全 */
  register(layer: LayerRegistration): () => void
  registerEscapeConsumer(consumer: EscapeConsumer): () => void
  hasOpenLayers(): boolean
  getStackSnapshot(): ReadonlyArray<LayerSnapshot>
  /** 未入栈返回 0 */
  getZIndex(id: string): number
  /** 栈变化通知（契约外的扩展，只给 useLayer 刷新 zIndex 用）：入栈 / 注销 / 路由关层都会触发，返回退订函数 */
  subscribe(listener: () => void): () => void
  /** 路由切换完成时由 router 联动调用：自顶向下关掉 routePolicy !== 'persist' 的层 */
  notifyRouteChange(prevRouteKey: string, nextRouteKey: string): void
  /** 一次 Esc 的完整优先级链；返回 true = 本次 Esc 已被浮层系统消费，false = 交给页面返回 */
  dispatchEscape(e: EscapeKeyEvent): boolean
}

/** zIndex 基线与步长：与 spec §2.1 第 4 条一致 */
export const BASE_Z_INDEX = 1000
export const Z_INDEX_STEP = 10

interface LayerEntry {
  id: string
  kind: LayerKind
  routePolicy: RoutePolicy
  closeOnEsc: boolean
  beforeClose?: (reason: CloseReason) => boolean
  onClose: (reason: CloseReason) => void
}

/** IME 组合输入中的 Esc 不能当关层用（中文/日文输入法取消候选词时也会发 Esc） */
const isImeComposing = (e: EscapeKeyEvent): boolean => Boolean(e.isComposing) || e.keyCode === 229

/** 只接 Esc：单例监听器把全部 keydown 都丢进来，这里先挡掉别的键 */
const isEscapeKey = (e: EscapeKeyEvent): boolean => e.key === 'Escape' || e.key === 'Esc' || e.keyCode === 27

/** 建一个独立的浮层栈（单测 / 注入用）；纯逻辑，不装任何 window 监听 */
export function createLayerManager(opts: { baseZ?: number } = {}): LayerManagerAPI {
  const baseZ = opts.baseZ ?? BASE_Z_INDEX
  const stack: LayerEntry[] = []
  const consumers: EscapeConsumer[] = []
  const zOf = (index: number): number => baseZ + index * Z_INDEX_STEP
  // 栈变化通知：zIndex 由栈序推导，下层一动上层的 z 就变，订阅方（useLayer）据此重渲染
  const subs = new Set<() => void>()
  const emit = (): void => { for (const fn of [...subs]) fn() }

  const registerEscapeConsumer = (consumer: EscapeConsumer): (() => void) => {
    const hit = consumers.findIndex((c) => c.id === consumer.id)
    if (hit >= 0) consumers.splice(hit, 1)
    consumers.push(consumer)
    return () => {
      const i = consumers.indexOf(consumer)
      if (i >= 0) consumers.splice(i, 1)
    }
  }

  return {
    register(layer) {
      const entry: LayerEntry = {
        id: layer.id,
        kind: layer.kind,
        routePolicy: layer.routePolicy ?? 'close-on-route',
        closeOnEsc: layer.closeOnEsc !== false,
        beforeClose: layer.beforeClose,
        onClose: layer.onClose,
      }
      // 同 id 重新打开：先摘掉旧的那份，再压到栈顶（顺序即视觉层级）
      const old = stack.findIndex((e) => e.id === layer.id)
      if (old >= 0) stack.splice(old, 1)
      stack.push(entry)
      emit()
      // 按对象身份注销：同 id 被新注册顶替后，旧注册的注销函数不会误删新层
      return () => {
        const i = stack.indexOf(entry)
        if (i < 0) return
        stack.splice(i, 1)
        emit()
      }
    },

    registerEscapeConsumer,

    hasOpenLayers: () => stack.length > 0,

    getStackSnapshot: () => stack.map((e, i) => ({ id: e.id, kind: e.kind, zIndex: zOf(i) })),

    getZIndex(id) {
      const i = stack.findIndex((e) => e.id === id)
      return i < 0 ? 0 : zOf(i)
    },

    subscribe(listener) {
      subs.add(listener)
      return () => { subs.delete(listener) }
    },

    notifyRouteChange(prevRouteKey, nextRouteKey) {
      if (prevRouteKey === nextRouteKey) return
      let changed = false
      // 复制一份再自顶向下关：onClose 里常会 setState → 卸载 → 注销，直接遍历 live 数组会跳元素
      for (const entry of stack.slice().reverse()) {
        if (entry.routePolicy === 'persist') continue
        const i = stack.indexOf(entry)
        if (i >= 0) stack.splice(i, 1)
        entry.onClose('route-change')
        changed = true
      }
      if (changed) emit()
    },

    dispatchEscape(e) {
      const stop = (): true => { e.preventDefault(); e.stopImmediatePropagation(); return true }
      // P0 输入法保护：组合输入中直接放行，不关层也不返回
      if (isImeComposing(e)) return false
      if (!isEscapeKey(e)) return false
      // P1 局部编辑态：后注册的先有机会（逆序），命中即消费
      for (const consumer of consumers.slice().reverse()) {
        if (consumer.handleEscape(e as unknown as KeyboardEvent)) return stop()
      }
      // P2 浮层栈顶：有层就由浮层系统接住这一次 Esc，绝不穿透到页面返回
      const top = stack[stack.length - 1]
      if (!top) return false
      // 先掐断事件再跑业务回调：onClose 里就算抛错，也不能让这次按键溜到别的监听器上再关一层（F-02 回潮）
      stop()
      if (!top.closeOnEsc) return true
      if (top.beforeClose && top.beforeClose('esc') === false) return true
      const i = stack.indexOf(top)
      if (i >= 0) stack.splice(i, 1)
      emit()
      top.onClose('esc')
      return true
    },
  }
}

let installed = false

/** 只在浏览器装一次 capture 监听：capture 阶段跑在一切业务 keydown 之前，且 stopImmediatePropagation 之后它们不会再执行 */
function installGlobalEscListener(): void {
  if (installed) return
  if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return
  installed = true
  window.addEventListener('keydown', (e: KeyboardEvent) => { layerManager.dispatchEscape(e) }, true)
}

const core = createLayerManager()

/** 全应用唯一实例：所有 useLayer 都挂到这里；第一次 register 时装上唯一的 window keydown capture 监听 */
export const layerManager: LayerManagerAPI = {
  ...core,
  register(layer) {
    installGlobalEscListener()
    return core.register(layer)
  },
  // 局部编辑态也可能先于任何浮层出现（例如直接进审批卡编辑态就按 Esc）：注册 consumer 时同样要保证唯一监听器已装上
  registerEscapeConsumer(consumer) {
    installGlobalEscListener()
    return core.registerEscapeConsumer(consumer)
  },
}
