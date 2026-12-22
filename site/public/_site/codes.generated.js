// 由 ops/ci/gen_codes.py 从 proto/codes.json 生成，不要手改
// 共享算力口令（proto/CONTRACT.md「共享算力 v1」）：FAMILIAR-XXXX-XXXX-XXXX-XXXX，Crockford base32。
// 站点口令页 site/public/s.html 只读这一份：输入宽容（本档前缀 + 历史前缀），输出一律本档前缀。
// 历史前缀的字面量来自 core/src/pam/data/pre_rename_identity.json#share_code_prefixes，页面里不许再写第二处。
window.FAMILIAR_CODES = (() => {
  const PREFIX = 'FAMILIAR'
  /** 改名前的口令前缀（只从 core/src/pam/data/pre_rename_identity.json#share_code_prefixes 读，生成器注入；逻辑里不许手写） */
  const HISTORIC_PREFIXES = Object.freeze(['PUSE'])
  /** 向后兼容别名：既有引用（web/src/lib/shareCode.ts 等）仍按 LEGACY_PREFIXES 导入，值恒等于 HISTORIC_PREFIXES；新代码用 HISTORIC_PREFIXES */
  const LEGACY_PREFIXES = HISTORIC_PREFIXES
  /** 剥前缀用的全集：本档前缀 + 历史前缀，长度降序（长前缀先试，短的不抢先） */
  const ALL_PREFIXES = Object.freeze([PREFIX, ...HISTORIC_PREFIXES].sort((a, b) => b.length - a.length))
  const BODY_LEN = 16
  const GROUP = 4
  const GROUP_COUNT = 4
  const ALPHABET = '0123456789ABCDEFGHJKMNPQRSTVWXYZ'
  /** 输入里允许出现、归一化时折成本体字符的那几个（归一化里的 map_O_0 / map_I_L_1 两步） */
  const ALIASES = Object.freeze({ O: '0', I: '1', L: '1' })

  /** 归一化（同 Core pam.compute_share.codes.norm）：返回 BODY_LEN 位本体，格式不对返回 null。
   * 输入宽容：本档前缀与历史前缀（HISTORIC_PREFIXES）都剥，大小写不敏感；输出永远是本体，前缀只在 formatCode 里出现。 */
  function normalizeCode(code) {
    let s = typeof code === 'string' ? code : code === null || code === undefined ? '' : String(code)
    s = s.toUpperCase()
    s = s.replace(/[\s\-\u2010-\u2013\u2212\uFF0D]/g, '')
    for (const p of ALL_PREFIXES) if (s.startsWith(p)) { s = s.slice(p.length); break }
    s = s.replace(/O/g, '0')
    s = s.replace(/[IL]/g, '1')
    return new RegExp('^[' + ALPHABET + ']{16}$').test(s) ? s : null
  }

  /** 本体 → 展示形（FAMILIAR-XXXX-XXXX-XXXX-XXXX，按 GROUP 分组）：不管输入命中哪个前缀，出口只有这一个 */
  function formatCode(body) {
    const parts = []
    for (let i = 0; i < body.length; i += GROUP) parts.push(body.slice(i, i + GROUP))
    return [PREFIX, ...parts].join('-')
  }

  /** 输入侧允许的字符：字母表 + 会被折成本体字符的 I/L/O（口令里抄错一个 O 也认） */
  const INPUT_CHARS = ALPHABET + Object.keys(ALIASES).join('')
  const GROUP_RE = '[\\s\\-\\u2010-\\u2013\\u2212\\uFF0D]*(' + '[' + INPUT_CHARS + ']{' + GROUP + '})'
  const PREFIX_RE = '(?:' + ALL_PREFIXES.join('|') + ')'
  const SCAN_RE = new RegExp(PREFIX_RE + GROUP_RE.repeat(GROUP_COUNT), 'i')

  /** 在任意文字里找口令（#<历史前缀>-… 这种旧口令、&from= 署名、聊天里粘来的整句），返回展示形；找不到返回 null */
  function findCode(text) {
    const m = SCAN_RE.exec(text === null || text === undefined ? '' : String(text))
    if (!m) return null
    const body = normalizeCode(m.slice(1, 1 + GROUP_COUNT).join(''))
    return body ? formatCode(body) : null
  }
  return Object.freeze({
    PREFIX, HISTORIC_PREFIXES, LEGACY_PREFIXES, ALL_PREFIXES, BODY_LEN, GROUP, GROUP_COUNT, ALPHABET, ALIASES,
    normalizeCode, formatCode, findCode,
  })
})()
