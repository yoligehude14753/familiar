// 应用内搜索页（A1:app-search，规格 pam-muse-ref/specs/app-search.md S03–S15）：#/search?q=，侧栏“搜索”胶囊与 ⌘K 进来。
// 调 Core `search`（proto/CONTRACT.md）：按 主要聊天/旁聊/动态/点子/目标/产物/记忆 分组，关键词高亮，点结果跳到原位置；最近搜索存本机 localStorage。
// 桌面（lib/hover.ts DESKTOP_Q）⌘K 不进整页，开屏幕上方居中的命令面板（CommandPalette，同 Raycast / Linear 的 cmdk）：结果在浮层里滚，点结果或 Esc 就收起，下次 ⌘K 接着上次的词；手机仍是整页。
// 常量写在头部：停顿、条数、长度。
import { Fragment, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { go, useConn, useCore, useIdentity, useRoute } from '../lib/core'
import { getAssistantName } from '../lib/client'
import { toDate } from '../lib/format'
import { lang, locale, t } from '../lib/i18n'
import { Icon } from '../components/Icon'
import { FileBadge } from '../components/FileCard'
import { openMemory } from '../lib/memoryNav'
import { typeLabel } from './Artifacts'
import { openIdea } from '../lib/ideaNav'
import { openArtifact } from '../lib/artifactNav'
import { moduleOn, useModules } from '../lib/modules'
import { displayTitle } from '../lib/labelText'
import { stripCites } from '../lib/feedCard'
import { isOwnPage, searchSettings, useRowDefs, type SettingsHit } from '../lib/settingsRows'
import { useNavPinned } from '../lib/tabOrder'
import { plainText } from '../lib/plainText'
import { BACK_KEY, isSearch, pal, palSet, searchState, usePaletteOpen } from '../lib/searchNav'
import { useLayer } from '../lib/useLayer'
import './memory.css'


const RECENT_KEY = 'pam.search_recent'
const RECENT_MAX = 10
const DEBOUNCE_MS = 250
const MAX_LEN = 100
const FIRST = { chat: 5, side: 5 } as Record<string, number> // 其余组先显示 3 条
const FIRST_DEFAULT = 3
const MORE_PAGE = 20
const MAX_PAGE = 50 // Core search limit 上限
export const SEARCH_MATCH_BEFORE = 12

type Item = {
  type: string; id: string; title: string; snippet: string; ts: number | null
  session_id?: string; session_title?: string; session_kind?: string; role?: string; archived?: boolean; match?: string
  parent_title?: string; status?: string; kind?: string; ext?: string; art_type?: string; source?: string; name?: string; slug?: string
}
type Group = { type: string; total: number; items: Item[] }
type Result = { query: string; terms: string[]; groups: Group[] }

const GROUPS: Record<string, { label: string; icon: string }> = {
  chat: { label: t('主要聊天'), icon: 'chat' },
  side: { label: t('旁聊@@section'), icon: 'side' },
  feed: { label: t('动态'), icon: 'feed' },
  idea: { label: t('点子'), icon: 'idea' },
  goal: { label: t('目标'), icon: 'goal' },
  artifact: { label: t('产物'), icon: 'artifact' },
  memory: { label: t('记忆'), icon: 'memory' }, // 同设置里“记忆”一行；diary 是日记 tab 的图标
}

const GROUP_MODULE: Record<string, string> = { feed: 'feed', idea: 'ideas', goal: 'goals' } // 关着的功能模块的分组不显示（Core 也不返回）
const normq = (s: string) => s.normalize('NFKC').trim()
export function loadRecent(): string[] {
  try { const v = JSON.parse(localStorage.getItem(RECENT_KEY) || '[]'); return Array.isArray(v) ? v.filter((x) => typeof x === 'string').slice(0, RECENT_MAX) : [] } catch { return [] }
}
const saveRecent = (a: string[]) => { try { localStorage.setItem(RECENT_KEY, JSON.stringify(a.slice(0, RECENT_MAX))) } catch { /* 存不下就算了 */ } }
function remember(q: string) {
  const s = normq(q); if (!s) return loadRecent()
  const a = [s, ...loadRecent().filter((x) => x !== s)].slice(0, RECENT_MAX); saveRecent(a); return a
}

function normalizedSearchText(text: string): { source: string; rawOffsets: number[] | null } | null {
  const normalized = text.normalize('NFKC').toLowerCase()
  if (normalized.length === text.length) return { source: normalized, rawOffsets: null }
  const clusters: { start: number; text: string }[] = []
  let raw = 0
  for (const char of text) {
    if (/\p{M}/u.test(char) && clusters.length) clusters[clusters.length - 1].text += char
    else clusters.push({ start: raw, text: char })
    raw += char.length
  }
  const parts: string[] = [], rawOffsets: number[] = []
  for (const cluster of clusters) {
    const part = cluster.text.normalize('NFKC').toLowerCase()
    parts.push(part)
    for (let i = 0; i < part.length; i++) rawOffsets.push(cluster.start)
  }
  const source = parts.join('')
  return source === normalized ? { source, rawOffsets } : null
}

/** 在文字里把所有 terms 的出现包成 <mark>（NFKC + 忽略大小写；重叠/相邻合并）。在客户端做，避免 Python 与 UTF-16 下标不一致 */
export function Highlight({ text, terms }: { text: string; terms: string[] }) {
  if (!text || !terms.length) return <>{text}</>
  const mapped = normalizedSearchText(text)
  if (!mapped) return <>{text}</>
  const { source, rawOffsets } = mapped
  const spans: [number, number][] = []
  for (const w of terms) {
    const needle = w.normalize('NFKC').toLowerCase()
    if (!needle) continue
    let i = source.indexOf(needle)
    while (i >= 0) {
      if (!rawOffsets) spans.push([i, i + needle.length])
      else {
        const start = rawOffsets[i]
        let endAt = i + needle.length
        while (endAt < rawOffsets.length && rawOffsets[endAt] === start) endAt++
        spans.push([start, endAt < rawOffsets.length ? rawOffsets[endAt] : text.length])
      }
      i = source.indexOf(needle, i + needle.length)
    }
  }
  if (!spans.length) return <>{text}</>
  spans.sort((a, b) => a[0] - b[0])
  const merged: [number, number][] = []
  for (const s of spans) { const l = merged[merged.length - 1]; if (l && s[0] <= l[1]) l[1] = Math.max(l[1], s[1]); else merged.push([...s]) }
  const out: React.ReactNode[] = []; let p = 0
  merged.forEach(([a, b], k) => { if (a > p) out.push(text.slice(p, a)); out.push(<mark key={k}>{text.slice(a, b)}</mark>); p = b })
  if (p < text.length) out.push(text.slice(p))
  return <>{out}</>
}

/** 两行摘录从匹配词附近开始，避免窄屏的 CSS 截断先藏掉命中文字。 */
export function focusSearchSnippet(text: string, terms: string[]): string {
  if (!text || !terms.length) return text
  const mapped = normalizedSearchText(text)
  if (!mapped) return text
  const { source, rawOffsets } = mapped
  const positions = terms.map((term) => source.indexOf(term.normalize('NFKC').toLowerCase())).filter((p) => p >= 0)
  const matched = positions.length ? Math.min(...positions) : -1
  if (matched < 0) return text
  const pos = rawOffsets ? rawOffsets[matched] : matched
  const prefix = Array.from(text.slice(0, pos))
  if (prefix.length <= SEARCH_MATCH_BEFORE) return text
  return '…' + prefix.slice(-SEARCH_MATCH_BEFORE).join('') + text.slice(pos)
}

/** 时间：今天/昨天 + 24 小时制时分，其余月日 + 时分（同 Android whenText / fmtDay，英文也用 24 小时制） */
function when(v: number | null | undefined) {
  const d = toDate(v); if (!d || isNaN(+d)) return ''
  const hm = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime()
  const days = Math.round((day(new Date()) - day(d)) / 864e5)
  if (days === 0) return t('今天 {0}', hm)
  if (days === 1) return t('昨天 {0}', hm)
  return lang === 'en' ? `${d.toLocaleDateString(locale, { month: 'short', day: 'numeric' })}, ${hm}` : `${d.toLocaleDateString(locale, { month: 'long', day: 'numeric' })} ${hm}`
}

const who = (it: Item) => (it.role === 'user' ? t('你') : getAssistantName()) // 名字跟 IDENTITY（P-WHO-3）；Search 里 useIdentity() 订阅改名
const arch = (it: Item) => (it.archived ? t('已归档') + ' · ' : '')
const stripHeads = (s: string) => s.replace(/(^|\s)#+\s/g, '$1')
/** 两行文字（S08）；hb：第二行是否高亮（只有摘录/标题高亮，来源、发言人、时间这类元信息不高亮，S09） */
function lines(it: Item): { a: string; b: string; clamp: boolean; hb: boolean } {
  switch (it.type) {
    case 'chat': return { a: it.snippet, b: `${who(it)} · ${when(it.ts)}`, clamp: true, hb: false }
    case 'side': {
      const title = displayTitle(it.session_title) || t('未命名')
      return it.match === 'title'
        ? { a: title, b: `${arch(it)}${t('旁聊')} · ${when(it.ts)}`, clamp: false, hb: false }
        : { a: it.snippet, b: `${arch(it)}${title} · ${who(it)} · ${when(it.ts)}`, clamp: true, hb: false }
    }
    case 'goal': { // 已完成的目标第二行前面标“已完成”（同已归档旁聊）
      const a = displayTitle(it.title) || t('未命名')
      const meta = [it.status === 'completed' ? t('已完成') : '', displayTitle(it.parent_title), displayTitle(it.snippet)]
      return { a, b: [...new Set(meta.filter((s) => s && s !== a))].join(' · '), clamp: false, hb: true }
    }
    case 'artifact': { // HTML 产物的摘要是文件开头的源码：转成文字，转完没字就退回类型 · 时间
      const text = plainText(it.snippet || '')
      return text ? { a: it.title, b: text, clamp: false, hb: true } : { a: it.title, b: `${typeLabel(it.art_type)} · ${when(it.ts)}`, clamp: false, hb: false }
    }
    case 'memory': {
      const src = it.source === 'person' ? t('人物 · {0}', it.name || '') : it.source === 'group' ? t('圈子 · {0}', it.name || '')
        : it.source === 'pending' ? t('刚记下，还没整理') : it.source === 'profile' ? t('关于你')
        : t('长期记忆')
      return { a: stripHeads(it.snippet), b: src, clamp: true, hb: false }
    }
    default: {
      const a = displayTitle(stripCites(it.title)) || t('未命名')
      return { a, b: displayTitle(plainText(stripCites(it.snippet))), clamp: false, hb: true }
    }
  }
}

function open(it: Item, q: string) {
  switch (it.type) {
    case 'chat': return go('chat', { m: it.id })
    case 'side': return it.match === 'title' ? go('chat', { s: it.session_id }) : go('chat', { s: it.session_id, m: it.id })
    case 'feed': return go('feed', { unit: it.id })
    case 'idea': return openIdea(it.id) // 返回回搜索页（同 Android Overlay.Idea(from=Search)）
    case 'goal': return go('goals', { g: it.id })
    case 'artifact': return openArtifact(it.id, { title: it.title, ext: it.ext })
    case 'memory': // 人物/圈子直接开那个人的页（正文命中在页里）；关于你开记忆首页（画像卡在最上面）；其余进记忆页、搜索框预填 q（memory-ui E04/E07）。返回都回搜索页
      if ((it.source === 'person' || it.source === 'group') && it.slug) return openMemory('search', '', { [it.source]: it.slug }, q.trim())
      return openMemory('search', it.source === 'profile' ? '' : q.trim(), {}, q.trim())
  }
}

/** 设置项（本地索引，不走 Core）：记忆、管理、日记、工作流是独立页，其余进设置子页；与设置根页的行点法一致 */
function openSetting(h: SettingsHit) {
  if (h.key === 'memory') return openMemory('settings')
  if (h.key === 'admin') return go('admin')
  if (isOwnPage(h.key)) return go(h.key)
  go('settings', { p: h.key, hl: h.word })
}

/** 进搜索页的来源页（hash）：取消 / Esc 回到这里。点结果再回来（记忆页 go('search')、浏览器后退）都不改它，
 *  所以取消一定回到最初那一页，不会在搜索页和结果页之间来回跳 */
export function Search() { return <SearchPanel /> }

/** 命令面板：遮罩 + 居中浮层；Esc（由唯一的浮层栈接）、点遮罩、选中结果都收起，焦点回到打开前的地方；Tab 圈在浮层里 */
export function CommandPalette() {
  const open = usePaletteOpen()
  // 入栈（kind: palette）：Esc 只关栈顶这一层，切页按默认 routePolicy='close-on-route' 自动收起；返回的 zIndex 给遮罩
  const zIndex = useLayer(open, { kind: 'palette', onClose: () => palSet(false) })
  const box = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    if (!open) return
    const prev = document.activeElement as HTMLElement | null
    // 这里只剩 Tab 焦点圈定：Esc 归 layerManager（业务组件不再自己听 window 的 Escape）
    const k = (e: KeyboardEvent) => {
      if (e.key !== 'Tab' || !box.current) return
      const f = [...box.current.querySelectorAll<HTMLElement>('button:not(:disabled),input')].filter((el) => el.getClientRects().length > 0)
      if (!f.length) return
      const i = f.indexOf(document.activeElement as HTMLElement)
      if (e.shiftKey && i <= 0) { e.preventDefault(); f[f.length - 1].focus() } else if (!e.shiftKey && i === f.length - 1) { e.preventDefault(); f[0].focus() }
    }
    window.addEventListener('keydown', k, true)
    return () => { window.removeEventListener('keydown', k, true); if (prev?.isConnected && !document.querySelector('.page [autofocus]')) prev.focus?.() }
  }, [open])
  if (!open) return null
  return (
    <div className="cmdk-overlay" style={{ zIndex: zIndex || undefined }} onMouseDown={(e) => { if (e.target === e.currentTarget) palSet(false) }}>
      <div className="cmdk" ref={box} role="dialog" aria-modal="true" aria-label={t('搜索')}><SearchPanel palette /></div>
    </div>
  )
}

function SearchPanel({ palette = false }: { palette?: boolean }) {
  useRowDefs()
  useNavPinned() // 设置项结果跟着主栏变（移出主栏的功能才有那一行）
  useModules() // 模块开关变化时，同步隐藏对应的搜索结果。
  useIdentity() // 改名后重渲染，发言人跟着变
  const c = useCore()
  const conn = useConn()
  const online = conn.state === 'connected' || conn.state === 'local'
  const route = useRoute()
  const [q, setQ] = useState(() => (palette ? pal.q : route.q.get('q') || ''))
  const [res, setRes] = useState<Result | null>(null)
  const [state, setState] = useState<'idle' | 'loading' | 'error'>('idle')
  const [recent, setRecent] = useState(loadRecent)
  const [active, setActive] = useState(-1)
  const [more, setMore] = useState<Record<string, number>>({}) // 展开过的组：现在显示几条（每点一次“显示更多”多 20 条）
  const [moreErr, setMoreErr] = useState<Record<string, boolean>>({}) // 只是“显示更多”翻页失败：该组下面提示重试，已有结果不动
  const now = useRef(false) // 点最近搜索：effect 里立即查，不再另发一次
  const seq = useRef(0)
  const pendingPages = useRef(new Set<string>())
  const input = useRef<HTMLInputElement>(null)
  const scroller = useRef<HTMLDivElement>(null)
  const composing = useRef(false)
  const [compTick, setCompTick] = useState(0) // 组字结束后补一次查询（值没变时 React 不会重跑 effect）
  const live = q.trim()

  const run = useCallback((text: string) => {
    const s = text.trim()
    const n = ++seq.current
    if (!s) { setRes(null); setState('idle'); return }
    setState('loading')
    // 从结果返回：按上次展开过的组补查同样多的条数，恢复展开状态后再滚回原位置
    let back: { q: string; y: number; more: Record<string, number> } | null = null
    try { back = palette ? null : JSON.parse(sessionStorage.getItem(BACK_KEY) || 'null') } catch { back = null }
    if (back && back.q !== s) { sessionStorage.removeItem(BACK_KEY); back = null }
    const expand = Object.entries(back?.more ?? {})
    Promise.all([c.request<Result>('search', { query: s }),
      ...expand.map(([type, n]) => c.request<Result>('search', { query: s, types: [type], limit: Math.min(MAX_PAGE, n) }).catch(() => null))]).then(([r, ...extra]) => {
      if (n !== seq.current) return
      const opened: Record<string, number> = {}
      const full = new Map(extra.flatMap((x) => (x?.groups ?? []).map((g) => [g.type, g.items] as const)))
      const groups = r.groups.map((g) => { const its = full.get(g.type); if (its) { opened[g.type] = its.length; return { ...g, items: its } } return g })
      setRes({ ...r, groups }); setState('idle'); setActive(palette ? 0 : -1); setMore(opened); setMoreErr({}) // 面板里第一条先选中，回车直接打开（同 cmdk）
      if (back) { sessionStorage.removeItem(BACK_KEY); const y = back.y; requestAnimationFrame(() => scroller.current?.closest('.page')?.scrollTo({ top: y })) }
    }).catch(() => { if (n === seq.current) setState('error') })
  }, [c, palette])

  // 停 250ms 再查；组字中不查；连上之后自动重查；点最近搜索立即查
  useEffect(() => {
    ++seq.current
    pendingPages.current.clear()
    setActive(-1); setRes(null); setState('idle')
    if (composing.current || !online) return
    const wait = live && !now.current ? DEBOUNCE_MS : 0
    now.current = false
    const h = setTimeout(() => run(q), wait)
    return () => clearTimeout(h)
  }, [q, online, run, live, compTick])

  // 已在搜索页时从外面换了 ?q=（链接、⌘K 带词）：输入框跟上。自己的 replaceState 不触发 hashchange，不会打断输入
  useEffect(() => {
    if (palette || route.page !== 'search') return
    const rq = (route.q.get('q') || '').slice(0, MAX_LEN)
    if (rq) setQ((cur) => (normq(cur) === normq(rq) ? cur : rq))
  }, [route])

  // 地址栏 ?q= 跟着输入（replaceState，不进历史），点结果再返回时能恢复
  useEffect(() => {
    if (palette) { pal.q = live; return }
    const h = '#/search' + (live ? '?' + new URLSearchParams({ q: live }).toString() : '')
    if (location.hash !== h) history.replaceState(history.state, '', h)
  }, [live, palette])

  // 面板接着上次的词打开：全选，直接打字就换掉
  useEffect(() => { if (palette) { input.current?.focus(); input.current?.select() } }, [palette])
  // ⌘K 在搜索页里再按：全选输入框（App 发 pam:search-focus）
  useEffect(() => {
    const f = () => { input.current?.focus(); input.current?.select() }
    window.addEventListener('pam:search-focus', f); return () => window.removeEventListener('pam:search-focus', f)
  }, [])

  const close = () => {
    if (palette) { palSet(false); return }
    sessionStorage.removeItem(BACK_KEY)
    const to = searchState.origin && !isSearch(searchState.origin) ? searchState.origin : '#/chat'
    searchState.origin = ''
    if (searchState.prevHash === to) history.back() // 上一条历史就是来源页：退回去，不多压一条
    else location.hash = to
  }

  const groups = (res?.groups ?? []).filter((g) => GROUPS[g.type] && (!GROUP_MODULE[g.type] || moduleOn(GROUP_MODULE[g.type])))
  const shown = (g: Group) => g.items.slice(0, more[g.type] ?? FIRST[g.type] ?? FIRST_DEFAULT)
  // 键盘 ↑↓ 走的选项：结果行，加上每组的“显示更多”（也是 option，listbox 里不放 button）
  type Opt = { it: Item } | { more: Group } | { set: SettingsHit }
  const sets = online && res ? searchSettings(live) : [] // 跟服务端结果一起出现，免得先跳出一组设置再被结果顶下去
  const flat: Opt[] = [...sets.map((set) => ({ set })), ...groups.flatMap((g) => [...shown(g).map((it) => ({ it })), ...(g.total > shown(g).length ? [{ more: g }] : [])])]
  const terms = res?.terms ?? []

  const pick = (it: Item) => {
    setRecent(remember(q))
    if (palette) { palSet(false); open(it, q); return }
    const opened = Object.fromEntries(groups.filter((g) => more[g.type]).map((g) => [g.type, shown(g).length]))
    sessionStorage.setItem(BACK_KEY, JSON.stringify({ q: live, y: scroller.current?.closest('.page')?.scrollTop || 0, more: opened }))
    open(it, q)
  }
  // 每次多显示 20 条（S07）：首查已多带回的几条先用上，不够再按 offset 补齐
  const showMore = async (g: Group) => {
    const n = seq.current
    const key = `${n}:${g.type}`
    if (pendingPages.current.has(key)) return
    const next = Math.min(g.total, shown(g).length + MORE_PAGE)
    setMoreErr((m) => ({ ...m, [g.type]: false }))
    if (g.items.length < next) {
      pendingPages.current.add(key)
      try {
        const r = await c.request<Result>('search', { query: live, types: [g.type], limit: Math.min(MAX_PAGE, next - g.items.length), offset: g.items.length })
        if (n !== seq.current) return
        const add = r.groups[0]?.items ?? []
        setRes((cur) => cur && { ...cur, groups: cur.groups.map((x) => (x.type === g.type ? { ...x, items: [...x.items, ...add] } : x)) })
      } catch { if (n === seq.current) setMoreErr((m) => ({ ...m, [g.type]: true })); return }
      finally { pendingPages.current.delete(key) }
    }
    setMore((m) => ({ ...m, [g.type]: next }))
  }
  const pickSet = (h: SettingsHit) => { setRecent(remember(q)); if (palette) palSet(false); else sessionStorage.setItem(BACK_KEY, JSON.stringify({ q: live, y: 0, more: {} })); openSetting(h) }
  const choose = (o: Opt) => ('it' in o ? pick(o.it) : 'set' in o ? pickSet(o.set) : showMore(o.more))

  // 整页搜索输入时 App 不处理 Esc，等同点取消。面板的 Esc 由浮层栈处理。
  const onKey = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return
    if (e.key === 'Escape' && !palette) { e.preventDefault(); close() }
    else if (e.key === 'ArrowDown') { e.preventDefault(); if (flat.length) setActive((i) => (i + 1) % flat.length) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); if (flat.length) setActive((i) => (i <= 0 ? flat.length - 1 : i - 1)) }
    else if (e.key === 'Enter') { e.preventDefault(); if (active >= 0 && flat[active]) choose(flat[active]); else { setRecent(remember(q)); run(q) } }
  }
  useEffect(() => { if (active >= 0) document.getElementById('as-opt-' + active)?.scrollIntoView({ block: 'nearest' }) }, [active])
  // 选中只有一处：指针真的动了才把选中挪过去。键盘把列表滚动时指针下换了一行，浏览器也会补发 mousemove（坐标不变），不能因此把键盘选中抢走
  const ptr = useRef('')
  const hover = (idx: number) => (e: React.MouseEvent) => { const at = e.clientX + ',' + e.clientY; if (at === ptr.current) return; ptr.current = at; setActive(idx) }

  const total = groups.reduce((n, g) => n + g.total, sets.length)
  const qShort = live.length > 20 ? live.slice(0, 20) + '…' : live
  let k = -1

  return (
    <div className="as-page" ref={scroller} aria-label={t('搜索')}>
      <div className="as-bar">
        <div className="as-field">
          <Icon name="search" size={20} />
          <input ref={input} autoFocus={!palette} value={q} maxLength={MAX_LEN} placeholder={t('搜索')} aria-label={t('搜索')} className="t-body"
            role="combobox" aria-expanded={flat.length > 0} aria-controls={flat.length ? 'as-list' : undefined} aria-autocomplete="list"
            aria-activedescendant={active >= 0 && flat[active] ? 'as-opt-' + active : undefined}
            onChange={(e) => setQ(e.target.value.slice(0, MAX_LEN))} onKeyDown={onKey}
            onCompositionStart={() => { composing.current = true }}
            onCompositionEnd={(e) => { composing.current = false; setQ((e.target as HTMLInputElement).value.slice(0, MAX_LEN)); setCompTick((x) => x + 1) }} />
          {state === 'loading' && live && <span className="spin sm" aria-hidden />}
          {q && <button className="as-clear" aria-label={t('清除@@input')} title={t('清除@@input')} onClick={() => { setQ(''); input.current?.focus() }}><Icon name="close" size={14} /></button>}
        </div>
        {palette ? <kbd className="as-esc" aria-hidden="true">esc</kbd> : <button className="as-cancel t-body" onClick={close}>{t('取消')}</button>}
      </div>
      <div className="sr-only" aria-live="polite">{res && live && state === 'idle' ? (total === 1 ? t('{0} 条结果@@one', total) : t('{0} 条结果', total)) : ''}</div>
      <div className="as-scroll">

      {!live && recent.length > 0 && (
        <section className="as-group">
          <div className="as-head"><h2 className="t-section grow">{t('最近搜索')}</h2>
            <button className="as-link t-caption" onClick={() => { saveRecent([]); setRecent([]) }}>{t('清除@@all')}</button></div>
          {recent.map((r) => (
            <div key={r} className="as-recent">
              <button className="as-recent-q" onClick={() => { setRecent(remember(r)); if (r === q) run(r); else { now.current = true; setQ(r) } }}>
                <Icon name="history" size={18} /><span className="t-body grow ellipsis">{r}</span>
              </button>
              <button className="icon-btn" aria-label={t('删除这条')} title={t('删除这条')} onClick={() => { const a = recent.filter((x) => x !== r); saveRecent(a); setRecent(a) }}><Icon name="close" size={14} /></button>
            </div>
          ))}
        </section>
      )}

      {live && !online && <p className="t-body as-state">{t('连上之后才能搜索。')}</p>}
      {live && online && state === 'error' && <p className="t-body as-state">{t('没搜出来')} · <button className="as-link" onClick={() => run(q)}>{t('重试')}</button></p>}
      {live && online && state === 'loading' && !res && <div className="as-skel" aria-hidden><i className="skel" /><i className="skel" style={{ width: '70%' }} /><i className="skel" style={{ width: '50%' }} /></div>}
      {live && online && state !== 'error' && res && groups.length === 0 && sets.length === 0 && state === 'idle' && (
        <div className="as-state"><p className="t-card-title">{t('没有找到「{0}」', qShort)}</p></div>
      )}

      {live && online && state !== 'error' && (groups.length > 0 || sets.length > 0) && (
        <div id="as-list" role="listbox" aria-label={t('搜索结果')}>
          {sets.length > 0 && (
            <section className="as-group" role="group" aria-label={t('设置')}>
              <h2 className="t-section">{t('设置')}</h2>
              {sets.map((h) => {
                k += 1; const idx = k
                return (
                  <div key={'set-' + h.key} id={'as-opt-' + idx} role="option" aria-selected={idx === active} className="as-row" tabIndex={-1}
                    onMouseMove={hover(idx)} onClick={() => pickSet(h)}>
                    <span className="as-ic"><Icon name={h.icon} size={20} /></span>
                    <span className="as-txt">
                      <span className="t-body as-a ellipsis"><Highlight text={h.label} terms={[live.toLowerCase()]} /></span>
                      {h.word && h.word !== h.label && <span className="t-caption as-b ellipsis"><Highlight text={h.word} terms={[live.toLowerCase()]} /></span>}
                    </span>
                  </div>
                )
              })}
            </section>
          )}
          {groups.map((g) => {
            const meta = GROUPS[g.type]
            const items = shown(g)
            const left = g.total - items.length
            return (
              <section key={g.type} className="as-group" role="group" aria-label={meta.label}>
                <h2 className="t-section">{meta.label}</h2>
                {items.map((it) => {
                  k += 1; const idx = k
                  const l = lines(it)
                  return (
                    <Fragment key={it.type + it.id}>
                      <div id={'as-opt-' + idx} role="option" aria-selected={idx === active} className="as-row" tabIndex={-1}
                        onMouseMove={hover(idx)} onClick={() => pick(it)}>
                        <span className="as-ic">{it.type === 'artifact' ? <FileBadge ext={it.ext || ''} size={20} /> : <Icon name={meta.icon} size={20} />}</span>
                        <span className="as-txt">
                          <span className={`t-body as-a ${l.clamp ? 'clamp2' : 'ellipsis'}`}><Highlight text={l.clamp ? focusSearchSnippet(l.a, terms) : l.a} terms={terms} /></span>
                          {l.b && l.a !== l.b && <span className="t-caption as-b ellipsis">{l.hb ? <Highlight text={l.b} terms={terms} /> : l.b}</span>}
                        </span>
                      </div>
                    </Fragment>
                  )
                })}
                {left > 0 && (() => {
                  k += 1; const idx = k
                  return moreErr[g.type]
                    ? <div id={'as-opt-' + idx} role="option" aria-selected={idx === active} tabIndex={-1} className="as-link t-caption as-more"
                      onMouseMove={hover(idx)} onClick={() => showMore(g)}>{t('没搜出来')} · {t('重试')}</div>
                    : <div id={'as-opt-' + idx} role="option" aria-selected={idx === active} tabIndex={-1} className="as-link t-caption as-more"
                      onMouseMove={hover(idx)} onClick={() => showMore(g)}>{t('显示更多（还有 {0} 条）', left > 99 ? '99+' : left)}</div>
                })()}
              </section>
            )
          })}
        </div>
      )}
      </div>
    </div>
  )
}
