// 在可写项目中确认打包，展示 Core 返回的脱敏摘要与入队结果。
// 项目页使用 <ProjectExport pid={pid} />，切换项目时重置回执。
// 依赖已启用的 share_sync 模块和 sync.publish。
import { useState } from 'react'
import { Dialog } from '../components/ui'
import { useCore } from '../lib/core'
import { fmtBytes } from '../lib/group'
import { groupErrorText } from '../lib/groupI18n'
import { t } from '../lib/i18n'

type ExportResult = {
  bundle: { bundle_id: string; bytes: number; excluded: number }
  job: { job_id: string; project_id: string }
  receipt: { redacted: number; mode: 'redact' | 'block'; by_rule: Record<string, number> }
}

export function ProjectExport({ pid }: { pid: string }) {
  return <ExportForm key={pid} pid={pid} />
}

function ExportForm({ pid }: { pid: string }) {
  const client = useCore()
  const [open, setOpen] = useState(false)
  const [strict, setStrict] = useState(false)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<ExportResult | null>(null)
  const [error, setError] = useState('')
  const close = () => { if (!busy) setOpen(false) }
  const submit = async () => {
    if (busy) return
    setBusy(true)
    setError('')
    setResult(null)
    try {
      const reply = await client.request<ExportResult>('sync.publish', {
        project_id: pid, export_mode: strict ? 'block' : 'redact',
      }, 120_000)
      if (!reply?.bundle?.bundle_id || !reply.job?.job_id || reply.job.project_id !== pid ||
        !Number.isSafeInteger(reply.receipt?.redacted) || !reply.receipt?.mode) throw new Error('bad_shape')
      setResult(reply)
      setOpen(false)
    } catch (e) {
      const code = (e as { code?: string })?.code
      setError(code === 'sync_partial' ? t('项目同步已暂停。请先恢复同步。')
        : code === 'bundle_blocked_sensitive' ? t('内容或导出策略未通过检查，未加入同步队列。')
          : !code || ['timeout', 'disconnected', 'offline'].includes(code)
            ? t('无法确认是否已入队，请先查看同步状态，避免重复打包。') : groupErrorText(code))
    } finally { setBusy(false) }
  }
  const receipt = result?.receipt
  return <section className="card sq">
    <div className="row wrap" style={{ gap: 8 }}>
      <span className="grow t-body">{t('项目同步包')}</span>
      <button className="btn sm" onClick={() => { setError(''); setOpen(true) }}>{t('打包并同步')}</button>
    </div>
    {result && receipt && <div role="status" className="t-caption" style={{ marginTop: 8 }}>
      <div>{t('已加入同步队列，大小 {0}，排除 {1} 项。尚未确认上传完成。', fmtBytes(result.bundle.bytes), result.bundle.excluded)}</div>
      {receipt.redacted > 0 && <>
        <div>{t('副本已隐藏 {0} 处内容，原文件未改动。', receipt.redacted)}</div>
        {Object.entries(receipt.by_rule ?? {}).map(([rule, count]) => <div key={rule}>
          {rule === 'home_dir_path' ? t('用户目录路径') : rule} · {count}
        </div>)}
      </>}
    </div>}
    {open && <Dialog title={t('打包并同步')} onClose={close}>
      <p className="t-body">{t('确认后会将项目文件、版本与共享会话打包并加入同步队列。可替换的敏感内容只在副本中隐藏，无法安全处理时会停止。')}</p>
      <label className="row" style={{ gap: 8 }}>
        <input type="checkbox" checked={strict} disabled={busy} onChange={(e) => setStrict(e.target.checked)} />
        {t('发现敏感内容就停止打包')}
      </label>
      {error && <p className="error-text" role="alert">{error}</p>}
      <div className="row" style={{ justifyContent: 'flex-end', gap: 8, marginTop: 16 }}>
        <button className="btn" disabled={busy} onClick={close}>{t('取消')}</button>
        <button className="btn primary" disabled={busy} onClick={submit}>{busy ? t('正在打包…') : t('确认加入同步队列')}</button>
      </div>
    </Dialog>}
  </section>
}
