// 产物「重命名」对话框（T-414）：预填当前标题并全选，去首尾空白后为空或没变时「保存」置灰；失败保留输入。
import { useEffect, useRef, useState } from 'react'
import { useCore } from '../lib/core'
import { t } from '../lib/i18n'
import { cleanTitle, renameArtifact, renameNote, TITLE_MAX } from '../lib/artifactRename'
import { Dialog, toast } from './ui'

export function ArtifactRename({ id, title, onClose, onGone }: { id: string; title: string; onClose: () => void; onGone?: () => void }) {
  const c = useCore()
  const [v, setV] = useState(title)
  const [busy, setBusy] = useState(false)
  const inp = useRef<HTMLInputElement>(null)
  useEffect(() => { inp.current?.select() }, [])
  const can = !!cleanTitle(v) && cleanTitle(v) !== cleanTitle(title) && !busy
  const submit = async () => {
    if (!can) return
    setBusy(true)
    const r = await renameArtifact(c, id, v, title)
    setBusy(false)
    const n = renameNote(r)
    if (n) toast(n.text, { tone: n.tone })
    if (r !== 'failed') onClose()
    if (r === 'gone') onGone?.()
  }
  return (
    <Dialog title={t('重命名')} onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); void submit() }}>
        <input ref={inp} className="input sq t-body" value={v} maxLength={TITLE_MAX} aria-label={t('名称')} onChange={(e) => setV(e.target.value)} autoFocus />
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button type="button" className="btn" onClick={onClose}>{t('取消')}</button>
          <button type="submit" className="btn primary" disabled={!can}>{t('保存')}</button>
        </div>
      </form>
    </Dialog>
  )
}
