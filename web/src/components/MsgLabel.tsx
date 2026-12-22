// Familiar 自己发进聊天的消息顶上的标签（Core msg_label.py，chat.history 的 label）：哪一类 · 整条链 › 哪一件 · 状态，下面一行来路。
// 没有链：整块可点，去那个目标 / 任务。有链（Familiar 开发 › … › 这件事）：上面每一层各自可点（去目标页那一组，挂着的目标去那个目标），这件事自己照旧。
// 分开处理显示文字和跳转数据，Core 的提议去重键不作为标题。单项主动卡自己展示来源和进度。
import { createContext } from 'react'
import { Icon, type IconName } from './Icon'
import { toast } from './ui'
import { CoreError } from '../lib/client'
import { go, useCore } from '../lib/core'
import { groupKey } from '../lib/goalGroups'
import { DISCOVERY_ROUTE } from '../lib/goalsPage'
import { t as tr } from '../lib/i18n'
import { useModule } from '../lib/modules'
import { displaySource, displayTitle } from '../lib/labelText'
import type { MsgLabel as Label } from '../lib/types'
import './msg-label.css'

/** 交给单项主动卡补全标题、来源和待处理状态的原标签。 */
export const LabelCtx = createContext<Label | null>(null)

const ICON: Record<Label['kind'], IconName> = { goal: 'goal', proactive: 'sparkle', task: 'clock', follow: 'eye', reminder: 'bell' }

export function MsgLabel({ label }: { label: Label }) {
  const c = useCore()
  const goals = useModule('goals')
  const o = label.open
  // 任务还在不在以 tasks.runs 为准，删了就留在聊天里提示，不跳走（同原来的「查看运行记录」）
  const openTask = () => c.request('tasks.runs', { job_id: o!.id!, limit: 1 })
    .then(() => go('goals', { job: o!.id!, run: o!.run_id || undefined }))
    .catch((e) => toast(e instanceof CoreError && e.code === 'not_found' ? tr('这个定时任务已经删除了') : tr('操作没成功，再试一次'), e instanceof CoreError && e.code === 'not_found' ? undefined : { tone: 'bad' }))
  const open = !o || !goals ? null
    : o.type === 'goal' && o.id ? () => go('goals', { g: o.id! })
    : o.type === 'task' && o.id ? openTask
    : o.type === 'discovery' ? () => go('goals', DISCOVERY_ROUTE)
    : o.type === 'goals' ? () => go('goals') : null
  const title = displayTitle(label.title)
  // 隐藏没有可读名称的层级时，仍需用原链计算下一层的分组路径。
  const path = label.chain ?? []
  const chain = path.map((n, index) => ({ name: displayTitle(n?.name), index })).filter(n => n.name)
  const up = (i: number) => {
    const n = path[i]
    return !goals ? null : n.goal_id ? () => go('goals', { g: n.goal_id! }) : n.node_id ? () => go('goals', { grp: groupKey(path, i) }) : null
  }
  const cat = <span className="msg-label-cat"><Icon name={ICON[label.kind] ?? 'sparkle'} size={16} />{label.cat}</span>
  const what = (
    <>
      {title && <span className="msg-label-title">{title}</span>}
      {label.status && <span className={`msg-label-status ${label.tone || ''}`}>{label.status}</span>}
      {open && <Icon name="chev" size={14} />}
    </>
  )
  const source = displaySource(label.from)
  const from = source && source.replace(/^(来自：|From: )/, '') !== title && <span className="msg-label-from">{source}</span>
  const hint = tr('{0}，打开', [label.cat, title, label.status].filter(Boolean).join(' · '))
  if (!chain.length) {
    const body = <><span className="msg-label-row">{cat}{what}</span>{from}</>
    return open
      ? <button type="button" className="msg-label" onClick={open} aria-label={hint}>{body}</button>
      : <div className="msg-label">{body}</div>
  }
  const sep = <span className="msg-label-sep" aria-hidden="true">›</span>
  return (
    <div className="msg-label">
      <span className="msg-label-row chain">
        {!title && !label.status && open
          ? <button type="button" className="msg-label-main" onClick={open} aria-label={hint}>{cat}<Icon name="chev" size={14} /></button>
          : cat}
        {chain.map((n, i) => {
          const f = up(n.index)
          return (
            <span className="msg-label-seg" key={i}>
              {i > 0 && sep}
              {f ? <button type="button" className="msg-label-up" onClick={f} aria-label={tr('{0}，打开', n.name)}>{n.name}</button> : <span className="msg-label-up">{n.name}</span>}
            </span>
          )
        })}
        {(title || label.status) && (open
          ? <button type="button" className="msg-label-main" onClick={open} aria-label={hint}>{sep}{what}</button>
          : <span className="msg-label-main">{sep}{what}</span>)}
      </span>
      {from}
    </div>
  )
}
