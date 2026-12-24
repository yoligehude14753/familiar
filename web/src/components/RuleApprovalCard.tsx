// 规则确认卡（Core 的 permissions.grant 只出卡、用户点了才记下授权）：卡上带 card.rule 就走这里，不再当普通发送卡渲染。
// 版式：标题「以后不用问 · 以后「给 bob 发邮件」不用再问你」/「以后都不做 · 以后都不做「…」」，列出要记下的规则和范围；
// 危险命令的类（scope_kind=danger_class）另外把命令原文和命中的类摆出来——它记的是「这一类以后不用问」，不是执行这一次。
// 按钮：全用卡上下发的那几个选项的 label（allow_always / deny_always 是建立规则的那两档，和 rule.effect 同向的当主按钮），
// 决定只回传那个选项的 id（option_id），范围由 Core 按卡解析；其余「这一次」的选项放进下面一行小按钮。
import { useState } from 'react'
import { Icon } from './Icon'
import { toast } from './ui'
import { CoreError } from '../lib/client'
import { t as tr } from '../lib/i18n'
import type { Approval, ApprovalOption } from '../lib/types'
import { dangerClasses } from '../lib/dangerCard'
import { ruleButtons, ruleNote, ruleOf, ruleScope, ruleStatusLine, ruleTitle } from '../lib/ruleCard'

type Keep = { index: number; qty: number }[]
/** 和 ApprovalCard 的 OnDecide 同一形状：末尾的 optionId 是这次点的那个选项（Core 按它取决定 / 范围） */
type OnDecide = (decision: string, body?: string, scope?: string, keep?: Keep, optionId?: string) => Promise<void>

/** 来自定时任务 / 点子 / 动态：规则卡也写清是谁让它来问的 */
function sourceLine(a: Approval): string | null {
  const s = a.source
  if (s?.kind === 'schedule') return s.title ? tr('来自定时任务「{0}」', s.title) : tr('来自定时任务')
  if (s?.kind === 'idea') return s.title ? tr('来自点子「{0}」', s.title) : tr('来自点子')
  if (s?.kind === 'feed') return tr('来自动态')
  if (s?.kind === 'proactive') return tr('来自主动提醒')
  return null
}

export function RuleApprovalCard({ a, onDecide }: { a: Approval; onDecide: OnDecide }) {
  const c = a.card
  const r = ruleOf(c)
  const pending = a.status === 'pending'
  const [busy, setBusy] = useState<string | null>(null)
  if (!r) return null // 调用方只在 ruleOf 认出来时挂这张卡
  const [cat, head] = ruleTitle(r)
  const danger = c.kind === 'danger'
  const scope = ruleScope(r)
  const classes = danger ? dangerClasses(a) : []
  const { primary, grants, more } = ruleButtons(a, r)
  const st = ruleStatusLine(a, r)
  const decide = async (o: ApprovalOption) => {
    setBusy(o.id)
    try { await onDecide(o.decision, undefined, o.scope, undefined, o.id) }
    catch (e) { if (!(e instanceof CoreError && e.code === 'not_pending')) toast(tr('没能提交，请再试一次'), { tone: 'bad' }) }
    finally { setBusy(null) }
  }
  return (
    <section className={`approval sq rule-card ${pending ? '' : 'decided'}`} aria-label={`${cat} · ${head}`}>
      <div className="head">
        <Icon name={danger ? 'warn' : 'shield'} size={24} />
        <div className="grow">
          <h3 className="t-card-title">{cat} · {head}</h3>
          {sourceLine(a) && <div className="t-caption">{sourceLine(a)}</div>}
        </div>
      </div>
      {danger ? (
        <>
          <pre className="dg-cmd" aria-label={tr('完整命令')}><code>{c.command || r.what}</code></pre>
          {/* 记的是「这一类的命令」（门类），不是执行这一次：说清命中哪几类，范围一行由类名承担 */}
          {classes.length > 0 && <p className="t-caption dg-rule-classes">{scope ? `${scope}${tr('：')}${classes.map((k) => k.label).join(tr('、'))}` : classes.map((k) => k.label).join(tr('、'))}</p>}
        </>
      ) : (
        <dl className="ap-fields">
          {!!r.what && <div><dt>{tr('规则')}</dt><dd className="ap-text">{r.what}</dd></div>}
          {!!scope && <div><dt>{tr('范围')}</dt><dd>{scope}</dd></div>}
        </dl>
      )}
      <p className="t-caption ap-note">{ruleNote(r)}</p>
      {pending ? (
        <>
          <div className="acts">
            {primary && <button className="btn primary" disabled={!!busy} onClick={() => void decide(primary)}>
              {busy === primary.id ? tr('正在处理…@@approval') : primary.label}
            </button>}
          </div>
          {/* 别的范围 / 反向那一档：和发送卡上的放权按钮同一套（触屏整行、桌面上缩成一行小按钮） */}
          {grants.length > 0 && <div className="ap-grants">
            {grants.map((o) => (
              <button key={o.id} className="btn" disabled={!!busy} onClick={() => void decide(o)}>
                {busy === o.id ? tr('正在处理…@@approval') : o.label}
              </button>
            ))}
          </div>}
          {more.length > 0 && <div className="ap-more rule-more">
            {more.map((o) => (
              <button key={o.id} className={`link-btn${o.decision.startsWith('deny') ? ' muted' : ''}`} disabled={!!busy} onClick={() => void decide(o)}>
                {busy === o.id ? tr('正在处理…@@approval') : o.label}
              </button>
            ))}
          </div>}
        </>
      ) : st && <div className={`ap-status ${a.status}`} role="status"><Icon name={st.icon} size={16} /><span>{st.text}</span></div>}
    </section>
  )
}
