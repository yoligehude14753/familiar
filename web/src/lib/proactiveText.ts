// 「主动消息」设置的文字（摘要、「什么算值得说」三个档和选中那档的一句话、「主动找你的事」四个类别开关、Core 时间显示）：页面和单测共用，不依赖界面组件。
import { locale, t } from './i18n'
import { mdDay } from './forgetCard'
import { displayTitle } from './labelText'

export interface ProactiveSettingsData {
  enabled: boolean
  snooze_until?: string
  /** 什么算值得说：三个档；旧 Core 没有这个字段时不显示选择 */
  speak_up?: SpeakUp
  quiet_hours: { enabled: boolean; start: string; end: string; learned?: boolean }
  morning?: { enabled: boolean }
  timezone: string
  /** 类别开关（goal / studying / coldstart / task 真正还有出口）：旧 Core 没有这个字段时不显示「主动找你的事」这一节 */
  categories?: { key: string; enabled: boolean; paused_until?: string }[]
  noted_preferences: string[]
  /** 从哪些地方主动（T-205）：六个来源开关；旧 Core 没有时不显示这一节 */
  sources?: SourceRow[]
  /** 你说过不要的事：点过的「这类事以后不用管」、👎、按类关闭、聊天里说的都在这一处，新的在前；到期的 Core 已经去掉 */
  dont?: DontRow[]
  /** 他亲手关掉的旧类别（设置页不再列十一个类别）：列在「暂时静音的类」里，恢复 = categories [{key, enabled: true}] */
  off_categories?: { key: string; label: string }[]
  /** 今天已经发了几条主动消息（本地今天）；旧 Core 没有这个字段时不写那一句 */
  delivered_today?: number
}

export type SourceKey = 'message' | 'order' | 'file' | 'photo' | 'calendar' | 'outside'
export type SourceRow = { key: SourceKey; enabled: boolean }
/** scope：kind = 这一类（这类事以后不用管、👎、按类说的），one = 只这一件；at / until 毫秒，until null = 不到期 */
export type DontRow = { id: string; what: string; scope: 'kind' | 'one'; said: string; type: string; at: number | null; until: number | null }

export function sourceLabel(k: SourceKey) {
  return ({ message: t('别人发来的消息'), order: t('订单'), file: t('新文件'), photo: t('相册'), calendar: t('日程'), outside: t('外部信息') } as Record<SourceKey, string>)[k] ?? t('其他来源')
}

/** 要显示的来源：iPhone 上读不到别人发来的消息，不显示那一行；Core 给了不认识的键也不显示 */
export function visibleSources(rows: SourceRow[] | undefined, ios: boolean): SourceRow[] {
  const known: SourceKey[] = ['message', 'order', 'file', 'photo', 'calendar', 'outside']
  return (rows ?? []).filter((r) => known.includes(r.key) && !(ios && r.key === 'message'))
}

/** 「主动找你的事」这一节：11 个类别里真正还有闸、关掉就不发的三个（goal 目标进展 / studying 目标简报 / coldstart 每日两问）。
 *  顺序 = 设置页里的顺序；键和 Core 的 proactive_settings.OUTLET_CATEGORY 对齐。
 *  不列 task（定时任务出错）：用户自己交办的定时任务按设计不受主动设置约束，给它一个开关等于给一个关不掉任何东西的假控件；
 *  其余七个旧类别已经没有生产者。Core 以后加的键也不显示。 */
export type CategoryKey = 'goal' | 'studying' | 'coldstart'
export const CATEGORY_KEYS: CategoryKey[] = ['goal', 'studying', 'coldstart']

export function categoryLabel(k: CategoryKey) {
  return ({ goal: t('目标进展'), studying: t('目标简报'), coldstart: t('每日两问') } as Record<CategoryKey, string>)[k]
}

/** 开关下面那行灰字：现在三个类别都不需要额外解释（没有 producer 的键不显示，也就没有「说明它不管什么」的活） */
export function categoryNote(_k: CategoryKey) {
  return ''
}

/** 要显示的类别：按上面这个固定顺序（不看 Core 给的先后）；旧 Core 没有 categories 字段 → 空（整节不显示，不画空壳）；
 *  Core 给了不认识的键也不显示 */
export function visibleCategories(rows: ProactiveSettingsData['categories']): { key: CategoryKey; enabled: boolean }[] {
  const all = rows ?? []
  return CATEGORY_KEYS.flatMap((key) => {
    const r = all.find((x) => x.key === key)
    return r ? [{ key, enabled: r.enabled }] : []
  })
}

/** 关一个类别发出去的 patch 和改完之后的值（乐观更新用）：走和「暂时静音的类」恢复同一个通道 proactive.settings.update */
export function categorySave(s: ProactiveSettingsData, key: CategoryKey, enabled: boolean): [Record<string, unknown>, ProactiveSettingsData] {
  return [{ categories: [{ key, enabled }] }, { ...s, categories: (s.categories ?? []).map((y) => (y.key === key ? { ...y, enabled } : y)) }]
}

/** 「你说过不要的事」一行的灰字：第一行 这一类 / 只这一件 · 哪天说的 · 到哪天；第二行他当时的话（👎 写「点了 👎」） */
export function dontMeta(r: DontRow, now = Date.now()): [string, string] {
  const parts = [r.scope === 'kind' ? t('这一类') : t('只这一件')]
  if (r.at) parts.push(mdDay(r.at, now))
  if (r.until) parts.push(t('到 {0}', mdDay(r.until, now)))
  const said = r.said === '👎' ? t('点了 👎') : r.said ? t('「{0}」', r.said) : ''
  return [parts.join(' · '), said]
}

export const dontTitle = (r: DontRow) => displayTitle(r.what) || t('主动消息')
export const withdrawnToast = (r: DontRow) => t('已撤回「{0}」，以后可以再提这类事。', dontTitle(r))


export type SpeakUp = 'urgent' | 'worth' | 'interesting'
export const SPEAK_UP: SpeakUp[] = ['urgent', 'worth', 'interesting']

/** 三个档的名字，和选中那档的一句话（第一人称，只说我会怎么做，不讲内部规则） */
export function speakUpLabel(v: SpeakUp) {
  return v === 'urgent' ? t('只说要紧的') : v === 'interesting' ? t('有意思的也说') : t('值得的才说')
}
export function speakUpHint(v: SpeakUp) {
  return v === 'urgent' ? t('只有不说就会耽误的事，我才找你。')
    : v === 'interesting' ? t('我觉得你会感兴趣的新东西，也会告诉你。')
      : t('对你眼下用得上的事，我才找你。')
}

/** 时区给人看的名字（「中国标准时间」）；读不出来写 UTC+8 */
function zoneName(tz: string | undefined, offMin: number) {
  try {
    const n = tz && new Intl.DateTimeFormat(locale, { timeZone: tz, timeZoneName: 'long' }).formatToParts(new Date()).find((p) => p.type === 'timeZoneName')?.value
    if (n) return n
  } catch { /* 不认识的时区名：退回偏移 */ }
  const a = Math.abs(offMin)
  return `UTC${offMin < 0 ? '-' : '+'}${Math.floor(a / 60)}${a % 60 ? ':' + String(a % 60).padStart(2, '0') : ''}`
}

/** Core 给的 ISO 时间（带所在地的偏移）按所在地的钟点显示：和 Core 实际生效的时刻、Android 的写法一致。
 *  这台设备此刻的偏移和所在地不同时后面标出时区（G-C8-24），免得和别的页面按设备显示的钟点混。
 *  中文「10月31日周五 00:00」，英文「Fri, Oct 31, 00:00」；过期或读不懂返回 '' */
export function coreTimeLabel(iso?: string, tz?: string) {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::\d{2}(?:\.\d+)?)?(Z|([+-])(\d{2}):?(\d{2}))?$/.exec(iso || '')
  const at = new Date(iso || '').getTime()
  if (!m || isNaN(at) || at <= Date.now()) return ''
  const [y, mo, d, hh, mm] = m.slice(1, 6).map(Number)
  const wd = new Date(Date.UTC(y, mo - 1, d)).getUTCDay()
  const hm = `${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}`
  const zh = locale.startsWith('zh')
  const label = zh ? `${mo}月${d}日${'日一二三四五六'.split('').map((x) => '周' + x)[wd]} ${hm}`
    : `${['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'][wd]}, ${['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][mo - 1]} ${d}, ${hm}`
  if (!m[6]) return label
  const off = m[6] === 'Z' ? 0 : (m[7] === '-' ? -1 : 1) * (Number(m[8]) * 60 + Number(m[9]))
  if (off === -new Date(at).getTimezoneOffset()) return label
  const name = zoneName(tz, off)
  return zh ? `${label}${t('（')}${name}${t('）')}` : `${label} (${name})`
}

/** 暂停到的时间；没暂停或已过期返回 '' */
export function snoozeLabel(s: ProactiveSettingsData) {
  return coreTimeLabel(s.snooze_until, s.timezone)
}

/** 「通知」页里那一行的灰字摘要 */
export function proactiveSummary(s: ProactiveSettingsData) {
  if (!s.enabled) return t('已关闭')
  const sn = snoozeLabel(s)
  if (sn) return t('暂停到 {0}', sn)
  const on = t('开启')
  return s.quiet_hours.enabled ? t('{0} · {1}–{2} 安静', on, s.quiet_hours.start, s.quiet_hours.end) : on
}

/** 「什么算值得说」下面最多一句：选中那档我会怎么做。内部怎么判断、怎么克制不写给他看（用户 11-12）；旧 Core 没有 speak_up 时不写 */
export function disturbNote(s: ProactiveSettingsData) {
  return s.speak_up ? speakUpHint(s.speak_up) : ''
}

/** 今天的用量一句话：「今天已经主动找你 2 次」。是他自己看不到的事实（Core 的 delivered_today），不是内部规则：
 *  为什么变少（连着没回先少发、滚动窗口的额度）一个字都不写。旧 Core 没有这个字段时不写。 */
export function deliveredTodayNote(s: ProactiveSettingsData) {
  return typeof s.delivered_today === 'number' ? t('今天已经主动找你 {0} 次', s.delivered_today) : ''
}
