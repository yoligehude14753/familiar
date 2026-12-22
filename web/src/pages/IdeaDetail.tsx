// 点子详情（规格 ~/Documents/pam-muse-ref/specs/ideas-detail.md D01–D24）：#/ideas?i=<idea_id> 时 Ideas 页整页换成这里。
// 数据走 ideas.get；激活 ideas.execute（防重在 Core）；赞踩 ideas.feedback like/dislike/none；忽略在 ⋯ 菜单，撤销计时器在 ideaDismiss。
// 不显示分数、lane、执行指令、契约、内部 id 和任何英文枚举。
import { useCallback, useEffect, useRef, useState } from 'react'
import { go, useConn, useCore, useEvents } from '../lib/core'
import type { CoreError } from '../lib/client'
import type { IdeaDetailData } from '../lib/types'
import { DISCOVERY_ROUTE } from '../lib/goalsPage'

/** 从列表带过来先画头部的字段 */
import { Icon } from '../components/Icon'
import { Menu, toast, transition } from '../components/ui'
import { t as tr } from '../lib/i18n'
import { dismissIdea } from '../lib/ideaDismiss'
import { copyNow } from '../lib/clipboard'
import { openArtifact } from '../lib/artifactNav'
import { ideaNav, seedCache, openIdea } from '../lib/ideaNav'
export { openIdea }
import { openInspirationDetail } from '../lib/inspirationNav'
import { FileBadge } from '../components/FileCard'
import { router } from '../lib/router'
import './memory.css'

// D08：和 Core _no_notes 同一套写法（旧端 / 漏网兜底）；先去首尾括号和标点再比
const NONE_NOTES = /^(无|没有|暂无|并无|无需|不需要|没有需要|无前提|无需准备|none|none needed|nothing|nothing needed|n\/?a|not needed|no prerequisites?)$/i
const bareNotes = (s: string) => s.trim().replace(/^[\s(（[【「"'“”]+|[\s)）\]】」"'“”。.，,!！]+$/g, '')
const pageEl = () => document.getElementById('page')
type View = { kind: 'loading' } | { kind: 'error' } | { kind: 'gone' } | { kind: 'ok'; d: IdeaDetailData }

export function IdeaDetail({ id }: { id: string }) {
  const c = useCore()
  const [view, setView] = useState<View>({ kind: 'loading' })
  const [starting, setStarting] = useState(false)
  const [savingFeedback, setSavingFeedback] = useState(false)
  const [fb, setFb] = useState<'up' | 'down' | null>(null)
  const load = useCallback(() => c.request<{ idea: IdeaDetailData }>('ideas.get', { idea_id: id })
    .then((r) => { setView({ kind: 'ok', d: r.idea }); setFb(r.idea.feedback ?? null) })
    .catch((e: CoreError) => setView((v) => (v.kind === 'ok' && e.code !== 'not_found') ? v : { kind: e.code === 'not_found' ? 'gone' : 'error' })), [c, id])
  useEffect(() => { setView({ kind: 'loading' }); load(); const el = pageEl(); if (el) el.scrollTop = 0 }, [load])
  const d = view.kind === 'ok' ? view.d : null
  // D19：断线期间可能漏掉 ideas.updated，重新连上时重拉一次
  const conn = useConn()
  const online = conn.state === 'connected' || conn.state === 'local'
  const wasOnline = useRef(online)
  useEffect(() => { if (online && !wasOnline.current) load(); wasOnline.current = online }, [online, load])
  // D19：只在和这一张有关的事件到达时重拉
  useEvents(['ideas.updated', 'approval.requested', 'approval.decided', 'artifacts.updated', 'tasks.updated'], (e) => {
    const p = (e.payload || {}) as Record<string, unknown>
    if (e.event === 'ideas.updated') { if (!p.idea_id || p.idea_id === id) load(); return }
    if (!d?.session_id) return
    if (e.event.startsWith('approval.') ? (!p.session_id || p.session_id === d.session_id) : d.build_status !== 'not_started') load()
  })
  const back = () => {
    if (ideaNav.openedHash === location.hash) { ideaNav.openedHash = null; router.back({ page: 'goals', q: DISCOVERY_ROUTE }) }
    else router.replace('goals', DISCOVERY_ROUTE)
  }
  const openChat = (sid?: string | null) => { if (sid) transition(() => go('chat', { s: sid })) }

  const start = async () => {
    if (!d || starting) return
    setStarting(true)
    try {
      const r = await c.request<{ session_id: string; status: string }>('ideas.execute', { idea_id: d.idea_id })
      openChat(r.session_id)
    } catch (e) {
      const code = (e as CoreError).code
      toast(code === 'idea_unavailable' ? tr('这个点子现在不能开始') : code === 'not_found' ? tr('这个点子已经不在了') : tr('没能开始，稍后再试'), { tone: 'bad' })
      if (code === 'idea_unavailable') load()
      else if (code === 'not_found') setView({ kind: 'gone' })
    } finally { setStarting(false) }
  }
  const feedback = (k: 'up' | 'down') => {
    if (!d || savingFeedback) return
    setSavingFeedback(true)
    const prev = fb, next = fb === k ? null : k
    setFb(next)
    c.request('ideas.feedback', { idea_id: d.idea_id, kind: next === 'up' ? 'like' : next === 'down' ? 'dislike' : 'none' })
      .then(() => { if (next) toast(next === 'up' ? tr('会多推这类点子') : tr('会少推这类点子')) })
      .catch(() => { setFb(prev); toast(tr('没能保存，稍后再试'), { tone: 'bad' }) })
      .finally(() => setSavingFeedback(false))
  }
  // D17：系统分享只发标题和摘要（不发公开链接）；没有系统分享时复制到剪贴板
  const share = async () => {
    if (!d) return
    const text = [d.title, d.summary].filter(Boolean).join('\n')
    if (navigator.share) { try { await navigator.share({ title: d.title, text }); return } catch (e) { if ((e as Error).name === 'AbortError') return } }
    // http 入口（局域网 / Tailscale / Mac 壳加载局域网 Core）没有 navigator.clipboard：用 copyNow 同步 execCommand，和产物页一致（巡检 444934 I6）
    try { await copyNow(text); toast(tr('已复制到剪贴板')) } catch { toast(tr('未能复制到剪贴板'), { tone: 'bad' }) }
  }
  const dismiss = () => {
    if (!d) return
    dismissIdea(c, d.idea_id, d.title)
    back()
  }

  const seed = seedCache.get(id)
  const head: Partial<IdeaDetailData> | null = d ?? (seed ? { icon: seed.icon, title: seed.title ?? '', summary: seed.summary, date_label: seed.labels?.date } : null)
  const canDismiss = !!d && d.status === 'active' && d.build_status !== 'in_progress' && d.build_status !== 'complete'
  return (
    <div className="idea-detail">
      <header className="idd-top">
        <button className="icon-btn idd-round" onClick={back} aria-label={tr('返回')} title={tr('返回')}><Icon name="back" /></button>
        <h1 className="t-card-title idd-top-title">{tr('点子@@详情顶栏')}</h1>
        <div className="idd-top-end">{d && <Menu label={tr('更多')} btnClass="icon-btn idd-round" items={[{ label: tr('分享@@点子'), onSelect: share }, canDismiss && { label: tr('忽略'), onSelect: dismiss }]} />}</div>
      </header>
      <div className="idd-body">
        {view.kind === 'error' && !d ? <div className="idd-msg" role="alert"><p className="t-body">{tr('没能打开这个点子')}</p><button className="btn sm" onClick={() => { setView({ kind: 'loading' }); load() }}>{tr('重试')}</button></div>
          : view.kind === 'gone' ? <div className="idd-msg" role="alert"><p className="t-body">{tr('这个点子已经不在了')}</p><button className="btn sm" onClick={() => transition(() => go('goals', DISCOVERY_ROUTE))}>{tr('回到主动发现')}</button></div>
          : <>
            {head ? <Head d={head} /> : <div className="idd-skel" aria-hidden="true"><span className="skel idd-sk-ic" /><span className="skel h" style={{ width: '70%' }} /><span className="skel" style={{ width: '90%' }} /></div>}
            {d?.catalog_id && <button className="btn ghost" onClick={() => openInspirationDetail(d.catalog_id!)}>{tr('查看关联灵感')}</button>}
            {d ? <Sections d={d} openChat={openChat} /> : <div className="idd-skel" aria-hidden="true"><span className="skel" style={{ width: '40%' }} /><span className="skel" /><span className="skel" style={{ width: '80%' }} /></div>}
            {d && <div className="idd-fb" role="group" aria-label={tr('反馈')}>
              <button className="icon-btn" disabled={savingFeedback} aria-pressed={fb === 'up'} onClick={() => feedback('up')} aria-label={tr('多来点这种')} title={tr('多来点这种')}><Icon name="like" fill={fb === 'up'} /></button>
              <button className="icon-btn" disabled={savingFeedback} aria-pressed={fb === 'down'} onClick={() => feedback('down')} aria-label={tr('少来点这种')} title={tr('少来点这种')}><Icon name="dislike" fill={fb === 'down'} /></button>
            </div>}
          </>}
      </div>
      {d && <Footer d={d} starting={starting} onStart={start} openChat={openChat} />}
    </div>
  )
}

function Head({ d }: { d: Partial<IdeaDetailData> }) {
  const meta = [d.category_label, d.date_label].filter(Boolean).join(' · ')
  return <div className="idd-head">
    <div className="idd-meta">
      <span className="idd-icon" aria-hidden="true">{d.icon ? d.icon : <Icon name="idea" />}</span>
      {meta && <span className="t-caption">{meta}</span>}
    </div>
    <h2 className="t-page-title">{d.title}</h2>
    {d.summary && d.summary.trim() !== d.title?.trim() && <p className="t-body idd-summary">{d.summary}</p>}
  </div>
}

function Sections({ d, openChat }: { d: IdeaDetailData; openChat: (sid?: string | null) => void }) {
  const why = d.rationale && ![d.summary.trim(), d.title.trim()].includes(d.rationale.trim()) ? d.rationale : ''
  const notes = d.prerequisite_notes && !NONE_NOTES.test(bareNotes(d.prerequisite_notes)) ? d.prerequisite_notes : ''
  const plan = d.build_summary || (!d.items.length ? d.outcome : '')
  const showPlan = plan && ![d.summary.trim(), d.title.trim(), why.trim()].includes(plan.trim())
  const out = d.outputs
  const showResult = !!out.session && (d.build_status === 'complete' || (d.build_status === 'failed' && (out.artifacts.length + out.tasks.length) > 0))
  return <>
    {why && <section className="idd-sec"><h3 className="t-section">{tr('为什么提这个')}</h3><p className="t-body">{why}</p></section>}
    {(showPlan || d.items.length > 0) && <section className="idd-sec"><h3 className="t-section">{tr('我会怎么做')}</h3>
      {showPlan && <p className="t-body">{plan}</p>}
      {d.items.length > 0 && <ol className="idd-steps">{d.items.map((it, k) => <li key={k}><span className="idd-num t-caption">{k + 1}</span><div><div className="t-card-title">{it.title}</div>{it.summary && <div className="t-caption">{it.summary}</div>}</div></li>)}</ol>}
    </section>}
    {notes && <section className="idd-sec"><h3 className="t-section">{tr('开始前需要你')}</h3><p className="t-body idd-pre">{notes}</p></section>}
    {(d.data_connections.length > 0 || d.goal) && <section className="idd-sec"><h3 className="t-section">{tr('来源')}</h3>
      <ul className="idd-rows">
        {d.data_connections.map((s, k) => <li key={k} className="idd-row"><Icon name={srcIcon(s.source)} size={18} /><div className="grow"><div className="t-body">{s.source}</div>{s.why && <div className="t-caption">{s.why}</div>}</div>{s.status === 'not_connected' && <span className="t-caption">{tr('未连接')}</span>}</li>)}
        {d.goal && <li><button className="idd-row link" onClick={() => transition(() => go('goals', { g: d.goal!.goal_id }))}><Icon name="goal" size={18} /><span className="t-body grow">{tr('关联目标：{0}', d.goal.title)}</span><Icon name="chev" size={16} /></button></li>}
      </ul>
    </section>}
    {showResult && <section className="idd-sec"><h3 className="t-section">{tr('结果')}</h3>
      <ul className="idd-rows">
        <li><button className="idd-row link" onClick={() => openChat(out.session!.session_id)}><Icon name="chat" size={18} /><span className="t-body grow">{tr('对话：{0}', out.session!.title)}</span><Icon name="chev" size={16} /></button></li>
        {out.artifacts.map((a) => <li key={a.artifact_id}><button className="idd-row link" onClick={() => openArtifact(a.artifact_id, { title: a.title, ext: a.ext })}><span className="idd-badge"><FileBadge ext={a.ext || ''} size={20} /></span><span className="t-body grow">{a.title}</span><Icon name="chev" size={16} /></button></li>)}
        {out.tasks.map((x) => <li key={x.job_id}><button className="idd-row link" onClick={() => transition(() => go('goals', { job: x.job_id }))}><Icon name="clock" size={18} /><span className="t-body grow">{tr('定时任务：{0}', x.title)}</span><Icon name="chev" size={16} /></button></li>)}
      </ul>
    </section>}
  </>
}

/** 来源名称 → 线性图标（名称是 writer 写的人话，按关键字粗分） */
function srcIcon(s: string) {
  if (/聊天|对话|chat|conversation/i.test(s)) return 'chat'
  if (/目标|goal/i.test(s)) return 'goal'
  if (/动态|feed/i.test(s)) return 'feed'
  if (/网|搜索|web|search/i.test(s)) return 'globe'
  if (/设备|电脑|手机|device|computer|phone|mac/i.test(s)) return 'monitor'
  return 'diary'
}

function Footer({ d, starting, onStart, openChat }: { d: IdeaDetailData; starting: boolean; onStart: () => void; openChat: (sid?: string | null) => void }) {
  let status = '', spin = false
  let main: { label: string; run: () => void } | null = null
  let second: { label: string; run: () => void } | null = null
  const bs = d.build_status
  if (bs === 'in_progress') {
    spin = true
    if (d.waiting_approval) { status = tr('等你确认'); main = { label: tr('去确认'), run: () => openChat(d.session_id) } }
    else { status = tr('进行中@@点子'); main = { label: tr('查看进度'), run: () => openChat(d.session_id) } }
  } else if (bs === 'complete') { status = tr('已完成'); main = { label: tr('查看结果'), run: () => openChat(d.session_id) } }
  else if (d.status === 'dismissed') status = tr('已忽略')
  else if (d.status === 'expired') status = tr('已过期')
  else if (d.status === 'retired') status = tr('已失效')
  else if (bs === 'failed') {
    status = tr('没做成'); main = { label: tr('再试一次'), run: onStart }
    if (d.session_id) second = { label: tr('查看对话'), run: () => openChat(d.session_id) }
  } else main = { label: tr('就这么办'), run: onStart }
  if (!status && !main) return null
  const busy = starting && (main?.run === onStart)
  return <footer className="idd-foot">
    {status && <div className="t-caption idd-status" role="status">{spin && <span className="spin xs" aria-hidden="true" />}{status}</div>}
    {main && <button className="btn primary block idd-main" disabled={busy} aria-busy={busy} onClick={main.run}>{busy && <span className="spin xs" aria-hidden="true" />}{main.label}</button>}
    {second && <button className="btn block ghost idd-second" onClick={second.run}>{second.label}</button>}
  </footer>
}
