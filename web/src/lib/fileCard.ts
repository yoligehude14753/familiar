// 云浏览器「选文件卡」（N11）：Familiar 操作期间网页弹出文件选择框，专家调 ask_files 后 BrowserTaskRecord.file_chooser 带 agent_initiated 和 card。
// 卡上所有文字（说明、每个选项、不传）只来自模型（card），这里不写任何固定文字；没有 label 的选项不画。
// 选好 / 点不传都调 browser.set_upload_files（Core 把这次点击作为一条用户输入交主模型，文件由主模型交给网页）；候选文件由 browser_task.file_candidates 查。
// 不依赖界面，web/test/browserFileCard.test.ts 直接测。
import type { CoreClient } from './client'
import { t } from './i18n'
import type { BrowserTaskRecord } from './types'

export type FileSource = 'artifact' | 'upload' | 'device'
export interface FileCardView { text: string; options: { source: FileSource; label: string }[]; cancel?: { label: string }; multiple: boolean; accept: string }
export interface Candidate { kind: 'artifact' | 'upload'; id: string; name: string; size: number; mime: string; updated_ms: number }
export type PickFile = { kind: 'upload'; file_id: string } | { kind: 'artifact'; artifact_id: string }

const SOURCES: FileSource[] = ['artifact', 'upload', 'device']

/** 记录里的选文件卡：不是 Familiar 操作时出的卡、或没有说明文字就没有；没有 label 的选项丢掉 */
export function viewOf(fc: BrowserTaskRecord['file_chooser']): FileCardView | null {
  const card = fc?.agent_initiated ? fc.card : null
  if (!card || typeof card.text !== 'string' || !card.text.trim()) return null
  const options = (card.options || []).filter((o) => SOURCES.includes(o?.source) && typeof o.label === 'string' && o.label.trim())
  const cancel = card.cancel?.label?.trim() ? { label: card.cancel.label } : undefined
  return { text: card.text, options, cancel, multiple: !!fc!.multiple, accept: fc!.accept || '' }
}

export const fileOf = (c: Candidate): PickFile => (c.kind === 'upload' ? { kind: 'upload', file_id: c.id } : { kind: 'artifact', artifact_id: c.id })

/** 点了卡上的一项并选好文件（files 为空 = 点「不传」）：交给 Core，之后由主模型把文件交给网页 */
export function sendPick(c: Pick<CoreClient, 'request'>, taskId: string, source: FileSource | null, files: PickFile[]) {
  return c.request('browser.set_upload_files', { browser_task_id: taskId, files, ...(files.length && source ? { source } : {}) })
}

/** 候选文件一页（artifact / upload），cursor 用上一页的 next_cursor */
export function candidates(c: Pick<CoreClient, 'request'>, taskId: string, source: 'artifact' | 'upload', cursor?: string | null) {
  return c.request<{ items: Candidate[]; next_cursor: string | null }>('browser_task.file_candidates', { browser_task_id: taskId, source, limit: 30, ...(cursor ? { cursor } : {}) })
}

/** 请求没成功时的提示：界面通用错误提示（不是卡上的文字），放在这里让卡片组件本身一个固定字都不带 */
export const failNote = () => t('没能完成，请稍后再试')
export const tooLargeNote = () => t('文件太大，单个不能超过 4 GB')
export const uploadFailNote = () => t('没传上去，点一下重试')
