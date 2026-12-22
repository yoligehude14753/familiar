// 产物删除（ART-05）：可恢复的删除不先确认。回收站开着（或模块表还不知道，trash 默认开）直接 artifacts.trash 并给「撤销」；
// 回收站关着、或 Core 回 module_disabled（实际关着），才退回「先确认、再 artifacts.remove 永久删除」。产物列表和预览页共用。
import type { CoreError } from './client'

type Rpc = { request<T = unknown>(method: string, params?: Record<string, unknown>): Promise<T> }
export type TrashStep = 'trashed' | 'confirm' | 'gone' | 'failed'

export async function trashOrConfirm(c: Rpc, id: string, trashOn: boolean): Promise<TrashStep> {
  if (!trashOn) return 'confirm'
  try {
    await c.request('artifacts.trash', { artifact_id: id })
    return 'trashed'
  } catch (e) {
    const code = (e as CoreError)?.code
    return code === 'module_disabled' ? 'confirm' : code === 'not_found' ? 'gone' : 'failed'
  }
}

/** 「已移到回收站 · 撤销」提示条显示多久：默认 5 秒太短，人还没找到撤销它就没了，点击落到后面那行（bugs-0.3.9.2 N13） */
export const UNDO_MS = 12_000

/** 「撤销」：从回收站恢复，成功 true */
export const restoreArtifact = (c: Rpc, id: string) => c.request('trash.restore', { artifact_id: id }).then(() => true, () => false)
