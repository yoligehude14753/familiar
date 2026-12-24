// 时分的写法：24 小时制、补零（01:05），中英文一样。bugs-0.3.9.3 MC16：凌晨的「1:00」不补零，看着像通话时长。
// 聊天时间分隔、长按菜单、产物列表、版本行、format.time / stamp 都用它；不依赖 DOM，测试：web/test/clock.test.ts
// when / dayLabel / schedule（频率人话）也在这里，format.ts 原样转出
import { lang, locale, t } from './i18n'

export const toDate = (v: string | number | null | undefined) =>
  v == null ? null : new Date(typeof v === 'number' && v < 1e12 ? v * 1000 : v)

const pad = (n: number) => String(n).padStart(2, '0')
/** 「时:分」：01:05、14:30 */
export const hhmm = (d: Date) => `${pad(d.getHours())}:${pad(d.getMinutes())}`

/** 聊天时间分隔（E22）：今天「01:05」，昨天「昨天 01:05」，今年「10月29日 14:05」/「Oct 29, 14:05」，往年带年份 */
export function tsLabel(v: string | number, now = new Date()) {
  const d = toDate(v); if (!d || isNaN(+d)) return ''
  const hm = hhmm(d)
  if (now.toDateString() === d.toDateString()) return hm
  const y = new Date(now); y.setDate(now.getDate() - 1)
  if (y.toDateString() === d.toDateString()) return t('昨天 {0}', hm)
  const opt: Intl.DateTimeFormatOptions = { month: 'short', day: 'numeric', ...(d.getFullYear() !== now.getFullYear() ? { year: 'numeric' } : {}) }
  return lang === 'en' ? `${d.toLocaleDateString(locale, opt)}, ${hm}` : `${d.toLocaleDateString(locale, opt)} ${hm}`
}

const rel = () => new Intl.RelativeTimeFormat(locale, { numeric: 'auto' })
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1)
const startOf = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()

/** 今天/昨天/明天用相对词（Intl.RelativeTimeFormat），其余按语言的月日 */
export function when(v: string | number | null | undefined) {
  const d = toDate(v); if (!d || isNaN(+d)) return ''
  const days = Math.round((startOf(d) - startOf(new Date())) / 864e5)
  const hm = hhmm(d)
  if (Math.abs(days) <= 1) return `${cap(rel().format(days, 'day'))} ${hm}`
  return `${d.toLocaleDateString(locale, { month: 'short', day: 'numeric' })} ${hm}`
}

export function dayLabel(day: string) {
  const d = new Date(day + (day.length === 10 ? 'T00:00:00' : ''))
  if (isNaN(+d)) return day
  const diff = Math.round((startOf(d) - startOf(new Date())) / 864e5)
  if (diff === 0 || diff === -1) return cap(rel().format(diff, 'day'))
  return d.toLocaleDateString(locale, { month: 'short', day: 'numeric', weekday: 'short' })
}

// 2024-01-01 是周一
const WDI: Record<string, number> = { mon: 1, tue: 2, wed: 3, thu: 4, fri: 5, sat: 6, sun: 7 }
const wd = (k: string) => WDI[k.toLowerCase()] ? new Date(2024, 0, WDI[k.toLowerCase()]).toLocaleDateString(locale, { weekday: 'short' }) : k
const list = (a: string[]) => a.join(lang === 'zh' ? t('、') : ', ')
const unit = (n: number, u: 'second' | 'minute' | 'hour' | 'day') => new Intl.NumberFormat(locale, { style: 'unit', unit: u, unitDisplay: 'long' }).format(n)

const hm24 = (s: string) => { const [h, m] = s.split(':').map(Number); return hhmm(new Date(2024, 0, 1, h, m)) }
/** schedule_key 的人话版本；时间写法和 when() 一致（按 locale）；认不出写“自定义频率”，不露原始 key */
export function schedule(key: string) {
  if (!key) return ''
  // 语法同 core/src/pam/base/schedule.py：runonce@ISO | interval@{n}{s|m|h|d} | hourly@[MM] | daily@HH:MM | weekly@mon,wed-HH:MM | monthly@1,15-HH:MM | yearly@M:D-HH:MM
  let m = key.match(/^daily@(\d{1,2}:\d{2})$/)
  if (m) return t('每天 {0}', hm24(m[1]))
  m = key.match(/^weekly@([a-z,]+)-(\d{1,2}:\d{2})$/i)
  if (m) return t('每{0} {1}', list(m[1].split(',').map(wd)), hm24(m[2]))
  m = key.match(/^monthly@([\d,]+)-(\d{1,2}:\d{2})$/)
  if (m) return t('每月 {0} 日 {1}', list(m[1].split(',')), hm24(m[2]))
  m = key.match(/^yearly@(\d+):(\d+)-(\d{1,2}:\d{2})$/)
  if (m) return t('每年 {0} {1}', new Date(2024, +m[1] - 1, +m[2]).toLocaleDateString(locale, { month: 'short', day: 'numeric' }), hm24(m[3]))
  m = key.match(/^interval@(\d+)([smhd])$/)
  if (m) return t('每 {0}', unit(+m[1], ({ s: 'second', m: 'minute', h: 'hour', d: 'day' } as const)[m[2] as 's']))
  m = key.match(/^hourly@?(\d{0,2})$/)
  if (m) return m[1] ? t('每小时第 {0} 分', m[1]) : t('每小时')
  m = key.match(/^runonce@(.+)$/)
  if (m) return t('一次 · {0}', when(m[1]))
  return t('自定义频率')
}
