// 摘要里的 HTML 源码转成纯文字（⌘K 结果、产物摘要：Core 的 snippet 是产物文件开头一段，HTML 产物就是标签原样）。
// 只在看着像 HTML（出现常见的 HTML 标签）时才处理，普通文字里的「a < b」「Vec<T>」原样保留。
const TAG = /<(?:!doctype|\/?(?:html|head|body|div|span|p|a|h[1-6]|ul|ol|li|table|thead|tbody|tr|td|th|br|hr|img|section|article|header|footer|nav|main|style|script|meta|link|title|strong|em|pre|code|button|form|input|label|svg|figure|blockquote)\b)[^<>]*>/i
const ENT: Record<string, string> = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ' }

export function plainText(s: string): string {
  if (!s || !TAG.test(s)) return s
  return s
    .replace(/<(script|style|head|title|svg)\b[^>]*>[\s\S]*?(?:<\/\1\s*>|$)/gi, ' ')
    .replace(/<!--[\s\S]*?(?:-->|$)/g, ' ')
    .replace(/<![^>]*>/g, ' ')
    .replace(/<\/?[a-z][a-z0-9-]*(?:\s[^<>]*)?\/?>/gi, ' ')
    .replace(/<\/?[a-z][^<>]*$/i, ' ') // 摘要截在半个标签上
    .replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (m, e: string) => {
      if (e[0] !== '#') return ENT[e.toLowerCase()] ?? m
      const n = e[1] === 'x' || e[1] === 'X' ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10)
      return n > 0 && n < 0x110000 ? String.fromCodePoint(n) : m
    })
    .replace(/\s+/g, ' ')
    .trim()
}
