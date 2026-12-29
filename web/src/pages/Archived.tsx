// 已归档的旁聊（#/archived，sessions-rpc W-04）：从侧栏「旁聊」分区的归档图标进入；每行可恢复或删除，点行只读打开（在里面发消息会自动恢复）。
// 数据：sessions.list {archived:true}，收到 sessions.updated 重拉。Muse 这一页未取证，版式按本 app 其他页、文字居左。
// 群聊（groups 模块开着时）另起一栏：归档的群只在群上有一份状态（groups.archive 同时把会话标成 archived），
// 这一栏只给恢复（groups.unarchive），不给删除——删群不在这一页做。
import { go, useCore } from '../lib/core'
import { router } from '../lib/router'
import { when } from '../lib/format'
import { secondsForRepeatedMinutes } from '../lib/devices'
import { t } from '../lib/i18n'
import { Icon } from '../components/Icon'
import { Empty, ErrorState, Skeleton, toast, transition } from '../components/ui'
import { FAIL, useSessionActions, useSessionList } from '../components/SessionActions'
import { useGroups, type Group } from '../lib/bots'

type ArchiveRow = { archived_at?: number | null; updated_at: number | string }
const archiveAt = ({ archived_at, updated_at }: ArchiveRow) => archived_at && archived_at > 0 ? archived_at : updated_at

export function archiveTime(row: ArchiveRow, seconds = '') {
  const at = archiveAt(row)
  const label = at && when(at)
  if (!label) return ''
  return row.archived_at && row.archived_at > 0 ? t('归档于 {0}', label + seconds) : t('最后更新 {0}', label + seconds)
}

export function Archived() {
  const q = useSessionList(true)
  const seconds = secondsForRepeatedMinutes(q.rows.map(archiveAt))
  const retentionDays = q.data?.personal_retention_days ?? 0
  const a = useSessionActions()
  const core = useCore()
  const groups = useGroups(true)
  const archivedGroups: Group[] = (groups.data ?? []).filter((g) => g.archived)
  const restoreGroup = async (g: Group) => {
    try { await core.request('groups.unarchive', { group_id: g.group_id }); await groups.refetch(); toast(t('已恢复'), { tone: 'ok' }) } catch { toast(FAIL(), { tone: 'bad' }) }
  }
  const back = () => router.back({ page: 'chat' })
  const empty = q.rows.length === 0 && archivedGroups.length === 0
  return (
    <div className="page-inner">
      <div className="content-col archived-page">
        <div className="cn-head">
          <button className="set-back" onClick={back} aria-label={t('返回')} title={t('返回')}><Icon name="back" /></button>
          <h1 className="t-card-title">{t('已归档的聊天')}</h1>
          <span aria-hidden />
        </div>
        {q.error && !q.data ? <ErrorState page onRetry={q.refetch} />
          : !q.data ? <Skeleton n={3} lines={0} />
          : empty ? <div className="archived-empty"><Empty icon="archive" text={t('还没有已归档的旁聊')} /></div>
          : <>
            {q.rows.length > 0 && (
              <div className="archived-list">
                {retentionDays > 0 && <p className="t-caption archived-retention">{t('个人旁聊归档 {0} 天后自动删除', retentionDays)}</p>}
                {q.rows.map((s, i) => (
                  <div key={s.session_id} className="archived-row sq">
                    <button className="archived-open grow" onClick={() => transition(() => go('chat', { s: s.session_id }))}>
                      <span className="t-body ellipsis">{s.title || t('未命名')}</span>
                      <span className="t-caption archived-sub ellipsis">{archiveTime(s, seconds[i])}</span>
                      {seconds[i] && s.snippet && s.snippet !== s.title && <span className="t-caption archived-sub ellipsis">{s.snippet}</span>}
                    </button>
                    <button className="icon-btn" onClick={() => a.restore(s)} aria-label={t('恢复')} title={t('恢复')}><Icon name="unarchive" size={18} /></button>
                    <button className="icon-btn" onClick={() => a.remove(s)} aria-label={t('删除')} title={t('删除')}><Icon name="trash" size={18} /></button>
                  </div>
                ))}
                {q.next}
              </div>
            )}
            {archivedGroups.length > 0 && (
              <div className="archived-list">
                <p className="t-caption archived-retention">{t('已归档的群聊')}</p>
                {archivedGroups.map((g) => (
                  <div key={g.group_id} className="archived-row sq">
                    <span className="grow t-body ellipsis">{g.display_name}</span>
                    <button className="icon-btn" onClick={() => restoreGroup(g)} aria-label={t('恢复')} title={t('恢复')}><Icon name="unarchive" size={18} /></button>
                  </div>
                ))}
              </div>
            )}
          </>}
      </div>
      {a.dialog}
    </div>
  )
}
