// 付款审批卡的逐样商品行（手机操作器，proto/CONTRACT.md approvals.list / approval.decide 的 lines / lines_editable / page_total_minor / keep）。
// 纯函数，不引 React：ApprovalCard.tsx 渲染、test/payLines.test.ts 单测。金额只在端上预览，批准时只发留哪几样、各几件，金额由 Core 重算。
import type { ApprovalCardData, PayLine } from './types'

export const QTY_MIN = 1
export const QTY_MAX = 99

/** 端上的选择：每行留不留、几件（qty 为 null 的行保持 null） */
export interface LinePick { keep: boolean; qty: number | null }

/** 没有小计的行不让去掉、不让改数量；没有原件数的行算不出单价，只能整行去留 */
export const canDrop = (l: PayLine) => l.subtotal_minor != null
export const canChangeQty = (l: PayLine) => l.subtotal_minor != null && l.qty != null && l.qty > 0

export const defaultPicks = (lines: PayLine[]): LinePick[] => lines.map((l) => ({ keep: l.keep, qty: l.qty }))

/** 按选择后的件数折算这一行的小计（单价 = 原小计 / 原件数），取整到分 */
export function lineSubtotal(l: PayLine, p: LinePick): number | null {
  if (l.subtotal_minor == null) return null
  if (!canChangeQty(l) || p.qty == null || p.qty === l.qty) return l.subtotal_minor
  return Math.round(l.subtotal_minor / l.qty! * p.qty)
}

/** 卡上要付的金额：页面合计 − 去掉那几样的小计 ± 改动件数 × 单价；没有页面合计时用 amount_minor 加回默认去掉那几行的小计 */
export function picksTotal(c: Pick<ApprovalCardData, 'lines' | 'amount_minor' | 'page_total_minor'>, picks: LinePick[]): number | null {
  const lines = c.lines ?? []
  let base = c.page_total_minor
  if (base == null) {
    if (c.amount_minor == null) return null
    base = lines.reduce((s, l) => (!l.keep && l.subtotal_minor != null ? s + l.subtotal_minor : s), c.amount_minor)
  }
  let total = base
  lines.forEach((l, i) => {
    const p = picks[i]
    if (!p || l.subtotal_minor == null) return
    if (!p.keep) total -= l.subtotal_minor
    else if (canChangeQty(l) && p.qty != null && p.qty !== l.qty) total += (p.qty - l.qty!) * (l.subtotal_minor / l.qty!)
  })
  return Math.round(total)
}

/** 留不留、留下的件数都和 Core 给的默认一样 */
export const sameAsDefault = (lines: PayLine[], picks: LinePick[]) =>
  lines.every((l, i) => picks[i]?.keep === l.keep && (!l.keep || picks[i].qty === l.qty))

/** approval.decide 的 keep：只列留下的行；没有原件数的行按 1 件报 */
export const keepOf = (lines: PayLine[], picks: LinePick[]) =>
  picks.flatMap((p, i) => (p.keep ? [{ index: i, qty: p.qty ?? lines[i].qty ?? 1 }] : []))

/** 这一行能不能勾掉：要有小计，且不是最后留下的那一样 */
export const canUncheck = (lines: PayLine[], picks: LinePick[], i: number) =>
  canDrop(lines[i]) && picks.filter((p) => p.keep).length > 1

export function toggleLine(lines: PayLine[], picks: LinePick[], i: number): LinePick[] {
  const p = picks[i]
  if (!p || !canDrop(lines[i]) || (p.keep && !canUncheck(lines, picks, i))) return picks
  return picks.map((x, j) => (j === i ? { ...x, keep: !x.keep } : x))
}

export function setLineQty(lines: PayLine[], picks: LinePick[], i: number, qty: number): LinePick[] {
  if (!picks[i] || !canChangeQty(lines[i])) return picks
  const q = Math.min(QTY_MAX, Math.max(QTY_MIN, Math.round(qty)))
  return picks.map((x, j) => (j === i ? { ...x, qty: q } : x))
}
