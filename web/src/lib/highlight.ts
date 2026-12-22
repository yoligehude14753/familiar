// 代码高亮（产物预览 C4/C8，自定）：轻量分词——关键字、字符串、注释、数字、标签/属性，输出转义后的 <span class="hl-*">；
// 配色见 styles.css 的 .hl-*，与 Android 的 CodeHl 一致。认不出语言就只转义。
// 用法：highlight(code, langOf('py')) -> HTML 字符串；highlightBlocks(el) 给 markdown 里的 <pre><code class="language-x"> 上色
type Lang = { kw: string[]; line?: string[]; block?: [string, string][]; str?: string[]; markup?: boolean }

const C_LIKE = ['if', 'else', 'for', 'while', 'do', 'switch', 'case', 'default', 'break', 'continue', 'return', 'try', 'catch', 'finally', 'throw', 'new', 'class', 'extends', 'import', 'export', 'from', 'const', 'let', 'var', 'function', 'async', 'await', 'yield', 'this', 'super', 'null', 'undefined', 'true', 'false', 'typeof', 'instanceof', 'in', 'of', 'void', 'delete', 'static', 'public', 'private', 'protected', 'interface', 'type', 'enum', 'implements', 'package', 'struct', 'func', 'fn', 'impl', 'trait', 'mut', 'pub', 'use', 'mod', 'match', 'val', 'fun', 'object', 'when', 'go', 'defer', 'chan', 'map', 'range', 'int', 'float', 'double', 'char', 'bool', 'string', 'long', 'short', 'unsigned', 'final', 'override', 'namespace', 'using', 'as', 'is', 'nil', 'self']
const LANGS: Record<string, Lang> = {
  c: { kw: C_LIKE, line: ['//'], block: [['/*', '*/']], str: ['"', "'", '`'] },
  py: { kw: ['def', 'class', 'return', 'if', 'elif', 'else', 'for', 'while', 'in', 'not', 'and', 'or', 'is', 'import', 'from', 'as', 'with', 'try', 'except', 'finally', 'raise', 'pass', 'break', 'continue', 'lambda', 'yield', 'async', 'await', 'global', 'nonlocal', 'None', 'True', 'False', 'self', 'del', 'assert', 'match', 'case'], line: ['#'], str: ['"""', "'''", '"', "'"] },
  sh: { kw: ['if', 'then', 'else', 'elif', 'fi', 'for', 'while', 'do', 'done', 'case', 'esac', 'in', 'function', 'return', 'export', 'local', 'echo', 'exit', 'set', 'unset', 'source', 'cd', 'readonly'], line: ['#'], str: ['"', "'"] },
  yaml: { kw: ['true', 'false', 'null', 'yes', 'no', 'on', 'off'], line: ['#'], str: ['"', "'"] },
  sql: { kw: ['select', 'from', 'where', 'and', 'or', 'not', 'insert', 'into', 'values', 'update', 'set', 'delete', 'create', 'table', 'index', 'drop', 'alter', 'join', 'left', 'right', 'inner', 'outer', 'on', 'group', 'by', 'order', 'limit', 'as', 'null', 'is', 'in', 'primary', 'key', 'distinct', 'having', 'union', 'case', 'when', 'then', 'else', 'end'], line: ['--'], block: [['/*', '*/']], str: ["'", '"'] },
  css: { kw: ['important', 'inherit', 'initial', 'none', 'auto'], block: [['/*', '*/']], str: ['"', "'"] },
  json: { kw: ['true', 'false', 'null'], str: ['"'] },
  markup: { kw: [], block: [['<!--', '-->']], str: ['"', "'"], markup: true },
}
const EXT: Record<string, string> = {
  js: 'c', mjs: 'c', cjs: 'c', jsx: 'c', ts: 'c', tsx: 'c', java: 'c', kt: 'c', kts: 'c', swift: 'c', go: 'c', rs: 'c', c: 'c', h: 'c', cpp: 'c', cc: 'c', hpp: 'c', cs: 'c', scala: 'c', dart: 'c', php: 'c',
  javascript: 'c', typescript: 'c', kotlin: 'c', rust: 'c', golang: 'c', csharp: 'c',
  py: 'py', python: 'py', rb: 'py', ruby: 'py', r: 'py', sh: 'sh', bash: 'sh', zsh: 'sh', shell: 'sh', console: 'sh',
  yaml: 'yaml', yml: 'yaml', toml: 'yaml', ini: 'yaml', conf: 'yaml', env: 'yaml', sql: 'sql', css: 'css', scss: 'css', less: 'css',
  json: 'json', jsonc: 'json', xml: 'markup', html: 'markup', htm: 'markup', svg: 'markup', vue: 'markup',
}
/** 产物预览里按代码视图显示的后缀（log 只等宽不上色） */
export const CODE_EXT = new Set(['js', 'mjs', 'cjs', 'jsx', 'ts', 'tsx', 'java', 'kt', 'kts', 'swift', 'go', 'rs', 'c', 'h', 'cpp', 'cc', 'hpp', 'cs', 'scala', 'dart', 'php', 'py', 'rb', 'r', 'sh', 'bash', 'zsh', 'yaml', 'yml', 'toml', 'ini', 'conf', 'env', 'sql', 'css', 'scss', 'less', 'xml', 'vue', 'log'])
export const langOf = (ext?: string | null): string => EXT[(ext || '').toLowerCase()] || ''

const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
const span = (c: string, s: string) => `<span class="hl-${c}">${esc(s)}</span>`

export function highlight(code: string, lang: string): string {
  const L = LANGS[lang]
  if (!L) return esc(code)
  const kw = new Set(L.kw)
  const ci = lang === 'sql'
  let out = '', i = 0
  const n = code.length
  const at = (s: string) => code.startsWith(s, i)
  while (i < n) {
    const ch = code[i]
    const lc = L.line?.find(at)
    if (lc && !(lang === 'sh' && lc === '#' && i > 0 && /\S/.test(code[i - 1]))) {
      const e = code.indexOf('\n', i); const j = e < 0 ? n : e
      out += span('com', code.slice(i, j)); i = j; continue
    }
    const bc = L.block?.find(([a]) => at(a))
    if (bc) {
      const e = code.indexOf(bc[1], i + bc[0].length); const j = e < 0 ? n : e + bc[1].length
      out += span('com', code.slice(i, j)); i = j; continue
    }
    if (L.markup && ch === '<' && /[A-Za-z/!?]/.test(code[i + 1] || '')) {
      const m = /^<\/?[!?]?[\w:-]*/.exec(code.slice(i))![0]
      out += span('tag', m); i += m.length
      while (i < n && code[i] !== '>') {
        const a = /^[\s]+|^[\w:-]+|^=|^"[^"]*"?|^'[^']*'?|^[^>]/.exec(code.slice(i))![0]
        out += /^["']/.test(a) ? span('str', a) : /^[\w:-]/.test(a) ? span('attr', a) : esc(a)
        i += a.length
      }
      if (i < n) { out += span('tag', '>'); i++ }
      continue
    }
    if (L.markup) { const j = code.indexOf('<', i + 1); const k = j < 0 ? n : j; out += esc(code.slice(i, k)); i = k; continue }
    const q = L.str?.find(at)
    if (q) {
      let j = i + q.length
      while (j < n && !code.startsWith(q, j)) { if (code[j] === '\\') j++; if (q.length === 1 && code[j] === '\n' && q !== '`') break; j++ }
      j = Math.min(n, j + (code.startsWith(q, j) ? q.length : 0))
      const s = code.slice(i, j)
      out += span(lang === 'json' && /^\s*:/.test(code.slice(j)) ? 'attr' : lang === 'yaml' && /^\s*:/.test(code.slice(j)) ? 'attr' : 'str', s); i = j; continue
    }
    if (/[0-9]/.test(ch) && !/[\w$]/.test(code[i - 1] || '')) {
      const m = /^(0x[\da-f]+|\d[\d_]*(\.\d+)?(e[+-]?\d+)?)/i.exec(code.slice(i))![0]
      out += span('num', m); i += m.length; continue
    }
    if (/[A-Za-z_$@]/.test(ch)) {
      const m = /^[@$]?[\w$]+/.exec(code.slice(i))![0]
      const isKw = kw.has(ci ? m.toLowerCase() : m)
      if (lang === 'yaml' && /^\s*:/.test(code.slice(i + m.length))) out += span('attr', m)
      else if (isKw) out += span('kw', m)
      else if (code[i + m.length] === '(' && lang !== 'css') out += span('fn', m)
      else out += esc(m)
      i += m.length; continue
    }
    out += esc(ch); i++
  }
  return out
}

/** markdown 渲染后的 <pre><code class="language-x">：按语言重新上色（textContent 来自 DOMPurify 之后的 DOM，重新转义，安全） */
export function highlightBlocks(root: HTMLElement | null) {
  root?.querySelectorAll<HTMLElement>('pre > code').forEach((el) => {
    if (el.dataset.hl) return
    const lang = langOf(/language-([\w+-]+)/.exec(el.className)?.[1])
    el.dataset.hl = '1'
    if (lang) el.innerHTML = highlight(el.textContent || '', lang)
  })
}
