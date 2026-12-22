// 点子详情的入口与返回标记（从 pages/IdeaDetail.tsx 拆出来）：聊天卡、目标、搜索只需要“打开某个点子”，不该把详情页拉进首屏。
import { go } from './core'
import { transition } from '../components/ui'

export type IdeaSeed = { icon?: string; title?: string; summary?: string; labels?: { date?: string } }
// 由 openIdea 打开时记下详情页的 hash：返回时 hash 还是它才 history.back()（回列表 / 搜索 / 聊天 / 目标）；
// 中途 hash 变成别的（切走、深链、搜索直接 go），记录作废，返回去点子列表，落点可预期

export const ideaNav: { openedHash: string | null } = { openedHash: null }
window.addEventListener('hashchange', () => { if (ideaNav.openedHash && location.hash !== ideaNav.openedHash) ideaNav.openedHash = null })
export const seedCache = new Map<string, IdeaSeed>()
/** 主动发现 / 聊天卡 / 目标建议 / 搜索进详情都走这里，返回时才能回到原处（history.back） */
export function openIdea(idea_id: string, seed?: IdeaSeed) {
  if (seed) seedCache.set(idea_id, seed)
  transition(() => { go('ideas', { i: idea_id }); ideaNav.openedHash = location.hash })
}
