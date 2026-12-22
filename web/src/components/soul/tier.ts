// 降级档判定（B:soul-avatar §5.9）：static = 系统减弱动态效果；lite = 内存 ≤ web_lite_memory_gb、核数 ≤ web_lite_cores、省流量；
// 运行时探测：前 probe_ms 统计帧间隔，p90 > slow_frame_ms 连续 slow_windows 个窗口就降一档，一次运行内只降不升。
import { useEffect, useState } from 'react'
import { getPolicy, pv } from './policy'
import type { Tier } from './motion'

const mq = typeof matchMedia === 'function' ? matchMedia('(prefers-reduced-motion: reduce)') : null
let probed: Tier | null = null
const subs = new Set<() => void>()

function staticTier(): Tier {
  const p = getPolicy()
  if (mq?.matches) return 'static'
  const n: any = typeof navigator !== 'undefined' ? navigator : {}
  if ((typeof n.deviceMemory === 'number' && n.deviceMemory <= pv(p, 'tier.web_lite_memory_gb', 2))
    || (typeof n.hardwareConcurrency === 'number' && n.hardwareConcurrency > 0 && n.hardwareConcurrency <= pv(p, 'tier.web_lite_cores', 2))
    || n.connection?.saveData === true) return 'lite'
  return 'full'
}

const down = (t: Tier): Tier => (t === 'full' ? 'lite' : 'static')
const rank = { full: 0, lite: 1, static: 2 } as const
const worse = (a: Tier, b: Tier): Tier => (rank[a] >= rank[b] ? a : b)

let probing = false
function probe() {
  if (probing || typeof requestAnimationFrame !== 'function') return
  probing = true
  const p = getPolicy()
  const win = pv(p, 'playback.probe_ms', 2000), slow = pv(p, 'playback.slow_frame_ms', 34), need = pv(p, 'playback.slow_windows', 2)
  let bad = 0, start = 0, last = 0
  let gaps: number[] = []
  const step = (t: number) => {
    if (document.visibilityState === 'hidden') { start = 0; last = 0; gaps = []; requestAnimationFrame(step); return }
    if (!start) start = t
    if (last) gaps.push(t - last)
    last = t
    if (t - start >= win) {
      gaps.sort((a, b) => a - b)
      const p90 = gaps[Math.floor(gaps.length * 0.9)] ?? 0
      if (p90 > slow) bad++; else { probing = false; return }
      if (bad >= need) { probed = down(worse(probed ?? 'full', staticTier())); subs.forEach((f) => f()); probing = false; return }
      start = 0; last = 0; gaps = []
    }
    requestAnimationFrame(step)
  }
  requestAnimationFrame(step)
}

export function useTier(active: boolean): Tier {
  const calc = () => worse(staticTier(), probed ?? 'full')
  const [t, set] = useState<Tier>(calc)
  useEffect(() => {
    const f = () => set(calc())
    subs.add(f); mq?.addEventListener?.('change', f)
    if (active && t !== 'static') probe()
    return () => { subs.delete(f); mq?.removeEventListener?.('change', f) }
  }, [active])
  return t
}
