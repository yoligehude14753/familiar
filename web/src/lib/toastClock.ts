// 带操作（撤销等）的提示条的倒计时（components/ui.tsx toast）：鼠标停在上面、键盘焦点在里面、窗口不在前台或页面隐藏时暂停，
// 回来接着走剩下的时间。0.3.9.1 Mac 冒烟 M11：关掉模块后切去别的窗口再回来点「撤销」，提示条早已到点消失，点空了，开关没恢复。
// 计时器可注入（test/toastClock.test.ts 用假时钟）。
export type ClockTimers = { set: (f: () => void, ms: number) => number; clear: (h: number) => void; now: () => number }
type Item = { left: number; at: number; h?: number; holds: Set<string> }

export function createToastClock(onExpire: (id: number) => void, onPause: () => void, tm: ClockTimers) {
  const items = new Map<number, Item>()
  let away = false
  const run = (id: number) => {
    const it = items.get(id)
    if (!it || it.h != null || away || it.holds.size) return
    it.at = tm.now()
    it.h = tm.set(() => { items.delete(id); onExpire(id) }, it.left)
  }
  const stop = (id: number) => {
    const it = items.get(id)
    if (!it || it.h == null) return
    tm.clear(it.h); it.h = undefined
    it.left = Math.max(0, it.left - (tm.now() - it.at))
  }
  return {
    add(id: number, ms: number) { items.set(id, { left: ms, at: 0, holds: new Set() }); run(id) },
    remove(id: number) { stop(id); items.delete(id) },
    /** why：'hover' / 'focus'；同一条可以同时有几个原因，全部松开才接着走 */
    hold(id: number, why: string, on: boolean) {
      const it = items.get(id)
      if (!it || on === it.holds.has(why)) return
      if (on) { it.holds.add(why); stop(id) } else { it.holds.delete(why); run(id) }
      onPause()
    },
    /** 窗口不在前台 / 页面隐藏 */
    setAway(v: boolean) {
      if (v === away) return
      away = v
      for (const id of items.keys()) v ? stop(id) : run(id)
      onPause()
    },
    paused: (id: number) => { const it = items.get(id); return !!it && it.h == null },
    left: (id: number) => items.get(id)?.left,
  }
}
