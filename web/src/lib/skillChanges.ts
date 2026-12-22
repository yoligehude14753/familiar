// 技能页顶上「最近变化」（DEC-113，T-418/T-420）：skills.changes 给 7 天内每晚审计新增、改写、淘汰的，和自带技能升级时另存、下线的；
// kept 是升级时另存、还没找回的那份。只在技能页看，不发消息。同 Android SkillsScreen 的同名文案。
import { tsLabel } from './clock'
import { t } from './i18n'

export type SkillChange = { at: number; kind: string; name: string; ui_title: string }
export type KeptSkill = { local: string; name: string; title: string; at: number }

export function changeLabel(kind: string): string {
  switch (kind) {
    case 'added': return t('新学会')
    case 'rewritten': return t('改写了做法')
    case 'retired': return t('不再用了')
    case 'kept_local': return t('自带的升级了，你改过的那份另存着')
    case 'removed': return t('新版本不再自带')
    default: return ''
  }
}

/** 一行副标题：「11月10日 03:12 · 新学会」（今天只写时分、昨天写「昨天」）；认不出的 kind 不显示 */
export function changeLine(c: SkillChange): string {
  const label = changeLabel(c.kind)
  return label ? `${tsLabel(c.at)} · ${label}` : ''
}

export const visibleChanges = (xs: SkillChange[]) => xs.filter((c) => changeLabel(c.kind))
