// 英文构建的文案替换：把 t(...) / tr(...) 调用里「第一个参数表达式」中的每一个带汉字的字符串字面量换成英文。
// vite.config.ts 的 i18n 插件和 test/i18nTransform.test.ts 共用这一份，所以「构建换了什么」和「测试查了什么」不会再各写一套正则。
// 旧写法只认 t('中文' 紧跟在括号后面，t(cond ? '甲' : '乙') 和 t(MAP[key]) 在英文版里原样显示中文，而覆盖测试用同一条正则也查不到。
// 整个参数就是一个字面量时（最常见）不带汉字的也算键；表达式里只认带汉字的字面量。
// scanI18n 给出每处调用的三种结果：literals（要翻译的字面量）、dynamic（第一个参数里一个字面量也没有，构建换不了）、unsupported（模板字符串里带汉字）。

const CJK = /[\u4e00-\u9fff]/
const CALL = /(?<![\w$.])(t|tr)\(/g

/** 从 i（指向开引号）读一个 '…' / "…" 字面量，返回结束位置（含收尾引号之后）；读不完返回 -1 */
function readQuoted(code, i) {
  const q = code[i]
  for (let j = i + 1; j < code.length; j++) {
    const c = code[j]
    if (c === '\\') { j++; continue }
    if (c === '\n') return -1
    if (c === q) return j + 1
  }
  return -1
}

/** 第一个参数的范围 [start, end)：到顶层的 , 或 ) 为止；括号、引号、模板字符串配对；读不完返回 null */
function firstArg(code, start) {
  let depth = 0
  for (let i = start; i < code.length; i++) {
    const c = code[i]
    if (c === "'" || c === '"') { const e = readQuoted(code, i); if (e < 0) return null; i = e - 1; continue }
    if (c === '`') {
      let j = i + 1
      for (; j < code.length && code[j] !== '`'; j++) { if (code[j] === '\\') j++ }
      if (j >= code.length) return null
      i = j; continue
    }
    if (c === '(' || c === '[' || c === '{') depth++
    else if (c === ')' || c === ']' || c === '}') { if (depth === 0) return c === ')' ? [start, i] : null; depth-- }
    else if (c === ',' && depth === 0) return [start, i]
  }
  return null
}

const REGEX_PREV = new Set('(,=:[!&|?{};+-*%~^<>')
const REGEX_KEYWORDS = new Set(['return', 'typeof', 'case', 'in', 'of', 'new', 'delete', 'void', 'instanceof', 'yield', 'await'])

/** i 指着 '/'：靠前一个非空白 token 猜它是不是正则字面量的开头（而不是除号），口径同 scripts/check_i18n.py */
function regexAllowed(code, i) {
  let j = i - 1
  while (j >= 0 && /\s/.test(code[j])) j--
  if (j < 0) return true
  if (REGEX_PREV.has(code[j])) return true
  let k = j
  while (k >= 0 && /[\w$]/.test(code[k])) k--
  return REGEX_KEYWORDS.has(code.slice(k + 1, j + 1))
}

/** i 指着正则开头的 '/'，返回收尾 '/'（含 flags）之后的位置；读不完（跨行）返回 -1 */
function readRegex(code, i) {
  let j = i + 1
  let inClass = false
  for (; j < code.length; j++) {
    const c = code[j]
    if (c === '\\') { j++; continue }
    if (c === '\n') return -1
    if (c === '[') { inClass = true; continue }
    if (c === ']') { inClass = false; continue }
    if (c === '/' && !inClass) {
      j++
      while (j < code.length && /[a-z]/i.test(code[j])) j++
      return j
    }
  }
  return -1
}

/** 把注释和正则字面量换成等长空白（位置不变），免得「不经 t()」这类注释或正则里的 // 被当成调用/注释；字符串里的 // 不算注释 */
export function maskComments(code) {
  let out = ''
  for (let i = 0; i < code.length; i++) {
    const c = code[i], n = code[i + 1]
    if (c === "'" || c === '"') { const e = readQuoted(code, i); const j = e < 0 ? i + 1 : e; out += code.slice(i, j); i = j - 1; continue }
    if (c === '`') {
      let j = i + 1
      for (; j < code.length && code[j] !== '`'; j++) { if (code[j] === '\\') j++ }
      out += code.slice(i, j + 1); i = j; continue
    }
    if (c === '/' && n === '/') { let j = i; while (j < code.length && code[j] !== '\n') j++; out += ' '.repeat(j - i); i = j - 1; continue }
    if (c === '/' && n === '*') {
      let j = code.indexOf('*/', i + 2); j = j < 0 ? code.length : j + 2
      out += code.slice(i, j).replace(/[^\n]/g, ' '); i = j - 1; continue
    }
    if (c === '/') {
      let j = i - 1
      while (j >= 0 && /\s/.test(code[j])) j--
      const jsxEdge = n === '>' || (j >= 0 && code[j] === '<' && (n === '>' || /[a-z]/i.test(n ?? '')))
      if (!jsxEdge && regexAllowed(code, i)) {
        const e = readRegex(code, i)
        if (e > 0) { out += code.slice(i, e).replace(/[^\n]/g, ' '); i = e - 1; continue }
      }
    }
    out += c
  }
  return out
}

/** 扫一段源码，返回每处 t / tr 调用的情况；literals 里 [start, end) 是字面量（含引号）在 code 里的位置 */
export function scanI18n(source) {
  const code = maskComments(source)
  const out = []
  for (const m of code.matchAll(CALL)) {
    const start = m.index + m[0].length
    const r = firstArg(code, start)
    if (!r) continue
    const [a, b] = r
    const lits = []
    let hasLiteral = false
    let unsupported = false
    for (let i = a; i < b; i++) {
      const c = code[i]
      if (c === "'" || c === '"') {
        const e = readQuoted(code, i)
        if (e < 0 || e > b) break
        hasLiteral = true
        const text = code.slice(i, e)
        // 参数就是一个字面量（t('「{0}」')）：不带汉字的也是键（标点、Bot 之类）；表达式里（三元分支）只认带汉字的，免得把条件里的 'zh' 当成键
        const whole = code.slice(a, b).trim() === text
        if (whole || CJK.test(text)) lits.push({ start: i, end: e, key: new Function('return ' + text)() })
        i = e - 1
      } else if (c === '`') {
        let j = i + 1
        for (; j < b && code[j] !== '`'; j++) { if (code[j] === '\\') j++ }
        hasLiteral = true
        if (CJK.test(code.slice(i, j))) unsupported = true
        i = j
      }
    }
    out.push({ at: m.index, fn: m[1], literals: lits, dynamic: !hasLiteral, unsupported })
  }
  return out
}

/** 英文构建：把 literals 换成 dict 里的英文；dict 里没有的记进 missing 并保持中文 */
export function translateCode(code, dict, missing) {
  const calls = scanI18n(code)
  // t(a ? t('甲') : '乙') 这类嵌套：同一个字面量会被内外两层都扫到，按起点去重免得换两遍
  const seen = new Set()
  const edits = calls.flatMap((c) => c.literals).filter((l) => !seen.has(l.start) && seen.add(l.start)).sort((x, y) => y.start - x.start)
  let out = code
  for (const e of edits) {
    if (!(e.key in dict)) { missing?.add(e.key); continue }
    out = out.slice(0, e.start) + JSON.stringify(dict[e.key]) + out.slice(e.end)
  }
  return out
}
