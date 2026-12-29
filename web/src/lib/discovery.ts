// 主动出口（FAMILIAR-主动性设计 §3、§7；CONTRACT「主动出口卡」「「主动发现」窗口（端）」）：主聊天 proactive_card 卡和目标页「主动发现」三栏共用的条目、按钮动作，
// 以及窗口里并进来的点子（ideas.list）→ 建议。
// 「不要」先藏起来，提示条关掉才提交（5 秒内可撤销，同 lib/ideaDismiss）。
import { useSyncExternalStore } from 'react'
import { toast } from '../components/ui'
import { t as tr } from './i18n'
import type { Idea, MsgLabel, Presentation } from './types'
import { newRunRequestId } from './inspiration'
import { legacyItemMenu, resolveMenu, type CardMenuItem } from './cardMenu'
import { displaySource, displayTitle } from './labelText'
import { familiarName, goalText } from './goalLoop'

export type Exit = 'done' | 'one_step' | 'suggest'
export type ButtonAction = 'open' | 'confirm' | 'go' | 'undo' | 'fix' | 'ack' | 'wrong' | 'renew' | 'retry'
/** proactive.discover.list / proactive_card 的条目（Core proactive_exits） */
export type ExitItem = {
  item_id: string; exit: Exit | 'notice'; seen: string; did: string; button: { label: string; action: ButtonAction }; dismiss?: { label: string } | null
  why?: string; topic?: string; kind?: string; timely?: boolean; status: 'new' | 'acted' | 'declined' | 'undone' | 'expired' | string
  file?: any; artifact_id?: string | null; goal_id?: string | null; job_id?: string | null; created_at?: number; acted_at?: number | null
  card_revision?: number; active_attempt_id?: string | null
  /** 这一版可见的执行快照（Core 出卡 / review 时冻结）；没有 = 历史卡，先 proactive.card.review 再给确认 */
  action_snapshot?: ActionSnapshot | null
  /** 确认之后这件事做到哪了（Core 写好的一行字：排队中 / 在做 / 办成了 / 没办成：原因） */
  progress?: { state: 'queued' | 'running' | 'done' | 'failed' | 'closed'; note?: string | null; label: string } | null
  /** 他没点卡、在这条旁聊里自己办这件事（Core 挂上的）：卡上能跳过去 */
  side_session_id?: string | null
  /** 他当时在聊天里回的那句（没回、只点了按钮的为空） */
  said?: string | null
  /** 「这类事以后不用管」：旧版 Core 给的卡上那个选项（deprecated，新 Core 改在 menu 里；只在旧 Core 没给 menu 时用它出菜单项，端上不再画按钮），
   *  muted = 他点过、现在还生效（在设置里恢复了就是 false） */
  mute?: { label: string } | null
  muted?: boolean
  /** Core 已记的那一类名（事件 proactive.card.updated 带；muted 为真且有名才有） */
  muted_kind?: string
  /** Core 声明的「…」菜单（lib/cardMenu.parseMenu）；没有这个字段 = 旧 Core */
  menu?: unknown
}

export type ActionSnapshot = { action: string; instruction: string; button_label: string; seen: string; did: string; topic?: string }
const EXECUTE_ACTIONS: ReadonlySet<string> = new Set(['confirm', 'go'])
/** 会替他去办事的按钮（confirm / go）：只走版本化认领 */
export const isExecute = (action: string): boolean => EXECUTE_ACTIONS.has(action)
/** 这一版能执行：Core 给了正数版本和快照 */
export const executable = (it: Pick<ExitItem, 'card_revision' | 'action_snapshot'>): boolean =>
  typeof it.card_revision === 'number' && it.card_revision >= 1 && !!it.action_snapshot
/** 还没处理的执行卡却没有可执行版本（版本 0 的历史卡）：展开时先 proactive.card.review，按返回的这一版再给确认 */
export const needsReview = (it: ExitItem): boolean => it.status === 'new' && isExecute(it.button.action) && !executable(it)
/** proactive.card.review：Core 只对还没处理的历史卡建第 1 版，回最新条目 */
export const reviewCard = (c: Pick<Requester, 'request'>, itemId: string) =>
  c.request<{ item: ExitItem; reviewed: boolean }>('proactive.card.review', { item_id: itemId })

/** Core 推来的 proactive.card.updated（{item_id, status}）落到卡上：这一项状态变了才变，别的原样。卡怎么收起只听它（菜单里点「不再提醒」也是），不做本地先收起 */
export type CardEvent = { item_id?: string; status?: string; muted?: boolean; muted_kind?: string }
export const applyCardEvent = (items: ExitItem[], ev: CardEvent | null | undefined): ExitItem[] => {
  if (!ev?.item_id || !ev.status) return items
  const muted = ev.muted === true, kind = muted ? ev.muted_kind : undefined
  const hit = (i: ExitItem) => i.item_id === ev.item_id && (i.status !== ev.status || !!i.muted !== muted || i.muted_kind !== kind)
  return items.some(hit) ? items.map((i) => (hit(i) ? { ...i, status: ev.status!, muted, muted_kind: kind } : i)) : items
}

/** 处理过的卡收成一行时的状态字：确认过的跟着这件事走，其余按状态 */
const STATUS_NOTE: Record<string, string> = { acted: tr('已处理'), declined: tr('你说了不要'), undone: tr('已撤销'), expired: tr('已过期') }
export const itemNote = (it: ExitItem): string => {
  if (it.progress?.label) return it.progress.label
  if (it.status === 'declined' && it.muted) {
    const kind = displayTitle(it.muted_kind)
    return kind ? tr('不再提醒「{0}」这类了', kind) : tr('不再提醒这类了')
  }
  return STATUS_NOTE[it.status] ?? ''
}
/** 处理过的项点开后补一句当时怎么定的；没定过（过期、在别处办成）返回空 */
export function choiceLine(it: Pick<ExitItem, 'status' | 'said' | 'button' | 'dismiss' | 'mute' | 'muted'>): string {
  const said = (it.said || '').trim()
  if (said && (it.status === 'acted' || it.status === 'declined')) return tr('你回了：{0}', said)
  if (it.status === 'acted' || it.status === 'undone') return tr('你点了「{0}」', it.button.label)
  if (it.status === 'declined') { const l = (it.muted && it.mute?.label) || it.dismiss?.label; return l ? tr('你点了「{0}」', l) : '' } // 卡上没有这个按钮（文字只来自模型）就不编一句
  return ''
}
/** 确认过但没办成：按钮还在，再点一次就再做一次 */
export const canRetry = (it: ExitItem): boolean =>
  it.status === 'acted' && it.progress?.state === 'failed' && isExecute(it.button.action) && !!it.active_attempt_id && executable(it)
/** 这件事在哪条旁聊里办：收成一行的卡上给一个「去旁聊看看」 */
export const sideChat = (it: ExitItem): string | null => (it.status !== 'new' && it.side_session_id) || null
export type ActResult = { accepted?: boolean; reason?: string; item?: ExitItem; file?: any; open?: string; session_id?: string | null }

/** 窗口里的一行：主动条目原样，点子换成同一形状（from 决定按钮发给谁） */
export type Row = {
  key: string; from: 'card' | 'idea'; id: string; exit: Exit; seen: string; did: string
  topic?: string; kind?: string
  claim?: { card_revision: number; retry_of?: string }
  /** 历史卡（没有可执行版本）：先 proactive.card.review、按新版本渲染后才给确认 */
  review?: boolean
  button: { label: string; action: ButtonAction | 'view' }; dismiss: string; menu: CardMenuItem[]; why: string; goal_title?: string; file?: any; artifact_id?: string | null; created_at: number
}
export type Rows = Record<Exit, Row[]>

export const EXITS: Exit[] = ['done', 'one_step', 'suggest']
export const DISCOVERY_EVENTS = ['proactive.card.updated', 'ideas.updated', 'artifacts.updated']

export function cardRow(it: ExitItem): Row {
  const retry = canRetry(it)
  // 旧版任务提议创建和修改共用「按这个建」。仅纠正待确认卡的显示，保留原始执行快照和历史回执。
  const legacyUpdate = it.status === 'new' && it.button.action === 'confirm' && it.button.label === '按这个建'
    && (it.kind === 'staged_effect' || /^\s*(?:muted:\s*)?staged sip_/.test(it.topic ?? ''))
    && /^(?:改|调整)定时任务/.test(it.seen?.trim() || '')
  // 执行按钮只在这一版可执行时带认领身份；重试必须引用上次失败的尝试，没有就不能重试
  const claim = isExecute(it.button.action) && executable(it) && ((it.status === 'new' && !it.active_attempt_id) || retry)
    ? { card_revision: it.card_revision!, ...(retry ? { retry_of: it.active_attempt_id! } : {}) } : undefined
  return {
    key: 'card:' + it.item_id, from: 'card', id: it.item_id, claim, review: needsReview(it), exit: it.exit === 'notice' ? 'done' : it.exit,
    seen: it.seen, did: it.did, topic: it.topic, kind: it.kind,
    button: legacyUpdate ? { ...it.button, label: tr('确认修改') } : it.button,
    dismiss: legacyUpdate && it.dismiss?.label === '先不建' ? tr('暂不') : it.dismiss?.label || '',
    why: it.why || '', file: it.file, artifact_id: it.artifact_id, created_at: it.created_at || 0,
    menu: resolveMenu(it.menu, () => legacyItemMenu(it)),
  }
}

export const fromCard = (it: ExitItem): Row | null => it.exit === 'notice' || it.status !== 'new' ? null : cardRow(it)

const SOURCE: Record<string, string> = { chat: tr('来自：聊天'), goal: tr('来自：目标'), feed: tr('来自：动态'), web: tr('来自：网页') }
/** 点子 → 建议：看到了什么 = 灰字依据，建议什么 = 标题；做完的不列，在做的按钮换成「查看进度」进详情 */
export function fromIdea(i: Idea): Row | null {
  if (i.build_status === 'complete') return null
  const src = i.labels?.source
  return {
    key: 'idea:' + i.idea_id, from: 'idea', id: i.idea_id, exit: 'suggest', seen: i.summary || '', did: i.title,
    button: { label: '', action: i.build_status === 'in_progress' ? 'view' : 'go' }, // 点子没有模型写的按钮字：不显示按钮；开始 / 看进度在点子详情页里
    dismiss: '', menu: [], why: src && SOURCE[src] ? SOURCE[src] : '', created_at: 0,
  }
}

/** 两个来源合成三栏（主动条目 + 点子），去掉撤销期内藏起来的。三栏都空 → null（整组不出现） */
export function mergeRows(cards: ExitItem[] | null | undefined, ideas: Idea[] | null | undefined, hidden: ReadonlySet<string>): Rows | null {
  const fresh = (cards ?? []).map(fromCard).filter((x): x is Row => !!x) // 接过来的目标交出的最后一步也列进「差一步的」（用户 11-27）
  const sug = (ideas ?? []).map(fromIdea).filter((x): x is Row => !!x)
  const out: Rows = { done: [], one_step: [], suggest: [] }
  for (const r of [...fresh].sort((a, b) => b.created_at - a.created_at)) out[r.exit].push(r)
  out.suggest.push(...sug)
  for (const e of EXITS) out[e] = out[e].filter((r) => !hidden.has(r.key))
  return EXITS.some((e) => out[e].length) ? out : null
}

/** 次要行：来源 · 目标 */
export const rowMeta = (r: Pick<Row, 'why' | 'goal_title'>) =>
  [r.why, r.goal_title && !r.why.includes(r.goal_title) ? tr('目标：{0}', r.goal_title) : ''].filter(Boolean).join(' · ')

// Core 的 loop.projects.told.did 随历史卡保存。交出最后一步时同一字段会换成具体操作。
const handoffIntro = new Set([
  '发现了，闲着时在我自己的工作区接着做，做到只差最后一步交给你',
  "Found it; I'll continue in my own workspace when idle and stop one step short of done",
])

export const discoveryTitle = (s?: string | null) => familiarName(displayTitle(s))

/** 旧接手卡的标题可能在 40 字以内就被截短。只从同一任务的原题补全。 */
function cardTitle(raw: string | undefined, handoff?: string, result?: string) {
  const topic = discoveryTitle(raw)
  const evidence = handoff || result || ''
  if (!topic) return evidence
  const clipped = Array.from(raw || '').length === 40
  if (!handoff && !clipped && !topic.endsWith('…')) return topic
  const prefix = topic.replace(/…$/, '').trimEnd()
  if (prefix && evidence.startsWith(prefix)) return evidence
  return clipped && !topic.endsWith('…') ? clipTitle(topic, 39) : topic
}

/** 聊天卡、已处理记录和发现列表共用。只整理显示字段，不改执行快照、按钮动作或回执。 */
export function discoveryCopy(r: Pick<Row, 'seen' | 'did' | 'why' | 'topic' | 'kind' | 'goal_title'>) {
  let seen = discoveryTitle(r.seen)
  let did = discoveryTitle(r.did)
  if (r.kind === 'handoff_goal' && handoffIntro.has(did)) did = ''
  if (r.kind === 'staged_effect' || /^\s*(?:muted:\s*)?staged sip_/.test(r.topic ?? '')) {
    seen = seen.replace(/「（这个任务）」$/, '')
    // 仅去掉 Core 附加的同意分级说明。频率、结束条件和实际影响仍需在确认前展示。
    did = did.split('\n').filter(line => !/^为什么先问：(?:这一轮没有你的话作依据，先不|你说的是要方案（|这句是你在转述别人的话（|没看出你要)/.test(line))
      .map(line => line.replace(/^(?:什么时候|为什么先问)：/, '')).join('\n').trim()
  }
  if (r.kind === 'goal_loop_proposal') seen = tr('持续推进')
  if (r.kind === 'agents_proposal') seen = seen.replace('（我每次开口前都会读的做事规矩）', '').replace(' (the working rules I read before every reply)', '')
  const zh = seen.match(/^你在\s*(.+?)\s*里做到一半的「(.+)」$/)
    ?? seen.match(/^从\s*(.+?)\s*里发现的「(.+)」做到只差最后一步$/)
  const en = seen.match(/^“(.+)”, left half done in (.+)$/)
  const handoff = zh?.[2] || en?.[1]
  const result = did.match(/^[「『"“](.+?)[」』"”]\s*[:：]\s*/)
  let title = cardTitle(r.topic, handoff, result?.[1]) || seen
  let why = familiarName(displaySource(r.why))
  if (handoff && handoff === title) {
    seen = ''
    title = goalText(title)
    if (!why) why = tr('从 {0} 发现', zh?.[1] || en?.[2])
  }
  if (title && (!seen || seen === title)) {
    const intro = did.match(/^你在\s*(.+?)\s*里做到一半的那件事(?:\s*[—，,：:。]+\s*|$)/)
    if (intro && (!zh || intro[1] === zh[1])) {
      did = did.slice(intro[0].length)
      if (!why) why = tr('从 {0} 发现', intro[1])
    }
  }
  let quote = ''
  const titled = result && result[1] === title
  if (titled) did = did.slice(result[0].length)
  const query = did.match(/^我查了\s*[「『“"]?(.+?)[」』”"]?(?=[：:，,。；;！!\n]|$)/)
  const repeated = query && query[1] === title
  if (repeated) did = did.slice(query[0].length).replace(/^[：:，,。；;！!\s]+/, '')
  if (titled || repeated) {
    if (seen && seen !== title && seen !== did) { quote = seen; seen = '' }
  }
  if (!title) {
    const [first, ...rest] = did.split('\n')
    title = first
    did = rest.join('\n')
  }
  const body = [...new Set([seen, did].filter(line => line && line !== title))].join('\n')
  const source = rowMeta({ why, goal_title: discoveryTitle(r.goal_title) })
  const origin = source.replace(/^(来自：|From: )/, '')
  return { title, body, source: [title, seen, did, quote].includes(origin) ? '' : source, ...(quote ? { quote } : {}) }
}

/** proactive_card 的 data.items；多项时卡头一句 */
export const cardItems = (d: any): ExitItem[] => (Array.isArray(d?.items) ? d.items.filter((x: any) => x && x.item_id && x.button) : [])
export function cardHeading(items: ExitItem[], hidden: ReadonlySet<string>) {
  const active = items.filter(it => !hidden.has('card:' + it.item_id))
  const waiting = active.filter(it => it.status === 'new' && !it.progress && isExecute(it.button.action)).length
  if (waiting && waiting < items.length) return `${tr('共 {0} 条', items.length)} · ${tr('待确认')} ${waiting}`
  const completed = active.length === items.length && items.every(it =>
    (it.status === 'new' || it.status === 'acted') && (it.progress
      ? it.progress.state === 'done' || it.progress.state === 'closed'
      : it.exit === 'done' && !isExecute(it.button.action)))
  const label = waiting ? tr('待确认') : completed ? tr('已完成') : tr('主动发现')
  return `${label} · ${tr('{0} 条', items.length)}`
}

/** 只有能显示的单项主动卡接管原标签。目标最后一步仍保留上级目标名和整条跳转链。 */
export function discoveryMessage(ps: Presentation[], label: MsgLabel | null | undefined, disabled: boolean) {
  const items = ps.flatMap(p => p.kind === 'proactive_card' ? cardItems(p.data) : [])
  const hasCard = items.length > 0
  const item = items.length === 1 ? items[0] : null
  if (disabled || !item || !label || !(label.kind === 'proactive' || (label.kind === 'goal' && item.kind === 'last_step'))) {
    return { hasCard, label, cardLabel: null }
  }
  const cardTitle = label.kind === 'goal' ? discoveryCopy(cardRow(item)).title : ''
  const title = cardTitle && discoveryTitle(label.title) !== cardTitle ? discoveryTitle(label.title) : undefined
  return { hasCard, label: { ...label, title, status: undefined, tone: undefined, from: undefined }, cardLabel: label }
}

/** 来源可能只在历史标签里，或者比卡片多一个「来自」前缀。 */
export function chatCardCopy(row: Row, label: MsgLabel | null) {
  const copy = discoveryCopy(row)
  const title = copy.title || discoveryTitle(label?.title)
  const shown = new Set([title, discoveryTitle(label?.title), ...copy.body.split('\n')])
  const sources = [copy.quote || '', copy.source, familiarName(displaySource(label?.from))].filter(line => {
    const origin = line.replace(/^(?:来自：|From:)\s*/, '')
    if (!origin || shown.has(origin)) return false
    shown.add(origin)
    return true
  })
  return { title, body: copy.body, sources }
}

/** fix 按钮回的 open → 设置里的哪一页 */
export const FIX_PAGE: Record<string, string> = { 'settings.models': 'model', 'settings.permissions': 'permissions', 'settings.data_sources': 'connectors' }

/** 〔打开〕要进哪份产物：卡上自带的就够（file.artifact_id / artifact_id），不用等 Core 回话——点下去先开，记「已处理」是后台的事；
 *  卡上没有产物（旧数据）才等 Core 回的 file。主按钮不是「打开」返回 null */
export function openTarget(r: Pick<Row, 'button' | 'file' | 'artifact_id'>): { id: string; title?: string; ext?: string } | null {
  if (r.button.action !== 'open') return null
  const id = r.file?.artifact_id || r.artifact_id
  return id ? { id, title: r.file?.title, ext: r.file?.ext } : null
}

/** 做完的卡带着产物时，标题点了就打开它（模型没写按钮字、卡上没有〔打开〕时，这是唯一的入口）；不是做完的、没有产物返回 null */
export function titleOpenTarget(it: Pick<ExitItem, 'exit' | 'file' | 'artifact_id'>): { id: string; title?: string; ext?: string } | null {
  if (it.exit !== 'done') return null
  const id = it.file?.artifact_id || it.artifact_id
  return id ? { id, title: it.file?.title, ext: it.file?.ext } : null
}

export type Requester = { session?: { owner_id: string }; request: <T = any>(m: string, p?: any) => Promise<T> }
/** 一行的主按钮 / 「不要」发给对应的接口（主动条目 proactive.card.act、点子 ideas.*），统一回 {file?, session_id?, open?} */
export async function actRow(c: Requester, r: Pick<Row, 'from' | 'id' | 'button' | 'claim'>, primary: boolean): Promise<ActResult> {
  if (r.from === 'card') {
    const action = primary ? r.button.action : 'no'
    const params = { item_id: r.id, action }
    if (!isExecute(action)) return c.request('proactive.card.act', params)
    // 执行动作绝不发不带版本的请求（Core 已不接受）：没有可执行版本时由界面先 review
    if (!r.claim) throw Object.assign(new Error(tr('请先查看这张卡的最新内容再确认')), { code: 'needs_review' })
    // 未收到回执的点击在同一标签页重发时复用幂等键，包括页面刷新之后。
    const key = 'pam.card.request.' + JSON.stringify([c.session?.owner_id, r.id, r.claim.card_revision, action, r.claim.retry_of])
    const request_id = sessionStorage.getItem(key) ?? newRunRequestId()
    sessionStorage.setItem(key, request_id)
    const res = await c.request<ActResult>('proactive.card.act', { ...params, ...r.claim, request_id })
    if (sessionStorage.getItem(key) === request_id) sessionStorage.removeItem(key)
    return res
  }
  if (primary) return c.request('ideas.execute', { idea_id: r.id })
  await c.request('ideas.feedback', { idea_id: r.id, kind: 'dismiss' })
  return {}
}

// ---- 「不要」的撤销计时：提示条悬停 / 窗口不在前台时暂停，关掉才提交
const UNDO_MS = 5000
let pending: ReadonlySet<string> = new Set()
const subs = new Set<() => void>()
const set = (f: (s: Set<string>) => void) => { const n = new Set(pending); f(n); pending = n; subs.forEach((s) => s()) }
export const __pendingForTest = () => pending // 单测读撤销期 / 收起中的集合
export const usePendingDiscovery = () => useSyncExternalStore((s) => { subs.add(s); return () => { subs.delete(s) } }, () => pending, () => pending)

/** 提示条里的标题：超过 16 个字截断并加省略号，免得把词截在半截还像是原文 */
export function clipTitle(s: string, max = 16) {
  const chars = Array.from(s.trim())
  if (chars.length <= max) return chars.join('')
  const head = chars.slice(0, max - 1).join('')
  const whole = /[A-Za-z0-9_./-]/.test(chars[max - 1]) ? head.replace(/[A-Za-z0-9_./-]+$/, '') : head
  return (whole.trimEnd() || head).replace(/[，、：:；;。/]+$/, '') + '…'
}

/** onDone 拿到 Core 的回执：卡面按回执里的 item 画（别的设备可能已经点了「去办」），不本地假设成 declined（S31-F1） */
export function dismissLater(c: Requester, r: Pick<Row, 'key' | 'from' | 'id' | 'button' | 'did' | 'seen' | 'kind' | 'topic'>, onDone?: (res: ActResult) => void) {
  if (pending.has(r.key)) return
  set((s) => s.add(r.key))
  toast(tr('好，「{0}」我收起来了', clipTitle(discoveryCopy({ ...r, why: '' }).title)), {
    ms: UNDO_MS,
    action: { label: tr('撤销'), run: () => set((s) => s.delete(r.key)) },
    onClose: (acted) => {
      if (acted) return
      actRow(c, r, false)
        .then((res) => onDone?.(res))
        .catch(() => toast(tr('没能收起来，稍后再试'), { tone: 'bad' }))
        .finally(() => set((s) => s.delete(r.key)))
    },
  })
}
