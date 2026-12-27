// 「忘掉 X」预览卡和记忆页「不再记的话题」的说法（T-097，原型 R2 72-forget / 72-memory，C01–C15、C28–C33）。
// 卡的 data / state 见 proto/CONTRACT.md「遗忘预览卡」；组件在 components/ForgetCard.tsx、pages/Memory.tsx。单测 test/forgetCard.test.ts
import { t } from './i18n'

export type ForgetItem = { text: string; sensitive?: boolean; at?: number }
export type ForgetCategory = { key: 'memory' | 'chat' | 'material'; count: number; items: ForgetItem[] }
export type ForgetData = {
  plan_id: string; topic: string; status: 'pending' | 'not_found' | 'too_broad'
  categories: ForgetCategory[]; followups?: boolean; block?: boolean; expires_at?: number
}
export type ForgetState = {
  status?: 'forgetting' | 'forgotten' | 'residue' | 'cancelled' | 'expired' | 'failed'
  node_id?: string; cold_until?: number | null
  verified_clean?: boolean
  errors?: unknown
  residue?: unknown
}
/** 卡现在是哪一屏：pending 待确认（过了 expires_at 也按 expired 画，点了 Core 会回 expired） */
export type ForgetPhase = 'pending' | 'not_found' | 'too_broad' | 'forgetting' | 'forgotten' | 'residue' | 'cancelled' | 'expired' | 'failed'

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
/** 11月3日 / Nov 3；不是今年的带年份 */
export function mdDay(ms: number, now = Date.now()): string {
  const d = new Date(ms)
  return d.getFullYear() === new Date(now).getFullYear()
    ? t('{0}月{1}日@@md', d.getMonth() + 1, d.getDate(), MONTHS[d.getMonth()])
    : t('{0}年{1}月{2}日@@ymd', d.getFullYear(), d.getMonth() + 1, d.getDate(), MONTHS[d.getMonth()])
}

export function phase(d: ForgetData, st: ForgetState | null | undefined, now = Date.now()): ForgetPhase {
  if (d.status !== 'pending') return d.status
  if (st?.status) return st.status
  return d.expires_at && now > d.expires_at ? 'expired' : 'pending'
}

/** 一类的名字和条数：记忆条目 3 条 / 聊天原话 5 条 / 读到的材料 12 份 */
export function catLabel(c: Pick<ForgetCategory, 'key' | 'count'>): string {
  if (c.key === 'memory') return t('记忆条目 {0} 条', c.count)
  if (c.key === 'chat') return t('聊天原话 {0} 条', c.count)
  return t('读到的材料 {0} 份', c.count)
}

/** 预览那一句：只列有的类（C02） */
export const summary = (cats: ForgetCategory[]) => cats.filter((c) => c.count > 0).map(catLabel).join(t('；')) + t('。')
/** 忘掉之后的结果句（C10）：条数是预览时的，Core 清掉后卡上不再留原文 */
export const forgottenLine = (cats: ForgetCategory[]) => t('已忘掉：{0}。', cats.filter((c) => c.count > 0).map(catLabel).join(t('、')))
export const coldLine = (ms: number) => t('每日冷备最晚 {0} 后不再保留。', mdDay(ms))
export const blockLine = (topic: string, done: boolean) => (done ? t('已经忘掉，以后也不再记关于「{0}」的。', topic) : t('以后也不再记关于「{0}」的。', topic))

/** 展开后每一行：记忆条目是那一句；聊天原话「…」· 日期；材料只写类别 · 日期，不露正文 */
export function itemLine(key: ForgetCategory['key'], it: ForgetItem): string {
  const at = it.at ? mdDay(it.at) : ''
  if (key === 'memory') return it.text
  if (key === 'chat') return [t('「{0}」', it.text), at].filter(Boolean).join(' · ')
  return [it.text, at].filter(Boolean).join(' · ')
}

/** 卡上的状态行：没找到 / 太宽 / 忘掉中 / 结果 / 取消 / 过期 / 失败（C04–C13） */
export function statusLine(p: ForgetPhase, topic: string): string {
  switch (p) {
    case 'not_found': return t('没找到和「{0}」有关的内容。', topic)
    case 'too_broad': return t('你具体想忘掉哪一件事？说清话题或一段经历，我再找相关内容。')
    case 'forgetting': return t('正在忘掉…')
    case 'residue': return t('已清理部分内容，还有地方提到它。')
    case 'cancelled': return t('没有忘')
    case 'expired': return t('已过期，要忘掉的话，请重新说一次。')
    case 'failed': return t('没忘成，再试一次')
    default: return ''
  }
}

/** verified_clean=false：结果不算干净（有残留或部分清理失败），不能画成已忘干净；缺省按干净（旧 Core 不带这个字段） */
export const forgetVerifiedClean = (st: ForgetState | null | undefined): boolean => st?.verified_clean !== false

/** 单列 errors / residue 条目规整成可显示的行（不露对象 / 原始堆栈；字符串原样，对象取 message/note/error/code/where） */
function forgetRawLines(raw: unknown): string[] {
  const list = Array.isArray(raw) ? raw : raw == null ? [] : [raw]
  const out: string[] = []
  for (const x of list) {
    if (typeof x === 'string') {
      const s = x.trim()
      if (s) out.push(s)
    } else if (x && typeof x === 'object') {
      const o = x as Record<string, unknown>
      const s = [o.message, o.note, o.error, o.code, o.where].find((v) => typeof v === 'string' && v.trim())
      if (typeof s === 'string') out.push(s.trim())
    }
  }
  return out
}

export type ForgetIssue = { kind: 'error' | 'residue'; text: string }

/** Core 的残留 / 错误层名 -> 用户能看懂的说法；文件类条目（MEMORY.md / USER.md 等）及未知字符串原样透传 */
const FORGET_LAYER_LABELS: Record<string, () => string> = {
  compensation: () => t('待补偿的文件清理'),
  portrait: () => t('个人画像'),
  profile: () => t('关于你的画像'),
  memory: () => t('长期记忆'),
  memory_claims: () => t('长期记忆'),
  memory_items: () => t('记忆条目'),
  memory_fts: () => t('记忆搜索索引'),
  memory_changes: () => t('记忆变更记录'),
  memory_corrections: () => t('记忆更正记录'),
  messages: () => t('聊天记录'),
  messages_fts: () => t('聊天搜索索引'),
  observations: () => t('观察记录'),
  observation_bodies: () => t('观察记录正文'),
  agent_observations: () => t('会话观察记录'),
  agent_observation_bodies: () => t('会话观察正文'),
  comm_deliveries: () => t('消息投递记录'),
  backups: () => t('备份文件'),
  diary: () => t('记忆日记'),
  people: () => t('人物页'),
  groups: () => t('圈子'),
  goals: () => t('目标'),
  tasks: () => t('定时任务'),
  artifacts: () => t('产物'),
  sessions: () => t('会话'),
  summaries: () => t('对话摘要'),
  promises: () => t('承诺记录'),
  todos: () => t('待办清单'),
  skills: () => t('技能记录'),
  projects: () => t('项目记录'),
  alignment: () => t('相处总结'),
  uploads: () => t('上传文件'),
}

const hasErrorPrefix = (s: string): boolean => /^error\s*:/i.test(s.trim())
const stripErrorPrefix = (s: string): string => s.trim().replace(/^(?:error\s*:\s*)+/i, '').trim()

/** 规整单条状态文本：去掉 Core 的 error: 前缀，已知层名换成中文说法（附带的异常类型写在本土化层名后） */
function localizeForgetText(raw: string): string {
  const s = stripErrorPrefix(raw)
  if (!s) return ''
  const exact = FORGET_LAYER_LABELS[s]
  if (exact) return exact()
  const m = s.match(/^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.+)$/)
  const layer = m ? FORGET_LAYER_LABELS[m[1]] : undefined
  if (m && layer) return `${layer()}: ${m[2].trim()}`
  return s
}

/** 把 Core 返回的 errors / residue 合并规整成带标签的条目：两类都保留，errors 为空数组时也不丢 residue；
 *  residue 里 Core 回显的 error:<layer>: <exc> 归到错误类并去重，不把原始 error: 前缀或重复行露在卡上。 */
export function forgetIssues(st: ForgetState | null | undefined): ForgetIssue[] {
  const errors: ForgetIssue[] = []
  const residues: ForgetIssue[] = []
  const seenErrors = new Set<string>()
  const seenResidues = new Set<string>()
  for (const raw of forgetRawLines(st?.errors)) {
    const text = localizeForgetText(raw)
    if (!text || seenErrors.has(text)) continue
    seenErrors.add(text)
    errors.push({ kind: 'error', text })
  }
  for (const raw of forgetRawLines(st?.residue)) {
    const text = localizeForgetText(raw)
    if (!text) continue
    if (hasErrorPrefix(raw)) {
      if (seenErrors.has(text)) continue
      seenErrors.add(text)
      errors.push({ kind: 'error', text })
    } else {
      if (seenErrors.has(text) || seenResidues.has(text)) continue
      seenResidues.add(text)
      residues.push({ kind: 'residue', text })
    }
  }
  return [...errors, ...residues]
}

/** 把 Core 返回的 errors / residue 条目规整成可显示的行（两类合并；兼容旧调用方） */
export function forgetErrorLines(st: ForgetState | null | undefined): string[] {
  return forgetIssues(st).map((x) => x.text)
}

/** verified_clean=false 时的通用提醒（和 failed 区分：residue = 清了但仍可能有残留 / 有地方没清掉） */
export const residueWarning = (st: ForgetState | null | undefined): string | null =>
  st?.verified_clean === false ? t('没有完全清干净：有些地方可能还留着，请按下面的提示检查或重试。') : null

/** 结果是别的设备点出来的（C15）：state.node_id 不是本机 */
export const elsewhere = (st: ForgetState | null | undefined, me: string) => !!st?.node_id && !!me && st.node_id !== me

// ---- 记忆页「不再记的话题」（C28–C33）
export type BlockedTopic = { label: string; terms: string[]; at: number | null }
/** 换工作 · 11月12日说的；早先只记了说法的没有日期 */
export const topicLine = (x: BlockedTopic) => (x.at ? t('{0} · {1}说的', x.label, mdDay(x.at)) : x.label)
export const unblockedToast = (label: string) => t('已解除「{0}」，以后又会记了。已经忘掉的不会回来。', label)
