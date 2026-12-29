// Owner controls for inviting/removing people from this one session.
// Invite URL is held only in component memory and is shown after explicit creation.
import { useEffect, useState } from 'react'
import { Dialog } from './ui'
import { copyNow } from '../lib/clipboard'
import type { CoreClient } from '../lib/client'
import { locale, t } from '../lib/i18n'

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
  constructor(readonly code: string, readonly status: number, message = t('没能完成操作，请稍后重试。')) {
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
    typeof detail.message === 'string' ? detail.message : t('没能完成操作，请稍后重试。'),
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
  if (value == null || !String(value).trim()) return ''
  const numeric = typeof value === 'number' ? value : Number(value)
  const date = new Date(Number.isFinite(numeric) ? numeric : value)
  return Number.isNaN(date.getTime()) ? '' : new Intl.DateTimeFormat(locale, {
    dateStyle: 'medium',
    timeStyle: 'short',
  }).format(date)
}

export function inviteLabel(invite: ParticipantInvite, ordinal: number): string {
  const label = t('邀请 {0}', ordinal)
  const date = dateLabel(invite.expires_at)
  return date ? t('{0} · 到期时间 {1}', label, date) : label
}

function errorText(error: unknown): string {
  if (!(error instanceof ParticipantShareError)) return t('暂时连不上，请稍后重试。')
  switch (error.code) {
    case 'not_found': return t('这个会话已不可用。')
    case 'forbidden': return t('当前账号没有管理此会话参与者的权限。')
    case 'unauthorized': return t('登录已失效，请重新登录后再试。')
    case 'not_revoked': return t('没能撤销，请稍后重试。')
    case 'bad_shape': return t('没能完成操作，请稍后重试。')
    default: return error.status >= 500 ? t('暂时连不上，请稍后重试。') : t('没能完成操作，请稍后重试。')
  }
}

type RevokeTarget =
  | { kind: 'invite'; id: string; label: string }
  | { kind: 'participant'; id: string; label: string }

export function isPendingInvite(invite: ParticipantInvite, now = Date.now()): boolean {
  if (invite.used_at || invite.revoked_at) return false
  const exp = typeof invite.expires_at === 'number' ? invite.expires_at : Number(invite.expires_at)
  if (Number.isFinite(exp)) return exp > now
  const parsed = Date.parse(String(invite.expires_at || ''))
  return Number.isNaN(parsed) || parsed > now
}

export function ParticipantSharePanel({ core, sessionId }: { core: CoreClient; sessionId: string }) {
  const api = createParticipantShareApi((path, init) => core.httpFetchAuth(path, init))
  const [rows, setRows] = useState<ParticipantList>({ participants: [], invites: [] })
  const [loading, setLoading] = useState(true)
  const [loaded, setLoaded] = useState(false)
  const [listError, setListError] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [created, setCreated] = useState<CreatedParticipantInvite | null>(null)
  const [confirm, setConfirm] = useState<RevokeTarget | null>(null)

  const refresh = async () => {
    setLoading(true)
    setListError('')
    try {
      const next = await api.list(sessionId)
      setRows(next)
      // 首次列表可能晚于创建返回，没列出新邀请不代表它已失效。
      setCreated(current => current && next.invites.some(i => i.invite_id === current.invite_id && !isPendingInvite(i)) ? null : current)
      setLoaded(true)
    } catch (e) {
      setListError(errorText(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    setCreated(null)
    setLoaded(false)
    setRows({ participants: [], invites: [] })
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
      setNotice(t('邀请链接已生成。'))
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
      if (target.kind === 'invite') {
        if (created?.invite_id === target.id) setCreated(null)
        setRows(prev => ({ ...prev, invites: prev.invites.filter(i => i.invite_id !== target.id) }))
      }
      setNotice(target.kind === 'invite' ? t('邀请已撤销。') : t('参与者已移除。'))
      await refresh()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  const copy = async () => {
    if (!created?.invite_url) return
    if (!isPendingInvite(created)) { setCreated(null); setNotice(''); return }
    try {
      await copyNow(created.invite_url)
      setNotice(t('邀请链接已复制。'))
    } catch {
      setNotice(t('没能复制，请选中链接后手动复制。'))
    }
  }

  const fresh = created?.session_id === sessionId && isPendingInvite(created) ? created : null
  const pendingInvites = rows.invites.filter((invite) => invite.invite_id !== fresh?.invite_id && isPendingInvite(invite))
  const revokeButton = (invite: ParticipantInvite, ordinal: number) => (
    <button className="btn sm ghost" disabled={busy} onClick={() => setConfirm({
      kind: 'invite',
      id: invite.invite_id,
      label: inviteLabel(invite, ordinal),
    })}>{t('撤销邀请')}</button>
  )

  return (
    <section className="stack" aria-label={t('共享会话参与者')}>
      <div className="stack" style={{ gap: 8 }}>
        <p className="t-caption dev-muted" style={{ margin: 0 }}>
          {t('共享范围：仅当前对话，对方无法查看其他对话 · 链接 30 分钟内单次有效，浏览器打开填昵称即可加入。')}
        </p>
        <div>
          <button className="btn primary sm" disabled={busy} onClick={() => void create()}>
            {busy ? t('请稍候…') : t('创建邀请链接')}
          </button>
        </div>
      </div>

      {fresh && (
        <div className="stack card sq" style={{ gap: 8 }}>
          <div className="row wrap" style={{ gap: 8 }}>
            <span className="t-caption grow">
              {inviteLabel(fresh, 1)}
            </span>
            {revokeButton(fresh, 1)}
          </div>
          <div className="row" style={{ gap: 8 }}>
            <input className="input sq grow" aria-label={t('参与者邀请链接')} readOnly value={fresh.invite_url}
              onFocus={(event) => event.currentTarget.select()} />
            <button className="btn sm" style={{ flex: 'none' }} disabled={busy} onClick={() => void copy()}>
              {t('复制邀请链接')}
            </button>
          </div>
        </div>
      )}

      {notice && <p className="t-caption" role="status" aria-live="polite">{notice}</p>}
      {error && <p className="err-inline sq" role="alert">{error}</p>}

      <div className="stack" style={{ gap: 8 }}>
        <h4 className="t-caption" style={{ margin: 0 }}>{t('已加入的参与者')}</h4>
        {loaded && listError && (
          <div className="row wrap" role="alert">
            <span className="t-caption error-text grow">{listError}</span>
            <button className="btn sm" onClick={() => void refresh()}>{t('重试')}</button>
          </div>
        )}
        {loading && !loaded && <p className="t-caption" role="status">{t('正在读取…')}</p>}
        {!loading && listError && !loaded && (
          <div className="row wrap" role="alert">
            <span className="t-caption error-text grow">{listError}</span>
            <button className="btn sm" onClick={() => void refresh()}>{t('重试')}</button>
          </div>
        )}
        {loaded && !loading && rows.participants.length === 0 && <p className="t-caption dev-muted" style={{ margin: 0 }}>{t('还没有参与者。')}</p>}
        {loaded && rows.participants.map((participant) => (
          <div className="row wrap card sq" key={participant.participant_id} style={{ gap: 8 }}>
            <span className="grow">{participant.display_name}</span>
            <span className="t-caption">{participant.status === 'active' ? t('已加入@@participant') : t('已撤销@@participant')}</span>
            {participant.status === 'active' && (
              <button className="btn sm ghost" disabled={busy} onClick={() => setConfirm({
                kind: 'participant',
                id: participant.participant_id,
                label: participant.display_name,
              })}>{t('移除')}</button>
            )}
          </div>
        ))}
      </div>

      {(!fresh || pendingInvites.length > 0) && <div className="stack" style={{ gap: 8 }}>
        <h4 className="t-caption" style={{ margin: 0 }}>{t('待兑换的邀请')}</h4>
        {loaded && !loading && pendingInvites.length === 0 &&
          <p className="t-caption dev-muted" style={{ margin: 0 }}>{t('没有待兑换的邀请。')}</p>}
        {loaded && pendingInvites.map((invite, index) => {
          const ordinal = index + (fresh ? 2 : 1)
          return (
            <div className="row wrap card sq" key={invite.invite_id} style={{ gap: 8 }}>
              <span className="grow stack" style={{ gap: 2, minWidth: 0 }}>
                <span className="t-body">{inviteLabel(invite, ordinal)}</span>
              </span>
              {revokeButton(invite, ordinal)}
            </div>
          )
        })}
      </div>}

      {confirm && (
        <Dialog title={confirm.kind === 'participant' ? t('移除参与者？') : t('撤销邀请？')} onClose={() => !busy && setConfirm(null)}>
          <p className="t-body">
            {confirm.kind === 'participant'
              ? t('确定移除“{0}”？对方将立即失去这个会话的访问权限。', confirm.label)
              : t('确定撤销{0}？这条链接将不能再兑换。', confirm.label)}
          </p>
          <div className="row" style={{ gap: 8, justifyContent: 'flex-end' }}>
            <button className="btn" disabled={busy} onClick={() => setConfirm(null)}>{t('取消')}</button>
            <button className="btn danger" disabled={busy} onClick={() => void revoke()}>
              {busy ? t('请稍候…') : confirm.kind === 'participant' ? t('确认移除') : t('确认撤销')}
            </button>
          </div>
        </Dialog>
      )}
    </section>
  )
}
