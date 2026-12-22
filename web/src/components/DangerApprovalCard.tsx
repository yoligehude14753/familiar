// 危险命令卡（T-041，原型 R2 危险确认 730:17 / B01–B15）：「危险命令 · 执行前需要你确认」、来源、设备 · 目录、完整命令（等宽，长了折叠可展开）、
// 每类一行原因；「不执行」「执行」，下面「这一类以后不用问」（命中几类时「这几类以后不用问」，一次放行全部）。处理中其余按钮禁用；提交失败卡保持待确认。
// 卡不进「全部允许」（ApprovalBatch 只收发送卡），系统通知上不能批。状态行文字见 lib/dangerCard.ts。
import { useState } from 'react'
import { Icon } from './Icon'
import { toast } from './ui'
import { CoreError } from '../lib/client'
import { useIdentity, useQuery } from '../lib/core'
import { t as tr } from '../lib/i18n'
import type { Approval, Device } from '../lib/types'
import { grantOptions, optionIdOf, optionOf } from '../lib/approvalOptions'
import { dangerClasses, dangerStatus, isLong, whereLine } from '../lib/dangerCard'

/** optionId：这次点的那个选项（Core 按它取决定 / 范围），同 ApprovalCard.OnDecide */
type OnDecide = (decision: string, body?: string, scope?: string, keep?: undefined, optionId?: string) => Promise<void>

function sourceLine(a: Approval): string | null {
  const s = a.source
  if (s?.kind === 'schedule') return s.title ? tr('来自定时任务「{0}」', s.title) : tr('来自定时任务')
  if (s?.kind === 'idea') return s.title ? tr('来自点子「{0}」', s.title) : tr('来自点子')
  if (s?.kind === 'feed') return tr('来自动态')
  if (s?.kind === 'proactive') return tr('来自主动提醒')
  return null
}

type Acts = { a: Approval; busy: string | null; decide: (d: string, scope?: string) => void }

/** 待批时那台设备掉线了：卡还在，但「执行」点不了（B12）。只有落在别的设备上的命令才查设备列表 */
function DeviceActs(p: Acts) {
  const q = useQuery<{ devices: Device[] }>('devices.list', {}, ['devices.updated'])
  const d = q.data?.devices?.find((x) => x.node_id === p.a.card.device_id)
  return <PendingActs {...p} offline={!!d && d.online === false} />
}

function PendingActs({ a, busy, decide, offline }: Acts & { offline: boolean }) {
  const always = grantOptions(a)[0]
  return (
    <>
      {offline && <p className="t-caption dg-offline" role="status">{tr('设备离线，不能执行。')}</p>}
      <div className="acts">
        {optionOf(a, 'deny') && <button className="btn" disabled={!!busy} onClick={() => decide('deny')}>{busy === 'deny' ? tr('正在处理…@@approval') : optionOf(a, 'deny')!.label}</button>}
        {optionOf(a, 'allow_once') && <button className="btn primary" disabled={!!busy || offline} onClick={() => decide('allow_once')}>{busy === 'allow_once' ? tr('正在处理…@@approval') : optionOf(a, 'allow_once')!.label}</button>}
      </div>
      {!!always && (
        <div className="dg-always">
          <button className="btn" disabled={!!busy || offline} onClick={() => decide('allow_always', always.scope)}>
            {busy === 'allow_always' ? tr('正在处理…@@approval') : always.label}
          </button>
        </div>
      )}
    </>
  )
}

export function DangerApprovalCard({ a, onDecide }: { a: Approval; onDecide: OnDecide }) {
  const { name } = useIdentity()
  const c = a.card
  const pending = a.status === 'pending'
  const [busy, setBusy] = useState<string | null>(null)
  const [open, setOpen] = useState(false)
  const cmd = c.command || ''
  const long = isLong(cmd)
  const classes = dangerClasses(a)
  const st = dangerStatus(a, name)
  const decide = async (d: string, scope?: string) => {
    setBusy(d)
    try { await onDecide(d, undefined, scope, undefined, optionIdOf(a, d, scope)) }
    catch (e) { if (!(e instanceof CoreError && e.code === 'not_pending')) toast(tr('没能提交，请再试一次。'), { tone: 'bad' }) }
    finally { setBusy(null) }
  }
  const where = whereLine(a)
  return (
    <section className={`approval sq danger-card ${pending ? '' : 'decided'}`} aria-label={tr('危险命令 · 执行前需要你确认')}>
      <div className="head">
        <Icon name="warn" size={24} />
        <div className="grow">
          <h3 className="t-card-title">{tr('危险命令 · 执行前需要你确认')}</h3>
          {sourceLine(a) && <div className="t-caption">{sourceLine(a)}</div>}
        </div>
      </div>
      {!!where && <p className="t-body dg-where">{where}</p>}
      <pre className={`dg-cmd ${long && !open ? 'fold' : ''}`} aria-label={tr('完整命令')}><code>{cmd}</code></pre>
      {long && <button className="link-btn" onClick={() => setOpen(!open)}>{open ? tr('收起@@approval') : tr('展开完整命令')}</button>}
      <ul className="dg-reasons">
        {classes.map((k) => <li key={k.key} className="t-body">{k.reason ? tr('{0}：{1}', k.label, k.reason) : k.label}</li>)}
      </ul>
      {pending ? (c.device_id ? <DeviceActs a={a} busy={busy} decide={decide} /> : <PendingActs a={a} busy={busy} decide={decide} offline={false} />)
        : st && (
        <div className={`ap-status ${a.status}`} role="status">
          <Icon name={st.icon} size={16} />
          <span>{st.text}{st.sub && <><br /><span className="t-caption">{st.sub}</span></>}</span>
        </div>
      )}
    </section>
  )
}
