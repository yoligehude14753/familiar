// 目标页：追踪与个人目标各预览三项，分类目录进入完整列表；主动发现每次看一个分类。
// ⋯ 里是列表选项（优先显示 / 显示副标题 / 自动排序，只存本机）、已完成的目标和「后台在做什么」。#/goals?g=<id> 是详情（归 goals-detail），?job=<id> 打开运行记录。
// 开了持续推进的目标行下多一行状态（components/GoalLoop LoopMark）；系统预设目标（goals.list {source:'system'}）单独一组「Familiar 自己在做的事」，
// 不能拖动、不能勾完成，行尾开关 = 暂停 / 恢复它的持续推进。
// 按项目分组（lib/goalGroups，docs/design/work-graph.md）：归得出项目的目标（不分自己开的还是接过来的）每个项目一组，组名是整条链、能改名；
// 归不出的照原样列在「目标」/「从别的 AI 工具接过来的」里。每个目标行尾可以把它放到别的项目、新起一个项目或不放进任何项目。
import { useEffect, useRef, useState } from 'react'
import './feed-goals.css'
import { go, useCore, useEvents, useQuery, useRoute } from '../lib/core'
import { router } from '../lib/router'
import { usePagedGoals } from '../lib/pagedGoals'
import { TaskRow, useTaskUi } from './TaskTracking'
import { Switch } from '../components/ui'
import { when } from '../lib/format'
import type { Goal, Task } from '../lib/types'
import { Icon } from '../components/Icon'
import { Dialog, Loading, Menu, RadioMark, toast, transition } from '../components/ui'
import { t as tr } from '../lib/i18n'
import { NEWSIDE_PREFILL } from './Chat'
import { GoalDetail } from './GoalDetail'
import { DiscoveryWindow, useDiscoveryRows } from '../components/DiscoveryWindow'
import { LoopMark, useLoopAct } from '../components/GoalLoop'
import { GoalStateLine } from '../components/GoalParts'
import { goalTitle } from '../lib/goalView'
import { BackgroundPanel } from '../components/BackgroundPanel'
import { doneToast, goalText, handoffLine, loopOn, loopProgress, projectCount, type GoalEnded } from '../lib/goalLoop'
import { NEW_GROUP, chainText, moveParams, sectionFor, splitByProject, type GoalGroup, type GroupRef } from '../lib/goalGroups'
import { goalsBackRoute, goalsPageOf, type GoalView, type GoalsPage } from '../lib/goalsPage'
// WP-3：3 步导览第 2 步（计划 §三 WP-3 / CONTRACT §3.3）。`#/goals?v=handoff` 在演示态下渲染 lib/tourPreview.ts 的 3 行预制目标
// （LoopMark 与 handoffLine 都走真实组件与真实格式化函数），开关一律点不动，一个字节都不写 Core。
import { demoAt, useTour } from '../lib/onboarding'
import { TOUR_GOALS, TOUR_GOALS_HEAD, tourGoalMeta } from '../lib/tourPreview'

const FOLD = 3

// 一级页只放「追踪」「目标」各前 3 项和「更多」入口（主动发现、项目、从别的 AI 工具发现的、Familiar 自己在做的事各一行，都是普通分栏行）；
// 主动发现的卡片只在二级页 #/goals?v=discovery 里展示，其余分组同样在二级页 #/goals?v=<GoalView>
const viewTitle = (view: GoalView) => ({ tracking: tr('追踪'), goals: tr('目标'), discovery: tr('主动发现'), projects: tr('项目'), handoff: tr('其他 AI 工具'), system: tr('系统目标') })[view]

export function Goals() {
  const page = goalsPageOf(useRoute().q)
  return page.kind === 'detail' ? <GoalDetail key={page.goalId} id={page.goalId} /> : <GoalList page={page} />
}

// ---------- 列表选项（⋯，只存本机，不跨设备同步） ----------
type ListOpts = { first: 'tracking' | 'goals'; subtitles: boolean; autoSort: boolean }
const OPTS_KEY = 'pam.goals.listopts'
function useListOpts(): [ListOpts, (p: Partial<ListOpts>) => void] {
  const [o, setO] = useState<ListOpts>(() => {
    try { return { first: 'tracking', subtitles: true, autoSort: true, ...JSON.parse(localStorage.getItem(OPTS_KEY) || '{}') } } catch { return { first: 'tracking', subtitles: true, autoSort: true } }
  })
  const set = (p: Partial<ListOpts>) => setO((cur) => { const n = { ...cur, ...p }; localStorage.setItem(OPTS_KEY, JSON.stringify(n)); return n })
  return [o, set]
}

/** 收到事件后 2 秒尾部去抖再重拉（照 Muse GOAL_ACTIVITY_INVALIDATE_DEBOUNCE_MS） */
function useDebouncedRefetch(events: string[], f: () => void) {
  const tm = useRef<number | undefined>(undefined)
  const ref = useRef(f); ref.current = f
  useEvents(events, () => { clearTimeout(tm.current); tm.current = window.setTimeout(() => ref.current(), 2000) })
  useEffect(() => () => clearTimeout(tm.current), [])
}

/** 新旁聊 + 预填（不发送）：写 sessionStorage，聊天页的新旁聊输入框接住 */
function openSideDraft(text: string) {
  sessionStorage.setItem(NEWSIDE_PREFILL, text)
  go('chat')
}

function GoalList({ page }: { page: GoalsPage }) {
  const c = useCore()
  const tour = useTour()
  const job = useRoute().q.get('job')
  const view = page.kind === 'section' ? page.view : null
  const backRoute = goalsBackRoute(page)
  const openView = (target: GoalView) => transition(() => go('goals', { v: target }))
  const goals = usePagedGoals<Goal, GoalGroup>({}, [])
  const tasks = useQuery<{ tasks: Task[] }>('tasks.list', {}, [])
  const system = usePagedGoals<Goal>({ source: 'system' }, [])
  useDebouncedRefetch(['goal.updated'], goals.refetch)
  useDebouncedRefetch(['goal.updated'], system.refetch)
  useDebouncedRefetch(['tasks.updated'], tasks.refetch)
  const [opts, setOpts] = useListOpts()
  const [hidden, setHidden] = useState<Set<string>>(new Set()) // 刚勾完成、等 Core 回来前先藏起来
  const [doneOpen, setDoneOpen] = useState(false)
  const [bgOpen, setBgOpen] = useState(false)
  const taskList = tasks.data?.tasks ?? []
  const ui = useTaskUi(tasks)

  const all = (goals.data?.goals ?? []).filter((g) => !hidden.has(g.goal_id) && g.source !== 'system')
  const ids = new Set(all.map((g) => g.goal_id))
  // 列表只放根目标（子目标在详情里）；父目标不在 active 列表里的子目标也当根
  const roots = all.filter((g) => !g.parent_id || !ids.has(g.parent_id))
  const sorted = opts.autoSort ? [...roots].sort((a, b) => (b.updated_at ?? 0) - (a.updated_at ?? 0)) : roots
  const tracking = sorted.filter((g) => g.source === 'assistant_tracking')
  // 归得出项目的每个项目一组；归不出的照原样分在「目标」和「从别的 AI 工具接过来的」里
  const { sections, rest } = splitByProject(sorted.filter((g) => g.source !== 'assistant_tracking'))
  // 从聊天里消息顶上的标签点过来（#/goals?grp=<链上各层 id>）：滚到那一组，组名亮着
  const grp = sectionFor(sections, useRoute().q.get('grp'))?.key
  const mine = rest.filter((g) => !g.origin)
  const handoff = rest.filter((g) => !!g.origin)
  const [renaming, setRenaming] = useState<GroupRef[] | null>(null)
  const [moving, setMoving] = useState<Goal | null>(null)
  // 刷新回来的 active 列表里已经没有的 id 就不用再藏：之后从详情或助手改回 active 的目标能正常回到列表
  useEffect(() => {
    const live = new Set((goals.data?.goals ?? []).map((g) => g.goal_id))
    setHidden((h) => { const n = new Set([...h].filter((id) => live.has(id))); return n.size === h.size ? h : n })
  }, [goals.data])
  const loading = (goals.loading && !goals.data) || (tasks.loading && !tasks.data)
  useEffect(() => { if (grp && !loading) document.querySelector(`[data-grp="${CSS.escape(grp)}"]`)?.scrollIntoView({ block: 'start' }) }, [grp, loading])
  const failed = (!!goals.error && !goals.data) || (!!tasks.error && !tasks.data) // 目标和任务的错误合成一行（E26）
  const trkCount = tracking.length + taskList.length
  const retry = () => { if (goals.error) goals.refetch(); if (tasks.error) tasks.refetch() }

  const complete = async (g: Goal) => {
    setHidden((h) => new Set(h).add(g.goal_id))
    try {
      const r = await c.request<{ ended?: GoalEnded }>('goals.update', { goal_id: g.goal_id, status: 'completed' })
      toast(doneToast(goalTitle(g), r?.ended), { action: { label: tr('撤销'), run: () => undoComplete(g) } }); goals.refetch()
    } catch {
      setHidden((h) => { const n = new Set(h); n.delete(g.goal_id); return n })
      toast(tr('没能标记完成，稍后再试'), { tone: 'bad' })
    }
  }
  const undoComplete = async (g: Goal) => {
    try {
      await c.request('goals.update', { goal_id: g.goal_id, status: 'active' })
      setHidden((h) => { const n = new Set(h); n.delete(g.goal_id); return n }); goals.refetch()
    } catch { toast(tr('没能恢复这个目标，稍后再试'), { tone: 'bad' }) }
  }
  const reorder = async (order: string[]) => {
    const pos = new Map(order.map((id, i) => [id, i]))
    goals.setData((d) => d && { ...d, goals: [...d.goals].sort((a, b) => (pos.get(a.goal_id) ?? 1e9) - (pos.get(b.goal_id) ?? 1e9)) })
    try { await c.request('goals.reorder', { ids: order }) } catch { toast(tr('顺序没保存上，稍后再试'), { tone: 'bad' }); goals.refetch() }
  }
  const open = (g: Goal) => transition(() => go('goals', { g: g.goal_id }))
  const systemGoals = system.data?.goals ?? []
  const systemGroup = <SystemGroup goals={systemGoals} subs={opts.subtitles} onOpen={open} onChanged={system.refetch} />
  const discovery = useDiscoveryRows()
  // 导览第 2 步：整页换成预制态（真实列表照旧在后面，导览一收尾立刻回来）
  if (demoAt(tour, 'goals')) return <TourGoals />
  const projects = projectCount(goals.data, sections)
  const moreEntries: MoreEntry[] = loading ? [] : ([
    { view: 'discovery', icon: 'sparkle', count: discovery.count },
    { view: 'projects', icon: 'folder', count: projects },
    { view: 'handoff', icon: 'link', count: projects === null ? null : handoff.length },
    { view: 'system', icon: 'clock', count: systemGoals.length },
  ] as MoreEntry[]).filter((entry) => entry.count !== 0)
  const addTracking = <button className="icon-btn goals-add" onClick={() => openSideDraft(tr('我想让你帮我追踪') + ' ')} aria-label={tr('追踪新内容')} title={tr('追踪新内容')}><Icon name="plus" size={20} /></button>

  const trackingGroup = (
    <section className="goals-group" aria-label={tr('追踪')}>
      {!view && <div className="goals-group-head">
        <h2 className="goals-group-title">{tr('追踪')}</h2>
        {addTracking}
      </div>}
      {loading ? <RowSkeleton /> : trkCount === 0 && !failed ? (
        <p className="t-body muted goals-note">{tr('尚未追踪任何内容')}</p>
      ) : (<>
        {trkCount > 0 && <Fold forceOpen={!!view || (!!job && taskList.some((t) => t.job_id === job))} onAll={() => openView('tracking')} rows={[
          ...tracking.map((g) => ({ key: g.goal_id, drag: g.goal_id, node: (d: DragProps | null) => <GoalRow g={g} subs={opts.subtitles} onOpen={() => open(g)} onDone={() => complete(g)} drag={d} /> })),
          ...taskList.map((t) => ({ key: 'task-' + t.job_id, node: () => <TaskRow t={t} hl={job === t.job_id} subs={opts.subtitles} onOpen={() => ui.open(t)} onToggle={(v) => ui.toggle(t, v)} /> })),
        ]} dragIds={opts.autoSort ? null : tracking.map((g) => g.goal_id)} onReorder={reorder} />}
        {failed && <p className="t-body muted goals-note" role="alert">{tr('目标暂时加载不出来')} <button type="button" className="link-btn" onClick={retry}>{tr('重试')}</button></p>}
      </>)}
    </section>
  )
  const goalsGroup = mine.length > 0 || loading ? (
    <section className="goals-group" aria-label={tr('目标进展')}>
      {!view && <div className="goals-group-head"><h2 className="goals-group-title">{tr('目标进展')}</h2></div>}
      {loading ? <RowSkeleton /> : <Fold forceOpen={!!view} onAll={() => openView('goals')} rows={mine.map((g) => ({ key: g.goal_id, drag: g.goal_id, node: (d: DragProps | null) => <GoalRow g={g} subs={opts.subtitles} onOpen={() => open(g)} onDone={() => complete(g)} drag={d} onMove={() => setMoving(g)} /> }))}
        dragIds={opts.autoSort ? null : mine.map((g) => g.goal_id)} onReorder={reorder} />}
    </section>
  ) : null
  const handoffGroup = handoff.length > 0 && !loading ? (
    <section className="goals-group" aria-label={viewTitle('handoff')}>
      <Fold forceOpen rows={handoff.map((g) => ({ key: g.goal_id, node: () => <GoalRow g={g} subs={opts.subtitles} onOpen={() => open(g)} onDone={() => complete(g)} drag={null} meta={handoffLine(g.loop?.handoff)} onMove={() => setMoving(g)} /> }))}
        dragIds={null} onReorder={reorder} />
    </section>
  ) : null
  const projectGroups = loading ? null : sections.map((s) => (
    <section className={`goals-group ${grp === s.key ? 'hl' : ''}`} key={s.key} data-grp={s.key} aria-label={chainText(s.chain)}>
      <div className="goals-group-head">
        <h2 className="goals-group-title goals-chain">{s.chain.map((n, i) => <span key={n.node_id} className="goals-chain-seg">{i > 0 && <span className="goals-chain-sep" aria-hidden="true">›</span>}{n.name}</span>)}</h2>
        <button className="icon-btn goals-rename" onClick={() => setRenaming(s.chain)} aria-label={tr('给「{0}」改名', chainText(s.chain))} title={tr('改名')}><Icon name="edit" size={18} /></button>
      </div>
      <Fold forceOpen rows={s.goals.map((g) => ({ key: g.goal_id, node: () => <GoalRow g={g} subs={opts.subtitles} onOpen={() => open(g)} onDone={() => complete(g)} drag={null}
        meta={g.origin ? handoffLine(g.loop?.handoff) : undefined} onMove={() => setMoving(g)} /> }))} dragIds={null} onReorder={reorder} />
    </section>
  ))
  // 各尺寸均在标题行右端打开列表选项。
  const menu = [
    { heading: tr('优先显示'), label: tr('追踪'), radio: true, checked: opts.first === 'tracking', onSelect: () => setOpts({ first: 'tracking' }) },
    { label: tr('目标进展'), radio: true, checked: opts.first === 'goals', onSelect: () => setOpts({ first: 'goals' }) },
    { sep: true, label: tr('显示副标题'), checked: opts.subtitles, onSelect: () => setOpts({ subtitles: !opts.subtitles }) },
    { label: tr('自动排序'), checked: opts.autoSort, onSelect: () => setOpts({ autoSort: !opts.autoSort }) },
    { sep: true, label: tr('已完成的目标'), onSelect: () => setDoneOpen(true) },
    { label: tr('后台在做什么'), onSelect: () => setBgOpen(true) },
  ]
  const sectionLoading = view === 'system' ? system.loading && !system.data : loading ||
    (projects === null && ((view === 'projects' && !sections.length) || (view === 'handoff' && !handoff.length)))
  const sectionFailed = view === 'system' ? system.error && !system.data : goals.error && !goals.data
  const sectionContent = view === 'goals' ? goalsGroup : view === 'handoff' ? handoffGroup :
    view === 'projects' && sections.length ? projectGroups : view === 'system' && systemGoals.length ? systemGroup : null
  const blocks = (opts.first === 'goals' ? [goalsGroup, trackingGroup] : [trackingGroup, goalsGroup]).filter(Boolean)

  return (
    <div className="page-inner">
      <div className="content-col goals-page">
        {view ? (<>
          <div className="goals-head">
            <button className="icon-btn goals-back" onClick={() => { if (backRoute) transition(() => router.back({ page: 'goals', q: backRoute })) }} aria-label={tr('返回')} title={tr('返回')}><Icon name="back" /></button>
            <h1 className="t-page-title grow">{viewTitle(view)}</h1>
            {view === 'tracking' && addTracking}
            <Menu label={tr('更多')} items={menu} />
          </div>
          {view === 'tracking' ? trackingGroup : view === 'discovery' ? <DiscoveryWindow data={discovery} /> :
            sectionLoading ? <RowSkeleton /> : sectionFailed ? (
              <p className="t-body muted goals-note" role="alert">{tr('目标暂时加载不出来')} <button type="button" className="link-btn" onClick={view === 'system' ? system.refetch : retry}>{tr('重试')}</button></p>
            ) : sectionContent ?? <p className="t-body muted goals-note">{tr('还没有内容')}</p>}
        </>) : (<>
          <div className="goals-head">
            <h1 className="t-page-title grow">{tr('目标')}</h1>
            <Menu label={tr('更多')} items={menu} />
          </div>
          {blocks.map((b, i) => <div className="goals-preview" key={i}>{b}</div>)}
          <MoreGroups entries={moreEntries} onOpen={openView} />
        </>)}
      </div>
      {doneOpen && <CompletedDialog onClose={() => setDoneOpen(false)} onRestored={(id) => { setHidden((h) => { const n = new Set(h); n.delete(id); return n }); goals.refetch() }} />}
      {bgOpen && <BackgroundPanel onClose={() => setBgOpen(false)} />}
      {renaming && <RenameGroupDialog chain={renaming} onClose={() => setRenaming(null)} onDone={goals.refetch} />}
      {moving && <MoveGoalDialog goal={moving} groups={goals.data?.groups ?? []} onClose={() => setMoving(null)} onDone={goals.refetch} />}
      {ui.dialogs}
    </div>
  )
}

function RowSkeleton() {
  return (
    <ul className="goals-rows" aria-hidden="true">
      {[0, 1].map((k) => <li key={k} className="goal-row skel-row"><i className="skel goal-check-skel" /><span className="goal-text"><i className="skel" style={{ width: '45%' }} /><i className="skel" style={{ width: '75%' }} /></span></li>)}
    </ul>
  )
}

// ---------- 折叠 + 组内手动拖动 ----------
type DragProps = { draggable: true; onDragStart: (e: React.DragEvent) => void; onDragOver: (e: React.DragEvent) => void; onDrop: (e: React.DragEvent) => void; onDragEnd: () => void; dragging: boolean; onKey: (e: React.KeyboardEvent) => void }
type FoldRow = { key: string; drag?: string; node: (d: DragProps | null) => React.ReactNode }
function Fold({ rows, forceOpen, dragIds, onReorder, onAll }: { rows: FoldRow[]; forceOpen?: boolean; dragIds: string[] | null; onReorder: (ids: string[]) => void; onAll?: () => void }) {
  const [open, setOpen] = useState(false)
  const [dragging, setDragging] = useState<string | null>(null)
  const expanded = open || forceOpen
  // 一级页（给了 onAll）固定只露前 FOLD 项，其余进二级页；二级页 forceOpen 全露
  const capped = !!onAll && !forceOpen
  const shown = capped ? rows.slice(0, FOLD) : expanded || rows.length <= FOLD + 1 ? rows : rows.slice(0, FOLD)
  const move = (id: string, to: number) => {
    if (!dragIds) return
    const cur = dragIds.filter((x) => x !== id)
    cur.splice(Math.max(0, Math.min(to, cur.length)), 0, id)
    if (cur.join() !== dragIds.join()) onReorder(cur)
  }
  const props = (id: string): DragProps | null => dragIds && dragIds.includes(id) ? {
    draggable: true, dragging: dragging === id,
    onDragStart: (e) => { setDragging(id); e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', id) },
    onDragOver: (e) => { if (dragging && dragging !== id) { e.preventDefault(); e.dataTransfer.dropEffect = 'move' } },
    onDrop: (e) => { e.preventDefault(); if (dragging && dragging !== id) move(dragging, dragIds.indexOf(id)); setDragging(null) },
    onDragEnd: () => setDragging(null),
    onKey: (e) => { if (e.altKey && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) { e.preventDefault(); move(id, dragIds.indexOf(id) + (e.key === 'ArrowUp' ? -1 : 1)) } },
  } : null
  return (
    <ul className="goals-rows">
      {shown.map((r) => <li key={r.key} id={r.key.startsWith('task-') ? r.key : undefined}>{r.node(r.drag ? props(r.drag) : null)}</li>)}
      {capped && rows.length > FOLD && (
        <li><button className="goal-row goal-more" onClick={onAll}>
          <span className="goal-lead" aria-hidden="true"><Icon name="chev" size={16} /></span>
          <span className="t-body muted">{tr('全部 {0} 项', rows.length)}</span>
        </button></li>
      )}
      {!capped && rows.length > FOLD + 1 && !forceOpen && (
        <li><button className="goal-row goal-more" onClick={() => setOpen(!open)} aria-expanded={open}>
          <span className="goal-lead" aria-hidden="true"><Icon name="grip" size={16} /></span>
          <span className="t-body muted">{open ? tr('收起@@goals') : tr('再显示 {0} 项', rows.length - FOLD)}</span>
        </button></li>
      )}
    </ul>
  )
}

function GoalRow({ g, subs, onOpen, onDone, drag, meta, onMove }: { g: Goal; subs: boolean; onOpen: () => void; onDone: () => void; drag: DragProps | null; meta?: string; onMove?: () => void }) {
  const title = goalTitle(g)
  return (
    <div className={`goal-row lean ${drag?.dragging ? 'dragging' : ''}`} draggable={drag ? true : undefined}
      onDragStart={drag?.onDragStart} onDragOver={drag?.onDragOver} onDrop={drag?.onDrop} onDragEnd={drag?.onDragEnd}>
      <span className="goal-lead"><button className="goal-check" role="checkbox" aria-checked={false} onClick={onDone} aria-label={tr('完成 {0}', title)} title={tr('完成 {0}', title)} /></span>
      <button className="goal-main" onClick={onOpen}>
        <span className="goal-text">
          <span className="t-card-title goal-title">{title}</span>
          <GoalStateLine g={g} subs={subs} meta={subs ? meta : undefined} />
        </span>
        {!drag && !onMove && <span className="goal-tail" aria-hidden="true"><Icon name="chev" size={16} /></span>}
      </button>
      {onMove && <button className="icon-btn goal-move" onClick={onMove} aria-label={tr('把「{0}」放到别的项目', title)} title={tr('放到别的项目')}><Icon name="more" size={20} /></button>}
      {drag && <button className="icon-btn goal-grip" onKeyDown={drag.onKey} aria-label={tr('调整「{0}」的顺序（Alt+↑/↓）', title)} title={tr('拖动调整顺序')}><Icon name="drag-lines" /></button>}
    </div>
  )
}

// ---------- 按项目分组：改名、把目标放到别的项目（goals.group.rename / goals.group.move） ----------
/** 一个分组的整条链，每一层一个输入框；改过的那几层各发一次改名。改成和另一个项目一样的名字 = 两个并成一个 */
function RenameGroupDialog({ chain, onClose, onDone }: { chain: GroupRef[]; onClose: () => void; onDone: () => void }) {
  const c = useCore()
  const [names, setNames] = useState(chain.map((n) => n.name))
  const [busy, setBusy] = useState(false)
  const changed = chain.map((n, i) => ({ node_id: n.node_id, name: names[i].trim(), old: n.name })).filter((x) => x.name && x.name !== x.old)
  const save = async () => {
    if (!changed.length) return onClose()
    setBusy(true)
    try {
      let merged = false
      for (const x of changed) merged = !!(await c.request<{ merged?: boolean }>('goals.group.rename', { node_id: x.node_id, name: x.name }))?.merged || merged
      if (merged) toast(tr('已经有同名的项目，两个并成一个了'))
      onDone(); onClose()
    } catch { toast(tr('名字没改成，稍后再试'), { tone: 'bad' }); setBusy(false) }
  }
  return (
    <Dialog title={tr('改项目的名字')} onClose={onClose}>
      <form className="goals-rename-form" onSubmit={(e) => { e.preventDefault(); void save() }}>
        {chain.map((n, i) => <input key={n.node_id} className="input sq t-body" value={names[i]} aria-label={tr('「{0}」的新名字', n.name)} autoFocus={i === chain.length - 1}
          onChange={(e) => setNames((cur) => cur.map((v, k) => (k === i ? e.target.value : v)))} />)}
        {changed.length > 0 && <p className="t-caption muted">{tr('同名项目会合并。')}</p>}
        <div className="row" style={{ justifyContent: 'flex-end', gap: 8 }}>
          <button type="button" className="btn" onClick={onClose}>{tr('取消')}</button>
          <button type="submit" className="btn primary" disabled={busy || names.some((v) => !v.trim())}>{tr('保存')}</button>
        </div>
      </form>
    </Dialog>
  )
}

/** 把一个目标放到现有的项目、新起一个项目，或者不放进任何项目 */
function MoveGoalDialog({ goal, groups, onClose, onDone }: { goal: Goal; groups: GoalGroup[]; onClose: () => void; onDone: () => void }) {
  const c = useCore()
  const cur = goal.under?.length ? goal.under[goal.under.length - 1].node_id : ''
  const [pick, setPick] = useState(cur)
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const params = moveParams(goal.goal_id, pick, name)
  const save = async () => {
    if (!params) return
    if (pick === cur) return onClose()
    setBusy(true)
    try { await c.request('goals.group.move', params); onDone(); onClose() }
    catch { toast(tr('没放成，稍后再试'), { tone: 'bad' }); setBusy(false) }
  }
  const opt = (id: string, label: string) => (
    <li key={id || 'none'}><button type="button" className="goal-row goals-move-opt" role="radio" aria-checked={pick === id} onClick={() => setPick(id)}>
      <RadioMark on={pick === id} /><span className="t-body">{label}</span>
    </button></li>
  )
  return (
    <Dialog title={tr('把「{0}」放到哪个项目', goalTitle(goal))} onClose={onClose}>
      <ul className="goals-rows goals-move" role="radiogroup" aria-label={tr('项目')}>
        {groups.map((x) => opt(x.node_id, chainText(x.path)))}
        {opt('', tr('不放进任何项目'))}
        {opt(NEW_GROUP, tr('新的项目'))}
      </ul>
      {pick === NEW_GROUP && <input className="input sq t-body" value={name} autoFocus placeholder={tr('项目的名字')} aria-label={tr('项目的名字')} onChange={(e) => setName(e.target.value)} />}
      <div className="row" style={{ justifyContent: 'flex-end', gap: 8 }}>
        <button type="button" className="btn" onClick={onClose}>{tr('取消')}</button>
        <button type="button" className="btn primary" disabled={busy || !params} onClick={() => void save()}>{tr('完成')}</button>
      </div>
    </Dialog>
  )
}

// ---------- 一级页「更多」：项目 / 从别的 AI 工具发现的 / Familiar 自己在做的事各一行，点进二级页；都没有就不出这一组 ----------
type MoreEntry = { view: GoalView; icon: string; count: number | null }
function MoreGroups({ entries, onOpen }: { entries: MoreEntry[]; onOpen: (view: GoalView) => void }) {
  if (!entries.length) return null
  return (
    <section className="goals-group goals-directory" aria-label={tr('更多')}>
      <ul className="goals-rows">
        {entries.map((entry) => <li key={entry.view}><button className="goal-row goal-more" onClick={() => onOpen(entry.view)}>
          <span className="goal-lead" aria-hidden="true"><Icon name={entry.icon} size={20} /></span>
          <span className="goal-text">{viewTitle(entry.view)}</span>
          {entry.count === null ? <span className="spin xs" aria-label={tr('正在加载')} /> : <span className="t-caption goal-count">{entry.count}</span>}
          <span className="goal-tail" aria-hidden="true"><Icon name="chev" size={16} /></span>
        </button></li>)}
      </ul>
    </section>
  )
}

// ---------- Familiar 自己在做的事：系统预设目标（source=system），没有就不出这一组 ----------
function SystemGroup({ goals, subs, onOpen, onChanged }: { goals: Goal[]; subs: boolean; onOpen: (g: Goal) => void; onChanged: () => void }) {
  const { act, busy } = useLoopAct()
  if (!goals.length) return null
  const toggle = async (g: Goal, on: boolean) => { if (!busy && await act(g.goal_id, on ? 'resume' : 'pause')) onChanged() }
  return (
    <section className="goals-group" aria-label={viewTitle('system')}>
      <ul className="goals-rows">
        {goals.map((g) => {
          const l = g.loop
          const on = !!l?.display?.on && !l.display.can_resume
          const sub = goalText(loopProgress(l) || g.summary || g.description || '')
          return <li key={g.goal_id}><div className={`goal-row task-row sys-row ${on ? '' : 'off'}`}>
            <button className="goal-main" onClick={() => onOpen(g)}>
              <span className="goal-lead goal-task-ic" aria-hidden="true"><Icon name="sparkle" /></span>
              <span className="goal-text">
                <span className="t-card-title goal-title task-title">{goalTitle(g)}</span>
                {subs && sub && <span className="t-body muted goal-sub">{sub}</span>}
                <LoopMark l={l} />
              </span>
            </button>
            {loopOn(l) && <Switch on={on} label={on ? tr('暂停 {0}', goalTitle(g)) : tr('恢复 {0}', goalTitle(g))} onChange={(v) => toggle(g, v)} />}
          </div></li>
        })}
      </ul>
    </section>
  )
}

// 第 2 步的三项目标与聊天进展卡共用 TOUR_GOALS。
// 行结构与真实「从别的 AI 工具发现的」组一致（GoalRow 的 goal-row / goal-text / goal-state 三层 + Fold 的 ul.goals-rows），
// 状态那半句走 GoalLoop 的 LoopMark（正在做… / 等你定），右边走 lib/goalLoop 的 handoffLine（从 {tool} 发现 · {project} · {月日}）。
function TourGoals() {
  return (
    <div className="page-inner">
      <div className="content-col goals-page">
        <div className="goals-head">
          <button className="icon-btn goals-back" disabled aria-label={tr('返回')} title={tr('返回')}><Icon name="back" /></button>
          <h1 id="tour-goals-title" className="t-page-title grow">{TOUR_GOALS_HEAD}</h1>
        </div>
        <section className="goals-group" data-tour="goals-handoff" aria-labelledby="tour-goals-title">
          <ul className="goals-rows">
            {TOUR_GOALS.map((g) => (
              <li key={g.goal_id}>
                <div className="goal-row lean">
                  <span className="goal-lead"><button className="goal-check" role="checkbox" aria-checked={false} disabled aria-label={tr('完成 {0}', g.title)} title={tr('完成 {0}', g.title)} /></span>
                  <span className="goal-main">
                    <span className="goal-text">
                      <span className="t-card-title goal-title">{g.title}</span>
                      <span className="t-caption goal-state"><LoopMark l={g.loop} /><span className="goal-state-note">{tourGoalMeta(g.handoff)}</span></span>
                    </span>
                  </span>
                </div>
              </li>
            ))}
          </ul>
          <hr className="goals-divider" />
        </section>
      </div>
    </div>
  )
}
// ---------- 已完成的目标 ----------
function CompletedDialog({ onClose, onRestored }: { onClose: () => void; onRestored: (id: string) => void }) {
  const c = useCore()
  const q = usePagedGoals<Goal>({ status: 'completed' }, ['goal.updated'])
  const doneAt = (g: Goal) => g.completed_at ?? g.updated_at ?? 0 // 旧数据没有 completed_at 时退回 updated_at
  const list = [...(q.data?.goals ?? [])].sort((a, b) => doneAt(b) - doneAt(a))
  const restore = async (g: Goal) => {
    q.setData((d) => d && { goals: d.goals.filter((x) => x.goal_id !== g.goal_id) })
    try { await c.request('goals.update', { goal_id: g.goal_id, status: 'active' }); onRestored(g.goal_id) }
    catch { toast(tr('没能恢复这个目标，稍后再试'), { tone: 'bad' }); q.refetch() }
  }
  return (
    <Dialog title={tr('已完成的目标')} onClose={onClose}>
      {q.loading && !q.data ? <Loading /> : q.error && !q.data ? (
        <p className="t-body muted goals-note" role="alert">{tr('目标暂时加载不出来')} <button type="button" className="link-btn" onClick={q.refetch}>{tr('重试')}</button></p>
      ) : list.length === 0 ? <p className="t-body muted goals-note">{tr('还没有已完成的目标')}</p> : (
        <ul className="goals-rows">
          {list.map((g) => (
            <li key={g.goal_id} className="goal-row">
              <span className="goal-lead"><button className="goal-check on" role="checkbox" aria-checked={true} onClick={() => restore(g)} aria-label={tr('标记为未完成：{0}', goalTitle(g))} title={tr('标记为未完成：{0}', goalTitle(g))}><Icon name="check" size={14} /></button></span>
              <span className="goal-text">
                <span className="t-card-title goal-title">{goalTitle(g)}</span>
                {doneAt(g) ? <span className="t-body muted goal-sub">{tr('{0} 完成', when(doneAt(g)))}</span> : null}
              </span>
            </li>
          ))}
        </ul>
      )}
      <div className="row" style={{ justifyContent: 'flex-end' }}><button className="btn" onClick={onClose}>{tr('完成')}</button></div>
    </Dialog>
  )
}
