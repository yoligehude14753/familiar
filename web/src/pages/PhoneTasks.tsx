// 设置 > 设备 里的「手机上的任务」（docs/design/phone-tasks.md §4，同 Android ui/PhoneTasksGroup.kt）：在做的、等你的、让路的、排队的各一行，带停止。
// 数据 phone.tasks.list，页面开着时每 3 秒拉一次；停止走 phone.tasks.stop（用户本人点的，哪个对话发起的都能停）。没有任务或 Core 不认这个方法时整组不显示。
import { useCallback, useState } from 'react'
import { useCore } from '../lib/core'
import { usePoll } from '../lib/poll'
import { toast } from '../components/ui'
import { userMessage } from '../lib/errors'
import { t } from '../lib/i18n'
import { phoneTaskStatus, type PhoneTask } from '../lib/phoneTasks'

export function PhoneTasks() {
  const c = useCore()
  const [tasks, setTasks] = useState<PhoneTask[]>([])
  const [off, setOff] = useState(false)
  const [stopping, setStopping] = useState<Set<string>>(() => new Set())
  const load = useCallback(() => {
    return c.request<{ tasks?: PhoneTask[] }>('phone.tasks.list').then(
      (r) => setTasks(r.tasks ?? []),
      (e: { code?: string }) => { if (e?.code === 'unknown_method') setOff(true) },
    )
  }, [c])
  usePoll(load, 3000, !off, true) // 页面藏着不问、上一次没回来不再发
  if (off || !tasks.length) return null
  const stop = async (x: PhoneTask) => {
    setStopping((ids) => new Set(ids).add(x.run_id))
    try { await c.request('phone.tasks.stop', { run_id: x.run_id }); await load() }
    catch (e) { toast(t('没停下：{0}', userMessage(e)), { tone: 'bad' }) }
    finally { setStopping((ids) => { const next = new Set(ids); next.delete(x.run_id); return next }) }
  }
  return (
    <>
      <h2 className="t-section">{t('手机上的任务')}</h2>
      <div className="list-rows sq set-group">
        {tasks.map((x) => (
          <div key={x.run_id} className="set-row dev-row">
            <span className="grow dev-text">
              <span className="t-body">{x.goal}</span>
              <span className="t-caption dev-sub">{[x.session, x.app, phoneTaskStatus(x)].filter(Boolean).join(' · ')}</span>
            </span>
            {x.status !== 'stopping' && <button className="btn" disabled={stopping.has(x.run_id)} aria-busy={stopping.has(x.run_id)} onClick={() => void stop(x)}>{t('停止')}</button>}
          </div>
        ))}
      </div>
    </>
  )
}
