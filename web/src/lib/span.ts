// 用时的写法（「12 秒」「3 分 05 秒」「1 小时 2 分」）只在这一处拆：手机卡、过程时间线、工作流、等待时长原来各写一份，
// 谁的数字不是有限数（旧 Core 没给 elapsed_ms、时间戳缺一个）谁就写出「NaN 小时 NaN 分」。现在拆不出来就返回 null，由调用方什么都不显示。
import { t } from './i18n'

export interface SpanOpts {
  /** 秒的取整：floor 用于「已经过去多久」（不提前进位），round 用于「一共用了多久」 */
  round?: 'floor' | 'round'
  /** 最少显示几秒（过程时间线不写「0 秒」） */
  min?: number
  /** 「3 分 05 秒」补零；工作流历史上写「3 分 5 秒」 */
  pad?: boolean
}

/** 毫秒 → 总秒数；不是有限数（undefined / null / NaN / Infinity）返回 null */
export function spanSeconds(ms: number | null | undefined, o: SpanOpts = {}): number | null {
  if (typeof ms !== 'number' || !Number.isFinite(ms)) return null
  const s = (o.round === 'round' ? Math.round : Math.floor)(ms / 1000)
  return Math.max(o.min ?? 0, s)
}

/** 用时文字；拆不出来返回 ''（调用方据此整段不显示，不要自己再拼） */
export function spanText(ms: number | null | undefined, o: SpanOpts = {}): string {
  const s = spanSeconds(ms, o)
  if (s === null) return ''
  const sec = (n: number) => (o.pad === false ? n : String(n).padStart(2, '0'))
  if (s < 60) return t('{0} 秒', s)
  if (s < 3600) return t('{0} 分 {1} 秒', Math.floor(s / 60), sec(s % 60))
  return t('{0} 小时 {1} 分', Math.floor(s / 3600), Math.floor((s % 3600) / 60))
}
