// Familiar Group 前端契约层：类型 / 地址 / RPC 封装 / 格式化 / 界面禁用词过滤（T-131 访客只读页、T-132 成员端 6 个路由）。
//
// 后端未接时页面呈现错误态而不是假数据：
//   这里所有读接口都走真实方法名（projects.list / projects.get / iterations.list / iterations.get /
//   reviews.get / reviews.start / sessions.read / projects.members.list / member.invite / iterations.fork），
//   后端没注册某个方法时网关回 unknown_method，useGroupQuery 把它归到「取不到」→ 页面出 ErrorState 并给「重试」；
//   绝不返回本地编造的示例数据（假数据只允许出现在测试里）。
//
// 形状来源（不在前端自己发明字段）：core/src/pam/group_core/schemas/{project,iteration,review}.py 里冻结的
// 字段常量（Group 计划 §3.2），因此下面的接口按那份清单写，后端多给的字段一律忽略，少给的字段一律 optional
// 由页面降级显示（缺什么就不显示什么，不补默认值假装有数据）。
//
// 界面文案红线（Group 计划 §3.5 / docs/design/glossary.md）：用户看得到的字里不出现这些禁用词（见下方 BANNED_WORDS）。
// 后端与模型产出的文本（摘要、指令原文、检视结论）先过 scrub() 再上屏。
import { useCallback, useEffect, useRef, useState } from 'react'
import { useConn, useCore, useEvents } from './core'
import { cacheKey, queryCache } from './jobs'
import { flight } from './queryFlight'
import { userError } from './errors'
import { hhmm, toDate } from './clock'
import { lang, locale, num, t } from './i18n'
import type { EventFrame } from './types'

// ---------------------------------------------------------------------------
// 1. 枚举（与 group_core/principal.py、schemas/*.py 的冻结清单一一对应）
// ---------------------------------------------------------------------------

/** 项目里的身份（规范 §2.2 契约 A 的双平面模型）：平面 B 的成员只有 read / write 两档，
 *  增删成员、删项目、改策略这些管理动作只归项目 owner（也就是平面的 local_owner）。
 *  原来的 owner/admin/editor/reviewer/viewer/guest 六档已下线（REV-02：6×9 矩阵过度复杂且已出现漏洞）。 */
export type Role = 'owner' | 'write' | 'read'
/** 项目类型（project.json kind） */
export type ProjectKind = 'finance' | 'code' | 'research' | 'mixed'
/** 项目可见范围（project.json visibility） */
export type ProjectVisibility = 'team' | 'restricted' | 'link'
/** 迭代可见性：项目内 100% 全共享（team），单会话 private 已下线（REV-02 / WP-02）；
 *  redacted 只表示敏感内容在打包时被隐去，不代表谁能看不见——那是打包口径，不是权限口径 */
export type IterationVisibility = 'team' | 'redacted'
/** 账本行类型（add / patch）：墓碑行（tombstone）随单会话 Private 与自动降级一起下线，后端不再产出 */
export type IterationOp = 'add' | 'patch'
/** 文件变更类型 */
export type ChangeOp = 'add' | 'modify' | 'delete' | 'rename'
/** 检视三档结论：通过 / 存疑 / 不通过 */
export type Verdict = 'pass' | 'suspect' | 'fail'
/** 找问题三档严重度：阻断 / 主要 / 提示 */
export type Severity = 'blocker' | 'major' | 'minor'
/** 检视四轴（外加兼容别名） */
export type Axis = 'context_sufficiency' | 'data_provenance' | 'constraint_drift' | 'workaround_detection' | 'context_gap' | 'other'
/** 引用类型：文件原文 / 没有出处 / 没读 / 会话原文 / 工具调用 / 账本行 / 差异 */
export type EvidenceType = 'file_quote' | 'source_absent' | 'did_not_read' | 'session_quote' | 'tool_call' | 'ledger_row' | 'diff'
/** 成员状态 */
export type MemberStatus = 'active' | 'suspended' | 'left' | 'invited'

// ---------------------------------------------------------------------------
// 2. 数据形状
// ---------------------------------------------------------------------------

/** project.json members[]：成员 + 角色 */
export interface ProjectMember {
  member_id: string
  role: Role
  display_name?: string
}

/** 成员列表一行（projects.members.list；设备数与在线状态取不到就不显示那两项） */
export interface MemberRow extends ProjectMember {
  status?: MemberStatus
  device_count?: number | null
  online?: boolean | null
  email?: string | null
  joined_at?: string | number | null
  last_seen_at?: string | number | null
  invite_expires_at?: string | number | null
}

/** 交付物（T-133：挂 it_id，能一键反查生成它的迭代） */
export interface Deliverable {
  path: string
  it_id?: string | null
  artifact_id?: string | null
  bytes?: number | null
  updated_at?: string | number | null
  summary?: string | null
}

/** project.json（必填字段见 PROJECT_REQUIRED_FIELDS；页面用不到的 acl / keys 不声明） */
export interface Project {
  schema?: number
  project_id: string
  role?: 'read' | 'write' | null
  frozen?: boolean
  forked_to?: string | null
  name: string
  kind?: ProjectKind
  owner?: string
  visibility?: ProjectVisibility
  members?: ProjectMember[]
  defaults?: { review_profile?: string; sensitive_scan?: string }
  quota?: { bundle_max_bytes?: number | null; review_tokens_per_day?: number | null }
  created_at?: string | number | null
  root?: string
  meta?: Record<string, unknown>
  /** 以下五项后端可选给；没给就由页面按 iterations 自己算，不编 */
  deliverables?: Deliverable[]
  updated_at?: string | number | null
  /** 列表页直接要用的两个汇总（后端算好最省事；没给就不显示那一项） */
  current_iteration?: string | null
  pending_reviews?: number | null
}

/** checkpoint.inputs[]：当时用了哪些文件（present=false 表示当时文件已不在，不是数据错误） */
export interface CheckpointInput {
  path: string
  sha?: string | null
  bytes?: number | null
  present?: boolean
}

/** checkpoint.external_actions[]：AI 自己出去检索/调用外部的东西，authorized 缺省 false */
export interface ExternalAction {
  kind: string
  count?: number
  queries?: string[]
  authorized?: boolean
}

/** checkpoint（不可变：记录当时的指令、上下文、模型、工具白名单、外部动作授权位） */
export interface Checkpoint {
  id?: string
  prompt?: string
  inputs?: CheckpointInput[]
  model?: { id?: string; profile?: string } | null
  tools_allowed?: string[]
  external_actions?: ExternalAction[]
}

/** iterations.jsonl changes[] */
export interface Change {
  path: string
  op?: ChangeOp
  bytes?: number | null
  summary?: string | null
}

/** 账本行上的检视徽标（REVIEW_STUB_FIELDS） */
export interface ReviewStub {
  id?: string
  verdict: Verdict
  score?: number | null
}

/** iterations.jsonl 单行 */
export interface Iteration {
  op?: IterationOp
  it_id: string
  project_id?: string
  version?: string
  parent?: string | null
  at?: string | number | null
  by?: string | null
  session_id?: string | null
  checkpoint?: Checkpoint | null
  changes?: Change[]
  summary?: string
  flags?: string[]
  /** 时间线行上直接给的外部动作摘要（访客只读端点把 checkpoint.external_actions 摊到行上，省一次详情请求） */
  external_actions?: ExternalAction[]
  visibility?: IterationVisibility
  review?: ReviewStub | null
  target_it_id?: string | null
  backfilled?: boolean
  confidence?: number | null
  origin_kind?: string | null
}

/** review.json evidence[]：每条问题都必须落到文件位置 / 原文引用 / 可核对的事实之一 */
export interface Evidence {
  type?: EvidenceType
  path?: string | null
  loc?: string | null
  quote?: string | null
  searched_cols?: string[]
  detail?: string | null
}

/** review.json findings[].root_cause：规则引擎与门禁写的结构化原因（不是一句话，键见 report.py 的 _finding / CitationSchemaGate） */
export interface RootCause {
  /** 当时的检查点号 */
  checkpoint?: string
  /** 一句话说明 */
  detail?: string
  /** 门禁裁决（模型单独主张的结论被降级时记 model_only_downgraded） */
  gate?: string
}

/** review.json findings[] */
export interface Finding {
  id: string
  axis?: Axis
  severity: Severity
  claim: string
  evidence?: Evidence[]
  root_cause?: RootCause | null
  fix_suggestion?: string | null
}

/** review.json cost：{tokens, wall_ms}（wall_ms 是毫秒；不是 ms，见 schemas/review.py:_cost） */
export interface ReviewCost {
  tokens?: number | null
  wall_ms?: number | null
}

/** review.json limits：超时只说「覆盖了已完成的部分」，不假装跑完 */
export interface ReviewLimits {
  timeout?: boolean
  truncated?: string[]
}

/** review.json scope：只读挂载、被检视的会话、账本行数 */
export interface ReviewScope {
  mounts?: string[]
  readonly?: boolean
  sessions?: string[]
  ledger_rows?: number
}

/** review.json model：检视模型（id + role；不是一个名字字符串） */
export interface ReviewModel {
  id?: string
  role?: string
}

/** review.json axes.model：模型轴这一次跑没跑、降级没有、为什么（D-04：降级必须可见） */
export interface ReviewModelAxis {
  ran?: boolean
  degraded?: boolean
  /** no_model / timeout / bad_output / rules_only_profile / provider_error:<code> */
  reason?: string
  detail?: string
  findings?: number
  model_id?: string
  provider?: string
  tokens?: number
  wall_ms?: number
}

/** review.json axes.rules：规则轴这一次跑没跑、产出几条结论 */
export interface ReviewRulesAxis {
  ran?: boolean
  findings?: number
}

/** review.json axes：这次检视跑了几条轴（rules 一定有；model 可能没跑 → degraded） */
export interface ReviewAxes {
  rules?: ReviewRulesAxis
  model?: ReviewModelAxis
}

/** review.json（字段 = build_review 真正产出的那 12 个键；产品没存的键不在这里声明：
 *  status / rules_only / updated_at / appeals 目前没有任何后端产出，页面按缺失降级，不兜底猜） */
export interface Review {
  review_id?: string
  project_id?: string
  iteration?: string
  profile?: string | null
  model?: ReviewModel | null
  scope?: ReviewScope | null
  verdict?: Verdict
  score?: number | null
  findings?: Finding[]
  cost?: ReviewCost | null
  limits?: ReviewLimits | null
  created_at?: string | number | null
  /** 这次跑了几条轴（D-04）：没给 = 旧报告，按「只有规则轴」显示 */
  axes?: ReviewAxes | null
  /** 模型轴降级了没有（true = 这次只有规则轴）与原因词 */
  degraded?: boolean
  degraded_reason?: string
}

/** 检视任务流的状态词（pam/review/job_store.py 与 review.updated 事件同一套）：
 *  建任务 queued → 开跑 running → 收尾 done / failed / timeout / cancelled。 */
export type ReviewState = 'queued' | 'running' | 'done' | 'failed' | 'timeout' | 'cancelled'

/** reviews.get 回的 state 多一个「这一版还没检视过」（合法空态，不是错误） */
export type ReviewEnvelopeState = ReviewState | 'not_reviewed'

/** 状态词表 → 类型：**认不出来的值一律当「不知道」**（页面继续按上一次查询的结果渲染），
 *  绝不猜成 done / 不猜成 running —— 猜错会让「在跑」的检视看起来已经出结论。 */
const REVIEW_STATES: readonly ReviewState[] = ['queued', 'running', 'done', 'failed', 'timeout', 'cancelled']
const REVIEW_ENVELOPE_STATES: readonly string[] = ['not_reviewed', ...REVIEW_STATES]

export function asReviewState(v: unknown): ReviewState | undefined {
  return typeof v === 'string' && (REVIEW_STATES as readonly string[]).includes(v) ? v as ReviewState : undefined
}

export function asReviewEnvelopeState(v: unknown): ReviewEnvelopeState | undefined {
  return typeof v === 'string' && REVIEW_ENVELOPE_STATES.includes(v) ? v as ReviewEnvelopeState : undefined
}

/** 六态里「跑完了但没有报告」的三个：failed / timeout / cancelled（done 是出了结论，not_reviewed 是还没开场）。
 *  为什么单独列在这里：这是检视词表的第二处（也是最后一处）落点，页面 / 取数层都只许问 `isReviewStopped`，
 *  不要再各写一遍拿状态变量跟词面比较——「超时」这个词在运行状态表（jobs/vocab.py 的 task_runs / goal_loop_runs）
 *  里是**旧词**，在检视六态里是**新词**，逐词比较散在各处就没法保证读的是哪一套（ops/ci/ratchet_stale_status.py 的 P3）。 */
const REVIEW_STOPPED: readonly ReviewState[] = ['failed', 'timeout', 'cancelled']

/** 认不出来的词（含 not_reviewed / undefined / 后端将来新加的词）一律 false = 「不知道」，不猜成任何一态。 */
export function isReviewStopped(v: unknown): boolean {
  return typeof v === 'string' && (REVIEW_STOPPED as readonly string[]).includes(v)
}

/** reviews.get 的回执（pam/review/rpc.py:reviews_get）：review 是 review.json 原文，
 *  state 是「这一版检视到哪一步了」——not_reviewed / queued / running / done / failed / timeout / cancelled。 */
export interface ReviewEnvelope {
  review: Review | null
  iteration?: string
  state?: ReviewEnvelopeState
  report_md?: string
}

/** reviews.start 的回执（异步任务流，WP 后端改造后）：前置校验通过就立即回这四项，
 *  **不**代表已经有结论 —— 终态靠 review.updated 推过来，页面按 state 渲染「在跑」。 */
export interface ReviewStartAck {
  project_id: string
  iteration: string
  review_id: string
  state: ReviewState
}

/** reviews.cancel 的回执：`cancelled:false` 表示这条已经出结论了（reason 说明为什么没取消，
 *  状态词照旧给真实的那个），页面不把已有结论改写成「已取消」。 */
export interface ReviewCancelAck {
  review_id?: string
  cancelled?: boolean
  reason?: string
  state?: ReviewState
}

/** 切参数时的数据对账（错页防线，FIX-06 / Review §2.3）：state 里那份数据属于哪个 key。
 *
 *  「同一页从这一版切到那一版」时（`/p/x/i/it_0002/review` → `…/it_0003/review`），`params` 变了 key 就变了，
 *  但 `useState` 里还躺着上一个 key 的数据 —— 不丢掉就会在新地址上摆着上一版的内容（错页）。
 *  对得上 → 用 state 那份；对不上 → 只认新 key 的缓存（没有就是 null，宁可先出加载态，也不出别人的数据）。 */
export function keyedData<T>(dataKey: string, key: string, data: T | null, cached: (k: string) => T | null): T | null {
  if (dataKey === key) return data
  return cached(key)
}

/** 这份检视回执讲的是不是这一版：`iteration` 与 review.json 里的 `iteration` 都得对得上。
 *  缺字段当「对得上」（产品没存这个键是「没记」，不是「错页」）；写了别的版本号就是**错页**，一律不认。 */
export function sameReviewIteration(env: ReviewEnvelope, it: string): boolean {
  if (env.iteration != null && env.iteration !== it) return false
  const got = env.review?.iteration
  return got == null || got === it
}

/** 会话里的一条消息（tool 类型要能展开看参数与结果） */
export interface SessionMessage {
  role: 'user' | 'assistant' | 'tool' | 'system'
  text?: string
  at?: string | number | null
  tool?: { name?: string; args?: unknown; result?: unknown; state?: string | null } | null
}

/** 原会话（只读） */
export interface SessionRef {
  session_id: string
  title?: string | null
  member_id?: string | null
  member_name?: string | null
  at?: string | number | null
  it_id?: string | null
}

/** sessions.read 的返回：项目内全共享，谁都能读到正文（不再有 private 字段） */
export interface SessionRead {
  session?: SessionRef | null
  messages?: SessionMessage[]
}

/** 列表回执（分页） */
export interface Page<T> {
  items: T[]
  total: number
}

// ---------------------------------------------------------------------------
// 2b. 从某一版重跑（iterations.fork）与两线对比（iterations.compare）
//     形状照 core/src/pam/iteration/fork.py 的 ForkResult / ForkPrefillDTO / CompareDTO：
//     后端多给的键忽略，少给的键 optional（缺就少显示一项，不补默认值）。
// ---------------------------------------------------------------------------

/** 预填里每个输入文件的口径：pinned = 沿用当时那份，latest = 用现在磁盘上这份 */
export type InputMode = 'pinned' | 'latest'

/** 这个输入文件现在还是不是当时那份：一样 / 后来改过 / 现在没有了（当时就不在也算 missing） */
export type ShaStatus = 'match' | 'changed' | 'missing'

/** prefill.inputs[]：当时那份（sha / bytes / present）与现在这份（current_*）的对照 */
export interface ForkInput {
  path: string
  /** 当时那份的 sha256；当时没有就是空串 */
  sha?: string | null
  bytes?: number | null
  present?: boolean
  /** 现在磁盘上这份的 sha256；文件不在就是空串 */
  current_sha?: string | null
  current_bytes?: number | null
  current_present?: boolean
  sha_status?: ShaStatus
}

/** prefill（ForkPrefillDTO.to_payload）：重跑的预填 —— 当时的指令、输入、模型指纹、工具白名单 */
export interface ForkPrefill {
  source_project_id?: string
  source_it_id?: string
  source_version?: string
  prompt?: string
  inputs?: ForkInput[]
  /** 三种状态的计数（后端算好的）；键名就是 ShaStatus */
  drift?: Partial<Record<ShaStatus, number>>
  model?: { id?: string; profile?: string } | null
  tools_allowed?: string[]
  external_actions?: ExternalAction[]
  input_mode?: InputMode
}

/** iterations.fork 的回执（ForkResult）：新线在哪、首条迭代是什么、原线被冻成什么样、预填内容 */
export interface ForkResult {
  project_id: string
  origin_project_id?: string
  root?: string
  name?: string
  it_id?: string
  /** 新线首条的版本号，形如 v0.1-r1 */
  version?: string
  parent?: string | null
  target_it_id?: string
  /** 源迭代的版本号，形如 v0.1 */
  target_version?: string
  /** 源迭代的提交号；没有可用的提交快照（按账本清单搬的）时是空串 */
  target_commit?: string
  /** 带过去的文件数 */
  files?: number
  /** commit = 按版本快照逐字节检出；ledger = 按账本清单 + 当前工作区构造（这个项目没有版本库） */
  snapshot?: 'commit' | 'ledger' | string
  /** 账本清单里有、但当前工作区里已经没有的文件（只有 snapshot=ledger 才可能非空）；如实列出来，不假装搬全了 */
  missing?: string[]
  frozen?: Record<string, unknown>
  prefill?: ForkPrefill
}

/** 两线对比里的一条线（CompareDTO.base / .fork）：对齐到的那一版 + 这条线一共几版 */
export interface CompareLine {
  project_id: string
  name?: string
  version?: string
  it_id?: string
  root?: string
  iterations?: number
  /** pairs 里的单版信息才有：那一版的时间 / 摘要 / 快照号 */
  at?: string | number | null
  summary?: string
  commit?: string | null
}

/** pairs[]：同一个版本号在两条线上各是哪一版（一侧没有就是 null） */
export interface ComparePair {
  version: string
  base: CompareLine | null
  fork: CompareLine | null
}

/** changes[]：同一交付物在两条线上的差异；binary=true 时没有 diff 文本 */
export interface CompareChange {
  path: string
  change: 'added' | 'deleted' | 'modified'
  binary?: boolean
  base_bytes?: number | null
  fork_bytes?: number | null
  /** unified diff（--- base/<path> / +++ fork/<path>）；二进制是 null */
  diff?: string | null
  truncated?: boolean
}

/** summary：几增几删几改 + 二进制 / 文本各几份 */
export interface CompareSummary {
  modified?: number
  added?: number
  deleted?: number
  binary?: number
  text?: number
}

export interface CompareDTO {
  base: CompareLine
  fork: CompareLine
  /** 差异取的是两条线都有的最新一版 */
  aligned_version: string | null
  pairs: ComparePair[]
  changes: CompareChange[]
  summary: CompareSummary
}

// ---------------------------------------------------------------------------
// 3. 地址：7 个路由 <-> page 段（路由表在 App.tsx，地址形如 #/p/<pid>/i/<it>）
// ---------------------------------------------------------------------------

export type GroupRoute =
  | { kind: 'projects' }
  | { kind: 'project'; pid: string }
  | { kind: 'iteration'; pid: string; it: string }
  | { kind: 'review'; pid: string; it: string }
  | { kind: 'session'; pid: string; sid: string }
  | { kind: 'members'; pid: string }
  | { kind: 'compare'; pid: string; other: string }
  | { kind: 'shared'; tok: string }

const enc = encodeURIComponent
/** 段解回原样；地址里被截断的 % 序列不抛（宁可拿去查一次，也不让整页炸掉） */
const dec = (s: string): string => { try { return decodeURIComponent(s) } catch { return s } }

/** page 是否属于 Group 的路由（App.tsx 只挂这一处） */
export function parseGroupRoute(page: string): GroupRoute | null {
  const seg = page.split('/').filter(Boolean).map(dec)
  if (!seg.length) return null
  if (seg.length === 1 && seg[0] === 'projects') return { kind: 'projects' }
  if (seg.length === 2 && seg[0] === 'shared') return { kind: 'shared', tok: seg[1] }
  if (seg[0] !== 'p' || seg.length < 2) return null
  const pid = seg[1]
  if (seg.length === 2) return { kind: 'project', pid }
  if (seg.length === 3 && seg[2] === 'members') return { kind: 'members', pid }
  if (seg.length === 4 && seg[2] === 'i') return { kind: 'iteration', pid, it: seg[3] }
  if (seg.length === 5 && seg[2] === 'i' && seg[4] === 'review') return { kind: 'review', pid, it: seg[3] }
  if (seg.length === 4 && seg[2] === 's') return { kind: 'session', pid, sid: seg[3] }
  // 两线对比：p/<pid>/compare/<otherPid>（两条线是不同项目，所以要有第二个项目号）
  if (seg.length === 4 && seg[2] === 'compare') return { kind: 'compare', pid, other: seg[3] }
  return null
}

/** 造地址（传 go(groupLink.iteration(pid, it)) 就行） */
export const groupLink = {
  projects: () => 'projects',
  project: (pid: string) => `p/${enc(pid)}`,
  iteration: (pid: string, it: string) => `p/${enc(pid)}/i/${enc(it)}`,
  review: (pid: string, it: string) => `p/${enc(pid)}/i/${enc(it)}/review`,
  session: (pid: string, sid: string) => `p/${enc(pid)}/s/${enc(sid)}`,
  members: (pid: string) => `p/${enc(pid)}/members`,
  /** 两线对比：pid 是原线，other 是派生线（顺序决定哪边是「原」哪边是「新」） */
  compare: (pid: string, other: string) => `p/${enc(pid)}/compare/${enc(other)}`,
  shared: (tok: string) => `shared/${enc(tok)}`,
}

// ---------------------------------------------------------------------------
// 4. RPC 封装（方法名照 §3.4；参数名照 schemas 里的字段名，后端按 route_params 校验参数键）
// ---------------------------------------------------------------------------

type Req = (method: string, params?: Record<string, unknown>) => Promise<unknown>

/** 后端把行包一层时也能取到：{iteration} / {review} / {project} / {items,total} 都认 */
function unwrap<T>(raw: unknown, keys: string[]): T | null {
  if (raw == null || typeof raw !== 'object') return null
  const o = raw as Record<string, unknown>
  for (const k of keys) if (k in o && o[k] != null) return o[k] as T
  return raw as T
}

/** 列表回执归一：数组 / {items|projects|iterations|members|reviews, total} 都认 */
function unwrapPage<T>(raw: unknown, keys: string[]): Page<T> | null {
  if (Array.isArray(raw)) return { items: raw as T[], total: raw.length }
  if (raw == null || typeof raw !== 'object') return null
  const o = raw as Record<string, unknown>
  for (const k of keys) {
    const v = o[k]
    if (Array.isArray(v)) {
      const total = typeof o.total === 'number' ? o.total : v.length
      return { items: v as T[], total }
    }
    // 后端分页壳 {iterations|members|projects: {items, total}}：条目在壳里的 items，计数在壳的 total
    if (v && typeof v === 'object' && Array.isArray((v as { items?: unknown }).items)) {
      const inner = v as { items: T[]; total?: unknown }
      return { items: inner.items, total: typeof inner.total === 'number' ? inner.total : inner.items.length }
    }
  }
  return null
}

/** 行本身 + 同级的 checkpoint：iterations.get 与访客 `/i/<it>` 都把 checkpoint 放在行旁边，不是一个字段 */
function withCheckpoint<T extends Iteration>(row: T | null, raw: unknown): T | null {
  if (!row || row.checkpoint != null) return row
  if (raw != null && typeof raw === 'object') {
    const cp = (raw as { checkpoint?: unknown }).checkpoint
    if (cp != null && typeof cp === 'object') return { ...row, checkpoint: cp as Checkpoint }
  }
  return row
}

/** 前端认这一步是「Group 项目」而不是别的同名回执：必须有 project_id（projects.list 在本仓另有云项目语义） */
const isGroupProject = (x: unknown): x is Project =>
  !!x && typeof x === 'object' && typeof (x as Project).project_id === 'string' && !!(x as Project).project_id

/** 回执形状不对：message 照旧是 `bad_shape`（lib/core.tsx 的 useGroupQuery 与 lib/teamInvite.ts 按 message 认它），
 *  同时**带上 code**。为什么要带（P1-2）：从前这里抛 `new Error('bad_shape')`，code 是空的，页面按「没拿到错误码
 *  = 失败」处理，就把「其实已经做成」的写动作（iterations.fork：原项目已冻结、新线已建）当成没做成，还邀请用户再点
 *  一次；第二次 fork 会把原线的 forked_to 指到新的那条线上，原来那条线就再也回不去了。
 *  带 code 之后页面能明确判「形状不符 = 结果未知」，而不是「失败」。 */
function shapeError(): Error {
  return Object.assign(new Error('bad_shape'), { code: 'bad_shape' })
}

export const groupRpc = {
  /** 项目列表 */
  async listProjects(req: Req): Promise<Page<Project>> {
    const page = unwrapPage<Project>(await req('projects.page', {}), ['projects', 'items'])
    if (!page) throw new Error('bad_shape')
    return { items: page.items.filter(isGroupProject), total: page.total }
  },
  /** 项目首页头信息（含可选 deliverables） */
  async getProject(req: Req, project_id: string): Promise<Project> {
    const p = unwrap<Project>(await req('projects.get', { project_id }), ['project'])
    if (!isGroupProject(p)) throw new Error('bad_shape')
    return p
  },
  /** 时间线（分页默认 20） */
  async listIterations(req: Req, project_id: string, limit: number, offset: number): Promise<Page<Iteration>> {
    const page = unwrapPage<Iteration>(await req('iterations.list', { project_id, limit, offset }), ['iterations', 'items'])
    if (!page) throw new Error('bad_shape')
    return page
  },
  /** 单条迭代（checkpoint 与行同级返回，这里并进入参，页面按 row.checkpoint 读） */
  async getIteration(req: Req, project_id: string, it_id: string): Promise<Iteration> {
    const raw = await req('iterations.get', { project_id, it_id })
    const it = withCheckpoint(unwrap<Iteration>(raw, ['iteration']), raw)
    if (!it || typeof it !== 'object' || typeof (it as Iteration).it_id !== 'string') throw new Error('bad_shape')
    return it
  },
  /** 检视报告（同一条迭代可能检视过多次，这里取最近一次；全历史用 reviews.list）。
   *  回执形状固定为 {review, iteration, state, report_md}（pam/review/rpc.py:reviews_get）：
   *  没检视过时 review=null + state="not_reviewed"——这是合法回执，不是错误，页面据此显示空态。
   *  缺 review 这个键说明回来的不是这个方法（或后端还没接），按 bad_shape 出错误态，不拿回执本体当结论。 */
  async getReview(req: Req, project_id: string, iteration: string): Promise<ReviewEnvelope> {
    const raw = await req('reviews.get', { project_id, iteration })
    if (raw == null || typeof raw !== 'object') throw new Error('bad_shape')
    const o = raw as Record<string, unknown>
    if (!('review' in o)) throw new Error('bad_shape')
    const review = o.review
    return {
      review: review && typeof review === 'object' ? (review as Review) : null,
      iteration: typeof o.iteration === 'string' ? o.iteration : undefined,
      state: asReviewEnvelopeState(o.state),
      report_md: typeof o.report_md === 'string' ? o.report_md : undefined,
    }
  },
  /** 发起检视（异步任务流）：前置校验通过就立即回 {project_id, iteration, review_id, state:"running"}，
   *  不在这一次请求里等报告落盘（旧版为此把前端超时提到 630s，那是把长任务伪装成慢请求）。
   *  终态看 review.updated / reviews.get。 */
  async startReview(req: Req, project_id: string, iteration: string): Promise<ReviewStartAck> {
    return (await req('reviews.start', { project_id, iteration })) as ReviewStartAck
  },
  /** 取消还在跑的检视（queued / running）。一次只认一个：这里按 iteration 取消这一版最新那条；
   *  已经出结论的会回 cancelled:false + 真实状态，页面据此刷新而不是假装取消成功。 */
  async cancelReview(req: Req, project_id: string, iteration: string): Promise<ReviewCancelAck> {
    return (await req('reviews.cancel', { project_id, iteration })) as ReviewCancelAck
  },
  /** 把一条 finding 申诉成误报 */
  async appeal(req: Req, project_id: string, review_id: string, finding_id: string, reason = ''): Promise<unknown> {
    return req('reviews.appeal', { project_id, review_id, finding_id, reason })
  },
  /** 从这一版重跑（后端按这一版的快照另起一条线，原线随后冻结为只读）。
   *  回执是完整的 ForkResult：新项目 id / 首条迭代 / 版本号（v0.1-r1）/ prefill（指令、每个输入的 sha 漂移、模型指纹）。
   *  input_mode 只有 pinned / latest 两个值，且管**整批**输入（后端一个参数定全部）；不给就是 pinned。
   *  少给 project_id 说明回来的不是这个方法，按 bad_shape 出错误态，不拿回执本体当成功。 */
  async fork(req: Req, project_id: string, target_it_id: string,
    opts: { input_mode?: InputMode; new_name?: string } = {}): Promise<ForkResult> {
    const params: Record<string, unknown> = { project_id, target_it_id }
    if (opts.input_mode) params.input_mode = opts.input_mode
    const name = (opts.new_name ?? '').trim()
    if (name) params.new_name = name
    const raw = await req('iterations.fork', params)
    const r = unwrap<ForkResult>(raw, ['fork'])
    // 形状不符 ≠ 没做成：后端 fork 是「先冻结原线、再建新线」，回执读不懂的时候这两件事很可能已经发生了
    if (!r || typeof r !== 'object' || typeof r.project_id !== 'string' || !r.project_id) throw shapeError()
    return r
  },
  /** 两线对比：{base_project_id, fork_project_id} → 对齐到的版本 + 变更清单 + unified diff。
   *  三块必有（changes / pairs / summary）：缺一块说明回来的不是这个方法，按 bad_shape 出错误态，
   *  不能当成「没有差别」——那会让人以为两条线一样。 */
  async compare(req: Req, base_project_id: string, fork_project_id: string): Promise<CompareDTO> {
    const raw = await req('iterations.compare', { base_project_id, fork_project_id })
    if (raw == null || typeof raw !== 'object') throw new Error('bad_shape')
    const o = raw as Record<string, unknown>
    if (!Array.isArray(o.changes) || !Array.isArray(o.pairs) || o.summary == null || typeof o.summary !== 'object') {
      throw new Error('bad_shape')
    }
    return o as unknown as CompareDTO
  },
  /** 原会话只读正文（项目内全共享，不再有 private 分支） */
  async readSession(req: Req, project_id: string, session_id: string): Promise<SessionRead> {
    const r = (await req('sessions.read', { project_id, session_id })) as SessionRead | null
    return r && typeof r === 'object' ? r : {}
  },
  /** 项目成员 */
  async listMembers(req: Req, project_id: string): Promise<Page<MemberRow>> {
    const page = unwrapPage<MemberRow>(await req('projects.members.list', { project_id }), ['members', 'items'])
    if (!page) throw new Error('bad_shape')
    return page
  },
  /** 邀请入口（团队级邀请，30 分钟有效） */
  async invite(req: Req, role: Role): Promise<{ invite_url?: string; member_id?: string; expires_at?: string | number | null }> {
    return (await req('member.invite', { role })) as { invite_url?: string; member_id?: string; expires_at?: string | number | null }
  },
}

// ---------------------------------------------------------------------------
// 5. 取数：与 lib/core.tsx 的 useQuery 同一套语义（连上才发、同 key 合并、事件重拉、失败给用户文案），
//    多留一个 errorCode —— 页面要靠它区分「无权限态」（project_forbidden / role_insufficient）与「没加载出来」。
// ---------------------------------------------------------------------------

export type GroupQuery<T> = {
  data: T | null
  /** 给用户看的那一句话（lib/errors.ts，绝不上屏后端原文与错误码） */
  error: string | null
  /** 错误码，只用来选状态页；不显示给用户 */
  errorCode: string | null
  loading: boolean
  refetch: () => void
}

export function useGroupQuery<T>(
  method: string,
  params: Record<string, unknown>,
  load: (req: Req) => Promise<T>,
  refetchOn: string[] = [],
  /** 事件过滤（可选）：同名事件全网都在推（`review.updated` 是全部项目共用一条总线），
   *  只有 accept 说「这条是冲我来的」才重拉。不给 = 老行为（见到事件名就重拉）。 */
  accept?: (e: EventFrame) => boolean,
): GroupQuery<T> {
  const c = useCore()
  const conn = useConn()
  const pkey = JSON.stringify(params)
  const key = cacheKey(method, pkey)
  const [data, setData] = useState<T | null>(() => (queryCache.get(key) as T | undefined) ?? null)
  const [error, setError] = useState<string | null>(null)
  const [errorCode, setErrorCode] = useState<string | null>(null)
  const [fetching, setFetching] = useState(true)
  const cur = useRef(key)
  cur.current = key
  // 参数变了（同一页从「这一版」切到「那一版」，比如 /p/x/i/it_0002/review → it_0003/review）：
  // 上一份数据属于**另一个 key**，必须先丢掉再渲染，否则新地址上会先摆着上一版的内容（错页）。
  // 用 useState 记住 data 是哪个 key 的，在 render 阶段对账（React 的「随参数调整 state」写法：
  // 这里 setState 只会触发本组件立刻重渲染一次，不会多一帧把旧数据提交到屏幕上）。
  const [dataKey, setDataKey] = useState(key)
  if (dataKey !== key) {
    setDataKey(key)
    setData((queryCache.get(key) as T | undefined) ?? null)
    setError(null); setErrorCode(null)
    setFetching(true)
  }
  // 渲染用的那一份：`keyedData` 保证绝不把别的 key 的数据当成本 key 的（错页就这么发生的）。
  const shown = keyedData(dataKey, key, data, (k) => (queryCache.get(k) as T | undefined) ?? null)
  const events = refetchOn.join(',')
  const loadRef = useRef(load)
  loadRef.current = load

  const run = useCallback((force = true) => {
    flight.watch(key, events ? events.split(',') : [])
    if (!force && flight.fresh(key) && queryCache.has(key)) {
      setData(queryCache.get(key) as T); setError(null); setErrorCode(null); setFetching(false); return Promise.resolve()
    }
    setFetching(true)
    return flight
      .fetch<T>(key, () => loadRef.current((m, p) => c.request(m, p) as Promise<unknown>), force)
      .then((d) => {
        queryCache.set(key, d)
        if (cur.current !== key) return
        setData(d); setError(null); setErrorCode(null)
      })
      .catch((e) => {
        if (cur.current !== key) return
        // 形状不对（后端还没接这个方法、或回执是别的同名接口）：当「没加载出来」处理，不当空数据
        const bad = (e as Error)?.message === 'bad_shape'
        setError(bad ? t('这部分没加载出来，稍后再试。') : userError(e))
        setErrorCode(bad ? 'bad_shape' : ((e as { code?: string })?.code ?? null))
      })
      .finally(() => { if (cur.current === key) setFetching(false) })
  }, [c, key, events])

  const online = conn.state === 'connected' || conn.state === 'local'
  const wasOnline = useRef(online)
  useEffect(() => {
    if (!online) { wasOnline.current = online; return }
    const recovered = !wasOnline.current
    wasOnline.current = true
    void run(recovered ? true : false)
  }, [online, run])
  useEvents(refetchOn.length ? refetchOn : ['_none'], (e) => { if (!accept || accept(e)) void run(true) })

  return { data: shown, error, errorCode, loading: fetching, refetch: useCallback(() => { void run(true) }, [run]) }
}

// ---------------------------------------------------------------------------
// 6. 访客只读：不登录、不认 Core，纯 HTTP GET /v1/shared/<tok>/*（§3.4）
// ---------------------------------------------------------------------------

/** 只读链接的 HTTP 前缀 */
export const sharedBase = (tok: string) => `/v1/shared/${enc(tok)}`

export type SharedError = { code: string; status: number }

/** 访客端取数：404 = 链接失效（单会话私有已下线，不再有「内容私有」这一档 404） */
export async function fetchShared<T>(tok: string, path: string, signal?: AbortSignal): Promise<T> {
  const res = await fetch(sharedBase(tok) + path, { signal, headers: { accept: 'application/json' }, credentials: 'omit' })
  if (!res.ok) {
    const code = res.status === 404 ? 'not_found' : res.status === 403 ? 'project_forbidden' : res.status === 410 ? 'expired' : 'failed'
    throw { code, status: res.status } satisfies SharedError
  }
  return (await res.json()) as T
}

/** 访客端状态：loading / ready / 链接失效（404）/ 没加载出来 */
export function useSharedQuery<T>(tok: string, path: string, parse: (raw: unknown) => T | null): {
  data: T | null
  code: string | null
  loading: boolean
  refetch: () => void
} {
  const [data, setData] = useState<T | null>(null)
  const [code, setCode] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [n, setN] = useState(0)
  const refetch = useCallback(() => setN((x) => x + 1), [])
  // parse 一般是行内箭头函数：放 ref 里，别让它进依赖（否则每次渲染都重新取一次）
  const parseRef = useRef(parse)
  parseRef.current = parse
  useEffect(() => {
    const ac = new AbortController()
    setLoading(true)
    fetchShared<unknown>(tok, path, ac.signal)
      .then((raw) => {
        const d = parseRef.current(raw)
        if (d == null) { setCode('bad_shape'); setData(null) } else { setData(d); setCode(null) }
      })
      .catch((e: unknown) => { if (!ac.signal.aborted) setCode((e as SharedError)?.code ?? 'failed') })
      .finally(() => { if (!ac.signal.aborted) setLoading(false) })
    return () => ac.abort()
  }, [tok, path, n])
  return { data, code, loading, refetch }
}

// ---------------------------------------------------------------------------
// 7. 访客端回执归一（五个只读 HTTP 端点的 JSON 与成员端同一套字段，但可能被包一层）
// ---------------------------------------------------------------------------

/** 项目头 */
export function asProject(raw: unknown): Project | null {
  const p = unwrap<Project>(raw, ['project'])
  return isGroupProject(p) ? p : null
}

/** 分页时间线（默认 20 条） */
export function asIterationPage(raw: unknown): Page<Iteration> | null {
  const page = unwrapPage<Iteration>(raw, ['iterations', 'items'])
  if (!page) return null
  return { items: page.items.filter((x) => !!x && typeof x.it_id === 'string'), total: page.total }
}

/** 单条迭代 */
export function asIteration(raw: unknown): Iteration | null {
  const it = withCheckpoint(unwrap<Iteration>(raw, ['iteration']), raw)
  return it && typeof it === 'object' && typeof it.it_id === 'string' ? it : null
}

/** 原始会话（项目内全共享：链接失效才会 404） */
export function asSessionRead(raw: unknown): SessionRead | null {
  if (!raw || typeof raw !== 'object') return null
  return raw as SessionRead
}

// ---------------------------------------------------------------------------
// 8. 格式化：时间 / 字数 / 文件大小（界面只说人话，不出现时间戳与裸数字）
// ---------------------------------------------------------------------------

/** 「10月30日 14:03」（和 lib/format.ts 的 stamp 同一套写法，但不从那里取：
 *  format 拉着 markdown 渲染器，本文件被 App.tsx 顶层 import，别把那一大坨带进首包）；取不到时间返回空串 */
export function fmtWhen(v: string | number | null | undefined): string {
  const d = toDate(v)
  if (!d || Number.isNaN(+d)) return ''
  const day = d.toLocaleDateString(locale, { month: 'short', day: 'numeric' })
  return `${day}${lang === 'zh' ? ' ' : ', '}${hhmm(d)}`
}

/** 「3 分钟前 / 2 小时前 / 6 天前」；超过 30 天就说日期 */
export function fmtAgo(v: string | number | null | undefined, now = Date.now()): string {
  const ts = typeof v === 'number' ? v : v ? Date.parse(String(v)) : NaN
  if (!ts || Number.isNaN(ts)) return ''
  const s = Math.max(0, Math.round((now - (ts > 1e12 ? ts : ts * 1000)) / 1000))
  if (s < 60) return t('刚刚')
  if (s < 3600) return t('{0} 分钟前', Math.floor(s / 60))
  if (s < 86400) return t('{0} 小时前', Math.floor(s / 3600))
  if (s < 86400 * 30) return t('{0} 天前', Math.floor(s / 86400))
  return fmtWhen(ts)
}

/** 字数：中日韩字符按字算，其余按词算（摘要上限 200 字，展示给写指令的成员看） */
export function wordCount(s: string | null | undefined): number {
  if (!s) return 0
  const cjk = s.match(/[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]/g)
  const rest = s.replace(/[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]/g, ' ')
  const words = rest.split(/[^\p{L}\p{N}]+/u).filter(Boolean).length
  return (cjk?.length ?? 0) + words
}

/** 「1,204 字」 */
export const fmtWords = (s: string | null | undefined) => t('{0} 字', num(wordCount(s)))

/** 「1.2 MB」；后端没给大小就不显示 */
export function fmtBytes(n: number | null | undefined): string {
  if (n == null || !Number.isFinite(n) || n < 0) return ''
  if (n < 1024) return t('{0} 字节', num(n))
  const kb = n / 1024
  if (kb < 1024) return `${num(Math.round(kb))} KB`
  const mb = kb / 1024
  if (mb < 1024) return `${num(Math.round(mb * 10) / 10)} MB`
  return `${num(Math.round((mb / 1024) * 10) / 10)} GB`
}

// ---------------------------------------------------------------------------
// 9. 界面禁用词：先过滤再上屏（§3.5 / docs/design/glossary.md）
// ---------------------------------------------------------------------------

/** 用户看得到的字里不许出现的词（界面文案红线） */
export const BANNED_WORDS: readonly string[] = [
  'commit', 'branch', 'merge', 'repo', 'stage', 'rebase',
  'Core', '服务端', '同步', 'sync',
]

/** 换成用户认得的说法：版本 / 一条线 / 合并 / 项目 / 阶段 / 重新排 / Familiar / 保持一致 */
const REPLACE: [RegExp, string][] = [
  [/服务端/g, t('服务器上的 Familiar')],
  [/同步/g, t('保持一致')],
  [/\bsyncing\b/gi, t('保持一致')],
  [/\bsynced\b/gi, t('保持一致')],
  [/\bsync\b/gi, t('保持一致')],
  [/\bcommits\b/gi, t('版本')],
  [/\bcommit\b/gi, t('版本')],
  [/\bbranch(es)?\b/gi, t('一条线')],
  [/\bmerges?\b/gi, t('合并')],
  [/\brepos?(itory)?\b/gi, t('项目')],
  [/\bstage[sd]?\b/gi, t('阶段')],
  [/\brebase[sd]?\b/gi, t('重新排')],
  [/\bcore\b/gi, t('Familiar')],
]

/** 这段文字里命中了哪些禁用词（扫描脚本与运行期断言共用）：英文按整词比，中文按子串比 */
export function bannedHits(s: string): string[] {
  return BANNED_WORDS.filter((w) => (/^[\x20-\x7e]+$/.test(w)
    // 英文按整词比（score 里的 core 不算）：不用后行断言，老 Safari 也认
    ? new RegExp(`(?:^|[^A-Za-z])${w}(?:[^A-Za-z]|$)`, 'i').test(s)
    : s.includes(w)))
}

/** 后端 / 模型产出的文本（指令原文、摘要、finding 措辞）上屏前统一过一遍 */
export function scrub(s: string | null | undefined): string {
  if (!s) return ''
  let out = s
  for (const [re, to] of REPLACE) out = out.replace(re, to)
  return out
}

// ---------------------------------------------------------------------------
// 10. 派生：健康度与徽标全部从真实迭代算，后端没给就不显示（不填数）
// ---------------------------------------------------------------------------

export interface ProjectHealth {
  /** 最后一版的时间（时间线第一行的 at） */
  lastAt: string | number | null
  pass: number
  suspect: number
  fail: number
  /** 还没检视过的条数（D-09：不阻塞交付，只打徽标） */
  unchecked: number
  /** 时间线里出现的「⚠️」类标记条数：外部检索 / 无源数字 */
  flagged: number
}

export function projectHealth(iters: Iteration[]): ProjectHealth {
  const rows = iters // 墓碑行下线后时间线里只有真实版本，不再需要过滤
  const h: ProjectHealth = { lastAt: rows[0]?.at ?? null, pass: 0, suspect: 0, fail: 0, unchecked: 0, flagged: 0 }
  for (const i of rows) {
    const v = i.review?.verdict
    if (v === 'pass') h.pass++
    else if (v === 'suspect') h.suspect++
    else if (v === 'fail') h.fail++
    else h.unchecked++
    if ((i.flags?.length ?? 0) > 0) h.flagged++
  }
  return h
}

/** 这条迭代上的 ⚠️ 标记（外部检索 / 没有出处的数字），原文交给 groupI18n.flagLabel 说人话 */
export function flagsOf(it: Iteration): string[] {
  const out = [...(it.flags ?? [])]
  // 外部动作按 kind 聚合计次：账本里一次检索一条，逐条拼会得到「1 次」×N；规格要的是「共 N 次」。
  // 来源二选一：访客时间线行上的 external_actions，或成员端迭代详情里 checkpoint.external_actions。
  const agg = new Map<string, number>()
  for (const a of it.checkpoint?.external_actions ?? it.external_actions ?? []) {
    if (!a || a.authorized) continue
    const kind = a.kind || 'web_search'
    const n = typeof a.count === 'number' && a.count > 0 ? a.count : 1
    agg.set(kind, (agg.get(kind) ?? 0) + n)
  }
  for (const [kind, n] of agg) out.push(`external_unauthorized:${kind}:${n}`)
  return out
}

/** 交付物：后端给就用后端的；没给就看它是不是根本没这个字段（页面据此显示空态而不是假列表） */
export function deliverablesOf(p: Project | null): Deliverable[] | null {
  if (!p) return null
  return Array.isArray(p.deliverables) ? p.deliverables : null
}

/** 成员显示名（后端没给名字就用 id 尾巴，绝不显示完整 id） */
export const memberName = (m: { display_name?: string; member_id: string } | null | undefined): string => {
  if (!m) return t('未知成员')
  const n = (m.display_name ?? '').trim()
  if (n) return n
  const id = m.member_id ?? ''
  return id ? t('成员 {0}', id.slice(-4)) : t('未知成员')
}

/** 一条 `project.updated` 要不要让「项目成员」这张表重取：只认「这个项目的成员变了」。
 *
 *  为什么是 `project.updated` 而不是 `member.updated`：成员增减 / 角色变化的后端发布点只有一处
 *  （core/src/pam/project/rpc.py:emit_updated ← `projects.members.add` / `remove` / `role`，以及 `member.join`
 *  兑换后按项目逐个发），change 都是 `"members"`。`proto/events.json` 里没有任何 member* 事件——源码里也没有
 *  `bus.emit("member.updated")` 的发布点（core/src/pam/modules/REGISTRY.toml:840 记的就是这条：只有订阅方，
 *  `team/directory.py` 的 MemberDirectory.bind 在等它），所以订 `member.updated` 永远等不到推送。
 *
 *  change 的其它取值（created / updated / deleted / review_settings）与成员名单无关：这条事件全项目共用一条
 *  总线，别的项目改了、别人改了检视设置，都不该打这一页的请求。 */
export function projectMembersChanged(payload: unknown, project_id: string): boolean {
  if (!payload || typeof payload !== 'object') return false
  const o = payload as { project_id?: unknown; change?: unknown }
  return o.project_id === project_id && o.change === 'members'
}
