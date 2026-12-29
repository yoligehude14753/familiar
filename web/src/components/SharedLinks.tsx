// 设置 › 备份与重置「分享出去的链接」（T-144，DEC-30）：转发出去的只读链接全列在这里（artifacts.shares），每条能复制、能停止分享（artifacts.unshare）。
// 产物进回收站、彻底删除时 Core 已经撤掉，这里不会列出来。
import { go, useCore, useQuery } from '../lib/core'
import { copyNow } from '../lib/clipboard'
import { stopNote, stopSharing } from '../lib/artifactShare'
import { locale, t } from '../lib/i18n'
import { copyFreshSharedLink, sharedLinkUnavailableNote, sharedLinkUrlOf } from '../lib/annualReportShare'
import { Icon } from './Icon'
import { toast } from './ui'

interface Share {
  artifact_id: string; title: string; kind: string; type?: string
  share_url?: string; visitor_url?: string; unavailable?: string
  available?: boolean; copyable?: boolean; shared_at: number
}

const when = (ms: number) => new Date(ms).toLocaleString(locale, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })

export function SharedLinks({ disabled }: { disabled?: boolean }) {
  const c = useCore()
  const q = useQuery<{ shares: Share[] }>('artifacts.shares', {}, ['artifacts.updated', 'network.updated'])
  const list = q.data?.shares ?? []
  const stop = async (s: Share) => {
    const n = stopNote(await stopSharing(c, s.artifact_id))
    toast(n.text, { tone: n.tone })
    void q.refetch()
  }
  const copy = (artifactId: string) => {
    void copyFreshSharedLink(c, artifactId, {
      write: copyNow,
      onCopied: () => toast(t('已复制链接'), { tone: 'ok' }),
      onFailed: () => toast(t('没能复制链接'), { tone: 'bad' }),
    })
  }
  return (
    <>
      <h2 className="t-section">{t('分享出去的链接')}</h2>
      <div className="list-rows sq set-group">
        {list.map((s) => {
          const link = sharedLinkUrlOf(s)
          return (
            <div key={s.artifact_id} className="set-row sna-row" style={{ flexWrap: 'wrap', rowGap: 4 }}>
              <button className="row" style={{ flex: '1 1 272px', minWidth: 0, minHeight: 44, gap: 12, textAlign: 'start' }} onClick={() => go('artifacts', { a: s.artifact_id })}>
                <Icon name="share" size={20} />
                <span className="grow">
                  <span className="t-body" style={{ overflowWrap: 'anywhere' }}>{s.title}</span>
                  <span className="t-caption sna-desc">
                    {link ? t('{0} · 有链接即可免登录查看', when(s.shared_at)) : `${when(s.shared_at)} · ${sharedLinkUnavailableNote(s.unavailable)}`}
                  </span>
                </span>
              </button>
              <div className="row" style={{ marginInlineStart: 'auto' }}>
                <button className="icon-btn" disabled={disabled || !link} aria-label={t('复制链接')} title={t('复制链接')} onClick={() => copy(s.artifact_id)}><Icon name="copy" size={16} /></button>
                <button className="btn sm" disabled={disabled} onClick={() => void stop(s)}>{t('停止分享')}</button>
              </div>
            </div>
          )
        })}
        {!list.length && <div className="set-row sna-row"><span className="grow t-caption sna-desc">{q.loading ? t('正在加载…') : q.error ? t('没加载出来，稍后再试') : t('还没有分享链接')}</span></div>}
      </div>
    </>
  )
}
