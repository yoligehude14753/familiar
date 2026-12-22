// 顶部常驻红条（WP-10）：管理员模式一旦激活就必须一直看得见，直到一键退出或到期。
// 三条硬规矩写在这里，不做成开关：
//   ① 没有关闭按钮（dismissible 永远是 false）——只能「退出管理员模式」；
//   ② 理由与倒计时一直显示，倒计时每秒自己走；
//   ③ 角色是 alert + aria-live，读屏也会念出来。
// 文案不包 t()：英文词典 web/src/i18n/en.ts 由 edition 门控那条线统一补，这里先按中文出；
// 包了 t() 而字典没键会让 check:i18n 直接报错（缺译算 error），不能带进产物。
import { useEffect, useMemo, useState } from 'react'

export type BreakGlassBannerState = {
  active: boolean
  admin_id?: string | null
  reason?: string | null
  remaining_seconds?: number
  expires_at?: number
}

export type BreakGlassBannerProps = {
  state: BreakGlassBannerState
  /** 一键退出管理员模式（后端 admin.break_glass.exit）。 */
  onExit: () => void | Promise<void>
  /** 现在几点（毫秒）；测试可以注入固定值。 */
  now?: () => number
}

function mmss(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds))
  const mm = String(Math.floor(whole / 60)).padStart(2, '0')
  const ss = String(whole % 60).padStart(2, '0')
  return `${mm}:${ss}`
}

/** 剩余秒数：优先按到期时刻算（时间推进也不会飘），没有就到点数字自己减。 */
export function remainingOf(state: BreakGlassBannerState, nowMs: number): number {
  if (typeof state.expires_at === 'number' && state.expires_at > 0) {
    const expiresMs = state.expires_at > 1e12 ? state.expires_at : state.expires_at * 1000
    return Math.max(0, Math.floor((expiresMs - nowMs) / 1000))
  }
  return Math.max(0, Math.floor(state.remaining_seconds ?? 0))
}

export function BreakGlassBanner({ state, onExit, now }: BreakGlassBannerProps) {
  const clock = useMemo(() => now ?? (() => Date.now()), [now])
  const [nowMs, setNowMs] = useState<number>(() => clock())
  const [busy, setBusy] = useState(false)

  // 状态一变就先对齐一次，之后每秒自己走（用到期时刻算，页面挂久了也不会漂）。
  useEffect(() => {
    setNowMs(clock())
  }, [clock, state.active, state.expires_at, state.remaining_seconds])

  useEffect(() => {
    if (!state.active) return
    const timer = setInterval(() => setNowMs(clock()), 1000)
    return () => clearInterval(timer)
  }, [state.active, clock])

  if (!state.active) return null
  const left = remainingOf(state, nowMs)
  const reason = state.reason || '未填写理由'

  return (
    <div
      role="alert"
      aria-live="assertive"
      data-testid="break-glass-banner"
      style={{
        position: 'fixed',
        top: 0,
        left: 0,
        right: 0,
        zIndex: 2147483000,
        display: 'flex',
        alignItems: 'center',
        gap: 12,
        padding: '8px 14px',
        background: '#c2181f',
        color: '#fff',
        font: '500 13px/1.4 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
        boxShadow: '0 2px 10px rgba(0,0,0,.28)',
      }}
    >
      <span aria-hidden="true" style={{ fontSize: 15 }}>●</span>
      <strong style={{ whiteSpace: 'nowrap' }}>管理员模式</strong>
      <span style={{ opacity: 0.92, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>理由：{reason}</span>
      <span style={{ marginLeft: 'auto', fontVariantNumeric: 'tabular-nums' }}>剩余 {mmss(left)}</span>
      <button
        type="button"
        disabled={busy}
        onClick={() => {
          setBusy(true)
          void Promise.resolve(onExit()).finally(() => setBusy(false))
        }}
        style={{
          padding: '4px 10px',
          borderRadius: 6,
          border: '1px solid rgba(255,255,255,.72)',
          background: 'rgba(255,255,255,.14)',
          color: '#fff',
          cursor: busy ? 'progress' : 'pointer',
          whiteSpace: 'nowrap',
        }}
      >
        退出管理员模式
      </button>
    </div>
  )
}
