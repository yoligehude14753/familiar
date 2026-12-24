// 项目列表 /projects（T-132）：一张卡一个项目 —— 项目名 / 成员 / 当前版本 / 待检视数 / 最后更新。
// 数据：projects.page（真实方法名；projects.list 是同名不同义的云项目老方法，缓存键别再借用它）。后端还没接这个方法、或回执不是这一套形状时出错误态并给「重试」，
// 不把别的同名回执当项目显示，也不摆假项目占位。
import { useState } from 'react'
import { go, useCore, useQuery } from '../lib/core'
import { errorText } from '../lib/errors'
import { useModules } from '../lib/modules'
import { Icon } from '../components/Icon'
import { Dialog, Empty, ErrorState, PageState, Skeleton } from '../components/ui'
import { t } from '../lib/i18n'
import { fmtAgo, fmtWhen, groupLink, groupRpc, memberName, parseGroupRoute, useGroupQuery, type Project, type ProjectKind } from '../lib/group'
import { groupErrorText, isNoPermission, projectKindLabel, roleLabel, GL } from '../lib/groupI18n'
import { MemberChips, SectionTitle } from './ProjectHome'
import { ProjectHome } from './ProjectHome'
import { IterationDetail } from './IterationDetail'
import { ReviewReport } from './ReviewReport'
import { SessionView } from './SessionView'
import { ProjectMembers } from './ProjectMembers'
import { JoinTeam } from './JoinTeam'
import { ProjectCompare } from './ProjectCompare'
import { SharedProject } from './SharedProject'

/**
 * Group 的 7 个路由在这里分发（地址解析在 lib/group.ts）。
 * 为什么分发不写在 App.tsx：App.tsx 是首屏入口，它 import 谁谁就进首包；把分发放这儿，
 * lib/group.ts 与 7 个页面一起留在按需加载的块里（首屏 gzip 不涨，bundle_budget.json 那道门禁不受影响）。
 */
export function GroupRoutePage({ page }: { page: string }) {
  const g = parseGroupRoute(page)
  if (!g) return null
  switch (g.kind) {
    case 'projects': return <Projects />
    case 'project': return <ProjectHome pid={g.pid} />
    case 'iteration': return <IterationDetail pid={g.pid} it={g.it} />
    case 'review': return <ReviewReport pid={g.pid} it={g.it} />
    case 'session': return <SessionView pid={g.pid} sid={g.sid} />
    case 'members': return <ProjectMembers pid={g.pid} />
    case 'compare': return <ProjectCompare pid={g.pid} other={g.other} />
    case 'shared': return <SharedProject tok={g.tok} />
  }
}

export function Projects() {
  const modules = useModules()
  const q = useGroupQuery('projects.page', {}, (req) => groupRpc.listProjects(req), ['project.updated', 'iteration.recorded'])
  const teamOn = modules.team?.enabled !== false
  const me = useQuery<{ me: { member_id: string } }>('member.me', {}, ['modules.updated'], teamOn)
  const [creating, setCreating] = useState(false)
  const items = q.data?.items ?? []
  const total = q.data?.total ?? 0
  // 写入权限不等于建项目权限。旧核没有 member.me 时仍由 projects.create 判定。
  const memberId = me.data?.me?.member_id
  const canCreate = !teamOn || (memberId ? memberId === 'mem_owner' : !me.loading)

  return (
    <div className="page-inner">
      <SectionTitle right={<span className="t-caption">{q.data ? t('共 {0} 个', total) : ''}</span>}>
        {t('项目')}
      </SectionTitle>

      {q.data && !isNoPermission(q.errorCode) && (
        <div className="row wrap" style={{ gap: 8, marginTop: 12 }}>
          {canCreate && (
            <button className="btn primary sm" onClick={() => setCreating(true)}>
              <Icon name="plus" size={14} />{t('新建项目')}
            </button>
          )}
          {teamOn ? <JoinTeam /> : (
            <button className="btn sm" onClick={() => go('admin', { p: 'feature', id: 'team' })}>{t('开启团队功能')}</button>
          )}
        </div>
      )}
      {creating && canCreate && <CreateProject onClose={() => setCreating(false)} />}

      {/* 无权限态：不是坏了，是这件事轮不到你 */}
      {q.errorCode === 'module_disabled' ? (
        <PageState kind="info" graceMs={0} title={t('此功能已关闭')} text={groupErrorText(q.errorCode)}
          action={t('去开启')} onAction={() => go('admin', { p: 'feature', id: 'project' })} />
      ) : isNoPermission(q.errorCode) ? (
        <PageState kind="info" graceMs={0} title={t('你现在看不到项目列表')} text={groupErrorText(q.errorCode)} />
      ) : !q.data ? (
        q.error
          // 错误态：一句人话 + 重试，不上屏裸错误码
          ? <ErrorState page text={q.error} onRetry={q.refetch} />
          // 加载态：骨架卡片
          : <div style={{ marginTop: 12 }}><Skeleton n={3} lines={3} grid="stack" /></div>
      ) : !items.length ? (
        // 空态
        <Empty
          title={t('还没有项目')}
          text={canCreate ? t('新建项目，或用队友发来的邀请链接加入。') : t('请让项目拥有者邀请你加入。')}
        />
      ) : (
        <>
          {/* 两线对比入口（FIX-12 / Review §4.4）：选两条线，并排看同一交付物的差别 */}
          {items.length >= 2 && <div style={{ marginTop: 12 }}><CompareEntry items={items} /></div>}
          <div className="stack" style={{ marginTop: 12 }} role="list">
            {items.map((p) => <div key={p.project_id} role="listitem"><ProjectCard p={p} /></div>)}
          </div>
        </>
      )}

      {/* 部分加载出来但刷新失败：留着列表，另给一行可重试的说明 */}
      {q.data && q.error && (
        <div className="err-inline sq" role="status" style={{ marginTop: 12 }}>
          <span className="t-caption grow">{t('这份列表可能不是最新的。')}</span>
          <button className="btn sm ghost" onClick={q.refetch}>{GL.retry}</button>
        </div>
      )}
    </div>
  )
}

const PROJECT_KINDS: ProjectKind[] = ['mixed', 'code', 'research', 'finance']

function CreateProject({ onClose }: { onClose: () => void }) {
  const core = useCore()
  const [name, setName] = useState('')
  const [kind, setKind] = useState<ProjectKind>('mixed')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const clean = name.trim()
  // 默认目录由 Core 根据项目名生成，避免字符被移除后误开另一个同名目录。
  const invalid = clean === '.' || clean === '..' || /[/\\:*?"<>|]/.test(clean)
  const submit = async () => {
    if (busy || !clean || invalid) return
    setBusy(true)
    setError('')
    try {
      const result = await core.request<{ project: Project }>('projects.create', { name: clean, kind })
      const id = result?.project?.project_id
      if (typeof id !== 'string' || !id.trim()) {
        setError(t('未能确认项目是否已创建，请先刷新项目列表。'))
        return
      }
      onClose()
      go(groupLink.project(id))
    } catch (e) {
      setError(errorText(e, groupErrorText((e as { code?: string })?.code), {
        role_insufficient: t('只有这台 Familiar 的拥有者可以新建项目。'),
        bad_request: t('请检查项目名称后重试。'),
      }))
    } finally { setBusy(false) }
  }
  return (
    <Dialog title={t('新建项目')} onClose={() => { if (!busy) onClose() }}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); void submit() }}>
        <label>
          <span className="t-caption">{t('项目名称')}</span>
          <input className="input sq" value={name} required disabled={busy} aria-invalid={invalid}
            onChange={(e) => { setName(e.target.value); setError('') }} />
        </label>
        <label>
          <span className="t-caption">{t('项目类型')}</span>
          <select className="input sq" value={kind} disabled={busy}
            onChange={(e) => { setKind(e.target.value as ProjectKind); setError('') }}>
            {PROJECT_KINDS.map((k) => <option key={k} value={k}>{projectKindLabel(k)}</option>)}
          </select>
        </label>
        <div className="t-caption">{t('项目保存在工作区的同名文件夹中。若已有项目，将直接打开。')}</div>
        <div className="t-caption">{t('项目内全共享：项目成员都能看到这里的版本与会话。')}</div>
        {(invalid || error) && <div className="error-text" role="alert">{invalid ? t('请使用有效的文件夹名称。') : error}</div>}
        <div className="row" style={{ justifyContent: 'flex-end', gap: 8 }}>
          <button type="button" className="btn" disabled={busy} onClick={onClose}>{t('取消')}</button>
          <button type="submit" className="btn primary" disabled={busy || !clean || invalid}>
            {busy ? t('正在创建…') : t('创建')}
          </button>
        </div>
      </form>
    </Dialog>
  )
}

/** 两线对比入口：左侧是原线、右侧是派生线（顺序决定对比里哪边是「原」），只认列表里真有的项目 */
function CompareEntry({ items }: { items: Project[] }) {
  const ids = items.map((p) => p.project_id)
  const [left, setLeft] = useState(ids[0] ?? '')
  const [right, setRight] = useState(ids[1] ?? '')
  const a = ids.includes(left) ? left : (ids[0] ?? '')
  const b = ids.includes(right) && right !== a ? right : (ids.find((x) => x !== a) ?? '')
  const same = !a || !b || a === b
  const name = (pid: string) => items.find((p) => p.project_id === pid)?.name || t('未命名项目')
  return (
    <div className="card sq flat">
      <div className="row wrap" style={{ gap: 8, alignItems: 'center' }}>
        <span className="t-caption">{t('原线')}</span>
        <select
          className="input sq" style={{ width: 'auto', padding: '2px 8px', maxWidth: 220 }}
          value={a} onChange={(e) => setLeft(e.target.value)} aria-label={t('原线')}
        >
          {items.map((p) => <option key={p.project_id} value={p.project_id}>{p.name || t('未命名项目')}</option>)}
        </select>
        <span className="t-caption">{t('派生线')}</span>
        <select
          className="input sq" style={{ width: 'auto', padding: '2px 8px', maxWidth: 220 }}
          value={b} onChange={(e) => setRight(e.target.value)} aria-label={t('派生线')}
        >
          {items.map((p) => <option key={p.project_id} value={p.project_id}>{p.name || t('未命名项目')}</option>)}
        </select>
        <span className="grow" />
        <button className="btn sm" disabled={same} onClick={() => go(groupLink.compare(a, b))} title={same ? t('两条线要选不同的项目。') : undefined}>
          <Icon name="rows" size={14} />{GL.compareEntry}
        </button>
      </div>
      <div className="t-caption" style={{ marginTop: 6 }}>
        {same ? t('两条线要选不同的项目。') : t('{0} 与 {1} 并排看', name(a), name(b))}
      </div>
    </div>
  )
}

function ProjectCard({ p }: { p: Project }) {
  const members = p.members ?? []
  const updated = p.updated_at
  return (
    <button
      className="card sq clickable"
      onClick={() => go(groupLink.project(p.project_id))}
      style={{ width: '100%', textAlign: 'left', border: 0, font: 'inherit' }}
    >
      <div className="row" style={{ gap: 8, alignItems: 'baseline' }}>
        <span className="t-card-title ellipsis" title={p.name}>{p.name || t('未命名项目')}</span>
        <span className="chip">{projectKindLabel(p.kind)}</span>
        <span className="grow" />
        <Icon name="chev" size={16} />
      </div>

      <div className="row wrap" style={{ gap: 6, marginTop: 8 }}>
        <span className="chip" title={members.map((m) => `${memberName(m)} · ${roleLabel(m.role)}`).join(t('、'))}>
          <Icon name="people" size={12} />
          {members.length ? t('{0} 位成员', members.length) : t('还没有成员')}
        </span>
        {p.current_iteration
          ? <span className="chip accent">{t('当前版本 {0}', p.current_iteration)}</span>
          : <span className="chip">{t('还没有记过版本')}</span>}
        {p.pending_reviews != null && (
          <span className={`chip${p.pending_reviews > 0 ? ' warn' : ''}`}>{t('待检视 {0}', p.pending_reviews)}</span>
        )}
        {updated ? <span className="t-caption">{t('最后更新 {0}', fmtAgo(updated))}</span>
          : updated === null ? <span className="t-caption">{t('还没有更新记录')}</span> : null}
      </div>

      <div className="row wrap" style={{ gap: 8, marginTop: 10, alignItems: 'center' }}>
        <MemberChips members={members} max={3} />
        <span className="grow" />
        {updated ? <span className="t-caption">{fmtWhen(updated)}</span> : null}
      </div>

      {/* 健康度只有拿到时间线才算得出；列表回执没带就不显示，不猜 */}
      {Array.isArray(p.deliverables) && <div style={{ marginTop: 8 }}><span className="chip">{t('交付物 {0}', p.deliverables.length)}</span></div>}
    </button>
  )
}
