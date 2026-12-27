// Participant scoped HTTP client. It never uses the signed-in CoreClient or its owner credentials.
// Access credentials stay in this tab's sessionStorage and are sent only to same-origin scoped endpoints.
export interface ParticipantCredential {
  accessToken: string
  participantId: string
  sessionId: string
  displayName: string
}

export interface ParticipantMessage {
  message_id: string
  role: 'user' | 'assistant'
  text: string
  created_at?: number
  sender?: { display_name?: string; role?: 'owner' | 'participant' | 'agent' }
  display_name?: string
  queued?: boolean
  tools?: Array<{ label: string; status: string; step?: number }>
  model_source?: { id: string; kind: string; name: string; paid?: boolean; official?: boolean }
  model?: string
  attachments?: ParticipantAttachment[]
}

export interface ParticipantAttachment {
  file_id: string
  name: string
  mime: string
  size: number
  kind: 'image' | 'file' | string
}

export interface ParticipantSession {
  session_id: string
  title: string
  messages: ParticipantMessage[]
  has_more: boolean
  participants?: Array<{ participant_id: string; display_name: string; role?: string }>
  server_cursor: number
}

export interface ParticipantEvents {
  events: Array<{ seq?: number; event?: string; type?: string; payload?: unknown }>
  cursor: number
  revoked: boolean
}

export class ParticipantApiError extends Error {
  constructor(readonly code: string, readonly status: number, message = code) {
    super(message)
    this.name = 'ParticipantApiError'
  }
}

export const PARTICIPANT_STORAGE_KEY = 'pam.participant.v1'
const MAX_NAME = 64

export interface ParticipantStorage {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
  removeItem(key: string): void
}

export type ParticipantFetch = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>

function isText(value: unknown, limit: number): value is string {
  return typeof value === 'string' && value.length > 0 && value.length <= limit
}

export function isParticipantRoute(page: string): boolean {
  return page === 'participant'
}

export function startupMode(page: string): 'participant_public' | 'owner_core' {
  return isParticipantRoute(page) ? 'participant_public' : 'owner_core'
}

export function readParticipantCredential(storage: ParticipantStorage): ParticipantCredential | null {
  try {
    const raw = storage.getItem(PARTICIPANT_STORAGE_KEY)
    if (!raw) return null
    const value = JSON.parse(raw) as Partial<ParticipantCredential>
    if (!isText(value.accessToken, 2048) || !isText(value.participantId, 256) ||
        !isText(value.sessionId, 256) || !isText(value.displayName, MAX_NAME)) {
      storage.removeItem(PARTICIPANT_STORAGE_KEY)
      return null
    }
    return {
      accessToken: value.accessToken,
      participantId: value.participantId,
      sessionId: value.sessionId,
      displayName: value.displayName,
    }
  } catch {
    storage.removeItem(PARTICIPANT_STORAGE_KEY)
    return null
  }
}

export function clearParticipantCredential(storage: ParticipantStorage): void {
  storage.removeItem(PARTICIPANT_STORAGE_KEY)
}

export function participantRevoked(error: unknown): boolean {
  return error instanceof ParticipantApiError &&
    (error.status === 401 || error.status === 403 || error.status === 410 ||
      error.code === 'participant_revoked' || error.code === 'participant_expired')
}

function browserStorage(): ParticipantStorage {
  return window.sessionStorage
}

function bearer(credential: ParticipantCredential): Record<string, string> {
  return { authorization: `Bearer ${credential.accessToken}` }
}

function asApiError(status: number, payload: unknown): ParticipantApiError {
  const body = payload && typeof payload === 'object' ? payload as Record<string, unknown> : {}
  const nested = body.error && typeof body.error === 'object' ? body.error as Record<string, unknown> : body
  const code = typeof nested.code === 'string' ? nested.code : `http_${status}`
  const message = typeof nested.message === 'string' ? nested.message : code
  return new ParticipantApiError(code, status, message)
}

export function createParticipantApi(
  fetcher: ParticipantFetch = (input, init) => fetch(input, init),
  storage: ParticipantStorage = browserStorage(),
) {
  const request = async <T>(
    path: string,
    init: RequestInit,
    credential?: ParticipantCredential,
  ): Promise<T> => {
    const headers = new Headers(init.headers)
    headers.set('accept', 'application/json')
    if (credential) headers.set('authorization', `Bearer ${credential.accessToken}`)
    if (init.body != null) headers.set('content-type', 'application/json')
    const response = await fetcher(path, {
      ...init,
      headers,
      cache: 'no-store',
      credentials: 'omit',
      redirect: 'error',
      referrerPolicy: 'no-referrer',
    })
    const payload = await response.json().catch(() => null)
    if (!response.ok) throw asApiError(response.status, payload)
    if (!payload || typeof payload !== 'object') throw new ParticipantApiError('bad_shape', response.status)
    return payload as T
  }

  return {
    redeem: async (inviteToken: string, displayName: string, stillCurrent = () => true): Promise<ParticipantCredential> => {
      const token = inviteToken.trim()
      const name = displayName.trim()
      if (!isText(token, 512)) throw new ParticipantApiError('invalid_invite', 400)
      if (!isText(name, MAX_NAME)) throw new ParticipantApiError('invalid_name', 400)
      const result = await request<{
        access_token?: string; participant_token?: string; participant_id?: string; session_id?: string; display_name?: string
      }>('/v1/participant/redeem', {
        method: 'POST',
        body: JSON.stringify({ invite_token: token, display_name: name }),
      })
      if (!isText(result.access_token ?? result.participant_token, 2048) ||
          !isText(result.participant_id, 256) || !isText(result.session_id, 256)) {
        throw new ParticipantApiError('bad_shape', 200)
      }
      const credential: ParticipantCredential = {
        accessToken: (result.access_token ?? result.participant_token)!,
        participantId: result.participant_id,
        sessionId: result.session_id,
        displayName: isText(result.display_name, MAX_NAME) ? result.display_name : name,
      }
      // 兑换期间可能已在同一标签页打开别的邀请。写本地凭据前检查归属，避免覆盖新会话。
      if (stillCurrent()) storage.setItem(PARTICIPANT_STORAGE_KEY, JSON.stringify(credential))
      return credential
    },
    session: async (credential: ParticipantCredential, options: { limit?: number; before?: string } = {}) => {
      const query = new URLSearchParams()
      query.set('limit', String(options.limit ?? 50))
      if (options.before) query.set('before', options.before)
      return request<ParticipantSession>(`/v1/participant/session?${query.toString()}`, {
        method: 'GET',
        headers: bearer(credential),
      }, credential)
    },
    events: async (credential: ParticipantCredential, after: number) => {
      const query = new URLSearchParams({ after: String(Math.max(0, Math.floor(after))), wait: '1' })
      const result = await request<ParticipantEvents>(`/v1/participant/events?${query.toString()}`, {
        method: 'GET',
        headers: bearer(credential),
      }, credential)
      if (result.revoked) throw new ParticipantApiError('participant_revoked', 403)
      return result
    },
    attachment: async (credential: ParticipantCredential, fileId: string, inline = false): Promise<Blob> => {
      if (!isText(fileId, 256)) throw new ParticipantApiError('bad_shape', 400)
      const query = inline ? '?inline=1' : ''
      const response = await fetcher(`/v1/participant/files/${encodeURIComponent(fileId)}${query}`, {
        method: 'GET',
        headers: new Headers(bearer(credential)),
        cache: 'no-store',
        credentials: 'omit',
        redirect: 'error',
        referrerPolicy: 'no-referrer',
      })
      if (!response.ok) {
        const payload = await response.json().catch(() => null)
        throw asApiError(response.status, payload)
      }
      return response.blob()
    },
    send: async (credential: ParticipantCredential, messageId: string, text: string) => {
      const body = text.trim()
      if (!body) throw new ParticipantApiError('empty_message', 400)
      if (body.length > 60_000) throw new ParticipantApiError('text_too_long', 413)
      return request<{ message_id: string; session_id: string; queued: boolean; duplicate: boolean }>(
        '/v1/participant/messages',
        {
          method: 'POST',
          headers: bearer(credential),
          body: JSON.stringify({ client_message_id: messageId, text: body }),
        },
        credential,
      )
    },
    clear: () => clearParticipantCredential(storage),
    restore: () => readParticipantCredential(storage),
  }
}

export type ParticipantApi = ReturnType<typeof createParticipantApi>
