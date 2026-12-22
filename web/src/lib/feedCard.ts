// 动态卡片的纯逻辑（不依赖 DOM，node 单测直接 import）：去候选编号、顶部类目、两层内容的判断。
// 卡片要点（summary）、来源名（source_names）、按日期分组（days）都由 Core 的 feed.list / feedstream.next 给，端上只照字段显示（M59）。
import type { FeedUnit } from './types'

const CITE = /(?:引用|来源|见|据)?\s*[[【]\s*c\d+(?:\s*[,，、]\s*c\d+)*\s*[\]】]\s*(?:显示|指出|称|提到)?\s*/g
const MD_LINE = /^\s*(?:#{1,6}\s+|[-*+]\s+|>\s*|\d+[.)]\s+)/

/** 去掉模型漏写的候选编号（「引用 [c12] 显示…」）：写作时的内部编号，用户看不懂 */
export const stripCites = (s: string | null | undefined) => String(s ?? '').replace(CITE, '').trim()

/** Markdown 去记号成一行纯文本 */
export function plainText(md: string | null | undefined): string {
  let s = String(md ?? '').replace(/!\[[^\]]*\]\([^)]*\)/g, '').replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
  s = s.replace(/(\*\*|__|\*|_|`)(\S(?:.*?\S)?)\1/g, '$2')
  return s.split('\n').map((ln) => ln.replace(MD_LINE, '').trim()).filter(Boolean).join(' ').replace(/\s+/g, ' ').trim()
}

/** 卡片上显示的要点：Core 给的 summary */
export const unitSummary = (u: Pick<FeedUnit, 'summary'>) => stripCites(u.summary)

/** 有没有「给用户看的那层」（Core layer=card：一句结论 + 要点）；没有的旧帖详情照旧显示全文 */
export const hasCardLayer = (u: Pick<FeedUnit, 'layer'>) => u.layer === 'card'

/** 卡片顶部的类目：Core 给的 tags（模型写的短类目，可以是空）；从不截断，卡片上一行放不下的整个藏起来（FeedCard 量宽度），详情里全部显示 */
export const unitTags = (u: Pick<FeedUnit, 'tags'>): string[] => (Array.isArray(u.tags) ? u.tags.filter(Boolean) : [])
