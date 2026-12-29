// 设置 › 模型：来源上限、模型并发数和后台、朋友的分配规则。字段见 proto/CONTRACT.md。
// models.prefs.set 里 background / friends 为 null 时，清除各自的手动上限，恢复自动计算。
import { t } from './i18n'

export type Conc = { value: number | null; auto: number | null; set: number; now: number; why: 'error' | 'slow' | null; min?: number; max?: number; measured?: { best: number | null; at_least: number | null; samples: number } | null; active?: { mine: number; friends: number } | null }
export type ConcView = { main: string | null; background: number; friends: number | null; fixed?: { background?: boolean; friends?: boolean }; editable?: { background?: boolean; friends?: boolean }; min?: number; max?: number; total?: number }

/** 模型来源绑定的并发资源视图（ModelResource，W2-T4 `models.list.sources[].resource`） */
export type ResourceView = { resource_id: string; max_inflight: number; auto?: boolean }

export const CONC_TITLE = t('当前模型并发数')
export const SOURCE_CAP_TITLE = t('该来源并发上限')
export const RESET_AUTO = t('恢复自动计算')

export function concOptions(c: Conc): number[] {
  const lo = c.min ?? 1, hi = Math.max(c.max ?? 16, c.set)
  return Array.from({ length: hi - lo + 1 }, (_, i) => lo + i)
}

/** 没改过时说现在按的是哪个数 */
export function concDefaultLine(c: Conc): string | null {
  if (c.value != null) return null
  return c.auto ? t('你没改过，现在按模型那边报的 {0} 个', c.set) : t('你没改过，现在先按 {0} 个', c.set)
}

/** 实测的建议：最近真实跑的请求里，总速度停止增长的并发数（只是建议，手填的永远优先）；还没停就说测到几个、再多可能更快 */
export function concMeasuredLine(c: Conc): string | null {
  const m = c.measured
  if (!m) return null
  if (m.best != null) return t('最近同时处理 {0} 个请求时速度最快。', m.best)
  if (m.at_least != null) return t('最近最多同时处理了 {0} 个请求，速度仍在提高。', m.at_least)
  return null
}

/** 降下来时那一行下面的一句（原文那一页） */
export function concDownLine(c: Conc): string | null {
  if (!c.why || c.now >= c.set) return null
  return c.why === 'slow'
    ? t('刚才模型那边变慢了，我先改成同时处理 {0} 个，10 分钟后再试着加回去。', c.now)
    : t('刚才模型那边报错了，我先改成同时处理 {0} 个，10 分钟后再试着加回去。', c.now)
}

export type DerivedKey = 'background' | 'friends'
/** n：当前上限（不分 / 不限为 null）；editable：能在这里改；fixed：已单独设置。 */
export type DerivedRow = { key: DerivedKey; label: string; value: string; sub: string; n: number | null; fixed: boolean; editable: boolean }

export function derivedOptions(v: ConcView, n: number | null): number[] {
  const lo = v.min ?? 1, hi = Math.max(v.max ?? 16, n ?? 0)
  return Array.from({ length: hi - lo + 1 }, (_, i) => lo + i)
}

/** 并发上限可选值 1–4096（W2-T4 `models.prefs.set max_inflight`，与 Core 范围一致） */
export function maxInflightOptions(cur?: number | null): number[] {
  const n = typeof cur === 'number' && Number.isFinite(cur) && cur > 4096 ? Math.round(cur) : 4096
  return Array.from({ length: n }, (_, i) => i + 1)
}

/** 一行并发上限说明（不向用户暴露内部资源标识）；没有 resource 返回空串 */
export function resourceLine(s: { resource?: ResourceView | null } | null | undefined): string {
  const r = s?.resource
  if (!r || !r.resource_id) return ''
  return r.auto
    ? t('自动（当前 {0} 个）', r.max_inflight)
    : t('共用该来源的模型合计最多同时处理 {0} 个请求', r.max_inflight)
}

/** 后台按主模型的有效容量调整，朋友按分享模型的容量分配。手动上限各自独立。 */
export function derivedRows(v: ConcView): DerivedRow[] {
  const fixed = t('已单独设置，不随模型并发数变化')
  const friends = v.friends === 0 ? t('不分') : v.friends == null ? t('不限') : t('{0} 个', v.friends)
  // W2-T3：后台并发按实际模型容量派生；没单独定过时不超过总容量（避免旧 Core 的 max(3, N+1) 在容量 1 时显示 3）
  const total = typeof v.total === 'number' && Number.isFinite(v.total) && v.total > 0 ? Math.round(v.total) : null
  const bg = !v.fixed?.background && total != null ? Math.min(v.background, total) : v.background
  const bgSub = v.fixed?.background ? fixed : t('跟着实际模型容量自动调整，不会超过总容量')
  return [
    { key: 'background', label: t('后台任务上限（件）'), value: t('{0} 件', bg), sub: bgSub,
      n: bg, fixed: !!v.fixed?.background, editable: v.editable?.background ?? false },
    { key: 'friends', label: t('朋友共享请求上限（个）'), value: friends, sub: v.fixed?.friends ? fixed : t('按分享模型并发数的一半自动分配，只有 1 个时不分'),
      n: v.friends || null, fixed: !!v.fixed?.friends, editable: v.editable?.friends ?? false },
  ]
}
