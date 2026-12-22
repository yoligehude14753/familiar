// 项目列表的收件人入口，确认后才兑换一次性邀请。
// 在已配对的 Projects 页面挂载 <JoinTeam />。
// 依赖当前 Core 连接和 teamInvite。
import { useState } from 'react'
import { Dialog } from '../components/ui'
import { bootClear } from '../lib/bootCache'
import { replaceRoute, useCoreMaybe } from '../lib/core'
import { groupLink } from '../lib/group'
import { t } from '../lib/i18n'
import { invitationError, joinTeam } from '../lib/teamInvite'

export function JoinTeam() {
  const client = useCoreMaybe()
  const [open, setOpen] = useState(false)
  const [link, setLink] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const close = () => {
    if (busy) return
    setOpen(false)
    setLink('')
    setError('')
  }
  const join = async () => {
    if (busy || !link.trim()) return
    if (!client) { setError(t('请先连接到发出邀请的那台 Familiar。')); return }
    setBusy(true)
    try {
      const pid = await joinTeam(client, link)
      // 原设备身份变了，不能沿用旧身份的首屏内容、页面缓存和进行中的查询。
      bootClear()
      if (pid) replaceRoute(groupLink.project(pid))
      location.reload()
    } catch (e) {
      setError(invitationError(e))
      setBusy(false)
    }
  }

  return <>
    <button className="btn sm" onClick={() => setOpen(true)}>{t('加入项目')}</button>
    {open && <Dialog title={t('加入项目')} onClose={close}>
      <p className="t-body">{t('请先连接到发出邀请的那台 Familiar。确认后，此设备会切换为受邀成员，现有权限会随之改变。')}</p>
      <label className="stack" style={{ gap: 6 }}>
        <span className="t-caption">{t('项目邀请链接')}</span>
        <input className="input sq" autoComplete="off" autoCapitalize="off" spellCheck={false}
          value={link} disabled={busy} onChange={(e) => { setLink(e.target.value); setError('') }} />
      </label>
      {error && <p className="err-inline sq" role="alert">{error}</p>}
      <div className="row" style={{ justifyContent: 'flex-end', gap: 8, marginTop: 16 }}>
        <button className="btn" disabled={busy} onClick={close}>{t('取消')}</button>
        <button className="btn primary" disabled={busy || !link.trim()} onClick={() => void join()}>
          {busy ? t('正在加入，请稍候…') : t('确认加入')}
        </button>
      </div>
    </Dialog>}
  </>
}
