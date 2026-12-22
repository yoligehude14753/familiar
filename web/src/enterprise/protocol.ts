// 治理平面的前端协议：门控常量、方法名、状态类型。组件与入口都从这里取，避免 index.ts ↔ 组件之间环形 import。
//
// VITE_EDITION 在构建期被 Vite 内联成字面量，所以 `EDITION` 在 standard 构建里就是常量 'standard'，
// 用到它的分支会被 Rollup 当死代码删掉（治理视图因此根本不进 standard 产物）。

/** 当前构建的版本名；没给 VITE_EDITION 时按 standard（宁可不显示，也不误显示管理面）。 */
export const EDITION: 'standard' | 'enterprise' =
  import.meta.env.VITE_EDITION === 'enterprise' ? 'enterprise' : 'standard'

export const isEnterprise: boolean = EDITION === 'enterprise'

/** 管理员模式状态（后端 admin.break_glass.status 的原样结构）。 */
export type BreakGlassState = {
  active: boolean
  token_id?: string | null
  admin_id?: string | null
  reason?: string | null
  issued_at?: number | null
  expires_at?: number | null
  remaining_seconds?: number
  ttl_minutes?: number
  banner?: {
    kind: string
    dismissible: boolean
    reason: string
    admin_id: string
    remaining_seconds: number
    expires_at: number
  } | null
}

/** 治理方法名。写成常量再传变量：端上契约扫描只认「调用点第一个实参是字面量」，
 *  这样接线期不会把还没进方法表的名字算成调用点。 */
export const ADMIN_METHODS = {
  overview: 'admin.overview',
  instances: 'admin.instances.list',
  breakGlassStatus: 'admin.break_glass.status',
  breakGlassEnter: 'admin.break_glass.enter',
  breakGlassExit: 'admin.break_glass.exit',
  crossUserList: 'admin.cross_user.list',
  crossUserRead: 'admin.cross_user.read',
  handoverPlan: 'admin.handover.plan',
  handoverRun: 'admin.handover.run',
} as const

export type AdminMethod = (typeof ADMIN_METHODS)[keyof typeof ADMIN_METHODS]

/** 管理面调用函数（CoreClient.request 的形状）；注入而不是直接 import，standard 产物就不会带上管理面依赖。 */
export type AdminRpc = (method: string, params?: Record<string, unknown>) => Promise<unknown>

/** 本机实例摘要（后端 discovery.list_instances 的一行）。 */
export type InstanceRow = {
  user: string
  home?: string
  data_dir?: string
  version?: string | null
  last_seen?: number | null
  idle_seconds?: number | null
  present?: boolean
}

/** 四个治理视图的键（Admin Console 只留这四块，砍掉日常编码主视图）。 */
export const GOVERNANCE_VIEWS = ['instances', 'handover', 'cross_user_readonly', 'policy_and_audit'] as const
export type GovernanceView = (typeof GOVERNANCE_VIEWS)[number]
