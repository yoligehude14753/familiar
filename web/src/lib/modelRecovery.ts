// RC6 模型恢复：统一消费 Core 的 models.list 状态与 models.recover 动作。
// 新 Core 给出 chat_state / recovery / availability / reason_code / actions 时，前端只照显示，不自行推导健康与选路；
// 旧 Core 缺少这些字段时只做保守的降级显示，并在调用恢复 RPC 时明确报告“旧版不支持”，绝不伪造成功。
import type { CoreClient } from './client'
import { userMessage } from './errors'
import { lang, t } from './i18n'

export const CHAT_STATES = ['ready', 'unknown', 'blocked'] as const
export type ChatState = (typeof CHAT_STATES)[number]
export const AVAILABILITIES = ['ready', 'unverified', 'offline', 'invalid', 'credential_error', 'limited', 'incompatible', 'disabled'] as const
export type SourceAvailability = (typeof AVAILABILITIES)[number]
export const RECOVERY_ACTIONS = ['inspect', 'start_and_use', 'verify_and_use', 'install_and_use'] as const
export type RecoveryAction = (typeof RECOVERY_ACTIONS)[number]
export const RECOMMENDED_ACTIONS = ['none', 'configure', 'verify_current', 'inspect_local', 'wait', 'retry', 'inspect'] as const
export type RecommendedAction = (typeof RECOMMENDED_ACTIONS)[number]
export const SOURCE_ACTIONS = ['test', 'verify_and_use', 'refresh_share', 'edit', 'remove', 'enable', 'disable'] as const
export type SourceAction = (typeof SOURCE_ACTIONS)[number]
export const ENGINE_ACTIONS = ['start_and_use', 'verify_and_use', 'adopt', 'install_and_use', 'wait', 'inspect'] as const
export type EngineAction = (typeof ENGINE_ACTIONS)[number]

export type RecoveryStateName = 'idle' | 'running' | 'awaiting_confirmation' | 'ready' | 'blocked' | 'failed' | 'cancelled' | string

export type ModelRecoveryState = {
  version?: number
  state: RecoveryStateName
  recommended_action?: RecommendedAction | string | null
  operation_id?: string | null
  stage?: string | null
  action?: string | null
  engine_id?: string | null
  source_id?: string | null
  reason_code?: string | null
  revision?: number | null
  message?: string | null
  error?: string | null
  error_detail?: string | null
  auto_start_reason?: string | null
  choices?: RecoveryChoice[] | null
}

export type RecoverySource = {
  id: string
  kind?: string
  name?: string
  model?: string
  base_url?: string
  enabled?: boolean
  availability?: SourceAvailability | string
  reason_code?: string | null
  health?: string
  configured?: boolean
  credential_state?: string | null
  retry_at?: number | null
  can_test?: boolean
  can_tune?: boolean
  actions?: string[]
  in_use?: boolean
  usable?: boolean
  unreadable?: boolean
  cooling?: boolean
  cool_why?: string | null
  state?: string | null
  state_code?: string | null
  state_msg?: string
  providers?: string[]
  reachable?: boolean
  checks?: { id?: string; ok?: boolean; required?: boolean; error?: string | null; error_detail?: string | null }[]
  paid?: boolean
  where?: string
  local?: boolean
  rev?: number
  share_id?: string
}

export type ModelRecoveryView = {
  usable?: boolean
  chat_state?: ChatState | string
  chat_reason?: string | null
  preferred_id?: string | null
  last_served_id?: string | null
  active_id?: string | null
  needs_paid_confirmation?: boolean
  order_rev?: number
  recovery?: ModelRecoveryState | null
  sources?: RecoverySource[]
  none_enabled?: boolean
  share?: { available?: boolean }
  autosetup?: unknown
}

export type RecoveryChoice = {
  action: RecoveryAction | string
  engine_id?: string | null
  source_id?: string | null
  model?: string | null
  reason_code?: string | null
  label?: string | null
  /** Core inspect 可能返回的 legacy adopt 选项（models.adopt 走现有登记入口） */
  base_url?: string | null
  rpc?: string | null
  source_ids?: string[] | null
  /** 生成该选项时的配置版本；提交时必须使用这个版本，不能用更新的 order_rev 顶替。 */
  revision?: number | null
}

export type RecoverResponse = {
  ok?: boolean
  state?: RecoveryStateName
  stage?: string | null
  operation_id?: string | null
  engine_id?: string | null
  source_id?: string | null
  revision?: number | null
  order_rev?: number | null
  recovery?: ModelRecoveryState | null
  engines?: unknown[]
  choices?: RecoveryChoice[]
  test?: { ok?: boolean; error?: string | null; error_detail?: string | null; checks?: unknown[] } | null
  plan?: RecoveryPlanSummary | null
  auto_start_reason?: string | null
  error?: string | null
  error_detail?: string | null
  reason?: string | null
  message?: string | null
  reason_code?: string | null
}

export type RecoveryPlanSummary = {
  ok?: boolean
  reason?: string | null
  fail_text?: string | null
  fail_code?: string | null
  text?: string | null
}

export type RecoveryOutcomeKind = 'success' | 'running' | 'awaiting' | 'blocked' | 'failed' | 'unsupported' | 'uncertain' | 'error'

export type RecoveryOutcome = {
  kind: RecoveryOutcomeKind
  /** 只有 Core 明确返回完成/成功时才为 true */
  ok: boolean
  message: string
  response?: RecoverResponse
  error?: unknown
  /** 配置版本/状态冲突（config_changed / conflict），调用方应丢弃旧 choices 并刷新最新配置。 */
  conflict?: boolean
}

const AVAIL_SET = new Set<string>(AVAILABILITIES)
const CHAT_SET = new Set<string>(CHAT_STATES)
const REC_ACTIONS = new Set<string>(RECOMMENDED_ACTIONS)
const DEAD_STATES = new Set(['invalid_token', 'revoked', 'kicked', 'expired'])
const QUOTA_STATES = new Set(['daily_limit', 'device_daily_limit', 'total_limit', 'owner_limit'])
const CREDENTIAL_CODES = new Set(['credential_missing', 'credential_unreadable', 'credential_invalid', 'auth'])
const LIMITED_CODES = new Set(['rate', 'quota', 'daily_limit', 'device_daily_limit', 'total_limit', 'owner_limit'])
const OFFLINE_CODES = new Set(['network', 'upstream', 'owner_offline', 'relay_down', 'timeout', 'connection'])
const UNSUPPORTED_CODES = new Set(['unknown_method', 'method_not_found', 'not_implemented', 'not_supported', 'unsupported'])
const UNCERTAIN_CODES = new Set(['timeout', 'disconnected', 'offline', 'too_large', 'overloaded', 'in_progress'])
const CONFLICT_CODES = new Set(['conflict', 'config_changed'])
const TOOLS_FAILURE_CODES = new Set(['unsupported', 'tools', 'tool_call', 'tool_failed', 'tools_failed', 'tool', 'tools_unsupported'])
const TOOLS_FAILURE_RE = /没有按要求调用工具|不支持工具调用|不支持工具|tool.?call(?:ing)?.*(?:not|fail|unsupported)|does not support tool|tools?.*not supported/i

/** models.recover 客户端超时：必须大于 Core RECOVER_BUDGET_S=300s，且小于 Core 路由 360s。 */
export const RECOVER_MS = 330_000

/** 接入时模型缺少 tool calling 能力：说明原因并给出下一步（换一个支持工具调用的模型或引擎）。 */
export const toolsCapabilityNextStep = () => t('请换一个支持工具调用的模型或引擎，再接入。')
export const toolsCapabilityMessage = () => t('这个模型不支持工具调用，不能作为主力模型，Familiar 的很多功能用不了。请换一个支持工具调用的模型或引擎，再接入。')

function toolsChecksFailed(checks: unknown): boolean {
  if (!Array.isArray(checks)) return false
  return checks.some((c) => {
    if (!c || typeof c !== 'object') return false
    const x = c as { id?: unknown; ok?: unknown; required?: unknown; state?: unknown }
    return x.id === 'tools' && x.ok === false && x.required !== false && (x.state === undefined || x.state === 'fail')
  })
}

/** 失败 / 阻塞原因是否属于「模型不支持工具调用」：认 Core 的 reason_code、检查项和说明文本。 */
export function isToolsCapabilityFailure(input: unknown): boolean {
  if (typeof input === 'string') {
    const s = input.trim()
    return TOOLS_FAILURE_CODES.has(s.toLowerCase()) || TOOLS_FAILURE_RE.test(s)
  }
  if (!input || typeof input !== 'object') return false
  const x = input as {
    code?: unknown; reason_code?: unknown; message?: unknown; error?: unknown; text?: unknown; error_detail?: unknown
    checks?: unknown; test?: { checks?: unknown; error?: unknown; message?: unknown; error_detail?: unknown } | null
    recovery?: { reason_code?: unknown; error_detail?: unknown } | null; sources?: unknown[]
  }
  const code = String(x.reason_code ?? x.code ?? x.recovery?.reason_code ?? '').trim().toLowerCase()
  if (TOOLS_FAILURE_CODES.has(code)) return true
  if (toolsChecksFailed(x.checks) || toolsChecksFailed(x.test?.checks)) return true
  const texts = [x.message, x.error, x.error_detail, x.text, x.test?.error, x.test?.error_detail, x.test?.message, x.recovery?.error_detail]
  return texts.some((v) => typeof v === 'string' && TOOLS_FAILURE_RE.test(v))
}

export function isAvailability(v: unknown): v is SourceAvailability {
  return typeof v === 'string' && AVAIL_SET.has(v)
}

export function isChatState(v: unknown): v is ChatState {
  return typeof v === 'string' && CHAT_SET.has(v)
}

export function isRecommendedAction(v: unknown): v is RecommendedAction {
  return typeof v === 'string' && REC_ACTIONS.has(v)
}

/** 新 Core 是否提供了统一恢复契约（models.list 的恢复字段）。旧 Core 缺少这些字段。 */
export function hasRecoveryContract(v: ModelRecoveryView | null | undefined): boolean {
  return !!v && (typeof v.chat_state === 'string' || (!!v.recovery && typeof v.recovery === 'object'))
}

/** 恢复契约版本：旧 Core 没有契约为 0，只有第一版契约为 1，精确目标 + 单次提交的新版为 2。 */
export function recoveryVersion(v: ModelRecoveryView | null | undefined): number {
  if (!hasRecoveryContract(v)) return 0
  const ver = v?.recovery?.version
  return typeof ver === 'number' && Number.isFinite(ver) ? ver : 1
}

/** 新版恢复能力：精确目标（engine_id + model）与单次原子提交。旧 Core 版本 1 继续走明确兼容分支。 */
export function hasPreciseRecovery(v: ModelRecoveryView | null | undefined): boolean {
  if (!hasRecoveryContract(v)) return false
  const r = v?.recovery as (ModelRecoveryState & { single_commit?: boolean; precise_targets?: boolean }) | null | undefined
  return recoveryVersion(v) >= 2 || r?.single_commit === true || r?.precise_targets === true
}

/** 缺少新契约时的明确提示：旧版 Core 仍可用查找/测试/安装等已有入口，但不能声称一键恢复成功。 */
export const LEGACY_RECOVERY_MESSAGE = '当前服务器版本不支持原生模型恢复，请更新 Familiar；下方仍可使用查找、测试和安装等已有入口。'

export function legacyRecoveryMessage(): string {
  return t('当前服务器版本不支持原生模型恢复，请更新 Familiar；下方仍可使用查找、测试和安装等已有入口。')
}

/** 错误是否明确表示 Core 没有这个方法（旧 Core）。 */
export function unsupportedRecovery(e: unknown): boolean {
  const code = (e as { code?: unknown } | null)?.code
  return typeof code === 'string' && UNSUPPORTED_CODES.has(code)
}

export function uncertainRecoveryError(e: unknown): boolean {
  const code = (e as { code?: unknown } | null)?.code
  return typeof code === 'string' && UNCERTAIN_CODES.has(code)
}

/** 稳定的来源原因码 → 界面文案。不能从 state_msg 的中文里猜状态。 */
export function reasonText(code: string | null | undefined): string {
  switch (code || '') {
    case 'disabled': return t('已停用')
    case 'module_off': return t('模型功能已关闭')
    case 'no_source': return t('还没有配置模型来源')
    case 'all_sources_disabled': return t('所有模型来源都已停用')
    case 'all_sources_unavailable': return t('所有模型来源暂时都不可用')
    case 'paid_confirmation_required': return t('使用付费备用来源前需要你确认')
    case 'ready': return t('已验证可用')
    case 'unverified': return t('已配置，待验证')
    case 'configure': return t('需要配置模型来源')
    case 'credential_missing': return t('缺少凭据，需要重新填写')
    case 'credential_unreadable': return t('凭据读不出来了，需要重新填写')
    case 'credential_invalid': return t('凭据无效，需要更新')
    case 'auth': return t('认证没有通过，凭据需要更新')
    case 'network': return t('模型服务连接失败')
    case 'connection': return t('连接失败，请稍后重试。')
    case 'timeout': return t('暂时连不上，请稍后重试。')
    case 'proxy': return t('模型服务的网络代理连接失败')
    case 'upstream': return t('模型服务暂时出错')
    case 'owner_error': return t('分享方那边出错了，过一会儿再试')
    case 'forbidden': return t('模型来源拒绝了请求')
    case 'rate': return t('被限流，稍后再试')
    case 'quota': return t('额度已用完')
    case 'owner_offline': return t('对方暂时不在线')
    case 'relay_down': return t('共享通道暂时不可用')
    case 'daily_limit': case 'device_daily_limit': return t('今日额度已用完')
    case 'total_limit': return t('共享额度已用完')
    case 'owner_limit': return t('对方暂时正忙')
    case 'owner_quota_short': return t('剩余额度不够这次请求')
    case 'invalid_token': return t('需重新输入算力链接')
    case 'revoked': return t('对方已停止分享')
    case 'kicked': return t('已被移出')
    case 'expired': return t('已过期')
    case 'incompatible': return t('模型能力不兼容，必要检查未通过')
    case 'vision': return t('模型看图能力检查未通过')
    case 'busy': return t('已经有别的引擎在运行，等它停下来再试')
    case 'vram': return t('显存不够跑这个模型，换个小一点的')
    case 'port_conflict': return t('这个端口被别的服务占用，先关掉占用端口的程序再试')
    case 'config_changed': return t('验证期间配置发生变化，原配置已保留')
    case 'verify_failed': return t('验证没有通过，原配置已保留')
    case 'no_chat_model': return t('引擎没有可聊天的模型')
    case 'model_not_found': return t('原来选择的模型已不在这个引擎中，请重新选择可用模型或修改来源')
    case 'not_startable': return t('这个引擎现在无法启动')
    case 'start_failed': return t('引擎启动失败')
    case 'plan_failed': return t('读取安装计划失败')
    case 'install_start_failed': return t('没能开始安装')
    case 'already_running': return t('已有安装任务在进行')
    case 'disk': return t('磁盘空间不够')
    case 'permission': return t('没有权限写安装位置')
    case 'gpu_unsupported': return lang === 'en' ? 'The Agent Computer cannot run the local engine' : 'Agent Computer 无法运行本地引擎'
    case 'os_version': return t('系统版本太旧')
    case 'memory': return t('内存不够放下这个模型')
    case 'memory_untested': return t('内存比官方测过的小')
    case 'manual_model': return t('这块显卡要先自己准备模型文件')
    case 'startup': return t('引擎启动失败')
    case 'cancelled': return t('已取消安装')
    case 'marker_missing_or_invalid': return t('上次安装任务已结束；请重新检查本机引擎是否已可用。')
    case 'marker_preset_mismatch': case 'marker_model_mismatch': case 'marker_port_mismatch':
      return t('接上的引擎实例与指定目标不一致，请重新查找本机引擎。')
    case 'install_target_missing': return t('目标不存在，请重新检查')
    case 'sync_failed': return t('保存模型配置失败，请再试一次。')
    case 'external_in_progress': return t('服务器正在处理，完成后会自动刷新。请先不要重复操作。')
    case 'install_replaced': return t('已有新的恢复操作，请重新检查模型状态。')
    case 'install_failed': return t('安装失败，请重试')
    case 'engine_mismatch': return t('接上的引擎实例与指定目标不一致，请重新查找本机引擎。')
    case 'no_model': return lang === 'en' ? 'No model is connected to the Agent Computer yet' : 'Agent Computer 还没接上模型'
    case 'unsupported': case 'tools': case 'tool_call': case 'tool_failed': case 'tools_failed': case 'tool': case 'tools_unsupported':
      return toolsCapabilityMessage()
    case 'verify_timeout': return t('验证超时，请稍后再试。')
    case 'ambiguous_target': return t('这个引擎里有多个模型，请先选择一个具体模型再接入。')
    case 'engine_not_found': return t('没有找到这个本机引擎实例，请重新查找本机引擎。')
    case 'operation_changed': return t('已有新的恢复操作，请重新检查模型状态。')
    case 'save_failed': return t('保存模型配置失败，请再试一次。')
    case 'not_found': return t('目标不存在，请重新检查')
    case 'conflict': return t('状态刚在别处更新，请刷新后再试')
    case 'unknown': return t('暂时无法确认状态，请重新检测')
    default: return ''
  }
}

/** 把 Core 原始的稳定 reason_code（单独出现，或夹在冒号/说明后面）换成用户能看懂的话；
 *  认不出就原样返回。页面绝不把 no_chat_model / busy / install_failed 这类内部码直接展示给用户。 */
export function displayReason(raw: string | null | undefined): string {
  const s = typeof raw === 'string' ? raw.trim() : ''
  if (!s) return ''
  const direct = reasonText(s)
  if (direct) return direct
  return s.replace(/([：:]\s*)([a-z][a-z0-9_]{2,})\b/g, (all, prefix: string, code: string) => {
    const mapped = reasonText(code)
    return mapped ? `${prefix}${mapped}` : all
  })
}

/** 旧 Core 的字段只作保守降级，不覆盖新 Core 的权威 availability。 */
export function availabilityOf(s: RecoverySource): SourceAvailability {
  if (isAvailability(s.availability)) return s.availability
  if (s.enabled === false) return 'disabled'
  const rc = typeof s.reason_code === 'string' ? s.reason_code : ''
  if (s.unreadable || CREDENTIAL_CODES.has(rc) || s.cool_why === 'auth') return 'credential_error'
  if (s.kind === 'share' && s.state && DEAD_STATES.has(s.state)) return 'invalid'
  if (DEAD_STATES.has(rc)) return 'invalid'
  if (s.kind === 'share' && s.state && QUOTA_STATES.has(s.state)) return 'limited'
  if (LIMITED_CODES.has(rc) || s.cool_why === 'quota' || s.cool_why === 'rate') return 'limited'
  if (s.kind === 'share' && (s.state === 'owner_offline' || s.state === 'relay_down')) return 'offline'
  if (OFFLINE_CODES.has(rc) || s.cool_why === 'forbidden') return 'offline'
  if (s.kind === 'platform' && s.reachable === false) return 'offline'
  if (s.cooling) return 'offline'
  const mandatoryBad = (s.checks || []).some((c) => c.ok === false && c.required !== false)
  if (mandatoryBad) return 'incompatible'
  return 'unverified'
}

export function reasonCodeOf(s: RecoverySource): string | null {
  if (typeof s.reason_code === 'string' && s.reason_code) return s.reason_code
  if (s.enabled === false) return 'disabled'
  if (s.unreadable) return 'credential_unreadable'
  if (s.cool_why === 'auth') return 'auth'
  if (s.cool_why === 'forbidden') return 'forbidden'
  if (s.cool_why === 'quota') return 'quota'
  if (s.cool_why === 'rate') return 'rate'
  if (typeof s.state_code === 'string' && s.state_code) return s.state_code
  if (typeof s.state === 'string' && s.state) return s.state
  if (s.kind === 'platform' && s.reachable === false) return 'network'
  if (s.cooling) return 'network'
  return null
}

export function availabilityText(s: RecoverySource): string {
  const av = availabilityOf(s)
  const why = reasonText(reasonCodeOf(s))
  switch (av) {
    case 'ready': return why || t('已验证可用')
    case 'unverified':
      if (s.kind === 'platform' && s.providers?.length === 0) return reasonText('no_model')
      return why || t('已配置，待验证')
    case 'offline': return why || t('暂时不可用')
    case 'credential_error': return why || t('凭据需要更新')
    case 'invalid': return why || t('来源已失效')
    case 'limited': return why || t('额度或服务暂时受限')
    case 'incompatible': return why || t('模型能力不兼容')
    case 'disabled': return why || t('已停用')
  }
}

export function availabilityTone(av: SourceAvailability): 'ok' | 'warn' | 'bad' | '' {
  switch (av) {
    case 'ready': return 'ok'
    case 'unverified': case 'offline': case 'limited': return 'warn'
    case 'credential_error': case 'invalid': case 'incompatible': return 'bad'
    default: return ''
  }
}

/** 新 Core 的 chat_state 原样消费；旧 Core 只按显式阻塞证据保守推导。 */
export function chatStateOf(v: ModelRecoveryView | null | undefined): ChatState | null {
  if (!v) return null
  if (isChatState(v.chat_state)) return v.chat_state
  if (v.usable === false || v.none_enabled === true) return 'blocked'
  const rows = v.sources ?? []
  if (!rows.length) return v.usable === true ? 'unknown' : null
  const enabled = rows.filter((s) => s.enabled !== false)
  if (!enabled.length) return 'blocked'
  const allBlocked = enabled.every((s) => {
    const av = availabilityOf(s)
    return av !== 'ready' && av !== 'unverified'
  })
  return allBlocked ? 'blocked' : 'unknown'
}

export function recoveryRecommended(v: ModelRecoveryView | null | undefined): RecommendedAction | null {
  if (!v) return null
  const rec = v.recovery?.recommended_action
  if (isRecommendedAction(rec)) return rec
  if (!hasRecoveryContract(v)) return null
  if (v.chat_state === 'ready') return 'none'
  if (v.chat_state === 'unknown') return 'verify_current'
  if (v.chat_reason === 'no_source') return 'configure'
  if (v.recovery?.state === 'running') return 'wait'
  if (v.recovery?.state === 'failed' || v.recovery?.state === 'cancelled') return 'retry'
  return 'inspect_local'
}

export function sourceIsActive(v: ModelRecoveryView, s: RecoverySource): boolean {
  if (Object.prototype.hasOwnProperty.call(v, 'active_id')) return v.active_id === s.id && availabilityOf(s) === 'ready'
  return !!s.in_use && availabilityOf(s) !== 'offline' && availabilityOf(s) !== 'credential_error' && availabilityOf(s) !== 'invalid' && availabilityOf(s) !== 'limited' && availabilityOf(s) !== 'incompatible'
}

export function sourceIsPreferred(v: ModelRecoveryView, s: RecoverySource): boolean {
  if (Object.prototype.hasOwnProperty.call(v, 'preferred_id')) return v.preferred_id === s.id && s.enabled !== false
  const first = (v.sources ?? []).find((x) => x.enabled !== false)
  return first?.id === s.id
}

export function sourceActionsOf(s: RecoverySource): string[] {
  if (Array.isArray(s.actions)) return s.actions.filter((x): x is string => typeof x === 'string')
  const out: string[] = []
  if (s.enabled === false) return ['enable', 'remove']
  if (s.kind === 'share') {
    if (!s.state || !DEAD_STATES.has(s.state)) out.push('refresh_share')
    if (s.state === 'invalid_token') out.push('edit')
    out.push('remove')
  } else {
    if (!s.unreadable) out.push('test')
    out.push('edit')
    if (s.kind !== 'platform') out.push('remove')
  }
  return out
}

export function sourceHasAction(s: RecoverySource, action: SourceAction): boolean {
  return sourceActionsOf(s).includes(action)
}

export function localSourceIds(discover: { engines?: { where?: string; source_id?: string | null }[] } | null | undefined): Set<string> {
  const out = new Set<string>()
  for (const e of discover?.engines ?? []) if (e.where === 'local' && typeof e.source_id === 'string' && e.source_id) out.add(e.source_id)
  return out
}

export function isLoopbackUrl(raw: string | URL): boolean {
  try {
    const h = (typeof raw === 'string' ? new URL(raw.trim()) : raw).hostname.replace(/^\[|\]$/g, '').toLowerCase()
    // URL 已将 IPv4 映射的 IPv6 地址规范为十六进制，例如 ::ffff:7f00:1。
    return /(^|\.)localhost\.?$/.test(h) || h === '::1' || /^::ffff:7f[0-9a-f]{2}:[0-9a-f]{1,4}$/.test(h)
      || /^127(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}$/.test(h)
  } catch {
    return false
  }
}

export function isLocalSource(s: RecoverySource, localIds?: Set<string>): boolean {
  if (s.where === 'local') return true
  if (s.where && s.where !== 'local') return false
  if (localIds?.has(s.id)) return true
  const baseUrl = (s as { base_url?: string }).base_url
  if (baseUrl) return isLoopbackUrl(baseUrl)
  return s.local === true
}

/** 只有从已知的外部来源切到本机才是「切回」。首选来源不一定正在使用。 */
export function localSwitchLabel(v: ModelRecoveryView | null | undefined, target: RecoverySource, localIds?: Set<string>): string | null {
  if (!v?.active_id || v.active_id === target.id || availabilityOf(target) !== 'ready' || !isLocalSource(target, localIds)) return null
  const active = v.sources?.find((s) => s.id === v.active_id)
  if (!active) return null
  const remote = active.where === 'cloud' || active.where === 'lan' || active.kind === 'share'
    || active.local === false || !!active.base_url
  return remote && !isLocalSource(active, localIds) ? t('切回本机') : t('切换使用')
}

export type SourceRowAction = { kind: 'verify_and_use' | 'test' | 'refresh_share' | 'edit' | 'enable'; label: string; primary?: boolean }

/** 来源行要显示的动作。新 Core 优先看 actions；旧 Core 只给已有单步入口，不冒充恢复动作。 */
export function sourceRowActions(
  v: ModelRecoveryView,
  s: RecoverySource,
  localIds?: Set<string>,
): SourceRowAction[] {
  const av = availabilityOf(s)
  const acts = sourceActionsOf(s)
  const out: SourceRowAction[] = []
  const canRecover = hasRecoveryContract(v)
  if (canRecover && av === 'disabled') {
    // Core 的 actions 对停用来源只给 enable；用户点“启用并使用”走 verify_and_use，由 Core 在同一事务里验证通过后再启用、置顶。
    out.push({ kind: 'verify_and_use', label: t('启用并使用'), primary: true })
  } else if (canRecover && acts.includes('verify_and_use') && av !== 'invalid') {
    let label = t('验证并使用')
    const otherActive = !!v.active_id && v.active_id !== s.id
    if (av === 'ready') {
      label = localSwitchLabel(v, s, localIds)
        ?? (!sourceIsPreferred(v, s) ? t('设为首选') : otherActive ? t('验证并使用') : t('重新验证'))
    }
    const needPromote = av === 'ready' && (!sourceIsPreferred(v, s) || otherActive)
    out.push({ kind: 'verify_and_use', label, primary: av === 'unverified' || av === 'offline' || av === 'limited' || av === 'incompatible' || needPromote })
  }
  if (acts.includes('refresh_share') && (av === 'offline' || av === 'limited' || av === 'unverified')) {
    out.push({ kind: 'refresh_share', label: av === 'limited' ? t('刷新额度') : t('刷新状态') })
  }
  if (acts.includes('test') && av !== 'disabled' && av !== 'credential_error' && av !== 'invalid' && !out.some((x) => x.kind === 'verify_and_use')) {
    out.push({ kind: 'test', label: t('重新测试') })
  }
  if ((av === 'credential_error' || av === 'invalid') && (acts.includes('edit') || s.kind === 'user' || s.kind === 'share')) {
    out.push({ kind: 'edit', label: s.kind === 'share' && av === 'invalid' ? t('重新接入') : t('更新凭据'), primary: true })
  }
  return out
}

export function recoveryStageText(stage: string | null | undefined): string {
  switch (stage || '') {
    case 'inspecting': return t('正在检查模型配置')
    case 'discovering': return t('正在查找本机引擎')
    case 'awaiting_confirmation': return t('等待你确认下一步')
    case 'installing': return t('正在安装引擎和模型')
    case 'starting': return t('正在启动引擎')
    case 'loading': return t('正在等待模型加载')
    case 'verifying': return t('正在验证模型')
    case 'saving': return t('正在保存并接入来源')
    case 'selecting': return t('正在切换为首选')
    case 'ready': case 'done': return t('已可用')
    case 'failed': return t('恢复没有成功')
    case 'cancelled': return t('已取消')
    case 'blocked': return t('等待处理')
    default: return ''
  }
}

export function recoveryStateText(v: ModelRecoveryView | null | undefined): string {
  const r = v?.recovery
  if (!r) return ''
  if (r.state === 'running') return recoveryStageText(r.stage) || t('正在恢复模型')
  if (r.state === 'awaiting_confirmation') return recoveryStageText('awaiting_confirmation')
  if (r.state === 'failed') return recoveryErrorText(r) || t('恢复没有成功，请查看原因后重试')
  if (r.state === 'cancelled') return t('上次恢复已取消')
  if (r.state === 'ready') return t('模型已可使用')
  if (r.state === 'blocked') return recoveryErrorText(r) || t('等待你处理模型配置')
  return ''
}

/** 只有 state=running 才是进行中；终态（failed / cancelled / ready / blocked）优先于残留 stage。 */
export function recoveryRunning(v: ModelRecoveryView | null | undefined): boolean {
  return v?.recovery?.state === 'running'
}

export function recoveryRevision(v: ModelRecoveryView | null | undefined): number | undefined {
  if (!v) return undefined
  if (typeof v.order_rev === 'number' && Number.isFinite(v.order_rev)) return v.order_rev
  if (typeof v.recovery?.revision === 'number' && Number.isFinite(v.recovery.revision)) return v.recovery.revision
  return undefined
}

/** 最早有限 retry_at（epoch ms）；没有就返回 null。 */
export function nextHealthRetryAt(v: ModelRecoveryView | null | undefined): number | null {
  let soonest: number | null = null
  for (const s of v?.sources ?? []) {
    const at = s.retry_at
    if (typeof at === 'number' && Number.isFinite(at) && (soonest === null || at < soonest)) soonest = at
  }
  return soonest
}

/** 到期刷新延迟：已过期返回 0（由 Hook 只刷新一次，不形成零延时循环）。 */
export function healthRetryDelay(v: ModelRecoveryView | null | undefined, now: number): number | null {
  const at = nextHealthRetryAt(v)
  if (at === null) return null
  const ms = at - now
  return ms <= 0 ? 0 : Math.min(ms, 2_147_483_647)
}

export function inspectRequest(): { action: 'inspect' } {
  return { action: 'inspect' }
}

export function verifyRequest(sourceId: string, rev?: number): { action: 'verify_and_use'; source_id: string; rev?: number } {
  return { action: 'verify_and_use', source_id: sourceId, ...(typeof rev === 'number' ? { rev } : {}) }
}

/** 精确目标验证并使用：source_id 与/或 engine_id，指定引擎时带上发现结果认可的 model。 */
export function targetVerifyRequest(target: {
  sourceId?: string | null
  engineId?: string | null
  model?: string | null
  rev?: number
}): Record<string, unknown> | null {
  const sourceId = typeof target.sourceId === 'string' ? target.sourceId.trim() : ''
  const engineId = typeof target.engineId === 'string' ? target.engineId.trim() : ''
  const model = typeof target.model === 'string' ? target.model.trim() : ''
  if (!sourceId && !engineId) return null
  return {
    action: 'verify_and_use',
    ...(sourceId ? { source_id: sourceId } : {}),
    ...(engineId ? { engine_id: engineId } : {}),
    ...(model ? { model } : {}),
    ...(typeof target.rev === 'number' ? { rev: target.rev } : {}),
  }
}

export function startRequest(engineId: string, rev?: number): { action: 'start_and_use'; engine_id: string; rev?: number } {
  return { action: 'start_and_use', engine_id: engineId, ...(typeof rev === 'number' ? { rev } : {}) }
}

export function installRequest(model?: string | null, rev?: number): { action: 'install_and_use'; model?: string; rev?: number } {
  const m = typeof model === 'string' ? model.trim() : ''
  return { action: 'install_and_use', ...(m ? { model: m } : {}), ...(typeof rev === 'number' ? { rev } : {}) }
}

export type PendingRecoveryAction = RecoveryAction | string
export type PendingRecovery = {
  operationId: string
  action: PendingRecoveryAction
  engineId?: string
  sourceId?: string
}
export type PendingRecoveryKind = 'running' | 'ready' | 'failed' | 'cancelled' | 'blocked' | 'replaced' | 'idle'
export type PendingRecoveryOutcome = {
  kind: PendingRecoveryKind
  /** 仍应显示进度并保持轮询 / 禁用操作按钮 */
  waiting: boolean
  /** 应清掉本地等待中的旧操作 */
  clear: boolean
  /** 应刷新 models.list / discover 等权威状态 */
  refresh: boolean
  /** 只在当前 operation_id 对应 ready 时为 true（完成回调只执行一次） */
  done: boolean
  /** 配置版本或状态冲突：丢弃旧 choices 并刷新最新配置 */
  conflicts: boolean
  reasonCode: string | null
  stage: string | null
  message: string
}

function str(v: unknown): string {
  return typeof v === 'string' ? v.trim() : ''
}

/** 主错误文案只保留 Core 给用户的可执行原因；error_detail 里的 HTTP 原文不拼进主文案。 */
export function appendErrorDetail(base: string, _detail: string): string {
  return typeof base === 'string' ? base : ''
}

/** Core 的 recovery.error 是可直接展示的可执行原因；没有时按稳定 reason_code 映射，
 *  绝不把 tools_unsupported 之类的明确失败退回到通用「恢复没有成功」。 */
export function recoveryErrorText(r: ModelRecoveryState | null | undefined): string {
  if (!r) return ''
  const err = str(r.error)
  const auto = str(r.auto_start_reason)
  if (err) return displayReason(err) || err
  if (auto) return joinReasonDetail(r.reason_code, auto) || displayReason(auto) || auto
  return reasonText(r.reason_code)
}

/** 从 running 响应建立等待身份；没有 operation_id 时不伪造等待对象。 */
export function pendingFromResponse(
  raw: RecoverResponse | null | undefined,
  action: PendingRecoveryAction,
  fallback?: { engineId?: string | null; sourceId?: string | null },
): PendingRecovery | null {
  if (!raw || typeof raw !== 'object') return null
  const rec = raw.recovery
  const operationId = str(raw.operation_id) || str(rec?.operation_id)
  if (!operationId) return null
  const engineId = str(raw.engine_id) || str(rec?.engine_id) || str(fallback?.engineId)
  const sourceId = str(raw.source_id) || str(rec?.source_id) || str(fallback?.sourceId)
  return {
    operationId,
    action,
    ...(engineId ? { engineId } : {}),
    ...(sourceId ? { sourceId } : {}),
  }
}

function matchesPendingTarget(r: ModelRecoveryState, pending: PendingRecovery): boolean {
  const engineId = str(r.engine_id)
  const sourceId = str(r.source_id)
  if (pending.engineId && engineId && engineId !== pending.engineId) return false
  if (pending.sourceId && sourceId && sourceId !== pending.sourceId) return false
  return true
}

/** 共享的纯函数判断：当前 models.list 快照是否仍是等待中的那次操作，以及该做什么。 */
export function pendingRecoveryOutcome(
  view: ModelRecoveryView | null | undefined,
  pending: PendingRecovery | null | undefined,
): PendingRecoveryOutcome | null {
  if (!pending) return null
  const r = view?.recovery
  if (!r || !r.state || r.state === 'idle') {
    return {
      kind: 'idle', waiting: false, clear: true, refresh: true, done: false, conflicts: false,
      reasonCode: null, stage: r?.stage ?? null, message: t('没有找到正在进行的恢复操作，请重新检查模型状态。'),
    }
  }
  const curId = str(r.operation_id)
  const pid = str(pending.operationId)
  if (pid && curId && curId !== pid) {
    return {
      kind: 'replaced', waiting: false, clear: true, refresh: true, done: false, conflicts: false,
      reasonCode: r.reason_code ?? null, stage: r.stage ?? null, message: t('已有新的恢复操作，当前显示以服务器最新状态为准。'),
    }
  }
  if (!curId) {
    if (pid) {
      // 新版操作已经拿到 operation_id；后续快照没有同一 ID，不能拿无关 ready 冒充本次成功。
      return {
        kind: 'idle', waiting: false, clear: true, refresh: true, done: false, conflicts: false,
        reasonCode: r.reason_code ?? null, stage: r.stage ?? null,
        message: t('没有找到正在进行的恢复操作，请重新检查模型状态。'),
      }
    }
    if (!matchesPendingTarget(r, pending)) {
      return {
        kind: 'replaced', waiting: false, clear: true, refresh: true, done: false, conflicts: false,
        reasonCode: r.reason_code ?? null, stage: r.stage ?? null, message: t('已有新的恢复操作，当前显示以服务器最新状态为准。'),
      }
    }
  }
  if (r.state === 'running') {
    return {
      kind: 'running', waiting: true, clear: false, refresh: false, done: false, conflicts: false,
      reasonCode: r.reason_code ?? null, stage: r.stage ?? null, message: '',
    }
  }
  if (r.state === 'ready') {
    return {
      kind: 'ready', waiting: false, clear: true, refresh: true, done: true, conflicts: false,
      reasonCode: r.reason_code ?? null, stage: r.stage ?? null, message: t('模型已可使用。'),
    }
  }
  if (r.state === 'failed') {
    const rc = r.reason_code ?? null
    const text = recoveryErrorText(r)
    return {
      kind: 'failed', waiting: false, clear: true, refresh: true, done: false,
      conflicts: !!rc && CONFLICT_CODES.has(rc),
      reasonCode: rc,
      stage: r.stage ?? null,
      message: text || t('恢复没有成功，请查看原因后重试。'),
    }
  }
  if (r.state === 'cancelled') {
    return {
      kind: 'cancelled', waiting: false, clear: true, refresh: true, done: false, conflicts: false,
      reasonCode: r.reason_code ?? null, stage: r.stage ?? null, message: t('操作已取消，没有改动模型配置。'),
    }
  }
  if (r.state === 'blocked') {
    return {
      kind: 'blocked', waiting: false, clear: true, refresh: true, done: false, conflicts: false,
      reasonCode: r.reason_code ?? null, stage: r.stage ?? null, message: recoveryErrorText(r) || t('等待你处理模型配置。'),
    }
  }
  return {
    kind: 'replaced', waiting: false, clear: true, refresh: true, done: false, conflicts: false,
    reasonCode: r.reason_code ?? null, stage: r.stage ?? null, message: t('已有新的恢复操作，当前显示以服务器最新状态为准。'),
  }
}

/** 等待中的操作是否对应某台引擎（行级等待态）。 */
export function pendingMatchesEngine(
  pending: PendingRecovery | null | undefined,
  e: { engine_id?: string; source_id?: string | null },
): boolean {
  if (!pending) return false
  if (pending.engineId && e.engine_id && pending.engineId === e.engine_id) return true
  if (pending.sourceId && e.source_id && pending.sourceId === e.source_id) return true
  return false
}

/** 旧 Core 的 legacy adopt 选项：先 models.adopt 登记，再 verify_and_use。
 *  只用于旧版恢复契约；新版 Core 的接入并使用必须一次精确 models.recover 完成。 */
/** 旧版 Core 的 legacy adopt 选项兼容：先 models.adopt 登记，再用返回的 id 调 verify_and_use。
 *  新版 Core 的“接入并使用”是一次精确 models.recover(verify_and_use)，不再走这里的两段式写入；
 *  两步任何一步失败都返回失败，不把已登记但未切换当成恢复完成。 */
export async function adoptAndUse(c: CoreClient, baseUrl: string, model?: string | null, rev?: number): Promise<RecoveryOutcome> {
  const base = (baseUrl || '').trim()
  if (!base) return { kind: 'error', ok: false, message: t('服务器返回的恢复选项不完整，请重新检查。') }
  type AdoptReply = {
    saved?: boolean; id?: string | null; error?: string | null; order_rev?: number | null
    checks?: { ok?: boolean; error?: string | null }[]
  }
  let r: AdoptReply
  try {
    r = await c.request<AdoptReply>('models.adopt', { base_url: base, ...(model ? { model } : {}) }, 120_000)
  } catch (e) {
    if (unsupportedRecovery(e)) return { kind: 'unsupported', ok: false, message: legacyRecoveryMessage(), error: e }
    if (uncertainRecoveryError(e)) return { kind: 'uncertain', ok: false, error: e, message: t('还没收到服务器的确认，任务可能仍在处理。请先重新检查状态，避免重复提交。') }
    return { kind: 'error', ok: false, message: userMessage(e), error: e }
  }
  if (!r || typeof r !== 'object' || Array.isArray(r)) {
    return { kind: 'error', ok: false, message: t('服务器返回的结果不完整，尚未确认恢复成功。') }
  }
  if (r.saved !== true || !r.id) {
    const why = (typeof r.error === 'string' && r.error.trim()) || r.checks?.find((ck) => ck.ok === false && ck.error)?.error || t('没接上，再试一次')
    return { kind: 'failed', ok: false, message: why }
  }
  const nextRev = typeof r.order_rev === 'number' ? r.order_rev : rev
  return recoverModels(c, { action: 'verify_and_use', source_id: String(r.id), ...(typeof nextRev === 'number' ? { rev: nextRev } : {}) })
}

function errorFromResponse(r: RecoverResponse, fallback: string): string {
  const testErr = typeof r.test?.error === 'string' ? r.test.error.trim() : ''
  let base = testErr ? (displayReason(testErr) || testErr) : ''
  if (!base) {
    for (const x of [r.message, r.error, r.reason, r.recovery?.message, r.recovery?.error]) {
      if (typeof x === 'string' && x.trim()) {
        const s = x.trim()
        base = displayReason(s) || s
        break
      }
    }
  }
  if (!base) base = planFailureText(r.plan)
  if (!base) {
    const auto = typeof r.auto_start_reason === 'string' ? r.auto_start_reason.trim() : ''
    if (auto) base = joinReasonDetail(r.reason_code || r.recovery?.reason_code, auto) || displayReason(auto) || auto
  }
  if (!base) {
    const rc = r.reason_code || r.recovery?.reason_code
    const cancelled = r.state === 'cancelled' || r.recovery?.state === 'cancelled'
    if (cancelled) base = fallback
    else if (r.plan && (!rc || rc === 'unknown')) base = reasonText('plan_failed') || fallback
    else base = reasonText(rc) || fallback
  }
  if (isToolsCapabilityFailure(r)) {
    const next = toolsCapabilityNextStep()
    if (!base) return toolsCapabilityMessage()
    if (base.includes(next) || base.includes(toolsCapabilityMessage()) || /换一个[^。；]*支持工具调用/.test(base)) return base
    return `${base} ${next}`
  }
  return base
}

/** 把阻塞/失败分类码和 Core 给的具体说明合成一句（不重复同一句话）；
 *  start_failed / startup 这类通用码不抢在具体说明前面。 */
function joinReasonDetail(code: string | null | undefined, detail: string): string {
  const d = displayReason(detail) || detail.trim()
  if (!d) return ''
  const rc = str(code)
  if (!rc || rc === 'start_failed' || rc === 'startup' || rc === 'unknown') return d
  const head = reasonText(rc)
  if (!head || d === head || d.includes(head)) return d
  return `${head}${t('：')}${d}`
}

function planFailureText(plan: RecoveryPlanSummary | null | undefined): string {
  if (!plan || typeof plan !== 'object') return ''
  const why = str(plan.reason) || str(plan.text)
  const next = str(plan.fail_text)
  if (why && next) return why.includes(next) || next.includes(why) ? why : `${why} ${next}`
  if (why || next) return why || next
  const fc = str(plan.fail_code)
  return fc && fc !== 'unknown' ? reasonText(fc) : ''
}

/** 发一次 models.recover 并把响应规整为“明确成功 / 等待 / 待确认 / 失败 / 旧版不支持 / 结果未知”。 */
export async function recoverModels(c: CoreClient, payload: Record<string, unknown>, timeoutMs = RECOVER_MS): Promise<RecoveryOutcome> {
  let raw: RecoverResponse
  try {
    raw = await c.request<RecoverResponse>('models.recover', payload, timeoutMs)
  } catch (e) {
    if (unsupportedRecovery(e)) return { kind: 'unsupported', ok: false, message: legacyRecoveryMessage(), error: e }
    const code = typeof (e as { code?: unknown } | null)?.code === 'string' ? String((e as { code?: string }).code) : ''
    if (CONFLICT_CODES.has(code)) {
      return { kind: 'failed', ok: false, conflict: true, error: e, message: reasonText(code) || t('状态刚在别处更新，请刷新后再试') }
    }
    if (uncertainRecoveryError(e)) {
      return {
        kind: 'uncertain', ok: false, error: e,
        message: t('还没收到服务器的确认，任务可能仍在处理。请先重新检查状态，避免重复提交。'),
      }
    }
    return { kind: 'error', ok: false, message: userMessage(e), error: e }
  }
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    return { kind: 'error', ok: false, message: t('服务器返回的结果不完整，尚未确认恢复成功。') }
  }
  let state = String(raw.state || raw.recovery?.state || '')
  // 安装/启动过程中若外部流程已在进行，Core 可能把安装进度对象的 state 混进顶层；
  // 顶层 ok=false 且 recovery 明确是 awaiting_confirmation 时以契约为准，别误当成正在运行的当前操作。
  if (state !== 'awaiting_confirmation' && raw.ok === false && raw.recovery?.state === 'awaiting_confirmation') {
    state = 'awaiting_confirmation'
  }
  const stage = String(raw.stage || raw.recovery?.stage || '')
  const action = String(payload.action || '')
  if (state === 'awaiting_confirmation') {
    const rc = raw.reason_code || raw.recovery?.reason_code || ''
    const message = rc === 'external_in_progress'
      ? (reasonText(rc) || t('服务器正在处理，完成后会自动刷新。请先不要重复操作。'))
      : t('检查完成，需要你确认下一步。')
    return { kind: 'awaiting', ok: false, message, response: raw }
  }
  if (state === 'blocked') {
    return { kind: 'blocked', ok: false, message: errorFromResponse(raw, t('暂时没有可用的恢复步骤，请检查模型配置。')), response: raw }
  }
  if (raw.ok === false || state === 'failed' || state === 'cancelled') {
    const fallback = state === 'cancelled' ? t('操作已取消，没有改动模型配置。') : t('恢复没有成功，请查看原因后重试。')
    const rc = raw.reason_code || raw.recovery?.reason_code || ''
    const conflict = CONFLICT_CODES.has(rc)
    return { kind: 'failed', ok: false, conflict, message: errorFromResponse(raw, fallback), response: raw }
  }
  if (state === 'running') {
    return {
      kind: 'running', ok: false, response: raw,
      message: recoveryStageText(stage) || (action === 'install_and_use' ? t('已开始安装，等待服务器完成验证和接入。') : t('已开始处理，等待服务器完成验证和接入。')),
    }
  }
  if (state === 'ready') {
    // inspect 的 ready 只表示检查通过；verify_and_use 必须 Core 明确 ok=true 才算验证并切换成功。
    if (action === 'inspect') return { kind: 'success', ok: true, message: t('检查完成，模型已经可以使用。'), response: raw }
    if (raw.ok === true) {
      return { kind: 'success', ok: true, message: action === 'verify_and_use' ? t('已验证，并已切换为当前使用的来源。') : t('模型已可使用。'), response: raw }
    }
    return { kind: 'error', ok: false, message: t('服务器返回的结果不完整，尚未确认恢复成功。'), response: raw }
  }
  if (raw.ok === true && action === 'inspect') {
    return { kind: 'success', ok: true, message: t('检查完成。'), response: raw }
  }
  return { kind: 'error', ok: false, message: t('服务器返回的结果不完整，尚未确认恢复成功。'), response: raw }
}

export const inspectRecovery = (c: CoreClient) => recoverModels(c, inspectRequest())
export const verifyAndUse = (c: CoreClient, sourceId: string, rev?: number, timeoutMs = RECOVER_MS) => recoverModels(c, verifyRequest(sourceId, rev), timeoutMs)
export const startAndUse = (c: CoreClient, engineId: string, rev?: number, timeoutMs = RECOVER_MS) => recoverModels(c, startRequest(engineId, rev), timeoutMs)
export const installAndUse = (c: CoreClient, model?: string | null, rev?: number, timeoutMs = RECOVER_MS) => recoverModels(c, installRequest(model, rev), timeoutMs)

export function choiceLabel(choice: RecoveryChoice): string {
  const model = typeof choice.model === 'string' ? choice.model.trim() : ''
  if (choice.action === 'start_and_use') return t('启动并使用')
  if (choice.action === 'verify_and_use') return model ? `${t('验证并使用')} · ${model}` : t('验证并使用')
  if (choice.action === 'install_and_use') return t('确认安装并使用')
  if (choice.action === 'adopt') return t('接入并使用')
  return choice.label || choice.action || t('继续')
}

export function choiceDescription(choice: RecoveryChoice): string {
  return reasonText(choice.reason_code) || (choice.action === 'install_and_use' ? t('安装模型引擎并接入 Familiar')
    : choice.action === 'start_and_use' ? t('启动已安装的引擎并验证接入')
      : choice.action === 'adopt' ? t('接入这个引擎，验证后设为首选')
        : t('验证后启用并设为首选'))
}

/** 恢复面板顶部状态：只投影 Core 给出的 chat_state / recovery / 来源 availability。 */
export type RecoverySummary = {
  tone: 'ok' | 'warn' | 'bad' | 'muted'
  title: string
  detail: string
}

export function recoverySummary(v: ModelRecoveryView | null | undefined): RecoverySummary | null {
  if (!v) return null
  if (!hasRecoveryContract(v)) {
    return { tone: 'muted', title: t('模型状态'), detail: legacyRecoveryMessage() }
  }
  const r = v.recovery
  const rec = recoveryRecommended(v)
  if (r?.state === 'running') {
    return { tone: 'warn', title: recoveryStageText(r.stage) || t('正在恢复模型'), detail: t('服务器正在处理，完成后会自动刷新。请先不要重复操作。') }
  }
  if (r?.state === 'awaiting_confirmation') {
    if (r.reason_code === 'external_in_progress') {
      return { tone: 'warn', title: t('正在处理…'), detail: reasonText(r.reason_code) || t('服务器正在处理，完成后会自动刷新。请先不要重复操作。') }
    }
    return { tone: 'warn', title: t('需要你确认下一步'), detail: t('检查已完成，请选择下面的一项操作。') }
  }
  if (r?.state === 'failed') {
    return { tone: 'bad', title: t('恢复没有成功'), detail: recoveryErrorText(r) || t('请查看原因后重试。') }
  }
  if (r?.state === 'cancelled') {
    return { tone: 'warn', title: t('上次恢复已取消'), detail: t('没有改动模型配置，可以重新检查。') }
  }
  const blockedSource = (v.sources ?? []).find((s) => s.enabled !== false && ['offline', 'credential_error', 'invalid', 'limited', 'incompatible'].includes(availabilityOf(s)))
  if (v.chat_state === 'blocked') {
    const specific = [...new Set((v.sources ?? [])
      .filter((s) => s.enabled !== false && !['ready', 'unverified'].includes(availabilityOf(s)))
      .map((s) => availabilityText(s))
      .filter(Boolean))]
    let detail = reasonText(v.chat_reason || '')
    if (v.chat_reason === 'all_sources_unavailable' && specific.length) detail = specific.join(t('；'))
    if (!detail && blockedSource) detail = availabilityText(blockedSource)
    if (!detail && specific.length) detail = specific.join(t('；'))
    if (!detail) detail = t('原来的模型配置已保留，可以选择下面的恢复方式。')
    return { tone: 'bad', title: t('当前没有可以正常回复的模型'), detail }
  }
  if (v.chat_state === 'unknown' || rec === 'verify_current') {
    return { tone: 'warn', title: t('模型尚未验证'), detail: t('可以尝试聊天，或先验证当前来源。') }
  }
  if (v.chat_state === 'ready') {
    const rows = v.sources ?? []
    const active = v.active_id ? rows.find((s) => s.id === v.active_id) : undefined
    const last = v.last_served_id ? rows.find((s) => s.id === v.last_served_id) : undefined
    const parts: string[] = []
    if (active) parts.push(t('当前来源：{0}', active.name || active.model || active.id))
    else parts.push(t('当前有已验证可用的模型来源。'))
    if (last) parts.push(t('上次使用：{0}', last.name || last.model || last.id))
    return { tone: 'ok', title: t('模型可以正常使用'), detail: parts.join(t('；')) }
  }
  return null
}

/** 运行主机就绪检查里的「模型」标记：unknown 保持未验证，不显示正常。 */
export function chatStateMark(v: ModelRecoveryView | null | undefined): 'ok' | 'bad' | 'unknown' | null {
  if (!v) return null
  if (v.chat_state === 'ready') return 'ok'
  if (v.chat_state === 'blocked') return 'bad'
  if (v.chat_state === 'unknown') return 'unknown'
  if (typeof v.usable === 'boolean') return v.usable ? 'ok' : 'bad'
  return null
}
