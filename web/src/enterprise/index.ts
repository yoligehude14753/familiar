// Enterprise 版治理视图的前端入口（WP-10 / WP-12）。
//
// 只有 VITE_EDITION=enterprise 的构建才把 AdminConsole / BreakGlassBanner 打进产物：
//   · 本文件没有一处静态 import 到 ./AdminConsole / ./BreakGlassBanner，只有动态 import；
//   · VITE_EDITION 是构建期字面量（Vite build 时把 import.meta.env.VITE_EDITION 内联成字符串），
//     所以 `isEnterprise` 在 standard 构建里恒为 false，Rollup 压缩时把这两个分支当死代码删掉 ——
//     产物里既没有 chunk 也没有引用。
// 接线（App 里挂哪个路由、什么时候渲染红条）由 edition 门控那条线统一做；这里只给入口，不碰 pages/。
import { EDITION, isEnterprise } from './protocol'

export { ADMIN_METHODS, EDITION, GOVERNANCE_VIEWS, isEnterprise } from './protocol'
export type { AdminMethod, AdminRpc, BreakGlassState, GovernanceView, InstanceRow } from './protocol'

/** 取 AdminConsole 组件；standard 构建里恒为 null。 */
export async function loadAdminConsole(): Promise<typeof import('./AdminConsole').AdminConsole | null> {
  // 条件写成 import.meta.env.VITE_EDITION 的字面比较（而不是引用 isEnterprise 变量）：standard 构建里
  // 这个表达式在同一个模块内被内联成 "standard" !== "enterprise"，Rollup 当场判定这段不可达，
  // 连动态 import 生成的 chunk 都不会落盘（实测 standard 产物里 0 个 AdminConsole/BreakGlass 文件）。
  if (import.meta.env.VITE_EDITION !== 'enterprise') return null
  const mod = await import('./AdminConsole')
  return mod.AdminConsole
}

/** 取顶部红条组件；standard 构建里恒为 null（日常界面不会有任何管理入口）。 */
export async function loadBreakGlassBanner(): Promise<typeof import('./BreakGlassBanner').BreakGlassBanner | null> {
  if (import.meta.env.VITE_EDITION !== 'enterprise') return null
  const mod = await import('./BreakGlassBanner')
  return mod.BreakGlassBanner
}

/** 红条要不要显示：只有 enterprise 且管理员模式激活时才挂（standard 里永远是 false）。 */
export function shouldShowBanner(state: { active?: boolean } | null | undefined): boolean {
  return isEnterprise && state?.active === true
}

export const ENTERPRISE_EDITION = EDITION
