// 首屏互装建议（Core home.install_hint，proto/CONTRACT.md「装完首屏」）：关掉 / 新设备接入后各端重拉
import { ccLink } from './clientConfig'
import { siteUrl } from './endpoints'
import { t } from './i18n'

export interface InstallHint { want: 'phone' | 'computer'; has: boolean; dismissed: boolean; show: boolean }

/** 加入链接的有效期（分钟）：统一 1 天（24 小时）——设置 › 设备 › 添加手机或电脑（Core PAIRING_TTL_S）、终端 `pam pair` / 安装命令（cli.py PAIR_TTL_S）、
 *  手机「发到电脑」（Android LINK_TTL_S）都是 86400 秒。装完人可能不在跟前，30 分钟太短。
 *  加入失败的一端看不出链接是谁生成的，文案仍写「最长」，对旧版本生成的链接也成立。
 *  数值 = Core PAIRING_TTL_MAX_S（86400 秒）；web/test/joinLinkTtl.test.ts 逐个核对 Core / CLI / Android 的值，改一处要一起改。 */
export const JOIN_LINK_MAX_MIN = 1440

/** 有效期怎么说：整小时按「24 小时」说，不足两小时按分钟说（文案里别出现「最长 1440 分钟」） */
export const joinLinkTtlText = () =>
  JOIN_LINK_MAX_MIN >= 120 && JOIN_LINK_MAX_MIN % 60 === 0 ? t('{0} 小时', JOIN_LINK_MAX_MIN / 60) : t('{0} 分钟', JOIN_LINK_MAX_MIN)

export const INSTALL_HINT_EVENTS = ['home.updated', 'devices.updated']

/** 网页这一端建议装什么：电脑上（浏览器、Mac / Windows 壳）建议装手机；手机浏览器里打开的不出卡（手机 App 自己出「在电脑上也装」） */
export const hintWant = (family: 'phone' | 'computer'): 'phone' | null => (family === 'computer' ? 'phone' : null)

/** 公开下载页（同 lib/agentPrompt.ts DOC_BASE；那边连着整份安装说明，主包不引它）：不带种子，英文版加 lang=en。Core 能经 client.toml links.download 换掉 */
export const DOWNLOAD_URL = siteUrl('/download')
export const downloadHref = () => ccLink('download', DOWNLOAD_URL)
export const downloadUrl = (lang: 'zh' | 'en') => {
  const u = downloadHref()
  return lang === 'en' ? u + (u.includes('?') ? '&' : '?') + 'lang=en' : u
}

/** 点了关掉、请求还没回来时先藏起来 */
export const hidden = (h: InstallHint): InstallHint => ({ ...h, dismissed: true, show: false })
