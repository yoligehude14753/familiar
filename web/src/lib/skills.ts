// 技能页的行（DEC-112，T-411）：skills.list 只给模型能看到的（连同停用的），四种来源分组，每行「停用」开关和「删除」（自带的只能停用）。
// 灵感库添加的标出「mili 装的」（模型用 skill_install 装的）和「已下架」；灵感库关着时这些显示为停用、开关不能动。同 Android PeopleScreen SkillsScreen。
import { t } from './i18n'

export type Skill = {
  name: string; ui_title: string; ui_summary: string; learned: boolean; builtin: boolean; amends: string | null; status: string
  enabled?: boolean; deletable?: boolean; source?: 'builtin' | 'learned' | 'yours' | 'inspiration'
  catalog_id?: string; added_by?: 'user' | 'agent'; delisted?: boolean; module_off?: boolean
}

export type SkillGroup = 'builtin' | 'learned' | 'yours' | 'inspiration'

export function skillGroup(s: Skill): SkillGroup {
  if (s.source) return s.source
  return s.builtin ? 'builtin' : s.learned ? 'learned' : 'yours'
}

export const groupLabel = (g: SkillGroup) => ({ builtin: t('自带'), learned: t('学到的'), yours: t('你的'), inspiration: t('从灵感库添加的') })[g]

/** 行尾的小标：mili 装的、已下架、灵感库关着 */
export function skillMarks(s: Skill): string[] {
  const out: string[] = []
  if (s.source === 'inspiration' && s.added_by === 'agent') out.push(t('mili 装的'))
  if (s.delisted) out.push(t('已下架'))
  if (s.module_off) out.push(t('灵感库关着'))
  return out
}
