// 从邀请文字或 familiar://share 深链中提取共享算力口令，保留署名。
// 由 Windows 主进程保存，跨 app:// 分流页和 Core 地址恢复。
// 纯函数可由 node --test 测试，不依赖 Electron。
//
// 两件事必须和别的端逐字一致（ops/ci/gen_codes.py --check-platforms 静态比对这里写死的常量）：
//   1. 组间允许的分隔是「空白 + 全部连字符变体」：ASCII -（U+002D）、U+2010 HYPHEN、
//      U+2011 NON-BREAKING HYPHEN（屏幕 / 转发文本里最常见的那种，旧版网页把 - 换成它显示）、
//      U+2012 FIGURE DASH、U+2013 EN DASH、U+2212 MINUS SIGN、U+FF0D FULLWIDTH HYPHEN-MINUS（全角 －）。
//      故意不折 U+2014（em dash 是破折号）与 U+FF0F（全角斜杠）。
//   2. 前缀认当前前缀 FAMILIAR 和历史前缀（改名前的旧包发出去的口令），出口一律规范化成 FAMILIAR-XXXX-…。
// 历史前缀的字面量只在这里出现一次（本端随包发布、读不到 Core 的 pre_rename_identity.json）：
// ops/ci/check_brand.py 的白名单为这一条 reason 放行；web / relay / site 那三份由 ops/ci/gen_codes.py 生成。
export const HISTORIC_PREFIXES: readonly string[] = ['PUSE']
/** 前缀全集：当前前缀 + 历史前缀（长的先试，短的可能只是长的子串） */
const ALL_PREFIXES: readonly string[] = ['FAMILIAR', ...HISTORIC_PREFIXES].sort((a, b) => b.length - a.length)
const PREFIX_ALT = ALL_PREFIXES.join('|')

export function shareCode(text: unknown): string | null {
  if (typeof text !== 'string') return null
  let value = text
  try { value = decodeURIComponent(value) } catch { /* 原文继续匹配 */ }
  const m = new RegExp('(?:' + PREFIX_ALT + ')[\\s\\-\\u2010-\\u2013\\u2212\\uFF0D]*([0-9A-TV-Z]{4})[\\s\\-\\u2010-\\u2013\\u2212\\uFF0D]*([0-9A-TV-Z]{4})[\\s\\-\\u2010-\\u2013\\u2212\\uFF0D]*([0-9A-TV-Z]{4})[\\s\\-\\u2010-\\u2013\\u2212\\uFF0D]*([0-9A-TV-Z]{4})', 'i').exec(value)
  if (m) return 'FAMILIAR-' + m.slice(1, 5).map((g) => g.toUpperCase().replace(/O/g, '0').replace(/[IL]/g, '1')).join('-')
  return bareShareCode(value)
}

/** 没有前缀、只贴了 16 位本体（`E8NV-PH5G-R4XP-2HH6` / `E8NVLPH5GR4XP2HH6`）：契约 4 要求也认。
 *  严格三条，宁可漏认也不误认（剪贴板里什么都可能有）：
 *    ① 它得是独立的一串：前面只能是空白、引号、中文标点（或自家的 `#` / `=`，写法同 familiar://share#<口令>），
 *       后面不能紧贴字母 / 数字 / 连字符 —— 反过来「/16 位」「.16 位」这种网址路径、订单号、更长字符串的一段都不认；
 *    ② 去掉连字符后正好 16 位、每个字符都在 Crockford 字节表里（I / L 折 1、O 折 0）；
 *    ③ 不许是纯数字：16 位纯数字是订单号 / 卡号 / 时间戳，不是口令。
 *  组间连字符与带前缀那条同口径（空白不收：空格会把前后两截拼成一个伪口令）。 */
export function bareShareCode(text: unknown): string | null {
  if (typeof text !== 'string' || !text) return null
  const m = /(?:^|[\s，。、；：！？（）【】「」『』《》"'',;=#])([0-9A-TV-Z]{4}[\-\u2010-\u2013\u2212\uFF0D]?[0-9A-TV-Z]{4}[\-\u2010-\u2013\u2212\uFF0D]?[0-9A-TV-Z]{4}[\-\u2010-\u2013\u2212\uFF0D]?[0-9A-TV-Z]{4})(?![0-9A-Z_\-\u2010-\u2013\u2212\uFF0D])/i.exec(text)
  if (!m) return null
  const body = m[1].toUpperCase().replace(/[\-\u2010-\u2013\u2212\uFF0D]/g, '').replace(/O/g, '0').replace(/[IL]/g, '1')
  if (body.length !== 16 || /^[0-9]+$/.test(body)) return null
  const groups: string[] = []
  for (let i = 0; i < body.length; i += 4) groups.push(body.slice(i, i + 4))
  return 'FAMILIAR-' + groups.join('-')
}

/** 文字 / 链接里的分享人署名（&from=<昵称>）：单独取出来交给页面，不再拼进 code。
 *  解码 %XX、去控制字符和尖括号、最多 20 字；没有返回 null。同 web lib/shareCode.ts findFrom、Android ShareCode.findFrom */
export function shareFrom(text: unknown): string | null {
  if (typeof text !== 'string') return null
  const m = /[#&?]from=([^&#\s]{1,240})/.exec(text)
  if (!m) return null
  try {
    const name = [...decodeURIComponent(m[1]).replace(/[\u0000-\u001f\u007f<>]/g, '').trim()].slice(0, 20).join('').trim()
    return name || null
  } catch { return null }
}

/** 口令 + 署名拼成「FAMILIAR-…&from=…」：给还需要一整条邀请文字的老调用点（深链、暂存）用。
 *  剪贴板桥不再走这条（bridge.ts 的 clipboard.share_code 分开回 code 和 from）。 */
export function shareInvite(text: unknown): string | null {
  const code = shareCode(text)
  if (!code) return null
  const name = shareFrom(text)
  return name ? code + '&from=' + encodeURIComponent(name) : code
}
