// OwnMachine SSH 桥客户端（React ↔ 原生 ownmachine.ssh.*，契约见 proto/shell_transport.json）：
// 所有界面在 React（OwnMachineSsh.tsx），原生只保留 SSH / 安装 / 引擎服务；进度由原生经
// window.pamNative.onOwnMachine 推 ownmachine.ssh.event（{phase, step, total, label, state, code?, error?, detect?, online?, reconnecting?}）。
// 这里只放纯函数（目标解析 / 状态与事件归一 / 错误文案遮盖）和 thin bridge 动作；不直接碰 DOM / 路由。
import { isAndroidShell, isMacShell, nativeCallEnvelope, shellAccepts, subscribeNativeTransportPush, type BridgeEnvelope, type NativeMessage } from './bridge'
import { lang, t } from './i18n'

// ---- 表单与步骤 ----

export type SshAuthMode = 'key' | 'password'
export interface SshForm { host: string; user: string; port: string; auth: SshAuthMode; password: string }
export interface SshTarget { host: string; port?: number; user?: string }

/** 固定 6 步，顺序同 install_core.sh（与 Mac/Android 原生步骤一致） */
export const SSH_STEP_COUNT = 6
export function sshStepLabels(): string[] {
  return [
    t('连接服务器'),
    t('检查系统'),
    t('下载 Familiar'),
    t('安装并启动'),
    t('连上 Familiar 通道'),
    t('检测模型引擎'),
  ]
}
export function sshStepEstimates(): string[] {
  return [t('约 5 秒'), t('约 10 秒'), t('约 10 秒'), t('1–3 分钟'), t('约 5 秒'), t('约 10 秒')]
}

export function emptySshForm(auth: SshAuthMode = 'key'): SshForm {
  return { host: '', user: '', port: '', auth, password: '' }
}

// ---- 归一后的状态形状 ----

export type SshPhase = 'form' | 'installing' | 'engines' | 'ready'
export type SshStepState = 'running' | 'done' | 'error'
export interface SshError { code: string; message?: string }

export interface SshDetectEngine {
  kind: string
  key: string
  base_url: string
  models: string[]
  state: string
  model_hint?: string
  start_cmd?: string
  auto_start?: boolean
  auto_start_reason?: string
  selected_model?: string
  needs_choice?: boolean
}

export interface SshDetect {
  engines: SshDetectEngine[]
  os: string
  cpu_cores: number
  mem_gb: number
  disk_free_gb: number
  gpu_info?: string
  has_gpu: boolean
  guide?: { kind: string; text?: string }
}

export interface SshEnginePlan {
  ok: boolean
  model: string
  label: string
  download_gb: number
  minutes: number
  gpu: string
  vram_gb: number
  reason: string
  text: string
  next: string
  button_title: string
  unavailable_text: string
}

export interface SshEngineInstall {
  state: 'idle' | 'running' | 'done' | 'failed'
  last?: string
  models?: string[]
  error?: string
}

export interface SshCandidate { name: string; host: string; base_url: string; model: string }

export interface SshModelLink {
  state: 'idle' | 'linking' | 'choose' | 'failed'
  name?: string
  text?: string
  candidates?: SshCandidate[]
  reason?: string
}

export interface SshModelTestCheck { name: string; ok: boolean; required: boolean; skipped: boolean; ms?: number; detail?: string }
export interface SshModelTestResult { ok: boolean; checks: SshModelTestCheck[]; error?: string }

export interface SshBrowser { status: 'ok' | 'failed' | 'unverified'; reason: string }
export interface SshPending { host: string; port?: number; user?: string; step: number; server_text?: string }
export interface SshOnline { host_id: string; core_pub: string; relay_url: string; entry_url: string }

export interface SshStatus {
  phase: SshPhase
  step: number
  total: number
  label: string
  stepState: SshStepState
  error: SshError | null
  reconnecting: boolean
  engineStates: Record<string, string>
  detect: SshDetect | null
  enginePlan: SshEnginePlan | null
  engineInstall: SshEngineInstall
  modelLink: SshModelLink
  modelReady: boolean | null
  browser: SshBrowser | null
  shareAvailable: boolean
  canAutoSetup: boolean
  pending: SshPending | null
  online: SshOnline | null
  hostKeyChanged: boolean
  hostId: string | null
}

export function emptySshStatus(): SshStatus {
  return {
    phase: 'form', step: 0, total: SSH_STEP_COUNT, label: '', stepState: 'running', error: null,
    reconnecting: false, engineStates: {}, detect: null, enginePlan: null,
    engineInstall: { state: 'idle' }, modelLink: { state: 'idle' }, modelReady: null,
    browser: null, shareAvailable: false, canAutoSetup: false, pending: null,
    online: null, hostKeyChanged: false, hostId: null,
  }
}

// ---- 基础类型守卫 ----

function rec(v: unknown): Record<string, unknown> | null {
  return v && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, unknown> : null
}
function txt(v: unknown, fallback = ''): string { return typeof v === 'string' ? v : fallback }
function numOf(v: unknown, fallback = 0): number {
  if (typeof v === 'number' && Number.isFinite(v)) return v
  if (typeof v === 'string' && v.trim() !== '') { const n = Number(v); if (Number.isFinite(n)) return n }
  return fallback
}
function boolOf(v: unknown): boolean | undefined { return typeof v === 'boolean' ? v : undefined }
function arrOf(v: unknown): unknown[] { return Array.isArray(v) ? v : [] }
function strArr(v: unknown): string[] { return arrOf(v).filter((x): x is string => typeof x === 'string') }

// ---- 目标解析（同原生 OwnMachineTarget.parse / FirstRunView.parseTarget） ----

const USER_RE = /^[A-Za-z0-9_.][A-Za-z0-9_.+$-]*$/
const HOST_RE = /^[A-Za-z0-9_:][A-Za-z0-9_.:%-]*$/

export function parseSshPort(text: string): number | null {
  if (!/^\d+$/.test(text.trim())) return null
  const p = Number(text.trim())
  return Number.isInteger(p) && p >= 1 && p <= 65535 ? p : null
}

/** 认 `ssh user@host -p 2222`、`ssh -p 2222 user@host`、`user@host:2222`、`user@host`、`host`、`host:2222`、`[v6]:2222`。
 *  没写的端口、用户不填（交给原生默认 / ~/.ssh/config）；不认返回 null。 */
export function parseSshTarget(text: string): SshTarget | null {
  const words = text.trim().split(/\s+/).filter(Boolean)
  if (words[0] === 'ssh') words.shift()
  let port: number | null = null
  let dest: string | null = null
  for (let i = 0; i < words.length;) {
    const w = words[i]
    if (w === '-p') {
      if (i + 1 >= words.length) return null
      const p = parseSshPort(words[i + 1])
      if (p == null) return null
      port = p; i += 2
    } else if (w.startsWith('-p')) {
      const p = parseSshPort(w.slice(2))
      if (p == null) return null
      port = p; i += 1
    } else {
      if (w.startsWith('-') || dest != null) return null
      dest = w; i += 1
    }
  }
  if (!dest) return null
  let host = dest
  let user: string | undefined
  const at = host.lastIndexOf('@')
  if (at >= 0) {
    const u = host.slice(0, at)
    if (!USER_RE.test(u)) return null
    user = u
    host = host.slice(at + 1)
  }
  let tail: string | null = null
  if (host.startsWith('[')) {
    const close = host.indexOf(']')
    if (close < 0) return null
    const rest = host.slice(close + 1)
    if (rest && !rest.startsWith(':')) return null
    if (rest.startsWith(':')) tail = rest.slice(1)
    host = host.slice(1, close)
  } else if ((host.match(/:/g) || []).length === 1) {
    const colon = host.indexOf(':')
    tail = host.slice(colon + 1)
    host = host.slice(0, colon)
  }
  if (tail != null) {
    const p = parseSshPort(tail)
    if (p == null) return null
    if (port == null) port = p
  }
  if (!HOST_RE.test(host)) return null
  return { host, ...(port != null ? { port } : {}), ...(user ? { user } : {}) }
}

/** 表单 → 目标：host 里直接粘贴 ssh 命令也认；显式填的用户名 / 端口优先 */
export function resolveSshTarget(form: SshForm): SshTarget | null {
  const parsed = parseSshTarget(form.host)
  if (!parsed) return null
  const rawPort = form.port.trim()
  let port = parsed.port
  if (rawPort !== '') {
    const p = parseSshPort(rawPort)
    if (p == null) return null
    port = p
  }
  const user = form.user.trim() || parsed.user || ''
  if (user && !USER_RE.test(user)) return null
  return { host: parsed.host, ...(port != null ? { port } : {}), ...(user ? { user } : {}) }
}

export function formReady(form: SshForm): boolean {
  if (!resolveSshTarget(form)) return false
  if (form.auth === 'password') return form.password.length > 0 && !/[\r\n]/.test(form.password)
  return true
}

export interface SshStartPayload { host: string; port?: number; user?: string; password: string }
export function buildStartPayload(form: SshForm): SshStartPayload | null {
  const target = resolveSshTarget(form)
  if (!target) return null
  return {
    host: target.host,
    ...(target.port != null ? { port: target.port } : {}),
    ...(target.user ? { user: target.user } : {}),
    password: form.auth === 'password' ? form.password : '',
  }
}

export function pendingServerText(p: SshPending): string {
  if (p.server_text && p.server_text.trim()) return p.server_text.trim()
  const user = p.user && p.user.trim() ? p.user.trim() : 'root'
  const port = p.port != null && p.port !== 22 ? `:${p.port}` : ''
  return `${user}@${p.host}${port}`
}

export function formFromPending(p: SshPending, auth: SshAuthMode): SshForm {
  return {
    host: p.host,
    user: p.user ?? '',
    port: p.port != null && p.port !== 22 ? String(p.port) : '',
    auth,
    password: '',
  }
}

// ---- 错误码归一与凭据遮盖 ----

/** 原生用 camelCase（needPassword / hostFingerprintMismatch），前端统一成 snake_case（need_password …） */
export function normalizeSshErrorCode(raw: unknown): string {
  const s = txt(raw).trim()
  if (!s) return 'unknown'
  const snake = s.replace(/([a-z0-9])([A-Z])/g, '$1_$2').replace(/[-\s]+/g, '_').toLowerCase()
  return snake || 'unknown'
}

export function isNeedPassword(code: string | null | undefined): boolean {
  return normalizeSshErrorCode(code) === 'need_password'
}

export function isHostFingerprintMismatch(code: string | null | undefined): boolean {
  const c = normalizeSshErrorCode(code)
  return c === 'host_fingerprint_mismatch' || c === 'host_id_mismatch'
}

/** 原始报错里的凭据一律不展示给用户，包括密码、token、加入码和长随机串。 */
export function redactSecrets(raw: unknown): string {
  const s = txt(raw).trim()
  if (!s) return ''
  return s
    .replace(/(PAM_CLAIM)\s*=\s*['"]?[^\s'"]+/gi, (_m, key: string) => key.toUpperCase() + '=***')
    .replace(/\b(password|passwd|sudo_password|claim|token|secret|access_token|refresh_token)\b(\s*[:=]\s*)(['"]?)[^\s'"]+/gi, (_m, k: string, sep: string) => `${k}${sep}***`)
    .replace(/\b[A-Za-z0-9_+/=-]{32,}\b/g, (m) => (/[0-9]/.test(m) && /[A-Za-z]/.test(m)) || /^[0-9a-fA-F]+$/.test(m) ? '***' : m)
    .replace(/\b[0-9a-fA-F]{24,}\b/g, '***')
}

export interface SshFriendlyError { code: string; line: string; detail: string | null }

function modelReason(value: unknown): string {
  const s = redactSecrets(value)
  return /\bHTTP(?:\/\d(?:\.\d)?)?\s+\d{3}\b|(?:^|[\s（(：:])(?:\/[^\s/]|[a-z]:[\\/])|Traceback|[\r\n]/i.test(s) ? '' : s
}

export function friendlySshError(codeOrError: { code?: string | null; message?: string | null } | string | null | undefined, rawMessage?: string | null): SshFriendlyError {
  const codeRaw = typeof codeOrError === 'string' ? codeOrError : codeOrError?.code
  const messageRaw = typeof codeOrError === 'string' ? rawMessage : (codeOrError?.message ?? rawMessage)
  const code = normalizeSshErrorCode(codeRaw)
  switch (code) {
    case 'host_unreachable': return { code, line: t('连不上服务器，检查地址和端口'), detail: null }
    case 'auth_failed': return { code, line: t('用户名或密码不对'), detail: null }
    case 'need_password': return { code, line: t('这台设备不能免密登录这台服务器，请输入密码。'), detail: null }
    case 'host_fingerprint_mismatch':
    case 'host_id_mismatch': return { code, line: lang === 'en' ? 'Connection stopped because the server identity changed. Verify its identity before reconnecting.' : '服务器身份已变化，已停止连接。请先核对服务器身份。', detail: null }
    case 'permission_denied': return { code, line: t('这个用户没有 sudo 权限，或 sudo 密码不对'), detail: null }
    case 'pairing_expired': return { code, line: t('加入码过期了，点重试重新开始'), detail: null }
    case 'claim_failed': return { code, line: t('首次登录没通过，点重试重新开始'), detail: null }
    case 'cancelled': return { code, line: t('已取消'), detail: null }
    case 'busy': return { code, line: t('已经在进行了，等这次完成再试'), detail: null }
    case 'bad_input': return { code, line: t('服务器地址、端口或用户名不对'), detail: null }
    case 'relay_failed': return { code, line: t('连不上 Familiar 通道，检查那台机器能不能访问外网后重试'), detail: null }
    case 'engine_start_failed': return { code, line: t('推理引擎没启动起来，点重试或换一个引擎。'), detail: null }
    case 'no_plan': return { code, line: lang === 'en' ? 'The Agent Computer cannot install the inference engine right now.' : 'Agent Computer 暂时无法安装推理引擎。', detail: null }
    case 'no_retry': return { code, line: t('现在没有可以重试的安装'), detail: null }
    case 'not_needed': return { code, line: t('服务器的身份没有变化'), detail: null }
    case 'unknown_engine': return { code, line: t('检测结果里没有这个引擎'), detail: null }
    case 'model_test_failed':
    case 'model_link_failed': return { code, line: modelReason(messageRaw) || t('模型还没接上'), detail: null }
    case 'unsupported':
    case 'not_supported': return { code, line: t('当前版本不支持这个操作，请更新 Familiar。'), detail: null }
    default: {
      const clean = redactSecrets(messageRaw)
      if (!clean) return { code, line: t('安装失败，请重试'), detail: null }
      if (/[\u4e00-\u9fff]/.test(clean)) return { code, line: lang === 'en' ? t('安装失败，请重试') : clean, detail: null }
      return { code, line: t('安装失败，请重试'), detail: clean }
    }
  }
}

// ---- 状态 / 推送归一 ----

function normalizeEngine(raw: unknown): SshDetectEngine | null {
  const r = rec(raw)
  if (!r) return null
  const kind = txt(r.kind, 'unknown')
  const baseUrl = txt(r.base_url)
  const startCmd = typeof r.start_cmd === 'string' ? r.start_cmd : undefined
  const key = baseUrl || startCmd || kind
  const engine: SshDetectEngine = {
    kind, key, base_url: baseUrl, models: strArr(r.models), state: txt(r.state, 'stopped'),
    ...(r.model_hint != null ? { model_hint: txt(r.model_hint) } : {}),
    ...(startCmd != null ? { start_cmd: startCmd } : {}),
    ...(boolOf(r.auto_start) !== undefined ? { auto_start: boolOf(r.auto_start) } : {}),
    ...(r.auto_start_reason != null ? { auto_start_reason: txt(r.auto_start_reason) } : {}),
    ...(r.selected_model != null ? { selected_model: txt(r.selected_model) } : {}),
    ...(boolOf(r.needs_choice) !== undefined ? { needs_choice: boolOf(r.needs_choice) } : {}),
  }
  return engine
}

function normalizeDetect(raw: unknown): SshDetect | null {
  let v = raw
  if (typeof v === 'string') {
    try { v = JSON.parse(v) } catch (e) { console.warn('[pam] Invalid engine detection JSON:', e); return null }
  }
  const r = rec(v)
  if (!r) return null
  const engines = arrOf(r.engines).map(normalizeEngine).filter((e): e is SshDetectEngine => !!e)
  const guideRaw = rec(r.guide)
  const guideKind = guideRaw ? txt(guideRaw.kind ?? guideRaw.case) : ''
  const guide = guideKind ? { kind: guideKind, ...(typeof guideRaw?.text === 'string' ? { text: guideRaw.text } : {}) } : undefined
  const hasGpu = boolOf(r.has_gpu) ?? (r.has_nvidia === true)
  return {
    engines,
    os: txt(r.os),
    cpu_cores: numOf(r.cpu_cores),
    mem_gb: numOf(r.mem_gb),
    disk_free_gb: numOf(r.disk_free_gb),
    ...(typeof r.gpu_info === 'string' && r.gpu_info ? { gpu_info: r.gpu_info } : {}),
    has_gpu: hasGpu,
    ...(guide ? { guide } : {}),
  }
}

function normalizeEngineStates(raw: unknown, detect: SshDetect | null): Record<string, string> {
  const out: Record<string, string> = {}
  const r = rec(raw)
  if (r) {
    for (const [k, v] of Object.entries(r)) if (typeof v === 'string') out[k] = v
  }
  if (detect && !r) {
    for (const e of detect.engines) out[e.key] = e.state === 'running' ? 'running' : 'stopped'
  }
  return out
}

function normalizeEnginePlan(raw: unknown): SshEnginePlan | null {
  const r = rec(raw)
  if (!r) return null
  const plan: SshEnginePlan = {
    ok: r.ok === true,
    model: txt(r.model),
    label: txt(r.label),
    download_gb: numOf(r.download_gb),
    minutes: numOf(r.minutes),
    gpu: txt(r.gpu),
    vram_gb: numOf(r.vram_gb),
    reason: redactSecrets(txt(r.reason)),
    text: redactSecrets(txt(r.text)),
    next: redactSecrets(txt(r.next)),
    button_title: txt(r.button_title),
    unavailable_text: redactSecrets(txt(r.unavailable_text)),
  }
  return plan
}

function normalizeEngineInstall(raw: unknown): SshEngineInstall {
  const r = rec(raw)
  const state = txt(r?.state, 'idle')
  if (state === 'running') return { state, ...(r?.last != null ? { last: redactSecrets(txt(r.last)) } : {}) }
  if (state === 'done') return { state, models: strArr(r?.models) }
  if (state === 'failed') return { state, error: redactSecrets(txt(r?.error)) || t('安装失败，请重试') }
  return { state: 'idle' }
}

function normalizeCandidate(raw: unknown): SshCandidate | null {
  const r = rec(raw)
  if (!r) return null
  const baseUrl = txt(r.base_url)
  if (!baseUrl) return null
  const host = txt(r.host) || (() => { try { return new URL(baseUrl).host } catch (e) { console.warn('[pam] Invalid model engine URL:', baseUrl, e); return baseUrl } })()
  return { name: txt(r.name) || txt(r.kind), host, base_url: baseUrl, model: txt(r.model) }
}

function normalizeModelLink(raw: unknown): SshModelLink {
  const r = rec(raw)
  const state = txt(r?.state, 'idle')
  if (state === 'linking') return { state, ...(r?.name != null ? { name: txt(r.name) } : {}), ...(r?.text != null ? { text: txt(r.text) } : {}) }
  if (state === 'choose') {
    const candidates = arrOf(r?.candidates).map(normalizeCandidate).filter((c): c is SshCandidate => !!c)
    return candidates.length ? { state, candidates } : { state: 'failed', reason: modelReason(r?.reason) || t('这台机器和局域网里都没找到在运行的模型引擎') }
  }
  if (state === 'failed') return { state, reason: normalizeModelTestResult(r).error || t('模型还没接上') }
  return { state: 'idle' }
}

function normalizeBrowser(raw: unknown): SshBrowser | null {
  const r = rec(raw)
  if (!r) return null
  const status = txt(r.status)
  if (status !== 'ok' && status !== 'failed' && status !== 'unverified') return null
  return { status, reason: redactSecrets(txt(r.reason)) }
}

function normalizePending(raw: unknown): SshPending | null {
  const r = rec(raw)
  if (!r) return null
  const host = txt(r.host).trim()
  if (!host) return null
  return {
    host,
    ...(r.port != null ? { port: numOf(r.port) } : {}),
    ...(r.user != null ? { user: txt(r.user) } : {}),
    step: Math.max(0, Math.min(SSH_STEP_COUNT - 1, Math.round(numOf(r.step)))),
    ...(r.server_text != null ? { server_text: txt(r.server_text) } : {}),
  }
}

function normalizeOnline(raw: unknown): SshOnline | null {
  const r = rec(raw)
  if (!r) return null
  const hostId = txt(r.host_id)
  if (!hostId) return null
  // 一次性 claim 绝不进页面：只保留展示/重连用的公开字段
  return { host_id: hostId, core_pub: txt(r.core_pub), relay_url: txt(r.relay_url), entry_url: txt(r.entry_url) }
}

function normalizePhase(rawPhase: unknown, step: number, error: SshError | null): SshPhase {
  const p = txt(rawPhase).toLowerCase()
  if (p === 'form' || p === 'idle') return 'form'
  if (p === 'engines') return 'engines'
  if (p === 'ready') return 'ready'
  if (p === 'installing' || p === 'running' || p === 'failed') return 'installing'
  if (error && isNeedPassword(error.code)) return 'form'
  if (step >= SSH_STEP_COUNT - 1 && !error) return 'installing'
  return 'installing'
}

function normalizeError(raw: unknown): SshError | null {
  if (typeof raw === 'string') {
    const message = redactSecrets(raw)
    return message ? { code: 'command_failed', message } : null
  }
  const r = rec(raw)
  if (!r) return null
  const codeRaw = r.code
  if (typeof codeRaw !== 'string' || !codeRaw.trim()) return null
  const message = typeof r.message === 'string' ? redactSecrets(r.message) : undefined
  return { code: normalizeSshErrorCode(codeRaw), ...(message ? { message } : {}) }
}

function unwrapStatusEnvelope(raw: unknown): unknown {
  const r = rec(raw)
  if (!r) return raw
  if (rec(r.status) && r.phase == null && r.step == null && r.progress == null) return r.status
  return raw
}

export function normalizeSshStatus(rawInput: unknown): SshStatus {
  const raw = rec(unwrapStatusEnvelope(rawInput)) ?? {}
  const progress = rec(raw.progress) ?? {}
  const stepRaw = raw.step ?? progress.step
  const step = Math.max(0, Math.min(SSH_STEP_COUNT - 1, Math.round(numOf(stepRaw))))
  const total = Math.max(1, Math.round(numOf(raw.total ?? progress.total, SSH_STEP_COUNT)))
  const detectRaw = raw.detect ?? progress.detect ?? raw.detect_result ?? progress.detect_result
  const detect = normalizeDetect(detectRaw)
  const rawErrorObj = rec(raw.error)
  const errorRaw = rawErrorObj
    ?? (typeof raw.error === 'string' && raw.error
      ? { code: raw.code ?? progress.code ?? 'command_failed', message: raw.error }
      : (progress.error != null || progress.code != null
        ? { code: progress.code ?? raw.code ?? 'command_failed', message: progress.error }
        : (raw.code ? { code: raw.code, message: raw.error } : null)))
  const error = normalizeError(errorRaw)
  const phase = normalizePhase(raw.phase ?? progress.phase, step, error)
  const stateRaw = txt(raw.step_state ?? raw.state ?? progress.state, '').toLowerCase()
  const stepState: SshStepState = stateRaw === 'done' ? 'done'
    : stateRaw === 'error' || (error && phase === 'installing') ? 'error'
      : 'running'
  const pending = normalizePending(raw.pending ?? progress.pending)
  const online = normalizeOnline(raw.online ?? progress.online)
  const hostKeyChanged = raw.host_key_changed === true || progress.host_key_changed === true
    || (error ? isHostFingerprintMismatch(error.code) : false)
  // 顶层显式 null 表示正在刷新，不能沿用 progress 里的旧判断。
  const modelReady = boolOf('model_ready' in raw ? raw.model_ready : progress.model_ready) ?? null
  const label = txt(raw.label ?? progress.label)
  return {
    phase, step, total, label, stepState, error,
    reconnecting: raw.reconnecting === true || progress.reconnecting === true,
    engineStates: normalizeEngineStates(raw.engine_states ?? progress.engine_states ?? progress.engines, detect),
    detect,
    enginePlan: normalizeEnginePlan(raw.engine_plan ?? progress.engine_plan),
    engineInstall: normalizeEngineInstall(raw.engine_install ?? progress.engine_install),
    modelLink: normalizeModelLink(raw.model_link ?? progress.model_link),
    modelReady,
    browser: normalizeBrowser(raw.browser ?? progress.browser),
    shareAvailable: raw.share_available === true,
    canAutoSetup: raw.can_auto_setup === true,
    pending,
    online,
    hostKeyChanged,
    hostId: typeof raw.host_id === 'string' && raw.host_id ? raw.host_id
      : typeof progress.host_id === 'string' && progress.host_id ? progress.host_id : null,
  }
}

function isFullSnapshot(raw: Record<string, unknown>): boolean {
  return 'engine_states' in raw || 'model_link' in raw || 'engine_install' in raw || 'engine_plan' in raw
    || 'model_ready' in raw || 'share_available' in raw || 'can_auto_setup' in raw || 'browser' in raw
}

/** 把一次 onOwnMachine 推送并进当前状态：Mac 推完整快照；Android 推部分进度（phase/step/state/error/detect…） */
export function mergeSshEvent(prev: SshStatus, rawEvent: unknown): SshStatus {
  const raw = rec(rawEvent)
  if (!raw) return prev
  if (isFullSnapshot(raw)) return normalizeSshStatus(raw)
  const progress = rec(raw.progress)
  const ev = progress ? { ...raw, ...progress } : raw
  const step = ev.step != null ? Math.max(0, Math.min(SSH_STEP_COUNT - 1, Math.round(numOf(ev.step)))) : prev.step
  const error = normalizeError(
    ev.error && typeof ev.error === 'object'
      ? ev.error
      : (ev.error != null || ev.code != null ? { code: ev.code ?? 'command_failed', message: ev.error } : null),
  )
  const phase = normalizePhase(ev.phase, step, error)
  const stateRaw = txt(ev.state ?? ev.step_state).toLowerCase()
  const stepState: SshStepState = stateRaw === 'done' ? 'done'
    : stateRaw === 'error' || (error && phase === 'installing') ? 'error'
      : 'running'
  const detect = ev.detect != null ? normalizeDetect(ev.detect) : prev.detect
  const engineStates = ev.engine_states != null ? normalizeEngineStates(ev.engine_states, detect) : prev.engineStates
  const hostKeyChanged = ev.host_key_changed === true || (error ? isHostFingerprintMismatch(error.code) : false)
  const pending = phase === 'installing' ? null : prev.pending
  return {
    ...prev,
    phase, step, stepState, error,
    reconnecting: ev.reconnecting === true,
    engineStates, detect,
    pending,
    hostKeyChanged,
    ...(typeof ev.host_id === 'string' && ev.host_id ? { hostId: ev.host_id } : {}),
    ...(ev.online != null ? { online: normalizeOnline(ev.online) ?? prev.online } : {}),
    ...('model_ready' in ev ? { modelReady: boolOf(ev.model_ready) ?? null } : {}),
    ...('can_auto_setup' in ev ? { canAutoSetup: ev.can_auto_setup === true } : {}),
    ...(ev.model_link != null ? { modelLink: normalizeModelLink(ev.model_link) } : {}),
    ...(ev.engine_install != null ? { engineInstall: normalizeEngineInstall(ev.engine_install) } : {}),
    ...(ev.engine_plan != null ? { enginePlan: normalizeEnginePlan(ev.engine_plan) } : {}),
    ...(ev.browser != null ? { browser: normalizeBrowser(ev.browser) } : {}),
  }
}

// ---- 展示辅助 ----

export function engineDisplayName(kind: string): string {
  switch (kind.toLowerCase()) {
    case 'strata': return t('推理引擎')
    case 'vllm': return 'vLLM'
    case 'sglang': return 'SGLang'
    case 'ollama': return 'Ollama'
    case 'lmstudio': return 'LM Studio'
    case 'llamacpp': return 'llama.cpp'
    case 'tgi': return 'TGI'
    case 'unknown': return t('推理引擎')
    default: return kind
  }
}

export function engineModelLabel(e: SshDetectEngine): string {
  return e.models[0] ?? e.selected_model ?? e.model_hint ?? t('未命名模型')
}

export function engineStateText(state: string | undefined): { kind: 'running' | 'starting' | 'skipped' | 'failed' | 'stopped'; text: string; detail?: string } {
  const s = state ?? 'stopped'
  if (s === 'running') return { kind: 'running', text: t('运行中') }
  if (s === 'starting_auto') return { kind: 'starting', text: t('正在自动启动') }
  if (s === 'starting') return { kind: 'starting', text: t('正在启动') }
  if (s === 'skipped') return { kind: 'skipped', text: t('未启动') }
  if (s.startsWith('failed:')) return { kind: 'failed', text: t('启动失败：{0}', redactSecrets(s.slice('failed:'.length))), detail: redactSecrets(s.slice('failed:'.length)) }
  return { kind: 'stopped', text: t('已停止') }
}

export function enginePlanButtonText(plan: SshEnginePlan): string {
  const gb = Number.isInteger(plan.download_gb) ? String(plan.download_gb) : plan.download_gb.toFixed(1)
  return t('安装推理引擎（约 {0} 分钟、占 {1} GB）', plan.minutes, gb)
}

export function modelLinkText(link: SshModelLink): string {
  if (link.state === 'linking') {
    if (link.text) return link.text
    const name = (link.name || '').trim()
    return name ? t('正在接上模型（{0}）…', name) : t('正在接上模型…')
  }
  return ''
}

export function candidateTitle(c: SshCandidate): string {
  return [c.name, c.host].filter(Boolean).join(' · ') || c.base_url
}

// ---- 桥消息 ----

/** password 和 model_link 按原生壳支持情况调用，旧版 Mac 用 start / model_test。 */
export const SSH_MESSAGE_TYPES = {
  status: 'ownmachine.ssh.status',
  start: 'ownmachine.ssh.start',
  cancel: 'ownmachine.ssh.cancel',
  retry: 'ownmachine.ssh.retry',
  trustHostKey: 'ownmachine.ssh.trust_host_key',
  enginePlan: 'ownmachine.ssh.engine_plan',
  engineInstall: 'ownmachine.ssh.engine_install',
  engineCancel: 'ownmachine.ssh.engine_cancel',
  engineStart: 'ownmachine.ssh.engine_start',
  engineSkip: 'ownmachine.ssh.engine_skip',
  modelTest: 'ownmachine.ssh.model_test',
  finish: 'ownmachine.ssh.finish',
  forgetPending: 'ownmachine.ssh.forget_pending',
  password: 'ownmachine.ssh.password',
  modelLink: 'ownmachine.ssh.model_link',
} as const

type SshMessageType = NativeMessage['type']
export type SshReply<T = Record<string, unknown>> = BridgeEnvelope<T>

export interface SshActionResult { status?: SshStatus; reply: SshReply<any> }

function sanitizeActionError(reply: { ok: false; error: { code: string; message?: string } }): { ok: false; error: { code: string; message?: string } } {
  return {
    ok: false,
    error: {
      code: normalizeSshErrorCode(reply.error.code),
      ...(reply.error.message ? { message: redactSecrets(reply.error.message) } : {}),
    },
  }
}

async function sshCall<T = Record<string, unknown>>(type: SshMessageType, payload: object = {}, timeoutMs?: number): Promise<SshReply<T>> {
  const r = await nativeCallEnvelope<T>({ ...payload, type } as NativeMessage, timeoutMs ? { timeoutMs } : {})
  return r.ok ? r : sanitizeActionError(r)
}

function statusFromReply(r: Record<string, unknown>): SshStatus | null {
  if (rec(r.status)) return normalizeSshStatus(r.status)
  // 引擎安装和取消返回的 step 是阶段名，只有数字步骤才是 SSH 进度。
  if (r.phase != null || typeof r.step === 'number' || r.progress != null || r.engine_states != null || r.model_link != null) return normalizeSshStatus(r)
  return null
}

function errorFromReply(r: { ok: false; error: { code: string; message?: string } }): { ok: false; error: { code: string; message?: string }; status?: SshStatus } {
  const status = statusFromReply(r as Record<string, unknown>) ?? undefined
  return { ...sanitizeActionError(r), ...(status ? { status } : {}) }
}

/** 原生壳不认识的可选兼容消息（Mac WebView default / Android ShellBridge）→ 回落 */
function isUnsupportedError(r: { ok: false; error: { code: string } }): boolean {
  const c = normalizeSshErrorCode(r.error.code)
  return c === 'unsupported' || c === 'not_supported' || c === 'unknown' || c === 'bad_request'
    || c === 'bridge_rejected' || c === 'bridge_unavailable' || c === 'protocol_mismatch'
}

/** 老版 WebView 对未登记的消息直接 reject。其他拒绝和超时不能重发为模型测试。 */
function missingModelLink(error: { code: string; message?: string }): boolean {
  const code = normalizeSshErrorCode(error.code)
  return code === 'unsupported' || code === 'not_supported' || code === 'unknown_method'
    || (code === 'bridge_rejected' && /^(未知消息|Unknown message)$/i.test(error.message ?? ''))
}

/** 可选消息及需要读取失败检查明细的模型操作。 */
async function rawSshCall<T = Record<string, unknown>>(type: string, payload: Record<string, unknown>, timeoutMs = 12000): Promise<SshReply<T>> {
  const h = (typeof window !== 'undefined' ? (window as any).webkit?.messageHandlers?.pam : undefined) as { postMessage(m: unknown): unknown } | undefined
  if (!h || !shellAccepts('ownmachine.ssh.start')) return { ok: false, error: { code: 'unsupported' } }
  const modelFailure = type === SSH_MESSAGE_TYPES.modelLink ? 'model_link_failed'
    : type === SSH_MESSAGE_TYPES.modelTest ? 'model_test_failed' : null
  let timer: ReturnType<typeof setTimeout> | undefined
  try {
    const call = Promise.resolve(h.postMessage({ ...payload, type }))
    const reply = await Promise.race([
      call,
      new Promise<null>((resolve) => { timer = setTimeout(() => resolve(null), timeoutMs) }),
    ])
    if (reply === true) return { ok: true } as BridgeEnvelope<T>
    const r = rec(reply)
    if (r) {
      if (r.ok === true) return r as BridgeEnvelope<T>
      if (r.ok === false && modelFailure) {
        const e = rec(r.error)
        const code = txt(e?.code) || txt(r.code) || txt(r.error)
        if (!missingModelLink({ code, message: txt(e?.message) })) {
          const message = normalizeModelTestResult(r).error
          return { ...r, ok: false, error: { code: modelFailure, message } }
        }
      }
      if (r.ok === false && rec(r.error)) {
        const e = rec(r.error)!
        return { ok: false, error: { code: txt(e.code, 'unknown'), ...(typeof e.message === 'string' ? { message: e.message } : {}), ...(typeof e.raw === 'string' ? { raw: e.raw } : {}), ...(rec(e.data) ? { data: rec(e.data)! } : {}) } }
      }
      if (r.ok === false && typeof r.error === 'string') return { ok: false, error: { code: r.error } }
    }
    return { ok: false, error: { code: modelFailure ?? (reply == null ? 'unsupported' : 'bridge_rejected') } }
  } catch (e) {
    const error = { code: 'bridge_rejected', message: redactSecrets(e instanceof Error ? e.message : String(e)) }
    if (modelFailure && !missingModelLink(error)) return { ok: false, error: { code: modelFailure, message: modelReason(error.message) } }
    return { ok: false, error }
  } finally {
    if (timer) clearTimeout(timer)
  }
}

// ---- 动作 ----

export async function sshStatus(): Promise<{ ok: true; status: SshStatus } | { ok: false; error: { code: string; message?: string } }> {
  const r = await sshCall(SSH_MESSAGE_TYPES.status, {}, 10000)
  if (!r.ok) return sanitizeActionError(r)
  return { ok: true, status: normalizeSshStatus(r) }
}

export async function sshStart(form: SshForm): Promise<{ ok: true; status: SshStatus } | { ok: false; error: { code: string; message?: string }; status?: SshStatus }> {
  const payload = buildStartPayload(form)
  if (!payload) return { ok: false, error: { code: 'bad_input', message: '' } }
  const r = await sshCall(SSH_MESSAGE_TYPES.start, payload, 15000)
  if (!r.ok) return errorFromReply(r)
  return { ok: true, status: statusFromReply(r) ?? normalizeSshStatus({ phase: 'installing', step: 0, state: 'running', engine_states: {}, model_link: { state: 'idle' }, engine_install: { state: 'idle' } }) }
}

export async function sshCancel(scope: 'install' | 'engine' = 'install'): Promise<{ ok: true; status?: SshStatus } | { ok: false; error: { code: string; message?: string } }> {
  const r = await sshCall(SSH_MESSAGE_TYPES.cancel, { scope }, 15000)
  if (!r.ok) return sanitizeActionError(r)
  const status = statusFromReply(r) ?? undefined
  return { ok: true, ...(status ? { status } : {}) }
}

export async function sshRetry(): Promise<{ ok: true; status?: SshStatus } | { ok: false; error: { code: string; message?: string }; status?: SshStatus }> {
  const r = await sshCall(SSH_MESSAGE_TYPES.retry, {}, 15000)
  if (!r.ok) return errorFromReply(r)
  const status = statusFromReply(r) ?? undefined
  return { ok: true, ...(status ? { status } : {}) }
}

export async function sshTrustHostKey(): Promise<{ ok: true; status?: SshStatus } | { ok: false; error: { code: string; message?: string }; status?: SshStatus }> {
  const r = await sshCall(SSH_MESSAGE_TYPES.trustHostKey, {}, 15000)
  if (!r.ok) return errorFromReply(r)
  const status = statusFromReply(r) ?? undefined
  return { ok: true, ...(status ? { status } : {}) }
}

export async function sshForgetPending(): Promise<{ ok: true; status?: SshStatus } | { ok: false; error: { code: string; message?: string }; status?: SshStatus }> {
  const r = await sshCall(SSH_MESSAGE_TYPES.forgetPending, {}, 10000)
  if (!r.ok) return errorFromReply(r)
  const status = statusFromReply(r) ?? undefined
  return { ok: true, ...(status ? { status } : {}) }
}

export async function sshEnginePlan(): Promise<{ ok: true; plan: SshEnginePlan | null; status?: SshStatus } | { ok: false; error: { code: string; message?: string }; status?: SshStatus }> {
  const r = await sshCall(SSH_MESSAGE_TYPES.enginePlan, {}, 60000)
  if (!r.ok) return errorFromReply(r)
  const status = statusFromReply(r) ?? undefined
  return { ok: true, plan: normalizeEnginePlan(r.plan ?? r), ...(status ? { status } : {}) }
}

export async function sshEngineInstall(): Promise<{ ok: true; status?: SshStatus } | { ok: false; error: { code: string; message?: string }; status?: SshStatus }> {
  const r = await sshCall(SSH_MESSAGE_TYPES.engineInstall, {}, 70000)
  if (!r.ok) return errorFromReply(r)
  const status = statusFromReply(r) ?? undefined
  return { ok: true, ...(status ? { status } : {}) }
}

export async function sshEngineCancel(): Promise<{ ok: true; status?: SshStatus } | { ok: false; error: { code: string; message?: string }; status?: SshStatus }> {
  const r = await sshCall(SSH_MESSAGE_TYPES.engineCancel, {}, 35000)
  if (!r.ok) return errorFromReply(r)
  const status = statusFromReply(r) ?? undefined
  return { ok: true, ...(status ? { status } : {}) }
}

export async function sshEngineStart(key: string): Promise<{ ok: true; status?: SshStatus } | { ok: false; error: { code: string; message?: string }; status?: SshStatus }> {
  const r = await sshCall(SSH_MESSAGE_TYPES.engineStart, { key }, 40000)
  if (!r.ok) return errorFromReply(r)
  const status = statusFromReply(r) ?? undefined
  return { ok: true, ...(status ? { status } : {}) }
}

export async function sshEngineSkip(key: string): Promise<{ ok: true; status?: SshStatus } | { ok: false; error: { code: string; message?: string }; status?: SshStatus }> {
  const r = await sshCall(SSH_MESSAGE_TYPES.engineSkip, { key }, 10000)
  if (!r.ok) return errorFromReply(r)
  const status = statusFromReply(r) ?? undefined
  return { ok: true, ...(status ? { status } : {}) }
}

function normalizeModelTestResult(raw: unknown): SshModelTestResult {
  const r = rec(raw) ?? {}
  const result = rec(r.result)
  const test = rec(result?.test) ?? rec(r.test)
  const checks: SshModelTestCheck[] = []
  for (const c of [...arrOf(result?.checks), ...arrOf(r.checks), ...arrOf(test?.checks)]) {
    const x = rec(c)
    if (!x) continue
    const name = txt(x.name) || txt(x.id)
    // 旧 Mac 仅传本地化检查名，未带 required 和 state。
    const required = boolOf(x.required) ?? !/^(vision|json_schema|图片识别|结构化回复|Image recognition|Structured reply)$/i.test(txt(x.id) || name)
    const detail = [x.detail, x.error, x.reason].map(modelReason).find((s) => s && !/^(未通过|未执行|Failed|Skipped)$/i.test(s))
    const check = {
      name, ok: x.ok === true, required, skipped: x.state === 'skipped',
      ...(x.ms != null ? { ms: numOf(x.ms) } : {}),
      ...(detail ? { detail } : {}),
    }
    // Mac 会把同一份检查同时放在 result 和最外层。
    if (!checks.some((prev) => prev.name === name && prev.detail === check.detail && prev.ok === check.ok
      && prev.required === required && prev.skipped === check.skipped)) checks.push(check)
  }
  const inner = result ?? r
  const ok = inner.ok !== false && r.passed !== false && (inner.ok === true || r.passed === true)
    && checks.every((c) => !c.required || c.ok)
  const failed = checks.filter((c) => !c.ok && !c.skipped)
  const primary = failed.find((c) => c.required && c.detail)
  const error = primary?.detail || [inner.error, r.error, rec(r.error)?.message, inner.reason, r.reason, test?.error, test?.reason]
    .map(modelReason).find((s) => s && !failed.some((c) => !c.required && c.detail === s))
  return { ok, checks, ...(!ok && error ? { error } : {}) }
}

export async function sshModelTest(key: string, model: string): Promise<{ ok: true; result: SshModelTestResult; status?: SshStatus } | { ok: false; error: { code: string; message?: string }; result?: SshModelTestResult; status?: SshStatus }> {
  const k = String(key ?? '').trim()
  const m = String(model ?? '').trim()
  const isUrl = /^https?:\/\//i.test(k)
  const r = await rawSshCall(SSH_MESSAGE_TYPES.modelTest, { key: k, ...(isUrl ? { url: k, base_url: k } : {}), model: m }, 300000)
  if (!r.ok) {
    const failure = errorFromReply(r)
    const result = normalizeModelTestResult(r)
    return result.checks.length ? { ...failure, result } : failure
  }
  const status = statusFromReply(r) ?? undefined
  const result = normalizeModelTestResult(r)
  return { ok: true, result, ...(status ? { status } : {}) }
}

export async function sshFinish(): Promise<{ ok: true } | { ok: false; error: { code: string; message?: string } }> {
  const r = await sshCall(SSH_MESSAGE_TYPES.finish, {}, 15000)
  return r.ok ? { ok: true } : sanitizeActionError(r)
}

/** 密码挑战（原生 code 可能是 needPassword / need_password）：优先走 ownmachine.ssh.password；
 *  当前原生实现没这条消息时回落到 ownmachine.ssh.start（带原表单 + 新密码）。 */
export async function sshSubmitPassword(form: SshForm, password: string): Promise<{ ok: true; status: SshStatus } | { ok: false; error: { code: string; message?: string }; status?: SshStatus }> {
  if (!password || /[\r\n]/.test(password)) return { ok: false, error: { code: 'bad_input' } }
  const opt = await rawSshCall(SSH_MESSAGE_TYPES.password, { password }, 15000)
  if (opt.ok) return { ok: true, status: statusFromReply(opt) ?? normalizeSshStatus({ phase: 'installing', step: 0, state: 'running', engine_states: {}, model_link: { state: 'idle' }, engine_install: { state: 'idle' } }) }
  if (!isUnsupportedError(opt)) return errorFromReply(opt)
  return sshStart({ ...form, auth: 'password', password })
}

export interface SshModelLinkResult {
  status?: SshStatus
  result?: SshModelTestResult
  /** 旧壳没有 model_link 消息 */
  fallback?: boolean
}

/** 跳过引擎安装，仍留在向导内核对可用来源。旧壳和其他平台沿用直接打开设置的入口。 */
export async function sshContinueWithoutModel() {
  if (!isMacShell()) return null
  const r = await rawSshCall(SSH_MESSAGE_TYPES.modelLink, { skip: true })
  if (!r.ok) return missingModelLink(r.error) ? null : errorFromReply(r)
  const status = statusFromReply(r)
  return status ? { ok: true as const, status } : { ok: false as const, error: { code: 'model_link_failed' } }
}

/** 接上模型：优先 ownmachine.ssh.model_link（指定候选或让 Core 自动找）；
 *  旧 Mac 指定候选回落 model_test，没有候选则核对状态并给出设置入口。 */
export async function sshModelLink(candidate?: SshCandidate | null, fallbackEngine?: SshCandidate | null): Promise<{ ok: true } & SshModelLinkResult | { ok: false; error: { code: string; message?: string }; status?: SshStatus; result?: SshModelTestResult }> {
  const payload: Record<string, unknown> = candidate
    ? { name: candidate.name, host: candidate.host, base_url: candidate.base_url, model: candidate.model }
    : {}
  const opt = await rawSshCall(SSH_MESSAGE_TYPES.modelLink, payload, 120000)
  if (opt.ok) {
    const status = statusFromReply(opt) ?? undefined
    return { ok: true, ...(status ? { status } : {}) }
  }
  // Android 的 model_test 不保存来源，不能把测试成功当作已接入。
  if (isAndroidShell() || !missingModelLink(opt.error)) return errorFromReply(opt)
  const target = candidate ?? fallbackEngine ?? null
  if (target && target.base_url) {
    const r = await sshModelTest(target.base_url, target.model)
    if (!r.ok) return r
    if (!r.result.ok) return { ok: false, error: { code: 'model_test_failed', message: r.result.error }, result: r.result, ...(r.status ? { status: r.status } : {}) }
    return { ok: true, result: r.result, fallback: true, ...(r.status ? { status: r.status } : {}) }
  }
  const st = await sshStatus()
  if (!st.ok) return st
  if (st.status.modelLink.state === 'idle' && !(st.status.phase === 'ready' && st.status.modelReady === true)) {
    st.status.modelLink = { state: 'failed', reason: t('请到 设置 › 模型 里添加模型来源') }
  }
  return { ok: true, status: st.status, fallback: true }
}

/** 订阅原生 onOwnMachine 推送（ownmachine.ssh.event）；返回退订函数 */
export function subscribeOwnMachineSsh(fn: (event: unknown) => void): () => void {
  return subscribeNativeTransportPush({ ownMachine: (e) => fn(e) })
}
