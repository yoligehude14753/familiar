// 进记忆页的入口（从 pages/Memory.tsx 拆出来）：外壳、搜索、助手面板都要用，但不该因此把整个记忆页拉进主包。
import { go } from './core'

/** 进记忆页：q 预填记忆页搜索框；extra 可直接落到某个人物/圈子页；从搜索页来时 back 是返回时恢复的搜索词 */
export const openMemory = (from: 'settings' | 'search' | 'other' = 'other', q?: string, extra: Record<string, string> = {}, back = '') => {
  sessionStorage.setItem('pam.memory.from', from)
  if (from === 'search') sessionStorage.setItem('pam.memory.search_q', back)
  go('memory', { q: q || undefined, ...extra })
}
