// 干什么：把浮层生命周期接到唯一 LayerManager 上的 React 绑定（契约 §2）。`useLayer(open, opts)` 在 open 期间把层压进全局栈并返回分配到的 zIndex（浮层根节点写 style={{ zIndex }}），
// 回调用 ref 持有最新值，组件重渲染不会导致出栈/入栈而打乱栈顶顺序；`useEscapeConsumer` 给局部编辑态（ApprovalCard 正文编辑、Memory 编辑器）抢在浮层栈之前消费 Esc。
// 浏览器里模块加载时订阅 router 的路由切换并转给 layerManager（node / SSR 跳过，没有路由切换也没有 DOM）。
// 依赖：`./router` 的 `onRouteChange`（契约 §3，由并行任务提供）。
// 怎么跑（web/ 下）：被页面组件 import；逻辑单测见 test/layerManager.test.ts（本文件是 hook，node 单测只验它能被 import，不验渲染）。

import { useEffect, useId, useLayoutEffect, useReducer, useRef } from 'react'
import type { CloseReason, LayerKind, RoutePolicy } from './layerManager'
import { layerManager } from './layerManager'
import { onRouteChange } from './router'

/** useLayer 的入参：除 id 外的全部 LayerRegistration 字段；id 不给就用 React useId 生成（跨渲染稳定） */
export interface UseLayerOptions {
  kind: LayerKind
  id?: string
  routePolicy?: RoutePolicy
  closeOnEsc?: boolean
  beforeClose?: (reason: CloseReason) => boolean
  onClose: (reason: CloseReason) => void
}

// node / SSR 下没有 layout 阶段，退回 useEffect（否则 React 会告警）；浏览器里用 layout 阶段：栈一变就在绘制前把 zIndex 对齐，不会闪一帧压在别的层下面
const useIsoLayoutEffect = typeof window !== 'undefined' ? useLayoutEffect : useEffect

/** 注册浮层并返回 zIndex；open=false 时不入栈、返回 0 */
export function useLayer(open: boolean, opts: UseLayerOptions): number {
  const autoId = useId()
  const id = opts.id ?? `layer:${autoId}`
  // 引用稳定性（spec §2.3）：最新回调只写 ref，注册 effect 只依赖 open / id，重渲染不会打乱栈顶顺序
  const latest = useRef(opts)
  latest.current = opts
  // 栈序一变（自己入栈 / 下层关掉 / 路由关层）就重算：zIndex 永远由当前栈推导，不缓存成可能过期的 state
  const [, bump] = useReducer((n: number) => n + 1, 0)
  useIsoLayoutEffect(() => layerManager.subscribe(bump), [])

  useIsoLayoutEffect(() => {
    if (!open) return
    return layerManager.register({
      id,
      kind: latest.current.kind,
      routePolicy: latest.current.routePolicy,
      closeOnEsc: latest.current.closeOnEsc,
      beforeClose: (reason) => latest.current.beforeClose ? latest.current.beforeClose(reason) : true,
      onClose: (reason) => latest.current.onClose(reason),
    })
  }, [open, id])

  return open ? layerManager.getZIndex(id) : 0
}

/** 局部编辑态消费 Esc（P1）：active 期间注册，handler 返回 true 表示这次 Esc 到此为止，不关外层浮层 */
export function useEscapeConsumer(active: boolean, handle: (e: KeyboardEvent) => boolean): void {
  const autoId = useId()
  const latest = useRef(handle)
  latest.current = handle

  useEffect(() => {
    if (!active) return
    return layerManager.registerEscapeConsumer({
      id: `esc:${autoId}`,
      handleEscape: (e) => latest.current(e),
    })
  }, [active, autoId])
}

// 路由联动（spec §2.3）：切页后由 LayerManager 自顶向下关掉 close-on-route 的层，persist 的保留。node 里没有路由可切，跳过。
if (typeof window !== 'undefined') {
  onRouteChange((prevKey, nextKey) => { layerManager.notifyRouteChange(prevKey, nextKey) })
}
