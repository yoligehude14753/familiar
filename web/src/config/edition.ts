// 版本门控（WP-01，规范 §2.2 契约 D / §3 WP-01）：前端只做两件事——构建期按 VITE_EDITION 定版本，运行期按版本裁剪路由与入口。
// standard（默认）：零管理员 UI 的常规版本。前端不存在 /admin/* 企业版路由，也没有「管理」「审计」「实例」入口，Admin Console 组件不进包。
// enterprise：额外的企业版治理平面（独立 Admin 进程、Break-Glass 显式切换、跨用户只读巡检 + 哈希链审计、只读全局合规策略），权限平面见规范契约 D。
// 口径：读不到、空串、拼错一律回落 standard —— 硬门控默认关，不能因为构建变量写错就把常规版本变成企业版。
export type Edition = 'standard' | 'enterprise'

/** 合法取值（构建期 vite.config.ts 用它做硬失败判定，与运行期同一套口径） */
export const EDITIONS: readonly Edition[] = ['standard', 'enterprise']

/**
 * 纯函数：把 VITE_EDITION 的原始值解析成版本。给单测直接用，不碰 import.meta。
 * 只有精确的 'enterprise' 才是企业版；'ENTERPRISE'、'enterprise '、'true' 这类都当非法值回落 standard。
 */
export function parseEdition(raw: unknown): Edition {
  return raw === 'enterprise' ? 'enterprise' : 'standard'
}

/**
 * 读构建期注入的 VITE_EDITION。
 * 两个坑都要兜住：① node 里跑单测时没有 import.meta.env（rolldown 不做 define），直接点下去会抛 TypeError；
 * ② try 里保留 import.meta.env.VITE_EDITION 这个原样的静态写法，vite 构建期才会把它替换成字面量（换成变量间接访问就替换不到了）。
 */
function rawEdition(): unknown {
  try { return import.meta.env.VITE_EDITION } catch { return undefined }
}

/** dev 构建开关：同样只在原样静态写法下才能被替换；node 单测里取不到当 false */
function devBuild(): boolean {
  try { return import.meta.env.DEV === true } catch { return false }
}

const RAW = rawEdition()

/** 当前构建的版本：模块加载时定一次，运行期不切换（包内容在构建期已经决定） */
export const EDITION: Edition = parseEdition(RAW)

/** 是否企业版；standard 下恒 false（所有企业版入口、路由都挂在这个判定后面） */
export function isEnterprise(): boolean {
  return EDITION === 'enterprise'
}

if (devBuild() && RAW !== undefined && RAW !== '' && !EDITIONS.includes(RAW as Edition)) {
  console.warn(`[edition] VITE_EDITION=${String(RAW)} is not one of ${EDITIONS.join(' | ')}, using standard`)
}

declare global {
  // 只声明确实会读到的三个字段：仓库没装 vite/client 类型（tsconfig 的 types 是空数组），这里自带一份最小环境类型。
  // VITE_GROUP 是团队开关（src/config/group.ts 静态读它）：声明只放这一处 —— 两个 declare global 里的 env 形状不一致会 TS2717。
  // 将来要是引入 vite/client，删掉这段即可（同名字段会被合并冲突）。
  interface ImportMeta {
    readonly env: { readonly DEV?: boolean; readonly VITE_EDITION?: string; readonly VITE_GROUP?: string }
  }
}
