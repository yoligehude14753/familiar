// 侧栏选项卡「点击还是拖动排序」的判定（不碰 DOM，Sidebar.tsx 用）。
// 鼠标：按住满 HOLD_MS 且离按下点 DRAG_PX 以上才算拖动；瞬时点击（按下立刻松开）无论中间收到什么移动事件都只是点击。
// 触屏：长按后由 Sidebar 的计时器开始拖动；没长按就滑走不是排序。
// 松开不只认 pointerup：WKWebView 里瞬时点击的松开可能只以 mouseup / 不带按键的 pointermove 到达，这里把「鼠标键已不在按下状态」也当作结束。

export const DRAG_PX = 6
export const HOLD_MS = 120

export type Press = { page: string; id: number; x: number; y: number; t: number; mouse: boolean; on: boolean }
export type Move = { pointerId: number; clientX: number; clientY: number; buttons: number; timeStamp: number }

export function press(page: string, e: { pointerId: number; clientX: number; clientY: number; timeStamp: number; pointerType: string }): Press {
  return { page, id: e.pointerId, x: e.clientX, y: e.clientY, t: e.timeStamp, mouse: e.pointerType === 'mouse', on: false }
}

/** 一次移动之后：'ignore' 仍按点击算 / 'end' 这次按压已结束（不是拖动）/ 'drag' 开始或继续拖动 */
export function dragStep(s: Press, e: Move): 'ignore' | 'end' | 'drag' {
  if (e.pointerId !== s.id) return 'ignore'
  if (s.mouse && !(e.buttons & 1)) return 'end' // 键已松开，松开事件没到
  if (s.on) return 'drag'
  if (Math.hypot(e.clientX - s.x, e.clientY - s.y) < DRAG_PX) return 'ignore'
  if (!s.mouse) return 'end' // 触屏没长按就滑走
  return e.timeStamp - s.t >= HOLD_MS ? 'drag' : 'ignore'
}
