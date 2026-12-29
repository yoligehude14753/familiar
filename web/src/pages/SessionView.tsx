// 原会话 /p/:pid/s/:sid（T-132）：只读会话流，长消息折叠、工具调用可展开。
// 项目内 100% 全共享（规范 §2.2 契约 A / REV-02）：单会话 Private 与「降级为私有」已下线，
// 会话正文对项目成员一律可见，页面上不再有「该会话为私有」这一态——没正文只可能是后端还没补上记录。
// 数据：sessions.read（真实方法名，project/policy.py 里登记为 SESSION_READ）。后端没接时出错误态。
import { useState } from 'react'
import { replaceRoute } from '../lib/core'
import { Icon } from '../components/Icon'
import { Empty } from '../components/ui'
import { t } from '../lib/i18n'
import { stepAction } from '../lib/trace'
import { fmtWhen, groupLink, groupRpc, scrub, useGroupQuery, type SessionMessage, type SessionRead } from '../lib/group'
import { isNoPermission } from '../lib/groupI18n'
import { GroupError, GroupForbidden, GroupShell, LoadingCards, SectionTitle } from './ProjectHome'

/** 超过这个长度的消息先折叠（够看三行，点开看全文） */
const CLAMP = 280

export function SessionView({ pid, sid }: { pid: string; sid: string }) {
  const q = useGroupQuery<SessionRead>('sessions.read', { project_id: pid, session_id: sid }, (req) => groupRpc.readSession(req, pid, sid), [])
  const back = () => replaceRoute(groupLink.project(pid))
  const d = q.data
  const msgs = d?.messages ?? []

  if (isNoPermission(q.errorCode)) {
    return <div className="page-inner"><GroupForbidden code={q.errorCode} onBack={() => replaceRoute(groupLink.project(pid))} /></div>
  }

  return (
    <GroupShell
      title={t('原会话')}
      sub={d?.session ? [d.session.title, d.session.member_name, fmtWhen(d.session.at)].filter(Boolean).join(' · ') : null}
      onBack={back}
      actions={<button className="btn sm ghost" onClick={q.refetch}><Icon name="refresh" size={14} />{t('刷新')}</button>}
    >
      {!d && q.error
        ? <GroupError text={q.error} onRetry={q.refetch} />
        : !d
          ? <LoadingCards n={3} lines={2} />
          : !msgs.length
              ? <Empty title={t('这段会话没有留下正文')} text={t('可能是当时的记录还没有补上，或者内容已经被隐去。')} />
              : (
                <>
                  <SectionTitle right={<span className="t-caption">{t('只读，不能改')}</span>}>{t('当时的对话')}</SectionTitle>
                  <div className="t-caption">{t('项目内全共享：这段会话项目成员都能看。')}</div>
                  <div className="stack" role="log" aria-label={t('当时的对话')}>
                    {msgs.map((m, i) => <MessageRow key={i} m={m} first={i === 0} />)}
                  </div>
                </>
              )}
    </GroupShell>
  )
}

/** 一条消息：首轮指令标出来（30 秒看懂第 5 步要一眼看到它）；长的折叠；工具调用折叠成一行可展开 */
function MessageRow({ m, first }: { m: SessionMessage; first: boolean }) {
  const [open, setOpen] = useState(false)
  const text = scrub(m.text)
  const long = text.length > CLAMP
  const shown = open || !long ? text : text.slice(0, CLAMP) + '…'

  if (m.role === 'tool') {
    const name = m.tool?.name ? stepAction({ name: m.tool.name }) : t('工具调用')
    return (
      <div className="card sq flat">
        <button
          className="row"
          onClick={() => setOpen((x) => !x)}
          aria-expanded={open}
          style={{ gap: 8, width: '100%', textAlign: 'left', background: 'none', border: 0, font: 'inherit', padding: 0 }}
        >
          <Icon name="tool" size={16} />
          <span className="grow ellipsis t-body" title={name}>{name}</span>
          <span className="t-caption">{fmtWhen(m.at)}</span>
          <Icon name="expand" size={14} />
        </button>
        {open && (
          <div style={{ marginTop: 8 }}>
            {m.tool?.args != null && (
              <>
                <div className="t-caption">{t('传了什么')}</div>
                <pre className="t-caption" style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word', margin: '2px 0 8px' }}>{pretty(m.tool.args)}</pre>
              </>
            )}
            {m.tool?.result != null && (
              <>
                <div className="t-caption">{t('拿回什么')}</div>
                <pre className="t-caption" style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word', margin: '2px 0 0' }}>{pretty(m.tool.result)}</pre>
              </>
            )}
            {text && <div className="t-body" style={{ marginTop: 8, whiteSpace: 'pre-wrap' }}>{text}</div>}
          </div>
        )}
      </div>
    )
  }

  const mine = m.role === 'user'
  return (
    <div className="card sq">
      <div className="row" style={{ gap: 8, alignItems: 'baseline' }}>
        <span className="chip accent">{mine ? t('发起的人') : m.role === 'system' ? t('系统记录') : 'mili'}</span>
        {first && mine && <span className="chip warn">{t('第一轮指令')}</span>}
        <span className="grow" />
        <span className="t-caption">{fmtWhen(m.at)}</span>
      </div>
      <div className="t-body" style={{ marginTop: 6, whiteSpace: 'pre-wrap' }}>{shown}</div>
      {long && (
        <button className="btn sm ghost" style={{ marginTop: 6 }} onClick={() => setOpen((x) => !x)}>
          {open ? t('收起') : t('看全文')}
        </button>
      )}
    </div>
  )
}

/** 工具参数/结果可能很大：对象转成缩进文本，字符串原样，其余 String() */
function pretty(v: unknown): string {
  if (typeof v === 'string') return v.length > 4000 ? v.slice(0, 4000) + '…' : v
  try { return JSON.stringify(v, null, 2).slice(0, 4000) } catch { return String(v) }
}
