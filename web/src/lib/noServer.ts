// 首次分流页「我没有服务器」里「用电脑当本机核」那一格给什么（原则 1：以 Web 为准，Mac / Windows 壳、Android 照它对齐）：
// 壳里能装本机核 → 「在这台电脑上运行」（RunHere），不再摆别的系统的按钮；浏览器里按系统给对应的下载；Linux 电脑没有客户端，说清只能用服务器。
// 纯函数，测试：web/test/noServer.test.ts
import { siteUrl } from './endpoints'

export type LocalCoreOffer =
  | { k: 'run-here' }                         // 壳里有本机核
  | { k: 'none' }                             // 壳里但这个壳装不了本机核：不摆按钮
  | { k: 'download'; os: 'mac' | 'windows' | 'any' }
  | { k: 'linux' }

export function localCoreOffer(o: { native: boolean; localCore: boolean; ua: string }): LocalCoreOffer {
  if (o.native) return o.localCore ? { k: 'run-here' } : { k: 'none' }
  const ua = o.ua
  if (/Android|iPhone|iPad/i.test(ua)) return { k: 'download', os: 'any' } // 手机浏览器里：先去下载页给电脑装
  if (/Macintosh|Mac OS X/i.test(ua)) return { k: 'download', os: 'mac' }
  if (/Windows/i.test(ua)) return { k: 'download', os: 'windows' }
  if (/Linux|X11|CrOS/i.test(ua)) return { k: 'linux' }
  return { k: 'download', os: 'any' }
}

export const DOWNLOAD_URL = siteUrl('/download')
