// standard 构建的企业版路由空壳（WP-01）：vite.config.ts 把 @enterprise-routes 别名指到这里，
// 于是企业版那三条 page/path 与「实例」「审计」「管理」标签根本不进 standard 包（连字符串都不留）。
// 只在 standard 用；enterprise 构建用的是 enterprise/routes.ts（真表）。两边 API 必须保持一致，改一处记得改另一处。
import type { Edition } from '../config/edition'

export type AdminRoute = { page: string; path: string; label: string; icon: string }

/** standard 没有任何企业版入口 */
export const ADMIN_ROUTES: readonly AdminRoute[] = []

/** standard 下按版本装配也永远是空表（表本身不在这个包里） */
export function buildAdminRoutes(_edition: Edition): readonly AdminRoute[] { return [] }

/** standard 下永远找不到企业版页 */
export function adminRouteOf(_page: string): AdminRoute | null { return null }
