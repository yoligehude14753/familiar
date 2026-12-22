// 「隔几秒问 Core 一次」只在这一处写：页面藏起来（切到别的标签页 / 窗口最小化）时不问，上一次还没回来时不再发下一次，
// 回到前台马上补问一次。原来六处各写一个 setInterval，藏着也照样每 3 秒问，慢网下请求还会越叠越多。
import { useEffect, useRef } from 'react'

export interface PollEnv {
  hidden: () => boolean
  /** 页面可见性变了时调用 cb；返回取消函数 */
  onVisibility: (cb: () => void) => () => void
  setInterval: (cb: () => void, ms: number) => unknown
  clearInterval: (h: unknown) => void
}

const browserEnv = (): PollEnv => ({
  hidden: () => typeof document !== 'undefined' && document.visibilityState === 'hidden',
  onVisibility: (cb) => { document.addEventListener('visibilitychange', cb); return () => document.removeEventListener('visibilitychange', cb) },
  setInterval: (cb, ms) => window.setInterval(cb, ms),
  clearInterval: (h) => window.clearInterval(h as number),
})

/** 每 ms 毫秒调一次 fn；藏着不调、上一次没结束不调（fn 返回 Promise 时等它结束，抛错也算结束）；返回停止函数。immediate：开始时先调一次 */
export function startPoll(fn: () => unknown, ms: number, o: { immediate?: boolean; env?: PollEnv } = {}): () => void {
  const env = o.env ?? browserEnv()
  let busy = false
  let stopped = false
  const run = () => {
    if (stopped || busy || env.hidden()) return
    busy = true
    let r: unknown
    try { r = fn() } catch { busy = false; return }
    if (r && typeof (r as Promise<unknown>).then === 'function') (r as Promise<unknown>).then(() => { busy = false }, () => { busy = false })
    else busy = false
  }
  const h = env.setInterval(run, ms)
  const off = env.onVisibility(() => { if (!env.hidden()) run() }) // 回到前台：不等下一个周期，马上补问
  if (o.immediate) run()
  return () => { stopped = true; env.clearInterval(h); off() }
}

/** 组件里用：enabled 为真时每 ms 毫秒调一次 fn（fn 用最新的，换了 fn 不重置计时） */
export function usePoll(fn: () => unknown, ms: number, enabled = true, immediate = false) {
  const ref = useRef(fn)
  ref.current = fn
  useEffect(() => {
    if (!enabled) return
    return startPoll(() => ref.current(), ms, { immediate })
  }, [ms, enabled, immediate])
}
