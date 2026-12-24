// 灵感「运行演示」的运行面板（设置里的「运行演示」开关打开后，灵感详情里出现入口，见 pages/Inspiration.tsx）：只放状态词、预置材料和固定操作（取消 / 去聊天里继续 / 返回），运行中需要用户选的东西走聊天和审批卡。
import { Dialog } from './ui'
import { Icon } from './Icon'
import { t } from '../lib/i18n'

export type RunView = {
  title: string
  phase: 'preparing' | 'blocked' | 'running' | 'intervention' | 'failed' | 'succeeded' | 'cancelled'
  materials: { name: string; description?: string }[]
  prompt?: string
  restrictions: string[]
  blockers: { label: string; detail?: string }[]
  cost?: string
  error?: string
  outputs: { name: string; onOpen: () => void }[]
  canCancel?: boolean
  canContinue?: boolean
}

export function InspirationRun({ view, busy, onClose, onRefresh, onCancel, onChat }: {
  view: RunView; busy: boolean; onClose: () => void; onRefresh: () => void; onCancel: () => void; onChat: () => void
}) {
  const labels = { preparing: t('正在检查演示材料'), blocked: t('准备连接与材料'), running: t('演示运行中'), intervention: t('需要你确认'), failed: t('演示失败'), succeeded: t('演示成果'), cancelled: t('演示已取消') }
  return <Dialog title={labels[view.phase]} onClose={onClose} wide>
    <div className="stack">
      <h3 className="t-card-title">{view.title}</h3>
      {view.materials.length > 0 && <section><h4 className="t-section">{t('本次预置材料')}</h4><ul>{view.materials.map((m, i) => <li key={i}>{m.name}{m.description && <p className="t-caption">{m.description}</p>}</li>)}</ul></section>}
      {view.prompt && <section><h4 className="t-section">{t('本次运行说明')}</h4><p>{view.prompt}</p></section>}
      {view.restrictions.length > 0 && <section><h4 className="t-section">{t('执行限制')}</h4><ul>{view.restrictions.map((item, i) => <li key={i}>{item}</li>)}</ul></section>}
      {view.cost && <p className="t-caption">{t('预计消耗')}{t('：')}{view.cost}</p>}
      {view.blockers.length > 0 && <section aria-label={t('待准备')}><h4 className="t-section">{t('开始前还需要')}</h4>{view.blockers.map((b, i) => <div key={i} className="card"><strong>{b.label}</strong>{b.detail && <p className="t-caption">{b.detail}</p>}</div>)}</section>}
      {view.error && <p className="error-text" role="alert">{view.error}</p>}
      {view.outputs.length > 0 && <section><h4 className="t-section">{t('真实成果')}</h4>{view.outputs.map((o, i) => <button className="btn ghost" key={i} onClick={o.onOpen}><Icon name="artifact" size={18} />{o.name}</button>)}</section>}
      <div className="row wrap">
        {['blocked', 'failed', 'cancelled'].includes(view.phase) && <button className="btn" disabled={busy} onClick={onRefresh}>{t('重新检查材料与连接')}</button>}
        {view.canContinue && <button className="btn" onClick={onChat}>{t('在聊天中继续')}</button>}
        {view.canCancel && <button className="btn ghost" disabled={busy} onClick={onCancel}>{t('取消运行')}</button>}
        <button className="btn ghost" onClick={onClose}>{t('返回灵感库')}</button>
      </div>
    </div>
  </Dialog>
}
