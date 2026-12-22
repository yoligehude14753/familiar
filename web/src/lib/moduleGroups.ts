// 功能开关的分组（T-524，docs/design/modules.md「分组」）：用途组只放默认开的，默认关的都在折叠的「实验」组，打开实验项前先确认。
// 用途组用用户 11-12 定的 B 方案，和设置根页（lib/settingsRows.ts SECTIONS）同一套：组由 Core 给的 group id 定，端上只管显示组名。
// 子功能（CHILD_OF：动态无限流、点子、回收站……）不在管理页列，在所属功能的详情页里开关（pages/FeatureDetail.tsx）。测试：web/test/moduleGroups.test.ts
import { t } from './i18n'
import { DEFAULT_OFF, type ModuleInfo, type ModuleTable } from './modules'

export const GROUP_ORDER = ['main', 'assistant', 'background', 'sources', 'models', 'security', 'appearance'] as const
export type GroupId = (typeof GROUP_ORDER)[number] | 'experiment'

export const groupLabel = (g: GroupId): string => ({
  main: t('主功能'), assistant: t('助理能力'), background: t('后台与主动'), sources: t('数据来源'), models: t('模型与算力'),
  security: t('安全与隐私'), appearance: t('外观与人格'), experiment: t('实验'),
})[g]
/** 旧 Core（11-12 之前）下发的组 id */
const LEGACY_GROUP: Record<string, GroupId> = { data: 'sources', goals: 'background', act: 'assistant', model: 'models', other: 'appearance' }

/** 子功能 -> 所属功能：只在所属功能的详情页里开关，管理页（含实验页）不单列。所属功能可以是基础功能（记忆、产物），它们在管理页只有「›」没有开关 */
export const CHILD_OF: Record<string, string> = {
  feed_stream: 'feed', ideas: 'goals', trash: 'artifacts', relationships: 'memory', im_patrol: 'proactive',
  agent_ingest: 'ingest', share_receive: 'model_sources', pupu_persona: 'soul', pupu_avatar: 'soul', groups: 'bots', inspiration_demo_run: 'inspiration',
}
/** 只有行名的子功能：行名就是界面文字、不写说明；默认关但不弹「实验」确认；所属功能关着时整行不出现；放在所属功能详情页「设置」那组里 */
export const PLAIN_CHILD = new Set(['inspiration_demo_run'])
export const childrenOf = (id: string) => Object.keys(CHILD_OF).filter((k) => CHILD_OF[k] === id)
/** 有详情页的基础功能（不能关，管理页只给「›」进详情页） */
export const CORE_WITH_DETAIL = ['memory', 'artifacts'] as const
/** 不给开关的（用户 11-12 Q7：搜索不给关）。万一已经关着，仍列出来让人能打开 */
export const NO_SWITCH = new Set(['search'])

type Row = [string, ModuleInfo]

export function groupOf(id: string, m: Pick<ModuleInfo, 'default' | 'sensitive'> & { group?: string; experimental?: boolean }): GroupId {
  if (m.experimental || m.group === 'experiment') return 'experiment'
  if (m.group && (GROUP_ORDER as readonly string[]).includes(m.group)) return m.group as GroupId
  if (m.group && LEGACY_GROUP[m.group]) return LEGACY_GROUP[m.group]
  if (m.sensitive) return 'assistant' // 高敏手机能力默认关也不进实验组（用户 11-30）；Core 正常会带 group，这里只兜没带的
  return m.default === false || (m.default == null && DEFAULT_OFF.has(id)) ? 'experiment' : 'appearance'
}

/** 按用途组排好（组内保持注册表顺序，空组不出），实验项单独一份 */
export function splitGroups(rows: Row[]): { groups: [GroupId, Row[]][]; experiments: Row[] } {
  const by = new Map<GroupId, Row[]>()
  for (const r of rows) { const g = groupOf(r[0], r[1]); by.set(g, [...(by.get(g) ?? []), r]) }
  return { groups: GROUP_ORDER.filter((g) => by.get(g)?.length).map((g) => [g, by.get(g)!]), experiments: by.get('experiment') ?? [] }
}

export type ExperimentAsk = { title: string; lead: string; also: string; note: string; scope: string }

/** 打开一个实验项前的确认（switch-experiment）：它做什么、一并打开哪些（只列现在关着的依赖）、不在支持范围、这次只开哪些 */
export function experimentAsk(table: ModuleTable, id: string): ExperimentAsk {
  const m = table[id]
  const name = m?.name || id
  const deps = (m?.requires ?? []).filter((r) => table[r] && !table[r].enabled).map((r) => table[r].name || r)
  return {
    title: t('打开「{0}」？', name),
    lead: m?.summary || '',
    also: deps.length ? t('一并打开：{0}', deps.join(t('、'))) : '',
    note: t('这个功能不在支持范围内，可能不完整。'),
    scope: deps.length ? t('本次打开{0}和它需要的{1}，不打开其他实验项。', name, deps.join(t('、'))) : t('本次打开{0}，不打开其他实验项。', name),
  }
}
