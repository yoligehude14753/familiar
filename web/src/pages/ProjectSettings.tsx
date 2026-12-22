// 项目首页与设置页共用同一张检视设置卡。
// 模型变更只写模型，启用云端或恢复全局授权需明确确认。
// 所有生效状态以 reviews.settings.get/set 的回执为准。
import { useState } from 'react'
import { useCore } from '../lib/core'
import { errorText } from '../lib/errors'
import { Dialog, Switch, toast } from '../components/ui'
import { t } from '../lib/i18n'
import { useGroupQuery } from '../lib/group'
import { groupErrorText } from '../lib/groupI18n'
import { reviewGateReasonText, reviewGateRpc, reviewSettingsChanged, type ReviewGatePatch, type ReviewGateSettings } from '../lib/reviewGate'

export function ProjectReviewSettings({ pid }: { pid: string }) {
  return <ReviewGateCard key={pid} pid={pid} />
}

export function GlobalReviewSettings() {
  return <ReviewGateCard pid="" />
}

function ModelStatus({ current }: { current: ReviewGateSettings }) {
  const e = current.effective
  if (e.rules_only) return <div className="t-caption">{t('当前检视档只执行规则检查。')}</div>
  if (!e.model_available) return <div className="t-caption">{t('检视模型不可用。请在设置中连接模型，或改选其他模型。')}</div>
  const origin = e.model_inherited ? t('继承主会话模型')
    : e.model_origin === 'profile' ? t('检视档指定')
      : e.model_origin === 'project' ? t('项目设置') : t('全局设置')
  return <div className="t-caption" role="status" style={{ overflowWrap: 'anywhere' }}>
    {t('当前检视模型：{0}', e.model_label || e.review_model_id)} · {origin}
    {e.model_is_cloud && !e.allow_cloud_review && <div className="error-text">{t('此模型需要云端授权。可改选本地模型。')}</div>}
  </div>
}

function ReviewGateCard({ pid }: { pid: string }) {
  const c = useCore()
  const q = useGroupQuery<ReviewGateSettings>(
    'reviews.settings.get', pid ? { project_id: pid } : {},
    (req) => reviewGateRpc.get(req, pid), ['project.updated', 'models.updated'],
    // 全局改检视设置（project_id="*"）要连这个项目的 effective 一起刷新（继承全局时它变了），
    // 但同一条 project.updated 上别的变更（邀请成员、改项目名）不该把这张卡也重取一遍。
    (e) => e.event === 'models.updated' || reviewSettingsChanged(e.payload, pid),
  )
  const [busy, setBusy] = useState(false)
  const [confirm, setConfirm] = useState<'enable' | 'inherit' | null>(null)
  const cur = q.data
  const save = async (patch: ReviewGatePatch) => {
    if (busy || !cur?.settings.can_edit) return
    setBusy(true)
    try {
      const got = await reviewGateRpc.set((m, p) => c.request(m, p) as Promise<unknown>, pid, patch)
      setConfirm(null)
      toast(patch.review_model_id !== undefined ? t('检视模型设置已保存')
        : reviewGateReasonText(got.effective.reason), { tone: 'ok' })
      q.refetch()
    } catch (e) {
      toast(errorText(e, groupErrorText((e as { code?: string })?.code)), { tone: 'bad' })
    } finally { setBusy(false) }
  }
  const disabled = !cur?.settings.can_edit || busy || q.loading || !!q.error
  const chosen = cur?.settings.review_model_id || ''
  const models = cur?.settings.models
  const cloudLabel = t('允许把底稿发到云端做检视')
  return (
    <section className="card sq stack" aria-label={t('检视与云端')}>
      {cur && models && <>
        <label className="row wrap" style={{ gap: 8 }}>
          <span className="grow t-body">{t('检视模型')}</span>
          <select className="input sq" style={{ width: 'auto', maxWidth: '100%' }} value={chosen}
            disabled={disabled || cur.effective.rules_only}
            onChange={(e) => void save({ review_model_id: e.target.value })}>
            <option value="">{pid ? t('跟随全局设置') : t('使用默认检视档')}</option>
            <option value="inherit">{t('继承主会话模型')}</option>
            {chosen && chosen !== 'inherit' && !models.some(m => m.id === chosen) &&
              <option disabled value={chosen}>{t('已选模型不可用')}</option>}
            {models.map((model) => <option key={model.id} value={model.id}>
              {model.label} · {model.is_cloud ? t('云端') : t('本地或局域网')}
            </option>)}
          </select>
        </label>
        <ModelStatus current={cur} />
      </>}
      {cur && <>
        <div className="row" style={{ gap: 8, alignItems: 'flex-start' }}>
          <div className="grow">
            <div className="t-body">{cloudLabel}</div>
            <div className="t-caption" style={{ marginTop: 4 }}>
              {t('使用云端模型时，交付物原文和会话片段会发送给模型提供方。')}
            </div>
            <div className="t-caption" style={{ marginTop: 4 }}>
              {cur.inherited && !cur.locked
                ? t('这个项目没单独设置，跟随全局：{0}', cur.effective.allow_cloud_review ? t('开') : t('关'))
                : reviewGateReasonText(cur.effective.reason)}
            </div>
          </div>
          <Switch on={cur.effective.allow_cloud_review} disabled={disabled || cur.locked} label={cloudLabel}
            onChange={(next) => next ? setConfirm('enable') : void save({ allow_cloud_review: false })} />
        </div>
        {pid && models && !cur.inherited && !cur.locked && cur.settings.can_edit && (
          <button className="btn sm" disabled={disabled} onClick={() => setConfirm('inherit')}>{t('云端授权跟随全局设置')}</button>
        )}
        {confirm && <Dialog title={confirm === 'inherit' ? t('云端授权跟随全局设置') : cloudLabel}
          onClose={() => { if (!busy) setConfirm(null) }}>
          <p className="t-body">{confirm === 'inherit'
            ? t('全局云端检视当前为「{0}」。以后全局开关的变化也会应用到这个项目。', cur.effective.global_allow_cloud_review ? t('开') : t('关'))
            : pid ? t('将允许此项目使用云端模型检视。') : t('这会影响所有跟随全局设置的项目。')}</p>
          <p className="t-body">{t('使用云端模型时，交付物原文和会话片段会发送给模型提供方。')}</p>
          <div className="row" style={{ gap: 8, justifyContent: 'flex-end' }}>
            <button className="btn" disabled={busy} onClick={() => setConfirm(null)}>{t('取消')}</button>
            <button className="btn primary" disabled={disabled || cur.locked}
              onClick={() => void save(confirm === 'inherit' ? { inherit_cloud_review: true } : { allow_cloud_review: true })}>
              {confirm === 'inherit' ? t('确认跟随') : t('确认允许')}
            </button>
          </div>
        </Dialog>}
      </>}
      {q.error && <div className="row"><span className="t-caption error-text grow">{q.error}</span>
        <button className="btn sm" disabled={q.loading} onClick={q.refetch}>{t('重试')}</button></div>}
      {!cur && !q.error && <div className="t-caption">{t('正在读检视设置…')}</div>}
    </section>
  )
}
