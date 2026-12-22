// 日记页的纯逻辑（pages/Diaries.tsx 用）：卡片上的日期怎么写、列表怎么按月分组。标题和一句话由 Core 的 card 给（M59），端上不再从正文里取。
import type { Diary } from './types'
import { locale } from './i18n'

const utc = (d: string) => new Date(`${d}T00:00:00.000Z`)
const fmt = (d: string, o: Intl.DateTimeFormatOptions, loc: string) => utc(d).toLocaleDateString(loc, { ...o, timeZone: 'UTC' })

/** 正文里给程序看的注释不显示 */
export const stripComments = (s: string) => s.replace(/<!--[\s\S]*?(-->|$)/g, '')

/** 卡片上的日期：「11月11日 周三」/「Nov 11, Wed」 */
export const diaryDay = (date: string, loc: string = locale) => {
  const day = fmt(date, { month: 'short', day: 'numeric' }, loc), wd = fmt(date, { weekday: 'short' }, loc)
  return loc.startsWith('zh') ? `${day} ${wd}` : `${day}, ${wd}`
}
/** 详情里的日期：「2026年11月11日 星期三」/「Wednesday, November 11, 2026」 */
export const diaryLongDay = (date: string, loc: string = locale) => fmt(date, { year: 'numeric', month: 'long', day: 'numeric', weekday: 'long' }, loc)
/** 分组标题：「2026年11月」/「November 2026」 */
export const diaryMonth = (date: string, loc: string = locale) => fmt(date, { month: 'long', year: 'numeric' }, loc)

/** Core 给的 card；旧 Core（M59 之前）没有这一层时，端上用正文开头一句和日期顶上，整页不能因为缺一个字段崩 */
export function cardOf(d: Diary): Diary['card'] {
  if (d.card && typeof d.card === 'object') return d.card
  const body = stripComments(d.diary ?? '').trim()
  const first = (body.split('\n').find((l) => l.trim())?.trim() ?? '').match(/^.*?[。.！？!?]|^.*$/)?.[0] ?? ''
  const title = (d.title || '').trim() || first.replace(/[。.]$/, '').slice(0, 30)
  return { date: d.date, month: (d.date ?? '').slice(0, 7), title, summary: d.summary ?? '' }
}

export type DiaryCard = { date: string; day: string; title: string; summary: string }
/** 卡片上给用户看的那一层：标题、一句话都来自 Core 的 card（没有标题的旧数据 Core 已取正文开头一句）；标题为空（连正文都没有）时标题写日期 */
export function diaryCard(d: Diary, loc: string = locale): DiaryCard {
  const c = cardOf(d)
  return { date: d.date, day: diaryDay(d.date, loc), title: c.title || diaryLongDay(d.date, loc), summary: c.summary }
}

/** 新的在前，按月分组（月份取 Core 给的 card.month） */
export function diaryMonths(entries: Diary[], loc: string = locale): { month: string; cards: DiaryCard[] }[] {
  const out: { key: string; month: string; cards: DiaryCard[] }[] = []
  for (const d of [...entries].sort((a, b) => b.date.localeCompare(a.date))) {
    const last = out[out.length - 1], key = cardOf(d).month
    if (last?.key === key) last.cards.push(diaryCard(d, loc)); else out.push({ key, month: diaryMonth(d.date, loc), cards: [diaryCard(d, loc)] })
  }
  return out.map(({ month, cards }) => ({ month, cards }))
}
