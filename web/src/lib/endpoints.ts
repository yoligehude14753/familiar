// 出厂地址（官方站点 / 官方连接服务）：开源后别人要换成自己的，只改配置表（docs/config-table.md）里的变量，不在别处写域名。
// 网页端读不了文件，所以只有「构建时」这一个来源：vite.config.ts 从构建配置文件（构建配置文件，没有就用配置表默认值）取 PAM_SITE_URL / PAM_RELAY_URL / PAM_RELAY_JOIN_TOKEN 打进包里；
// 没有运行时设置、没有 localStorage 那一层。设置页的「自建连接地址」写的是 Core 的 familiar.env（relay.custom.set），不在网页里另存一份。
// 下面的 DEFAULT_* 只是不经过 vite（单元测试直接跑）时的兜底，和配置表默认值一致（core/tests/test_config_table.py 守着）。
// 用法：SITE_URL / siteUrl('/download')；relayUrl()；relayJoinToken()。
declare const __PAM_SITE_URL__: string
declare const __PAM_RELAY_URL__: string
declare const __PAM_RELAY_JOIN_TOKEN__: string
declare const __PAM_SHARE_RELAY_URL__: string

export const DEFAULT_SITE_URL = 'https://familiar.yoliyoli.uk'
export const DEFAULT_RELAY_URL = 'https://relay.yoliyoli.uk'
export const DEFAULT_SHARE_RELAY_URL = 'https://share.yoliyoli.uk'
const DEFAULT_JOIN_TOKEN = 'familiar-join-v1'

const trim = (s: string) => s.trim().replace(/\/+$/, '')
/** 只收 https://域名（本机回环可用 http）；不带账号、路径、查询。合格返回规范化后的地址，否则 null */
export function checkServiceUrl(raw: unknown): string | null {
  if (typeof raw !== 'string') return null
  const s = trim(raw)
  let u: URL
  try { u = new URL(s) } catch { return null }
  const loop = u.hostname === 'localhost' || u.hostname === '127.0.0.1' || u.hostname === '[::1]'
  if (u.protocol !== 'https:' && !(u.protocol === 'http:' && loop)) return null
  if (!u.hostname || u.username || u.password || u.search || u.hash || !(u.pathname === '' || u.pathname === '/')) return null
  return u.origin
}
const built = (v: string) => (v ? checkServiceUrl(v) : null)
const g = <T>(f: () => T, d: T): T => { try { return f() } catch { return d } }

/** 公开站点（下载页、安装命令、口令页）；站点只有构建时注入，没有运行时设置 */
export const SITE_URL = built(g(() => __PAM_SITE_URL__, '')) ?? DEFAULT_SITE_URL
export const siteUrl = (path = '') => SITE_URL + path
/** 官方默认站点地址写在文案 / 链接字面量里的（和 Android 资源、Mac 页面同一份文案）：构建时换了站点，开头这一段就换成它，其余路径原样 */
export const rebaseSite = (url: string) => (SITE_URL !== DEFAULT_SITE_URL && url.startsWith(DEFAULT_SITE_URL) ? SITE_URL + url.slice(DEFAULT_SITE_URL.length) : url)
/** 整段文案里的官方站点地址（含只写了主机名的）换成注入的站点；没注入 = 原样 */
export const rebaseText = (s: string) => (SITE_URL === DEFAULT_SITE_URL ? s : s.split(DEFAULT_SITE_URL).join(SITE_URL).split(new URL(DEFAULT_SITE_URL).host).join(new URL(SITE_URL).host))
/** 构建时注入的中继地址（没注入 = 内置默认） */
export const BUILT_RELAY_URL = built(g(() => __PAM_RELAY_URL__, '')) ?? DEFAULT_RELAY_URL

/** 当前用的中继地址（构建时注入的，没注入 = 默认） */
export const relayUrl = (): string => BUILT_RELAY_URL
/** 共享算力通道（网页在装 Familiar 之前预检朋友口令用）：构建时注入的第一个地址；没注入 = 默认；写成空 / 不合格 = ''（不预检） */
export const shareRelayUrl = (): string => {
  const raw = g<string | undefined>(() => __PAM_SHARE_RELAY_URL__, undefined)
  return raw === undefined ? DEFAULT_SHARE_RELAY_URL : (built(raw.trim().split(/\s+/)[0] || '') ?? '')
}
/** 中继 /join 的登记口令：构建时注入的；没注入或为空 = 历史兼容口令（旧中继、新中继都放行） */
export const relayJoinToken = (): string => g(() => __PAM_RELAY_JOIN_TOKEN__, '').trim() || DEFAULT_JOIN_TOKEN
