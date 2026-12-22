import type { Approval } from './types'

/** 批准后的结果 / 没批就作废（Core 拼好的 outcome.label，T-184）：作废的整句换掉「已过期」，批准的接在「已批准」后面；没有就原样 */
export function withOutcome(a: Approval, st: { icon: string; text: string } | null): { icon: string; text: string } | null {
  const o = a.outcome
  if (!st || !o?.label) return st
  if (o.state === 'voided') return a.status === 'timed_out' ? { icon: 'close', text: o.label } : st
  if (a.status !== 'approved') return st
  const icon = o.state === 'unknown' ? 'clock' : o.state === 'sent' || o.state === 'paid' ? st.icon : 'close'
  return { icon, text: `${st.text} · ${o.label}` }
}
