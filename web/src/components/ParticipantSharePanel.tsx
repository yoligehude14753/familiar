// Owner controls for inviting/removing people from this one session.
// Invite URL is held only in component memory and is shown after explicit creation.
import { useEffect, useState } from 'react'
import { Dialog } from './ui'
import { copyNow } from '../lib/clipboard'
import type { CoreClient } from '../lib/client'

export interface ParticipantInvite {
  invite_id: string
  session_id: string
  expires_at: number | string
  used_at?: number | string | null
  revoked_at?: number | string | null
}

export interface ParticipantMember {
  participant_id: string
  session_id: string
  display_name: string
  status?: string
  created_at?: number | string
  revoked_at?: number | string | null
}

export interface ParticipantList {
  participants: ParticipantMember[]
  invites: ParticipantInvite[]
}

export interface CreatedParticipantInvite {
  invite_id: string
  token: string
  session_id: string
  expires_at: number | string
  invite_url: string
}

export type ShareFetch = (path: string, init?: RequestInit) => Promise<Response>

export class ParticipantShareError extends Error {
  constructor(readonly code: string, readonly status: number, message = code) {
    super(message)
    this.name = 'ParticipantShareError'
  }
}

function apiError(status: number, payload: unknown): ParticipantShareError {
  const root = payload && typeof payload === 'object' ? payload as Record<string, unknown> : {}
  const detail = root.error && typeof root.error === 'object' ? root.error as Record<string, unknown> : root
  return new ParticipantShareError(
    typeof detail.code === 'string' ? detail.code : `http_${status}`,
    status,
    typeof detail.message === 'string' ? detail.message : '没能完成操作，请稍后重试。',
  )
}

export function createParticipantShareApi(fetchAuth: ShareFetch) {
  const request = async <T,>(path: string, init: RequestInit): Promise<T> => {
    const headers = new Headers(init.headers)
    headers.set('accept', 'application/json')
    if (init.body != null) headers.set('content-type', 'application/json')
    const response = await fetchAuth(path, { ...init, headers, cache: 'no-store' })
    const payload = await response.json().catch(() => null)
    if (!response.ok) throw apiError(response.status, payload)
    if (!payload || typeof payload !== 'object') throw new ParticipantShareError('bad_shape', response.status)
    return payload as T
  }

  return {
    create: async (sessionId: string): Promise<CreatedParticipantInvite> => {
      const result = await request<Partial<CreatedParticipantInvite>>('/v1/participant/invite', {
        method: 'POST',
        body: JSON.stringify({ session_id: sessionId }),
      })
      if (result.session_id !== sessionId || !result.invite_id || !result.token || !result.invite_url ||
          result.invite_url.includes(result.token) === false) {
        throw new ParticipantShareError('bad_shape', 200)
      }
      return result as CreatedParticipantInvite
    },
    list: async (sessionId: string): Promise<ParticipantList> => {
      const result = await request<Partial<ParticipantList>>(
        `/v1/participant/list?session_id=${encodeURIComponent(sessionId)}`,
        { method: 'GET' },
      )
      if (!Array.isArray(result.participants) || !Array.isArray(result.invites)) {
        throw new ParticipantShareError('bad_shape', 200)
      }
      return { participants: result.participants, invites: result.invites }
    },
    revoke: async (sessionId: string, target: { inviteId: string } | { participantId: string }) => {
      const body = 'inviteId' in target
        ? { session_id: sessionId, invite_id: target.inviteId }
        : { session_id: sessionId, participant_id: target.participantId }
      const result = await request<{ revoked?: boolean }>('/v1/participant/revoke', {
        method: 'POST',
        body: JSON.stringify(body),
      })
      if (result.revoked !== true) throw new ParticipantShareError('not_revoked', 200)
      return result
    },
  }
}

function dateLabel(value: number | string | null | undefined): string {
  if (value == null) return '—'
  const numeric = typeof value === 'number' ? value : Number(value)
  const date = new Date(Number.isFinite(numeric) ? numeric : value)
  return Number.isNaN(date.getTime()) ? '—' : new Intl.DateTimeFormat(undefined, {
    dateStyle: 'medium',
    timeStyle: 'short',
  }).format(date)
}

function errorText(error: unknown): string {
  if (error instanceof ParticipantShareError) {
    if (error.code === 'not_found') return '这个会话已不可用。'
    if (error.code === 'forbidden') return '当前账号没有管理此会话参与者的权限。'
    return error.message
  }
  return '暂时连不上，请稍后重试。'
}

type RevokeTarget =
  | { kind: 'invite'; id: string; label: string }
  | { kind: 'participant'; id: string; label: string }

export function ParticipantSharePanel({ core, sessionId }: { core: CoreClient; sessionId: string }) {
  const api = createParticipantShareApi((path, init) => core.httpFetchAuth(path, init))
  const [rows, setRows] = useState<ParticipantList>({ participants: [], invites: [] })
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [created, setCreated] = useState<CreatedParticipantInvite | null>(null)
  const [confirm, setConfirm] = useState<RevokeTarget | null>(null)

  const refresh = async () => {
    setLoading(true)
    setError('')
    try {
      setRows(await api.list(sessionId))
    } catch (e) {
      setError(errorText(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    setCreated(null)
    void refresh()
    // CoreClient changes together with Owner session; current authenticated sessionId is the scope.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [core, sessionId])

  const create = async () => {
    if (busy) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const invite = await api.create(sessionId)
      setCreated(invite)
      setNotice('邀请已创建。请复制链接并发给参与者。')
      await refresh()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  const revoke = async () => {
    if (!confirm || busy) return
    const target = confirm
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await api.revoke(sessionId, target.kind === 'invite'
        ? { inviteId: target.id }
        : { participantId: target.id })
      setConfirm(null)
      if (target.kind === 'invite' && created?.invite_id === target.id) setCreated(null)
      setNotice(target.kind === 'invite' ? '邀请已撤销。' : '参与者已移除。')
      await refresh()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  const copy = async () => {
    if (!created?.invite_url) return
    try {
      await copyNow(created.invite_url)
      setNotice('邀请链接已复制。')
    } catch {
      setNotice('没能复制，请选中链接后手动复制。')
    }
  }

  return (
    <section className="stack" aria-label="共享会话参与者">
      <div className="stack" style={{ gap: 6 }}>
        <h3 className="t-card-title" style={{ margin: 0 }}>邀请参与者</h3>
        <p className="t-caption">参与者能看到这次聊天已有和今后的可见对话、图片与附件。对方发消息时，Familiar 会使用你的模型回复，用量计入你的账户。对方无法查看其他会话，也不能操作你的设备。</p>
        <p className="t-caption">链接 30 分钟内有效，只能使用一次。加入后，对方可以一直访问，直到你将其移除。</p>
        <button className="btn sm" disabled={busy} onClick={() => void create()}>
          {busy ? '请稍候…' : '创建邀请链接'}
        </button>
      </div>

      {created && created.session_id === sessionId && (
        <div className="stack card sq" style={{ gap: 8 }}>
          <label className="stack" style={{ gap: 6 }}>
            <span className="t-caption">邀请链接 · 到期时间 {dateLabel(created.expires_at)}</span>
            <input className="input sq" aria-label="参与者邀请链接" readOnly value={created.invite_url}
              onFocus={(event) => event.currentTarget.select()} />
          </label>
          <button className="btn sm" disabled={busy} onClick={() => void copy()}>复制邀请链接</button>
        </div>
      )}

      {notice && <p className="t-caption" role="status" aria-live="polite">{notice}</p>}
      {error && <p className="err-inline sq" role="alert">{error}</p>}

      <div className="stack" style={{ gap: 8 }}>
        <h4 className="t-caption" style={{ margin: 0 }}>已加入的参与者</h4>
        {loading && <p className="t-caption" role="status">正在读取…</p>}
        {!loading && rows.participants.length === 0 && <p className="t-caption">还没有参与者。</p>}
        {rows.participants.map((participant) => (
          <div className="row wrap card sq" key={participant.participant_id} style={{ gap: 8 }}>
            <span className="grow">{participant.display_name}</span>
            <span className="t-caption">{participant.status === 'active' ? '已加入' : '已撤销'}</span>
            {participant.status === 'active' && (
              <button className="btn sm ghost" disabled={busy} onClick={() => setConfirm({
                kind: 'participant',
                id: participant.participant_id,
                label: participant.display_name,
              })}>移除</button>
            )}
          </div>
        ))}
      </div>

      <div className="stack" style={{ gap: 8 }}>
        <h4 className="t-caption" style={{ margin: 0 }}>待兑换的邀请</h4>
        {!loading && rows.invites.filter((invite) => !invite.used_at && !invite.revoked_at).length === 0 &&
          <p className="t-caption">没有待兑换的邀请。</p>}
        {rows.invites.filter((invite) => !invite.used_at && !invite.revoked_at).map((invite) => (
          <div className="row wrap card sq" key={invite.invite_id} style={{ gap: 8 }}>
            <span className="grow t-caption">到期时间 {dateLabel(invite.expires_at)}</span>
            <button className="btn sm ghost" disabled={busy} onClick={() => setConfirm({
              kind: 'invite',
              id: invite.invite_id,
              label: `邀请 ${invite.invite_id.slice(-6)}`,
            })}>撤销邀请</button>
          </div>
        ))}
      </div>

      {confirm && (
        <Dialog title={confirm.kind === 'participant' ? '移除参与者？' : '撤销邀请？'} onClose={() => !busy && setConfirm(null)}>
          <p className="t-body">
            {confirm.kind === 'participant'
              ? `确定移除“${confirm.label}”？对方将立即失去这个会话的访问权限。`
              : `确定撤销${confirm.label}？这条链接将不能再兑换。`}
          </p>
          <div className="row" style={{ gap: 8, justifyContent: 'flex-end' }}>
            <button className="btn" disabled={busy} onClick={() => setConfirm(null)}>取消</button>
            <button className="btn danger" disabled={busy} onClick={() => void revoke()}>
              {busy ? '请稍候…' : '确认撤销'}
            </button>
          </div>
        </Dialog>
      )}
    </section>
  )
}
