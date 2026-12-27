// 年报计量由本机 Python worker 解析后匿名聚合；会话正文并行走 Core 的 agents.ingest.plan/diff/push，由 Core 复用现有 parser 入库。
// worker 走 stdin/stdout JSONL，stderr 不进 RPC；aggregate payload 只保留契约字段，正文 / 路径 / cwd / 标题 / 工具 / 原始 id 都不进统计。
// 运行时不联网安装、不解压种子、不起完整 Core：只认包内 uv.lock 匹配的 <runtime>/envs/<lock_hash>/python；
// 找不到就报 runtime_missing / local_parser_unavailable；transcript 同步独立运行，不依赖年报 worker。
import { spawn } from 'node:child_process'
import type { ChildProcess } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import { readFileSync, statSync } from 'node:fs'
import * as path from 'node:path'
import { defaultRuntimeDir, lockDigest, paths, type CoreLayout } from './local-core'
import { runTranscriptRound, type Plan as TranscriptPlan } from './agent-ingest-remote'

export const WORKER_PROTOCOL_VERSION = 1
export const WORKER_MODULE = 'pam.agent_ingest.local_worker'
export const WORKER_TIMEOUT_MS = 120_000
export const MAX_AGGREGATE_SESSIONS = 500
export const MAX_AGGREGATE_REQUEST_BYTES = 4 * 1024 * 1024
export const RUNTIME_MISSING = 'runtime_missing'
export const LOCAL_PARSER_UNAVAILABLE = 'local_parser_unavailable'

export type Call = (method: string, params: Record<string, unknown>) => Promise<any>
export type Platform = 'windows' | 'linux'

const DIMS = ['input', 'cached_input', 'cache_write', 'output'] as const
type Dim = (typeof DIMS)[number]
type UsageDim = Dim | 'reasoning'

const MAX_TOKENS = 2 ** 53 - 1
const MAX_STRING = 256
const MAX_MODEL = 128
const MAX_TIER = 64
const MAX_SLICES = 1000
const MAX_TURNS = 10_000_000
const SAFE_TOKEN = /^[A-Za-z0-9._:-]{1,128}$/

export type WorkerUsage = Record<UsageDim, number>
export type WorkerEvidence = { reported: string[]; derived: string[]; conflicts: string[] }
export type WorkerSlice = {
  replay_key?: string
  model: string
  service_tier: string
  long_context: boolean
  usage: WorkerUsage
  evidence: WorkerEvidence
}
export type WorkerSession = {
  session_key: string
  source: string
  started_at: number
  ended_at: number
  human: boolean
  turns: number
  model: string
  slices: WorkerSlice[]
  estimated?: boolean
  usage_missing?: number
}
export type WorkerCoverage = {
  status?: string
  source?: string
  sources: string[]
  files?: number
  sessions?: number
  skipped?: number
  errors?: number
  started_at?: number
  finished_at?: number
  reason?: string
}
export type WorkerResult = {
  year: number
  timezone: string
  parser_version: string
  coverage: WorkerCoverage
  sessions: WorkerSession[]
}
export type WorkerRequest = {
  op: 'scan'
  protocol_version: 1
  identity_secret: string
  home: string
  year: number
  timezone: string
  sources?: string[]
  blocked?: string[]
  parser_version?: string
}

export type IngestStatus = { status: string; state: string; reason?: string }

export type RuntimeSelection = {
  python: string
  runtime: string
  coreSrc: string
  diarySrc: string
  platform: NodeJS.Platform
  source: 'selector' | 'layout'
  lockHash?: string
}
export type RuntimeSelectorContext = {
  layout?: CoreLayout
  env: Record<string, string | undefined>
  platform: NodeJS.Platform
  coreSrc: string
  diarySrc: string
}
export type RuntimeSelectorResult = string | {
  python?: string
  runtime?: string
  coreSrc?: string
  diarySrc?: string
} | null | undefined
export type RuntimeSelector = (ctx: RuntimeSelectorContext) => RuntimeSelectorResult | Promise<RuntimeSelectorResult>

export type SpawnFn = (command: string, args: readonly string[], options: {
  env?: NodeJS.ProcessEnv
  stdio?: Array<'pipe' | 'ignore' | 'inherit'>
  windowsHide?: boolean
  cwd?: string
}) => ChildProcess

export type LocalWorkerOptions = {
  python: string
  request: WorkerRequest
  coreSrc: string
  diarySrc: string
  env?: Record<string, string | undefined>
  cwd?: string
  platform?: NodeJS.Platform
  timeoutMs?: number
  signal?: AbortSignal
  spawnImpl?: SpawnFn
}

export type Deps = {
  call: Call
  deviceId: string
  home: string
  env: Record<string, string | undefined>
  platform?: Platform
  nodePlatform?: NodeJS.Platform
  sleep?: (ms: number) => Promise<void>
  signal?: AbortSignal
  log?: (msg: string) => void
  onStatus?: (status: IngestStatus) => void
  layout?: CoreLayout
  runtime?: string
  runtimeDir?: string
  coreSrc?: string
  diarySrc?: string
  runtimeSelector?: RuntimeSelector
  spawnImpl?: SpawnFn
  timeoutMs?: number
  timezone?: string
  year?: number
  now?: () => number
  generation?: string | (() => string)
}

export type RoundResult = {
  on: boolean
  reason?: string
  status?: string
  state?: string
  added: number
  pushed: number
  yielded: boolean
  more: boolean
  generation?: string
  sessions?: number
  batches?: number
  sources?: string[]
  runtimeMissing?: boolean
}

const isRecord = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v)
const platformJoin = (platform: NodeJS.Platform, ...parts: string[]): string =>
  (platform === 'win32' ? path.win32 : path.posix).join(...parts)
const platformDelimiter = (platform: NodeJS.Platform): string => (platform === 'win32' ? ';' : ':')

/** 当前时区里的年份：plan 没给 year 时用它；坏时区退回本机时间 */
export function yearInTimezone(nowMs: number, timezone: string): number {
  try {
    const parts = new Intl.DateTimeFormat('en-US', { timeZone: timezone, year: 'numeric' }).formatToParts(new Date(nowMs))
    const year = Number(parts.find((p) => p.type === 'year')?.value)
    if (Number.isInteger(year) && year >= 1970 && year <= 9999) return year
  } catch { /* 非法时区交给 worker 报错，这里只做默认年 */ }
  return new Date(nowMs).getFullYear()
}

/** 包内 Core 源码位置：worker 的 PYTHONPATH 只指向这两份，不把用户环境里的包混进来 */
export function runtimeBundleSources(layout: CoreLayout): { coreSrc: string; diarySrc: string } {
  return {
    coreSrc: platformJoin(layout.platform, layout.runtime, 'core', 'src'),
    diarySrc: platformJoin(layout.platform, layout.runtime, 'diary', 'src'),
  }
}

/** 这一版锁文件对应的环境解释器路径（Windows 是 Scripts/python.exe，POSIX 是 bin/python） */
export function workerPythonPath(layout: CoreLayout, lockHash: string): string {
  const p = paths(layout)
  const sub = layout.platform === 'win32' ? 'Scripts' : 'bin'
  const exe = layout.platform === 'win32' ? 'python.exe' : 'python'
  return platformJoin(layout.platform, p.envs, lockHash, sub, exe)
}

/** 只选和包内 uv.lock 哈希匹配且 .ready 已落盘的 envs/<lock_hash>；没有就是 null（不碰种子、不装、不找旧版） */
export function selectWorkerPython(layout: CoreLayout, lockHash?: string): string | null {
  const p = paths(layout)
  let hash = lockHash
  if (!hash) {
    try { hash = lockDigest(readFileSync(p.lock)) } catch { return null }
  }
  if (!hash || !/^[0-9a-f]{4,64}$/i.test(hash)) return null
  const dir = platformJoin(layout.platform, p.envs, hash)
  const python = workerPythonPath(layout, hash)
  try {
    if (!statSync(platformJoin(layout.platform, dir, '.ready')).isFile()) return null
    if (!statSync(python).isFile()) return null
  } catch { return null }
  return python
}

/** 解析本机 worker 运行时：测试 / 宿主可注入 selector；否则只查 matching lock_hash 环境 */
export async function resolveWorkerRuntime(o: {
  layout?: CoreLayout
  runtimeSelector?: RuntimeSelector
  env?: Record<string, string | undefined>
  platform?: NodeJS.Platform
  coreSrc?: string
  diarySrc?: string
  runtime?: string
}): Promise<RuntimeSelection | null> {
  const env = o.env ?? process.env
  const platform = o.platform ?? o.layout?.platform ?? process.platform
  const fromLayout = o.layout ? runtimeBundleSources(o.layout) : { coreSrc: '', diarySrc: '' }
  const baseCore = o.coreSrc ?? fromLayout.coreSrc
  const baseDiary = o.diarySrc ?? fromLayout.diarySrc
  const runtime = o.runtime ?? o.layout?.runtime ?? ''
  if (o.runtimeSelector) {
    let picked: RuntimeSelectorResult
    try {
      picked = await o.runtimeSelector({ layout: o.layout, env, platform, coreSrc: baseCore, diarySrc: baseDiary })
    } catch { return null }
    if (!picked) return null
    if (typeof picked === 'string') {
      const python = picked.trim()
      if (!python) return null
      return { python, runtime, coreSrc: baseCore, diarySrc: baseDiary, platform, source: 'selector' }
    }
    const python = typeof picked.python === 'string' ? picked.python.trim() : ''
    if (!python) return null
    return {
      python,
      runtime: typeof picked.runtime === 'string' && picked.runtime ? picked.runtime : runtime,
      coreSrc: typeof picked.coreSrc === 'string' && picked.coreSrc ? picked.coreSrc : baseCore,
      diarySrc: typeof picked.diarySrc === 'string' && picked.diarySrc ? picked.diarySrc : baseDiary,
      platform,
      source: 'selector',
    }
  }
  if (!o.layout) return null
  const python = selectWorkerPython(o.layout)
  if (!python) return null
  return {
    python,
    runtime: o.layout.runtime,
    coreSrc: baseCore,
    diarySrc: baseDiary,
    platform: o.layout.platform,
    source: 'layout',
    lockHash: (() => {
      try { return lockDigest(readFileSync(paths(o.layout!).lock)) } catch { return undefined }
    })(),
  }
}

// ---------- 白名单清洗：只留下 CONTRACT 允许的字段，其余（含正文 / 路径 / 原始 id）全部丢弃 ----------
function resultError(message: string): Error {
  return new Error(`worker result invalid: ${message}`)
}
function textField(v: unknown, field: string, maxLen: number, allowEmpty = false): string {
  if (typeof v !== 'string') throw resultError(field)
  if (!allowEmpty && !v) throw resultError(field)
  if (v.length > maxLen) throw resultError(field)
  if ([...v].some((ch) => { const c = ch.charCodeAt(0); return c < 32 || c === 127 })) throw resultError(field)
  return v
}
function tokenField(v: unknown, field: string, maxLen = 128): string {
  const s = textField(v, field, maxLen)
  if (!SAFE_TOKEN.test(s)) throw resultError(field)
  return s
}
function numberField(v: unknown, field: string): number {
  if (typeof v !== 'number' || !Number.isFinite(v) || v < 0) throw resultError(field)
  return v
}
function tokenNumber(v: unknown, field: string): number {
  if (typeof v !== 'number' || !Number.isInteger(v) || v < 0 || v > MAX_TOKENS) throw resultError(field)
  return v
}
function intField(v: unknown, field: string, max: number): number {
  if (typeof v !== 'number' || !Number.isInteger(v) || v < 0 || v > max) throw resultError(field)
  return v
}
function boolField(v: unknown, field: string): boolean {
  if (typeof v !== 'boolean') throw resultError(field)
  return v
}
function dimList(v: unknown, field: string): string[] {
  if (v === undefined) return []
  if (!Array.isArray(v)) throw resultError(field)
  const out: string[] = []
  for (const item of v) {
    if (typeof item !== 'string' || !(DIMS as readonly string[]).includes(item)) continue
    if (!out.includes(item)) out.push(item)
  }
  return out
}

export function sanitizeCoverage(raw: unknown): WorkerCoverage {
  if (!isRecord(raw)) throw resultError('coverage')
  const out: WorkerCoverage = { sources: [] }
  if (raw.status !== undefined) out.status = textField(raw.status, 'coverage.status', MAX_STRING)
  if (raw.source !== undefined) out.source = textField(raw.source, 'coverage.source', MAX_STRING)
  if (Array.isArray(raw.sources)) {
    for (const item of raw.sources) {
      if (typeof item !== 'string' || !item || out.sources.includes(item)) continue
      out.sources.push(item)
    }
  }
  for (const key of ['files', 'sessions', 'skipped', 'errors'] as const) {
    if (raw[key] !== undefined) out[key] = tokenNumber(raw[key], `coverage.${key}`)
  }
  for (const key of ['started_at', 'finished_at'] as const) {
    if (raw[key] !== undefined) out[key] = numberField(raw[key], `coverage.${key}`)
  }
  if (raw.reason !== undefined) out.reason = textField(raw.reason, 'coverage.reason', 500, true)
  if (out.status === undefined) out.status = 'complete'
  return out
}

function sanitizeUsage(raw: unknown): WorkerUsage {
  if (!isRecord(raw)) throw resultError('slice.usage')
  const out = {} as WorkerUsage
  for (const dim of DIMS) out[dim] = tokenNumber(raw[dim], `slice.usage.${dim}`)
  if (raw.reasoning !== undefined) out.reasoning = tokenNumber(raw.reasoning, 'slice.usage.reasoning')
  else out.reasoning = 0
  return out
}

function sanitizeEvidence(raw: unknown): WorkerEvidence {
  if (!isRecord(raw)) throw resultError('slice.evidence')
  return {
    reported: dimList(raw.reported, 'slice.evidence.reported'),
    derived: dimList(raw.derived, 'slice.evidence.derived'),
    conflicts: dimList(raw.conflicts, 'slice.evidence.conflicts'),
  }
}

export function sanitizeSlice(raw: unknown): WorkerSlice {
  if (!isRecord(raw)) throw resultError('slice')
  const out: WorkerSlice = {
    model: textField(raw.model ?? '', 'slice.model', MAX_MODEL, true),
    service_tier: textField(raw.service_tier ?? '', 'slice.service_tier', MAX_TIER, true),
    long_context: boolField(raw.long_context, 'slice.long_context'),
    usage: sanitizeUsage(raw.usage),
    evidence: sanitizeEvidence(raw.evidence),
  }
  if (raw.replay_key !== undefined && raw.replay_key !== '') {
    return { replay_key: tokenField(raw.replay_key, 'slice.replay_key'), ...out }
  }
  return out
}

export function sanitizeSession(raw: unknown): WorkerSession {
  if (!isRecord(raw)) throw resultError('session')
  if (!Array.isArray(raw.slices) || raw.slices.length > MAX_SLICES) throw resultError('session.slices')
  const out: WorkerSession = {
    session_key: tokenField(raw.session_key, 'session.session_key'),
    source: textField(raw.source, 'session.source', MAX_STRING),
    started_at: numberField(raw.started_at, 'session.started_at'),
    ended_at: numberField(raw.ended_at, 'session.ended_at'),
    human: boolField(raw.human, 'session.human'),
    turns: intField(raw.turns, 'session.turns', MAX_TURNS),
    model: textField(raw.model ?? '', 'session.model', MAX_MODEL, true),
    slices: raw.slices.map((item) => sanitizeSlice(item)),
  }
  if (out.ended_at < out.started_at) throw resultError('session.ended_at')
  if (raw.estimated !== undefined) out.estimated = boolField(raw.estimated, 'session.estimated')
  if (raw.usage_missing !== undefined) out.usage_missing = intField(raw.usage_missing, 'session.usage_missing', MAX_TURNS)
  return out
}

export function sanitizeWorkerResult(raw: unknown, fallback: { year?: number; timezone?: string; parser_version?: string } = {}): WorkerResult {
  if (!isRecord(raw)) throw resultError('result')
  const yearRaw = raw.year ?? fallback.year
  if (typeof yearRaw !== 'number' || !Number.isInteger(yearRaw) || yearRaw < 1970 || yearRaw > 9999) throw resultError('year')
  const timezone = textField(raw.timezone ?? fallback.timezone, 'timezone', 128)
  const parserVersion = textField(raw.parser_version ?? fallback.parser_version, 'parser_version', MAX_TIER)
  const coverage = sanitizeCoverage(raw.coverage)
  if (!Array.isArray(raw.sessions) || raw.sessions.length > MAX_AGGREGATE_SESSIONS) throw resultError('sessions')
  return {
    year: yearRaw,
    timezone,
    parser_version: parserVersion,
    coverage,
    sessions: raw.sessions.map((item) => sanitizeSession(item)),
  }
}

function parseWorkerResponse(raw: unknown, fallback: { year?: number; timezone?: string; parser_version?: string }): WorkerResult {
  if (!isRecord(raw)) throw new Error('worker response must be object')
  if (raw.protocol_version !== WORKER_PROTOCOL_VERSION) throw new Error('worker protocol_version mismatch')
  if (raw.ok !== true) {
    const err = isRecord(raw.error) ? raw.error : {}
    const code = typeof err.code === 'string' && err.code ? err.code.slice(0, 64) : 'worker_error'
    const e = new Error(`worker rejected request: ${code}`) as Error & { code?: string }
    e.code = code
    throw e
  }
  if (raw.op !== 'scan') throw new Error('worker op mismatch')
  return sanitizeWorkerResult(raw.result, fallback)
}

// ---------- 主进程 spawn 本机 worker：stdin 一条 JSON，stdout 逐行 JSONL；stderr 不进入 RPC ----------
export async function runLocalWorker(o: LocalWorkerOptions): Promise<WorkerResult> {
  const platform = o.platform ?? process.platform
  const timeoutMs = Number.isFinite(o.timeoutMs) && (o.timeoutMs as number) > 0 ? (o.timeoutMs as number) : WORKER_TIMEOUT_MS
  const abortError = (): Error & { name: string } => {
    const e = new Error('worker aborted') as Error & { name: string }
    e.name = 'AbortError'
    return e
  }
  if (o.signal?.aborted) throw abortError()
  if (!o.python || !o.python.trim()) {
    const e = new Error('worker python missing') as Error & { code?: string; reason?: string }
    e.code = RUNTIME_MISSING
    e.reason = LOCAL_PARSER_UNAVAILABLE
    throw e
  }
  const env: Record<string, string> = {}
  for (const [key, value] of Object.entries({ ...process.env, ...(o.env ?? {}) })) {
    if (typeof value === 'string') env[key] = value
  }
  env.PYTHONPATH = `${o.coreSrc}${platformDelimiter(platform)}${o.diarySrc}`
  env.PYTHONUTF8 = '1'
  env.PYTHONIOENCODING = 'utf-8'
  env.PYTHONDONTWRITEBYTECODE = '1'
  if (!env.PYTHONNOUSERSITE) env.PYTHONNOUSERSITE = '1'
  const spawnFn = (o.spawnImpl ?? spawn) as unknown as SpawnFn
  const child = spawnFn(o.python, ['-m', WORKER_MODULE], {
    stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true, env, cwd: o.cwd,
  })
  const fallback = { year: o.request.year, timezone: o.request.timezone, parser_version: o.request.parser_version }
  return await new Promise<WorkerResult>((resolve, reject) => {
    let settled = false
    let closed = false
    let termination: Error | null = null
    let timer: NodeJS.Timeout | undefined
    let lineBuf = ''
    let responseRaw: unknown
    let parseError: Error | null = null
    const cleanup = (): void => {
      if (timer) { clearTimeout(timer); timer = undefined }
      o.signal?.removeEventListener('abort', onAbort)
    }
    const finish = (fn: () => void): void => {
      if (settled) return
      settled = true
      cleanup()
      fn()
    }
    const fail = (err: Error): void => finish(() => reject(err))
    const onAbort = (): void => stopNow(abortError())
    function stopNow(reason: Error): void {
      if (termination || settled) return
      termination = reason
      try { child.kill('SIGKILL') } catch { /* 已经退出 */ }
      if (closed) fail(reason)
    }
    timer = setTimeout(() => stopNow(new Error('worker timeout')), timeoutMs)
    if (o.signal) {
      if (o.signal.aborted) stopNow(abortError())
      else o.signal.addEventListener('abort', onAbort, { once: true })
    }
    const handleLine = (line: string): void => {
      const text = line.replace(/\r$/, '')
      if (!text.trim()) return
      if (parseError) return
      try {
        const parsed: unknown = JSON.parse(text)
        if (responseRaw === undefined) responseRaw = parsed
      } catch {
        parseError = new Error('worker stdout line is not JSON')
      }
    }
    child.once('error', (err: Error) => {
      const code = (err as NodeJS.ErrnoException).code
      const e = new Error(code === 'ENOENT' ? 'worker python not found' : 'worker spawn failed') as Error & { code?: string; reason?: string }
      if (code === 'ENOENT') {
        e.code = RUNTIME_MISSING
        e.reason = LOCAL_PARSER_UNAVAILABLE
      }
      if (termination) fail(termination)
      else {
        termination = e
        try { child.kill('SIGKILL') } catch { /* 没起来 */ }
        fail(e)
      }
    })
    child.stdout?.setEncoding('utf8')
    child.stdout?.on('data', (chunk: string) => {
      lineBuf += chunk
      let nl = lineBuf.indexOf('\n')
      while (nl >= 0) {
        const line = lineBuf.slice(0, nl)
        lineBuf = lineBuf.slice(nl + 1)
        handleLine(line)
        nl = lineBuf.indexOf('\n')
      }
    })
    child.stderr?.resume()
    child.stdin?.on('error', () => { /* 子进程提前退出：错误由 close / error 处理 */ })
    try { child.stdin?.end(JSON.stringify(o.request) + '\n') } catch { /* ignore */ }
    child.once('close', (code: number | null) => {
      closed = true
      handleLine(lineBuf)
      lineBuf = ''
      if (settled) return
      if (termination) { fail(termination); return }
      if (parseError) { fail(parseError); return }
      if (responseRaw === undefined) { fail(new Error(`worker produced no response (exit ${code ?? 'null'})`)); return }
      if (code !== 0 && code !== null) {
        try {
          parseWorkerResponse(responseRaw, fallback)
        } catch (e) {
          fail(e as Error)
          return
        }
        fail(new Error(`worker exited ${code}`))
        return
      }
      try {
        const result = parseWorkerResponse(responseRaw, fallback)
        finish(() => resolve(result))
      } catch (e) {
        fail(e as Error)
      }
    })
  })
}

// ---------- 聚合 payload：按来源分批，多批同 generation，只有最后一批 complete ----------
export function buildAggregatePayloads(o: {
  deviceId: string
  result: WorkerResult
  generation: string
  maxSessions?: number
  maxBytes?: number
}): Record<string, unknown>[] {
  const maxSessions = Math.max(1, Math.min(MAX_AGGREGATE_SESSIONS, Math.trunc(o.maxSessions ?? MAX_AGGREGATE_SESSIONS)))
  const maxBytes = Math.max(1024, Math.trunc(o.maxBytes ?? MAX_AGGREGATE_REQUEST_BYTES - 4096))
  const groups = new Map<string, WorkerSession[]>()
  for (const item of o.result.sessions) {
    const list = groups.get(item.source) ?? []
    list.push(item)
    groups.set(item.source, list)
  }
  const sources = [...groups.keys()].sort()
  const chunks: WorkerSession[][] = []
  if (!sources.length) chunks.push([])
  for (const source of sources) {
    let current: WorkerSession[] = []
    let bytes = 0
    for (const item of groups.get(source) ?? []) {
      const size = Buffer.byteLength(JSON.stringify(item), 'utf8') + 1
      if (current.length && (current.length >= maxSessions || bytes + size > maxBytes)) {
        chunks.push(current)
        current = []
        bytes = 0
      }
      current.push(item)
      bytes += size
      if (current.length >= maxSessions) {
        chunks.push(current)
        current = []
        bytes = 0
      }
    }
    if (current.length) chunks.push(current)
  }
  const base = o.result.coverage
  const finalStatus = typeof base.status === 'string' && base.status ? base.status : 'complete'
  return chunks.map((sessions, index) => {
    const last = index === chunks.length - 1
    const complete = last && finalStatus === 'complete'
    const coverage: Record<string, unknown> = { ...base, status: last ? finalStatus : 'partial' }
    if (!Array.isArray(coverage.sources)) coverage.sources = []
    return {
      device_id: o.deviceId,
      year: o.result.year,
      timezone: o.result.timezone,
      parser_version: o.result.parser_version,
      generation: o.generation,
      complete,
      coverage,
      sessions: sessions.map((item) => sanitizeSession(item)),
    }
  })
}

// ---------- 一轮真实流程 ----------
const pause = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms))
const statusOf = (status: string, state: string = status, reason?: string): IngestStatus =>
  reason ? { status, state, reason } : { status, state }

function enabledSources(plan: Record<string, unknown>): string[] | undefined {
  const fromList = (list: unknown): string[] | undefined => {
    if (!Array.isArray(list)) return undefined
    const ids: string[] = []
    for (const item of list) {
      if (typeof item === 'string') {
        if (item && !ids.includes(item)) ids.push(item)
      } else if (isRecord(item) && item.enabled !== false && typeof item.id === 'string' && item.id && !ids.includes(item.id)) {
        ids.push(item.id)
      }
    }
    return ids
  }
  const list = fromList(plan.sources)
  if (list !== undefined) return list
  for (const key of ['enabled_sources', 'sources_enabled'] as const) {
    const got = fromList(plan[key])
    if (got !== undefined) return got
  }
  if (isRecord(plan.source_enable)) {
    const ids = Object.entries(plan.source_enable).filter(([, on]) => on === true).map(([id]) => id)
    return ids
  }
  if (isRecord(plan.sourceEnable)) {
    return Object.entries(plan.sourceEnable).filter(([, on]) => on === true).map(([id]) => id)
  }
  return undefined
}

function blockedList(plan: Record<string, unknown>): string[] | undefined {
  if (!Array.isArray(plan.blocked)) return undefined
  const out: string[] = []
  for (const item of plan.blocked) {
    if (typeof item === 'string' && item && !out.includes(item)) out.push(item)
  }
  return out
}

function layoutForDeps(d: Deps, nodePlatform: NodeJS.Platform): CoreLayout | undefined {
  if (d.layout) return d.layout
  if (d.runtime) {
    return {
      runtime: d.runtime,
      home: d.home,
      platform: nodePlatform,
      runtimeDir: d.runtimeDir ?? defaultRuntimeDir(nodePlatform, d.env),
    }
  }
  return undefined
}

/** 一轮：plan 拿设备 secret / 来源开关 → 解析本机 matching runtime → worker scan → 按来源分批 aggregate */
export async function runRound(d: Deps): Promise<RoundResult> {
  const sleep = d.sleep ?? pause
  const nodePlatform = d.nodePlatform ?? d.layout?.platform ?? process.platform
  const planPlatform: Platform = d.platform ?? (process.platform === 'linux' ? 'linux' : 'windows')
  let base: RoundResult = { on: false, added: 0, pushed: 0, yielded: false, more: false }
  const report = (s: IngestStatus): void => { d.onStatus?.(s) }

  let planRaw: unknown = await d.call('agents.ingest.plan', {
    device_id: d.deviceId,
    platform: planPlatform,
    home: d.home,
  })
  if (!isRecord(planRaw)) throw new Error('agents.ingest.plan returned invalid response')
  if (planRaw.on === true && Array.isArray(planRaw.env_keys)) {
    const env = Object.fromEntries(
      planRaw.env_keys
        .filter((key): key is string => typeof key === 'string' && !!d.env[key])
        .map((key) => [key, d.env[key] as string]),
    )
    if (Object.keys(env).length) {
      planRaw = await d.call('agents.ingest.plan', {
        device_id: d.deviceId,
        platform: planPlatform,
        home: d.home,
        env,
      })
      if (!isRecord(planRaw)) throw new Error('agents.ingest.plan returned invalid response')
    }
  }
  if (planRaw.on !== true) {
    const reason = typeof planRaw.reason === 'string' && planRaw.reason ? planRaw.reason : undefined
    const st = statusOf(reason ?? 'off', 'off', reason)
    report(st)
    return { ...base, on: false, ...(reason ? { reason } : {}), status: st.status, state: st.state }
  }
  const advice = isRecord(planRaw.advice) ? planRaw.advice : {}
  if (advice.yield === true) {
    const st = statusOf('yielded')
    report(st)
    return { ...base, on: true, status: st.status, state: st.state, yielded: true, more: true }
  }

  try {
    const transcript = await runTranscriptRound({ ...d, platform: planPlatform }, planRaw as unknown as TranscriptPlan)
    base = { ...base, ...transcript }
    if (transcript.yielded) {
      report(statusOf('yielded'))
      return base
    }
  } catch (cause) {
    d.log?.(`agent-ingest transcript sync failed: ${(cause as Error).message}`)
  }

  const layout = layoutForDeps(d, nodePlatform)
  const runtime = await resolveWorkerRuntime({
    layout,
    runtimeSelector: d.runtimeSelector,
    env: d.env,
    platform: nodePlatform,
    coreSrc: d.coreSrc,
    diarySrc: d.diarySrc,
    runtime: d.runtime,
  })
  if (!runtime) {
    const st = statusOf(RUNTIME_MISSING, RUNTIME_MISSING, LOCAL_PARSER_UNAVAILABLE)
    report(st)
    d.log?.(`agent-ingest ${RUNTIME_MISSING}: ${LOCAL_PARSER_UNAVAILABLE}`)
    return { ...base, on: true, ...st, runtimeMissing: true }
  }

  const secret = planRaw.identity_secret
  if (typeof secret !== 'string' || secret.length < 16 || secret.length > 256) {
    const st = statusOf(LOCAL_PARSER_UNAVAILABLE, LOCAL_PARSER_UNAVAILABLE, 'identity_secret_missing')
    report(st)
    d.log?.(`agent-ingest ${LOCAL_PARSER_UNAVAILABLE}: identity_secret_missing`)
    return { ...base, on: true, ...st }
  }

  const timezone = typeof planRaw.timezone === 'string' && planRaw.timezone && planRaw.timezone.length <= 128
    ? planRaw.timezone
    : d.timezone ?? (Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC')
  const planYear = typeof planRaw.year === 'number' && Number.isInteger(planRaw.year) && planRaw.year >= 1970 && planRaw.year <= 9999
    ? planRaw.year
    : undefined
  const year = planYear ?? d.year ?? yearInTimezone(d.now ? d.now() : Date.now(), timezone)
  const parserVersionRaw = typeof planRaw.parser_version === 'string' ? planRaw.parser_version
    : typeof planRaw.parserVersion === 'string' ? planRaw.parserVersion : ''
  const parserVersion = parserVersionRaw && parserVersionRaw.length <= MAX_TIER ? parserVersionRaw : undefined
  const request: WorkerRequest = {
    op: 'scan',
    protocol_version: WORKER_PROTOCOL_VERSION,
    identity_secret: secret,
    home: d.home,
    year,
    timezone,
  }
  const sources = enabledSources(planRaw)
  if (sources !== undefined) request.sources = sources
  const blocked = blockedList(planRaw)
  if (blocked !== undefined) request.blocked = blocked
  if (parserVersion) request.parser_version = parserVersion

  report(statusOf('scanning'))
  let result: WorkerResult
  try {
    result = await runLocalWorker({
      python: runtime.python,
      request,
      coreSrc: runtime.coreSrc,
      diarySrc: runtime.diarySrc,
      env: d.env,
      platform: nodePlatform,
      timeoutMs: d.timeoutMs,
      signal: d.signal,
      spawnImpl: d.spawnImpl,
    })
  } catch (e) {
    const err = e as Error & { code?: string; reason?: string }
    if (err.name === 'AbortError') {
      const st = statusOf('aborted', 'aborted', 'aborted')
      report(st)
      return { ...base, on: true, ...st, yielded: true, more: true }
    }
    if (err.code === RUNTIME_MISSING || err.code === 'ENOENT') {
      const st = statusOf(RUNTIME_MISSING, RUNTIME_MISSING, LOCAL_PARSER_UNAVAILABLE)
      report(st)
      d.log?.(`agent-ingest ${RUNTIME_MISSING}: ${LOCAL_PARSER_UNAVAILABLE}`)
      return { ...base, on: true, ...st, runtimeMissing: true }
    }
    const st = statusOf(LOCAL_PARSER_UNAVAILABLE, LOCAL_PARSER_UNAVAILABLE, 'worker_failed')
    report(st)
    d.log?.(`agent-ingest worker failed: ${err.message}`)
    return { ...base, on: true, ...st }
  }

  const generation = typeof d.generation === 'function'
    ? d.generation()
    : typeof d.generation === 'string' && d.generation
      ? d.generation
      : `gen-${Date.now()}-${randomBytes(4).toString('hex')}`
  const payloads = buildAggregatePayloads({ deviceId: d.deviceId, result, generation })
  let added = 0
  let pushed = 0
  for (let i = 0; i < payloads.length; i++) {
    if (d.signal?.aborted) {
      const st = statusOf('aborted', 'aborted', 'aborted')
      report(st)
      return { ...base, on: true, ...st, added: base.added + added, pushed: base.pushed + pushed, generation, yielded: true, more: true }
    }
    let reply: unknown
    try {
      reply = await d.call('agents.ingest.aggregate', payloads[i])
    } catch (e) {
      const st = statusOf('error', 'error', 'aggregate_failed')
      report(st)
      throw e
    }
    if (isRecord(reply) && typeof reply.added === 'number' && Number.isFinite(reply.added)) added += reply.added
    pushed++
    if (i < payloads.length - 1) {
      const waitMs = Number(advice.wait_ms)
      if (Number.isFinite(waitMs) && waitMs > 0) await sleep(Math.min(waitMs, 120_000))
      if (d.signal?.aborted) {
        const st = statusOf('aborted', 'aborted', 'aborted')
        report(st)
        return { ...base, on: true, ...st, added: base.added + added, pushed: base.pushed + pushed, generation, yielded: true, more: true }
      }
    }
  }
  const ok = statusOf('ok')
  report(ok)
  return {
    ...base,
    on: true,
    ...ok,
    added: base.added + added,
    pushed: base.pushed + pushed,
    generation,
    sessions: result.sessions.length,
    batches: pushed,
    sources: [...result.coverage.sources],
  }
}

// ---------- 常驻 ----------
/** 页面连上 Core 后开始：每轮由 plan 决定是否继续；读完歇 idleMs，没读完 / 让路歇 busyMs；stop() 会 abort 正在跑的 worker */
export class AgentIngestLoop {
  private running = false
  private stopped = false
  private ac: AbortController | null = null
  private latest: RoundResult | null = null

  constructor(private readonly deps: () => Deps | null, private readonly idleMs = 5 * 60_000, private readonly busyMs = 60_000) {}

  get status(): RoundResult | null { return this.latest }

  start(): void {
    this.stopped = false
    if (this.running) return
    this.running = true
    void this.loop()
  }

  stop(): void {
    this.stopped = true
    this.ac?.abort()
  }

  private async loop(): Promise<void> {
    try {
      while (!this.stopped) {
        const d = this.deps()
        if (!d) break
        this.ac = new AbortController()
        let wait = this.idleMs
        try {
          const r = await runRound({ ...d, signal: this.ac.signal })
          this.latest = r
          if (!r.on) break
          if (r.runtimeMissing) wait = this.idleMs
          else if (r.more) wait = this.busyMs
        } catch (e) {
          if (!this.stopped && (e as Error)?.name !== 'AbortError') {
            d.log?.(`agent-ingest round failed: ${(e as Error).message}`)
            wait = this.busyMs
          }
        } finally {
          this.ac = null
        }
        if (!this.stopped) await pause(wait)
      }
    } finally {
      this.running = false
    }
  }
}
