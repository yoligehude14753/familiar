// Public single-session Participant page. It deliberately does not use CoreClient or Owner chat stores.
import { useEffect, useMemo, useRef, useState } from 'react'
import { t } from '../lib/i18n'
import { PageState } from '../components/ui'
import { replaceRoute, useRoute } from '../lib/core'
import { sourceLine } from '../lib/modelSource'
import {
  createParticipantApi,
  participantRevoked,
  type ParticipantAttachment,
  type ParticipantCredential,
  type ParticipantMessage,
  type ParticipantApi,
  type ParticipantSession,
} from '../lib/participant'

function inviteFromUrl(): string | null {
  const params = new URLSearchParams(window.location.hash.split('?')[1] ?? '')
  const value = params.get('invite')
  return value && value.length <= 512 ? value : null
}

function localMessageId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  return `participant-${Date.now()}-${Math.random().toString(36).slice(2)}`
}

function messageSender(message: ParticipantMessage): string {
  const name = message.sender?.display_name ?? message.display_name
  if (name) return name
  if (message.role === 'assistant') return 'Familiar'
  return t('参与者')
}

function participantError(error: unknown): string {
  const code = (error as { code?: string } | null)?.code
  if (code === 'invite_expired' || code === 'invite_used') return t('这个邀请链接已失效，请让邀请人重新邀请。')
  if (code === 'participant_revoked' || code === 'participant_expired') return t('你已无法访问这个会话。')
  if (code === 'invalid_name') return t('请输入显示名称。')
  if (code === 'invalid_invite') return t('邀请链接无效。')
  if (code === 'offline' || code === 'disconnected') return t('暂时连不上会话，请检查网络后重试。')
  return t('暂时无法打开这个会话，请稍后重试。')
}

function ParticipantAttachmentView({
  attachment, credential, api, onRevoked,
}: {
  attachment: ParticipantAttachment
  credential: ParticipantCredential
  api: ParticipantApi
  onRevoked: () => void
}) {
  const [url, setUrl] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const urlRef = useRef('')
  const image = attachment.kind === 'image' || attachment.mime.startsWith('image/')

  useEffect(() => () => {
    if (urlRef.current) URL.revokeObjectURL(urlRef.current)
  }, [])

  const open = async () => {
    if (busy) return
    if (image && url) return
    setBusy(true)
    setError('')
    try {
      const blob = await api.attachment(credential, attachment.file_id, image)
      const nextUrl = URL.createObjectURL(blob)
      if (image) {
        if (urlRef.current) URL.revokeObjectURL(urlRef.current)
        urlRef.current = nextUrl
        setUrl(nextUrl)
      } else {
        const link = document.createElement('a')
        link.href = nextUrl
        link.download = attachment.name
        link.rel = 'noopener'
        link.click()
        window.setTimeout(() => URL.revokeObjectURL(nextUrl), 60_000)
      }
    } catch (cause) {
      if (participantRevoked(cause)) onRevoked()
      else setError(t('附件暂时无法读取，请重试。'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="stack" style={{ gap: 6, padding: 10, border: '1px solid var(--line, #ddd)', borderRadius: 10 }}>
      {image && url && <img src={url} alt={attachment.name} style={{ maxWidth: '100%', maxHeight: 420, objectFit: 'contain' }} />}
      <div className="row" style={{ justifyContent: 'space-between', gap: 10 }}>
        <span className="t-caption" style={{ overflowWrap: 'anywhere' }}>
          {attachment.name}{attachment.size > 0 ? ` · ${Math.ceil(attachment.size / 1024)} KB` : ''}
        </span>
        <button className="btn sm" type="button" disabled={busy || (image && !!url)} onClick={() => void open()}>
          {busy ? t('正在读取…') : image ? (url ? t('已打开') : t('查看图片')) : t('下载附件')}
        </button>
      </div>
      {error && <span className="err-inline" role="status">{error}</span>}
    </div>
  )
}

export function ParticipantMessageView({
  message, credential, api, onRevoked,
}: {
  message: ParticipantMessage
  credential?: ParticipantCredential
  api?: ParticipantApi
  onRevoked?: () => void
}) {
  return (
    <article className="card sq" data-role={message.role}>
      <div className="t-caption">{messageSender(message)}{message.queued ? t(' · 排队中') : ''}</div>
      {message.text && <p className="t-body" style={{ whiteSpace: 'pre-wrap', margin: '6px 0 0' }}>{message.text}</p>}
      {message.attachments?.length && credential && api && onRevoked && (
        <div className="stack" style={{ gap: 8, marginTop: message.text ? 8 : 6 }}>
          {message.attachments.map((attachment) => (
            <ParticipantAttachmentView
              key={attachment.file_id}
              attachment={attachment}
              credential={credential}
              api={api}
              onRevoked={onRevoked}
            />
          ))}
        </div>
      )}
      {message.role === 'assistant' && message.model_source && (
        <p className="t-caption muted" data-testid="participant-model-source" style={{ margin: '8px 0 0' }}>
          {sourceLine({ ...message.model_source, ...(message.model ? { model: message.model } : {}) })}
        </p>
      )}
      {message.role === 'assistant' && !!message.tools?.length && (
        <details className="participant-trace" data-testid="participant-trace" style={{ marginTop: 8 }}>
          <summary className="t-caption">{t('过程 · {0} 步', message.tools.length)}</summary>
          <ol className="stack" style={{ gap: 4, paddingLeft: 24, margin: '8px 0 0' }}>
            {message.tools.map((tool, index) => (
              <li key={`${message.message_id}:tool:${index}`} className="t-caption" data-status={tool.status}>
                {tool.label}
              </li>
            ))}
          </ol>
        </details>
      )}
    </article>
  )
}

export function ParticipantPage() {
  const route = useRoute()
  const api = useMemo(() => createParticipantApi(), [])
  const routeInvite = route.q.get('invite') ?? inviteFromUrl()
  const [invite, setInvite] = useState<string | null>(() => routeInvite)
  const [credential, setCredential] = useState<ParticipantCredential | null>(() => (routeInvite ? null : api.restore()))
  const [session, setSession] = useState<ParticipantSession | null>(null)
  const [displayName, setDisplayName] = useState('')
  const [draft, setDraft] = useState('')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [cursor, setCursor] = useState(0)
  const [older, setOlder] = useState(false)
  const endRef = useRef<HTMLDivElement>(null)
  const sendLock = useRef(false)
  const alive = useRef(true)
  const authEpoch = useRef(0)

  // 显式新邀请优先：同一 tab 的地址切到另一张邀请时，立即丢弃旧凭据/会话/草稿与旧异步回写。
  if (routeInvite && routeInvite !== invite) {
    authEpoch.current += 1
    sendLock.current = false
    setInvite(routeInvite)
    setCredential(null)
    setSession(null)
    setDisplayName('')
    setDraft('')
    setCursor(0)
    setOlder(false)
    setNotice('')
    setError('')
    setLoading(true)
    setBusy(false)
  }

  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
      authEpoch.current += 1
    }
  }, [])

  // Invite tokens are accepted only once, then immediately removed from browser history.
  // A fresh invite also discards any previously stored scoped credential before it can be used.
  useEffect(() => {
    if (invite) api.clear()
    if (invite) replaceRoute('participant')
  }, [invite, api])

  const revokeLocalAccess = () => {
    authEpoch.current += 1
    api.clear()
    setCredential(null)
    setSession(null)
    setDraft('')
    setDisplayName('')
    setNotice('')
    setCursor(0)
    setOlder(false)
    setLoading(false)
    setBusy(false)
    sendLock.current = false
    setError(t('你已无法访问这个会话。'))
    setInvite(null)
  }

  const loadSession = async (current: ParticipantCredential, before?: string) => {
    const epoch = authEpoch.current
    try {
      const next = await api.session(current, { limit: 50, before })
      if (!alive.current || authEpoch.current !== epoch) return
      if (next.session_id !== current.sessionId || !Array.isArray(next.messages) ||
          typeof next.server_cursor !== 'number' || !Number.isSafeInteger(next.server_cursor) || next.server_cursor < 0) {
        throw new Error('participant_scope_mismatch')
      }
      if (before) setSession((old) => old && old.session_id === next.session_id
        ? { ...next, messages: [...next.messages, ...old.messages] }
        : next)
      else setSession(next)
      setOlder(next.has_more)
      if (!before) setCursor(next.server_cursor)
      setError('')
      setLoading(false)
    } catch (e) {
      if (!alive.current || authEpoch.current !== epoch) return
      if (participantRevoked(e)) revokeLocalAccess()
      else setError(participantError(e))
      setLoading(false)
    }
  }

  useEffect(() => {
    if (!credential && !invite) {
      setLoading(false)
      setError((current) => current || t('请使用邀请链接加入这个会话。'))
      return
    }
    if (credential) void loadSession(credential)
  // Initial load is intentionally keyed to the bound credential, not draft/input state.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [credential?.participantId])

  useEffect(() => {
    if (!credential || !session) return
    let stopped = false
    let nextCursor = cursor
    const epoch = authEpoch.current
    const poll = async () => {
      while (!stopped && alive.current && authEpoch.current === epoch) {
        try {
          const result = await api.events(credential, nextCursor)
          if (stopped || !alive.current || authEpoch.current !== epoch) return
          nextCursor = Math.max(nextCursor, result.cursor)
          setCursor(nextCursor)
          if (result.revoked) { revokeLocalAccess(); return }
          if (result.events.some((event) => event.event === 'changed' || event.type === 'changed')) {
            await loadSession(credential)
          }
        } catch (e) {
          if (stopped || !alive.current || authEpoch.current !== epoch) return
          if (participantRevoked(e)) { revokeLocalAccess(); return }
          await new Promise((resolve) => setTimeout(resolve, 1500))
        }
      }
    }
    void poll()
    return () => { stopped = true }
  // Refresh session state is driven by the currently bound participant only.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [credential?.participantId, credential?.accessToken, session?.session_id])

  useEffect(() => {
    if (!session) return
    endRef.current?.scrollIntoView({ block: 'end', behavior: 'smooth' })
  }, [session?.messages.length])

  const redeem = async () => {
    if (busy || !invite || !displayName.trim()) return
    const epoch = authEpoch.current
    setBusy(true)
    setError('')
    let joined = false
    try {
      const next = await api.redeem(invite, displayName, () => alive.current && authEpoch.current === epoch)
      if (!alive.current || authEpoch.current !== epoch) return
      setCredential(next)
      setDisplayName(next.displayName)
      setNotice(t('已加入会话。'))
      setInvite(null)
      setLoading(true)
      joined = true
      // The scoped credential is in sessionStorage. The one-time invite is no longer in the URL.
      replaceRoute('participant')
    } catch (e) {
      if (!alive.current || authEpoch.current !== epoch) return
      setError(participantError(e))
    } finally {
      if (alive.current && authEpoch.current === epoch) {
        setBusy(false)
        if (!joined) setLoading(false)
      }
    }
  }

  const send = async () => {
    if (!credential || !draft.trim() || sendLock.current) return
    const epoch = authEpoch.current
    sendLock.current = true
    setBusy(true)
    setError('')
    const text = draft.trim()
    const clientMessageId = localMessageId()
    const optimistic: ParticipantMessage = {
      message_id: clientMessageId,
      role: 'user',
      text,
      created_at: Date.now(),
      sender: { display_name: credential.displayName, role: 'participant' },
      queued: true,
    }
    setSession((old) => old ? { ...old, messages: [...old.messages, optimistic] } : old)
    setDraft('')
    try {
      const ack = await api.send(credential, clientMessageId, text)
      if (!alive.current || authEpoch.current !== epoch) return
      if (ack.session_id !== credential.sessionId) throw new Error('participant_scope_mismatch')
      setNotice(ack.queued ? t('消息已排队。') : '')
      await loadSession(credential)
    } catch (e) {
      if (!alive.current || authEpoch.current !== epoch) return
      if (participantRevoked(e)) revokeLocalAccess()
      else {
        setSession((old) => old ? { ...old, messages: old.messages.filter((m) => m.message_id !== clientMessageId) } : old)
        setDraft(text)
        setError(participantError(e))
      }
    } finally {
      if (alive.current && authEpoch.current === epoch) {
        sendLock.current = false
        setBusy(false)
      }
    }
  }

  if (!credential) {
    if (!invite) return <PageState kind="info" graceMs={0} title={t('需要会话邀请')} text={error || t('请打开邀请人发送的会话链接。')} fill="screen" />
    return (
      <div className="page-inner" style={{ maxWidth: 560 }}>
        <section className="card sq stack" aria-labelledby="participant-join-title">
          <div>
            <p className="t-caption">{t('Familiar · 参与者')}</p>
            <h1 id="participant-join-title" className="t-section">{t('加入共享会话')}</h1>
            <p className="t-body">{t('加入后，你可以查看这个会话并发送消息。消息会由同一个 Familiar 助手处理。')}</p>
          </div>
          <label className="stack" style={{ gap: 6 }}>
            <span className="t-caption">{t('你的显示名称')}</span>
          <input className="input sq" autoComplete="nickname" maxLength={64} value={displayName}
              disabled={busy} onChange={(event) => setDisplayName(event.target.value)} />
          </label>
          {error && <p className="err-inline sq" role="alert">{error}</p>}
          <button className="btn primary" disabled={busy || !displayName.trim()} aria-busy={busy} onClick={() => void redeem()}>
            {busy ? t('正在加入…') : t('加入会话')}
          </button>
        </section>
      </div>
    )
  }

  if (loading && !session) return <PageState kind="connecting" graceMs={0} title={t('正在打开共享会话')} fill="screen" />
  if (!session) return <PageState kind="error" graceMs={0} title={t('无法打开共享会话')} text={error} action={t('重试')} onAction={() => { setLoading(true); void loadSession(credential) }} fill="screen" />

  return (
    <div className="page-inner" style={{ maxWidth: 920, height: '100%', boxSizing: 'border-box', display: 'flex', flexDirection: 'column' }}>
      <header className="stack" style={{ gap: 6, paddingBottom: 16 }}>
        <p className="t-caption">{t('共享会话 · 你以参与者身份加入')}</p>
        <h1 className="t-section">{session.title || t('Familiar 会话')}</h1>
      </header>
      <section className="stack" style={{ flex: 1, overflowY: 'auto', alignItems: 'stretch', gap: 12 }} aria-label={t('会话消息')} role="log" aria-live="polite">
        {older && <button className="btn sm" disabled={busy} onClick={() => {
          const first = session.messages[0]
          if (first) void loadSession(credential, first.message_id)
        }}>{t('查看更早消息')}</button>}
        {session.messages.map((message) => (
          <ParticipantMessageView
            key={message.message_id}
            message={message}
            credential={credential}
            api={api}
            onRevoked={revokeLocalAccess}
          />
        ))}
        <div ref={endRef} />
      </section>
      {notice && <p className="t-caption" role="status" aria-live="polite">{notice}</p>}
      {error && <p className="err-inline sq" role="alert">{error}</p>}
      <form className="stack" style={{ paddingTop: 12 }} onSubmit={(event) => { event.preventDefault(); void send() }}>
        <label className="stack" style={{ gap: 6 }}>
          <span className="t-caption">{t('以 {0} 的身份发言', credential.displayName)}</span>
          <textarea className="input sq" rows={3} maxLength={60_000} value={draft} disabled={busy}
            onChange={(event) => setDraft(event.target.value)} placeholder={t('发送消息给这个会话')} />
        </label>
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button className="btn primary" type="submit" disabled={busy || !draft.trim()}>{busy ? t('正在发送…') : t('发送')}</button>
        </div>
      </form>
    </div>
  )
}
