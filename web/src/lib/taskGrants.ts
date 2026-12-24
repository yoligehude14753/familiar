// 设置 › 权限「这件事里不再问」（Core grants.task.list，撤销走 grants.revoke，T-188）：还在做的事里的临时授权，一行一条。
// 纯函数，不引 React：Permissions.tsx 渲染、test/taskGrants.test.ts 单测。
import { t } from './i18n'

export interface TaskGrant {
  grant_id: string; effect: 'allow' | 'deny'; what: 'phone' | 'send' | 'web' | 'connector' | 'tool'; channel: string; risk: string
  target: string; tool: string; upload: boolean; how: 'batch' | 'once' | 'task'; decided_where: string
  task: { kind: 'chat' | 'phone' | 'browser'; title: string; session_id: string | null }; at: number
}

function action(g: TaskGrant): string {
  const to = g.target
  switch (g.what) {
    case 'phone': {
      const del = g.risk === 'destructive'
      return to ? (del ? t('在 {0} 里删除', to) : t('在 {0} 里发送', to)) : del ? t('在手机上删除') : t('在手机上发送')
    }
    case 'send':
      switch (g.channel) {
        case 'email': return to ? t('发邮件给 {0}', to) : t('发邮件')
        case 'sms': return to ? t('发短信给 {0}', to) : t('发短信')
        case 'call': return to ? t('打电话给 {0}', to) : t('打电话')
        case 'message': return to ? t('发消息给 {0}', to) : t('发消息')
        case 'notification': return t('回复通知')
        default: return to ? t('发给 {0}', to) : t('对外发送')
      }
    case 'web': return g.upload ? t('在 {0} 上传', to) : t('在 {0} 提交', to)
    case 'connector': return t('{0} 的操作', to)
    default: return t('这类操作')
  }
}

/** 第一行：对谁、什么动作（拒绝的写「一律拒绝：…」） */
export function taskGrantTitle(g: TaskGrant): string {
  const a = action(g)
  return g.effect === 'deny' ? t('一律拒绝：{0}', a) : a
}

/** 第二行：怎么批的 · 有效到什么时候（这件事做完前） */
export function taskGrantDetail(g: TaskGrant): string {
  const how = g.how === 'batch' ? t('点了「这件事里同类的都不再问」')
    : g.how === 'once' ? t('批准过一次，这件事里同类的不再逐条问')
      : g.effect === 'deny' ? t('选了「只对这个任务拒绝」') : t('选了「只对这个任务允许」')
  const title = g.task.title.slice(0, 20)
  const until = g.task.kind === 'phone' ? (title ? t('手机任务「{0}」做完前有效', title) : t('这件手机任务做完前有效'))
    : g.task.kind === 'browser' ? (title ? t('浏览器任务「{0}」做完前有效', title) : t('这个浏览器任务做完前有效'))
      : t('这一轮回复做完前有效')
  return [g.decided_where ? `${how}${t('（')}${g.decided_where}${t('）')}` : how, until].join(' · ')
}
