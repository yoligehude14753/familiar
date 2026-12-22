// 设备页「确认」那一行和通知里的来源说法用的纯函数（登录审批弹窗、6 位跨设备确认已物理删除，这里只剩展示用的映射）。
// node 单测可直接 import：web/test/privateGate.test.ts。
import { t } from './i18n'

/** 设备页「确认」记录 / auth.events.list 里一条事件的来源：Core 给 route 字符串 */
export type Routed = { route?: string | null }

const ROUTE: Record<string, string> = { public: t('公网'), relay: t('远程连接'), lan: t('局域网'), tailscale: t('Tailscale'), local: t('本机') }

/** 请求 / 事件从哪条路来：公网 / 中继 / 局域网…；Core 判断不了（或老记录没给）为「不确定」 */
export const routeLabel = (r: Routed) => ROUTE[r.route ?? ''] ?? t('不确定')

/** 设备页「确认」一行：由 Mac 在 5月3日 14:02 允许（经公网）；没有记录为 null */
export function approvedText(a: { by_name?: string | null; by_node_id: string; at: number; route?: string | null } | null | undefined, when: (ms: number) => string) {
  if (!a) return null
  const by = a.by_name?.trim() || t('一台已登录设备')
  const via = ROUTE[a.route ?? '']
  return via ? t('由 {0} 在 {1} 允许（经{2}）', by, when(a.at), via) : t('由 {0} 在 {1} 允许', by, when(a.at))
}
