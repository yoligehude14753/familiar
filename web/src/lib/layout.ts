// 桌面版式（desktop.css「桌面版式网格」）：每个路由归到一种版式，外壳把它写在 .page-anim[data-layout] 上，宽度和栅格只由 desktop.css 按版式给，页面自己不再各定最大宽度。
//   chat     聊天：消息列与输入框同一条阅读列
//   list     一级列表页（动态、灵感、目标、产物、点子、回收站、已归档、工作流）：与详情同宽，卡片按栅格排
//   detail   推进去的详情 / 阅读页（目标详情、点子详情、灵感详情、产物预览、搜索页）：阅读列
//   settings 设置与从设置进去的页（管理、记忆）：正文居中，目录使用左侧留白
//   full     自己铺满主区的页（浏览器、日记）
// chrome：桌面工具栏怎么画——chat 带形象与会话名（只有聊天是在跟 Familiar 说话）；page 只写页面名；none 不画（页面自带返回 + 标题的页头）
import { goalsPageOf } from './goalsPage'

export type LayoutKind = 'chat' | 'list' | 'detail' | 'settings' | 'full'
export type Chrome = 'chat' | 'page' | 'none'

const LIST = ['feed', 'inspiration', 'goals', 'artifacts', 'ideas', 'archived', 'trash', 'workflows']
const SUB_KEY: Record<string, string> = { ideas: 'i', inspiration: 'i', artifacts: 'a', diaries: 'd' }

/** 是不是推进去的二级页（有自己的返回键，不挂顶部栏） */
export function isSubPage(page: string, q: URLSearchParams): boolean {
  if (page === 'goals') return goalsPageOf(q).kind !== 'home'
  const k = SUB_KEY[page]
  return (!!k && !!q.get(k)) || (page === 'artifacts' && !!q.get('f')) || page === 'workflow_run'
}

export function layoutOf(page: string, q: URLSearchParams): LayoutKind {
  if (page === 'chat' || page === 'newgroup') return 'chat'
  if (page === 'browser' || page === 'diaries') return 'full'
  if (page === 'settings' || page === 'admin' || page === 'memory') return 'settings'
  if (isSubPage(page, q) || page === 'search') return 'detail'
  if (LIST.includes(page)) return 'list'
  return 'detail'
}

const TOP = ['chat', 'feed', 'ideas', 'goals', 'artifacts', 'diaries'] // 灵感不在：列表也是带返回键的二级页（11-12），不挂顶部栏
export function chromeOf(page: string, q: URLSearchParams): Chrome {
  if (!TOP.includes(page) || isSubPage(page, q)) return 'none'
  return page === 'chat' ? 'chat' : 'page'
}
