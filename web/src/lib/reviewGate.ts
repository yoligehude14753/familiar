// 检视设置供项目首页和全局设置共用。模型选择与云端授权独立提交。
// settings 表示本层偏好，effective 表示继承和企业策略生效后的实际结果。
// 旧版只提供开关时继续展示开关，避免猜测模型候选或保存不支持的设置。
import { groupRpc } from './group'
import { t } from './i18n'

/**
 * `project.updated` 里的检视设置变更要不要让这张卡重取。
 *
 * 后端口径（review/rpc.py:review_settings_set）：
 *   · 改**全局**设置时发 `{project_id: "*", change: "review_settings"}` —— 所有跟随全局（inherited）的项目页
 *     的 effective 都变了，所以 `"*"` 一律算「跟我有关」，不管当前卡是全局的还是某个项目的；
 *   · 改**某个项目**的设置时发 `{project_id: "<那个项目>", change: "review_settings"}` —— 只有那个项目页要重取。
 * 别的 change（members / updated / created …）与检视设置无关，不重取（这条事件全项目共用一条总线，
 * 不过滤的话别人邀请一个成员，这一页也去读一次设置）。
 */
export function reviewSettingsChanged(payload: unknown, project_id: string): boolean {
  if (!payload || typeof payload !== 'object') return false
  const o = payload as Record<string, unknown>
  if (o.change !== 'review_settings') return false
  return o.project_id === '*' || o.project_id === project_id
}

export type ReviewReq = Parameters<typeof groupRpc.getProject>[0]
export type ReviewGatePatch = { review_model_id?: string; allow_cloud_review?: boolean; inherit_cloud_review?: true }
export type ReviewModel = { id: string; label: string; is_cloud: boolean }

export interface ReviewGateEffective {
  allow_cloud_review: boolean
  reason: string
  policy_veto: boolean
  review_model_id: string
  model_label: string
  model_origin: string
  model_inherited: boolean
  model_available: boolean
  model_is_cloud: boolean | null
  rules_only: boolean
  global_allow_cloud_review: boolean
}

export interface ReviewGateSettings {
  scope: 'project' | 'global'
  project_id: string
  settings: { review_model_id: string; allow_cloud_review: boolean; models: ReviewModel[] | null; can_edit: boolean }
  inherited: boolean
  effective: ReviewGateEffective
  locked: boolean
}

function shape(o: unknown, pid: string): ReviewGateSettings {
  if (!o || typeof o !== 'object') throw new Error('bad_shape')
  const raw = o as Record<string, unknown>
  const s = raw.settings as Record<string, unknown>
  const e = raw.effective as Record<string, unknown>
  const scope = pid ? 'project' : 'global'
  if (raw.scope !== scope || raw.project_id !== pid || typeof raw.inherited !== 'boolean' || typeof raw.locked !== 'boolean'
    || typeof s?.allow_cloud_review !== 'boolean' || typeof e?.allow_cloud_review !== 'boolean'
    || typeof e.policy_veto !== 'boolean') throw new Error('bad_shape')
  const models = Array.isArray(s.models) ? s.models.filter((m): m is ReviewModel =>
    !!m && typeof m.id === 'string' && !!m.id && typeof m.label === 'string' && typeof m.is_cloud === 'boolean') : null
  return {
    scope, project_id: pid,
    settings: {
      review_model_id: typeof s.review_model_id === 'string' ? s.review_model_id : '',
      allow_cloud_review: s.allow_cloud_review, models, can_edit: s.can_edit !== false,
    },
    inherited: raw.inherited,
    effective: {
      allow_cloud_review: e.allow_cloud_review && !raw.locked && !e.policy_veto,
      reason: typeof e.reason === 'string' ? e.reason : '', policy_veto: e.policy_veto,
      review_model_id: typeof e.review_model_id === 'string' ? e.review_model_id : '',
      model_label: typeof e.model_label === 'string' ? e.model_label : '',
      model_origin: typeof e.model_origin === 'string' ? e.model_origin : '',
      model_inherited: e.model_inherited === true, model_available: e.model_available === true,
      model_is_cloud: typeof e.model_is_cloud === 'boolean' ? e.model_is_cloud : null,
      rules_only: e.rules_only === true, global_allow_cloud_review: e.global_allow_cloud_review === true,
    },
    locked: raw.locked || e.policy_veto,
  }
}

export const reviewGateRpc = {
  async get(req: ReviewReq, project_id = ''): Promise<ReviewGateSettings> {
    return shape(await req('reviews.settings.get', project_id ? { project_id } : {}), project_id)
  },
  async set(req: ReviewReq, project_id: string, patch: ReviewGatePatch): Promise<ReviewGateSettings> {
    const params: Record<string, unknown> = {}
    if (patch.review_model_id !== undefined) params.review_model_id = patch.review_model_id
    if (patch.allow_cloud_review !== undefined) params.allow_cloud_review = patch.allow_cloud_review
    if (patch.inherit_cloud_review) {
      if (!project_id || patch.allow_cloud_review !== undefined) throw new Error('bad_shape')
      params.inherit_cloud_review = true
    }
    if (!Object.keys(params).length) throw new Error('bad_shape')
    if (project_id) params.project_id = project_id
    return shape(await req('reviews.settings.set', params), project_id)
  },
}

export function reviewGateReasonText(reason: string): string {
  switch (reason) {
    case 'policy_veto': return t('企业策略强制关闭了云端检视，本地开关改不动')
    case 'project_disabled': return t('此项目已关闭云端检视。')
    case 'global_disabled': return t('全局默认关闭云端检视。')
    case 'allowed': return t('允许使用云端模型。')
    default: return t('云端检视默认关闭。')
  }
}
