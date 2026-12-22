// 「手机上的任务」一行的数据（phone.tasks.list）和状态字；页面在 pages/PhoneTasks.tsx。
import { t } from './i18n'

export type PhoneTask = {
  run_id: string
  session?: string
  goal?: string
  app?: string | null
  status?: string
  position?: number
}

export function phoneTaskStatus(x: PhoneTask): string {
  switch (x.status) {
    case 'waiting_user': return t('等你回答')
    case 'waiting_approval': return t('等你批准')
    case 'done_waiting': return t('做完了，等你下一句')
    case 'paused': return t('让路中')
    case 'queued': return t('排队中 · 第 {0} 个', x.position || 1)
    case 'stopping': return t('正在停')
    default: return t('在做')
  }
}
