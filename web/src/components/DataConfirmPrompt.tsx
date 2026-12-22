// 另一台设备要恢复 / 重置这台 Familiar（core/src/pam/datalife/data_confirm.py）：在这台弹窗「允许 / 拒绝」。
// 这是「另一台设备已经登录着、只是要动数据」的二次确认，和登录审批（6 位跨设备确认，已物理删除）不是一回事：
// 请求由 data.confirm.list 拉，事件 data.confirm.requested / data.confirm.decided 到达时重拉；关掉只是本次先不看。
// 用法：App.tsx 挂在整屏门内（<DataConfirmPrompt />），没请求时返回 null。
import { useEffect, useState } from 'react'
import { useCore, useEvents } from '../lib/core'
import { Dialog, toast } from './ui'
import { t } from '../lib/i18n'

type DataConfirmReq = { confirm_id: string; op: 'import' | 'restore' | 'reset'; from: string }

/** 另一台设备要恢复 / 重置（data_confirm.py）：在这台弹窗「允许 / 拒绝」；关掉只是本次先不看 */
export function DataConfirmPrompt() {
  const c = useCore()
  const [reqs, setReqs] = useState<DataConfirmReq[]>([])
  const [busy, setBusy] = useState(false)
  const [hidden, setHidden] = useState<string[]>([])
  const load = () => { c.request<{ requests: DataConfirmReq[] }>('data.confirm.list').then((r) => setReqs(r.requests), () => {}) }
  useEffect(load, [])
  useEvents(['data.confirm.requested', 'data.confirm.decided'], load)
  const r = reqs.find((x) => !hidden.includes(x.confirm_id))
  if (!r) return null
  const decide = async (allow: boolean) => {
    setBusy(true)
    try {
      await c.request('data.confirm.decide', { confirm_id: r.confirm_id, allow })
      toast(allow ? t('已允许') : t('已拒绝'), { tone: allow ? 'ok' : undefined })
    } catch { toast(t('这个请求已处理或已过期'), { tone: 'bad' }) }
    setBusy(false); load()
  }
  const who = r.from?.trim() || t('另一台设备')
  const what = r.op === 'reset' ? t('重置 Familiar，删除聊天记录、记忆、文件等全部数据') : t('用备份恢复 Familiar，替换现在的全部数据')
  return (
    <Dialog title={t('要在这台设备上确认')} onClose={() => setHidden((h) => [...h, r.confirm_id])}>
      <p className="t-body">{t('“{0}”要{1}。不是你本人操作就拒绝。', who, what)}</p>
      <div className="row dev-actions">
        <button className="btn" disabled={busy} onClick={() => void decide(false)}>{t('拒绝')}</button>
        <button className="btn danger" disabled={busy} onClick={() => void decide(true)}>{t('允许')}</button>
      </div>
    </Dialog>
  )
}
