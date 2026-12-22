// 由 ops/ci/gen_codes.py 从 proto/codes.json 生成，不要手改
// 共享算力口令（proto/CONTRACT.md「共享算力 v1」）：FAMILIAR-XXXX-XXXX-XXXX-XXXX，Crockford base32。
// 归一化顺序就是 proto/codes.json 的 normalize 数组：先按 ALL_PREFIXES（本档前缀 + 历史前缀，长的先试）剥一次前缀，
// 再映射 I/L/O；反过来会把前缀里的 I/L 折成 1。历史前缀的字面量来自 core/src/pam/data/pre_rename_identity.json#share_code_prefixes，这里只是生成物。
export const PREFIX = 'FAMILIAR'
/** 改名前的口令前缀（只从 core/src/pam/data/pre_rename_identity.json#share_code_prefixes 读，生成器注入；逻辑里不许手写） */
export const HISTORIC_PREFIXES = Object.freeze(['PUSE'])
/** 向后兼容别名：既有引用（web/src/lib/shareCode.ts 等）仍按 LEGACY_PREFIXES 导入，值恒等于 HISTORIC_PREFIXES；新代码用 HISTORIC_PREFIXES */
export const LEGACY_PREFIXES = HISTORIC_PREFIXES
/** 剥前缀用的全集：本档前缀 + 历史前缀，长度降序（长前缀先试，短的不抢先） */
export const ALL_PREFIXES = Object.freeze([PREFIX, ...HISTORIC_PREFIXES].sort((a, b) => b.length - a.length))
export const BODY_LEN = 16
export const GROUP = 4
export const GROUP_COUNT = 4
export const ALPHABET = '0123456789ABCDEFGHJKMNPQRSTVWXYZ'
/** 输入里允许出现、归一化时折成本体字符的那几个（归一化里的 map_O_0 / map_I_L_1 两步） */
export const ALIASES = Object.freeze({ O: '0', I: '1', L: '1' })

/** 归一化（同 Core pam.compute_share.codes.norm）：返回 BODY_LEN 位本体，格式不对返回 null。
 * 输入宽容：本档前缀与历史前缀（HISTORIC_PREFIXES）都剥，大小写不敏感；输出永远是本体，前缀只在 formatCode 里出现。 */
export function normalizeCode(code: unknown): string | null {
  let s = typeof code === 'string' ? code : code === null || code === undefined ? '' : String(code)
  s = s.toUpperCase()
  s = s.replace(/[\s\-\u2010-\u2013\u2212\uFF0D]/g, '')
  for (const p of ALL_PREFIXES) if (s.startsWith(p)) { s = s.slice(p.length); break }
  s = s.replace(/O/g, '0')
  s = s.replace(/[IL]/g, '1')
  return new RegExp('^[' + ALPHABET + ']{16}$').test(s) ? s : null
}

/** 本体 → 展示形（FAMILIAR-XXXX-XXXX-XXXX-XXXX，按 GROUP 分组）：不管输入命中哪个前缀，出口只有这一个 */
export function formatCode(body: string): string {
  const parts: string[] = []
  for (let i = 0; i < body.length; i += GROUP) parts.push(body.slice(i, i + GROUP))
  return [PREFIX, ...parts].join('-')
}

/** 输入侧允许的字符：字母表 + 会被折成本体字符的 I/L/O（口令里抄错一个 O 也认） */
const INPUT_CHARS = ALPHABET + Object.keys(ALIASES).join('')
const GROUP_RE = '[\\s\\-\\u2010-\\u2013\\u2212\\uFF0D]*(' + '[' + INPUT_CHARS + ']{' + GROUP + '})'
/** 前缀只从 ALL_PREFIXES 拼：转发来的旧口令（历史前缀）也要认出来，不在这里写第二处前缀 */
const PREFIX_RE = '(?:' + ALL_PREFIXES.join('|') + ')'
const SCAN_RE = new RegExp(PREFIX_RE + GROUP_RE.repeat(GROUP_COUNT), 'i')

/** 在任意文字里找口令（转发来的话、链接、剪贴板），返回展示形（命中历史前缀也规范化成本档前缀）；找不到返回 null */
export function findCode(text: string | null | undefined): string | null {
  const m = SCAN_RE.exec(text ?? '')
  if (!m) return null
  const body = normalizeCode(m.slice(1, 1 + GROUP_COUNT).join(''))
  return body ? formatCode(body) : null
}
