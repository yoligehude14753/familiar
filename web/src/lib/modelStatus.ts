// 模型页顶部的状态提示（FAMILIAR-主动性设计 §6 模型管理：只在出问题或需要用户决定时出声，一切正常不出声）。
// 只给最要紧的一条：没有能用的来源 > key / 口令读不出 > 排在最前的来源用不了、正在用后面的。每条带一步修复（进对应来源的编辑或共享详情）。
import { t } from './i18n'

export type StatusSource = {
  id: string; kind: 'platform' | 'user' | 'share'; enabled: boolean; in_use: boolean; cooling: boolean; unreadable?: boolean
  state?: string | null; state_msg?: string
  providers?: string[]; reachable?: boolean // 平台组：没有 provider（新装的用户机器）或一条都连不上时，它开着也不算能用
}
export type ModelStatus = { tone: 'bad' | 'warn'; text: string; fix?: { label: string; to: string } } | null

const QUOTA = new Set(['daily_limit', 'device_daily_limit', 'total_limit', 'owner_limit'])

/** 平台组开着但没有 provider / 都连不上：不算一个能用的来源（同 Core model_sources.usable）；旧 Core 没给这两项时按能用 */
export const emptyPlatform = (s: StatusSource): boolean => s.kind === 'platform' && (s.providers?.length === 0 || s.reachable === false)

export function modelStatus<S extends StatusSource>(sources: S[], name: (s: S) => string, stateText: (s: S) => string = () => ''): ModelStatus {
  const on = sources.filter((s) => s.enabled && !emptyPlatform(s))
  if (!on.length) return { tone: 'bad', text: t('现在没有能用的模型，mili 回不了话。'), fix: { label: t('添加模型来源'), to: 'new' } }
  const lost = on.find((s) => s.unreadable)
  if (lost) return lost.kind === 'share'
    ? { tone: 'bad', text: t('「{0}」的口令读不出来了，需要重新输入。', name(lost)), fix: { label: t('去输入口令'), to: lost.id } }
    : { tone: 'bad', text: t('「{0}」的 key 读不出来了，需要重新填。', name(lost)), fix: { label: t('去重新填'), to: lost.id } }
  const first = on[0]
  const using = on.find((s) => s.in_use)
  if ((first.cooling || first.state) && using && using.id !== first.id) {
    const why = first.state ? stateText(first) : ''
    const text = why ? t('「{0}」暂时用不了（{1}），正在用「{2}」。', name(first), why, name(using)) : t('「{0}」暂时用不了，正在用「{1}」。', name(first), name(using))
    const fix = first.kind === 'user' ? { label: t('重新测试'), to: first.id } : first.kind === 'share' && QUOTA.has(first.state || '') ? { label: t('看看额度'), to: first.id }
      : first.kind === 'share' && first.state ? { label: t('查看'), to: first.id } : undefined
    return { tone: 'warn', text, fix }
  }
  if (!using && on.every((s) => s.cooling || s.state)) return { tone: 'bad', text: t('所有模型来源都暂时连不上，mili 回不了话。'), fix: { label: t('添加模型来源'), to: 'new' } }
  return null
}
