// 联网步骤（0.3.9.1 冒烟 M6、MVP B8「过程看得见」）：web_search 搜了什么、web_fetch 打开了哪个网址、哪些没打开。
// 数据来自 Core 的 tool_started / tool_completed / chat.history.tools[] 的 web 字段（proto/CONTRACT.md「联网步骤」）；
// 旧 Core 没有 web 时从 args 预览里取 query / url（按 ref 打开的拿不到网址）。与 Android ChatLogic webStep 同规则。
import type { Message, ToolCall } from './types'

export interface WebSource { title?: string; url: string }

export interface WebStep {
  kind: 'search' | 'open' | 'find'
  query?: string
  sources?: WebSource[] // 搜索完成后的来源清单（Core 0.3.9.3 起）
  url?: string
  title?: string
  error?: string
  status: string // running / ok / error / denied
}

const SEARCH = /^(web_search|browser\.search)$/
const OPEN = /^(web_fetch(\.open)?|browser\.open)$/
const FIND = /^web_fetch\.(find|cite)$/
const httpUrl = (u: unknown) => (typeof u === 'string' && /^https?:\/\//i.test(u) ? u : undefined)

export function webStep(t: ToolCall): WebStep | null {
  const w = t.web
  const a = t.args && typeof t.args === 'object' ? t.args : {}
  const kind: WebStep['kind'] | null = w?.kind ?? (SEARCH.test(t.name) ? 'search' : FIND.test(t.name) ? 'find' : OPEN.test(t.name) ? 'open' : null)
  if (!kind) return null
  const s: WebStep = { kind, status: t.status }
  const query = w?.query ?? (kind === 'search' ? a.query : undefined)
  const url = httpUrl(w?.url) ?? (w ? undefined : httpUrl(a.url))
  if (query) s.query = String(query)
  if (Array.isArray(w?.sources)) // 旧 Core 不带；带了空数组 = 确实没搜到
    s.sources = w.sources.filter((x) => httpUrl(x?.url)).map((x) => (x.title ? { title: String(x.title), url: x.url } : { url: x.url }))
  if (url) s.url = url
  if (w?.title) s.title = w.title
  if (w?.error || (t.status !== 'ok' && t.status !== 'running')) s.error = w?.error || t.status
  return s
}

export const hostOf = (u: string) => { try { return new URL(u).hostname.replace(/^www\./, '') } catch { return '' } }

/** 活动行上网址的写法：域名 + 路径（去掉协议和末尾 /），太长截掉中间 */
export function shortUrl(u: string, max = 48): string {
  let s = u.replace(/^https?:\/\/(www\.)?/i, '').replace(/[?#].*$/, '').replace(/\/$/, '')
  if (s.length > max) s = s.slice(0, max - 13) + '…' + s.slice(-12)
  return s
}

export interface WebSummary {
  searches: string[] // 去重后的搜索词，按先后
  found: Record<string, WebSource[]> // 每个搜索词搜到的来源（同一词搜了几次时合并，网址去重）；Core 没给来源清单的词不在里面
  opened: WebStep[] // 打开成功的网页（同一网址只留一条）
  failed: WebStep[] // 没打开的（之后又打开成功的不算）
}

export function summarize(tools: ToolCall[]): WebSummary {
  const searches: string[] = []
  const found: Record<string, WebSource[]> = {}
  const pages = new Map<string, WebStep>()
  let anon = 0
  for (const t of tools) {
    const s = webStep(t)
    if (!s) continue
    if (s.kind === 'search') {
      if (!s.query) continue
      if (!searches.includes(s.query)) searches.push(s.query)
      if (!s.sources) continue
      const list = (found[s.query] ??= [])
      for (const x of s.sources) if (!list.some((y) => y.url === x.url)) list.push(x)
      continue
    }
    if (s.kind !== 'open') continue // 页内查找 / 引用读的是已打开的页，不算新来源
    const key = s.url ?? `#${anon++}`
    const prev = pages.get(key)
    if (!prev || (prev.error && !s.error)) pages.set(key, s)
    else if (!s.error && !prev.title && s.title) pages.set(key, { ...prev, title: s.title })
  }
  const all = [...pages.values()]
  return { searches, found, opened: all.filter((s) => !s.error), failed: all.filter((s) => !!s.error) }
}

/** 去重后的来源总数（不同搜索词搜到同一网址只算一次） */
export const sourceCount = (w: WebSummary) => new Set(Object.values(w.found).flat().map((x) => x.url)).size

export const hasSteps = (w: WebSummary) => w.searches.length + w.opened.length + w.failed.length > 0

/** 显示出来的助手消息 → 它前面这一段（上一条显示的消息之后、到它为止）调过的工具。
 *  实时：每一步的工具挂在那一步的（隐藏的）助手消息上；刷新后 chat.history 已把它们并到下一条有正文的回复上，两种都归到同一条 */
export function toolsByShown(messages: Message[], shown: (m: Message) => boolean): Map<string, ToolCall[]> {
  const out = new Map<string, ToolCall[]>()
  let acc: ToolCall[] = []
  for (const m of messages) {
    if (m.role === 'user') { acc = []; continue }
    if (m.role === 'assistant' && m.tools?.length) acc = [...acc, ...m.tools]
    if (shown(m)) { if (acc.length) out.set(m.message_id, acc); acc = [] }
  }
  return out
}

/** 最后一条显示的消息之后、还没归到任何回复上的工具。一轮没写出文字就被停下时，这一段搜了什么、打开了什么只在这里（MC23） */
export function trailingTools(messages: Message[], shown: (m: Message) => boolean): ToolCall[] {
  let acc: ToolCall[] = []
  for (const m of messages) {
    if (m.role === 'user' || shown(m)) { acc = []; continue }
    if (m.role === 'assistant' && m.tools?.length) acc = [...acc, ...m.tools]
  }
  return acc
}

/** 停在哪一步：最后一个有搜索词或网址的搜索 / 打开（「已停止 · 搜索“…”」） */
export function lastStep(tools: ToolCall[]): WebStep | null {
  for (let i = tools.length - 1; i >= 0; i--) {
    const s = webStep(tools[i])
    if (s && ((s.kind === 'search' && s.query) || (s.kind === 'open' && s.url))) return s
  }
  return null
}
