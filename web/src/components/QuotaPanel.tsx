// 「算力与额度」面板：读 runs.status.capability_snapshot（capability-manifest/v2 的 quota[] / load[]），
// 在 BackgroundPanel（运行中心）里显示模型 / 设备 / Agent 的只读额度窗口和当前并发负载。
// 旧 Core 没有 capability_snapshot 或两个列表都空时整块不出现。字段与显示逻辑见 lib/quota.ts。
import { t } from '../lib/i18n'
import {
  loadSummary, loadSummaryText, quotaConcText, quotaKindLabel, quotaPercentText, quotaResetText,
  quotaStateLabel, quotaUsageText, type QuotaLoad, type QuotaWindow,
} from '../lib/quota'

export interface CapabilitySnapshotView {
  schema?: string
  orchestration_unlimited?: boolean
  devices?: unknown[]
  agents?: unknown[]
  delegated?: unknown[]
  quota?: QuotaWindow[]
  load?: QuotaLoad[]
}

const KIND_ORDER = ['model', 'device', 'agent']

function groupQuota(rows: QuotaWindow[]): [string, QuotaWindow[]][] {
  const groups = new Map<string, QuotaWindow[]>()
  for (const w of rows) {
    const kind = w?.kind || 'model'
    const list = groups.get(kind) ?? []
    list.push(w)
    groups.set(kind, list)
  }
  const known = KIND_ORDER.filter((k) => groups.has(k))
  const other = [...groups.keys()].filter((k) => !KIND_ORDER.includes(k)).sort()
  return [...known, ...other].map((k) => [k, groups.get(k)!] as [string, QuotaWindow[]])
}

function quotaRowLine(w: QuotaWindow, now: number): string {
  const parts: string[] = []
  const pct = quotaPercentText(w)
  if (w.state === 'unlimited' || pct !== t('未知')) parts.push(pct)
  const reset = quotaResetText(w, now)
  if (reset) parts.push(reset)
  const usage = quotaUsageText(w)
  if (usage) parts.push(usage)
  const conc = quotaConcText(w)
  if (conc) parts.push(conc)
  const reserve = typeof w.fg_reserve === 'number' && Number.isFinite(w.fg_reserve) && w.fg_reserve > 0
    ? Math.round(w.fg_reserve)
    : 0
  if (reserve > 0) parts.push(t('前台预留 {0}', reserve))
  return parts.join(' · ')
}

function quotaDisplayName(w: QuotaWindow, kind: string, index: number): string {
  const name = typeof w.name === 'string' ? w.name.trim() : ''
  const internalIds = [w.id, w.source_id, w.resource_id, w.device_id, w.agent_id]
    .filter((x): x is string => typeof x === 'string' && x.trim().length > 0)
  if (name && !internalIds.includes(name)) return name
  if (kind === 'device') return t('设备 {0}', index + 1)
  if (kind === 'agent') return t('Agent 任务 {0}', index + 1)
  if (kind === 'model') return t('模型 {0}', index + 1)
  return t('资源 {0}', index + 1)
}

export function QuotaPanel({
  snapshot, quota, load, now,
}: {
  snapshot?: CapabilitySnapshotView | null
  quota?: QuotaWindow[] | null
  load?: QuotaLoad[] | null
  now?: number
}) {
  // 只认 capability-manifest/v2；旧 Core 没这个快照 / 未来不认识的 schema 都不画
  const supported = !snapshot?.schema || snapshot.schema === 'capability-manifest/v2'
  if (snapshot && !supported) return null
  const q = quota ?? (supported ? snapshot?.quota ?? [] : [])
  const l = load ?? (supported ? snapshot?.load ?? [] : [])
  const quotaRows = Array.isArray(q) ? q.filter((w) => !!w && typeof w === 'object') : []
  const loadRows = Array.isArray(l) ? l.filter((row) => !!row && typeof row === 'object') : []
  if (!snapshot && quota == null && load == null) return null
  const totals = loadSummary(loadRows)
  const at = now ?? Date.now()
  const groups = groupQuota(quotaRows)
  const unlimited = snapshot?.orchestration_unlimited === true
  const empty = !quotaRows.length && !loadRows.length
  return (
    <section className="bg-sec quota-panel" aria-labelledby="bg-quota">
      <h3 id="bg-quota" className="t-section">{t('算力与额度')}</h3>
      <p className="t-caption muted quota-unlimited">{unlimited ? t('无限模式：开启') : t('无限模式：关闭')}</p>
      {loadRows.length > 0 && <p className="t-body quota-load">{loadSummaryText(totals)}</p>}
      {empty && <p className="t-body muted quota-empty">{t('暂无可用算力资源')}</p>}
      {groups.map(([kind, rows]) => (
        <div key={kind} className="bg-sub">
          <p className="t-caption muted">{quotaKindLabel(kind)}</p>
          <ul className="goals-rows">
            {rows.map((w, i) => (
              <li key={w.id || `${kind}-${i}`} className="bg-row quota-row">
                <span className="t-body grow">{quotaDisplayName(w, kind, i)}</span>
                <span className="chip">{quotaStateLabel(w)}</span>
                <span className="t-caption muted">{quotaRowLine(w, at)}</span>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </section>
  )
}
