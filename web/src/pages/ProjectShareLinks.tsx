// 项目页为可编辑成员提供只读链接的创建与撤销。
// <ProjectShareLinks key={pid} pid={pid} restricted={...} />，按项目重置一次性显示的地址。
// 使用 shares.create/list/revoke。只读页面直接向同一站点请求项目数据，不经过设备登录。
import { useState } from 'react'
import { Dialog, ErrorState, toast } from '../components/ui'
import { urlKind } from '../lib/client'
import { copyNow } from '../lib/clipboard'
import { useCore } from '../lib/core'
import { errorText, userError } from '../lib/errors'
import { fmtWhen, groupLink, useGroupQuery } from '../lib/group'
import { groupErrorText, isNoPermission } from '../lib/groupI18n'
import { t } from '../lib/i18n'

interface LinkRow {
  link_id: string
  expires_at?: string | null
  created_at?: string
  hits: number
}

// 不把带设备凭据、查询参数或中继路径的 URL 拼到给访客的地址里。
function guestOrigin(base: string): string | null {
  try {
    const url = new URL(base)
    if (!['http:', 'https:'].includes(url.protocol) || url.pathname !== '/' || url.username || url.password
      || url.search || url.hash || url.hostname === '0.0.0.0' || url.hostname === '[::]') return null
    return url.origin
  } catch { return null }
}

export function ProjectShareLinks({ pid, restricted }: { pid: string; restricted: boolean }) {
  const client = useCore()
  const origin = guestOrigin(client.session.base)
  const kind = origin && urlKind(origin)
  const [ask, setAsk] = useState<'create' | LinkRow | null>(null)
  const [made, setMade] = useState<{ id: string; url: string } | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const links = useGroupQuery<LinkRow[]>('shares.list', { project_id: pid, live_only: true }, async (req) => {
    const response = await req('shares.list', { project_id: pid, live_only: true }) as { shares?: { items?: LinkRow[] } }
    if (!Array.isArray(response?.shares?.items)) throw new Error('bad_shape')
    return response.shares.items
  }, ['sync.state'])
  const createAllowed = !restricted && !!origin && kind !== 'local' && !client.viaRelay()
  const confirm = async () => {
    if (!ask || busy) return
    setBusy(true)
    setError('')
    try {
      if (ask === 'create') {
        if (!createAllowed) return
        const link = await client.request<{ link_id: string; tok: string }>('shares.create', {
          project_id: pid, scope: 'project', ttl_s: 7 * 86400,
        })
        if (!link?.link_id || !link.tok) throw new Error('bad_shape')
        setMade({ id: link.link_id, url: `${origin}/#/${groupLink.shared(link.tok)}` })
      } else {
        const r = await client.request<{ revoked: boolean; reason?: string }>('shares.revoke', { project_id: pid, link_id: ask.link_id })
        if (!r?.revoked && r?.reason !== 'already_revoked' && r?.reason !== 'not_found') throw new Error('bad_shape')
        if (made?.id === ask.link_id) setMade(null)
        toast(t('这条只读链接已失效。'), { tone: 'ok' })
      }
      setAsk(null)
      links.refetch()
    } catch (e) {
      const code = (e as { code?: string })?.code
      setError(errorText(e, isNoPermission(code) ? groupErrorText(code) : userError(e), {
        project_restricted: t('受限项目不能创建访客链接。'),
      }))
    } finally { setBusy(false) }
  }
  const open = (value: 'create' | LinkRow) => { setError(''); setAsk(value) }
  return (
    <section className="card sq stack">
      <div className="row wrap" style={{ gap: 8 }}>
        <h2 className="t-section grow">{t('只读链接')}</h2>
        {createAllowed && <button className="btn sm" onClick={() => open('create')}>{t('创建只读链接')}</button>}
      </div>
      {restricted
        ? <div className="t-caption">{t('受限项目不能创建访客链接。')}</div>
        : !createAllowed
          ? <div className="t-caption">{t('请通过访客也能访问的 Familiar 网页地址打开此项目，再创建链接。')}</div>
          : <div className="t-caption">{t('接收者需要能访问 {0}。链接只在创建后显示一次。', origin)}</div>}
      {links.error && <ErrorState compact text={links.error} onRetry={links.refetch} />}
      {made && !restricted && (links.loading || !links.data || links.data.some((row) => row.link_id === made.id)) && (
        <div className="row wrap" style={{ gap: 8 }}>
          <span className="chip">#{made.id.slice(-6)}</span>
          <input className="input grow" readOnly aria-label={t('只读链接')} value={made.url} onFocus={(e) => e.target.select()} />
          <button className="btn sm" onClick={() => void copyNow(made.url).then(
            () => toast(t('已复制链接'), { tone: 'ok' }),
            () => toast(t('没能复制，长按链接手动复制'), { tone: 'bad' }),
          )}>{t('复制')}</button>
        </div>
      )}
      {links.data?.map((row) => (
        <div key={row.link_id} className="row wrap" style={{ gap: 8 }}>
          <span className="chip">#{row.link_id.slice(-6)}</span>
          <div className="grow t-caption">
            {t('创建于 {0} · 访问 {1} 次', fmtWhen(row.created_at), row.hits)}
            {row.expires_at && <div>{t('到期时间 {0}', fmtWhen(row.expires_at))}</div>}
          </div>
          <button className="btn sm ghost" onClick={() => open(row)}>{t('撤销链接')}</button>
        </div>
      ))}
      {ask && (
        <Dialog title={ask === 'create' ? t('创建只读链接') : t('撤销链接')} onClose={() => { if (!busy) setAsk(null) }}>
          <p className="t-body">{ask === 'create'
            ? t('链接有效期为 7 天。持有链接的人无需登录，即可查看项目成员、版本、任务指令和已归档的会话，下载交付物。请先确认这些内容可以分享。')
            : t('确定撤销创建于 {0} 的链接？持有它的人将无法再通过这条链接打开项目。', `${fmtWhen(ask.created_at)} · #${ask.link_id.slice(-6)}`)}</p>
          {error && <div className="t-caption error-text" role="alert">{error}</div>}
          <div className="row" style={{ gap: 8, justifyContent: 'flex-end' }}>
            <button className="btn" disabled={busy} onClick={() => setAsk(null)}>{t('取消')}</button>
            <button className="btn primary" disabled={busy || (ask === 'create' && !createAllowed)} onClick={() => void confirm()}>
              {ask === 'create' ? t('确认创建') : t('确认撤销')}
            </button>
          </div>
        </Dialog>
      )}
    </section>
  )
}
