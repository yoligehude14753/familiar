// 成员 /p/:pid/members（T-132）：成员列表（身份、设备数、状态）+ 邀请入口。
// 身份只有两档（规范 §2.2 契约 A / REV-02）：能改（write）/ 只能看（read）；增删成员、删项目、改策略归项目拥有者，
// 这里不给「管理者 / 参与编辑 / 只做检视 / 访客」这些档位——它们之间没有真实差别，只会让人以为被分级监视。
// 项目内 100% 全共享：会话、版本、检视报告对项目成员一律可见，没有「仅自己可见 / 降级为私有」这类开关。
// 先建立团队邀请，再把预建成员绑定到当前项目，完成后才显示一次性链接。
// 数据：projects.members.list（真实方法名）。后端没接时出错误态，不摆假成员。
import { useState } from 'react'
import { replaceRoute, useCore, useQuery } from '../lib/core'
import { createProjectInvite, invitationError } from '../lib/teamInvite'
import { copyNow } from '../lib/clipboard'
import { Icon } from '../components/Icon'
import { Dialog, Empty, RadioMark, toast } from '../components/ui'
import { t } from '../lib/i18n'
import { fmtWhen, groupLink, groupRpc, memberName, projectMembersChanged, useGroupQuery, type MemberRow, type Role } from '../lib/group'
import { isNoPermission, memberStatusLabel, roleHint, roleLabel, GL } from '../lib/groupI18n'
import { GroupError, GroupForbidden, GroupShell, LoadingCards } from './ProjectHome'

/** 能邀请的两档（拥有者只能有一个，不给选；成员管理也只在拥有者手里） */
type InviteRole = Exclude<Role, 'owner'>
const INVITABLE: InviteRole[] = ['write', 'read']

export function ProjectMembers({ pid }: { pid: string }) {
  const c = useCore()
  // 刷新靠 `project.updated{change:"members"}`（成员增减 / 角色变化 / 兑换邀请的唯一发布点，见 projectMembersChanged）。
  // 原来那行还订着 `member.updated`：proto/events.json 里没有这个事件、Core 里也没有发布点，等于是个永远不会触发的订阅。
  const q = useGroupQuery('projects.members.list', { project_id: pid }, (req) => groupRpc.listMembers(req, pid),
    ['project.updated'], (e) => projectMembersChanged(e.payload, pid))
  const me = useQuery<{ me: { member_id: string } }>('member.me', {}, ['modules.updated'])
  const canInvite = me.data?.me?.member_id === 'mem_owner'
  const [invite, setInvite] = useState(false)
  const [role, setRole] = useState<InviteRole>('write')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [link, setLink] = useState<{ url: string; expires: string | number | null } | null>(null)
  const rows = q.data?.items ?? []

  if (isNoPermission(q.errorCode)) {
    return <div className="page-inner"><GroupForbidden code={q.errorCode} onBack={() => replaceRoute('projects')} /></div>
  }

  const openInvite = () => { setLink(null); setError(''); setInvite(true) }
  const makeInvite = async () => {
    if (busy || !canInvite) return
    setBusy(true)
    setLink(null)
    setError('')
    try {
      const made = await createProjectInvite(c, pid, role)
      setLink(made)
      q.refetch()
    } catch (e) {
      setError(invitationError(e))
    } finally { setBusy(false) }
  }

  const copy = (url: string) => {
    copyNow(url).then(
      () => toast(t('已复制链接'), { tone: 'ok' }),
      () => toast(t('没能复制，长按链接手动复制'), { tone: 'bad' }),
    )
  }

  return (
    <GroupShell
      title={GL.members}
      sub={q.data ? t('共 {0} 位', rows.length) : null}
      onBack={() => replaceRoute(groupLink.project(pid))}
      actions={canInvite && <button className="btn sm primary" onClick={openInvite}><Icon name="plus" size={14} />{t('邀请成员')}</button>}
    >
      <div className="card sq flat row" style={{ gap: 8 }}>
        <Icon name="user" size={16} />
        <span className="t-caption grow">{t('项目内全共享：版本、会话、检视报告成员都能看；成员管理归项目拥有者。')}</span>
      </div>
      {!q.data && q.error
        ? <GroupError text={q.error} onRetry={q.refetch} />
        : !q.data
          ? <LoadingCards n={3} lines={1} />
          : !rows.length
            ? <Empty title={t('还没有别的成员')} text={canInvite ? t('邀请队友一起查看项目中的版本、会话和检视报告。') : t('请让项目拥有者邀请成员。')}>
              {canInvite && <button className="btn sm" onClick={openInvite}>{t('邀请成员')}</button>}
            </Empty>
            : (
              <section className="card sq" role="list">
                {rows.map((m) => <MemberLine key={m.member_id} m={m} />)}
              </section>
            )}

      {invite && (
        <Dialog title={t('邀请成员')} onClose={() => !busy && setInvite(false)}>
          <p className="t-body" style={{ margin: '0 0 8px' }}>{t('选择成员权限，生成一次性邀请链接。')}</p>
          <div role="radiogroup" aria-label={t('身份')} style={{ marginTop: 8 }}>
            {INVITABLE.map((r) => (
              <button
                key={r}
                role="radio"
                aria-checked={role === r}
                className="row"
                disabled={busy}
                onClick={() => { if (role !== r) { setLink(null); setError(''); setRole(r) } }}
                style={{ gap: 8, width: '100%', textAlign: 'left', background: 'none', border: 0, font: 'inherit', padding: '8px 0' }}
              >
                <RadioMark on={role === r} />
                <span className="grow">
                  <span className="t-body">{roleLabel(r)}</span>
                  <span className="t-caption" style={{ display: 'block' }}>{r === 'read' ? t('能查看项目内容，不能改动文件或发起检视。') : roleHint(r)}</span>
                </span>
              </button>
            ))}
          </div>
          {error && <p className="err-inline sq" role="alert">{error}</p>}
          {link && (
            <div className="card sq flat" style={{ marginTop: 12 }}>
              <div className="t-caption">{t('让队友连接到同一台 Familiar，在「项目」里选择「加入项目」并粘贴此链接。')}</div>
              <div className="t-body" style={{ wordBreak: 'break-all', marginTop: 4 }}>{link.url}</div>
              <div className="row" style={{ gap: 8, marginTop: 8 }}>
                <span className="t-caption grow">
                  {link.expires ? t('{0} 失效', fmtWhen(link.expires)) : null}
                </span>
                <button className="btn sm" onClick={() => copy(link.url)}><Icon name="copy" size={14} />{t('复制')}</button>
              </div>
            </div>
          )}
          <div className="row" style={{ justifyContent: 'flex-end', gap: 8, marginTop: 16 }}>
            <button className="btn" onClick={() => setInvite(false)} disabled={busy}>{t('关闭')}</button>
            <button className="btn primary" onClick={() => void makeInvite()} disabled={busy}>
              {busy ? t('正在生成…') : link ? t('再生成一条') : t('生成邀请链接')}
            </button>
          </div>
        </Dialog>
      )}
    </GroupShell>
  )
}

function MemberLine({ m }: { m: MemberRow }) {
  const off = m.status === 'suspended' || m.status === 'left' || m.status === 'invited'
  return (
    <div role="listitem" className="row wrap" style={{ gap: 8, padding: '8px 0', alignItems: 'baseline' }}>
      <Icon name="user" size={16} />
      <span className="grow ellipsis t-body" title={memberName(m)}>{memberName(m)}</span>
      <span className="chip">{roleLabel(m.role)}</span>
      {m.device_count != null && <span className="chip">{t('{0} 台设备', m.device_count)}</span>}
      <span className={`chip${off ? ' warn' : m.online ? ' ok' : ''}`}>
        {off ? memberStatusLabel(m.status) : m.online ? t('在线') : t('正常')}
      </span>
    </div>
  )
}
