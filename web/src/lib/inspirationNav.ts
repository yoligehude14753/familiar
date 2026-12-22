// 灵感整页的路由（不是盖在主聊天上的弹层；11-12 起不占侧栏 / 底栏，列表和详情都是带返回键的二级页）：#/inspiration 列表，#/inspiration?i=<id> 详情。
// 从别的页进（主聊天悬浮按钮进列表、点子详情进详情）往历史里推一条，返回就退回那一页；从列表点进详情同理，返回回列表（滚动位置随之恢复）。
// 深链、通知直接落到灵感页时没有可退的历史：详情返回换成列表，列表返回换成主聊天，不会退出应用
import { go, replaceRoute } from './core'
import { transition } from '../components/ui'

let listHash: string | null = null // 从别的页推进来的列表
let detailHash: string | null = null // 推进来的详情（从列表或别的页）
let listScroll: number | null = null
const pageEl = () => document.getElementById('page')
const pageOf = (hash: string) => hash.replace(/^#\/?/, '').split('?')[0]

window.addEventListener('hashchange', () => {
  if (detailHash && location.hash !== detailHash) detailHash = null
  if (pageOf(location.hash) !== 'inspiration') { listScroll = null; listHash = null }
})

export function openInspiration() {
  const from = pageOf(location.hash)
  transition(() => { go('inspiration'); listHash = from !== 'inspiration' && from !== 'inspiration-public' ? location.hash : null })
}

export function openInspirationDetail(id: string) {
  const [page, query] = location.hash.replace(/^#\/?/, '').split('?')
  const fromList = page === 'inspiration' && !new URLSearchParams(query).has('i')
  listScroll = fromList ? pageEl()?.scrollTop ?? null : null
  transition(() => { go('inspiration', { i: id }); detailHash = page !== 'inspiration-public' ? location.hash : null })
}

export function closeInspirationDetail() {
  if (detailHash === location.hash && history.length > 1) { detailHash = null; history.back(); return }
  detailHash = null
  transition(() => replaceRoute('inspiration'))
}

/** 列表页的返回：回到进来之前那一页；没有可退的历史时换成主聊天 */
export function closeInspiration() {
  if (listHash === location.hash && history.length > 1) { listHash = null; history.back(); return }
  listHash = null
  transition(() => replaceRoute('chat'))
}

let visHash: string | null = null // 从列表推进来的「显示哪些」子页
/** 列表页右上角「显示哪些」：#/inspiration?p=visibility，推一条历史 */
export function openVisibility() {
  listScroll = pageEl()?.scrollTop ?? null
  transition(() => { go('inspiration', { p: 'visibility' }); visHash = location.hash })
}
/** 子页返回：从列表进来的退回列表；深链直接落到子页时换成列表 */
export function closeVisibility() {
  if (visHash === location.hash && history.length > 1) { visHash = null; history.back(); return }
  visHash = null
  transition(() => replaceRoute('inspiration'))
}

/** 列表重新挂上、数据到了以后调：回到进详情前的滚动位置 */
export function restoreInspirationScroll() {
  if (listScroll == null) return
  const y = listScroll
  const hash = location.hash
  requestAnimationFrame(() => { const el = pageEl(); if (el && location.hash === hash) el.scrollTop = y })
}

/** 「直接用」第一步：去新旁聊草稿页（draft = lib/chat 的 DRAFT）；推一条历史，返回能回到灵感列表 / 详情。同步跳转，调用方随即发出第一条 */
export function leaveToSide(draft: string) {
  detailHash = null
  go('chat', { s: draft })
}

/**
 * 「直接用」（列表卡片、搜索结果、详情页同一个入口）：保证灵感已添加并启用 → 进新旁聊 → 带着这条灵感把第一条发出去，不用先进详情、也不用自己打字。
 * 需要材料或授权的条目不在这里拦，也不弹确认：Familiar 在这个旁聊里说明还缺什么、让用户补。
 * send 由调用方给（pages/Chat.tsx 的 startSide）；第一条没发出去时气泡留在草稿页并带「重发」，所以这里不等它、也不另弹提示
 */
export async function startInspiration(
  core: { request: <T>(method: string, params?: Record<string, unknown>) => Promise<T> },
  entry: { id: string; name: string; adoption?: { enabled: boolean } | null },
  draft: string, text: string, send: (text: string, inspirationIds: string[]) => Promise<unknown>,
) {
  await readyForChat(core, entry)
  leaveToSide(draft)
  send(text, [entry.id]).catch(() => {})
}

/** 「直接用」前保证这条灵感在聊天里可选：没添加就 inspiration.add，停用了就重新启用（选用只对这一条消息生效） */
export async function readyForChat(core: { request: <T>(method: string, params?: Record<string, unknown>) => Promise<T> }, entry: { id: string; adoption?: { enabled: boolean } | null }) {
  if (!entry.adoption) await core.request('inspiration.add', { catalog_id: entry.id })
  else if (!entry.adoption.enabled) await core.request('inspiration.set_enabled', { catalog_id: entry.id, enabled: true })
}
