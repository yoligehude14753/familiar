// Unified CoreTransport interface shared by the extracted browser transport (webTransport.ts) and
// the native shell adapter (nativeTransport.ts). Mirrors proto/shell_transport.json v1.
import type { NativeSession, StoredSession } from '../bridge'
import type { EventFrame } from '../types'

export type { NativeSession, StoredSession, EventFrame }
export type TransportMode = 'web' | 'native'

export interface TransportHttpInit {
  method?: 'GET' | 'POST' | 'PUT' | 'DELETE' | 'HEAD'
  headers?: Record<string, string>
  auth?: 'session' | 'none'
  body?: Uint8Array | ReadableStream<Uint8Array> | string
  bodyBase64?: string
  timeoutMs?: number
  signal?: AbortSignal
}

export interface TransportHttpResponse {
  status: number
  headers: Record<string, string>
  body: Uint8Array | ReadableStream<Uint8Array>
  text(): Promise<string>
  json<T = unknown>(): Promise<T>
  bodyBase64(): Promise<string>
}

export interface TransportStatus {
  mode: TransportMode
  state: TransportStatePayload
  session: NativeSession | StoredSession | null
  viaRelay: boolean
  usesRelayHttp: boolean
  httpBase: string
}

export interface NativeSessionWire {
  transport_protocol?: 1
  base: string
  node_id: string
  access_token: string
  owner_id?: string
  expires_in?: number
  roster?: Array<{ core_id: string; url: string; priority: number; kind?: string }>
  core_pub?: string
  host_id?: string
  custom_entry?: { url: string; host_id?: string; core_pub?: string; saved_at: number } | null
  saved_at?: number
  refresh_token?: string
  device_secret?: string
}

export interface TransportStatePayload {
  state: 'idle' | 'connecting' | 'connected' | 'reconnecting' | 'local'
  coreId?: string
  via?: string
  via_relay: boolean
  uses_relay_http: boolean
  http_base: string
  error?: 'lost' | 'auth' | 'removed' | 'needs_join' | 'lan_only' | 'too_many' | 'client_too_old' | 'core_too_old' | 'wrong_core'
  retryIn?: number
  fails?: number
  role?: string
  restarting?: 'soon' | 'now'
  namingAsked?: boolean
  credentialMasking?: boolean
  seq: number
}

export interface TransportHelloPayload {
  coreId: string
  seq: number
  last_seq: number
  resync?: boolean
  client_config?: Record<string, unknown>
  naming_asked?: boolean
  credential_masking?: boolean
  restarting?: 'soon' | 'now' | Record<string, unknown> | null
  now_ms?: number
  started_at?: number
  platform?: string
  role?: string
  host_id?: string
  /** Native shells may pass the remaining Core hello_ok fields through verbatim (disk, deps, voice, soul, modules, status, active_streams, ...). */
  [key: string]: unknown
}

export interface TransportEventFrame {
  event: string
  payload: Record<string, unknown>
  seq: number
  ts_ms: number
}

export interface TransportHttpDataPush {
  type?: string
  id: string
  seq?: number
  data_base64: string
}

export interface TransportHttpEndPush {
  type?: string
  id: string
  bytes?: number
  status?: number
  headers?: Record<string, string> | [string, string][]
}

export interface TransportHttpErrorPush {
  type?: string
  id: string
  code: string
  message?: string
}

export interface TransportWsPush {
  type?: string
  id: string
  protocol?: string
  data_base64?: string
  text?: boolean
  code?: number
  reason?: string
  message?: string
}

export interface TransportClearAck {
  ok: true
  cleared: { transport: true; session: true; device_secret: true; tunnel: true; boot_cache: boolean }
  generation: number
}

export interface TransportWsHandle {
  send(data: string | Uint8Array): void
  close(code?: number, reason?: string): void
  onMessage(fn: (data: string | Uint8Array) => void): void
  onClose(fn: (code: number, reason: string) => void): void
}

export interface CoreTransport {
  readonly mode: TransportMode
  start(session: StoredSession | NativeSession, opts?: { role?: 'control' | 'reader'; lastSeq?: number }): void
  stop(reason?: 'logout' | 'rebind' | 'user'): void
  request<T = unknown>(method: string, params?: Record<string, unknown>, timeoutMs?: number): Promise<T>
  cancel(id: string): void
  sendBinary(bytes: Uint8Array): boolean
  http(path: string, init?: TransportHttpInit): Promise<TransportHttpResponse>
  httpStream(path: string, init: TransportHttpInit, onChunk: (b: Uint8Array) => void, onProgress?: (bytes: number) => void): Promise<TransportHttpResponse>
  onEvent(fn: (e: EventFrame) => void): () => void
  onState(fn: (s: { state: TransportStatePayload['state']; coreId?: string; via?: string; via_relay: boolean; uses_relay_http: boolean; http_base: string; error?: TransportStatePayload['error']; retryIn?: number; fails?: number; role?: string; restarting?: 'soon' | 'now'; namingAsked?: boolean; credentialMasking?: boolean; seq: number }) => void): () => void
  onSession(fn: (s: StoredSession | NativeSession | null) => void): () => void
  status(): TransportStatus
  viaRelay(): boolean
  usesRelayHttp(): boolean
  httpBase(): string
  answeredBy(): 'mac' | 'phone' | 'computer' | null
  ticketSrc(path: string, opts?: { fresh?: boolean; retries?: number }): Promise<string>
  dropTicket(path: string): void
  bulkRoute(path: string, size?: number): { url: string; direct: boolean; conn?: boolean }
  deleteUpload(uploadId: string): Promise<boolean>
  openWs(path: string, protocols: string[]): Promise<TransportWsHandle>
}

export class TransportError extends Error {
  constructor(public code: string, public raw?: string, public data?: Record<string, unknown>, public retryLater = false) {
    super(raw || code)
    this.name = 'TransportError'
  }
}

export function isTransportError(e: unknown): e is TransportError {
  return e instanceof TransportError || (!!e && typeof e === 'object' && typeof (e as { code?: unknown }).code === 'string' && e instanceof Error)
}

export const errorCodeOf = (e: unknown): string | undefined =>
  e && typeof e === 'object' && typeof (e as { code?: unknown }).code === 'string' ? (e as { code: string }).code : undefined
