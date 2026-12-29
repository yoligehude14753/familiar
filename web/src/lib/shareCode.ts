// 共享算力口令（proto/CONTRACT.md「共享算力 v1」）：FAMILIAR-XXXX-XXXX-XXXX-XXXX，Crockford base32。
// 口令的格式与归一化不在这个文件里：前缀、本体长度、分组、归一化顺序都在 proto/codes.json，由 ops/ci/gen_codes.py 生成
// codes.generated.ts（findCode / shortCode 的写法都按那份常量拼，改前缀只改契约一处）。
// findCode 从任意文字（转发来的邀请话）里找出口令；readClipboardCode 读剪贴板：Mac 壳走原生（只回口令，不把剪贴板原文给页面），
// 浏览器只在已授权读剪贴板时读（不弹授权框）。点过 × 或已兑换的口令记在 localStorage，不再提示。
// 「接受算力分享」确认框同一个口令只问一次：stashPendingCode / pendingToAsk / markAsked / askPendingOnce（main.tsx 用）。
// 用法：findCode('用 Familiar 打开 FAMILIAR-7KQ2-…') → 'FAMILIAR-7KQ2-…' | null；await readClipboardCode()；dismissCode(code)
import { isIosShell, isMacShell, isWindowsShell, nativeCall, nativePost } from './bridge'
import { t as tr } from './i18n'
import { siteUrl } from './endpoints'
import { GROUP, LEGACY_PREFIXES, PREFIX, findCode, formatCode, normalizeCode } from './codes.generated'

export { findCode, formatCode, normalizeCode } from './codes.generated'

/** 口令前缀全集：当前前缀 + 历史前缀（改名前的旧包发出去的那一版前缀）。历史前缀只有一处真源
 *  （core/src/pam/data/pre_rename_identity.json 的 share_code_prefixes，由 ops/ci/gen_codes.py 生成到 codes.generated 的 LEGACY_PREFIXES）：
 *  P1-1 的契约是「输入宽容、输出规范」——老用户手里的旧口令照收不误，展示 / 复制 / 深链一律规范化成当前前缀。 */
const PREFIXES: readonly string[] = [PREFIX, ...LEGACY_PREFIXES]
/** 剥前缀只剥一次，长前缀优先：防止「当前前缀 + 旧前缀」叠着写的输入被连剥两次凑出伪口令 */
const STRIP_ORDER = [...PREFIXES].sort((a, b) => b.length - a.length)
/** 拼正则用（前缀里没有正则元字符，转义只为以后加前缀时不炸） */
const PREFIX_ALT = STRIP_ORDER.map((p) => p.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')

/** 任何已知前缀（当前 / 历史）的口令 → 当前前缀的展示形（FAMILIAR-XXXX-XXXX-XXXX-XXXX）；认不出返回 null。
 *  先剥前缀、再交给 codes.generated 的 normalizeCode 折 O/I/L：顺序和 Core codes.norm 一致
 *  （反过来会把前缀里的 I/L 折成 1，历史前缀就永远剥不掉）。 */
export function canonCode(raw: unknown): string | null {
  // 连字符不限于 ASCII：U+2010…U+2013、U+2212、U+FF0D（全角 －）都当连字符折掉——屏幕 / 转发文本里
  // 口令常被换成 U+2011（不断行连字符），全角输入法打出来的是 U+FF0D。字符类与 codes.generated 的归一化、
  // Core codes._strip_space_dash 逐字一致；U+2014（em dash）与 U+FF0F（全角斜杠）不折。
  const s0 = typeof raw === 'string' ? raw.toUpperCase().replace(/[\s\-\u2010-\u2013\u2212\uFF0D]/g, '') : ''
  const pre = STRIP_ORDER.find((p) => s0.startsWith(p))
  const rest = pre ? s0.slice(pre.length) : s0
  // 只剥一次：剥完还以任何已知前缀开头 = 抄进来的不是一串口令（当前前缀叠旧前缀、旧前缀叠当前前缀），不猜、不当成真的
  if (STRIP_ORDER.some((p) => rest.startsWith(p))) return null
  const body = normalizeCode(rest)
  return body ? formatCode(body) : null
}

/** 这一份网页属于哪一档（profiles/<档>.toml 的 identity.profile：open / official-cn / official-global）。
 *  构建时按 FAMILIAR_PROFILE 编译，档由构建配置文件定（scripts/lib/build_env.mjs、web/vite.config.ts）；
 *  没有注入（不是按档构建的、本地单元测试）就当空串，链接里不带 channel——站点那边回落到 identity.js 的 default。
 *  用 typeof 而不是直接读：没注入的构建里那个标识符根本不存在，直接读会在运行时抛 ReferenceError（整页白屏）。 */
declare const __PAM_PROFILE__: string
export function shareChannel(): string {
  return (typeof __PAM_PROFILE__ === 'string' ? __PAM_PROFILE__ : '').trim()
}

/** 口令页：邀请文字里的链接，口令跟在 # 后（site/public/s.html，不发给服务器）；没装 Familiar 的人点开看是什么、怎么装。
 *  档位放在 ?channel=（必须在 # 前面）：口令页按它选这一档的深链 scheme（site/public/_site/site.js 的 deepLinkScheme），
 *  不带就是站点默认的 open 档——官方包的用户点「在 Familiar 里打开」会拉起一个不存在的 scheme，点了没反应。 */
export function sharePageUrl(): string {
  const channel = shareChannel()
  return siteUrl('/s' + (channel ? '?channel=' + encodeURIComponent(channel) : '') + '#')
}

const SEEN_KEY = 'pam.share.seen'
const PENDING_CODE_KEY = 'pam.share.pending'

/** 启动时剪贴板识别到的口令（2.4）：存入 localStorage，Core 就绪后先问一次（askPendingOnce）再兑换（4.4） */
export function savePendingCode(code: string) {
  try { localStorage.setItem(PENDING_CODE_KEY, code) } catch { /* ignore */ }
}
export function getPendingCode(): string | null {
  try { return localStorage.getItem(PENDING_CODE_KEY) } catch { return null }
}
export function clearPendingCode() {
  try { localStorage.removeItem(PENDING_CODE_KEY) } catch { /* ignore */ }
}

/** 暂存一个待确认的口令（剪贴板 / 口令链接 / Mac 壳记下的）；已处理过的不存，返回 false */
export function stashPendingCode(code: string): boolean {
  if (isDismissed(code)) return false
  savePendingCode(code)
  return true
}
/** 现在该不该弹「接受算力分享」：返回要弹的口令；暂存的口令已处理过（旧版本留下的、在设置里手动加过的）就顺手清掉 */
export function pendingToAsk(): string | null {
  const code = findCode(getPendingCode())
  if (!code || isDismissed(code)) { if (getPendingCode() != null) clearPendingCode(); return null }
  return code
}
/** 这个口令已处理（确认框已显示，或 Core 说已经加过）：记进清单、清掉暂存，Mac 壳那份暂存也清掉并记进它的清单（启动读剪贴板时不再认这个口令） */
export function markAsked(code: string) {
  dismissCode(code)
  if (findCode(getPendingCode()) === code) clearPendingCode()
  nativePost({ type: 'share.pending.clear', handled: code })
}
/** 这个口令没兑换成（网络 / 通道临时用不了，用户点了「稍后再说」）：不算处理过——从已处理清单里拿掉、重新暂存（localStorage + 壳那份），
 *  下次启动 / 重连时「接受算力分享」框再问一次；直到兑换成功或用户主动放弃（点取消、返回、换口令）才不再问 */
export function unhandleCode(code: string) {
  try { localStorage.setItem(SEEN_KEY, JSON.stringify(seen().filter((x) => x !== code))) } catch { /* 存不上就算了 */ }
  savePendingCode(code)
  nativePost({ type: 'share.pending.set', code })
}
let asking: string | null = null
/** 连上 Core 后（每次重连都会调）/ 已连着时收到口令链接：同一个口令只问一次。返回要显示确认框的口令（此时已记为已处理：
 *  之后接受、取消、兑换失败、点外面、切到后台、刷新、退出，下次启动 / 重连都不会再弹）；没有要问的返回 null。
 *  known(code)：Core 是否已经加过这个口令（models.share_known）；出错 / 旧 Core 不认识按没加过 */
export async function askPendingOnce(known: (code: string) => Promise<boolean>): Promise<string | null> {
  const code = pendingToAsk()
  if (!code || asking === code) return null
  asking = code
  let has = false
  try { has = await known(code) } catch { /* 按没加过 */ } finally { asking = null }
  if (pendingToAsk() !== code) return null // 等 Core 回话期间已在别处处理了
  markAsked(code)
  return has ? null : code
}

/** 输入框里写了东西、但认不出口令（兑换键会灰掉）：框下要说口令长什么样。空着不算（同 Android ShareCode.badFormat） */
export const badCodeFormat = (text: string | null | undefined): boolean => !!(text || '').trim() && findCode(text) == null

/** 前缀的整段（非捕获）：后面拼 -XXXX 时 '-' 属于这一组，不会只粘到最后一个候选前缀上 */
const PREFIX_GROUP = '(?:' + PREFIX_ALT + ')'

/** 缩短显示：留第一组和最后一组（FAMILIAR-7KQ2-…-R3WB）；旧前缀同样缩 */
const SHORT_RE = new RegExp('^(' + PREFIX_GROUP + '-\\w{' + GROUP + '})(?:-\\w{' + GROUP + '})+-(\\w{' + GROUP + '})$', 'i')
export function shortCode(code: string) { return code.replace(SHORT_RE, '$1-…-$2') }

function seen(): string[] {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(SEEN_KEY) || '[]')
    return Array.isArray(parsed) ? parsed.filter((item): item is string => typeof item === 'string') : []
  } catch { return [] }
}
export const HANDLED_EVENT = 'pam:share-code-handled'
export function dismissCode(code: string) {
  try { localStorage.setItem(SEEN_KEY, JSON.stringify([code, ...seen().filter((x) => x !== code)].slice(0, 50))) } catch { /* 存不上就算了 */ }
  // 聊天页的口令提示条听这个：确认框弹出 / 在别处加过以后，提示条跟着收起（S29）
  try { window.dispatchEvent(new CustomEvent(HANDLED_EVENT, { detail: code })) } catch { /* 非浏览器环境（单测） */ }
}
export const isDismissed = (code: string) => seen().includes(code)

// 首次分流页上点了「返回 / 换一个口令」的口令：剪贴板里还留着它也不再把人拉回「朋友分享了算力给你」（网页冒烟 P0-2：口令一暂存就永远被劫持）。
// 用户自己重新粘贴这个口令时（acceptDeclined）解除。最近 20 个，存 localStorage pam.share.declined
const DECLINED_KEY = 'pam.share.declined'
function declined(): string[] { try { const v = JSON.parse(localStorage.getItem(DECLINED_KEY) || '[]'); return Array.isArray(v) ? v : [] } catch { return [] } }
export function declineCode(code: string) {
  try { localStorage.setItem(DECLINED_KEY, JSON.stringify([code, ...declined().filter((x) => x !== code)].slice(0, 20))) } catch { /* 存不上就算了 */ }
}
export function undeclineCode(code: string) {
  try { localStorage.setItem(DECLINED_KEY, JSON.stringify(declined().filter((x) => x !== code))) } catch { /* ignore */ }
}
export const isDeclined = (code: string | null | undefined): boolean => !!code && declined().includes(code)

/** 读剪贴板里的口令；读不了、没有、已提示过都返回 null */
export async function readClipboardCode(opts: { ignoreDismissed?: boolean } = {}): Promise<string | null> {
  let code: string | null = null
  const n = await nativeCall<{ code?: string | null; from?: string | null }>({ type: 'clipboard.share_code' })
  if (n) {
    // 新壳回 { code, from }（署名单独给，不拼进 code）；老壳只回 code，署名还得从原文里找
    code = findCode(n.code)
    if (code) rememberFrom(n.from ? `${code}&from=${encodeURIComponent(n.from)}` : n.code ?? '')
  }
  else {
    try {
      const p = await (navigator as any).permissions?.query?.({ name: 'clipboard-read' })
      if (p?.state === 'granted') { const text = await navigator.clipboard.readText(); code = findCode(text); rememberFrom(text) }
    } catch { /* 不支持或没授权：不读 */ }
  }
  if (!code || (!opts.ignoreDismissed && isDismissed(code))) return null
  return code
}

/** 「粘贴」按钮（用户点击，可以弹授权）：先原生，再 Clipboard API */
export async function pasteCode(): Promise<string | null> {
  const n = await nativeCall<{ code?: string | null }>({ type: 'clipboard.share_code' })
  if (n) return findCode(n.code)
  try { return findCode(await navigator.clipboard.readText()) } catch { return null }
}

/** token 数显示：两种语言都写「200K」「10M」「10B」（用户 11-12：额度一律写 token 数，不写「万 / 亿」）；en 参数留着给老调用 */
export function fmtTokens(n: number | null | undefined, _en?: boolean): string {
  if (n == null) return tr('未提供')
  return n >= 1e9 ? `${+(n / 1e9).toFixed(2)}B` : n >= 1e6 ? `${+(n / 1e6).toFixed(1)}M` : n >= 1e3 ? `${+(n / 1e3).toFixed(1)}K` : String(n)
}

type T = (k: string, ...a: (string | number)[]) => string
/** 总量 / 每天这类额度：「10M token」（不再说「约几次对话」） */
export function fmtAmount(n: number, t: T, _en?: boolean): string {
  return t('{0} 额度', fmtTokens(n))
}

export function fmtDate(sec: number | null | undefined): string {
  if (!sec) return ''
  const d = new Date(sec * 1000)
  const p = (x: number) => String(x).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

/** 给分享方看的本机名字：Mac / 网页 */
export function deviceName(): string { return isWindowsShell() ? 'Windows' : isIosShell() ? 'iPhone' : isMacShell() ? 'Mac' : navigator.userAgent.includes('Android') ? 'Android' : 'Web' }

/** 头像字：中文名取最后一个字（老王→王），拉丁名取首字母（Yuki→Y）——Figma「11 共享算力」 */
export function avatarChar(name: string): string {
  const s = [...(name || '').trim()]
  if (!s.length) return '?'
  const cjk = s.filter((c) => /\p{Script=Han}/u.test(c))
  return cjk.length ? cjk[cjk.length - 1] : s[0].toUpperCase()
}

export type ShareMode = 'quota' | 'seat' | 'unlimited'
/** 方式标签：按 token 分 / 不限量（用户 11-11 定两种）；旧的席位照常显示。中继没给 mode、又看不出是按 token 时不显示 */
export function modeLabel(m: ShareMode | null | undefined, t: (s: string) => string): string {
  return m === 'quota' ? t('按额度') : m === 'seat' ? t('席位') : m === 'unlimited' ? t('不限量') : ''
}
/** 分享额度的预设档写法：10M / 100M / 10B */
export function fmtMB(n: number): string {
  // 不到 100 万的小额度（300 token 以前写成「0M」）：用 K / 原数，和 fmtTokens 一致
  if (n < 1e6) return fmtTokens(n)
  return n >= 1e9 ? `${+(n / 1e9).toFixed(2)}B` : `${+(n / 1e6).toFixed(2)}M`
}

/** 「我的分享号」显示成 4 位一组（k3m7-x7qa-p2wd-4hrb）；粘贴回来时去掉分隔 */
export function prettyId(id: string): string { return (id.match(/.{1,4}/g) || []).join('-') }
export function normId(s: string): string | null {
  const x = (s || '').toLowerCase().replace(/[\s-]/g, '')
  return /^[a-z2-7]{16}$/.test(x) ? x : null
}

/** 自定义总量：「10」+「B」→ 10_000_000_000；单位 M / B（用户 11-11：分享按 M / B 填） */
export const UNITS = { M: 1e6, B: 1e9 } as const
export function toTokens(v: string, unit: keyof typeof UNITS): number | null {
  const n = Number(v)
  return Number.isFinite(n) && n > 0 ? Math.round(n * UNITS[unit]) : null
}

// ---- 分享人署名（proto/CONTRACT.md share.create）：邀请链接 /s#<口令>&from=<署名>，口令页和「接受算力分享」框据此写「Hi，你的朋友<署名>送了你…」。
// 署名是链接自带的、没经中继核对；兑换后以中继回的 label 为准。只记最近 20 个口令的署名（localStorage pam.share.from）。
const FROM_KEY = 'pam.share.from'
const FROM_RE = /[#&?]from=([^&#\s]{1,240})/
/** 一行署名：去控制字符和尖括号、首尾空白，最多 20 字；空返回 null */
export function cleanFrom(s: string | null | undefined): string | null {
  const v = [...(s || '').replace(/[\u0000-\u001f\u007f<>]/g, '').trim()].slice(0, 20).join('').trim()
  return v || null
}
/** 文字 / 链接里 &from= 后面的署名 */
export function findFrom(text: string | null | undefined): string | null {
  const m = FROM_RE.exec(text || '')
  if (!m) return null
  try { return cleanFrom(decodeURIComponent(m[1].replace(/\+/g, ' '))) } catch { return null }
}
/** 邀请链接里的额度（口令页 site/public/s.html 据此写「送了你 10M 的算力」）：总量「10M」、只有每天额度「d10M」、不限量「u」；看不出额度给 null */
export function inviteAmount(mode: ShareMode | null | undefined, lim: { total_tokens?: number | null; daily_tokens?: number | null } = {}): string | null {
  if (mode === 'unlimited' || mode === 'seat') return 'u'
  return lim.total_tokens ? fmtMB(lim.total_tokens) : lim.daily_tokens ? 'd' + fmtMB(lim.daily_tokens) : null
}
/** 邀请链接：档位在 ?channel=，口令、署名、额度都在 # 后面，不发给服务器；没署名不带 &from=，没额度不带 &amt= */
export function inviteLink(code: string, from?: string | null, amt?: string | null): string {
  const f = cleanFrom(from)
  return sharePageUrl() + code + (f ? '&from=' + encodeURIComponent(f) : '') + (amt ? '&amt=' + amt : '')
}
function fromMap(): Record<string, string> { try { return JSON.parse(localStorage.getItem(FROM_KEY) || '{}') || {} } catch { return {} } }
/** 从剪贴板 / 口令链接的原文里记下「口令 → 署名」 */
export function rememberFrom(text: string | null | undefined) {
  const code = findCode(text), from = findFrom(text)
  if (!code || !from) return
  const m = { [code]: from, ...Object.fromEntries(Object.entries(fromMap()).filter(([k]) => k !== code).slice(0, 19)) }
  try { localStorage.setItem(FROM_KEY, JSON.stringify(m)) } catch { /* 存不上就显示「一位朋友」 */ }
}
export const fromOf = (code: string | null | undefined): string | null => (code ? fromMap()[code] ?? null : null)

/** share.list 里给分享方看的那部分（CONTRACT「共享算力 v1」share.list） */
export type ShareListing = {
  shares: { status: string; today_tokens?: number }[]
  relay?: { configured: boolean; connected: boolean }
  status?: ShareStatus
}
/** 模型页入口和分享页共用的状态（Core 算好放在 share.list.status；M14：入口写「未开启」、分享页写「已连接」） */
export type ShareStatus = { state: 'no_relay' | 'offline' | 'idle' | 'active'; active_shares: number; today_tokens: number }

/** 旧 Core 没给 status 时按同一规则从 shares / relay 推：优先级和 Core ComputeShare.state_of 严格同构
 *  （no_relay → 没有进行中的分享就是 idle → 有分享且连着才 active → 否则 offline）。
 *  先把 active 数看完再看 connected：0 份分享时旧 Core 本来就不连中继，按原顺序会误报 offline（F9 实锤缺陷）。 */
export function shareStatus(v: ShareListing): ShareStatus {
  if (v.status) return v.status
  const act = v.shares.filter((x) => x.status === 'active')
  const r = v.relay
  const state = !r || !r.configured ? 'no_relay' : !act.length ? 'idle' : r.connected ? 'active' : 'offline'
  return { state, active_shares: act.length, today_tokens: v.shares.reduce((n, x) => n + (x.today_tokens ?? 0), 0) }
}

/** 分享状态四态的一句话（和 Core state_of 一一对应，入口副标题和分享页「现在」那行共用）。
 *  offline 说「通道断开，重连中（已有分享暂停）」：通道正在退避重连，分享只是暂停，不是「连不上分享服务」这种终态。 */
export function shareStateText(st: ShareStatus['state'], t: T): string {
  if (st === 'no_relay') return t('没配分享服务')
  if (st === 'idle') return t('没有进行中的分享')
  if (st === 'active') return t('分享服务已连接')
  return t('通道断开，重连中（已有分享暂停）')
}
/** 四态下面那句解释：现在什么情况、用户该做什么（offline 明说会自动恢复，别让人以为要手动重开；active 不用解释） */
export function shareStateHint(st: ShareStatus['state'], t: T): string {
  if (st === 'no_relay') return t('还没设置通道，算力链接兑换不了。填你自己的通道地址。')
  if (st === 'idle') return t('现在没有进行中的分享，所以不用连通道。新建一份分享后会自动连上。')
  if (st === 'active') return ''
  return t('通道断开，正在自动重连；已有分享暂停，连上后自动恢复。')
}

/** 入口那一行的副标题：和分享页「现在」那行用同一套说法 */
export function shareStatusLine(s: ShareStatus, t: (k: string, ...a: (string | number)[]) => string, tokens: (n: number) => string): string {
  if (s.state === 'no_relay') return t('没配分享服务')
  if (s.state === 'offline') return t('通道断开，重连中（已有分享暂停）')
  if (s.state === 'idle') return [t('没有进行中的分享'), s.today_tokens ? t('今天共用了 {0}', tokens(s.today_tokens)) : ''].filter(Boolean).join(' · ')
  return [t('{0} 份分享', s.active_shares), t('今天共用了 {0}', tokens(s.today_tokens))].join(' · ')
}

/** 接收方那一行的名字：对方兑换时带来的称呼；没有（对方没设称呼、或是旧版兑换的）就按兑换先后叫「朋友 N」。
 *  不显示设备 id 尾号（MC8 回归：「设备尾号 rziwvp」不是人话），也不显示对方填的设备名 */
export function memberName(m: { name?: string; platform?: string; device?: string }, t: T, n?: number): string {
  if (m.name) return m.name // 对方兑换时带来的称呼（USER.md「称呼：」）
  if (n) return t('朋友 {0}', n)
  return m.platform ? t('{0} 上的朋友', m.platform) : t('一位朋友')
}

type HostCaps = { max_concurrency?: number; unlimited_max_concurrency?: number; max_members?: number }
/** 两种方式的并发都只能选 1 到 Core 给的上限（整台合计分出去的数，默认是机器名额的一半，N-D27-09）；旧 Core 只给 unlimited_max_concurrency */
export const concCap = (h?: HostCaps) => Math.max(1, h?.max_concurrency ?? h?.unlimited_max_concurrency ?? 1)
/** 新建时的默认并发：3，机器名额不够就到上限 */
export const defConc = (h?: HostCaps) => Math.min(3, concCap(h))
/** 人数上限（公开口令的最多几人、指定的人名单），Core 给的为准，Web / Android / Core 三处一致 */
export const maxPeople = (h?: HostCaps) => h?.max_members ?? 10

/** 兑换成功卡上「用完之后」那句（T-279，按这个人实际的来源写）：有自己的免费来源（平台 / 本机 / 局域网）才说换回原来的模型；
 *  只剩付费 key 的按「主力不可用时改不改用付费来源」的选择说；什么都没有就说用完就停 */
export function afterShareLine(sources: { id?: string; kind: string; enabled: boolean; paid?: boolean; state?: string | null }[], policy: string | null | undefined, t: T, self?: string | null): string {
  const dead = new Set(['invalid_token', 'revoked', 'kicked', 'expired'])
  if (sources.some((s) => s.enabled && !s.paid && s.id !== self && !(s.kind === 'share' && dead.has(s.state ?? '')))) return t('用完会自动换回你原来的模型')
  if (!sources.some((s) => s.enabled && s.paid)) return t('用完就停，等对方加额度或额度恢复')
  if (policy === 'allow') return t('用完会改用你自己的付费 key，按你的 key 计费')
  if (policy === 'never') return t('用完就停，不会用你自己的付费 key')
  return t('用完后要不要改用你自己的付费 key，会先问你')
}
