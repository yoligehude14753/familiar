// 设置 › 设备 › 登录记录（auth.events.list）：每条事件说成一句话（谁 / 什么设备 / 什么路径 / 何时由 UI 另加），不显示 IP 和令牌。
// 口令、恢复码、6 位跨设备确认都已物理删除，对应的 kind 一并删掉：Core 不再发，端上也不再认。
// 测试：web/test/loginEvents.test.ts
import { t } from './i18n'

export type LoginEvent = {
  id: number; at: number; kind: string; node_id: string | null; name: string; platform: string | null
  method: string | null; route: string | null; by_name: string
}
/** auth.events.list 的回包。guard（口令登录暂停到什么时候）随口令一起删除，不再有这个字段 */
export type EventsList = { events: LoginEvent[]; this_node_id?: string | null }

const METHOD: Record<string, string> = {
  approved: t('已登录设备的确认'), claim: t('一次性口令'), local: t('本机'),
}
const ROUTE: Record<string, string> = { local: t('本机'), lan: t('局域网'), tailscale: t('Tailscale'), public: t('公网'), relay: t('远程连接') }
const PLATFORM: Record<string, string> = { android: t('安卓设备'), ios: t('iPhone'), macos: t('Mac'), windows: t('Windows 电脑'), web: t('浏览器') }

/** 事件里设备的称呼：有名字用名字，没有按平台说「一台安卓设备」 */
export const eventWho = (e: LoginEvent) => e.name?.trim() ? `“${e.name.trim()}”` : t('一台{0}', PLATFORM[e.platform ?? ''] ?? t('设备'))

/** 只补充动作里没说过的登录方式、网络和确认人。 */
export function eventVia(e: LoginEvent): string | null {
  const parts = [METHOD[e.method ?? ''], ROUTE[e.route ?? ''], e.by_name?.trim() ? t('由 {0} 允许', e.by_name.trim()) : ''].filter(Boolean).filter((x, i, a) => a.indexOf(x) === i) // 方式和路径同一个词（本机，本机）只留一个
  return parts.length ? parts.join(t('，')) : null
}

/** 一条事件的一句话；不认识的 kind（新 Core 加的）返回 null，界面不显示 */
export function eventText(e: LoginEvent): string | null {
  const who = eventWho(e)
  switch (e.kind) {
    case 'device_joined': {
      const via = eventVia(e)
      if (e.method === 'device_secret' || e.method === 'device') {
        return via ? t('{0}已重新连接（{1}）', who, via) : t('{0}已重新连接', who)
      }
      if (e.method === 'pairing') {
        return via ? t('{0}已通过链接配对（{1}）', who, via) : t('{0}已通过链接配对', who)
      }
      if (e.method === 'local' || e.method === 'open') {
        return via ? t('{0}已登录（{1}）', who, via) : t('{0}已登录', who)
      }
      return via ? t('{0}加入了（{1}）', who, via) : t('{0}加入了', who)
    }
    case 'logout': return t('{0}退出了登录', who)
    case 'logout_others': return t('{0}让其他设备全部退出了登录', who)
    case 'device_removed': return t('{0}被移除了', who)
    default: return null
  }
}

/** 列表只显示认得出的事件 */
export const visibleEvents = (list: LoginEvent[]) => list.filter((e) => eventText(e) !== null)
