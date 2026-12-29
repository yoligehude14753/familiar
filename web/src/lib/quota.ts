// 额度 / 并发负载的纯显示逻辑（CONTRACT capability-manifest/v2 的 quota[] / load[]，W2-T4/T5）。
// QuotaPanel（components/QuotaPanel.tsx，挂在 BackgroundPanel 运行中心）和 models.list 的 quota 共用；
// 不依赖 DOM、不连 Core，单测见 web/test/wave2OrchestrationQuota.test.ts。
import { t as tr } from './i18n'

export type QuotaState = 'ok' | 'cooling' | 'limited' | 'offline' | 'unlimited' | 'unknown'

export interface QuotaSubWindow {
  kind: 'daily' | 'total' | string
  limit_tokens?: number | null
  used_tokens?: number | null
  remaining_pct?: number | null
  resets_at?: number | null
}

/** W2-T4 `QuotaWindow`：模型来源 / 设备 / Agent 共用的只读额度窗口。 */
export interface QuotaWindow {
  id?: string
  kind: 'model' | 'device' | 'agent' | string
  name?: string
  source_id?: string | null
  resource_id?: string | null
  state: QuotaState | string
  remaining_pct?: number | null
  limit_tokens?: number | null
  used_tokens?: number | null
  resets_at?: number | null
  cooldown_until?: number | null
  cooldown_reason?: string | null
  max_concurrency?: number | null
  active?: number | null
  available?: number | null
  fg_reserve?: number | null
  windows?: QuotaSubWindow[]
  /** 设备 / Agent 合成窗口可能带的身份字段（可选） */
  device_id?: string | null
  agent_id?: string | null
}

/** W2-T3/T5 `capability_snapshot.load[]` 的一项。 */
export interface QuotaLoad {
  resource_id?: string | null
  physical_max?: number | null
  max_concurrency?: number | null
  active?: number | null
  queued?: number | null
  available?: number | null
  fg_reserve?: number | null
  capacity_basis?: string | null
}

export interface LoadTotals {
  active: number
  max: number
  available: number
  queued: number
  fg_reserve: number
}

function finiteNonNeg(v: unknown): number | null {
  return typeof v === 'number' && Number.isFinite(v) && v >= 0 ? v : null
}

/** 剩余比例的展示：0–100% 整数；不限 →「不限」；没数据 →「未知」。 */
export function quotaPercentText(w: QuotaWindow | null | undefined): string {
  if (!w) return tr('未知')
  if (w.state === 'unlimited') return tr('不限')
  const p = w.remaining_pct
  if (typeof p !== 'number' || !Number.isFinite(p)) return tr('未知')
  const pct = Math.max(0, Math.min(100, p))
  return `${Math.round(pct)}%`
}

function timestampMs(v: unknown): number | null {
  if (typeof v !== 'number' || !Number.isFinite(v) || v <= 0) return null
  // Core 的时间戳是毫秒；这里也容忍旧数据 / 外部数据给秒。
  return v < 1e11 ? Math.round(v * 1000) : Math.round(v)
}

/** 恢复时间：冷却优先看 cooldown_until，额度窗口看 resets_at；近的写倒计时，远的写日期。 */
export function quotaResetText(w: QuotaWindow | null | undefined, now = Date.now()): string {
  if (!w) return ''
  const coolUntil = timestampMs(w.cooldown_until)
  const resets = timestampMs(w.resets_at)
  const at = (w.state === 'cooling' || w.cooldown_reason) && coolUntil != null ? coolUntil : (resets ?? coolUntil)
  if (at == null) return ''
  const left = at - now
  if (left <= 0) return tr('即将恢复')
  const mins = Math.ceil(left / 60_000)
  if (mins < 60) return tr('{0} 分钟后恢复', Math.max(1, mins))
  const hours = Math.ceil(mins / 60)
  if (hours < 24) return tr('{0} 小时后恢复', hours)
  const days = Math.ceil(hours / 24)
  if (days <= 7) return tr('{0} 天后恢复', days)
  return tr('{0} 恢复', new Date(at).toISOString().slice(0, 10))
}

/** 额度状态词：全量中文映射；未识别值统一显示「状态暂不可用」，绝不回显内部英文状态码。 */
export function quotaStateLabel(w: QuotaWindow | null | undefined): string {
  switch (w?.state) {
    case 'ok': return tr('正常')
    case 'cooling': return tr('冷却中')
    case 'limited': return tr('额度受限')
    case 'offline': return tr('离线')
    case 'unlimited': return tr('不限量')
    case 'running': return tr('运行中')
    case 'queued': return tr('排队中')
    case 'active': return tr('在线')
    case 'sleeping': return tr('休眠')
    case 'reconnecting': return tr('重连中')
    case 'unknown': return tr('状态暂不可用')
    default: return tr('状态暂不可用')
  }
}

/** 单个后端的有效物理上限：physical_max 与 max_concurrency 都 > 0 时取较小值，否则取 > 0 的那个。 */
function effectiveLoadMax(row: QuotaLoad): number {
  const pm = finiteNonNeg(row.physical_max)
  const mc = finiteNonNeg(row.max_concurrency)
  const p = pm != null && pm > 0 ? pm : 0
  const c = mc != null && mc > 0 ? mc : 0
  if (p > 0 && c > 0) return Math.round(Math.min(p, c))
  return Math.round(p > 0 ? p : c)
}

/** 负载汇总：按 resource_id 分组合并（没有 resource_id 的按独立行），
 *  同一物理资源上的多个模型别名不重复计上限 / 可用槽位；没有条目时全 0。 */
export function loadSummary(load: QuotaLoad[] | null | undefined): LoadTotals {
  const rows = Array.isArray(load) ? load : []
  const groups = new Map<string, { max: number; active: number; queued: number; available: number | null; fg_reserve: number }>()
  for (let i = 0; i < rows.length; i++) {
    const row = rows[i]
    if (!row || typeof row !== 'object') continue
    const rid = typeof row.resource_id === 'string' ? row.resource_id.trim() : ''
    // 没有 resource_id 的行不能按同一个空键合并，给每行一个唯一键（前缀避免和真实 resource_id 撞）。
    const key = rid ? `rid:${rid}` : `row:${i}`
    const max = effectiveLoadMax(row)
    const active = Math.round(finiteNonNeg(row.active) ?? 0)
    const queued = Math.round(finiteNonNeg(row.queued) ?? 0)
    const available = finiteNonNeg(row.available)
    const fgReserve = Math.round(finiteNonNeg(row.fg_reserve) ?? 0)
    const cur = groups.get(key)
    if (!cur) {
      groups.set(key, { max, active, queued, available, fg_reserve: fgReserve })
    } else {
      // 别名共用同一 resource_id：上限取别名里有效的物理上限（不累加），活跃 / 排队按别名合计。
      cur.max = Math.max(cur.max, max)
      cur.active += active
      cur.queued += queued
      cur.fg_reserve = Math.max(cur.fg_reserve, fgReserve)
      if (cur.available == null) cur.available = available
      else if (available != null) cur.available = Math.max(cur.available, available)
    }
  }
  let active = 0, max = 0, available = 0, queued = 0, fgReserve = 0
  for (const g of groups.values()) {
    max += g.max
    active += g.active
    queued += g.queued
    fgReserve += g.fg_reserve
    // 别名共用槽位。合计在途后只预留一次，服务端因降档等给出的更低余量仍然有效。
    const room = Math.max(0, g.max - g.active - g.fg_reserve)
    available += Math.min(room, g.available ?? room)
  }
  return { active, max, available, queued, fg_reserve: fgReserve }
}

/** 负载汇总的一行字（活跃 / 上限 / 可用 / 排队）。 */
export function loadSummaryText(l: LoadTotals): string {
  const base = tr('活跃 {0} / 上限 {1} / 可用 {2} / 排队 {3}', l.active, l.max, l.available, l.queued)
  return l.fg_reserve > 0 ? `${base} · ${tr('前台预留 {0}', l.fg_reserve)}` : base
}

/** 额度分组标题：模型 / 设备 / Agent。 */
export function quotaKindLabel(kind: string): string {
  if (kind === 'model') return tr('模型额度')
  if (kind === 'device') return tr('设备额度')
  if (kind === 'agent') return tr('Agent 额度')
  return tr('其他额度')
}

/** 窗口里的并发摘要：「并发 3/8」；没有上限时不写。 */
export function quotaConcText(w: QuotaWindow | null | undefined): string {
  if (!w) return ''
  const max = finiteNonNeg(w.max_concurrency)
  if (max == null || max <= 0) return ''
  const active = finiteNonNeg(w.active) ?? 0
  return tr('并发 {0}/{1}', Math.round(active), Math.round(max))
}

/** 用量摘要：有总量时写「已用 X / Y 额度」，否则空串。 */
export function quotaUsageText(w: QuotaWindow | null | undefined): string {
  if (!w) return ''
  const limit = finiteNonNeg(w.limit_tokens)
  if (limit == null || limit <= 0) return ''
  const used = finiteNonNeg(w.used_tokens) ?? 0
  return tr('已用 {0} / {1} 额度', Math.round(used), Math.round(limit))
}
