// Markdown 渲染（marked + DOMPurify）与时间/频率格式化
// 聊天排版规则见 ~/Documents/pam-muse-ref/specs/chat-messages.md E09–E18：原始 HTML 一律转义（E17）、中文标点旁的 **加粗**（E10）、
// 外站图片不加载只显示成链接（E16）、表格包横滑容器（E13）、待办只读 ☐/☑（E11）、裸网址显示成“域名/路径”（E15）
import { Marked, type Tokens } from 'marked'
import DOMPurify from 'dompurify'
import { lang, locale } from './i18n'
import { linkUrls } from './linkify'
import { hhmm as clock, toDate } from './clock'

const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
/** Core 自己的文件地址（产物、上传）：只有这些图片会加载 */
export const coreAsset = (u: string) => /^\/v1\/(artifacts|files)\//.test(u)
const host = (u: string) => { try { return new URL(u).host.replace(/^www\./, '') } catch { return u } }
/** 链接文字就是网址时显示“域名/路径”，过长中间省略；href 不变 */
export function shortUrl(u: string, max = 48) {
  let s = u
  try { const x = new URL(u); s = x.host.replace(/^www\./, '') + (x.pathname === '/' ? '' : x.pathname) + x.search } catch { /* 不是绝对网址就原样 */ }
  return s.length > max ? s.slice(0, Math.ceil(max * 0.6)) + '…' + s.slice(-Math.floor(max * 0.4) + 1) : s
}

const mk = new Marked({ gfm: true, breaks: true }, linkUrls)
/** 产物预览页的文档模式（artifacts-preview C5）：外站 http(s) 图片照常显示；聊天里仍按 E16 显示成链接 */
let docMode = false
// 公式（media-chat-content MC-02，自定）：不引 KaTeX，只保证原样、两端一致、可复制。
// 块：单独成段的 $$…$$ / \[…\] → 代码块（语言名 LaTeX，去掉定界符，不高亮）；
// 行内：$…$（$ 后、$ 前不是空白，结尾 $ 后不是数字，不跨行）/ \(…\) → 行内代码，里面的 * _ \ 不再参与 markdown。$5 到 $10 不命中
const MATH_BLOCK = /^ {0,3}(?:\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\])[ \t]*(?:\n+|$)/
const MATH_INLINE = /^(?:\$\$([^\n]+?)\$\$|\$(?=\S)([^\n$]*?[^\s$\\])\$(?!\d)|\\\(([^\n]+?)\\\))/
mk.use({
  extensions: [{
    name: 'mathBlock', level: 'block',
    start(src: string) { const m = /(^|\n) {0,3}(\$\$|\\\[)/.exec(src); return m ? m.index + m[1].length : undefined },
    tokenizer(src: string) {
      const m = MATH_BLOCK.exec(src)
      if (!m) return undefined
      return { type: 'mathBlock', raw: m[0], text: (m[1] ?? m[2]).trim() }
    },
    renderer(tok) { return `<pre><code class="language-LaTeX">${esc(String(tok.text))}</code></pre>\n` },
  }, {
    name: 'mathInline', level: 'inline',
    start(src: string) { const m = /\$|\\\(/.exec(src); return m ? m.index : undefined },
    tokenizer(src: string) {
      const m = MATH_INLINE.exec(src)
      if (!m) return undefined
      return { type: 'codespan', raw: m[0], text: esc((m[1] ?? m[2] ?? m[3]).trim()) }
    },
  }, {
    // CommonMark 不认中文标点旁的 **：同一行内成对的 **…** 一律加粗（E10）
    name: 'cjkStrong', level: 'inline',
    start(src: string) { const i = src.indexOf('**'); return i < 0 ? undefined : i },
    tokenizer(src: string) {
      // ***粗斜体***：先认三星，不然 ** 先吞掉，剩下两边各一个 *（验收 MC-03）
      const t = /^\*\*\*(?=[^\s*])([^\n]*?[^\s*])\*\*\*/.exec(src)
      if (t) return { type: 'strong', raw: t[0], text: t[1], tokens: [{ type: 'em', raw: `*${t[1]}*`, text: t[1], tokens: this.lexer.inlineTokens(t[1]) }] }
      const m = /^\*\*(?=\S)([^\n]*?\S)\*\*/.exec(src)
      if (!m) return undefined
      return { type: 'strong', raw: m[0], text: m[1], tokens: this.lexer.inlineTokens(m[1]) }
    },
  }],
  renderer: {
    html({ text }: Tokens.HTML | Tokens.Tag) { return esc(text) },
    checkbox({ checked }: Tokens.Checkbox) { return `<span class="md-check" aria-hidden="true">${checked ? '☑' : '☐'}</span> ` },
    image({ href, text }: Tokens.Image) {
      if (coreAsset(href)) return `<img src="${esc(href)}" alt="${esc(text || '')}" loading="lazy">`
      if (!/^https?:/i.test(href)) return esc(text || '')
      if (docMode) return `<img src="${esc(href)}" alt="${esc(text || '')}" loading="lazy" referrerpolicy="no-referrer">`
      return `<a href="${esc(href)}">${esc(text || host(href))}</a>`
    },
    link({ href, tokens, text }: Tokens.Link) {
      const inner = this.parser.parseInline(tokens)
      const bare = text === href || text === href.replace(/^mailto:/, '') || 'http://' + text === href
      return `<a href="${esc(href)}"${bare ? ` title="${esc(href)}"` : ''}>${bare ? esc(shortUrl(text)) : inner}</a>`
    },
  },
})

// 只放 markdown 会产出的标签（E17）；独立实例，不影响产物预览里的 DOMPurify 默认配置
const purify = DOMPurify(window)
const TAGS = ['p', 'br', 'strong', 'em', 'del', 'code', 'pre', 'ul', 'ol', 'li', 'blockquote', 'a', 'table', 'thead', 'tbody', 'tr', 'th', 'td', 'hr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'img', 'div', 'span']
const ATTRS = ['href', 'title', 'src', 'alt', 'align', 'start', 'loading', 'class', 'referrerpolicy']
const OK_CLASS = /^(language-[\w+-]+|md-table|md-check)$/
purify.addHook('uponSanitizeAttribute', (n, d) => {
  if (d.attrName === 'class' && !OK_CLASS.test(d.attrValue)) d.keepAttr = false
  if (d.attrName === 'src' && !(n.tagName === 'IMG' && (coreAsset(d.attrValue) || (docMode && /^https?:/i.test(d.attrValue))))) d.keepAttr = false
})
purify.addHook('afterSanitizeAttributes', (n) => {
  if (n.tagName === 'A') {
    const h = n.getAttribute('href') || ''
    if (!/^(https?:|mailto:|#)/i.test(h)) n.removeAttribute('href')
    else if (!h.startsWith('#')) { n.setAttribute('target', '_blank'); n.setAttribute('rel', 'noopener noreferrer') }
  }
})
const CFG = { ALLOWED_TAGS: TAGS, ALLOWED_ATTR: ATTRS, ALLOW_DATA_ATTR: false }

// 卡片的 embed token（[[widget:wgt_…]] / [[hatch_widget:…]]，Core presentations.TOKEN）不显示成文字：卡片单独渲染在回复下方
// 分气泡记号 <message_break/>（Core reply.MARK，docs/design/reply.md）Core 已按它拆成几条消息；残留的换成空行，不显示成文字
export const stripTokens = (s: string) => (s || '').replace(/\[\[(?:(?:hatch_)?widget:)?(?:wgt|pres|card)_[^\]]*\]\]/g, '').replace(/[ \t]*<message_break\s*\/>[ \t]*/g, '\n\n').replace(/\n{3,}/g, '\n\n').trim()
/** asset：把 Core 相对地址换成可加载的地址（带令牌），只给 <img> 用；不传就保持相对地址 */
export const md = (s: string, asset?: (u: string) => string, doc = false) => {
  docMode = doc
  let out: string
  try {
    const html = (mk.parse(stripTokens(s), { async: false }) as string).replace(/<table>/g, '<div class="md-table"><table>').replace(/<\/table>/g, '</table></div>')
    out = purify.sanitize(html, CFG) as string
  } finally { docMode = false }
  return asset ? out.replace(/<img src="([^"]+)"/g, (_, u) => `<img src="${esc(asset(u.replace(/&amp;/g, '&')))}"`) : out
}

export { toDate }

export function time(v: string | number | null | undefined) {
  const d = toDate(v); if (!d || isNaN(+d)) return ''
  return clock(d)
}

/** 绝对的「月日 时:分」，24 小时制：中文「10月30日 14:03」、英文「Oct 30, 14:03」（同 Android Components.fmtTime） */
export function stamp(v: string | number | null | undefined) {
  const d = toDate(v); if (!d || isNaN(+d)) return ''
  const hm = clock(d)
  return `${d.toLocaleDateString(locale, { month: 'short', day: 'numeric' })}${lang === 'zh' ? ' ' : ', '}${hm}`
}

// when / dayLabel / schedule 放在 ./clock：不依赖 DOM，node 单测能直接 import
export { when, dayLabel, schedule } from './clock'
