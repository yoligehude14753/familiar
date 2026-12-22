// 助理替你开关功能（T-325）：聊天里的确认卡（审批 card.kind = module，D11 版式：标题 / 它做什么 / 会带来什么 / 本次只改什么 / 一个主按钮 +「先不」）
// 和改完后的结果卡（presentation module_switch：一行结果 +「撤销」，modules.undo）。文案在 lib/moduleSwitch.ts。
import { useState } from 'react'
import { Icon } from './Icon'
import { useCore } from '../lib/core'
import { t } from '../lib/i18n'
import { askDecided, askView, experimentNote, resultText, type ModuleAsk } from '../lib/moduleSwitch'
import type { Approval, Presentation } from '../lib/types'

import { optionOf } from '../lib/approvalOptions'

export function ModuleAskCard({ a, onDecide }: { a: Approval; onDecide: (decision: string) => Promise<void> }) {
  const c = a.card as unknown as ModuleAsk
  const v = askView(c), note = experimentNote(c)
  const pending = a.status === 'pending'
  const [busy, setBusy] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const decide = async (d: string) => {
    setBusy(d); setFailed(false)
    try { await onDecide(d) } catch { setFailed(true) } finally { setBusy(null) }
  }
  return (
    <section className={`approval sq mod-card ${pending ? '' : 'decided'}`} aria-label={v.title}>
      <h3 className="t-card-title">{v.title}</h3>
      {!!v.lead && <p>{v.lead}</p>}
      {!!v.effect && <p>{v.effect}</p>}
      {!!note && <p>{note}</p>}
      <p className="t-caption">{v.scope}</p>
      {pending ? (
        <div className="mod-ask-btns">
          {optionOf(a, 'allow_once') && <button className="btn primary" disabled={!!busy} onClick={() => decide('allow_once')}>{busy === 'allow_once' ? t('正在处理…@@approval') : optionOf(a, 'allow_once')!.label}</button>}
          {optionOf(a, 'deny') && <button className="btn" disabled={!!busy} onClick={() => decide('deny')}>{optionOf(a, 'deny')!.label}</button>}
          {failed && <p className="t-caption bad" role="alert">{t('没能提交，请再试一次')}</p>}
        </div>
      ) : (
        <div className={`ap-status ${a.status}`} role="status"><Icon name={a.status === 'approved' ? 'check' : a.status === 'timed_out' ? 'clock' : 'close'} size={16} /><span>{askDecided(c, a.status)}</span></div>
      )}
    </section>
  )
}

export function ModuleSwitchCard({ p }: { p: Presentation }) {
  const core = useCore()
  const d = p.data || {}
  const [undone, setUndone] = useState(false)
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const done = undone || !!(p.state as any)?.undone
  const undo = async () => {
    if (!p.presentation_id) return
    setBusy(true); setFailed(false)
    try {
      await core.request<any>('modules.undo', { presentation_id: p.presentation_id })  // 表随 modules.updated 更新，不用回包替换（同 Modules.tsx）
      setUndone(true)
    } catch { setFailed(true) } finally { setBusy(false) }
  }
  return (
    <div className="pcard sq mod-result" role="status">
      <span className="grow">{resultText(d, done, failed)}</span>
      {!done && <button className="link-btn" disabled={busy} onClick={undo}>{busy ? t('正在处理…@@approval') : t('撤销')}</button>}
    </div>
  )
}
