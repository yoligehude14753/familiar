// 「还没有可用的模型」时给的入口（user journey 4.1）：就绪页（设置 › 用我自己的机器）和主聊天共用，不让用户自己去 设置 › 模型 里找。
// 这就是一键模型向导（platform-model）选项 ②「我有 API key 或共享口令」的同一入口：只在 SETUP_ROUTE 一处定路由。
// 向导页（#/settings?p=model&s=quick）合入前指向 设置 › 模型 › 添加来源（s=new：服务商里含「共享算力」，填 key 或口令都在这页）。
// 纯逻辑，web/test/modelSetup.test.ts 直接测。
import type { ModelRecoveryView, RecoverySource } from './modelRecovery'

export type ModelRow = RecoverySource & { kind?: string; enabled?: boolean; unreadable?: boolean; providers?: string[]; state?: string | null }
export type ModelsView = ModelRecoveryView & { usable?: boolean; sources?: ModelRow[]; share?: { available?: boolean } }

/** 共享来源这几种状态不会自己好（同 Core model_sources.DEAD_STATES） */
const DEAD = new Set(['invalid_token', 'revoked', 'kicked', 'expired'])

/** 同 Core model_sources.usable：开着、key 解得开；平台组要有 provider；共享来源没死。冷却中仍算有 */
export function usableRows(rows: ModelRow[]): boolean {
  return rows.some((r) => {
    if (!r.enabled || r.unreadable) return false
    if (r.kind === 'platform') return !!r.providers?.length
    if (r.kind === 'share' && r.state && DEAD.has(r.state)) return false
    return true
  })
}

/** 要不要进入模型恢复入口：
 *  - 新 Core：直接消费 chat_state；blocked 时显示恢复卡（即使旧 usable=true、来源仍保留）；
 *  - 旧 Core：沿用既有 usable 口径；还没读到返回 false（不闪）。 */
export function needsModel(v: ModelsView | null | undefined): boolean {
  if (!v) return false
  if (typeof v.chat_state === 'string') {
    if (v.chat_state === 'blocked') return true
    if (v.chat_state === 'ready' || v.chat_state === 'unknown') return false
  }
  if (typeof v.usable === 'boolean') return !v.usable
  return !usableRows(v.sources ?? [])
}

/** Mac 原生就绪页（macos ReadyView ModelSetupEntry.hash）打开同一页，改这里要一起改 */
export const SETUP_ROUTE: { page: string; q: Record<string, string> } = { page: 'settings', q: { p: 'model', s: 'new' } }
