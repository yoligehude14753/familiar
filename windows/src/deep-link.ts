// 从命令行参数里找深链。纯函数，node --test 直接调。
//
// 为什么要容错斜杠：浏览器 / Start-Process / cmd start 把 familiar://join#xxx 交给 Windows 外壳后，系统会把 URL 规范成 familiar://join/#xxx
// （主机名后补一个 /），familiar://share?code=… 也变成 familiar://share/?code=…；Familiar.exe 收到的就是规范后的这一条。
// 直接把原样链接当参数传给 Familiar.exe 没有这个规范化，所以以前「直接传参正常、点链接没反应」（11-15 sunny 实测，第二个实例命令行
// "Familiar.exe" "familiar://join/#…"）。macOS 的 open-url 给的是原样 URL，不受影响。

// 认的 scheme 是一个集合，不是一个：本档协议（variant.ts 的 protocol）加上构建期从 pre_rename_identity.json 注入的历史别名
// （改名前的旧包注册过的协议，旧包发出去的链接在新包里仍要能打开）。历史别名的字面量只存于那张身份表，源码里一个都不写——
// ops/ci/check_brand.py 与 ops/ci/ratchet_scheme.py 都是 fail-closed 的，所以只能构建期注入（build_win.mjs → build-info.json 的
// variant.legacy_schemes → variant.ts 的 VARIANT.legacySchemes）。下面所有函数都收集合；传单个字符串仍然只是「这一档一个 scheme」，
// 单测验另一个变体时还是那么写。
//
// 输出一律保持命中的那个 scheme 自己的写法（只去掉系统补的 /）：页面按 scheme 无关解析，Core 生成链接时用的是本档主 scheme，
// 旧链接打开后也不会被改写成另一个变体的 scheme。
//
// 除了自家 scheme，还认两类网页链接（统一登录后网页入口和 App 用同一份载荷）：
//   - 加入链接 https://<入口>#join=<base64url>：Core /v1/health 的 web_link，H5 / 手机扫码用的就是它；
//   - 算力链接 https://<域名>/s#FAMILIAR-…：官网分享页给的链接（&from= 是可选署名）。
// 两类都原样返回给窗口加载，不写进 entry.json（URL 里带着一次性令牌 / 凭证）。

/** 一个变体登记的 scheme 集合：本档协议 + 历史别名；传一个字符串 = 只认那一个（单测 / 明确按另一变体解析时用） */
export type SchemeSpec = string | readonly string[]

/** scheme 的合法形状：RFC 3986 的 scheme 文法（ALPHA *( ALPHA / DIGIT / "+" / "-" / "." )，最多 32 个字符；Android JoinLink 用同一条）。
 *  profiles/compile.py 的 SCHEME_RE 在这之上还要求小写——那是配置档的写法约束，不拿来卡入站链接。
 *  build-info.json 是构建产物，被手工改坏或写进垃圾串时不许进正则（真进去就是一条能吃任意输入的表达式）。 */
const SCHEME_SHAPE = /^[A-Za-z][A-Za-z0-9+.-]{0,31}$/

/** 归一化成去重、保序的 scheme 表：非法形状 / 空串丢掉。空结果 = 这一档没有任何可认的 scheme（调用方按「不认」处理，不回落到别的档）。 */
export function schemeList(spec?: SchemeSpec): string[] {
  const raw = typeof spec === 'string' ? [spec] : spec ?? []
  const out: string[] = []
  for (const item of raw) {
    const s = typeof item === 'string' ? item.trim() : ''
    if (SCHEME_SHAPE.test(s) && !out.includes(s)) out.push(s)
  }
  return out
}

// 只转义正则元字符、不删字符：scheme 允许带 - + .（RFC 3986，profiles/compile.py 的 SCHEME_RE），familiar-gov 里的 - 必须原样留在正则里。
const esc = (scheme: string) => scheme.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

interface SchemeRe {
  /** <scheme>://join/?<payload>（Windows 系统规范化后的形状带 /） */
  join: RegExp
  /** <scheme>://invite/?<token> 团队邀请（规范化后同样带 /） */
  invite: RegExp
  /** <scheme>://share/?[?#]…（口令是凭证，只要类别） */
  share: RegExp
  /** 参数以这个 scheme 开头（不论后面是什么） */
  prefix: RegExp
  /** <scheme>://(join|invite|share)… 这里的 kind */
  kind: RegExp
}

// 每条链接最多比 6 个 scheme，按 scheme 缓存一条正则组，别每次调用都重新编译
const cache = new Map<string, SchemeRe>()
function reOf(scheme: string): SchemeRe {
  let r = cache.get(scheme)
  if (!r) {
    const e = esc(scheme)
    r = {
      join: new RegExp(`^${e}:\\/\\/join\\/?#(.+)$`, 'i'),
      invite: new RegExp(`^${e}:\\/\\/invite\\/?#([\\w-]+)$`, 'i'),
      share: new RegExp(`^${e}:\\/\\/share\\/?([?#].*)$`, 'i'),
      prefix: new RegExp(`^${e}:`, 'i'),
      kind: new RegExp(`^${e}:\\/\\/(join|invite|share)\\b`, 'i'),
    }
    cache.set(scheme, r)
  }
  return r
}

/** 加入链接：规范回 <scheme>://join#<payload>（scheme 是命中的那一个，保留它自己的写法）；没有返回 null */
export function joinLink(args: readonly string[], scheme: SchemeSpec = 'familiar'): string | null {
  const list = schemeList(scheme)
  for (const x of args) {
    for (const s of list) {
      const m = reOf(s).join.exec(x)
      if (m) return `${s}://join#${m[1]}`
    }
    // 网页入口的写法：原样返回（窗口直接加载它，页面自己擦 hash + 兑换）；不按本档 scheme 改写
    const w = WEB_JOIN.exec(x.trim())
    if (w) return `${w[1]}#join=${w[2]}`
  }
  return null
}

/** 团队邀请链接 <scheme>://invite#<token>（core/src/pam/team/invite.py 生成；Windows 会规范成 invite/#…）：
 *  规范回 `<scheme>://invite#<token>`（保留命中的 scheme 写法），没有返回 null。
 *  与加入链接（<scheme>://join#…，设备配对，与团队无关）是两条路：认错一条就是「配对链接被当成团队邀请」或者反过来。 */
export function inviteLink(args: readonly string[], scheme: SchemeSpec = 'familiar'): string | null {
  const list = schemeList(scheme)
  for (const x of args) {
    if (joinLink([x], list) || shareLink([x], list)) continue // 一条参数只归一类，先到先得的是更具体的 join / share
    for (const s of list) {
      const m = reOf(s).invite.exec(x.trim())
      if (m) return `${s}://invite#${m[1]}`
    }
  }
  return null
}

/** 口令分享链接（<scheme>://share?code=… 或 <scheme>://share#…，主机名后可能带 /）：规范成不带多余 / 的形状，没有返回 null */
export function shareLink(args: readonly string[], scheme: SchemeSpec = 'familiar'): string | null {
  const list = schemeList(scheme)
  for (const x of args) {
    for (const s of list) {
      const m = reOf(s).share.exec(x)
      if (m) return `${s}://share${m[1]}`
    }
    const w = WEB_SHARE.exec(x.trim())
    if (w) return `${w[1]}#${w[2]}`
  }
  return null
}

/** 日志里记一行收到了什么（不记链接里的内容：加入链接带一次性配对令牌，口令是凭证）
 *  集合里任意一个 scheme 都算「收到了」——以前只按本档协议判，旧 scheme 的链接落到 none，日志里看不出有人点过链接。 */
export function describeLink(args: readonly string[], scheme: SchemeSpec = 'familiar'): string {
  const list = schemeList(scheme)
  for (const raw of args) {
    if (isWebJoinLink(raw)) return `join len=${raw.length} recognized`
    if (isWebShareLink(raw)) return `share len=${raw.length} recognized`
    const hit = list.find((s) => reOf(s).prefix.test(raw))
    if (!hit) continue
    const kind = reOf(hit).kind.exec(raw)?.[1]?.toLowerCase() ?? 'other'
    return `${kind} len=${raw.length} ${joinLink([raw], list) || inviteLink([raw], list) || shareLink([raw], list) ? 'recognized' : 'unrecognized'}`
  }
  return 'none'
}

/** 网页入口的加入链接：https://<入口>#join=<base64url>（与 familiar://join#… 是同一份载荷，web 自己擦 hash 并兑换） */
const WEB_JOIN = /^(https?:\/\/[^\s<>"'`#]+)#join=([A-Za-z0-9_-]+=*)$/i
/** 官网分享页的算力链接：https://<域名>/s#FAMILIAR-…（&from= 可选） */
const WEB_SHARE = /^(https?:\/\/[^\s<>"'`#]+\/s)#(FAMILIAR[^\s<>"'`]*)$/i

/** 这条参数是不是网页入口的加入链接（https://…#join=…）：调用方据此决定是交给包内分流页还是直接加载那个网页 */
export function isWebJoinLink(x: string): boolean { return WEB_JOIN.test(x.trim()) }
/** 这条参数是不是官网分享页的算力链接（https://…/s#FAMILIAR-…） */
export function isWebShareLink(x: string): boolean { return WEB_SHARE.test(x.trim()) }

// 任意 scheme 的 join / share 形状：不认识这个 scheme 也不许把令牌 / 口令写进日志（旧 scheme 的链接正是最容易被漏掉的）
const ANY_JOIN = /[A-Za-z][A-Za-z0-9+.-]{0,31}:\/\/join\/?\??#/i
/** 团队邀请（<scheme>://invite#<token>）：token 是凭证，日志里同样只留类别 */
const ANY_INVITE = /[A-Za-z][A-Za-z0-9+.-]{0,31}:\/\/invite\/?[?#]/i
const ANY_SHARE = /[A-Za-z][A-Za-z0-9+.-]{0,31}:\/\/share\/?[?#]/i

/** 启动日志里的命令行：已知 scheme 的参数整条换成 <link:类别>（不论后面是什么），任何 <scheme>://join#… / <scheme>://share?… 的形状也换掉，其余原样。
 *  以前只按本档协议前缀过滤：旧 scheme 的 join 链接（带一次性配对令牌）原文进了 familiar.log。 */
export function redactArgs(args: readonly string[], scheme: SchemeSpec = 'familiar'): string[] {
  const list = schemeList(scheme)
  return args.map((x) => {
    const hit = list.find((s) => reOf(s).prefix.test(x))
    if (hit) return `<link:${reOf(hit).kind.exec(x)?.[1]?.toLowerCase() ?? 'other'}>`
    if (isWebJoinLink(x)) return '<link:join>'
    if (isWebShareLink(x)) return '<link:share>'
    if (ANY_JOIN.test(x)) return '<link:join>'
    if (ANY_INVITE.test(x)) return '<link:invite>'
    if (ANY_SHARE.test(x)) return '<link:share>'
    return x
  })
}
