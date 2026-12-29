// 目标的「持续推进」（CONTRACT goals.loop.update / goals.loop.runs）：列表行上的状态标记、目标详情的持续推进卡（含最近几圈）、
// 「让 mili 持续推进」表单。系统预设目标（source=system）只有暂停 / 恢复 / 立即跑一圈，没有停止，按工作段显示进度。
// 文案与映射在 lib/goalLoop.ts；目标页、详情用 goal.updated（change:"loop"）重拉，这里的操作直接用返回的目标更新。
import { useEffect, useState } from 'react'
import { go, useCore } from '../lib/core'
import { when } from '../lib/format'
import { bgHeld, canResume, canRunNow, EVERY_PRESETS, everyText, finishedText, goalText, lastStepDoParams, lastStepExecutable, lastStepResult, lastStepRetry, loopLine, loopOn, loopProgress, loopTone, nextText, runErrorText, runResult, segmentList, tokens, triggerText, untilText, usageText, waitingConfirm, waitingYou, type GoalLoop, type LoopOp, type LoopRun } from '../lib/goalLoop'
import { t as tr } from '../lib/i18n'
import type { Goal } from '../lib/types'
import { Icon } from './Icon'
import { Dialog, toast } from './ui'
import { userMessage } from '../lib/errors'
import { newRunRequestId } from '../lib/inspiration'
import { reviewCard } from '../lib/discovery'

/** 操作失败给用户看的话：bad_request 的说明 Core 已按语言写好（例如同时开着的持续推进到上限了），直接用 */
export function loopError(e: unknown): string {
  const x = e as { code?: string; raw?: string }
  return x?.code === 'bad_request' && x.raw ? x.raw : userMessage(e, tr('操作没成功，再试一次'))
}

/** goals.loop.update：成功回更新后的目标；失败弹出原因、回 null */
export function useLoopAct() {
  const c = useCore()
  const [busy, setBusy] = useState<LoopOp | null>(null)
  const act = async <G extends Goal>(goalId: string, op: LoopOp, extra: Record<string, unknown> = {}): Promise<G | null> => {
    setBusy(op)
    try {
      const r = await c.request<{ goals: G[] }>('goals.loop.update', { goal_id: goalId, op, ...extra })
      return r.goals?.[0] ?? null
    } catch (e) { toast(loopError(e), { tone: 'bad' }); return null } finally { setBusy(null) }
  }
  return { act, busy }
}

/** 列表行副标题下的一行：小标记 + 状态；没开 / 已结束不出（接过来的目标停在最后一步的写「等你定」） */
export function LoopMark({ l }: { l?: GoalLoop | null }) {
  if (waitingYou(l)) return <span className="t-caption lp-mark warn"><Icon name="hand" size={12} /><span className="lp-mark-text">{tr('等你定')}</span></span>
  if (waitingConfirm(l)) return <span className="t-caption lp-mark warn"><Icon name="hand" size={12} /><span className="lp-mark-text">{tr('待确认')}</span></span>
  if (!loopOn(l)) return null
  const tone = loopTone(l)
  return <span className={`t-caption lp-mark ${tone}`}>
    {l.display?.state === 'running' ? <span className="spin xs" aria-hidden="true" /> : <Icon name="refresh" size={12} />}
    <span className="lp-mark-text">{loopLine(l)}</span>
  </span>
}

type Detail = Goal & { session_id?: string | null }

/** 目标详情的「持续推进」节：开着显示卡；结束了一句说明 + 重新开始；没开过不出（入口在 ⋯ 菜单） */
export function LoopSection({ g, onChanged, onStart }: { g: Detail; onChanged: (g: Detail) => void; onStart: () => void }) {
  const { act, busy } = useLoopAct()
  const l = g.loop
  if (!l || l.last_step) return null // 接过来的目标交出了最后一步：由「等你定」那一块说
  const system = g.source === 'system'
  const head = <h2 id="gd-loop" className="t-section">{tr('持续推进')}</h2>
  if (!l.display?.on) {
    if (system) return null
    return (
      <section className="gd-sec" aria-labelledby="gd-loop">
        {head}
        <p className="t-body muted gd-text">{finishedText(l)}</p>
        {l.progress && <p className="t-body gd-text">{tr('做到哪：{0}', goalText(l.progress))}</p>}
        {g.status !== 'completed' && <div className="lp-actions">{l.reason === 'goal_done'
          // 目标完成时一起停的：重新打开后不自动续，点了按原来的设置接着推进（工作状态还在）
          ? <button className="btn primary sm" disabled={!!busy} onClick={async () => { const n = await act<Detail>(g.goal_id, 'start'); if (n) onChanged(n) }}>{tr('接着推进')}</button>
          : <button className="btn sm" onClick={onStart}>{tr('重新开始持续推进')}</button>}</div>}
      </section>
    )
  }
  return (
    <section className="gd-sec" aria-labelledby="gd-loop">
      {head}
      <LoopCard g={g} l={l} system={system} onChanged={onChanged} />
    </section>
  )
}

function LoopCard({ g, l, system, onChanged }: { g: Detail; l: GoalLoop; system: boolean; onChanged: (g: Detail) => void }) {
  const { act, busy } = useLoopAct()
  const [confirmStop, setConfirmStop] = useState(false)
  const run = async (op: LoopOp) => { const n = await act<Detail>(g.goal_id, op); if (n) onChanged(n); return !!n }
  const tone = loopTone(l)
  const segs = segmentList(l)
  const lr = l.last_run
  const [lrText, lrTone] = lr ? runResult(lr.status, lr.error, lr.reason_code) : ['', '' as const]
  const next = nextText(l)
  const err = l.display?.state === 'failing' ? runErrorText(lr?.error) : ''
  const lrErr = lr?.status === 'failed' ? runErrorText(lr.error) : ''
  // 同一句错误已在上面「最近一次出错」说过就不再在「上次运行」里重复
  const lrNote = lr ? lr.note || (lrErr && lrErr !== err ? lrErr : '') : ''
  return (
    <div className="lp-card">
      <p className="lp-status"><span className={`chip ${tone}`}>{loopLine(l)}</span></p>
      {err && <p className="t-body lp-err">{tr('最近一次出错：{0}', err)}</p>}
      <dl className="lp-kv">
        {!system && <><dt>{tr('结束条件')}</dt><dd>{goalText(l.done_when || '') || tr('一直做，直到你叫停')}{l.until_at ? <span className="muted">{' · ' + tr('最晚 {0}', untilText(l.until_at))}</span> : null}</dd></>}
        <dt>{tr('节奏')}</dt><dd>{everyText(l.every)}</dd>
        {!system && <><dt>{tr('做到哪')}</dt><dd>{goalText(l.progress || '') || <span className="muted">{tr('还没开始')}</span>}</dd></>}
        {system && !segs.length && <><dt>{tr('做到哪')}</dt><dd>{goalText(loopProgress(l)) || <span className="muted">{tr('还没开始')}</span>}</dd></>}
        {l.next && <><dt>{tr('下一步')}</dt><dd>{goalText(l.next)}</dd></>}
        {!!l.tried?.length && <><dt>{tr('试过走不通的')}</dt><dd><ul className="lp-list">{l.tried.map((x, i) => <li key={i}>{goalText(x)}</li>)}</ul></dd></>}
        <dt>{tr('上次运行')}</dt>
        <dd>{lr ? <>
          <span>{when(lr.at)}</span> <span className={`chip ${lrTone}`}>{lrText}</span>
          {lrNote && <span className="lp-note muted">{goalText(lrNote)}</span>}
        </> : <span className="muted">{tr('还没跑过')}</span>}</dd>
        <dt>{tr('下次运行')}</dt><dd>{next || <span className="muted">{bgHeld(l) ? tr('后台已暂停') : canResume(l) ? tr('停着，不会自动运行') : tr('还没定')}</span>}</dd>
        <dt>{tr('用量')}</dt><dd>{usageText(l)}</dd>
        <dt>{tr('一共跑了')}</dt><dd>{tr('{0} 圈', l.rounds ?? 0)}</dd>
      </dl>
      {segs.length > 0 && <ul className="goals-rows lp-segs">
        {segs.map((s) => <li key={s.key} className="lp-seg">
          <span className="t-card-title">{s.name}</span>
          <span className="t-body">{goalText(s.progress || '') || <span className="muted">{tr('还没开始')}</span>}</span>
          {s.next && <span className="t-body muted">{tr('下一步：{0}', goalText(s.next))}</span>}
          {s.updated_at ? <span className="t-caption muted">{tr('更新于 {0}', when(s.updated_at))}</span> : null}
        </li>)}
      </ul>}
      <div className="lp-actions">
        {l.display?.on && !canResume(l) && <button className="btn sm" disabled={!!busy} onClick={() => run('pause')}>{tr('暂停@@loop')}</button>}
        {canResume(l) && <button className="btn primary sm" disabled={!!busy} onClick={() => run('resume')}>{tr('恢复@@loop')}</button>}
        {l.display?.on && !canResume(l) && <button className="btn sm" disabled={!!busy || !canRunNow(l)} onClick={() => run('run')} title={l.display?.state === 'running' ? tr('这一圈还在跑') : undefined}>
          <Icon name="play" size={14} />{tr('立即跑一圈')}</button>}
        {!system && <button className="btn ghost sm danger-text" disabled={!!busy} onClick={() => setConfirmStop(true)}>{tr('停止@@loop')}</button>}
      </div>
      <Runs goalId={g.goal_id} stamp={`${l.rounds ?? 0}:${lr?.run_id ?? ''}:${lr?.status ?? ''}`} />
      {confirmStop && <Dialog title={tr('停止持续推进？')} onClose={() => setConfirmStop(false)}>
        <p className="t-body">{tr('停止后 mili 不再持续推进这个目标，目标本身还在。之后可以在「⋯」里重新开始。')}</p>
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button className="btn" onClick={() => setConfirmStop(false)}>{tr('取消')}</button>
          <button className="btn danger" disabled={!!busy} onClick={async () => { if (await run('stop')) setConfirmStop(false) }}>{tr('停止@@loop')}</button>
        </div>
      </Dialog>}
    </div>
  )
}

/** 「等你定」（T-079）的操作：点了就是确认（goals.last_step，和主聊天里那张卡同一条路）：不花钱的直接做，花钱的接付款卡；点了之后目标结束，这里换成结果那一行。
 *  「不要」先藏按钮，提示条 5 秒内可撤销，关掉才提交（同主动卡）。界面是详情页的「差一步」短卡（GoalParts）和底部主按钮（LastStepBar）。 */
export function useLastStep(g: Detail, onChanged: (g: Detail) => void) {
  const c = useCore()
  const [busy, setBusy] = useState(false)
  const [undoing, setUndoing] = useState(false)
  const ls = g.loop?.last_step ?? null
  const send = async (action: 'do' | 'no') => {
    setBusy(true)
    try {
      if (action === 'do' && ls && !lastStepExecutable(ls)) {
        // 还没有可执行版本：没出过卡的让 Core 先出卡（只出卡不执行），版本 0 的历史卡先 review 建第 1 版；刷新后按新版再由他点
        if (ls.item_id) await reviewCard(c, ls.item_id)
        const fresh = ls.item_id
          ? await c.request<{ goals: Detail[] }>('goals.get', { goal_id: g.goal_id })
          : await c.request<{ goals: Detail[] }>('goals.last_step', { goal_id: g.goal_id, action })
        if (fresh.goals?.[0]) onChanged(fresh.goals[0])
        toast(tr('请先查看这张卡的最新内容再确认'))
        return
      }
      // 未收到回执的这次点击重发时复用同一个 request_id（同 lib/discovery actRow）
      const key = action === 'do' ? 'pam.goal.last_step.request.' + JSON.stringify([g.goal_id, ls!.item_id, ls!.card_revision, ls!.active_attempt_id]) : ''
      const requestId = key ? sessionStorage.getItem(key) ?? newRunRequestId() : ''
      if (key) sessionStorage.setItem(key, requestId)
      const params = action === 'do' ? lastStepDoParams(g.goal_id, ls!, requestId) : { goal_id: g.goal_id, action }
      const r = await c.request<{ goals: Detail[]; session_id?: string | null; accepted?: boolean | null; reason?: string | null }>('goals.last_step', params)
      if (key && sessionStorage.getItem(key) === requestId) sessionStorage.removeItem(key)
      if (r.goals?.[0]) onChanged(r.goals[0])
      if (action === 'do' && r.accepted === false) { toast(tr('卡片已更新，请查看当前状态')); return }
      if (action === 'do') toast(tr('在主要聊天里替你做最后一步'), { tone: 'ok', action: r.session_id ? { label: tr('去看看'), run: () => go('chat', { s: r.session_id! }) } : undefined })
    } catch (e) { toast(loopError(e), { tone: 'bad' }) } finally { setBusy(false) }
  }
  const no = () => {
    setUndoing(true)
    toast(tr('这件事不做了，目标结束'), { ms: 5000, action: { label: tr('撤销'), run: () => setUndoing(false) }, onClose: (acted) => { if (!acted) send('no').finally(() => setUndoing(false)) } })
  }
  return { ls, busy, waiting: !!ls && ls.state === 'waiting' && !undoing, retry: !!ls && lastStepRetry(ls), send, no }
}
export type LastStepCtl = ReturnType<typeof useLastStep>

/** 定了之后那一行（替你做了 → 在做 / 办成了 / 没办成；不要 → 结束）；还在等你定的不出 */
export function LastStepResult({ ctl }: { ctl: LastStepCtl }) {
  const { ls } = ctl
  if (!ls || ls.state === 'waiting') return null
  return <p className={`t-body gd-text ${ls.progress?.state === 'failed' ? 'lp-err' : 'muted'}`}>{lastStepResult(ls)}</p>
}

/** 详情页底部的主按钮（+次要按钮；字是模型交出最后一步时写的）：贴着页面底边，滚到哪都在 */
export function LastStepBar({ ctl }: { ctl: LastStepCtl }) {
  if (!ctl.waiting && !ctl.retry) return null
  const yes = ctl.ls?.button?.trim(), no = ctl.ls?.no?.trim() // 两个按钮的字都是模型写的；主按钮没有字就整条不出（次要按钮不单独出）
  if (!yes) return null
  return (
    <div className="gd-cta">
      <button type="button" className="btn primary" disabled={ctl.busy} aria-busy={ctl.busy} onClick={() => ctl.send('do')}>{yes}</button>
      {ctl.waiting && no && <button type="button" className="btn ghost" disabled={ctl.busy} onClick={ctl.no}>{no}</button>}
    </div>
  )
}

/** 最近几圈：点开才拉 goals.loop.runs {limit:10}；stamp（圈数 + 上次那圈）变了重拉 */
function Runs({ goalId, stamp }: { goalId: string; stamp: string }) {
  const c = useCore()
  const [open, setOpen] = useState(false)
  const [runs, setRuns] = useState<LoopRun[] | null>(null)
  const [error, setError] = useState(false)
  const load = () => c.request<{ runs: LoopRun[] }>('goals.loop.runs', { goal_id: goalId, limit: 10 })
    .then((r) => { setRuns(r.runs ?? []); setError(false) }).catch(() => setError(true))
  useEffect(() => { if (open) load() }, [open, stamp]) // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="lp-runs">
      <button type="button" className="link-btn" aria-expanded={open} onClick={() => setOpen(!open)}>
        {tr('最近几圈')}<span className={`pw-chev ${open ? 'open' : ''}`} aria-hidden="true"><Icon name="down" size={14} /></span>
      </button>
      {open && (error && !runs ? <p className="t-body muted goals-note" role="alert">{tr('暂时加载不出来')} <button type="button" className="link-btn" onClick={load}>{tr('重试')}</button></p>
        : !runs ? <p className="t-body muted goals-note">{tr('正在加载')}</p>
        : !runs.length ? <p className="t-body muted goals-note">{tr('还没跑过')}</p>
        : <ul className="goals-rows">
          {runs.map((r) => {
            const [txt, tone] = runResult(r.status, r.error, r.reason_code)
            const why = triggerText(r.trigger)
            const rErr = runErrorText(r.error)
            const note = r.note || (rErr && rErr !== txt ? rErr : '')
            return <li key={r.run_id} className="lp-run">
              <span className="lp-run-head">
                <span className="t-body">{when(r.started_at)}</span>
                <span className={`chip ${tone}`}>{txt}</span>
                {why && <span className="t-caption muted">{why}</span>}
              </span>
              {note && <span className={`t-body ${r.status === 'failed' && !r.note ? 'lp-err' : 'muted'}`}>{goalText(note)}</span>}
              {!!r.tokens && <span className="t-caption muted">{tr('用量 {0}', tokens(r.tokens))}</span>}
            </li>
          })}
        </ul>)}
    </div>
  )
}

/** 「让 mili 持续推进」：结束条件（空 = 一直做）+ 节奏（不选 = 它自己定）；已开着时是改设置，工作状态保留 */
export function StartLoopDialog({ g, onClose, onChanged }: { g: Detail; onClose: () => void; onChanged: (g: Detail) => void }) {
  const { act, busy } = useLoopAct()
  const cur = loopOn(g.loop) ? g.loop : null
  const [doneWhen, setDoneWhen] = useState(cur?.done_when ?? '')
  const known = EVERY_PRESETS.some((p) => p.value === (cur?.every ?? ''))
  const [every, setEvery] = useState(cur?.every ?? '')
  const submit = async () => {
    if (busy) return
    const n = await act<Detail>(g.goal_id, 'start', { done_when: doneWhen.trim(), ...(every ? { every } : {}) })
    if (n) { onChanged(n); toast(cur ? tr('已更新') : tr('mili 开始持续推进这个目标'), { tone: 'ok' }); onClose() }
  }
  const presets = known ? EVERY_PRESETS : [...EVERY_PRESETS, { value: cur!.every!, label: everyText(cur!.every) }]
  return (
    <Dialog title={cur ? tr('修改持续推进') : tr('让 mili 持续推进')} onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); submit() }}>
        <p className="t-body muted lp-intro">{tr('我会在后台一点点推进这个目标，记着做到哪了，直到做成为止。')}</p>
        <label className="stack lp-field">
          <span className="t-card-title">{tr('做到什么算完')}</span>
          <input className="input sq t-body" value={doneWhen} autoFocus placeholder={tr('留空 = 一直做，直到你叫停')} onChange={(e) => setDoneWhen(e.target.value)} />
        </label>
        <div className="stack lp-field">
          <span className="t-card-title" id="lp-every">{tr('多久推进一次')}</span>
          <div className="seg lp-seg-pick" role="radiogroup" aria-labelledby="lp-every" style={{ flexWrap: 'nowrap', overflowX: 'auto', maxWidth: '100%' }}>
            {presets.map((p) => <button key={p.value} type="button" role="radio" aria-checked={every === p.value} style={{ whiteSpace: 'nowrap', flex: 'none' }} onClick={() => setEvery(p.value)}>{p.label}</button>)}
          </div>
        </div>
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button type="button" className="btn" onClick={onClose}>{tr('取消')}</button>
          <button type="submit" className="btn primary" disabled={!!busy}>{cur ? tr('保存') : tr('开始')}</button>
        </div>
      </form>
    </Dialog>
  )
}
