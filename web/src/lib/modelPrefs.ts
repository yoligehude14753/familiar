// 模型编辑页的「思考模式」「识图」两个开关（design-trace.md「模型配置里的两个开关」）：models.list 每行的 thinking / vision → 开关画成什么样；
// 改动走 models.prefs.set{id, thinking?, vision?}（vision:null = 回到自动判断）。字段见 proto/CONTRACT.md models.prefs.set
import { t } from './i18n'

export type ThinkingPref = { on: boolean; available: boolean; always?: boolean }
export type VisionPref = { on: boolean | null; auto: boolean | null; manual: boolean | null }

export type SwitchRow = { checked: boolean; disabled: boolean; sub: string }

/** 思考模式：认不出怎么开关的灰着写「这个模型不支持」；一直在想、关不掉的灰着打开 */
export function thinkingRow(p?: ThinkingPref | null): SwitchRow | null {
  if (!p) return null
  if (p.available) return { checked: p.on, disabled: false, sub: t('让模型先想再答，回答更稳，会多用一些额度') }
  if (p.always) return { checked: true, disabled: true, sub: t('这个模型一直会先想，关不掉') }
  return { checked: false, disabled: true, sub: t('这个模型不支持') }
}

/** 识图：生效的值为准，不知道（null）时照常送图、画成开着；手动定过的另给「改回自动判断」 */
export function visionRow(p?: VisionPref | null): (SwitchRow & { manual: boolean }) | null {
  if (!p) return null
  return { checked: p.on !== false, disabled: false, sub: t('关掉后，发给这个模型的图会先转成文字'), manual: p.manual != null }
}
