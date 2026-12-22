// 产物「重命名」（T-414，DEC-110）：只改标题，文件名和下载名跟着变（artifacts.rename）。产物列表菜单和预览页菜单共用。
import { t } from './i18n'

type Rpc = { request<T = unknown>(method: string, params?: Record<string, unknown>): Promise<T> }
export type RenameResult = 'renamed' | 'same' | 'gone' | 'failed'
export const TITLE_MAX = 80

/** 去掉首尾空白、合并连续空白；和 Core 的整理一致 */
export const cleanTitle = (s: string) => s.replace(/\s+/g, ' ').trim()

export async function renameArtifact(c: Rpc, id: string, title: string, current: string): Promise<RenameResult> {
  const v = cleanTitle(title)
  if (!v || v === cleanTitle(current)) return 'same'
  try {
    await c.request('artifacts.rename', { artifact_id: id, title: v.slice(0, TITLE_MAX) })
    return 'renamed'
  } catch (e) {
    return (e as { code?: string })?.code === 'not_found' ? 'gone' : 'failed'
  }
}

export function renameNote(r: RenameResult): { text: string; tone: 'ok' | 'bad' } | null {
  return r === 'renamed' ? { text: t('已重命名'), tone: 'ok' }
    : r === 'gone' ? { text: t('这个产物已删除'), tone: 'bad' }
    : r === 'failed' ? { text: t('没能重命名，请稍后再试'), tone: 'bad' }
    : null
}
