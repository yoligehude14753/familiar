import type { DemoMedia } from '../components/inspiration/DemoPreview'
import type { InspirationCardData } from '../components/inspiration/InspirationCard'
import { isDevMode } from './devMode'
import { t } from './i18n'

export type Prerequisite = { id: string; type: 'connection' | 'material' | 'runtime' | 'device'; required: boolean; description: string; setup?: string; accepts?: string[] }
export type Fixture = { id: string; version: string; prompt: string; files?: { path: string; source?: string; license?: string; public: boolean }[]; expected?: string[]; acceptance?: string; restrictions?: string[]; estimated_seconds?: number; cost_note?: string }
/** modified：装好后本地技能文件被改过，不再随目录升级（界面标「已修改」）；没改过的由 Core 自动升到目录里的新版 */
export type Adoption = { catalog_id: string; version: string; enabled: boolean; added_at: number; skill_ref: string; package_status: string; modified?: boolean }
export type CatalogMedia = { gif?: string; poster?: string; icon?: string; source_video?: string; run_id: string | null; recorded_at: string; recording_kind: string; public: boolean }
/** inspiration.list / get 的 entry.media：只带卡片要用的公开资产 URL（非公开包为 null） */
export type CardMedia = { icon?: string | null; gif?: string | null; poster?: string | null }
export type CatalogEntry = { id: string; version: string; name: string; summary: string; intro?: string; description?: string; market_category: string; tags: string[]; icon: string; source?: { url: string; license: string }[]; adoption?: Adoption | null; delisted?: boolean; actions?: { add: boolean; run_demo: boolean; show_demo: boolean }; prerequisites?: Prerequisite[]; fixture?: Fixture | null; media?: CardMedia | null; media_label?: string | null }
/** 演示运行记录：设置里「运行演示」开关打开后端上才会点出来（entry.actions.run_demo）；制作灵感包的工具也会产生 */
export type InspirationRunData = { run_id: string; catalog_id: string; catalog_version: string; fixture_version: string; request_id: string; session_id: string | null; status: 'queued' | 'running' | 'needs_user' | 'succeeded' | 'failed' | 'cancelled'; blockers: { id: string; type: string; code: string; message: string; setup?: string }[]; outputs: { artifact_id: string; title: string; kind: string }[]; error: string | null; created_at: number; updated_at: number }
export type CatalogResult = { catalog_version: string; entries: CatalogEntry[] }
export type DetailResult = { entry: CatalogEntry; prerequisites: Prerequisite[]; fixture: Fixture | null; media: CatalogMedia | null; runs: InspirationRunData[] }
export type Readiness = { catalog_id: string; ready: boolean; blockers: InspirationRunData['blockers']; checks: { id: string; type: string; ready: boolean; message: string; setup?: string }[] }
export type Prepared = { catalog_id: string; fixture: Fixture | null; readiness: Readiness }

export function inspirationCard(entry: CatalogEntry): InspirationCardData {
  const media = entry.media
  const gifUrl = entry.actions?.show_demo === true ? recordingUrl(media?.gif) : undefined
  // 卡片图标：media.icon → poster → 前端 sparkle 图标；悬停换 demo.gif（只有公开包才有 URL）
  return { id: entry.id, name: entry.name, intro: entry.intro || entry.summary, category: entry.market_category, tags: entry.tags, iconUrl: media?.icon || media?.poster || undefined, gifUrl, showAvailable: !!gifUrl, added: !!entry.adoption, enabled: entry.adoption?.enabled ?? false, mark: inspirationMark(entry) }
}
/** 已添加的灵感的状态标：目录里下架了写「已下架」、本地改过写「已修改」（DEC-29，T-145）；都照常能用 */
export function inspirationMark(entry: CatalogEntry): string | undefined {
  return entry.delisted ? t('已下架') : entry.adoption?.modified ? t('已修改@@insp') : undefined
}
/** 「直接用」开的旁聊里替用户发出的第一条（旁聊标题取它的第一句）；缺的材料或授权让 Familiar 在这个旁聊里说。Android strings insp_use_message_fmt 同文 */
export const inspirationUseText = (name: string) => t('用「{0}」帮我做。缺什么请先问我。', name)
/** 分类胶囊：值是 Core market_category 原文，显示走 t() */
export const MARKET_CATEGORIES = ['生产力', '知识工作', '生活健康', '多模态', '娱乐'] as const
export function categoryLabel(category: string): string {
  const labels: Record<string, string> = { 生产力: t('生产力'), 知识工作: t('知识工作'), 生活健康: t('生活健康'), 多模态: t('多模态'), 娱乐: t('娱乐') }
  return labels[category] ?? category
}
export function matchesInspiration(card: InspirationCardData, query: string, category: string): boolean {
  const q = query.trim().toLocaleLowerCase()
  return (!category || card.category === category) && (!q || [card.name, card.intro, card.category, categoryLabel(card.category), ...(card.tags ?? [])].join(' ').toLocaleLowerCase().includes(q))
}

function recordingUrl(value?: string | null): string | undefined {
  const url = value?.trim()
  if (!url) return undefined
  try {
    const parsed = new URL(url, window.location.origin)
    if (parsed.origin === window.location.origin && (parsed.protocol === 'http:' || parsed.protocol === 'https:')) return url
  } catch { /* Invalid recording URL. */ }
  return undefined
}

export function inspirationMedia(media?: CatalogMedia | null): DemoMedia | null {
  if (!media?.public) return null
  const illustrative = media.recording_kind === 'illustrative'
  if (!illustrative && (media.recording_kind !== 'actual_run' || !media.run_id)) return null
  const gifUrl = recordingUrl(media.gif)
  const url = gifUrl ?? recordingUrl(media.source_video)
  if (!url) return null
  // illustrative：历史示意录屏，不是本版本真实运行的录屏，界面要标「示意」
  return { url, kind: gifUrl ? 'gif' : 'video', recordedAt: media.recorded_at, source: illustrative ? t('示意演示') : media.run_id!, scope: illustrative ? t('示意') : t('公开演示') }
}

export function inspirationPreview({ entry, media }: Pick<DetailResult, 'entry' | 'media'>) {
  // 公开详情没有 actions；登录后的详情可以显式关闭观看入口。
  if (entry.actions?.show_demo === false) return null
  const recording = inspirationMedia(media)
  return recording ? { name: entry.name, media: recording } : null
}

export function isActiveRun(run: InspirationRunData): boolean { return ['queued', 'running', 'needs_user'].includes(run.status) }
export function resumableRun(runs: InspirationRunData[]): InspirationRunData | undefined { return runs.find(isActiveRun) }
export function runRequestKey(owner: string, entry: CatalogEntry): string { return `pam.inspiration.request.${owner}.${entry.id}.${entry.version}` }
export function newRunRequestId(): string { return Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('') }
/** 运行演示是开发者功能，Core 只在开关打开且包带示例材料时下发 run_demo。 */
export function canOfferRunDemo(entry: Pick<CatalogEntry, 'actions'> | undefined): boolean {
  return isDevMode() && entry?.actions?.run_demo === true
}

/** 详情里要不要出「运行演示」：开发者模式开着、Core 说这条能运行，并且就绪检查通过 */
export function showRunDemo(entry: Pick<CatalogEntry, 'actions'> | undefined, ready: boolean | undefined): boolean {
  return canOfferRunDemo(entry) && ready === true
}
