// 项目首页 /p/:pid（T-132）：头部（成员、健康度、最后更新）+ 时间线（分页默认 20）+ ⚠️ 标记 + 交付物列表。
// 数据：projects.get、iterations.list（真实方法名；后端还没接时这里出错误态，不编数据）。
// 本文件同时导出 7 个页面共用的纯展示件（GroupShell / LoadingCards / 状态块 / 徽标 / 时间线一行 / 交付物一行）：
// 访客只读页 SharedProject 只用这些纯展示件，不碰 useCore，所以未登录也能渲染。
import type { ReactNode } from 'react'
import { useEffect, useRef, useState } from 'react'
import { go, replaceRoute, useCore, useQuery } from '../lib/core'
import { errorText, userError } from '../lib/errors'
import { newCmid } from '../lib/chat'
import { startProjectTask } from '../lib/projectTask'
import { needsModel, SETUP_ROUTE, type ModelsView } from '../lib/modelSetup'
import { useModule } from '../lib/modules'
import { Icon } from '../components/Icon'
import { Empty, ErrorState, PageState, Skeleton } from '../components/ui'
import { t } from '../lib/i18n'
import {
  deliverablesOf, fmtAgo, fmtBytes, fmtWhen, groupLink, groupRpc, flagsOf, memberName, projectHealth,
  useGroupQuery, type Deliverable, type Iteration, type Project, type ProjectMember, type ReviewStub,
} from '../lib/group'
import {
  changeOpLabel, flagLabel, groupErrorText, isNoPermission, projectKindLabel,
  roleLabel, verdictLabel, verdictTone, visibilityLabel, GL,
} from '../lib/groupI18n'
import { ProjectReviewSettings, ProjectWorkerSettings } from './ProjectSettings'
import { ProjectExport } from './ProjectExport'
import { ProjectShareLinks } from './ProjectShareLinks'

// ---------------------------------------------------------------------------
// 纯展示件（成员端与访客端共用）
// ---------------------------------------------------------------------------

/** 页面外壳：页头（返回键 + 标题 + 副标题 + 右侧动作）+ 内容列 */
export function GroupShell({ title, sub, onBack, actions, banner, children }: {
  title: string
  sub?: string | null
  onBack?: () => void
  actions?: ReactNode
  banner?: ReactNode
  children: ReactNode
}) {
  return (
    <div className="page-inner">
      <div className="row" style={{ gap: 8, alignItems: 'flex-start' }}>
        {onBack && <button className="icon-btn" onClick={onBack} aria-label={GL.back} title={GL.back}><Icon name="back" /></button>}
        <div className="grow" style={{ minWidth: 0 }}>
          <h1 className="t-card-title ellipsis" title={title}>{title}</h1>
          {sub && <div className="t-caption" style={{ marginTop: 2 }}>{sub}</div>}
        </div>
        {actions && <div className="row" style={{ gap: 8 }}>{actions}</div>}
      </div>
      {banner}
      <div className="stack" style={{ marginTop: 16 }}>{children}</div>
    </div>
  )
}

/** 加载态：骨架卡片（不白屏、不转圈） */
export const LoadingCards = ({ n = 3, lines = 3 }: { n?: number; lines?: number }) => <Skeleton n={n} lines={lines} />

/** 错误态：一句人话 + 重试（整页居中，不显示裸错误码） */
export const GroupError = ({ text, onRetry }: { text?: string | null; onRetry?: () => void }) =>
  <ErrorState page text={text || groupErrorText(null)} onRetry={onRetry} />

/** 无权限态：不是「坏了」，是「这件事轮不到你」；给一条能走的路 */
export const GroupForbidden = ({ code, onBack }: { code: string | null; onBack?: () => void }) => (
  <PageState
    fill="area"
    kind="info"
    graceMs={0}
    title={t('这个项目你看不到')}
    text={groupErrorText(code)}
    action={onBack ? t('回到项目列表') : undefined}
    onAction={onBack}
  />
)

/** 小节标题 */
export const SectionTitle = ({ children, right }: { children: ReactNode; right?: ReactNode }) => (
  <div className="row" style={{ justifyContent: 'space-between', alignItems: 'baseline', gap: 8 }}>
    <h2 className="t-section" style={{ margin: 0 }}>{children}</h2>
    {right}
  </div>
)

/** 检视徽标：通过 / 存疑 / 不通过 / 未检视（D-09：不阻塞交付，只打标） */
export function ReviewChip({ stub }: { stub?: ReviewStub | null }) {
  const tone = verdictTone(stub?.verdict)
  return (
    <span className={`chip${tone ? ' ' + tone : ''}`}>
      {stub?.verdict ? verdictLabel(stub.verdict) : t('未检视')}
    </span>
  )
}

/** ⚠️ 标记：外部检索过 / 数字没有出处（§5.5 第 3 步要在 10 秒内看到） */
export const FlagChips = ({ it }: { it: Iteration }) => {
  const flags = flagsOf(it)
  if (!flags.length) return null
  return (
    <div className="row wrap" style={{ gap: 6 }}>
      {flags.map((f) => <span key={f} className="chip warn">{flagLabel(f)}</span>)}
    </div>
  )
}

/** 成员小头像串：名字 + 角色，最多显示 max 个，多的收成「+N」 */
export function MemberChips({ members, max = 4 }: { members?: ProjectMember[]; max?: number }) {
  const list = members ?? []
  if (!list.length) return <span className="t-caption">{t('还没有成员')}</span>
  const shown = list.slice(0, max)
  const rest = list.length - shown.length
  return (
    <span className="row wrap" style={{ gap: 6 }}>
      {shown.map((m) => (
        <span key={m.member_id} className="chip" title={roleLabel(m.role)}>
          <Icon name="user" size={12} />{memberName(m)}
        </span>
      ))}
      {rest > 0 && <span className="chip">{t('还有 {0} 位', rest)}</span>}
    </span>
  )
}

/** 健康度：全部从真实迭代算（没有就是没有，不填数） */
export function HealthChips({ iters }: { iters: Iteration[] }) {
  const h = projectHealth(iters)
  const chip = (n: number, label: string, tone: string) => (
    <span className={`chip${n && tone ? ' ' + tone : ''}`}>{label} {n}</span>
  )
  return (
    <span className="row wrap" style={{ gap: 6 }}>
      {chip(h.pass, t('通过'), 'ok')}
      {chip(h.suspect, t('存疑'), 'warn')}
      {chip(h.fail, t('不通过'), 'bad')}
      {chip(h.unchecked, t('未检视'), '')}
      {h.flagged > 0 && <span className="chip warn">{t('⚠️ 有标记 {0} 条', h.flagged)}</span>}
    </span>
  )
}

/** 时间线一行：版本 · 时间 · 成员 · 摘要 · 改动数 · 徽标 · ⚠️ */
export function IterationRow({ it, members, onOpen }: { it: Iteration; members?: ProjectMember[]; onOpen?: () => void }) {
  const changes = it.changes ?? []
  const body = (
    <>
      <div className="row" style={{ gap: 8, alignItems: 'baseline' }}>
        <span className="t-card-title">{it.version || t('一版')}</span>
        <span className="t-caption">{fmtWhen(it.at)}</span>
        {it.by && <span className="t-caption">· {members?.find(m => m.member_id === it.by)?.display_name || t('项目成员')}</span>}
        <span className="grow" />
        <ReviewChip stub={it.review} />
      </div>
      <div className="t-body" style={{ marginTop: 4 }}>{it.summary || t('这一版没有留下摘要')}</div>
      <div className="row wrap" style={{ gap: 6, marginTop: 8 }}>
        <span className="chip">{t('改了 {0} 个文件', changes.length)}</span>
        {it.visibility && it.visibility !== 'team' && <span className="chip warn">{visibilityLabel(it.visibility)}</span>}
      </div>
      <div style={{ marginTop: 6 }}><FlagChips it={it} /></div>
    </>
  )
  if (!onOpen) return <div className="card sq">{body}</div>
  return (
    <button className="card sq clickable" onClick={onOpen} style={{ textAlign: 'left', width: '100%', border: 0, font: 'inherit' }}>
      {body}
    </button>
  )
}

/** 交付物一行：文件名 · 大小 · 由哪一版产出（T-133：点了回那一版） */
export function DeliverableRow({ d, onOpen }: { d: Deliverable; onOpen?: () => void }) {
  const size = fmtBytes(d.bytes)
  const inner = (
    <span className="row" style={{ gap: 8, width: '100%' }}>
      <Icon name="file" size={16} />
      <span className="grow ellipsis" title={d.path}>{d.path}</span>
      {size && <span className="t-caption">{size}</span>}
      {d.it_id
        ? <span className="chip">{t('来自这一版')}</span>
        : <span className="t-caption">{t('还没对上哪一版')}</span>}
    </span>
  )
  if (!onOpen) return <div className="row" style={{ padding: '8px 0' }}>{inner}</div>
  return <button className="btn ghost" onClick={onOpen} style={{ justifyContent: 'flex-start', width: '100%', height: 'auto', padding: '8px 0' }}>{inner}</button>
}

/** 交付物列表：后端没给这个字段时是空态，不拿假列表充数 */
export function DeliverableList({ list, onOpenIt }: { list: Deliverable[] | null; onOpenIt?: (it: string) => void }) {
  if (list == null) return <Empty text={t('这台 Familiar 还没返回交付物清单。')} />
  if (!list.length) return <Empty text={t('还没有交付物。')} />
  return (
    <div role="list">
      {list.map((d) => (
        <div key={d.path} role="listitem">
          <DeliverableRow d={d} onOpen={d.it_id && onOpenIt ? () => onOpenIt(d.it_id!) : undefined} />
        </div>
      ))}
    </div>
  )
}

// ---------------------------------------------------------------------------
// 项目首页
// ---------------------------------------------------------------------------

const PAGE = 20

function ProjectTask({ pid }: { pid: string }) {
  const client = useCore()
  const models = useQuery<ModelsView>('models.list', {}, ['models.updated'])
  const [text, setText] = useState('')
  const [sending, setSending] = useState(false)
  const [error, setError] = useState('')
  const pending = useRef<{ text: string; cmid: string } | null>(null)
  const active = useRef(true)
  useEffect(() => {
    active.current = true
    return () => { active.current = false }
  }, [])

  const send = async () => {
    const prompt = text.trim()
    if (sending || !prompt || !models.data || needsModel(models.data)) return
    if (pending.current?.text !== prompt) pending.current = { text: prompt, cmid: newCmid() }
    setSending(true)
    setError('')
    try {
      const sid = await startProjectTask(client, pid, prompt, pending.current.cmid)
      if (active.current) go('chat', { s: sid })
    } catch (e) {
      const code = (e as { code?: string })?.code
      setError(errorText(e, isNoPermission(code) ? groupErrorText(code) : userError(e), {
        project_frozen: t('原项目已冻结，请刷新后到新项目线继续。'),
        in_progress: t('任务已排队，请稍后查看会话列表。'),
        bad_shape: t('还没收到会话回执，请先查看会话列表，再决定是否重试。'),
      }))
    } finally {
      setSending(false)
    }
  }

  return (
    <section className="card sq">
      <SectionTitle>{t('新建项目任务')}</SectionTitle>
      {needsModel(models.data)
        ? <button className="btn" onClick={() => go(SETUP_ROUTE.page, SETUP_ROUTE.q)}>{t('添加模型来源')}</button>
        : !models.data && models.error
          ? <ErrorState text={models.error} onRetry={models.refetch} />
          : <>
            <textarea className="textarea t-body" rows={3} style={{ marginTop: 8 }}
              aria-label={t('任务说明')} placeholder={t('描述要完成的工作，以及要保存的文件。')}
              value={text} onChange={(e) => { setText(e.target.value); setError('') }} disabled={sending} />
            <div className="row wrap" style={{ gap: 8, marginTop: 8 }}>
              <span className="t-caption grow">{t('模型会在项目目录内处理文件，可能消耗额度。')}</span>
              <button className="btn primary" disabled={sending || !models.data || !text.trim()} onClick={() => void send()}>
                {sending ? t('正在发送…') : t('发送并打开会话')}
              </button>
            </div>
            {error && <div className="t-caption error-text" role="alert">{error}</div>}
          </>}
    </section>
  )
}

export function ProjectHome({ pid }: { pid: string }) {
  const [limit, setLimit] = useState(PAGE)
  const teamOn = useModule('team')
  const canExport = useModule('share_sync')
  const reviewOn = useModule('review')
  const pj = useGroupQuery<Project>('projects.get', { project_id: pid }, (req) => groupRpc.getProject(req, pid), ['project.updated', 'iteration.recorded', 'modules.updated'])
  const tl = useGroupQuery(
    'iterations.list',
    { project_id: pid, limit, offset: 0 },
    (req) => groupRpc.listIterations(req, pid, limit, 0),
    ['iteration.recorded', 'project.updated', 'review.done', 'modules.updated'],
  )
  const back = () => replaceRoute('projects')
  const iterationOff = tl.errorCode === 'module_disabled'
  const noPerm = isNoPermission(pj.errorCode) || (!iterationOff && isNoPermission(tl.errorCode))
  const items = tl.data?.items ?? []
  const total = tl.data?.total ?? 0
  const p = pj.data
  const writable = p?.role === 'write' && !p.frozen
  const me = useQuery<{ me: { member_id: string } }>('member.me', {}, ['modules.updated'], teamOn)
  const owner = !teamOn || me.data?.me?.member_id === 'mem_owner'
  const sub = p ? [projectKindLabel(p.kind), fmtWhen(p.updated_at ?? items[0]?.at), fmtAgo(p.updated_at ?? items[0]?.at)].filter(Boolean).join(' · ') : null

  if (noPerm) {
    return <div className="page-inner"><GroupForbidden code={pj.errorCode ?? tl.errorCode} onBack={back} /></div>
  }

  return (
    <GroupShell
      title={p?.name || t('项目')}
      sub={sub}
      onBack={back}
      actions={<>
        <button className="btn sm" onClick={() => go(groupLink.members(pid))}><Icon name="people" size={14} />{GL.members}</button>
        <button className="btn sm ghost" onClick={() => { pj.refetch(); tl.refetch() }}>{t('刷新')}</button>
      </>}
    >
      {!p && pj.error
        ? <GroupError text={pj.error} onRetry={pj.refetch} />
        : !p
          ? <LoadingCards n={1} lines={2} />
          : (
            <section className="card sq">
              <div className="row wrap" style={{ gap: 8 }}>
                <MemberChips members={p.members} />
                <span className="grow" />
                <span className="t-caption">{p.members?.length ? t('共 {0} 位成员', p.members.length) : ''}</span>
              </div>
              {items.length > 0 && <div style={{ marginTop: 12 }}><HealthChips iters={items} /></div>}
              <div className="t-caption" style={{ marginTop: 8 }}>
                {fmtWhen(p.updated_at ?? items[0]?.at) ? t('最后更新 {0}', fmtWhen(p.updated_at ?? items[0]?.at)) : t('还没有记过版本')}
              </div>
              <div className="t-caption" style={{ marginTop: 8 }}>{t('项目成员都能看到全部版本和会话。')}</div>
            </section>
          )}

      {p?.frozen && (
        <div className="card sq row wrap" style={{ gap: 8 }}>
          <span className="grow">{t('原项目已冻结，只能查看。')}</span>
          {p.forked_to && <button className="btn" onClick={() => go(groupLink.project(p.forked_to!))}>{t('去新项目线')}</button>}
        </div>
      )}
      {writable && !iterationOff && (teamOn
        ? <ProjectTask key={pid} pid={pid} />
        : <button className="btn sm" onClick={() => go('admin', { p: 'feature', id: 'project' })}>{t('开启团队功能')}</button>)}
      <section>
        <SectionTitle right={<span className="t-caption">{tl.data ? t('共 {0} 条', total) : ''}</span>}>{GL.timeline}</SectionTitle>
        {iterationOff
          ? <PageState kind="info" graceMs={0} title={t('版本记录已关闭')} text={groupErrorText(tl.errorCode)}
              action={writable ? t('去开启') : undefined} onAction={writable ? () => go('admin', { p: 'feature', id: 'iteration' }) : undefined} />
          : !tl.data && tl.error
          ? <GroupError text={tl.error} onRetry={tl.refetch} />
          : !tl.data
            ? <LoadingCards n={2} lines={2} />
            : !items.length
              ? <Empty title={t('还没有记下任何一版')} text={t('任务完成并产生文件改动后，版本会出现在这里。')} />
              : (
                <>
                  <div className="stack" role="list">
                    {items.map((it) => (
                      <div key={it.it_id} role="listitem">
                        <IterationRow it={it} members={p?.members} onOpen={() => go(groupLink.iteration(pid, it.it_id))} />
                      </div>
                    ))}
                  </div>
                  {items.length < total && (
                    <button className="btn sm" style={{ marginTop: 12 }} onClick={() => setLimit((n) => n + PAGE)} disabled={tl.loading}>
                      {tl.loading ? t('正在加载…') : GL.more}
                    </button>
                  )}
                </>
              )}
      </section>

      <section>
        <SectionTitle>{GL.deliverables}</SectionTitle>
        <DeliverableList list={deliverablesOf(p)} onOpenIt={(it) => go(groupLink.iteration(pid, it))} />
      </section>

      {/* 检视与云端（WP-05 ②）：这个项目的 allowCloudReview 开关（默认关；关着时云端模型一次请求都不发） */}
      {reviewOn && writable && <section>
        <SectionTitle>{t('检视与云端')}</SectionTitle>
        <ProjectReviewSettings pid={pid} />
      </section>}
      {teamOn && writable && owner && <section>
        <SectionTitle>{t('允许哪些已配对设备处理这个项目的子任务')}</SectionTitle>
        <ProjectWorkerSettings pid={pid} />
      </section>}
      {canExport && writable && <ProjectExport pid={pid} />}
      {canExport && writable && <ProjectShareLinks key={pid} pid={pid} restricted={p.visibility === 'restricted'} />}
    </GroupShell>
  )
}

// ---------------------------------------------------------------------------
// 供其他成员端页面复用的一行元信息（成员数 / 状态）
// ---------------------------------------------------------------------------

export const ChangeChip = ({ op }: { op?: Parameters<typeof changeOpLabel>[0] }) => (
  <span className="chip">{changeOpLabel(op)}</span>
)
