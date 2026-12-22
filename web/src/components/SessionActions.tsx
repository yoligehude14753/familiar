// 旁聊管理（sessions-rpc W-03/W-04）：置顶、重命名、标未读/已读、归档（可撤销）、恢复、删除（确认框）。侧栏行菜单和已归档页共用。
// 用法：const a = useSessionActions(); a.archive(s); …；把 a.dialog 渲染出来（删除确认框）。
// 失败一律显示通用文案，不上屏 Core 原始错误串。
import { useEffect, useRef, useState } from 'react'
import { go, useCore, useEvents, useQuery } from '../lib/core'
import { bootSet } from '../lib/bootCache'
import { cacheKey, queryCache } from '../lib/jobs'
import type { Session } from '../lib/types'
import type { CoreClient } from '../lib/client'
import { t } from '../lib/i18n'
import { Dialog, toast } from './ui'

const SIDE_BATCH = 30
type SessionList = { sessions: Session[]; truncated?: boolean; personal_retention_days?: number }

/** 首次请求保留 sessions.list({}) 的启动缓存。Core 只支持 limit，收到 truncated 才扩大查询范围。 */
export function useSessionList(archived: boolean, mainId?: string | null) {
  const core = useCore()
  const [shown, setShown] = useState(SIDE_BATCH)
  const [limit, setLimit] = useState<number>()
  const query = useQuery<SessionList>('sessions.list', { archived: archived || undefined, limit }, ['sessions.updated'])
  const [beforeMore, setBeforeMore] = useState<SessionList | null>(null)
  const [manual, setManual] = useState(false)
  useEvents(['sessions.updated', '_connected'], () => setBeforeMore(null))
  // 只在扩容回包被减半时保留原列表。普通刷新与重连必须接受服务端的删除和归档。
  const shrunk = !!(beforeMore && query.data?.truncated && query.data.sessions.length < beforeMore.sessions.length)
  const data = shrunk ? beforeMore : query.data
  useEffect(() => {
    if (query.error) { setBeforeMore(null); return }
    if (!data || query.loading || query.data === beforeMore) return
    setBeforeMore(null)
    if (shrunk) {
      query.setData(data)
      setLimit(data.sessions.length)
      setManual(true)
    } else if (limit) {
      // 扩大范围后事件只刷新带 limit 的查询，不能让下次挂载先读到旧的首批。
      queryCache.delete(cacheKey('sessions.list', JSON.stringify(archived ? { archived: true } : {})))
      if (!archived) bootSet(core.session?.owner_id, 'sessions', data.sessions)
    }
  }, [query.data, query.loading, query.error, shrunk, limit, archived, core])
  const all = data?.sessions ?? []
  // 群聊归档时 Core 把它的会话也标成 archived（groups.set_archived）：已归档页把群聊单列一栏（恢复走 groups.unarchive、
  // 没有删除），会话这一列不重复画它们
  const rows = all.filter(s => !s.is_primary && s.kind !== 'main' && s.session_id !== mainId && (archived || !s.archived) && (!archived || s.kind !== 'group'))
  const more = shown < rows.length || !!data?.truncated
  const button = useRef<HTMLButtonElement>(null)
  const load = () => {
    if (query.loading) return
    if (query.error) { void query.refetch(); return }
    if (shown >= rows.length) {
      setBeforeMore(query.data)
      setManual(false)
      const next = all.length + SIDE_BATCH
      if (next === limit) void query.refetch()
      else setLimit(next)
    }
    setShown(shown + SIDE_BATCH)
  }
  useEffect(() => {
    const el = button.current
    if (!el || manual || shrunk || query.loading || query.error || typeof IntersectionObserver === 'undefined') return
    const io = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) load()
    }, { root: el.closest('.sb-sides, .page'), rootMargin: '0px 0px 140px' })
    io.observe(el)
    return () => io.disconnect()
  }, [more, shown, rows.length, all.length, manual, shrunk, query.loading, query.error])
  return {
    ...query, data, rows: rows.slice(0, shown),
    next: more && <button ref={button} className="sb-load-more t-caption" disabled={query.loading} onClick={load}>
      {query.loading ? t('加载中…') : query.error ? t('重试') : t('显示更多')}
    </button>,
  }
}

export const FAIL = () => t('没能完成，请稍后再试')
/** 删除前问 Core 还在做什么（session.delete_preview / messages.delete_preview）；问不到就不显示这一行 */
export const doingOf = (c: CoreClient, method: string, params: Record<string, unknown>) =>
  c.request<{ doing?: string[] }>(method, params).then((r) => r.doing ?? []).catch(() => [] as string[])
export const DoingLine = ({ doing }: { doing: string[] }) =>
  doing.length ? <p className="t-body">{t('还在做：{0}，删除会先停下和作废', doing.join(t('、')))}</p> : null
/** 打开确认框时问一次（tasks.delete_preview / goals.delete_preview），有在做的才多出那一行 */
export function DeleteDoing({ method, params }: { method: string; params: Record<string, unknown> }) {
  const c = useCore()
  const [doing, setDoing] = useState<string[]>([])
  const key = JSON.stringify(params)
  useEffect(() => { let on = true; void doingOf(c, method, params).then((d) => { if (on) setDoing(d) }); return () => { on = false } }, [c, method, key]) // eslint-disable-line react-hooks/exhaustive-deps
  return <DoingLine doing={doing} />
}
/** 本端正在删除的会话：Chat.tsx 收到 sessions.updated(deleted) 时跳过自己的回跳与提示，落点和提示由 doDelete 在成功后统一处理 */
export const deletingHere = new Set<string>()

export function useSessionActions() {
  const c = useCore()
  const [confirm, setConfirm] = useState<Session | null>(null)
  const [busy, setBusy] = useState<{ s: Session; n: number } | null>(null)
  const call = (method: string, params: Record<string, unknown>) => c.request(method, params).catch((e) => { toast(FAIL(), { tone: 'bad' }); throw e })
  // 读调用当时的地址，不用渲染时的闭包（await 期间可能已经离开）
  const here = (s: Session) => { const [p, qs] = location.hash.replace(/^#\/?/, '').split('?'); return (p || 'chat') === 'chat' && new URLSearchParams(qs || '').get('s') === s.session_id }
  const id = (s: Session) => ({ session_id: s.session_id })

  const a = {
    pin: (s: Session) => call(s.pinned ? 'session.unpin' : 'session.pin', id(s)).catch(() => {}),
    rename: (s: Session, title: string) => {
      const v = title.trim()
      if (!v || v === s.title) return Promise.resolve()
      return call('session.rename', { ...id(s), title: v }).catch(() => {})
    },
    toggleUnread: (s: Session) => call((s.unread_count ?? 0) > 0 ? 'chat.mark_seen' : 'session.mark_unread', id(s)).catch(() => {}),
    archive: (s: Session) => doArchive(s, false),
    restore: async (s: Session) => {
      try { await call('session.unarchive', id(s)); toast(t('已恢复'), { tone: 'ok' }) } catch { /* 已提示 */ }
    },
    remove: (s: Session) => setConfirm(s),
  }
  // 还有事在做（回复、排着的话、子任务、手机任务、浏览器、工作流）：Core 先回件数，确认后带 confirmed 重发，归档时一起停下
  async function doArchive(s: Session, confirmed: boolean) {
    setBusy(null)
    let r: { archived?: boolean; needs_confirm?: string; busy_count?: number; stopped?: number }
    try { r = (await call('session.archive', { ...id(s), ...(confirmed ? { confirmed: true } : {}) })) || {} } catch { return }
    if (r.needs_confirm === 'busy') { setBusy({ s, n: r.busy_count ?? 1 }); return }
    // 归档的正是当前旁聊：先回主聊天；撤销后回到这条旁聊（拿不准 Muse 落点，自定：撤销 = 回到归档前）
    const was = here(s)
    if (was) go('chat')
    toast(r.stopped ? t('已归档，在做的 {0} 件已停下', r.stopped) : t('已归档'),
      { action: { label: t('撤销'), run: () => { call('session.unarchive', id(s)).then(() => { if (was) go('chat', { s: s.session_id }) }).catch(() => {}) } } })
  }
  const doDelete = async (s: Session) => {
    setConfirm(null)
    deletingHere.add(s.session_id)
    try { await call('session.delete', id(s)) } catch { deletingHere.delete(s.session_id); return }
    // 成功后才离开（失败留在原页）；事件先到也不会再弹第二条提示
    if (here(s)) go('chat')
    toast(t('已删除'), { tone: 'ok' })
    setTimeout(() => deletingHere.delete(s.session_id), 5000)
  }
  const dialog = busy ? (
    <Dialog title={t('归档这条旁聊？')} onClose={() => setBusy(null)}>
      <p className="t-body">{t('这里还有 {0} 件事在做，归档会把它们一起停下。', busy.n)}</p>
      <div className="row" style={{ justifyContent: 'flex-end' }}>
        <button className="btn" onClick={() => setBusy(null)}>{t('取消')}</button>
        <button className="btn danger" onClick={() => doArchive(busy.s, true)}>{t('停下并归档')}</button>
      </div>
    </Dialog>
  ) : confirm && (
    <Dialog title={t('删除这条旁聊？')} onClose={() => setConfirm(null)}>
      <p className="t-body">{t('「{0}」和其中的消息、附件会被永久删除，无法恢复。从这里记下的记忆会移到记忆页的「已撤回」，可以恢复。生成的产物会保留在产物页里。', confirm.title || t('未命名'))}</p>
      <DeleteDoing key={confirm.session_id} method="session.delete_preview" params={id(confirm)} />
      <div className="row" style={{ justifyContent: 'flex-end' }}>
        <button className="btn" onClick={() => setConfirm(null)}>{t('取消')}</button>
        <button className="btn danger" onClick={() => doDelete(confirm)}>{t('删除')}</button>
      </div>
    </Dialog>
  )
  return { ...a, dialog }
}

/** 行菜单项（顺序：置顶、重命名、标未读/已读、归档、删除） */
export function sessionMenuItems(s: Session, a: ReturnType<typeof useSessionActions>, startRename: () => void) {
  return [
    { label: s.pinned ? t('取消置顶') : t('置顶'), onSelect: () => a.pin(s) },
    { label: t('重命名'), onSelect: startRename },
    { label: (s.unread_count ?? 0) > 0 ? t('标为已读') : t('标为未读'), onSelect: () => a.toggleUnread(s) },
    { label: t('归档'), onSelect: () => a.archive(s) },
    { label: t('删除'), danger: true, sep: true, onSelect: () => a.remove(s) },
  ]
}
