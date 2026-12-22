// 长任务分阶段进度条：阶段名 · 第几步/共几步 · 预计剩余（job.progress）；代替只有转圈的「生成中…」
// 文案走 t()（英文见 i18n/en.ts）；阶段名 job.label 由 Core 按实例语言下发
import { t } from '../lib/i18n'
import type { JobProgress as Job } from '../lib/jobs'

const fmtEta = (ms: number | null) => ms == null ? '' : ms < 5000 ? t('马上好') : ms < 60_000 ? t('约 {0} 秒', Math.round(ms / 1000)) : t('约 {0} 分钟', Math.round(ms / 60_000))

export function JobProgressBar({ job, fallback }: { job?: Job; fallback: string }) {
  if (!job) return <span>{fallback}</span>
  const pct = job.total ? Math.min(100, Math.round((job.done / job.total) * 100)) : 0
  const eta = job.status === 'running' ? fmtEta(job.eta_ms) : ''
  return (
    <span className="job-progress" role="progressbar" aria-valuemin={0} aria-valuemax={job.total} aria-valuenow={job.done} aria-valuetext={job.label}>
      <span className="job-progress-text">
        {job.status === 'failed' ? t('生成失败{0}', job.error ? t('：') + job.error : '') : job.label}
        {job.status === 'running' && <span className="tertiary"> · {job.done}/{job.total}{eta && ' · ' + eta}</span>}
      </span>
      <span className="job-progress-track"><span className="job-progress-fill" style={{ width: `${job.status === 'done' ? 100 : pct}%` }} /></span>
    </span>
  )
}
