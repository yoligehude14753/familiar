// 产物回收站（#/trash，ART-05）：从产物页头部「回收站」图标进入；每行可恢复或彻底删除。
// 数据：trash.list，收到 artifacts.updated 重拉。版式同 Archived 页。
import { useState } from 'react'
import { go, useConn, useCore, useQuery } from '../lib/core'
import { t } from '../lib/i18n'
import { errorText } from '../lib/errors'
import { Icon } from '../components/Icon'
import { Dialog, Empty, ErrorState, PageState, Skeleton, toast } from '../components/ui'

interface TrashedItem {
  artifact_id: string
  title: string
  kind: string
  trashed_at: number   // ms
  purge_after: number  // ms
}

function daysLeft(purgeMs: number): number {
  return Math.max(0, Math.ceil((purgeMs - Date.now()) / 86400000))
}

export function Trash() {
  const c = useCore()
  const conn = useConn()
  const online = conn.state === 'connected' || conn.state === 'local'
  const q = useQuery<{ items: TrashedItem[]; retention_days?: number }>('trash.list', {}, ['artifacts.updated'])
  const list = q.data?.items ?? []
  const days = q.data?.retention_days // 保留天数由 Core 给（旧 Core 没给就不写天数）
  const back = () => go('artifacts')

  const [confirm, setConfirm] = useState<TrashedItem | null>(null)
  const [busy, setBusy] = useState(false)

  const restore = async (item: TrashedItem) => {
    if (busy || !online) return
    setBusy(true)
    try {
      await c.request('trash.restore', { artifact_id: item.artifact_id })
      toast(t('已恢复'), { tone: 'ok' })
      q.refetch()
    } catch (e) {
      const code = (e as { code?: string }).code
      toast(errorText(e, t('没能恢复，稍后再试'), { gone: t('这个产物的文件已经不在了，无法恢复。'), not_found: t('这个产物已删除') }), { tone: 'bad' })
      if (code === 'gone' || code === 'not_found') q.refetch()
    } finally {
      setBusy(false)
    }
  }

  const purge = async () => {
    if (!confirm || busy || !online) return
    setBusy(true)
    try {
      await c.request('artifacts.remove', { artifact_id: confirm.artifact_id })
      setConfirm(null)
      toast(t('已彻底删除'), { tone: 'ok' })
      q.refetch()
    } catch {
      setConfirm(null)
      toast(t('没能删除，稍后再试'), { tone: 'bad' })
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="page-inner">
      <div className="content-col archived-page">
        <div className="cn-head">
          <button className="set-back" onClick={back} aria-label={t('返回')} title={t('返回')}><Icon name="back" /></button>
          <h1 className="t-card-title">{t('回收站')}</h1>
          <span aria-hidden />
        </div>
        {days != null && <p className="t-caption mdl-hint">{t('删掉的产物在这里保留 {0} 天，期间随时可以恢复；到期后自动彻底删除。', days)}</p>}
        {!online && !q.data ? <PageState kind="offline" title={t('现在连不上 Familiar，连上后会自动刷新。')} />
          : q.error && !q.data ? <ErrorState page onRetry={q.refetch} />
          : !q.data ? <Skeleton n={3} lines={0} />
          : list.length === 0 ? <div className="archived-empty"><Empty icon="trash" title={t('回收站是空的')} text={days != null ? t('在产物页删掉的产物会先放到这里，{0} 天内可以恢复。', days) : t('在产物页删掉的产物会先放到这里，可以恢复。')} /></div>
          : (
            <div className="archived-list">
              {list.map((item) => (
                <div key={item.artifact_id} className="archived-row sq">
                  <span className="archived-open grow">
                    <span className="t-body ellipsis">{item.title || t('未命名')}</span>
                    <span className="t-caption archived-sub">
                      {daysLeft(item.purge_after) > 0
                        ? t('{0} 天后自动删除', daysLeft(item.purge_after))
                        : t('即将自动删除')}
                    </span>
                  </span>
                  <button className="icon-btn" disabled={busy || !online} onClick={() => restore(item)} aria-label={t('恢复')} title={t('恢复')}>
                    <Icon name="unarchive" />
                  </button>
                  <button className="icon-btn" disabled={busy || !online} onClick={() => setConfirm(item)} aria-label={t('彻底删除')} title={t('彻底删除')}>
                    <Icon name="trash" />
                  </button>
                </div>
              ))}
            </div>
          )}
      </div>

      {confirm && (
        <Dialog title={t('彻底删除"{0}"？', confirm.title || t('未命名'))} onClose={() => !busy && setConfirm(null)}>
          <p className="t-body" style={{ margin: '0 0 16px' }}>{t('彻底删除后不能恢复，生成的文件也会一起删掉。')}</p>
          <div className="row" style={{ justifyContent: 'flex-end', gap: 8 }}>
            <button className="btn" onClick={() => setConfirm(null)} disabled={busy}>{t('取消')}</button>
            <button className="btn danger" onClick={purge} disabled={busy || !online}>{t('删除')}</button>
          </div>
        </Dialog>
      )}
    </div>
  )
}
