// 网页卡（html_widget）与图片选择卡（image_picker）的纯逻辑：不碰 DOM、不连 Core，组件在 components/WidgetCards.tsx。
// 数据形状见 proto/CONTRACT.md（S1 产物/卡片一节）。
import { CoreError } from './client'
import { t } from './i18n'

/** 卡内 iframe 只给这一项：脚本能跑，但没有 same-origin（opaque origin，读不到主页面、令牌、cookie），不能弹窗、不能导航顶层、不能提交表单 */
export const WIDGET_SANDBOX = 'allow-scripts'
/** 没给 height 时先按这个高度占位，卡内脚本报上真实高度后再改；自适应最高到 WIDGET_AUTO_MAX，再高卡内滚动 */
export const WIDGET_START = 160
export const WIDGET_AUTO_MAX = 600
const MIN_H = 80, MAX_H = 1200 // 同 Core widget_tools 的 height 夹取范围

/** 量高度的小脚本（Core 的 CSP 允许内联脚本）：只往 parent 发 {pamWidgetHeight: n}，不读也不收任何东西 */
const MEASURE = '<script>(function(){var l=0;function s(){var h=Math.ceil(Math.max(document.documentElement.getBoundingClientRect().height,'
  + 'document.body?document.body.scrollHeight:0));if(h!==l){l=h;parent.postMessage({pamWidgetHeight:h},"*")}}'
  + 'addEventListener("load",s);if(window.ResizeObserver){new ResizeObserver(s).observe(document.documentElement)}s()})()</script>'

/** srcdoc：给了固定高度就原样用；要自适应才在 </body> 前（没有就末尾）插量高度脚本 */
export function widgetDoc(html: string, fixed: boolean): string {
  const s = String(html || '')
  if (fixed) return s
  const i = s.search(/<\/body\s*>/i)
  return i >= 0 ? s.slice(0, i) + MEASURE + s.slice(i) : s + MEASURE
}

/** 卡片高度：data.height（Core 已夹到 80–1200）优先；否则用卡内报上的高度，夹到 80–600；都没有用占位高度 */
export function widgetHeight(height: unknown, reported?: number | null): number {
  if (typeof height === 'number' && height > 0) return Math.max(MIN_H, Math.min(MAX_H, Math.round(height)))
  if (typeof reported === 'number' && reported > 0) return Math.max(MIN_H, Math.min(WIDGET_AUTO_MAX, Math.round(reported)))
  return WIDGET_START
}

/** 只认自己那个 iframe 发来的 {pamWidgetHeight:number}；别的窗口、别的形状一律忽略 */
export function readHeightMsg(e: { source: unknown; data: unknown }, win: unknown): number | null {
  if (!win || e.source !== win) return null
  const h = (e.data as { pamWidgetHeight?: unknown } | null)?.pamWidgetHeight
  return typeof h === 'number' && Number.isFinite(h) && h > 0 ? h : null
}

export interface PickImage { artifact_id?: string; url: string; name?: string; label?: string; width?: number; height?: number }

/** 服务端已选的编号（从 1 起）；没选过为空数组 */
export function pickedOf(state: unknown): number[] {
  const v = (state as { selectedIndexes?: unknown } | null)?.selectedIndexes
  return Array.isArray(v) ? v.filter((x): x is number => typeof x === 'number') : []
}

/** 单选上限 1；多选取 max_select，夹在 1–图片数 */
export function pickCap(d: { multiple?: unknown; max_select?: unknown; images?: unknown[] }): number {
  const n = Array.isArray(d.images) ? d.images.length : 0
  if (!d.multiple) return 1
  const m = typeof d.max_select === 'number' && d.max_select > 0 ? Math.floor(d.max_select) : n
  return Math.max(1, Math.min(n || 1, m))
}

/** 多选时点一张：已选的取消；没满就加上；满了不变（UI 上满了的格子置灰） */
export function togglePick(cur: number[], i: number, cap: number): number[] {
  if (cur.includes(i)) return cur.filter((x) => x !== i)
  if (cur.length >= cap) return cur
  return [...cur, i].sort((a, b) => a - b)
}

/** 图片选择失败的提示：already_selected 不提示（Core 已推最新状态）；断线单独说；其余同选项卡（cards-widgets §4.4） */
export function pickError(e: unknown): string | null {
  const code = e instanceof CoreError ? e.code : ''
  if (code === 'already_selected') return null
  if (code === 'offline') return t('还没连上 Familiar，连上后再选')
  if (code === 'timeout') return t('网络不太好，没确认选上，稍后看看')
  if (code === 'busy') return t('等我说完再选')
  if (code === 'not_found') return t('这张卡已经失效了')
  return t('没选上，再试一次')
}

/** 设备时区随这条用户消息带上（S-TM-11，同 chat.list.select） */
export function clientTz(): string | undefined {
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || undefined } catch { return undefined }
}

/** 简报卡的表格（docs/design/output-format.md）：{columns, rows}，格子一律按文字显示；形状不对就不画 */
export function letterTable(t: any): { columns: string[]; rows: string[][] } | null {
  if (!t || !Array.isArray(t.columns) || !Array.isArray(t.rows) || !t.columns.length) return null
  const columns = t.columns.map((x: unknown) => String(x ?? ''))
  const rows = t.rows.filter(Array.isArray).map((r: unknown[]) => columns.map((_: string, i: number) => String(r[i] ?? '')))
  return rows.length ? { columns, rows } : null
}

/** 选项卡里能点的选项（文字非空；i 是它在原列表里的序号，点了按它回 Core）。一个都没有就不画卡：不出空卡片 / 占位（模型用不了、补全超时时 Core 不挂卡，这里是兜底）。 */
export function optionRows(d: any): { i: number; text: string; optionId?: string }[] {
  const out: { i: number; text: string; optionId?: string }[] = []
  ;(Array.isArray(d?.options) ? d.options : []).forEach((o: any, i: number) => {
    const text = (o == null ? '' : typeof o === 'string' ? o : String(o.text ?? '')).trim()
    if (text) out.push({ i, text, ...(o && typeof o === 'object' && o.option_id ? { optionId: String(o.option_id) } : {}) })
  })
  return out
}

/** 自由输入形态（Core 的 data.free_input）：手机任务卡不参与（按钮带结构化动作，自由回答照常走聊天）；老 Core 没这个字段就不画 */
export function optionFreeInput(d: any): boolean {
  return d?.free_input === true && !(d?.phone && typeof d.phone === 'object')
}
