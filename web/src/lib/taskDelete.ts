// 目标页删除定时任务（B2-5）的流程，不依赖界面模块，单测直接调：web/test/taskDelete.test.ts
// 用法：deleteTask(client, task, { remove, restore, toast })；返回是否删成（not_found 也算）
import { CoreError, type CoreClient } from './client'
import { t as tr } from './i18n'

/** 和 TaskTracking errText 同一套固定文案（F2），不显示 Core 原文 */
const errText = (e: unknown) => {
  const code = e instanceof CoreError ? e.code : ''
  return code === 'busy' ? tr('这个任务还在跑、没停下来，稍后再删') : code === 'bad_request' ? tr('这个任务不能删除') : tr('操作没成功，再试一次')
}

/** 只将失败行合回最新列表；并发删除共用批次开始前的顺序。 */
export function restoreTask<T extends { job_id: string }>(tasks: T[], task: T | undefined, before: T[]): T[] {
  if (!task || tasks.some((x) => x.job_id === task.job_id)) return tasks
  const after = new Set(before.slice(before.findIndex((x) => x.job_id === task.job_id) + 1).map((x) => x.job_id))
  const next = tasks.findIndex((x) => after.has(x.job_id))
  const index = next < 0 ? tasks.length : next
  return [...tasks.slice(0, index), task, ...tasks.slice(index)]
}

// 确认后立即移行并提示 4 秒，不等 RPC；失败本地恢复，not_found 说明已经删掉了，算成功。
export async function deleteTask(c: Pick<CoreClient, 'request'>, t: { job_id: string },
  ui: { remove: () => void; restore: () => void; toast: (text: string, o?: { tone?: 'ok' | 'bad'; ms?: number }) => unknown }): Promise<boolean> {
  ui.remove()
  ui.toast(tr('已删除'), { tone: 'ok', ms: 4000 })
  try { await c.request('tasks.delete', { job_id: t.job_id }); return true }
  catch (e) {
    if (e instanceof CoreError && e.code === 'not_found') return true
    ui.restore()
    ui.toast(errText(e), { tone: 'bad' })
    return false
  }
}
