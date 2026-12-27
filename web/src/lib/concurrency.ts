// 设置 › 模型「同时能处理几个请求」（pam-muse-ref CONCURRENCY.md，用户 11-12 定）：models.list 自己后端那几行的 concurrency
// 和顶层 concurrency{main, background, friends, fixed, editable} → 这一组画成什么字。改动走 models.prefs.set{id, concurrency | background | friends: 1–16 | null}（后两项写进运行时覆盖 runs.toml，null = 改回跟着上面）。字段见 proto/CONTRACT.md
import { t } from './i18n'

export type Conc = { value: number | null; auto: number | null; set: number; now: number; why: 'error' | 'slow' | null; min?: number; max?: number; measured?: { best: number | null; at_least: number | null; samples: number } | null; active?: { mine: number; friends: number } | null }
export type ConcView = { main: string | null; background: number; friends: number | null; fixed?: { background?: boolean; friends?: boolean }; editable?: { background?: boolean; friends?: boolean }; min?: number; max?: number; total?: number }

/** 模型来源绑定的物理资源视图（ModelResource，W2-T4 `models.list.sources[].resource`） */
export type ResourceView = { resource_id: string; max_inflight: number; auto?: boolean }

export const CONC_TITLE = t('同时能处理几个请求')
export const CONC_INTRO = t('我会按这个数安排自己的活：你说话、你交给我的事永远先做；剩下的空位我才拿来整理记忆、推进长期目标、帮朋友跑分享。')
export const CONC_HIGHER = t('设备好可以调高，我会更快地把后台的事做完。调高以后如果模型那边吃不消（报错、明显变慢），我会自己先降下来，过一会儿再试着加回去，不会把它压垮。')
export const CONC_GOALS = t('能开几个目标不设上限，同时推进几个由这里的数和排队决定。')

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
  if (m.best != null) return t('按最近的实际运行，同时处理 {0} 个时总速度最高，再多开也不会更快。这只是建议，你设的数照旧。', m.best)
  if (m.at_least != null) return t('最近最多同时跑到 {0} 个，总速度还在涨，多开几个可能更快。这只是建议，你设的数照旧。', m.at_least)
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
/** n：现在的数（不分 / 不限为 null，下拉里显示 value 那几个字）；editable：能在这里改（分给朋友写在配置文件里的不能）；fixed：单独定过，给「改回跟着上面」 */
export type DerivedRow = { key: DerivedKey; label: string; value: string; sub: string; n: number | null; fixed: boolean; editable: boolean }

export function derivedOptions(v: ConcView, n: number | null): number[] {
  const lo = v.min ?? 1, hi = Math.max(v.max ?? 16, n ?? 0)
  return Array.from({ length: hi - lo + 1 }, (_, i) => lo + i)
}

/** 物理并发上限可选值 1–64（W2-T4 `models.prefs.set max_inflight`） */
export function maxInflightOptions(cur?: number | null): number[] {
  const n = typeof cur === 'number' && Number.isFinite(cur) && cur > 64 ? Math.round(cur) : 64
  return Array.from({ length: n }, (_, i) => i + 1)
}

/** 一行物理资源说明：「物理资源 engine:xxx · 同时最多 N 个」/ 自动上限；没有 resource 返回空串 */
export function resourceLine(s: { resource?: ResourceView | null } | null | undefined): string {
  const r = s?.resource
  if (!r || !r.resource_id) return ''
  return r.auto
    ? t('物理资源 {0} · 上限自动（当前 {1} 个）', r.resource_id, r.max_inflight)
    : t('物理资源 {0} · 同时最多 {1} 个', r.resource_id, r.max_inflight)
}

/** 跟着这一项变的两件事 */
export function derivedRows(v: ConcView): DerivedRow[] {
  const fixed = t('这个数现在是单独定的，不跟着上面变')
  const friends = v.friends === 0 ? t('不分') : v.friends == null ? t('不限') : t('{0} 个', v.friends)
  // W2-T3：后台并发按实际模型容量派生；没单独定过时不超过总容量（避免旧 Core 的 max(3, N+1) 在容量 1 时显示 3）
  const total = typeof v.total === 'number' && Number.isFinite(v.total) && v.total > 0 ? Math.round(v.total) : null
  const bg = !v.fixed?.background && total != null ? Math.min(v.background, total) : v.background
  const bgSub = v.fixed?.background ? fixed : t('跟着实际模型容量自动调整，不会超过总容量')
  return [
    { key: 'background', label: t('我在后台同时做几件事'), value: t('{0} 件', bg), sub: bgSub,
      n: bg, fixed: !!v.fixed?.background, editable: v.editable?.background ?? false },
    { key: 'friends', label: t('最多分给朋友几个'), value: friends, sub: v.fixed?.friends ? fixed : t('上面的数的一半（只有 1 个时不分），永远给你自己留一半'),
      n: v.friends || null, fixed: !!v.fixed?.friends, editable: v.editable?.friends ?? false },
  ]
}
