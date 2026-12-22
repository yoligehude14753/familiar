// 浏览器从公网 / 中继打开一台 Familiar、手里又没有凭据时：先放中性占位，登录失败后整屏给「要一条加入链接」（components/ReconnectGate.tsx）。
// 判断只看路线类型，不认具体主机：Core 的 /v1/health 带 new_device: "invite"（公网入口上新设备要加入链接）就算；老 Core 没这个字段时按地址类型（public / relay）兜底。
// 局域网 / 本机 / Tailscale 和 App 壳内先照常试本机免登录（不需要占位）。纯函数，node 单测可直接 import。
import { urlKind } from './client'

export type HealthHint = { new_device?: string } | null | undefined

let last: HealthHint
/** main.tsx 拿到 /v1/health 时记一下，后面判断用 */
export const rememberHealth = (h: HealthHint) => { last = h }
export const lastHealth = () => last

/** 这个入口上没登录过的访问者要不要先看说明页（不自动申请登录） */
export function needsInvite(base: string, health: HealthHint, native: boolean): boolean {
  if (native) return false
  if (health && typeof health === 'object' && health.new_device === 'invite') return true
  const k = urlKind(base)
  return k === 'public' || k === 'relay'
}

/** 浏览器里判登录态前要不要先放中性占位（线上冒烟 B6：未登录刷新时先闪出聊天首屏「晚上好 / 正在连接…」再切进门页）：
 *  还没问完 /v1/health（noCore 为 null），或这个入口是公网 / 中继（没保存的会话多半马上要出「要一条加入链接」）。
 *  已经有会话、已经出了加入页、连接失败过（要让「连不上」的页面出来）、在 App 壳里都不挡 */
export function holdBoot(o: { client: boolean; reconnect: boolean; failed: boolean; native: boolean; noCore: boolean | null; base: string; health: HealthHint }): boolean {
  if (o.client || o.reconnect || o.failed || o.native) return false
  return o.noCore === null || (o.noCore === false && needsInvite(o.base, o.health, false))
}

/** 点「换个地址」进分流页时当前在哪一页：分流页的「← 返回」回到那一页（线上冒烟 P0-1：没有回头的路） */
export type BackTo = 'reconnect' | 'connect'
export const backTarget = (v: { reconnect: boolean }): BackTo => (v.reconnect ? 'reconnect' : 'connect')
