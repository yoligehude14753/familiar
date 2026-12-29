// Canonical, versioned Native Transport Bridge contract v1 (mirrors proto/shell_transport.json).
// All shells (macOS WKWebView, Android WebView, Windows/Linux Electron) implement the same message
// names, payload shapes, capability ids and structured error codes.
import { TransportError, type NativeSession, type NativeSessionWire, type TransportStatePayload } from './types'

export const SHELL_TRANSPORT_PROTOCOL = 1 as const
export const SHELL_TRANSPORT_VERSION = '1.0.0'
export const SHELL_PLATFORMS = ['macos', 'android', 'ios', 'windows', 'linux'] as const
export type ShellPlatform = (typeof SHELL_PLATFORMS)[number]
export const TRANSPORT_MODES = ['web', 'native'] as const

export const TRANSPORT_CAPABILITIES = ['native_transport', 'node_projects'] as const
export type TransportCapability = (typeof TRANSPORT_CAPABILITIES)[number]

/** Canonical page -> native message names (contract v1). */
export const PAGE_TO_NATIVE_MESSAGES = [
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
export type PageToNativeType = (typeof PAGE_TO_NATIVE_MESSAGES)[number]

/** Canonical native -> page push names. */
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
export const RETRY_LATER_ERROR_CODES = new Set(['timeout', 'too_large', 'overloaded'])

export const TRANSPORT_STATES = ['idle', 'connecting', 'connected', 'reconnecting', 'local'] as const
export const TRANSPORT_LINK_ERRORS = ['lost', 'auth', 'removed', 'needs_join', 'lan_only', 'too_many', 'client_too_old', 'core_too_old', 'wrong_core'] as const

export const TRANSPORT_HTTP_METHODS = ['GET', 'POST', 'PUT', 'DELETE', 'HEAD'] as const
export const TRANSPORT_HTTP_AUTH = ['session', 'none'] as const
export const TRANSPORT_HTTP_BODY_MODES = ['none', 'chunks'] as const

export const EVENT_REPLAY_MIN_BUFFER = 512
export const BOOT_CACHE_KEY = 'pam.boot.v1'
export const PARTICIPANT_STORAGE_KEY = 'pam.participant.v1'
export const SESSION_CLEAR_MESSAGE = { type: 'session.clear', scope: 'local', clear_boot_cache: true } as const
export const LOGOUT_REQUIRED_CLEARED = ['transport', 'session', 'device_secret', 'tunnel'] as const

export interface TransportDescriptor {
  protocol: typeof SHELL_TRANSPORT_PROTOCOL
  mode: 'native'
  auth: Array<'login' | 'device' | 'refresh' | 'join'>
  relay_tunnel: boolean
  ws_tunnel: boolean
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

export interface SessionClearCleared {
  transport: boolean
  session: boolean
  device_secret: boolean
  tunnel: boolean
  boot_cache: boolean
}
export type SessionClearReply =
  | { ok: true; cleared: SessionClearCleared; generation: number }
  | { ok: false; error: 'clear_failed' | string; retryable?: boolean }

export function isRecord(v: unknown): v is Record<string, unknown> {
  return !!v && typeof v === 'object' && !Array.isArray(v)
}

export function isPlatform(v: unknown): v is ShellPlatform {
  return typeof v === 'string' && (SHELL_PLATFORMS as readonly string[]).includes(v)
}

export function isTransportDescriptor(v: unknown): v is TransportDescriptor {
  return isRecord(v) && v.protocol === SHELL_TRANSPORT_PROTOCOL && v.mode === 'native'
}

export function isBridgeErrorReply(v: unknown): v is { ok: false; error: BridgeReplyError } {
  return isRecord(v) && v.ok === false && isRecord(v.error) && typeof v.error.code === 'string' && v.error.code.length > 0
}

export function isBridgeOkReply(v: unknown): v is { ok: true } & Record<string, unknown> {
  return isRecord(v) && v.ok === true
}

/** Convert a native error envelope into the shared TransportError type. */
export function toTransportError(reply: unknown, fallback: string = 'unknown'): TransportError {
  if (isBridgeErrorReply(reply)) {
    const e = reply.error
    const code = typeof e.code === 'string' && e.code ? e.code : fallback
    const retryLater = RETRY_LATER_ERROR_CODES.has(code) || e.data?.retry_later === true
    return new TransportError(code, typeof e.raw === 'string' ? e.raw : (e.message ?? e.raw), e.data, retryLater)
  }
  return new TransportError(fallback)
}

export function errorEnvelope(code: string, message?: string, raw?: string, data?: Record<string, unknown>) {
  return { ok: false as const, error: { code, ...(message ? { message } : {}), ...(raw ? { raw } : {}), ...(data ? { data } : {}) } }
}

/** Normalize and validate a NativeSession: refresh tokens are intentionally opaque/absent and must never reach Web. */
export function normalizeNativeSession(v: unknown): NativeSession | null {
  if (!isRecord(v)) return null
  const base = typeof v.base === 'string' ? v.base : ''
  const node_id = typeof v.node_id === 'string' ? v.node_id : ''
  const access_token = typeof v.access_token === 'string' ? v.access_token : ''
  if (!base || !node_id || !access_token) return null
  const { refresh_token: _rt, device_secret: _ds, ...rest } = v as unknown as NativeSessionWire
  void _rt; void _ds
  const out: Record<string, unknown> = {
    ...rest,
    transport_protocol: SHELL_TRANSPORT_PROTOCOL,
    base,
    node_id,
    access_token,
    saved_at: typeof v.saved_at === 'number' ? v.saved_at : Date.now(),
  }
  if (typeof v.host_id !== 'string' || !v.host_id) delete out.host_id
  if (typeof v.owner_id !== 'string' || !v.owner_id) delete out.owner_id
  if (!Array.isArray(v.roster)) delete out.roster
  else out.roster = v.roster.filter(isRecord).map((r) => ({
    core_id: String(r.core_id ?? ''),
    url: String(r.url ?? ''),
    priority: Number(r.priority) || 0,
    ...(typeof r.kind === 'string' ? { kind: r.kind } : {}),
  }))
  return out as unknown as NativeSession
}

export function validSessionClearAck(v: unknown): v is { ok: true; cleared: { transport: true; session: true; device_secret: true; tunnel: true; boot_cache: true }; generation: number } {
  if (!isRecord(v) || v.ok !== true) return false
  if (!isRecord(v.cleared)) return false
  const c = v.cleared
  if (c.transport !== true || c.session !== true || c.device_secret !== true || c.tunnel !== true) return false
  if (c.boot_cache !== true) return false
  return typeof v.generation === 'number' && Number.isFinite(v.generation)
}

export function normalizeStatePayload(v: unknown, seqFallback = 0): TransportStatePayload | null {
  if (!isRecord(v)) return null
  const st = typeof v.state === 'string' && (TRANSPORT_STATES as readonly string[]).includes(v.state) ? v.state as TransportStatePayload['state'] : null
  if (!st) return null
  return {
    state: st,
    ...(typeof v.coreId === 'string' ? { coreId: v.coreId } : {}),
    ...(typeof v.via === 'string' ? { via: v.via } : {}),
    via_relay: v.via_relay === true,
    uses_relay_http: v.uses_relay_http === true,
    http_base: typeof v.http_base === 'string' ? v.http_base : '',
    ...(typeof v.error === 'string' && (TRANSPORT_LINK_ERRORS as readonly string[]).includes(v.error) ? { error: v.error as TransportStatePayload['error'] } : {}),
    ...(typeof v.retryIn === 'number' ? { retryIn: v.retryIn } : {}),
    ...(typeof v.fails === 'number' ? { fails: v.fails } : {}),
    ...(typeof v.role === 'string' ? { role: v.role } : {}),
    ...(v.restarting === 'soon' || v.restarting === 'now' ? { restarting: v.restarting }
      : isRecord(v.restarting) ? { restarting: 'soon' as const } : {}),
    ...(typeof v.namingAsked === 'boolean' ? { namingAsked: v.namingAsked } : {}),
    ...(typeof v.credentialMasking === 'boolean' ? { credentialMasking: v.credentialMasking } : {}),
    seq: typeof v.seq === 'number' && Number.isFinite(v.seq) ? v.seq : seqFallback,
  }
}

export function validTransportStart(v: unknown): v is { ok: true } {
  if (v === true || v === null || v === undefined) return true
  return isRecord(v) && v.ok === true
}

/** Normalize auth replies from transport.auth.*: either {ok:true, session} or flat fields. */
export function extractAuthSession(reply: unknown): NativeSession | null {
  if (!isRecord(reply)) return null
  if (reply.ok === false) return null
  const raw = isRecord(reply.session) ? reply.session : reply
  const s = normalizeNativeSession(raw)
  if (!s) return null
  if (typeof (raw as { core_id?: unknown }).core_id === 'string' && !s.owner_id) (s as { owner_id?: string }).owner_id = String((raw as { core_id: string }).core_id)
  if (typeof reply.core_id === 'string' && !s.owner_id) (s as { owner_id?: string }).owner_id = reply.core_id
  return s
}

/** Validate that a shell advertises all required structured transport error codes. */
export function validateTransportErrorCodes(codes: unknown): { ok: boolean; missing: string[] } {
  if (!Array.isArray(codes)) return { ok: false, missing: [...REQUIRED_TRANSPORT_ERROR_CODES] }
  const have = new Set(codes.filter((x): x is string => typeof x === 'string'))
  const missing = REQUIRED_TRANSPORT_ERROR_CODES.filter((c) => !have.has(c))
  return { ok: missing.length === 0, missing }
}
