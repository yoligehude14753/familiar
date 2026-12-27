// 上下文可观测（W3-T5，DSH 风格）：纯格式化 helper，组件 ContextInspector.tsx / Trace.tsx / Chat.tsx 共用。
// 只读 context.inspect / context.assembled 的结构化 manifest 与脱敏块，永远不会拿到原始提示词（除非 include_text 且 Core 已脱敏）。
import { t } from './i18n'
import { coreSessionId } from './chat'

export interface ContextInspectBlock {
  name: string
  scope: string
  source: string
  included: boolean
  skip_reason: string | null
  chars: number
  tokens: number
  sha256: string
  truncated: boolean
  cache_class?: string
  persist?: boolean
  text_redacted?: string | null
}

export interface ContextInspectResult {
  session_id?: string
  message_id?: string | null
  turn_id?: string | null
  at?: number | null
  layout?: string | null
  origin?: string | null
  lang?: string | null
  manifest?: Record<string, unknown> | null
  manifest_sha256?: string | null
  redacted?: boolean
  blocks?: ContextInspectBlock[]
  redaction_note?: string | null
}

/** context.inspect 请求参数：主聊天本地占位键 / 草稿键不能当 session_id 发给 Core（省略 = 主聊天），旁聊等真实 id 原样带。 */
export function inspectRequestParams(o: { sessionId?: string | null; messageId?: string | null; includeText?: boolean }): Record<string, unknown> {
  const params: Record<string, unknown> = {}
  const sid = coreSessionId(o.sessionId)
  if (sid) params.session_id = sid
  if (o.messageId) params.message_id = o.messageId
  if (o.includeText) params.include_text = true
  return params
}

export const shortHash = (value?: string | null, n = 8): string => {
  const s = String(value || '')
  return s.length > n ? s.slice(0, n) : s
}

export const blockScopeLabel = (scope: string | null | undefined): string => {
  switch (scope) {
    case 'system': return t('系统')
    case 'turn': return t('本轮')
    case 'session': return t('会话')
    case 'tool': return t('工具')
    default: return scope || t('未知')
  }
}

export const blockSkipText = (reason: string | null | undefined): string => {
  if (!reason) return ''
  switch (reason) {
    case 'disabled': return t('已关闭')
    case 'empty': return t('无内容')
    case 'unpreviewable': return t('不可预览')
    default: return reason
  }
}

export const blockStateLabel = (b: Pick<ContextInspectBlock, 'included' | 'skip_reason'>): string =>
  b.included ? t('已注入') : t('已跳过') + (b.skip_reason ? ` · ${blockSkipText(b.skip_reason)}` : '')

export const inspectTotals = (blocks: ContextInspectBlock[] | null | undefined) => {
  let included = 0, chars = 0, tokens = 0
  for (const b of blocks || []) {
    if (!b.included) continue
    included += 1
    chars += Number(b.chars) || 0
    tokens += Number(b.tokens) || 0
  }
  return { included, chars, tokens }
}

export const inspectSummary = (r: ContextInspectResult | null | undefined): string => {
  if (!r?.manifest) return t('还没有上下文记录')
  const tot = inspectTotals(r.blocks)
  const bits = [
    r.layout ? t('布局 {0}', r.layout) : '',
    t('{0} 个块已注入', tot.included),
    t('{0} token', tot.tokens),
    r.manifest_sha256 ? t('指纹 {0}', shortHash(r.manifest_sha256)) : '',
  ].filter(Boolean)
  return bits.join(' · ')
}

export const redactionNoteText = (note: string | null | undefined): string =>
  note === 'privacy_scope_unavailable' ? t('隐私策略不可读，块文本已隐藏。') : ''

export const capRedactedText = (text: string | null | undefined, cap = 4000): string =>
  String(text || '').slice(0, Math.max(0, cap))

/** data.storage.versions 的可能返回形状（T1 契约；字段名兼容 main/agent 与 main_db/agent_db，以及嵌套 versions） */
export interface StorageVersionsLike {
  pam?: number | null
  agent_sessions?: number | null
  main?: number | null
  main_db?: number | null
  agent?: number | null
  agent_db?: number | null
  versions?: StorageVersionsLike | null
}

export const storageVersionItems = (v: StorageVersionsLike | null | undefined): { key: 'main' | 'agent'; version: number }[] => {
  if (!v || typeof v !== 'object') return []
  const src = v.versions && typeof v.versions === 'object' ? v.versions : v
  const out: { key: 'main' | 'agent'; version: number }[] = []
  const main = src.pam ?? src.main ?? src.main_db
  const agent = src.agent_sessions ?? src.agent ?? src.agent_db
  if (typeof main === 'number' && Number.isFinite(main)) out.push({ key: 'main', version: main })
  if (typeof agent === 'number' && Number.isFinite(agent)) out.push({ key: 'agent', version: agent })
  return out
}

export const storageVersionsLine = (v: StorageVersionsLike | null | undefined): string | null => {
  const items = storageVersionItems(v)
  if (!items.length) return null
  return items.map((it) => it.key === 'main' ? t('主库 v{0}', it.version) : t('Agent 会话库 v{0}', it.version)).join(' · ')
}
