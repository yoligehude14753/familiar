// 危险命令卡（T-041，approval card.kind=danger，Core danger.py）的说法：纯函数，DangerApprovalCard.tsx 渲染、test/dangerCard.test.ts 单测。
// 结果行只写真实结果：批了还没回来写「已批准 · 正在执行」；跑完「已执行 · 在手机上批准」；记了类的写「以后{类名}不用问」+「所有设备生效，可在权限页撤掉。」
import { t as tr } from './i18n'
import type { Approval } from './types'

export interface DangerClass { key: string; label: string; reason: string }

export const dangerClasses = (a: Approval): DangerClass[] => (a.card.classes ?? []).filter((c) => c && c.key)

/** 「设备：工作室的电脑 · 在 ~/Downloads 中」；没给目录只写设备 */
export function whereLine(a: Approval): string {
  const c = a.card, dev = c.device_display || ''
  if (dev && c.cwd) return tr('设备：{0} · 在 {1} 中', dev, c.cwd)
  return dev ? tr('设备：{0}', dev) : c.cwd ? tr('在 {0} 中', c.cwd) : ''
}

/** 长命令默认显示的行数（B03）；超过就折叠、可展开 */
export const FOLD_LINES = 6
export const isLong = (cmd: string) => cmd.split('\n').length > FOLD_LINES || cmd.length > 480

export function grantedLine(a: Approval): string | null {
  const g = a.granted as (Approval['granted'] & { labels?: string[] }) | null | undefined
  if (!g || g.scope !== 'danger_class' || g.effect !== 'allow') return null
  const labels = g.labels?.length ? g.labels : dangerClasses(a).map((c) => c.label)
  return labels.length ? tr('以后{0}不用问', labels.join(tr('、'))) : null
}

/** 决定后的状态行：text + 可选的第二行 sub；待批返回 null */
export function dangerStatus(a: Approval, name = 'mili'): { icon: string; text: string; sub?: string } | null {
  const o = a.outcome
  if (a.status === 'pending') return null
  if (a.status === 'denied') return { icon: 'close', text: tr('已拒绝，没有执行') }
  if (a.status === 'timed_out') return o?.state === 'voided' && o.label ? { icon: 'close', text: o.label }
    : { icon: 'clock', text: tr('已过期，没有执行。需要的话让 {0} 再试一次。', name) }
  const granted = grantedLine(a)
  const sub = granted ? tr('所有设备生效，可在权限页撤掉。') : undefined
  const st = o?.state as string | undefined
  if (st === 'ran') return { icon: 'check', text: granted ? tr('已执行 · {0}', granted) : a.decided_where ? tr('已执行 · {0}', a.decided_where) : tr('已执行'), sub }
  if (st === 'ran_failed' || st === 'offline' || st === 'failed') return { icon: 'close', text: o!.label, sub }
  if (st === 'unknown') return { icon: 'clock', text: o!.label, sub }
  return { icon: 'clock', text: granted ? tr('已批准 · 正在执行 · {0}', granted) : tr('已批准 · 正在执行'), sub }
}
