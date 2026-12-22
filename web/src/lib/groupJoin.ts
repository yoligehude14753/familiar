// 启动时地址栏里的两种链接怎么处理（变体契约「统一行为」）——注意这两种**不是一回事**：
//   ① `#join=` / `?join=`：把浏览器加入一台 Core 的配对入口（lib/join.ts → joinWithLink，走名册 / claim，全靠 core 模块）。
//      它**不属于 Group**：无团队版（VITE_GROUP=0）照样要能用，所以两种构建都照既有做法擦地址栏 + 正常兑换。
//   ② 团队邀请 `familiar://invite#<token>`（落到 H5 就是 `#invite=` / `?invite=`）：`member.join` 的兑换口，纯 Group 功能。
//      无团队版只擦地址栏 + 画一页固定说明（components/NoGroupJoin.tsx），不发 RPC、不建 WebSocket、不写失败日志、不弹 toast；
//      有团队版不走这条启动分支（兑换在 pages/JoinTeam.tsx）。
// 这里只做「该走哪条」的纯判定，兑换/渲染在 main.tsx；单独一个文件是为了能被 node 单测直接跑（不 import React）。
import { groupEnabled } from '../config/group'
import { takeHashJoinLink, takeInviteLink } from './join'

export type BootJoin =
  /** 地址栏里既没有 #join= 也没有团队邀请 */
  | { kind: 'none' }
  /** 配对加入链接：两种构建都照旧兑换（给 main.tsx 的 joinWithLink） */
  | { kind: 'join'; link: string }
  /** 无团队版碰到团队邀请：地址栏已经擦干净，只画固定说明页 */
  | { kind: 'no_group' }

/** 纯判定：给定两条链接与开关，这次启动该怎么走（两条链接的「擦地址栏」由调用方先做完）。
 *  join 不看开关（配对是 core 能力）；只有「无团队版 + 团队邀请」才落到固定页。 */
export function bootJoinOf(joinLink: string | null, inviteLink: string | null, enabled: boolean): BootJoin {
  if (!enabled && inviteLink) return { kind: 'no_group' }
  return joinLink ? { kind: 'join', link: joinLink } : { kind: 'none' }
}

/**
 * 取地址栏里的链接并判定。必须在 main.tsx 模块加载时就调用：晚了 hash 已经被路由读走了。
 * 团队邀请只在无团队版才取（有团队版的 invite 归 pages/JoinTeam.tsx，这里不能顺手把地址擦了）。
 */
export function takeBootJoin(enabled: boolean = groupEnabled): BootJoin {
  const joinLink = takeHashJoinLink()
  const inviteLink = enabled ? null : takeInviteLink()
  return bootJoinOf(joinLink, inviteLink, enabled)
}
