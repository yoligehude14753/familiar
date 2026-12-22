// 称呼的纯逻辑（components/Naming.tsx 用）：随机候选、设置页有没有改动、设备信息，以及「连上后静默标记一次」。
// 测试：web/test/naming.test.ts
// 首启那一屏（namingGate）和两组多选（entry / picks）随口令一起删掉：naming.set 现在只由 silentNamingFor 静默发一次。
import { lang } from './i18n'

const ASKED_KEY = 'pam.naming_asked'
/** 本机记的那一份：发过一次就不必每次重连都打接口（Core 也幂等） */
export const namingAsked = () => { try { return localStorage.getItem(ASKED_KEY) === '1' } catch { return false } }
export const markNamingAsked = () => { try { localStorage.setItem(ASKED_KEY, '1') } catch { /* 存不上就下次再发一遍 */ } }

/** 下一个随机候选：不重复眼下显示的名字（输入框空着时就是占位的默认名）和上一次给过的，列表轮完再洗一遍。
 *  Core 的候选里带默认名（mili），只比输入框的值时第一次可能随机到「mili」——看起来点了没反应（bugs-0.3.9.3 MC21） */
export function nextPick(list: string[], shown: string, used: string[]): string {
  const pool = list.filter((x) => x !== shown && !used.includes(x))
  const from = pool.length ? pool : list.filter((x) => x !== shown)
  return from.length ? from[Math.floor(Math.random() * from.length)] : shown
}

/** 设置页「保存」可不可点：要保存的两个名字（空 = 默认）和 Core 现在记的不一样才算改过 */
export function namingChanged(saved: { user: string; assistant: string }, next: { user: string; assistant: string }): boolean {
  return saved.user.trim() !== next.user.trim() || saved.assistant.trim() !== next.assistant.trim()
}

/** Mac 壳在 __PAM_NATIVE__.account_name 给系统账户全名：「怎么称呼你」的默认值，也随 naming.set 当 hint 带过去 */
const MAX_HINT = 20
export const nativeHint = (): string => {
  const w = typeof window === 'undefined' ? undefined : (window as any).__PAM_NATIVE__
  return String(w?.account_name || '').trim().slice(0, MAX_HINT)
}
/** naming.get / naming.set 共用的那几项：语言 + 系统名提示（没有就不带） */
export const namingParams = () => ({ lang, hint: nativeHint() || undefined })

/** 静默标记「问过了」时带给 Core 的整份参数：设备信息 + 系统名提示 + 语言（不再带任何多选答案） */
export const namingSetParams = (platform: NamingPlatform) => ({ ...namingParams(), device: deviceInfo(platform) as unknown as { timezone: string; locale: string; platform: NamingPlatform; model: string } })

export type NamingPlatform = 'macos' | 'ios' | 'windows' | 'web'
/** 发一次就够：`request` 只用到这一条（CoreClient 也满足），node 测试能塞假的 */
type NamingClient = { request: (method: string, params?: Record<string, unknown>) => Promise<unknown> }
/** 连上后静默标记一次：Core 记下 naming_asked，各端都不再问。失败不下结论（下次连上再发，Core 幂等） */
export async function silentNamingFor(c: NamingClient, platform: NamingPlatform): Promise<boolean> {
  if (namingAsked()) return false
  try {
    await c.request('naming.set', namingSetParams(platform))
    markNamingAsked()
    return true
  } catch { return false }
}

/** 不用问就知道的设备信息（§B.1），随 naming.set 带给 Core：时区、语言、平台（Mac 壳 / iPhone 壳 / Windows 壳 / 浏览器）；机型浏览器拿不到，留空 */
export function deviceInfo(platform: NamingPlatform): { timezone: string; locale: string; platform: string; model: string } {
  let timezone = ''
  try { timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || '' } catch { /* 拿不到就不带 */ }
  return { timezone, locale: (typeof navigator !== 'undefined' && navigator.language) || '', platform, model: '' }
}
