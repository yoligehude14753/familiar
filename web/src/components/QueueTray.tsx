// 排队列表（T-019，docs/design/chat-queue.md）：回复进行中发的话排在输入框上方，一轮结束按先后一条一条发。
// 每行：拖动手柄 / 标记（排队 / 插入）+ 文字（只有附件写「N 张图片」）/ 立即发送、插入（排队的才有）、编辑、删除、更多（移到新旁聊）。第一行操作常驻，其余悬停露出（触屏常驻）。
// 两条以上有标题「排着 N 条」，可折叠；编辑中的行标「编辑中」、不能拖，Core 也不会自动发它。
import { useState } from 'react'
import { canMoveQueuedToSide, moveQueued, queueLabel, type QueueItem } from '../lib/chat'
import { t as tr } from '../lib/i18n'
import { Icon } from './Icon'
import { Menu } from './ui'
import { useMedia } from '../lib/hover'
import { busySendLabel } from '../lib/steer'

export interface QueueActs {
  sendNow: (id: string) => void
  steerNow: (id: string) => void // 把这条改成插入（chat.queue.steer_now）
  edit: (it: QueueItem) => void
  remove: (id: string) => void
  reorder: (ids: string[]) => void
  toSide: (id: string) => void
  retry: (id: string) => void
}

export function QueueTray({ items, editingId, acts }: { items: QueueItem[]; editingId: string | null; acts: QueueActs }) {
  const compact = useMedia('(max-width: 860px)')
  const [open, setOpen] = useState(true)
  const [drag, setDrag] = useState<string | null>(null)
  const [over, setOver] = useState<number | null>(null)
  if (!items.length) return null
  const ids = items.map((x) => x.message_id)
  const move = (id: string, to: number) => { const next = moveQueued(ids, id, to); if (next.join() !== ids.join()) acts.reorder(next) }
  const titled = items.length >= 2
  return (
    <section className="queue-tray sq" aria-label={tr('排着的消息')}>
      {titled && (
        <button className="queue-head t-caption" onClick={() => setOpen(!open)} aria-expanded={open}>
          <span>{tr('排着 {0} 条', items.length)}</span><Icon name="chev" size={16} />
        </button>
      )}
      {(open || !titled) && (
        <ol className="queue-list" onDragOver={(e) => { if (drag) e.preventDefault() }}>
          {items.map((it, i) => {
            const editing = it.message_id === editingId
            const pending = !!it.local && !it.error
            const steer = it.delivery === 'steer'
            const participant = it.sender?.role === 'participant'
            const sender = participant ? (it.sender?.display_name ?? '') : ''
            const draggable = !editing && !it.local && items.length > 1
            const more = [
              compact && !participant && !steer && { label: tr('插入'), onSelect: () => acts.steerNow(it.message_id) },
              compact && !participant && { label: tr('编辑'), onSelect: () => acts.edit(it) },
              draggable && i > 0 && { label: tr('上移一位'), onSelect: () => move(it.message_id, i - 1) },
              draggable && i < items.length - 1 && { label: tr('下移一位'), onSelect: () => move(it.message_id, i + 1) },
              canMoveQueuedToSide(it) && { label: tr('移到新旁聊'), onSelect: () => acts.toSide(it.message_id) },
              compact && { label: tr('删除'), danger: true, onSelect: () => acts.remove(it.message_id) },
            ]
            return (
              <li key={it.message_id} className={'queue-row' + (steer ? ' steer' : '') + (editing ? ' editing' : '') + (drag === it.message_id ? ' dragging' : '') + (over === i && drag && drag !== it.message_id ? ' drop-over' : '')}
                draggable={draggable}
                onDragStart={(e) => { setDrag(it.message_id); e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', it.message_id) }}
                onDragEnter={() => { if (drag) setOver(i) }}
                onDragOver={(e) => { if (drag) e.preventDefault() }}
                onDrop={(e) => { e.preventDefault(); if (drag) move(drag, i); setDrag(null); setOver(null) }}
                onDragEnd={() => { setDrag(null); setOver(null) }}>
                {items.length > 1 && (
                  <button className="icon-btn queue-grip" disabled={!draggable} aria-label={tr('拖动调整顺序：{0}', queueLabel(it))} title={draggable ? tr('拖动调整顺序') : undefined}
                    onKeyDown={(e) => {
                      if (e.key === 'ArrowUp' && i > 0) { e.preventDefault(); move(it.message_id, i - 1) }
                      if (e.key === 'ArrowDown' && i < items.length - 1) { e.preventDefault(); move(it.message_id, i + 1) }
                    }}><Icon name="grip" size={16} /></button>
                )}
                <span className="queue-text t-body ellipsis grow" title={it.text || undefined}>
                  {editing && <span className="queue-tag">{tr('编辑中')} · </span>}
                  <span className="queue-tag queue-mode">{busySendLabel(steer ? 'steer' : 'queue')} · </span>
                  {sender && <span className="queue-tag queue-sender">{sender} · </span>}
                  {queueLabel(it)}
                </span>
                {it.error ? (
                  <span className="queue-acts on">
                    <span className="t-caption queue-err" role="alert">{it.error}</span>
                    {!it.no_resend && <button className="btn sm" onClick={() => acts.retry(it.message_id)}>{tr('重试')}</button>}
                    <button className="btn sm" onClick={() => acts.remove(it.message_id)}>{tr('删除')}</button>
                  </span>
                ) : !editing && (
                  <span className={'queue-acts' + (i === 0 ? ' on' : '')}>
                    <button className="btn sm primary" disabled={pending} onClick={() => acts.sendNow(it.message_id)} title={tr('停掉这一轮，马上发这一条')}>{tr('立即发送')}</button>
                    {!compact && !participant && !steer && <button className="btn sm" disabled={pending} onClick={() => acts.steerNow(it.message_id)}>{tr('插入')}</button>}
                    {!compact && !participant && <button className="btn sm" disabled={pending} onClick={() => acts.edit(it)}>{tr('编辑')}</button>}
                    {(!compact || pending) && <button className="btn sm" onClick={() => acts.remove(it.message_id)}>{tr('删除')}</button>}
                    {!pending && more.some(Boolean) && <Menu fixed label={tr('更多')} items={more} />}
                  </span>
                )}
              </li>
            )
          })}
        </ol>
      )}
    </section>
  )
}
