// 企业版前端路由表（WP-01，规范 §2.2 契约 D / §3 WP-01）：企业版才有入口，standard 下这张表恒为空。
// 用法：App.tsx 用 adminRouteOf(page) 决定要不要挂 AdminConsole（standard 恒 null → 那些 page 根本匹配不上）；
// components/Sidebar.tsx 用 ADMIN_ROUTES 画底部入口组（空数组 → 一条都不画）。
// 注意：这里的 page 是 hash 里 #/ 后面的路径段（不带前导斜杠），path 才是带前导斜杠的完整路径。
// 标签直接写成 t(…) 的字面量（实参就是中文原文）：这份文件在 standard 构建里被 routes-stub.ts 顶掉，所以英文版在这里就换好了词，
// 侧栏只负责画 r.label（侧栏里不放任何企业版字面量，standard 包才不会留「实例」「审计」「管理」）。
import { EDITION, type Edition } from '../config/edition'
import { t } from '../lib/i18n'

export type AdminRoute = { page: string; path: string; label: string; icon: string }

/**
 * 按版本装配企业版路由。standard → 空数组（没有任何企业版入口，这是硬门控的第一道）；
 * enterprise → 实例 / 审计 / 管理 三条（真 UI 在 WP-09～WP-12，本轮只有 AdminConsole 占位页）。
 */
export function buildAdminRoutes(edition: Edition): readonly AdminRoute[] {
  if (edition !== 'enterprise') return []
  return [
    { page: 'admin/instances', path: '/admin/instances', label: t('实例'), icon: 'monitor' },
    { page: 'admin/audit', path: '/admin/audit', label: t('审计'), icon: 'list' },
    { page: 'admin/console', path: '/admin/console', label: t('管理'), icon: 'settings' },
  ]
}

/** 当前构建的企业版路由（standard 下是同一个空数组，侧栏与路由都直接吃它） */
export const ADMIN_ROUTES: readonly AdminRoute[] = buildAdminRoutes(EDITION)

/** page（hash 里 #/ 后面的路径段，如 admin/audit）→ 企业版路由；standard 下永远 null。宽容前导斜杠与 # */
export function adminRouteOf(page: string): AdminRoute | null {
  const p = page.replace(/^#/, '').replace(/^\/+/, '')
  return ADMIN_ROUTES.find((r) => r.page === p) ?? null
}
