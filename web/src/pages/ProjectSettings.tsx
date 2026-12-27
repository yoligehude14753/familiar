// 项目首页与设置页共用同一张检视设置卡。
// 模型变更只写模型，启用云端或恢复全局授权需明确确认。
// 所有生效状态以 reviews.settings.get/set 的回执为准。
import { useEffect, useState } from 'react'
import { useCore } from '../lib/core'
import { errorText } from '../lib/errors'
import { Dialog, Switch, toast } from '../components/ui'
import { t } from '../lib/i18n'
import { useGroupQuery } from '../lib/group'
import { groupErrorText } from '../lib/groupI18n'
import { reviewGateReasonText, reviewGateRpc, reviewSettingsChanged, type ReviewGatePatch, type ReviewGateSettings } from '../lib/reviewGate'
import { getProjectWorkerPolicy, reconcileWorkerSelection, setProjectWorkerNodes, workerNodeForProject, type ProjectWorkerPolicy } from '../lib/projectWorkerPolicy'

export function ProjectReviewSettings({ pid }: { pid: string }) {
  return <ReviewGateCard key={pid} pid={pid} />
}

export function GlobalReviewSettings() {
  return <ReviewGateCard pid="" />
}

export function ProjectWorkerSettings({ pid }: { pid: string }) {
  const c = useCore()
  const policy = useGroupQuery<ProjectWorkerPolicy>(
    'project.worker_nodes.get',
    { project_id: pid },
    (req) => getProjectWorkerPolicy(req, pid),
    ['project.updated'],
    (e) => e.event === 'project.updated' && (e.payload as { project_id?: unknown; change?: unknown } | undefined)?.project_id === pid &&
      (e.payload as { change?: unknown } | undefined)?.change === 'worker_nodes',
  )
  const [selected, setSelected] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const cur = policy.data
  const baseNodes = (cur?.candidates ?? []).filter((node) =>
    node.capabilities.includes('agent.computer.dsh'))
  // 只把映射了当前项目目录的 Worker 列为可授权；没映射目录的单独说明不能派发
  const nodes = baseNodes.filter((node) => workerNodeForProject(node, pid))
  const unmapped = baseNodes.filter((node) => !workerNodeForProject(node, pid))
  const reconciled = reconcileWorkerSelection(selected, cur?.candidates, pid)
  const legacySelected = reconciled.legacy

  useEffect(() => {
    if (cur) setSelected(cur.node_ids)
  }, [cur])

  const save = async () => {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      // 旧版本存下但当前已不可派发（未映射 / 不在候选里）的 ID 不提交给 Core，保存即清理。
      const next = await setProjectWorkerNodes((m, p) => c.request(m, p) as Promise<unknown>, pid, reconciled.selected)
      setSelected(next.node_ids)
      policy.refetch()
      toast(t('项目 Worker 授权已保存'), { tone: 'ok' })
    } catch (e) {
      setError(errorText(e, groupErrorText((e as { code?: string })?.code)))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="card sq stack" aria-label={t('项目 Worker 执行授权')}>
      <div>
        <div className="t-body">{t('允许哪些已配对设备处理这个项目的子任务')}</div>
        <div className="t-caption" style={{ marginTop: 4 }}>
          {t('只授权项目目录范围。这里只显示声明了 DSH Worker 能力的设备，派发前本机还会核验 Worker 注册状态。离线设备的授权会保留。')}
        </div>
      </div>
      {policy.error
        ? <div className="row"><span className="t-caption error-text grow">{policy.error}</span><button className="btn sm" onClick={() => { policy.refetch() }}>{t('重试')}</button></div>
        : nodes.length === 0
          ? <div className="t-caption">{t('当前没有已登记当前项目目录映射的 DSH Worker。授权不会自动启用设备能力。')}</div>
          : <div className="stack" role="group" aria-label={t('可用 Worker')}>
            {nodes.map((node) => {
              const checked = selected.includes(node.node_id)
              return <label key={node.node_id} className="row wrap" style={{ gap: 8 }}>
                <input type="checkbox" checked={checked} disabled={busy} onChange={(event) => {
                  setSelected((old) => event.target.checked
                    ? [...new Set([...old, node.node_id])].sort()
                    : old.filter((id) => id !== node.node_id))
                }} />
                <span className="grow">{node.display_name}</span>
                <span className="t-caption">{node.online ? t('在线') : t('离线')}</span>
              </label>
            })}
          </div>}
      {unmapped.length > 0 && (
        <div className="t-caption" role="note">
          {t('以下 DSH Worker 没有登记当前项目的本地目录映射，不能派发：{0}', unmapped.map((node) => node.display_name || node.node_id).join('、'))}
        </div>
      )}
      {legacySelected.length > 0 && (
        <div className="t-caption" role="note">
          <div>{t('以下已保存的 Worker ID 现在没有登记当前项目的目录映射，保存时会自动移除：{0}', legacySelected.join('、'))}</div>
          <div className="row wrap" style={{ gap: 8 }}>
            {legacySelected.map((id) => (
              <button key={id} type="button" className="btn sm" disabled={busy}
                onClick={() => setSelected((old) => old.filter((x) => x !== id))}>
                {t('移除 {0}', id)}
              </button>
            ))}
          </div>
        </div>
      )}
      {error && <div className="t-caption error-text" role="alert">{error}</div>}
      <div className="row" style={{ justifyContent: 'flex-end' }}>
        <button className="btn primary" disabled={busy || !policy.data || !!policy.error} onClick={() => void save()}>
          {busy ? t('正在保存…') : t('保存 Worker 授权')}
        </button>
      </div>
    </section>
  )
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
