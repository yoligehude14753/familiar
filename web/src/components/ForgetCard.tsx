// 「忘掉 X」预览卡（T-097，原型 R2 72-forget，C01–C15）：三类条数一句（只列有的）、每类可展开看是哪几条（敏感的打点、材料不露正文）、
// 有目标 / 提醒 / 点子还用到时提示一句、「以后也不再记关于「X」的。」；「不忘了」「忘掉」走 forget.card.decide，结果以 Core 推的 state 为准。
// 断线时「忘掉」点不了；结果是别的设备点出来的写「已在另一台设备处理」。说法在 lib/forgetCard.ts。
import { useState } from 'react'
import { Icon } from './Icon'
import { toast } from './ui'
import { CoreError } from '../lib/client'
import { useConn, useCore } from '../lib/core'
import { nodeId } from '../lib/bridge'
import { t as tr } from '../lib/i18n'
import type { Presentation } from '../lib/types'
import { blockLine, catLabel, coldLine, elsewhere, forgetIssues, forgetVerifiedClean, forgottenLine, itemLine, phase, residueWarning, statusLine, summary, type ForgetCategory, type ForgetData, type ForgetState } from '../lib/forgetCard'

function Category({ c, open, toggle }: { c: ForgetCategory; open: boolean; toggle: () => void }) {
  if (!c.items.length) return null
  return (
    <div className="fg-cat">
      <button className="link-btn t-body" aria-expanded={open} onClick={toggle}>
        {open ? tr('{0} · 收起', catLabel(c)) : tr('{0} · 展开', catLabel(c))}
      </button>
      {open && <ul className="fg-items">{c.items.map((it, i) => <li key={i} className={`t-body ${it.sensitive ? 'fg-masked' : ''}`}>{itemLine(c.key, it)}</li>)}</ul>}
    </div>
  )
}

export function ForgetCard({ p }: { p: Presentation }) {
  const c = useCore()
  const conn = useConn()
  const d = p.data as ForgetData
  const st = p.state as ForgetState | null
  const [busy, setBusy] = useState<string | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  if (!d?.plan_id) return null
  const ph = busy === 'forget' && !st?.status ? 'forgetting' : phase(d, st)
  const clean = forgetVerifiedClean(st)
  const issues = forgetIssues(st)
  const errors = issues.filter((x) => x.kind === 'error')
  const residues = issues.filter((x) => x.kind === 'residue')
  const resWarn = residueWarning(st)
  const online = conn.state === 'connected' || conn.state === 'local'
  const cats = (d.categories || []).filter((x) => x.count > 0)
  const decide = async (decision: 'forget' | 'cancel' | 'retry') => {
    setBusy(decision)
    try { await c.request('forget.card.decide', { presentation_id: p.presentation_id, decision }) }
    catch (e) { if (!(e instanceof CoreError && e.code === 'not_pending')) toast(tr('没能提交，请再试一次。'), { tone: 'bad' }) }
    finally { setBusy(null) }
  }
  const other = elsewhere(st, nodeId())
  const final = ph === 'forgotten' || ph === 'residue' || ph === 'cancelled'
  return (
    <section className="pcard sq forget-card" aria-label={tr('忘掉「{0}」', d.topic)}>
      <div className="pc-head">
        <span className="pc-icon" aria-hidden><Icon name="trash" /></span>
        <span className="grow" style={{ minWidth: 0 }}><span className="pc-title">{tr('忘掉「{0}」', d.topic)}</span></span>
      </div>
      {(ph === 'pending' || ph === 'forgetting' || ph === 'failed') && <>
        <p className="t-body fg-sum">{summary(cats)}</p>
        {cats.map((x) => <Category key={x.key} c={x} open={open === x.key} toggle={() => setOpen(open === x.key ? null : x.key)} />)}
        {d.followups && <p className="t-caption fg-note">{tr('目标、提醒或点子里还用到它，不会自动改。')}</p>}
        <p className="t-caption fg-note">{blockLine(d.topic, false)}</p>
      </>}
      {ph === 'forgotten' && clean && <>
        <p className="t-body fg-sum">{forgottenLine(cats)}</p>
        {!!st?.cold_until && <p className="t-caption fg-note">{coldLine(st.cold_until)}</p>}
        <p className="t-caption fg-note">{blockLine(d.topic, true)}</p>
      </>}
      {resWarn && ph !== 'failed' && <p className="t-body fg-status residue" role="status">{resWarn}</p>}
      {errors.length > 0 && <div className="fg-errors">
        <p className="t-caption fg-note">{tr('清理出错')}</p>
        <ul className="t-caption">{errors.map((x, i) => <li key={i}>{x.text}</li>)}</ul>
      </div>}
      {residues.length > 0 && <div className="fg-errors">
        <p className="t-caption fg-note">{tr('还有残留')}</p>
        <ul className="t-caption">{residues.map((x, i) => <li key={i}>{x.text}</li>)}</ul>
      </div>}
      {ph !== 'pending' && ph !== 'forgotten' && statusLine(ph, d.topic) && (
        <p className={`t-body fg-status ${ph}`} role="status">
          {ph === 'forgetting' && <span className="spin xs" aria-hidden />}{statusLine(ph, d.topic)}
        </p>
      )}
      {final && other && <p className="t-caption fg-note">{tr('已在另一台设备处理')}</p>}
      {(ph === 'pending' || ph === 'forgetting') && <>
        {!online && <p className="t-caption fg-offline" role="status">{tr('连接断了，恢复后才能操作。')}</p>}
        <div className="acts">
          <button className="btn" disabled={!!busy || ph === 'forgetting' || !online} onClick={() => decide('cancel')}>{tr('不忘了')}</button>
          <button className="btn danger" disabled={!!busy || ph === 'forgetting' || !online} onClick={() => decide('forget')}>{tr('忘掉')}</button>
        </div>
      </>}
      {ph === 'failed' && <div className="acts">
        <button className="btn" disabled={!!busy || !online} onClick={() => decide('retry')}>{busy === 'retry' ? tr('正在忘掉…') : tr('重试')}</button>
      </div>}
    </section>
  )
}
