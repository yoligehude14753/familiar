// 产物出处（T-146）：预览页「来自…」一行的文案和去处。两端同一套说法，Android 见 ArtifactPreview.kt sourceLine。
import type { ArtifactSource } from './types'
import { t } from './i18n'

export function sourceText(s: ArtifactSource): string {
  if (s.kind === 'goal') return s.gone ? t('来源目标已删除') : s.title ? t('来自目标「{0}」', s.title) : t('来自一个目标')
  if (s.gone) return t('来源对话已删除')
  if (s.session_kind === 'main') return t('来自主聊天')
  return s.title ? t('来自对话「{0}」', s.title) : t('来自一段对话')
}

/** 点了去哪：目标详情或那段对话；来源删了不能点（null） */
export function sourceRoute(s: ArtifactSource): [string, Record<string, string>] | null {
  if (s.gone) return null
  if (s.kind === 'goal') return ['goals', { g: s.goal_id }]
  return s.session_kind === 'main' ? ['chat', {}] : ['chat', { s: s.session_id }]
}
