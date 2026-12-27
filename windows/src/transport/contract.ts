// Native Transport Bridge contract v1 (Windows / Linux Electron main process).
// Mirrors proto/shell_transport.json and web/src/lib/transport/contract.ts. Keep this file free of Electron imports so
// the transport can be unit-tested with plain Node and injected codecs / fetch / WebSocket implementations.
export const TRANSPORT_PROTOCOL = 1 as const
export const TRANSPORT_VERSION = '1.0.0'

export type NodePlatform = 'windows' | 'linux'

export const SHELL_PLATFORMS: readonly NodePlatform[] = ['windows', 'linux']

export const PAGE_TO_NATIVE_MESSAGES = [
  'ready',
  'transport.start', 'transport.stop', 'transport.status', 'transport.rpc', 'transport.cancel',
  'transport.http.open', 'transport.http.chunk', 'transport.http.end', 'transport.http.ack', 'transport.http.cancel',
  'transport.binary', 'transport.ws.open', 'transport.ws.send', 'transport.ws.close',
  'transport.auth.login', 'transport.auth.device', 'transport.auth.refresh', 'transport.auth.join', 'transport.auth.cancel',
  'session.save', 'session.clear',
  'node.projects.get', 'node.projects.add', 'node.projects.remove',
  'ownmachine.ssh.status', 'ownmachine.ssh.start', 'ownmachine.ssh.cancel', 'ownmachine.ssh.retry',
  'ownmachine.ssh.trust_host_key', 'ownmachine.ssh.engine_plan', 'ownmachine.ssh.engine_install',
  'ownmachine.ssh.engine_cancel', 'ownmachine.ssh.engine_start', 'ownmachine.ssh.engine_skip',
  'ownmachine.ssh.model_test', 'ownmachine.ssh.finish', 'ownmachine.ssh.forget_pending',
  'permissions.blocked_apps.add', 'permissions.blocked_apps.remove',
  'ownmachine.open',
] as const

export const NATIVE_TO_PAGE_MESSAGES = [
  'transport.event', 'transport.state', 'transport.hello', 'transport.session',
  'transport.http.data', 'transport.http.end', 'transport.http.error',
  'transport.ws.open', 'transport.ws.message', 'transport.ws.close', 'transport.ws.error',
  'ownmachine',
] as const

export const TRANSPORT_ERROR_CODES = [
  'timeout', 'offline', 'disconnected', 'cancelled', 'canceled', 'bad_request',
  'unsupported', 'not_supported', 'unauthorized', 'token_invalid', 'token_expired',
  'device_revoked', 'device_removed', 'needs_join', 'lan_only', 'too_many',
  'wrong_core', 'core_too_old', 'client_too_old', 'clear_failed', 'session_save_failed',
  'bridge_rejected', 'bridge_unavailable', 'protocol_mismatch', 'invalid_session',
  'pin_mismatch', 'network', 'too_large', 'overloaded', 'unknown',
] as const
export type TransportErrorCode = (typeof TRANSPORT_ERROR_CODES)[number]

export const REQUIRED_TRANSPORT_ERROR_CODES = ['timeout', 'offline', 'disconnected', 'unauthorized', 'clear_failed', 'unsupported'] as const
export const TRANSPORT_CAPABILITIES = ['native_transport', 'node_projects'] as const
export const RETRY_LATER_ERROR_CODES = new Set(['timeout', 'too_large', 'overloaded'])
export const EVENT_REPLAY_MIN_BUFFER = 512
export const BOOT_CACHE_KEY = 'pam.boot.v1'
export const PARTICIPANT_STORAGE_KEY = 'pam.participant.v1'

export const TRANSPORT_STATES = ['idle', 'connecting', 'connected', 'reconnecting', 'local'] as const
export type TransportStateName = (typeof TRANSPORT_STATES)[number]
export const TRANSPORT_LINK_ERRORS = ['lost', 'auth', 'removed', 'needs_join', 'lan_only', 'too_many', 'client_too_old', 'core_too_old', 'wrong_core'] as const
export type TransportLinkError = (typeof TRANSPORT_LINK_ERRORS)[number]

export const TRANSPORT_HTTP_METHODS = ['GET', 'POST', 'PUT', 'DELETE', 'HEAD'] as const
export type TransportHttpMethod = (typeof TRANSPORT_HTTP_METHODS)[number]
export type TransportHttpAuth = 'session' | 'none'
export type TransportHttpBodyMode = 'none' | 'chunks'

export interface NativeCustomEntry {
  url: string
  host_id?: string
  core_pub?: string
  saved_at: number
}

export interface NativeRosterEntry {
  core_id: string
  url: string
  priority: number
  kind?: string
}

/** Public native session shape: refresh_token and device_secret are intentionally absent and must never be sent to the page. */
export interface NativeSessionPayload {
  transport_protocol?: 1
  base: string
  node_id: string
  access_token: string
  owner_id?: string
  expires_in?: number
  roster?: NativeRosterEntry[]
  core_pub?: string
  host_id?: string
  custom_entry?: NativeCustomEntry | null
  saved_at?: number
  node_id_confirmed?: boolean
}

/** Internal native-only session: refresh token and device secret live only in the main process. */
export interface InternalNativeSession extends NativeSessionPayload {
  refresh_token?: string
  device_secret?: string
}

export interface TransportStatePayload {
  state: TransportStateName
  coreId?: string
  via?: string
  via_relay: boolean
  uses_relay_http: boolean
  http_base: string
  error?: TransportLinkError
  retryIn?: number
  fails?: number
  role?: string
  restarting?: 'soon' | 'now'
  namingAsked?: boolean
  credentialMasking?: boolean
  seq: number
}

export type TransportStatusPayload = TransportStatePayload

export interface TransportHelloPayload {
  coreId: string
  seq: number
  last_seq: number
  resync?: boolean
  client_config?: Record<string, unknown>
  naming_asked?: boolean
  credential_masking?: boolean
  restarting?: 'soon' | 'now'
  now_ms?: number
  started_at?: number
  platform?: string
  role?: string
  host_id?: string
  disk?: Record<string, unknown>
  deps?: Record<string, unknown>
  voice?: Record<string, unknown>
  soul?: Record<string, unknown>
  modules?: unknown
  status?: unknown
  active_streams?: unknown
  roster?: unknown
  proto?: number
  reset?: boolean
  epoch?: string
}

export interface TransportEventFrame {
  event: string
  payload: Record<string, unknown>
  seq: number
  ts_ms: number
}

export interface TransportHttpOpen {
  id: string
  method: TransportHttpMethod
  path: string
  headers?: Record<string, string>
  auth?: TransportHttpAuth
  body_mode?: TransportHttpBodyMode
  total_bytes?: number
  timeout_ms?: number
}

export interface TransportHttpDataPush {
  type: 'transport.http.data'
  id: string
  seq: number
  data_base64: string
}

export interface TransportHttpEndPush {
  type: 'transport.http.end'
  id: string
  bytes: number
  status: number
  headers: Record<string, string>
}

export interface TransportHttpErrorPush {
  type: 'transport.http.error'
  id: string
  code: string
  message?: string
}

export type TransportHttpPush = TransportHttpDataPush | TransportHttpEndPush | TransportHttpErrorPush

export interface TransportWsPush {
  type: 'transport.ws.open' | 'transport.ws.message' | 'transport.ws.close' | 'transport.ws.error'
  id: string
  protocol?: string
  data_base64?: string
  text?: boolean
  code?: number | string
  reason?: string
  message?: string
}

export interface TransportClearAck {
  ok: true
  cleared: { transport: true; session: true; device_secret: true; tunnel: true; boot_cache: true }
  generation: number
}

export interface BridgeReplyError {
  code: string
  message?: string
  raw?: string
  data?: Record<string, unknown>
}

export type BridgeReply<T = Record<string, unknown>> =
  | ({ ok: true } & T)
  | { ok: false; error: BridgeReplyError }

export class TransportError extends Error {
  constructor(public code: string, public raw?: string, public data?: Record<string, unknown>, public retryLater = false) {
    super(raw || code)
    this.name = 'TransportError'
  }
}

export function errorEnvelope(code: string, message?: string, raw?: string, data?: Record<string, unknown>): { ok: false; error: BridgeReplyError } {
  return {
    ok: false,
    error: {
      code,
      ...(message ? { message } : {}),
      ...(raw ? { raw } : {}),
      ...(data ? { data } : {}),
    },
  }
}

export function transportErrorReply(e: unknown, fallback = 'unknown'): { ok: false; error: BridgeReplyError } {
  if (e instanceof TransportError) {
    return errorEnvelope(e.code || fallback, e.message || undefined, e.raw, e.data)
  }
  if (e && typeof e === 'object') {
    const anyErr = e as { code?: unknown; message?: unknown; raw?: unknown; data?: unknown }
    const code = typeof anyErr.code === 'string' && anyErr.code ? anyErr.code : fallback
    const message = typeof anyErr.message === 'string' && anyErr.message ? anyErr.message : undefined
    return errorEnvelope(code, message, typeof anyErr.raw === 'string' ? anyErr.raw : undefined,
      anyErr.data && typeof anyErr.data === 'object' && !Array.isArray(anyErr.data) ? anyErr.data as Record<string, unknown> : undefined)
  }
  return errorEnvelope(fallback, typeof e === 'string' ? e : undefined)
}

export function isRecord(v: unknown): v is Record<string, unknown> {
  return !!v && typeof v === 'object' && !Array.isArray(v)
}

export function isNativeSession(v: unknown): v is NativeSessionPayload {
  if (!isRecord(v)) return false
  return typeof v.base === 'string' && !!v.base.trim()
    && typeof v.node_id === 'string' && !!v.node_id
    && typeof v.access_token === 'string' && !!v.access_token
}

export function toPublicSession(session: InternalNativeSession | NativeSessionPayload): NativeSessionPayload {
  const { refresh_token: _refresh, device_secret: _secret, ...rest } = session as InternalNativeSession
  void _refresh
  void _secret
  const out: NativeSessionPayload = {
    ...rest,
    transport_protocol: TRANSPORT_PROTOCOL,
    base: String(session.base).replace(/\/+$/, ''),
    node_id: session.node_id,
    access_token: session.access_token,
  }
  if (!out.saved_at) out.saved_at = Date.now()
  if (!out.owner_id) delete out.owner_id
  if (!out.host_id) delete out.host_id
  return out
}

/** Normalize auth endpoint responses into the shared NativeSession payload. */
export function normalizeNativeSession(raw: unknown, extras: { base?: string; node_id?: string } = {}): NativeSessionPayload | null {
  if (!isRecord(raw)) return null
  const base = String(raw.base ?? extras.base ?? '').replace(/\/+$/, '')
  const nodeId = String(raw.node_id ?? extras.node_id ?? '')
  const access = typeof raw.access_token === 'string' ? raw.access_token : ''
  if (!base || !nodeId || !access) return null
  const roster = Array.isArray(raw.roster)
    ? raw.roster.filter(isRecord).map((r) => ({
      core_id: String(r.core_id ?? ''),
      url: String(r.url ?? ''),
      priority: Number(r.priority) || 0,
      ...(typeof r.kind === 'string' ? { kind: r.kind } : {}),
    }))
    : undefined
  const custom = raw.custom_entry
  const out: NativeSessionPayload = {
    transport_protocol: TRANSPORT_PROTOCOL,
    base,
    node_id: nodeId,
    access_token: access,
    ...(typeof raw.owner_id === 'string' && raw.owner_id ? { owner_id: raw.owner_id } : {}),
    ...(typeof raw.expires_in === 'number' && Number.isFinite(raw.expires_in) ? { expires_in: raw.expires_in } : {}),
    ...(roster ? { roster } : {}),
    ...(typeof raw.core_pub === 'string' && raw.core_pub ? { core_pub: raw.core_pub } : {}),
    ...(typeof raw.host_id === 'string' && raw.host_id ? { host_id: raw.host_id } : {}),
    ...(isRecord(custom) && typeof custom.url === 'string'
      ? { custom_entry: { url: custom.url, ...(typeof custom.host_id === 'string' ? { host_id: custom.host_id } : {}), ...(typeof custom.core_pub === 'string' ? { core_pub: custom.core_pub } : {}), saved_at: Number(custom.saved_at) || Date.now() } }
      : custom === null ? { custom_entry: null } : {}),
    saved_at: typeof raw.saved_at === 'number' && Number.isFinite(raw.saved_at) ? raw.saved_at : Date.now(),
    ...(raw.node_id_confirmed === true ? { node_id_confirmed: true } : {}),
  }
  return out
}

/** Request paths supplied by the page are always relative to the native-selected route base. */
export function isRelativeRequestPath(path: unknown): path is string {
  if (typeof path !== 'string' || !path) return false
  if (!path.startsWith('/') || path.startsWith('//')) return false
  if (/^[a-z][a-z0-9+.-]*:/i.test(path)) return false
  return true
}

export function isValidStatePayload(v: unknown): v is TransportStatePayload {
  if (!isRecord(v)) return false
  if (typeof v.state !== 'string' || !(TRANSPORT_STATES as readonly string[]).includes(v.state)) return false
  return typeof v.via_relay === 'boolean' && typeof v.uses_relay_http === 'boolean'
    && typeof v.http_base === 'string' && typeof v.seq === 'number'
}

export function validClearAck(v: unknown): v is TransportClearAck {
  if (!isRecord(v) || v.ok !== true || !isRecord(v.cleared)) return false
  const c = v.cleared
  if (c.transport !== true || c.session !== true || c.device_secret !== true || c.tunnel !== true) return false
  return typeof c.boot_cache === 'boolean' && typeof v.generation === 'number' && Number.isFinite(v.generation)
}

export const validSessionClearAck = validClearAck

export function encodeBase64(data: Buffer | Uint8Array | string): string {
  return (typeof data === 'string' ? Buffer.from(data, 'utf8') : Buffer.from(data)).toString('base64')
}

export function decodeBase64(text: unknown): Buffer {
  if (typeof text !== 'string') throw new TransportError('bad_request', 'base64 data must be a string')
  if (!/^[A-Za-z0-9+/]*={0,2}$/.test(text) || text.length % 4 !== 0) {
    // Node accepts lenient base64; reject clearly malformed payloads from untrusted renderer input.
    if (text.length % 4 === 1) throw new TransportError('bad_request', 'invalid base64 data')
  }
  return Buffer.from(text, 'base64')
}

export const AUTH_ERROR_CODES = new Set(['unauthorized', 'token_invalid', 'token_expired', 'device_revoked', 'invalid_session'])
export const AUTH_CLOSE_CODES = new Set([4401, 4001, 1008])

export function isAuthErrorCode(code: string | undefined | null): boolean {
  return !!code && AUTH_ERROR_CODES.has(code)
}

export function linkErrorForCode(code: string | undefined | null): TransportLinkError {
  const c = String(code || '')
  if (c === 'device_removed') return 'removed'
  if (c === 'needs_join') return 'needs_join'
  if (c === 'lan_only') return 'lan_only'
  if (c === 'too_many') return 'too_many'
  if (c === 'client_too_old') return 'client_too_old'
  if (c === 'core_too_old') return 'core_too_old'
  if (c === 'wrong_core') return 'wrong_core'
  if (c === 'pin_mismatch') return 'wrong_core'
  if (c === 'unauthorized' || c === 'token_invalid' || c === 'token_expired' || c === 'device_revoked'
    || c === 'invalid_session' || c === 'forbidden') return 'auth'
  return 'lost'
}

export const TERMINAL_LINK_ERROR_CODES = new Set([
  'device_removed', 'needs_join', 'wrong_core', 'client_too_old', 'core_too_old',
])

export function isTerminalLinkErrorCode(code: string | undefined | null): boolean {
  return !!code && TERMINAL_LINK_ERROR_CODES.has(code)
}

export function mapHttpErrorCode(status: number, bodyCode?: string): string {
  if (bodyCode) return bodyCode
  if (status === 401) return 'unauthorized'
  if (status === 403) return 'forbidden'
  if (status === 404) return 'not_found'
  if (status === 409) return 'conflict'
  if (status === 429) return 'too_many'
  if (status >= 500) return 'network'
  return 'unknown'
}

/** Load Electron only inside Electron main or when a unit test pre-populated require.cache.
 *  Requiring the npm `electron` package outside Electron triggers its binary download helper, so never do that. */
export function optionalElectron(): any {
  const versions = process.versions as unknown as { electron?: string }
  if (!versions?.electron) {
    try {
      const resolved = require.resolve('electron')
      if (!(require.cache as Record<string, unknown>)[resolved]) return undefined
    } catch {
      return undefined
    }
  }
  try { return require('electron') } catch { return undefined }
}
