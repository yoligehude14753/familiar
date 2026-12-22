// 目标详情「自动推进」节：读 proactive.plan.get（旧主动结果卡已随 M61 删除，这一节与它无关，原样留下）。
import type { ReactNode } from 'react'
import { Icon } from './Icon'
import { go, useQuery } from '../lib/core'
import { useModule } from '../lib/modules'
import { openArtifact } from '../lib/artifactNav'
import { t as tr } from '../lib/i18n'
import { stepNote, type Plan } from '../lib/goalPlan'

/** 目标详情「自动推进」节（design §6.16）：这个目标是助理自己拆出来接着做的时候才出；一行进度 + 每步状态，有产物的点开。
 *  读 proactive.plan.get；proactive.plan.updated 到了重拉。没有计划就整节不出现。 */
export function PlanSection({ goalId, wrap }: { goalId: string; wrap: (body: ReactNode) => ReactNode }) {
  const on = useModule('proactive')
  const q = useQuery<{ plan: Plan | null }>('proactive.plan.get', { goal_id: goalId }, ['proactive.plan.updated'])
  const p = q.data?.plan
  if (!on || !p) return null
  const head = [tr('已完成 {0}/{1} 步', p.done, p.total), p.status === 'stopped' ? tr('已停止') : p.status === 'running' && p.next_title ? tr('接下来：{0}', p.next_title) : ''].filter(Boolean).join(' · ')
  return wrap(
    <>
      <p className="t-body gd-text pw-plan-head">{head}</p>
      <ol className="pw-steps">
        {p.steps.map((s, i) => {
          const body = <><span className="pw-step-title">{s.title}</span><span className="t-caption muted">{stepNote(s.status)}</span></>
          return <li key={i} className={`pw-step ${s.status}`}>
            {s.artifact_id ? <button type="button" className="pw-step-btn" onClick={() => openArtifact(s.artifact_id!, { title: s.title })}>{body}</button> : <span className="pw-step-btn">{body}</span>}
          </li>
        })}
      </ol>
      {p.session_id && <button type="button" className="link-btn" onClick={() => go('chat', { s: p.session_id! })}><Icon name="discuss" size={14} />{tr('看过程')}</button>}
    </>,
  )
}
