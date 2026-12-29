// 聊天贴底：贴底时内容变高（图片 / 卡片后到、重载或重连后补拉的消息）也跟到底；
// 点「跳到最新」平滑滚动途中的 scroll 事件不算离开底部，用户自己滚（滚轮 / 触摸 / 按键）才算。
// 贴着底时，scroll 事件里的位置没比上次贴底设到的位置更靠上，也不算离开：浏览器先派 scroll 事件、后回调 ResizeObserver，
// 内容在这之间变高（引导页换成聊天时整页消息、审批卡、图片一起到），scroll 事件读到的已是新高度，位置还在旧底部，
// 只看「离底部近不近」会误判成离开，随后 ResizeObserver 不再跟（bugs-0.3.9.3 MC26 / N10）。
// 用户自己往上滚过（离开底部）就不再拉回底部，直到他自己回到底部、点「跳到最新」或发了新消息；整个回复过程（思考前、思考中、步骤、正文）都一样。
// 「发了新消息」按消息 id 只算一次：重渲染（状态行计时、思考增量）不算，否则「正在思考…」那段每秒都被拉回底部（ui-trace 第 3 块）。
// 测试：web/test/stickBottom.test.ts
export const NEAR_PX = 80
export type Box = { scrollHeight: number; scrollTop: number; clientHeight: number }
export const isNear = (b: Box) => b.scrollHeight - b.scrollTop - b.clientHeight < NEAR_PX

// 历史停在短气泡或快捷回复中间时，优先露出整行。不要跨入自动贴底或向上翻页的范围。
export function edgeAdjustment(b: Box, visible: number, height: number, lastTarget = -1) {
  if (visible <= 0 || visible >= height || height > Math.min(72, b.clientHeight - 24)) return 0
  const reveal = Math.ceil(height - visible) + 10
  const hide = -Math.ceil(visible) - 2
  // 用户从刚刚对齐的位置继续小步滑动时，不把他拉回同一个位置。
  const travel = b.scrollTop - lastTarget
  const moves = (delta: number) => lastTarget < 0 || Math.sign(travel) * (travel + delta) > 2
  if (visible >= height / 3 && reveal <= 42 && moves(reveal) && b.scrollHeight - b.clientHeight - b.scrollTop - reveal >= NEAR_PX + 1) return reveal
  return -hide <= 32 && moves(hide) && b.scrollTop + hide > 60 ? hide : 0
}

export class BottomFollow {
  stick = true
  private chasing = false
  private pinned: number | null = null // 上次贴底设到的 scrollTop
  private lastScrollHeight = 0
  private lastTop: number | null = null
  private pendingPin = true
  private sentId: string | null = null
  private viewport?: { width: number; height: number; progress: number }
  /** 转屏可能先派发 scroll 再通知 ResizeObserver。贴底时跟随新底部，翻历史时保留阅读进度。 */
  reflow(b: Box & { clientWidth: number }) {
    const old = this.viewport
    const max = Math.max(0, b.scrollHeight - b.clientHeight)
    const resized = old && (old.width !== b.clientWidth || old.height !== b.clientHeight)
    let top = b.scrollTop
    if (resized && this.stick) {
      top = max
      this.pinned = max
    } else if (old && old.width !== b.clientWidth && !this.stick) {
      top = Math.max(0, Math.min(old.progress * max, max - NEAR_PX - 1))
    }
    this.viewport = { width: b.clientWidth, height: b.clientHeight, progress: max ? top / max : 0 }
    if (top !== b.scrollTop) b.scrollTop = top
  }
  /** 自己刚发的消息（id）：每条只让它贴底一次 */
  sent(id: string) { if (id !== this.sentId) { this.sentId = id; this.stick = this.pendingPin = true } }
  /** scroll 事件；返回现在是否在底部附近（「跳到最新」按钮显不显示） */
  scrolled(b: Box) {
    const near = isNear(b)
    // 小幅上滚仍在 80px 内。离开后只有往回滚才能重新跟随，原位的 scroll 不能撤销上滚意图。
    const returning = this.lastTop != null && b.scrollTop > this.lastTop
    this.lastTop = b.scrollTop
    if (near) this.chasing = false
    if (!this.chasing) {
      const grew = b.scrollHeight > this.lastScrollHeight
      const atOldBottom = grew && this.stick && this.pinned != null && b.scrollTop >= this.pinned - 2 // 缩放屏的小数误差
      this.stick = (near && (this.stick || returning)) || atOldBottom
    }
    if (!this.stick) { this.pinned = null; this.pendingPin = false }
    return near
  }
  /** 「跳到最新」：滚到真正的底部为止都算贴底 */
  jump() { this.stick = this.chasing = this.pendingPin = true }
  /** 用户自己动了滚动 */
  userMoved() { this.chasing = false }
  userWheel(deltaY: number, b: Box) {
    // 短会话上滚不会产生 scroll 事件，不能让它取消接下来长出首屏时的跟随。
    if (deltaY < 0 && b.scrollTop <= 0 && b.scrollHeight <= b.clientHeight + 1) return
    this.userMoved()
    if (deltaY < 0) {
      // 后续小于一像素的滚轮事件可能没有对应 scroll，保留已离底的位置供回滚判断。
      if (this.stick) this.lastTop = null
      this.stick = false
      this.pinned = null
      this.pendingPin = false
    }
  }
  /** 暂停跟随后要看末尾是否真的可见，不能套用恢复跟随的 80px 范围。 */
  isAtBottom(b: Box) { return b.scrollHeight - b.clientHeight - b.scrollTop <= 1 }
  /** 首屏、发送和跳转各贴一次。其余只在内容高度变化时写入，避免打断触控板惯性。 */
  resized(b: Box): number | null {
    const changed = b.scrollHeight !== this.lastScrollHeight
    this.lastScrollHeight = b.scrollHeight
    if (!this.stick || (!this.pendingPin && !changed)) return null
    this.pendingPin = false
    this.pinned = Math.max(0, b.scrollHeight - b.clientHeight)
    return b.scrollHeight
  }
}

/** 贴底要盯的尺寸：滚动容器本身（可视高度变了）和它的每个直接子元素（内容变高）。
 *  只盯第一个子元素不够：聊天页第一个是读屏播报区，消息列表在后面，图片 / 文件卡后到时收不到（bugs-0.3.9.2 N10） */
export function observeGrowth(el: Element, ro: { observe: (t: Element) => void }) {
  ro.observe(el)
  for (const c of Array.from(el.children)) ro.observe(c)
}
