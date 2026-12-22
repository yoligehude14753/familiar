// 产物预览页的入口与跨页状态（从 pages/ArtifactView.tsx 拆出来）：聊天卡、文件卡、动态、目标等主包里的组件只需要“打开某个产物”，
// 不该为此把整个预览页（81 KB）拉进首屏；预览页本身按需加载，读这里的 seed / 来源标记。
import { go } from './core'
import type { CoreClient } from './client'
import { router, type RouteLocation } from './router'
import { transition } from '../components/ui'

/** 列表 / 卡片带过来的字段：标题立即显示，骨架按类型画 */
export type Seed = { title?: string; ext?: string; viewer?: string; page_unit?: string; pages?: number }
export const seeds = new Map<string, Seed>()
export const nav = { fromApp: false }
// 卡片来源仅属于本次导航。seed 会按产物复用，不能用它给直接打开、历史版本或另一张同产物卡记回执。
let cardPreview: { route: RouteLocation; id: string; presentationId: string; reported?: boolean } | undefined
export function reportFilePreview(c: Pick<CoreClient, 'request'>, route: RouteLocation, id: string, ok: boolean) {
  const card = cardPreview
  if (!card || card.id !== id || card.route !== route || router.getLocation() !== route) return
  // 重渲染和自动刷新不重复记。失败后允许重试成功，预览已打开后删除文件不算打开失败。
  if (card.reported === true || card.reported === ok) return
  card.reported = ok
  c.request('presentations.opened', { presentation_id: card.presentationId, artifact_id: id, ok }).catch(() => {})
}

/** 应用内打开预览页都走这里：返回时 history.back() 回到原处；直接打开链接（没有上一页）时返回产物页 */
export function openArtifact(id: string, seed?: Seed, presentationId?: string) {
  if (seed) seeds.set(id, seed)
  nav.fromApp = true
  transition(() => {
    const before = router.getLocation()
    go('artifacts', { a: id })
    const route = router.getLocation()
    if (route !== before) cardPreview = presentationId && route.page === 'artifacts' && route.q?.a === id ? { route, id, presentationId } : undefined
  })
}

/** 历史版本（#/artifacts?a=<id>&v=all，单个版本 v=<n>，pages/ArtifactVersions.tsx）：产物列表 ⋯、预览页 ⋯、聊天文件卡 ⋯ 都进这里 */
export function openVersions(id: string, seed?: Seed) {
  if (seed) seeds.set(id, seed)
  nav.fromApp = true
  transition(() => go('artifacts', { a: id, v: 'all' }))
}

export type UploadSeed = { name: string; size?: number; mime?: string; url?: string; preview_url?: string }
export const uploads = new Map<string, UploadSeed>()
export function openUpload(fileId: string, seed: UploadSeed) {
  uploads.set(fileId, seed)
  nav.fromApp = true
  transition(() => go('artifacts', { f: fileId }))
}

export type ArchiveSrc = { artifact_id?: string; file_id?: string }
export const memberSizes = new Map<string, number>()
export const memberUrl = (src: ArchiveSrc, path: string) =>
  `${src.artifact_id ? `/v1/artifacts/${encodeURIComponent(src.artifact_id)}` : `/v1/files/${encodeURIComponent(src.file_id || '')}`}/member?path=${encodeURIComponent(path)}`
export function openMember(src: ArchiveSrc, path: string, size: number) {
  memberSizes.set(memberUrl(src, path), size)
  nav.fromApp = true
  transition(() => go('artifacts', src.artifact_id ? { a: src.artifact_id, m: path } : { f: src.file_id, m: path }))
}

// 每次 hash 变化都重算：离开预览页（含浏览器自带后退）就清掉；从应用里别的页进预览页算有上一页。
// 地址栏粘贴 #/artifacts?a=… 也会触发 hashchange，分不出来，这时同样当有上一页（history.back 回到粘贴前那一页，仍在应用内）
const hasA = (h: string) => /[?&](a|f)=/.test(h)  // 产物（a）与附件（f）都算预览页
window.addEventListener('hashchange', (e) => {
  if (!hasA(location.hash)) nav.fromApp = false
  else if (!hasA(new URL(e.oldURL).hash)) nav.fromApp = true
})

