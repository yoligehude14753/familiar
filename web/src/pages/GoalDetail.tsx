// 目标详情（pam-muse-ref/specs/goals-detail.md）：#/goals?g=<id> 的 push 页，居左单栏。
// 自上而下：导航行（返回 / ⋯）→ 一句话标题 + 状态（等你定 / 进行中 / 已完成）→ 一句话摘要（2 行，展开）→ 来源与时间小字 → 查看全文（长描述折叠）→ 讨论 → 差一步短卡 → 持续推进 → 子目标 → 建议 → 定时任务 → 活动（按天分组）；
// 等你定时底部贴着主按钮（字是模型写的）。推导规则在 lib/goalView.ts（只用现有字段，不新增字段）。
// 用到 Core：goals.get / update / delete / suggestions.decide、goal_prompt、goals.list、tasks.list、goals.loop.*、background.status（proto/CONTRACT.md）。
// 系统预设目标（source=system）：没有讨论、没有 ⋯（不能删、不能完成、不能挂子目标），只有持续推进卡（暂停 / 恢复 / 立即跑一圈）。
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { go, replaceRoute, useCore, useEvents, useQuery } from '../lib/core'
import { dayLabel, time, when } from '../lib/format'
import type { Goal, Task } from '../lib/types'
import { Icon } from '../components/Icon'
import { Dialog, Menu, toast, transition } from '../components/ui'
import { t as tr } from '../lib/i18n'
import { taskName, taskSubtitle } from './TaskTracking'
import { openIdea } from '../lib/ideaNav'
import { openArtifact } from '../lib/artifactNav'
import { FileBadge } from '../components/FileCard'
import { PlanSection } from '../components/PlanSection'
import { GoalDiscovery } from '../components/DiscoveryWindow'
import { LastStepBar, LastStepResult, LoopSection, StartLoopDialog, useLastStep } from '../components/GoalLoop'
import { Blurb, StateChip, StepCards } from '../components/GoalParts'
import { blurb, descFold, goalTitle, headline, stepCards } from '../lib/goalView'
import { loadParentCandidates, type ParentCandidate } from '../lib/parentCandidates'
import { endedText, goalText, handoffLine, loopOn, type GoalEnded } from '../lib/goalLoop'
import { DeleteDoing } from '../components/SessionActions'

type Sub = { goal_id: string; title: string; subtitle?: string; status?: string; sub_goal_count?: number }
type Sug = { suggestion_id: string; idea_id: string; state: string; idea?: { title: string; summary?: string; rationale?: string; status?: string } | null }
type Upd = { update_id: string; title: string; summary?: string; at: number; source?: string } // source=proactive：Familiar 没人交代时自己做的
type Made = { artifact_id: string; title: string; created_at: number; file?: { ext?: string } } // goals.get artifacts：这个目标做出的文件（T-146）
type Detail = Goal & { parent_goal_id?: string | null; session_id?: string | null; sub_goals?: Sub[]; updates?: Upd[]; suggestions?: Sug[]; artifacts?: Made[] }
type State = { kind: 'loading' } | { kind: 'ok'; g: Detail } | { kind: 'gone' } | { kind: 'error' }

// 本标签页走过的 hash（镜像浏览器历史），返回时据此判断 history.back() 会落到哪一页（规格 3.2）。
// 回到上一条视为后退并出栈，location.replace 只换栈顶；history.go(-n) 由 popTo 自己出栈。
const stack: string[] = [location.hash]
let replacing = false
let skipping = false
window.addEventListener('hashchange', () => {
  const h = location.hash
  if (skipping) { skipping = false; return }
  if (replacing) { replacing = false; stack[stack.length - 1] = h; return }
  if (stack.length > 1 && stack[stack.length - 2] === h) stack.pop(); else stack.push(h)
})
const goalOf = (h: string) => (h.startsWith('#/goals?') ? new URLSearchParams(h.slice(8)).get('g') : null)
const popTo = (k: number) => { const n = stack.length - 1 - k; stack.splice(k + 1); skipping = true; history.go(-n) }
// 返回规则（两端同一条，Android 见 MainScaffold Overlay.Goal）：
// - 有父目标（按当前数据）：上一层就是父目标详情就后退；否则把当前页换成父目标详情（不新压历史，避免父子来回跳）。
// - 根目标：跳过下面连着的目标详情，找到进入这串详情的来源页；是目标列表或搜索就退回去（保留滚动位置），否则去目标列表。
function goBack(parent: string | null | undefined) {
  if (parent === undefined) { // 没读到过这个目标：上一层是目标详情就退回去，否则按根目标处理
    if (stack.length > 1 && goalOf(stack[stack.length - 2])) { history.back(); return }
    parent = null
  }
  if (parent) {
    if (stack.length > 1 && goalOf(stack[stack.length - 2]) === parent) history.back()
    else { replacing = true; replaceRoute('goals', { g: parent }) }
    return
  }
  let k = stack.length - 2
  while (k >= 0 && goalOf(stack[k])) k--
  const from = k >= 0 ? stack[k] : ''
  if (from.startsWith('#/goals') || from.startsWith('#/search')) popTo(k)
  else replaceRoute('goals')
}

const failed = () => toast(tr('操作失败'), { tone: 'bad' })
const dayKey = (ms: number) => { const d = new Date(ms); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}` }

export function GoalDetail({ id }: { id: string }) {
  const c = useCore()
  const [st, setSt] = useState<State>({ kind: 'loading' })
  const [loopDlg, setLoopDlg] = useState(false)
  const deleting = useRef(false)
  const load = () => c.request<{ goals: Detail[] }>('goals.get', { goal_id: id })
    .then((r) => setSt(r.goals?.[0] ? { kind: 'ok', g: r.goals[0] } : { kind: 'gone' }))
    // 已有内容时后台重拉失败（如短暂断线）保留旧内容，只有首次加载失败才换成错误页；not_found 一律进“不存在”
    .catch((e) => { if (!deleting.current) setSt((prev) => (e as { code?: string })?.code === 'not_found' ? { kind: 'gone' } : prev.kind === 'ok' ? prev : { kind: 'error' }) })
  useEffect(() => { load() }, [id]) // eslint-disable-line react-hooks/exhaustive-deps
  // 实时刷新：goal.updated / sessions.updated 尾部去抖 2 s（Muse GOAL_ACTIVITY_INVALIDATE_DEBOUNCE_MS）；本目标被删立即进“不存在”
  const tm = useRef<number | undefined>(undefined)
  // sessions.updated 只认本目标的讨论线程（别的聊天来消息不重拉）
  const sid = st.kind === 'ok' ? st.g.session_id : undefined
  useEvents(['goal.updated', 'sessions.updated'], (e) => {
    const p = (e.payload ?? {}) as { goal_id?: string; change?: string; session_id?: string }
    if (e.event === 'sessions.updated' && (!sid || p.session_id !== sid)) return
    if (e.event === 'goal.updated' && p.change === 'deleted' && p.goal_id === id) { clearTimeout(tm.current); if (!deleting.current) setSt({ kind: 'gone' }); return }
    clearTimeout(tm.current); tm.current = window.setTimeout(load, 2000)
  })
  useEffect(() => () => clearTimeout(tm.current), [])

  // 显示“不存在 / 加载失败”时按最后一次读到的父目标走（同 Android liveGoalParent）；从没读到过就是 undefined
  const lastParent = useRef<{ id: string; p: string | null } | null>(null)
  if (st.kind === 'ok' && st.g.goal_id === id) lastParent.current = { id, p: st.g.parent_goal_id ?? st.g.parent_id ?? null }
  const parent = lastParent.current?.id === id ? lastParent.current.p : undefined
  const back = () => transition(() => goBack(parent))
  const titleRef = useRef<HTMLHeadingElement>(null)
  const [clipped, setClipped] = useState(false)
  const title = st.kind === 'ok' ? goalTitle(st.g) : ''
  useLayoutEffect(() => {
    const el = titleRef.current
    if (!el) return
    const check = () => setClipped(el.scrollWidth > el.clientWidth)
    check()
    const observer = new ResizeObserver(check)
    observer.observe(el)
    return () => observer.disconnect()
  }, [title])

  return (
    <div className="page-inner">
      <div className="content-col gd">
        <div className="gd-nav">
          <button className="icon-btn" onClick={back} aria-label={tr('返回')}><Icon name="back" /></button>
          {st.kind === 'ok' ? <h1 ref={titleRef} className="t-page-title grow gd-title"
            style={{ whiteSpace: 'normal', fontSize: 'clamp(18px, 5.25vw, var(--type-page-title-size))' }} title={title}>{headline(title)}</h1> : <span className="grow" />}
          {st.kind === 'ok' && st.g.source !== 'system' && <GoalMenu g={st.g} onChanged={(g) => setSt({ kind: 'ok', g })} onDeleting={(v) => { deleting.current = v }} onDeleted={back} onLoop={() => setLoopDlg(true)} />}
        </div>
        {st.kind === 'loading' ? <DetailSkeleton /> :
          st.kind === 'gone' ? <Note text={tr('这个目标已不存在。')} btn={tr('返回')} onClick={back} /> :
          st.kind === 'error' ? <Note text={tr('无法加载这个目标。')} btn={tr('重试')} onClick={() => { setSt({ kind: 'loading' }); load() }} /> :
          <Body g={st.g} clipped={clipped} onChanged={(g) => setSt({ kind: 'ok', g })} reload={load} onLoop={() => setLoopDlg(true)} />}
      </div>
      {loopDlg && st.kind === 'ok' && <StartLoopDialog g={st.g} onClose={() => setLoopDlg(false)} onChanged={(g) => setSt({ kind: 'ok', g })} />}
    </div>
  )
}

function DetailSkeleton() {
  return <div aria-hidden="true"><i className="skel h" style={{ width: '55%' }} /><i className="skel" style={{ width: '90%' }} /><i className="skel" style={{ width: '70%' }} /></div>
}

function Note({ text, btn, onClick }: { text: string; btn: string; onClick: () => void }) {
  return <div className="gd-note" role="alert"><p className="t-body">{text}</p><button className="btn" onClick={onClick}>{btn}</button></div>
}

function Body({ g, clipped, onChanged, reload, onLoop }: { g: Detail; clipped: boolean; onChanged: (g: Detail) => void; reload: () => void; onLoop: () => void }) {
  const c = useCore()
  const [confirmSub, setConfirmSub] = useState<Sub | null>(null)
  // 勾完成会连带结束这个子目标的持续推进和定时任务（G3-24）：先问一句；取消完成（改回未完成）不用问
  const askToggle = (s: Sub) => { if (s.status === 'completed') void toggleSub(s); else setConfirmSub(s) }
  const toggleSub = async (s: Sub) => {
    try { await c.request('goals.update', { goal_id: s.goal_id, status: s.status === 'completed' ? 'active' : 'completed' }); reload() } catch { failed() }
  }
  const last = useLastStep(g, onChanged)
  const cards = stepCards(last.ls)
  const title = goalTitle(g)
  const fullTitle = clipped || headline(title) !== title ? title : undefined
  const summary = blurb(g)
  const description = goalText(g.description ?? '').trim()
  const desc = descFold([summary.text, summary.more, title].includes(description) ? '' : description)
  const meta = [handoffLine(g.loop?.handoff), g.updated_at ? tr('更新于 {0}', when(g.updated_at)) : ''].filter(Boolean).join(' · ')
  const subs = [...(g.sub_goals ?? [])].sort((a, b) => Number(a.status === 'completed') - Number(b.status === 'completed'))
  return (
    <>
      <div className="gd-state-row"><StateChip g={g} />{meta && <span className="t-caption gd-meta">{meta}</span>}</div>
      <Blurb text={summary.text === title ? '' : summary.text} more={summary.more} title={fullTitle} description={desc.folded ? description : ''} />
      {desc.inline && <p className="t-body muted gd-text gd-wrap">{desc.inline}</p>}
      {g.session_id && <div className="gd-actions"><button className="btn" onClick={() => go('chat', { s: g.session_id! })}><Icon name="discuss" size={16} />{tr('讨论')}</button></div>}

      {cards.length > 0 && <section className="gd-sec" aria-labelledby="gd-one"><h2 id="gd-one" className="t-section">{tr('差一步')}</h2><StepCards cards={cards} /><LastStepResult ctl={last} /></section>}
      <LoopSection g={g} onChanged={onChanged} onStart={onLoop} />

      <PlanSection goalId={g.goal_id} wrap={(body) => <section className="gd-sec" aria-labelledby="gd-plan"><h2 id="gd-plan" className="t-section">{tr('分步计划')}</h2>{body}</section>} />
      {subs.length > 0 && <section className="gd-sec" aria-labelledby="gd-subs">
        <h2 id="gd-subs" className="t-section">{tr('子目标')}</h2>
        <ul className="goals-rows">
          {subs.map((s) => {
            const on = s.status === 'completed'
            return <li key={s.goal_id} className={`goal-row ${on ? 'gd-sub-done' : ''}`}>
              <span className="goal-lead"><button className={`goal-check ${on ? 'on' : ''}`} role="checkbox" aria-checked={on} onClick={() => askToggle(s)}
                aria-label={on ? tr('标为未完成：{0}', goalText(s.title)) : tr('完成 {0}', goalText(s.title))}>{on && <Icon name="check" size={14} />}</button></span>
              <button className="goal-main" onClick={() => transition(() => go('goals', { g: s.goal_id }))}>
                <span className="goal-text">
                  <span className="t-card-title goal-title">{goalText(s.title)}</span>
                  {s.subtitle && s.subtitle !== s.title && <span className="t-caption muted gd-one">{goalText(s.subtitle)}</span>}
                </span>
                <span className="goal-tail" aria-hidden="true"><Icon name="chev" size={18} /></span>
              </button>
            </li>
          })}
        </ul>
        {confirmSub && <Dialog title={tr('完成这个子目标？')} onClose={() => setConfirmSub(null)}>
          <p className="t-body">{tr('「{0}」的持续推进和定时任务会一起结束。', goalText(confirmSub.title))}</p>
          <div className="row" style={{ justifyContent: 'flex-end' }}>
            <button className="btn" onClick={() => setConfirmSub(null)}>{tr('取消')}</button>
            <button className="btn primary" onClick={() => { const x = confirmSub; setConfirmSub(null); void toggleSub(x) }}>{tr('完成')}</button>
          </div>
        </Dialog>}
      </section>}

      <Suggestions g={g} onChanged={onChanged} />
      <GoalDiscovery goalId={g.goal_id} wrap={(body) => <section className="gd-sec" aria-labelledby="gd-found"><h2 id="gd-found" className="t-section">{tr('mili 主动做的')}</h2>{body}</section>} />
      <MadeFiles files={g.artifacts ?? []} />
      <Tasks g={g} />
      <Activity updates={g.updates ?? []} />
      <LastStepBar ctl={last} />
    </>
  )
}

function MadeFiles({ files }: { files: Made[] }) {
  if (!files.length) return null
  return <section className="gd-sec" aria-labelledby="gd-made">
    <h2 id="gd-made" className="t-section">{tr('做出的文件')}</h2>
    <ul className="idd-rows">
      {files.map((a) => <li key={a.artifact_id}><button className="idd-row link" onClick={() => openArtifact(a.artifact_id, { title: a.title, ext: a.file?.ext })}>
        <span className="idd-badge"><FileBadge ext={a.file?.ext || ''} size={20} /></span><span className="t-body grow">{a.title}</span>
        <span className="t-caption muted">{dayLabel(dayKey(a.created_at))}</span><Icon name="chev" size={16} /></button></li>)}
    </ul>
  </section>
}

function Suggestions({ g, onChanged }: { g: Detail; onChanged: (g: Detail) => void }) {
  const c = useCore()
  const [busy, setBusy] = useState<string | null>(null)
  const list = (g.suggestions ?? []).filter((s) => s.state === 'pending' && s.idea && (s.idea.status ?? 'active') === 'active')
  if (!list.length) return null
  const decide = async (s: Sug, decision: 'accept' | 'dismiss') => {
    setBusy(s.suggestion_id)
    try {
      const r = await c.request<{ chat?: { session_id: string } }>('goals.suggestions.decide', { suggestion_id: s.suggestion_id, decision })
      onChanged({ ...g, suggestions: (g.suggestions ?? []).map((x) => (x.suggestion_id === s.suggestion_id ? { ...x, state: decision === 'accept' ? 'accepted' : 'dismissed' } : x)) })
      if (decision === 'accept' && r.chat?.session_id) go('chat', { s: r.chat.session_id })
    } catch { failed() } finally { setBusy(null) }
  }
  return (
    <section className="gd-sec" aria-labelledby="gd-sugs">
      <h2 id="gd-sugs" className="t-section">{tr('建议')}</h2>
      <ul className="goals-rows">
        {list.map((s) => (
          <li key={s.suggestion_id} className="gd-sug">
            {/* 点建议进该点子详情（ideas-detail D22），按钮仍可就地开始 / 忽略 */}
            <button type="button" className="gd-sug-main" onClick={() => openIdea(s.idea_id, { title: s.idea!.title, summary: s.idea!.summary })} aria-description={tr('查看详情')}>
              <span className="t-card-title">{s.idea!.title}</span>
              {(s.idea!.rationale || s.idea!.summary) && <span className="t-body muted gd-one">{s.idea!.rationale || s.idea!.summary}</span>}
            </button>
            <span className="gd-sug-btns">
              <button className="btn primary sm" disabled={busy === s.suggestion_id} onClick={() => decide(s, 'accept')}>{tr('就这么办')}</button>
              <button className="btn ghost sm" disabled={busy === s.suggestion_id} onClick={() => decide(s, 'dismiss')}>{tr('忽略')}</button>
            </span>
          </li>
        ))}
      </ul>
    </section>
  )
}

function Tasks({ g }: { g: Detail }) {
  const q = useQuery<{ tasks: Task[] }>('tasks.list', {}, ['tasks.updated'])
  const ids = g.task_ids ?? []
  const bound = (q.data?.tasks ?? []).filter((t) => ids.includes(t.job_id) && !t.is_heartbeat)
  if (!bound.length) return null
  return (
    <section className="gd-sec" aria-labelledby="gd-tasks">
      <h2 id="gd-tasks" className="t-section">{tr('定时任务@@goal')}</h2>
      <ul className="goals-rows">
        {bound.map((t) => (
          <li key={t.job_id}><button className="goal-row" onClick={() => go('goals', { job: t.job_id })}>
            <span className="goal-lead" aria-hidden="true"><Icon name="clock" /></span>
            <span className="goal-text">
              <span className="t-body goal-title">{taskName(t)}</span>
              <span className="t-caption muted">{taskSubtitle(t)}</span>
            </span>
            <span className="goal-tail" aria-hidden="true"><Icon name="chev" size={18} /></span>
          </button></li>
        ))}
      </ul>
    </section>
  )
}

function Activity({ updates }: { updates: Upd[] }) {
  if (!updates.length) return null
  const days: [string, Upd[]][] = []
  for (const u of [...updates].sort((a, b) => b.at - a.at)) {
    const k = dayKey(u.at)
    if (days.length && days[days.length - 1][0] === k) days[days.length - 1][1].push(u); else days.push([k, [u]])
  }
  return (
    <section className="gd-sec" aria-labelledby="gd-act">
      <h2 id="gd-act" className="t-section">{tr('活动@@goal')}</h2>
      {days.map(([k, us]) => (
        <div key={k} className="gd-day">
          <h3 className="t-section gd-day-head">{dayLabel(k)}</h3>
          <ul className="goals-rows">
            {us.map((u) => (
              <li key={u.update_id} className="gd-upd">
                <span className="t-body">{goalText(u.title)}{u.source === 'proactive' && <span className="gd-upd-by">{tr('mili 主动做的')}</span>}</span>
                {u.summary && u.summary !== u.title && <span className="t-body muted">{goalText(u.summary)}</span>}
                <span className="t-caption muted">{time(u.at)}</span>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </section>
  )
}

// ---------- ⋯ 目标操作（Muse：Complete / Mark as not complete / Add subgoal / Make subgoal of / Move out of parent / Rename / Delete） ----------
type Dlg = null | 'add' | 'nest' | 'rename' | 'delete'
function GoalMenu({ g, onChanged, onDeleting, onDeleted, onLoop }: { g: Detail; onChanged: (g: Detail) => void; onDeleting: (v: boolean) => void; onDeleted: () => void; onLoop: () => void }) {
  const c = useCore()
  const [dlg, setDlg] = useState<Dlg>(null)
  const parent = g.parent_goal_id ?? g.parent_id ?? null
  const update = async (p: Record<string, unknown>) => {
    try {
      const r = await c.request<{ goals: Detail[]; ended?: GoalEnded }>('goals.update', { goal_id: g.goal_id, ...p })
      if (r.goals?.[0]) onChanged(r.goals[0])
      const e = endedText(r.ended)
      if (e) toast(e, { tone: 'ok' })
      return true
    } catch { failed(); return false }
  }
  // 上移一级：挂到父目标的父目标下；读不到父目标（断线等）就报失败，不擅自变成根目标
  const moveOut = async () => {
    if (!parent) return
    let up: string | null
    try {
      const pg = (await c.request<{ goals: Detail[] }>('goals.get', { goal_id: parent })).goals?.[0]
      if (!pg) throw new Error('no parent')
      up = pg.parent_goal_id ?? pg.parent_id ?? null
    } catch { failed(); return }
    update({ parent_goal_id: up })
  }
  const [delBusy, setDelBusy] = useState(false)
  const del = async () => {
    if (delBusy) return
    setDelBusy(true); onDeleting(true)
    try { await c.request('goals.delete', { goal_id: g.goal_id }); setDlg(null); toast(tr('已删除'), { tone: 'ok' }); onDeleted() } catch { onDeleting(false); setDelBusy(false); failed() }
  }
  const done = g.status === 'completed'
  return (
    <>
      <Menu label={tr('目标选项')} items={[
        !done && { label: tr('完成@@goal'), onSelect: () => update({ status: 'completed' }) },
        done && { label: tr('标为未完成'), onSelect: () => update({ status: 'active' }) },
        { label: tr('添加子目标'), onSelect: () => setDlg('add') },
        { label: tr('设为子目标'), onSelect: () => setDlg('nest') },
        !!parent && { label: tr('移出父目标'), onSelect: moveOut },
        { label: tr('重命名'), onSelect: () => setDlg('rename') },
        !done && { sep: true, label: loopOn(g.loop) ? tr('修改持续推进') : tr('让 mili 持续推进'), onSelect: onLoop },
        { sep: !done, label: tr('删除'), danger: true, onSelect: () => setDlg('delete') },
      ]} />
      {dlg === 'add' && <TextDialog title={tr('添加子目标')} placeholder={tr('子目标名称')} ok={tr('添加')} initial="" onClose={() => setDlg(null)}
        onOk={async (v) => { try { await c.request('goal_prompt', { prompt: v, parent_goal_id: g.goal_id }); const r = await c.request<{ goals: Detail[] }>('goals.get', { goal_id: g.goal_id }); if (r.goals?.[0]) onChanged(r.goals[0]); return true } catch { failed(); return false } }} />}
      {dlg === 'rename' && <TextDialog title={tr('重命名')} placeholder="" ok={tr('保存')} initial={g.title} onClose={() => setDlg(null)} onOk={(v) => update({ title: v })} />}
      {dlg === 'nest' && <NestDialog goalId={g.goal_id} onClose={() => setDlg(null)} onPick={async (id) => { if (await update({ parent_goal_id: id })) setDlg(null) }} />}
      {dlg === 'delete' && <Dialog title={tr('删除目标？')} onClose={() => setDlg(null)}>
        <p className="t-body">{tr('此操作无法撤销。这个目标和它的历史记录都会被删除，工作区里已有的文件会留在原处。')}</p>
        <DeleteDoing method="goals.delete_preview" params={{ goal_id: g.goal_id }} />
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button className="btn" onClick={() => setDlg(null)}>{tr('取消')}</button>
          <button className="btn danger" disabled={delBusy} onClick={del}>{tr('删除')}</button>
        </div>
      </Dialog>}
    </>
  )
}

/** 「设为子目标」选择器：打开时才向 Core 取候选（不含自己、子孙和现在的上级，Core 算好）；开着时 goal.updated 尾部去抖 2 s 重取 */
function NestDialog({ goalId, onClose, onPick }: { goalId: string; onClose: () => void; onPick: (id: string) => void }) {
  const c = useCore()
  const [list, setList] = useState<ParentCandidate[] | null>(null)
  const load = () => loadParentCandidates((m, p) => c.request(m, p), goalId).then(setList).catch(() => setList((l) => l ?? []))
  useEffect(() => { void load() }, [goalId]) // eslint-disable-line react-hooks/exhaustive-deps
  const tm = useRef<number | undefined>(undefined)
  useEvents(['goal.updated'], () => { clearTimeout(tm.current); tm.current = window.setTimeout(() => void load(), 2000) })
  useEffect(() => () => clearTimeout(tm.current), [])
  return (
    <Dialog title={tr('设为子目标')} onClose={onClose}>
      <ul className="goals-rows gd-pick">
        {(list ?? []).map((x) => <li key={x.goal_id}><button className="goal-row" onClick={() => onPick(x.goal_id)}>
          <span className="t-body grow">{tr('设为「{0}」的子目标', x.title)}</span>
        </button></li>)}
      </ul>
    </Dialog>
  )
}

function TextDialog({ title, placeholder, ok, initial, onClose, onOk }: { title: string; placeholder: string; ok: string; initial: string; onClose: () => void; onOk: (v: string) => Promise<boolean> }) {
  const [v, setV] = useState(initial)
  const [busy, setBusy] = useState(false)
  const inp = useRef<HTMLInputElement>(null)
  useEffect(() => { inp.current?.select() }, [])
  const val = v.trim()
  const can = !!val && val !== initial.trim() && !busy
  const submit = async () => { if (!can) return; setBusy(true); const r = await onOk(val); setBusy(false); if (r) onClose() }
  return (
    <Dialog title={title} onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); submit() }}>
        <input ref={inp} className="input sq t-body" value={v} placeholder={placeholder} aria-label={placeholder || title} onChange={(e) => setV(e.target.value)} autoFocus />
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button type="button" className="btn" onClick={onClose}>{tr('取消')}</button>
          <button type="submit" className="btn primary" disabled={!can}>{ok}</button>
        </div>
      </form>
    </Dialog>
  )
}
