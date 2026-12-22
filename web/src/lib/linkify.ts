// 裸网址识别的收尾（bugs-0.3.9.2 N5）：marked 的 GFM 自动链接只认空白和英文标点为界，「网址（页面写明…」整段进 href、点开 404；
// 停止汇报里被截断、末尾带省略号的网址也被连成错的链接。聊天 markdown（format.ts）和用户文字（ChatMedia UserText）共用这一份。
import { Tokenizer, type MarkedExtension, type Tokens } from 'marked'

/** 裸网址到这些字符为止：全角标点与括号、中文引号、省略号、破折号 */
const URL_STOP = /[\u2026\u2014\u3000-\u303f\uff00-\uffef“”‘’]/

/** 识别出的网址再收一次：截到 URL_STOP 前、去掉末尾英文标点；紧跟省略号的是被截断的网址，不当链接（null）。返回 [网址, 吃掉的原文长度] */
export function cutUrl(raw: string): [string, number] | null {
  const i = raw.search(URL_STOP)
  if (i < 0) return [raw, raw.length]
  if (raw[i] === '…') return null
  const s = raw.slice(0, i).replace(/[.,:;!?*_'"~)\]]+$/, '')
  return /^(https?:\/\/|www\.)[^/?#\s]+/i.test(s) ? [s, s.length] : null
}

/** marked 扩展：url tokenizer 先走默认识别，再按 cutUrl 收；截断的网址整段当文字 */
export const linkUrls: MarkedExtension = {
  tokenizer: {
    url(src: string) {
      const tok = Tokenizer.prototype.url.call(this, src)
      if (!tok || tok.href.startsWith('mailto:')) return tok
      const cut = cutUrl(tok.raw)
      if (!cut) {
        const end = tok.raw.indexOf('…')
        const raw = end >= 0 ? tok.raw.slice(0, end + 1) : tok.raw
        return { type: 'text', raw, text: raw } as unknown as Tokens.Link
      }
      if (cut[1] === tok.raw.length) return tok
      const [text] = cut
      return { ...tok, raw: text, text, href: /^www\./i.test(text) ? 'http://' + text : text, tokens: [{ type: 'text', raw: text, text }] }
    },
  },
}
