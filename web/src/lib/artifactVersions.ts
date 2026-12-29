// 产物「历史版本」（bugs-0.3.9.1 M7）：artifacts.versions 每项的类型，以及把 change 写成一句话。
// 版本列表和预览标题共用，文件名和行数差异不属于用户可读的摘要。
import type { FileInfo } from '../components/FileCard'
import { t } from './i18n'
import { hhmm } from './clock'

export type VersionChange = {
  files?: { file: string; change: 'added' | 'deleted' | 'modified'; added?: number; removed?: number }[]
  files_total?: number
  pages?: { unit: 'slides' | 'sheets'; changed: (number | string)[]; added: number; removed: number }
  lines?: { added: number; removed: number }
  title?: boolean
  style?: boolean
}
export type ArtifactVersion = {
  /** commit：这一版的稳定标识，恢复时带它；version 只是列表里显示的序号 */
  version: number; commit?: string; at: number; kind: 'created' | 'edited' | 'reverted' | 'rebuilt'; reverted_to?: number
  change: VersionChange; current?: boolean; file: FileInfo
}

const sep = () => t('，@@版本变化分隔')
const list = (xs: (number | string)[]) => xs.slice(0, 5).join(t('、@@列举')) + (xs.length > 5 ? '…' : '')

/** 优先描述页、工作表和正文的变化；只有文件记录时概括操作。 */
export function versionLine(v: Pick<ArtifactVersion, 'version' | 'kind' | 'reverted_to' | 'change'>): string {
  if (v.kind === 'created' || v.version === 1) return t('最早的版本')
  if (v.kind === 'reverted' && v.reverted_to) return t('恢复为第 {0} 版', v.reverted_to)
  const c = v.change ?? {}
  const parts: string[] = []
  if (c.pages) {
    const slides = c.pages.unit === 'slides'
    if (c.pages.changed.length) parts.push(slides ? t('改了第 {0} 页', list(c.pages.changed)) : t('改了工作表 {0}', list(c.pages.changed)))
    if (c.pages.added) parts.push(slides ? (c.pages.added === 1 ? t('加了 1 页') : t('加了 {0} 页', c.pages.added)) : (c.pages.added === 1 ? t('加了 1 张工作表') : t('加了 {0} 张工作表', c.pages.added)))
    if (c.pages.removed) parts.push(slides ? (c.pages.removed === 1 ? t('删了 1 页') : t('删了 {0} 页', c.pages.removed)) : (c.pages.removed === 1 ? t('删了 1 张工作表') : t('删了 {0} 张工作表', c.pages.removed)))
  }
  if (c.lines) parts.push(t('改了正文'))
  const n = c.files_total ?? c.files?.length ?? 0
  if (!parts.length && n > 0) {
    const change = c.files?.[0]?.change
    if (n > 1) parts.push(t('改了 {0} 个文件', n))
    else if (change === 'added') parts.push(t('添加了文件'))
    else if (change === 'deleted') parts.push(t('移除了文件'))
    else parts.push(t('更新了内容'))
  }
  if (c.title) parts.push(t('改了标题'))
  if (c.style) parts.push(t('改了版式'))
  if (parts.length) return parts.map((p, i) => (i ? p.charAt(0).toLowerCase() + p.slice(1) : p)).join(sep())  // 英文：Changed slide 2, added 1 slide
  return v.kind === 'rebuilt' ? t('重新生成') : t('内容没变')
}

/** 版本行第二行的时间：今天 HH:mm / 昨天 HH:mm / M月D日 HH:mm / 更早带年份 */
export function versionTime(ms: number, now = new Date(), loc = 'zh-CN'): string {
  const d = new Date(ms)
  if (!ms || isNaN(+d)) return ''
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime()
  const diff = Math.round((day(now) - day(d)) / 864e5)
  const hm = hhmm(d)
  if (diff === 0) return hm
  if (diff === 1) return t('昨天 {0}', hm)
  const md = d.toLocaleDateString(loc, d.getFullYear() === now.getFullYear() ? { month: 'short', day: 'numeric' } : { year: 'numeric', month: 'short', day: 'numeric' })
  return `${md} ${hm}`
}
