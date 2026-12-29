// 聊天状态：把 delta.* 事件归并成按会话的消息列表；跨页面常驻（切页不丢流式状态）
import { CoreError, type CoreClient } from './client'
import type { Attachment } from './attach'
import { mergeCard, type PhoneCardData } from './phoneCard'
import { bootGet, bootSet } from './bootCache'
import { t as tr } from './i18n'
import type { Approval, EventFrame, Message as BaseMessage, MessageSender, Presentation, Reaction, ReactionSummary, ReactionTone } from './types'
import { summaryOf } from './reactions'
import { live, runningTool, settle, stepStarted, stopTools } from './toolStep'
import { paidAskOf, sourceOf, turnErrorRestore, type PaidAsk } from './modelSource'
import { epochMs } from './approvalAnchor'
import type { Reasoning, TurnStatus } from './trace'
import type { BusySend } from './steer'
import { StreamV2State, type StreamIdentity, type StreamFrame, type StreamSnapshot } from './streamV2'
import { FIRST_SCREEN_EVENTS, FIRST_SCREEN_EXPIRED, firstScreenExpired } from './firstScreen'
import { invalidateFirstScreenCache } from './core'
import { cleanTurnFailure, isTransportNoise, transportDisconnectText } from './errors'

export type Message = BaseMessage & { stopped?: boolean; reply_to_message_id?: string; turn_id?: string }

/** 新帧和历史按输入 ID 归属。只有没有轮次信息的旧消息才按相邻用户行判断。 */
function turnReplies(messages: Message[], input?: string) {
  let previous: string | undefined
  return messages.filter(m => {
    if (m.role === 'user') previous = m.message_id
    if (m.role !== 'assistant') return false
    const owner = m.reply_to_message_id || (typeof m.reply_to === 'string' && m.reply_to) || m.turn_id
    return !input || (owner || previous) === input
  })
}

/** 会话忙时气泡下的说明（chat-messages §4 E27）：这一轮还在回复时不给“重发”，回复结束后换成“没发出去 · 重发” */
export const busyText = () => tr('上一条还在回复，等它说完再发')
/** 排队列表的一条（T-019，CONTRACT chat.queue.list）：回复进行中发的话，轮到前在输入框上方；local = 还没收到 ack，error = 没进排队 */
export interface QueueItem {
  message_id: string; text: string; delivery?: 'queue' | 'steer'; attachments?: Attachment[]; local?: boolean; error?: string
  quote?: Message['quote']; inspiration_ids?: string[]; cmid?: string; first_screen_id?: string
  annual_report_trigger?: boolean; no_resend?: boolean
  sender?: MessageSender
  /** 本地乐观气泡被排队事件认领后留下的稳定 key：出队挪回聊天时沿用，不重挂载 */
  key?: string
}
/** 服务端 sender 白名单复制：只认 participant 的 role / participant_id / display_name，多余字段与坏形状一律丢掉 */
function senderOf(raw: unknown): MessageSender | undefined {
  if (!raw || typeof raw !== 'object') return undefined
  const s = raw as Record<string, unknown>
  if (s.role !== 'participant') return undefined
  if (typeof s.participant_id !== 'string' || !s.participant_id) return undefined
  if (typeof s.display_name !== 'string' || !s.display_name.trim()) return undefined
  return { role: 'participant', participant_id: s.participant_id, display_name: s.display_name }
}
/** 去掉对象上原样的 sender，之后只由 senderOf 的白名单结果补回 */
function withoutSender<T extends object>(value: T): Omit<T, 'sender'> {
  const copy = { ...value } as Record<string, unknown>
  delete copy.sender
  return copy as Omit<T, 'sender'>
}
/** 发送失败按错误码给固定文案（chat-composer §2.18；措辞按 chat-messages §4），除 text_too_long 外不显示 Core 原文。气泡下由页面接“ · 重发” */
export function sendError(e: unknown, main = false): string {
  const code = (e as CoreError)?.code
  const raw = (e as CoreError)?.raw
  if (firstScreenExpired(code, raw)) return tr('这条首屏推荐已失效，请重新选择。')
  if (code === 'busy') return busyText()
  if (code === 'not_found' && !main) return tr('这个旁聊已经不在了') // 主聊天不说「旁聊」，落到默认「没发出去」
  if (code === 'text_too_long') return (e as CoreError).raw || tr('这条消息太长了，请把内容存成文件，用附件发送') // 唯一显示 Core 原话的一种：里面有实际字数和上限（CONTRACT chat.stream）
  if (code === 'timeout' || code === 'disconnected' || code === 'offline' || code === 'network' || isTransportNoise(e) || isTransportNoise(raw)) return transportDisconnectText('send')
  return tr('没发出去') // 断线 / 超时也是这句，后面的“重发”已经说明了怎么办
}

/** 重发也不会成功的错误码：气泡下只显示说明、不接“重发”，文字由输入框放回去让用户改（正文超长） */
export const canResend = (code: string | undefined) => code !== 'text_too_long' && code !== FIRST_SCREEN_EXPIRED

/** 未编辑的专用年报队列项只能留在主聊；participant 身份项明确禁止移到新旁聊；用户改成普通文本（Core 清除标记）后普通项才会出现移旁聊入口。 */
export const canMoveQueuedToSide = (it: Pick<QueueItem, 'annual_report_trigger' | 'sender'>): boolean =>
  !it.annual_report_trigger && it.sender?.role !== 'participant'

const FIRST_SCREEN_CACHE_EVENTS = new Set([...FIRST_SCREEN_EVENTS, '_connected'])

/** 一条用户消息的 client_message_id（CONTRACT chat.stream：[A-Za-z0-9_.:-]{8,128}），Core 直接拿它当 message_id */
export const newCmid = () => 'cm_' + (globalThis.crypto?.randomUUID?.() ?? `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 12)}`)

/** Core 的斜杠命令名单（core/src/pam/base/turn_context.py 的 SLASH）：只有名单内的 /xxx 走命令回执，其余按普通消息发 */
export const SLASH_COMMANDS = ['/status', '/compact', '/clear', '/usage', '/subagents', '/stop', '/latest', '/history', '/activity'] as const
export function isSlashCommand(text: string): boolean {
  const t = text.trim()
  if (!t.startsWith('/')) return false
  return (SLASH_COMMANDS as readonly string[]).includes(t.split(/\s+/, 1)[0].toLowerCase())
}
/** 斜杠命令回执可能等压缩 / 停轮，给一次长于默认 30s 的请求时限；新 Core 会立即回 running ack */
const SLASH_TIMEOUT_MS = 180_000

/** 重拉历史时留下的本地气泡：没发出去的（Core 那边没有这条才留，有了说明其实已进库、只是 ack 丢了） */
export const keepFailed = (local: Message[], history: Message[]) =>
  local.filter((m) => m.error && m.role === 'user' && m.message_id.startsWith('local_') && !history.some((x) => x.message_id === m.cmid))

export const MAIN = '__main__' // 主聊天在 Core 侧 session_id 未知前的占位键
/** 新旁聊草稿页（sidechat S-02，路由 #/chat?s=new）：还没有会话，第一条消息发出、ack 带回 session_id 后搬到真会话 */
export const DRAFT = 'new'
/** 发给 Core 的 session_id：主聊天占位键 / 草稿页都不是 Core 的会话 id，省略（undefined）时 Core 按主聊天处理；
 *  旁聊 / 群聊等真实会话 id 原样透传。 */
export const coreSessionId = (sid: string | null | undefined): string | undefined =>
  !sid || sid === MAIN || sid === DRAFT ? undefined : sid

/** 聊天页历史没拉到的次数，按会话记：前一个会话迟到的失败不算到现在打开的这个头上；草稿页没有历史，永远是 0 */
export type LoadErr = { sid: string; n: number }
export const loadErrAfter = (prev: LoadErr, sid: string, ok: boolean): LoadErr => (ok ? { sid, n: 0 } : { sid, n: prev.sid === sid ? prev.n + 1 : 1 })
export const loadErrHere = (e: LoadErr, sid: string) => (sid === DRAFT || e.sid !== sid ? 0 : e.n)

/** 聊天页「没加载出来」的原因（用户话，不出现内部词）：正在换线路重连 / 当前网络连不上你的 Familiar / 线上服务暂时没响应。
 *  state / fails 取自 ConnInfo（fails = 连续没连上的次数）；unreachableFails = CONN_UI.unreachableFails：连续失败到这个数才说「连不上」，之前都是「正在换线路」 */
export type LoadFailReason = 'switching' | 'no_network' | 'slow'
export const loadFailReason = (state: string, fails: number | undefined, unreachableFails: number): LoadFailReason =>
  state === 'connected' || state === 'local' ? 'slow' : (fails ?? 0) >= unreachableFails ? 'no_network' : 'switching'

/** 会话工作状态（A:chat-status S02）：Core 的 agent.status / hello_ok.status；客户端只渲染 */
export type Activity = 'idle' | 'working' | 'needs_approval'
/** stopNote：本会话里刚停下 / 撞到步数上限的一轮（只在本次会话内显示，不入库）；stopFailed：点停止没停下来 */
interface SessionState {
  messages: Message[]; streaming: boolean; loaded: boolean; hasMore: boolean
  activity: Activity; background: number; stopping?: boolean; stopFailed?: boolean
  note?: { kind: 'stopped' | 'max_steps' | 'failed'; after: string; reason?: string; detail?: string; paid_ask?: PaidAsk } | null
  /** 排队列表（T-019）：按要发的先后；不在 messages 里，轮到时 Core 发 message_start{dequeued} 再挪进去 */
  queue: QueueItem[]
  /** 清空对话（chat.clear）：分界点毫秒，null = 没清空过，undefined = 旧 Core（chat.history 不带这个键，不显示入口）；
   *  wide = 正在看清空前的消息（搜索点进来时往回翻），这时按 cleared:true 取历史 */
  clearedAt?: number | null; clearId?: string | null; wide?: boolean
  /** 这次清空能撤销到本机时钟的哪一刻（Core 给剩余毫秒 undo_left_ms，收到时加上本机现在） */
  undoUntil?: number
  /** delta.compaction_started 到 done 之间：状态行写「正在整理较早的对话…」（同 Android ChatState.compacting） */
  compacting?: boolean
  /** 后台运行的斜杠命令（目前只有 /compact）：完成事件到达前保持进行中状态，普通 turn_done 不得把它收掉 */
  pendingSlash?: { id: string; command: string } | null
}
/** chat.clear / chat.clear.undo 的返回和 chat.cleared 事件 */
export interface ClearResult { session_id: string; clear_id: string | null; cleared_at: number | null; kept?: string[]; undo_left_ms?: number; undone?: boolean }
const QUIET = new Set(['proactive', 'proactive_work', 'handoff', 'schedule', 'subagent', 'workflow', 'todo']) // 这些回合不亮状态（Core 不发 working）

/** web 能渲染的 presentation kind（Cards.tsx PresentationCard）。
 *  这份名单同时上报给 Core（client.register_capabilities.supported_presentations），少一个 = Core 以为 web 画不了这类卡。
 *  唯一准绳是 Core 的卡片登记表（core/src/pam/chat/cards.py 的 PRESENTATION_KINDS，store=presentations 的那几种）：
 *  core/tests/test_cards_registry.py::test_client_dispatch_covers_every_chat_presentation 会比对两边，别在这里手写漏项。 */
export const SUPPORTED_PRESENTATIONS = ['option', 'idea', 'file', 'letter', 'generic_list', 'external_link', 'browser_task', 'navigation', 'local_map', 'image', 'workflow_run', 'html_widget', 'image_picker', 'proactive_card', 'forget', 'module_switch']

const bootStores = new Set<ChatStore>()

/** 停掉所有聊天 store 的本机首屏缓存写回（退出登录 / 清理期间）：取消待写计时器，之后的 emit 也不再写回。 */
export function stopBootSaves() {
  for (const s of [...bootStores]) s.stop()
}

export class ChatStore {
  sessions = new Map<string, SessionState>()
  mainId: string | null = localStorage.getItem('pam.main_session')
  approvals: Approval[] = []
  private goneApprovals = new Set<string>() // 删掉的审批卡 id：之后迟到的事件 / 列表不再把它画回来
  botTitles = new Map<string, string>()
  /** 新旁聊 ack 带回的标题（sidechat S-03）：sessions.get 回来之前标题行先用它 */
  sideTitles = new Map<string, string>()
  private sawStart = new Set<string>() // 这一轮收到过助手 message_start 的会话；turn_done 时没收到的说明中途才打开，补拉历史（S-11）
  private streams = new StreamV2State()
  private streamRequests = new Map<string, string>()
  private streamPending = new Map<string, { requestId: string; frames: (StreamFrame & { request_id: string })[] }>()
  private turns = new Map<string, TurnStatus>() // turn.status：这一轮此刻在做什么（状态行），回合结束清
  private stopMarked = new Set<string>() // 停止时乐观收起、chat.cancel 还没回的消息；期间 message_done / turn_done 到了就不再还原
  /** 已收到持久 slash_note 的斜杠命令 id（有界）：完成事件先于 running 回执到达时不再把进行中状态点起来 */
  private settledSlashIds = new Set<string>()
  private draftStop = false // 草稿页第一条等 ack 时点了停止
  hasStatus = false // Core 发 agent.status（hello_ok 带 status）；旧 Core 退回按 delta 推断
  private waitNotes = new Map<string, string>() // agent.status.note：模型来源在排队（朋友的共享并发满）时状态行上的一句话
  private subs = new Set<() => void>()
  /** 删过的消息 id（msg-delete）：发送 / 重发时不再引用它们 */
  private deleted = new Set<string>()
  /** 每会话的活动 turn / 请求令牌集合：忙碌态、turn_done 结算和 agent.status idle 收口都由它派生 */
  private activeTurns = new Map<string, Set<string>>()
  /** message_id -> 所属 turn 令牌：turn_done 只结算属于自身 turn 的消息，绝不把兄弟流整体置空闲 */
  private msgTurn = new Map<string, string>()
  /** 会话 key -> (别名 -> 规范 turn 令牌)：Core 各端可能用 turn_id / user_message_id / reply_to 指同一轮 */
  private turnAlias = new Map<string, Map<string, string>>()
  /** 已删除的会话（sessions.updated deleted、chat.history 回 not_found）：会话 id 不复用，之后的迟到事件和渲染不再把它放回表里 */
  private gone = new Set<string>()
  /** 聊天页当前打开的会话（store.key 后的键）；重连时只重拉它、主聊天和还在回复的会话 */
  private active: string | null = null
  version = 0
  private loadSeq = new Map<string, number>()
  private revs = new Map<string, number>()
  private unsubscribe: () => void
  private unsubscribeStop?: () => void
  private bootStopped = false
  private bootGen = 0

  constructor(private c: CoreClient) {
    this.unsubscribe = c.on((e) => this.onEvent(e))
    if (typeof c.onStop === 'function') this.unsubscribeStop = c.onStop(() => this.cancelBootSave())
    bootStores.add(this)
    // 冷启动首屏（lib/bootCache）：连上之前先显示上次存的主聊天最近消息，loaded 仍是 false，连上后照常重拉覆盖
    const boot = bootGet(c.session?.owner_id, 'main')
    if (boot) this.sessions.set(MAIN, { ...this.get(MAIN), messages: boot })
    // 旧版本地赞踩（RU-M2）：一次性清掉，可重复执行
    try { for (const k of Object.keys(localStorage)) if (k.startsWith('pam.fb.')) localStorage.removeItem(k) } catch { /* 无痕模式 */ }
  }

  /** 取消还没触发的本机首屏缓存写回（停止 / 退出登录）：清掉计时器并作废当前代次，迟到的回调不得再写回。 */
  cancelBootSave() {
    this.bootGen++
    if (this.bootTimer) { clearTimeout(this.bootTimer); this.bootTimer = undefined }
  }

  /** 退出登录 / 连接销毁：退订事件并永久停止本机首屏缓存写回（清理期间旧账号内容绝不能再写回来）。 */
  stop() {
    this.bootStopped = true
    this.cancelBootSave()
    this.unsubscribe()
    this.unsubscribeStop?.()
    bootStores.delete(this)
  }

  subscribe = (fn: () => void) => { this.subs.add(fn); return () => { this.subs.delete(fn) } }
  private emit() { this.version++; this.subs.forEach((f) => f()); this.saveBoot() }

  private bootTimer: ReturnType<typeof setTimeout> | undefined
  private bootSaved: Message[] | null = null
  /** 主聊天拉到过、内容变了：2 s 内合并成一次写本机首屏缓存 */
  private saveBoot() {
    if (this.bootStopped) return
    const s = this.sessions.get(MAIN)
    if (!s?.loaded || s.messages === this.bootSaved || this.bootTimer) return
    const gen = ++this.bootGen
    this.bootTimer = setTimeout(() => {
      this.bootTimer = undefined
      if (this.bootStopped || gen !== this.bootGen) return
      const cur = this.sessions.get(MAIN)
      if (!cur?.loaded || this.c.info?.error === 'removed') return // 刚被移除：缓存已清，不再写回
      this.bootSaved = cur.messages
      bootSet(this.c.session?.owner_id, 'main', cur.messages)
    }, 2000)
  }

  key(sid: string | null | undefined) { return !sid || sid === this.mainId || sid === 'main' ? MAIN : sid } // Core 主聊天 id 固定 main

  get(sid: string | null | undefined): SessionState {
    const k = this.key(sid)
    let s = this.sessions.get(k)
    if (!s) { s = { messages: [], streaming: false, loaded: k === DRAFT, hasMore: k !== DRAFT, activity: 'idle', background: 0, queue: [] }; if (!this.gone.has(k)) this.sessions.set(k, s) }
    return s
  }

  private touch(sid: string | null | undefined, f: (s: SessionState) => void) {
    const k = this.key(sid)
    if (this.gone.has(k)) return
    const s = { ...this.get(sid) }
    s.messages = [...s.messages]
    f(s)
    this.sessions.set(k, s)
    this.revs.set(k, (this.revs.get(k) || 0) + 1)
    this.emit()
  }

  private revOf(sid: string | null | undefined): number { return this.revs.get(this.key(sid)) || 0 }

  private turnSet(sid: string | null | undefined): Set<string> {
    const k = this.key(sid)
    let set = this.activeTurns.get(k)
    if (!set) { set = new Set(); this.activeTurns.set(k, set) }
    return set
  }

  private addTurn(sid: string | null | undefined, token: string | null | undefined) {
    if (!sid || !token) return
    this.turnSet(sid).add(token)
    const k = this.key(sid)
    let m = this.turnAlias.get(k)
    if (!m) { m = new Map(); this.turnAlias.set(k, m) }
    if (!m.has(token)) m.set(token, token)
  }

  private bindTurn(sid: string | null | undefined, token: string | null | undefined, messageId: string | null | undefined, aliases: (string | null | undefined)[] = []) {
    if (!sid || !token) return
    const k = this.key(sid)
    let m = this.turnAlias.get(k)
    if (!m) { m = new Map(); this.turnAlias.set(k, m) }
    const set = this.turnSet(sid)
    const mapped = (m.get(token) || token)
    set.add(mapped)
    if (!m.has(mapped)) m.set(mapped, mapped)
    for (const a of aliases) {
      if (!a) continue
      const canon = m.get(a)
      if (canon && canon !== mapped) {
        set.delete(canon)
        for (const [mid, tok] of [...this.msgTurn]) if (tok === canon) this.msgTurn.set(mid, mapped)
      }
      m.set(a, mapped)
    }
    if (messageId) this.msgTurn.set(messageId, mapped)
  }

  private resolveTurn(sid: string | null | undefined, alias: string): string | null {
    if (!sid || !alias) return null
    return this.turnAlias.get(this.key(sid))?.get(alias) || null
  }

  private clearTurns(sid: string | null | undefined) {
    const k = this.key(sid)
    this.activeTurns.delete(k); this.turnAlias.delete(k)
  }

  private hasActiveTurns(sid: string | null | undefined): boolean {
    return (this.activeTurns.get(this.key(sid))?.size ?? 0) > 0
  }

  private markSlashSettled(commandId: string) {
    if (!commandId) return
    this.settledSlashIds.delete(commandId)
    this.settledSlashIds.add(commandId)
    while (this.settledSlashIds.size > 128) {
      const oldest = this.settledSlashIds.values().next().value
      if (oldest === undefined) break
      this.settledSlashIds.delete(oldest)
    }
  }

  private tagSlashNote(m: Message, commandId: string) {
    if (!commandId) return
    m.meta = {
      ...(m.meta as unknown as Record<string, unknown> | undefined),
      slash_note: true,
      slash_command_id: commandId,
    } as unknown as Message['meta']
  }

  private hasSlashNote(s: SessionState, commandId: string): boolean {
    if (!commandId) return false
    return s.messages.some((m) => {
      const meta = m.meta as unknown as { slash_note?: unknown; slash_command_id?: unknown } | undefined
      return !!meta?.slash_note && meta.slash_command_id === commandId
    })
  }

  /** 聊天页打开 / 离开某个会话时调用 */
  setActive(sid: string | null) { this.active = sid == null ? null : this.key(sid) }

  /** 会话已删除：从表里去掉，不再重拉 */
  private forget(sid: string) {
    const k = this.key(sid)
    if (k === MAIN || k === DRAFT) return
    this.gone.add(k)
    for (const id of this.streams.list()) if (this.key(id.session_id) === k) this.closeStream(id.message_id, true)
    this.sawStart.delete(k); this.sideTitles.delete(k); this.clearTurns(k)
    if (this.sessions.delete(k)) this.emit()
  }

  private setMain(sid: string) {
    if (this.mainId === sid) return
    this.mainId = sid
    localStorage.setItem('pam.main_session', sid)
  }

  async load(sid: string | null, before?: string) {
    if (sid === DRAFT) return // 草稿页没有会话
    if (this.gone.has(this.key(sid))) throw new CoreError('not_found')
    type History = { messages: (Message & Partial<StreamIdentity>)[]; has_more?: boolean; queue?: QueueItem[]; cleared_at?: number | null; clear_id?: string | null; undo_left_ms?: number }
    let r: History
    const loadKey = this.key(sid)
    const loadToken = (this.loadSeq.get(loadKey) || 0) + 1
    this.loadSeq.set(loadKey, loadToken)
    const revAtRequest = this.revOf(sid)
    try {
      r = await this.c.request<History>('chat.history', { session_id: sid === MAIN ? null : sid, limit: 50, ...(before ? { before } : {}), ...(this.get(sid).wide ? { cleared: true } : {}) })
    } catch (e) {
      if ((e as CoreError)?.code === 'not_found' && sid) this.forget(sid)
      throw e
    }
    // 同一会话并发的头页 load：较旧的响应回来更晚时不能覆盖已应用的新快照（否则会把出队/终态回滚成旧队列）。
    if ((this.loadSeq.get(loadKey) || 0) !== loadToken) return null
    // 请求期间本会话已被事件推进（出队/终态/审批等）：旧快照只能补历史正文，绝不能回写旧 queue，也不作为对账依据。
    const staleByEvents = this.revOf(sid) !== revAtRequest
    const msgs = (r.messages || []).filter((m) => m.role === 'user' || m.role === 'assistant')
      .map((m) => {
        const sender = senderOf((m as { sender?: unknown }).sender)
        return {
          ...withoutSender(m),
          ...(sender ? { sender } : {}),
          presentations: (m.presentations || []).map((p: any) => ({ ...p, presentation_id: p.presentation_id ?? p.id })),
          tools: (m.tools || []).map((t, i) => ({ ...t, tool_call_id: t.tool_call_id ?? `${m.message_id}:${i}` })),
          bot: m.task_id || m.source || this.botTitles.has(m.message_id) ? { title: this.botTitles.get(m.message_id) } : undefined,
        }
      })
    this.touch(sid, (s) => {
      // 一页不满 50 条不代表到顶（Core 按行数窗口取、工具步多时可见消息少，0.3.9.1 冒烟 A8）：以 Core 的 has_more 为准；旧 Core 不带时拉空、没长出新消息才算到顶
      const fresh = before ? msgs.filter((m) => !this.deleted.has(m.message_id) && !s.messages.some((x) => x.message_id === m.message_id)) : msgs
      s.hasMore = fresh.length > 0 && (r.has_more ?? true)
      if (!before && Array.isArray(r.queue) && !staleByEvents) s.queue = mergeQueue(s.queue, r.queue)
      if ('cleared_at' in r) { s.clearedAt = r.cleared_at ?? null; s.clearId = r.clear_id ?? null; s.undoUntil = Date.now() + (r.undo_left_ms ?? 0) }
      if (before) s.messages = keptFirst([...fresh, ...s.messages])
      else {
        s.messages = mergeHistory(s.messages, msgs, { deleted: this.deleted, clearedAt: s.wide ? null : s.clearedAt, keepUsers: staleByEvents })
        const pending = s.messages.some((m) => !msgs.some((x) => x.message_id === m.message_id) && (m.streaming || m.stepping || !!m.error))
        // 上一轮模型调用失败（Core 记在用户消息的 turn_error 上）：刷新后说明和「换 / 不换」照样挂出来
        if (!s.streaming && !pending) {
          const r = turnErrorRestore(s.messages)
          s.messages = r.messages
          if (r.note && (!s.note || s.note.after === r.note.after)) s.note = r.note
        }
      }
      s.loaded = true
    })
    // 进行中的消息带流身份：订阅快照，正文与思考以快照为准；合并后已收口的（过期页还标着进行中）不再订阅
    const open = new Set(this.get(sid).messages.filter((m) => m.streaming).map((m) => m.message_id))
    for (const m of msgs) if (m.epoch && open.has(m.message_id)) this.startStream(m as Message & StreamIdentity)
    for (const id of this.streams.list()) if (this.key(id.session_id) === this.key(sid)) this.showStream(id.message_id)
    // 事件已推进时仍把服务端历史正文合并进去，但带标记返回：调用方不得把其中的旧队列/终态当权威（重复回执对账仍继续查忙闲）。
    return staleByEvents ? { ...r, __staleByEvents: true } : r
  }

  /** quote：引用回复（RU-Q2）——chat.stream 带 reply_to，正文就是用户打的字；本地乐观气泡立刻画引用块
   *  atts：已上传的附件（chat-composer §3.3）——有附件时改发 items[]，允许只发附件 */
  /** method：brief.revise 也走这里（同 chat.stream 的 ack，另带 user_text = 实际发出的原文，替换乐观气泡里的占位文字） */
  /** cmid：重发时沿用失败那条的 client_message_id——上次其实已进库（只是 ack 丢了）时 Core 认出同一条，不再多一条 */
  async send(sid: string | null, text: string, side = false, quote?: Message['quote'], atts?: Attachment[], inspirationIds?: string[], extra?: Record<string, unknown>, method = 'chat.stream', cmid?: string) {
    cmid = cmid ?? newCmid()
    const revising = method === 'brief.revise'
    const slash = !side && method === 'chat.stream' && isSlashCommand(text)
    if (quote?.message_id && this.deleted.has(quote.message_id)) quote = undefined
    const firstScreenId = typeof extra?.first_screen_id === 'string' ? extra.first_screen_id : undefined
    const at = side ? DRAFT : sid
    if (!side && method === 'chat.stream' && this.key(at) === MAIN) invalidateFirstScreenCache()
    const local: Message = { message_id: 'local_' + (revising ? cmid : Date.now()), role: 'user', text, presentations: [], created_at: Date.now(), ...(cmid ? { cmid } : {}), ...(firstScreenId ? { first_screen_id: firstScreenId } : {}), ...(quote ? { quote } : {}), ...(atts?.length ? { attachments: atts } : {}), ...(inspirationIds?.length ? { inspiration_ids: [...inspirationIds] } : {}) }
    // 新旁聊（side）：乐观消息先画在草稿页上，失败也留在草稿页（sidechat S-03）
    // 草稿页第一条还在等 ack：不再发第二条，免得多建一条旁聊、消息搬错会话（输入框此时是停止键，这里兜底）
    if (side && this.get(DRAFT).streaming) throw new CoreError('busy', '', sendError({ code: 'busy' }))
    // 回复中发的斜杠命令（§2.8）：原来那条回复还在跑，ack / 失败时不能把 streaming 关掉，交给它自己的 turn_done
    const stateNow = this.get(at)
    const was = stateNow.streaming
    // 乐观请求令牌进入活动集合；Core 的真实 admission / queued / preempted 回执和 turn_done 决定何时结算。
    const reqToken = cmid || local.message_id
    if (!side) this.addTurn(at, reqToken)
    else this.addTurn(DRAFT, reqToken)
    const params: Record<string, unknown> = atts?.length
      ? { items: [...(text ? [{ type: 'text', text }] : []), ...atts.map((a) => ({ type: 'file', file_id: a.file_id }))], session_id: sid === MAIN ? null : sid }
      : { text, session_id: sid === MAIN ? null : sid }
    if (side) params.side = true
    if (cmid) params.client_message_id = cmid
    if (slash && cmid) params.client_command_id = cmid
    if (quote?.message_id && this.deleted.has(quote.message_id)) quote = undefined // 引用的消息已被删：不带 reply_to（Core 旁聊里会回 bad_request，主聊天会静默丢掉）
    if (inspirationIds?.length) params.inspiration_ids = [...inspirationIds]
    if (extra) Object.assign(params, extra) // 首屏示例的 first_screen_id 等（CONTRACT chat.stream）
    if (quote?.message_id && !side) params.reply_to = quote.presentation_id || quote.message_id // 回复一张卡：reply_to 指向卡（F27，cards-widgets §11）
    // 不在客户端按「会话已有流」抢先走旧排队：一律按 Core 回执的真实 delivery / queued / preempted 更新 UI。
    // 上一条因正文超长没发出去的气泡（不能重发，文字已放回输入框）：再发时撤掉，不越攒越多
    this.touch(at, (s) => { s.messages = s.messages.filter((m) => !m.no_resend); s.messages.push(local); s.streaming = true; s.loaded = true; if (!was) { s.note = null; s.stopFailed = false; s.stopping = false } })
    try {
      type ChatAck = { message_id: string | null; session_id: string; text?: string; title?: string; user_text?: string; duplicate?: boolean; queued?: boolean; delivery?: string; command_id?: string; status?: string; note_message_id?: string | null }
      const requestChat = (body: Record<string, unknown>) => this.c.request<ChatAck>(method, body, slash ? SLASH_TIMEOUT_MS : undefined)
      let r: ChatAck
      try {
        r = await requestChat(params)
      } catch (e) {
        const data = (e as CoreError)?.data as { param?: unknown } | undefined
        // 老版本 Core 的 chat.stream 严格参数表不收 client_command_id：去掉它重发一次，命令本身照常执行
        if (!(slash && params.client_command_id && (e as CoreError)?.code === 'bad_request' && data?.param === 'client_command_id')) throw e
        const legacy = { ...params }
        delete legacy.client_command_id
        r = await requestChat(legacy)
      }
      if (!side && (!sid || sid === MAIN)) this.setMain(r.session_id)
      if (!side && r.duplicate === true) { this.turnSet(at).delete(reqToken); await this.reconcileDuplicate(sid, cmid, r); return r.session_id }
      if (r.message_id == null && (r.text != null || r.status != null)) {
        // 斜杠命令回执：命令本身不入库，乐观用户气泡必须先撤掉，否则刷新历史后仍会留在聊天里
        const commandId = r.command_id || cmid || ''
        const commandName = slash ? text.trim().split(/\s+/, 1)[0].toLowerCase() : ''
        const dropLocal = (s: SessionState) => {
          s.messages = s.messages.filter((m) => m.message_id !== local.message_id
            && !(m.role === 'user' && !!cmid && m.message_id.startsWith('local_') && m.cmid === cmid))
        }
        if (r.status === 'running') {
          this.turnSet(at).delete(reqToken)
          this.touch(sid ?? at, (s) => {
            dropLocal(s)
            const settled = !!commandId && (this.settledSlashIds.has(commandId) || this.hasSlashNote(s, commandId))
            if (settled) {
              s.pendingSlash = null
              s.compacting = false
              const otherLive = s.messages.some((m) => m.streaming && m.role === 'assistant')
              if (!was && !otherLive) s.streaming = false
              s.stopping = false; s.stopFailed = false
              return
            }
            s.pendingSlash = { id: commandId, command: commandName }
            s.compacting = commandName === '/compact'
            s.streaming = true
            s.stopping = false; s.stopFailed = false
          })
          return r.session_id
        }
        // 同步回执（新 Core 的快命令 / 老版本 Core 的同步文本）：撤气泡、清进行中状态，再把结果作为一行提示显示
        this.turnSet(at).delete(reqToken)
        this.touch(sid ?? at, (s) => {
          dropLocal(s)
          s.pendingSlash = null
          s.compacting = false
          if (!was) s.streaming = false
          const durableNote = (!!r.note_message_id && s.messages.some((m) => m.message_id === r.note_message_id))
            || this.hasSlashNote(s, commandId)
          const duplicate = !!r.note_message_id || this.settledSlashIds.has(commandId) || durableNote
          if (r.text != null && !duplicate) s.messages.push({ message_id: 'local_note_' + (r.command_id || cmid || Date.now()), role: 'assistant', text: r.text!, presentations: [], created_at: Date.now() })
        })
        return r.session_id
      }
      // ack 带这条用户消息的 id（§2.20）：立刻换掉本地 id，刚发的消息就能被引用、点心情；key 不变，不重挂载
      const real = r.message_id
      if (revising && real && real !== reqToken) {
        // 修订另分配输入编号。真实轮已由事件登记或结算时，回执只需撤掉本地占位。
        const pending = this.turnSet(at).delete(reqToken)
        this.turnAlias.get(this.key(at))?.delete(reqToken)
        if (pending && !r.queued && !this.resolveTurn(at, real)) this.addTurn(at, real)
      }
      const swap = (m: Message) => (m.message_id === local.message_id && real ? { ...m, key: local.message_id, message_id: real, ...(r.user_text != null ? { text: r.user_text } : {}) } : m)
      // 本地 streaming 曾被乐观收起（停止还没回音），但 Core 实际仍忙、把这条排进了队列：
      // 唯一显示位置是 queue；从 messages 里摘掉同一 cmid 的本地气泡，绝不留两处。
      if (!side && r.queued === true && real) {
        this.turnSet(at).delete(reqToken)
        this.touch(at, (s) => {
          if (s.messages.some((m) => m.message_id === real)) {
            // dequeued 事件先于 RPC ACK 到达：真实消息已经在聊天里，保留它，既不删也不把同一 cmid 放回队列。
            s.messages = s.messages.filter((m) => m.message_id === real || !(m.message_id === local.message_id || (m.role === 'user' && !!cmid && m.cmid === cmid)))
            s.queue = s.queue.filter((x) => x.message_id !== real && !(x.local && !!cmid && x.cmid === cmid))
          } else {
            s.messages = s.messages.filter((m) => !(m.message_id === local.message_id || (m.role === 'user' && !!cmid && m.cmid === cmid)))
            const existing = s.queue.find((x) => x.message_id === real || (x.local && !!cmid && x.cmid === cmid))
            const row: QueueItem = {
              message_id: real, text: (revising ? r.user_text : undefined) ?? r.text ?? text, delivery: r.delivery === 'steer' ? 'steer' : 'queue',
              ...(cmid ? { cmid } : {}), ...(quote ? { quote } : {}), ...(atts?.length ? { attachments: atts } : {}),
              ...(firstScreenId ? { first_screen_id: firstScreenId } : {}),
              ...(firstScreenId?.startsWith('fs_annual_') ? { annual_report_trigger: true } : {}),
            }
            if (existing) s.queue = s.queue.map((x) => (x === existing ? { ...x, ...row, ...(x.annual_report_trigger ? { annual_report_trigger: true } : {}) } : x))
            else s.queue = [...s.queue, row]
          }
          // 排队 ACK 只清停止标记，不无条件把 streaming 点亮；乐观发送把 streaming 置 true 时，若发送前未在流式且无其它活跃回合则恢复 false。
          s.stopping = false; s.stopFailed = false; s.note = null
          if ((!was || revising) && this.turnSet(at).size === 0 && !s.pendingSlash && !s.messages.some((m) => m.streaming && m.role === 'assistant')) s.streaming = false
        })
        return r.session_id
      }
      if (side) {
        if (r.title != null) this.sideTitles.set(r.session_id, r.title)
        const moved = this.get(DRAFT).messages.map(swap)
        const draftTurns = [...this.turnSet(DRAFT)]
        this.activeTurns.delete(DRAFT)
        for (const t of draftTurns) this.addTurn(r.session_id, t)
        this.sessions.delete(DRAFT)
        // 回合可能比 ack 先发事件：已收到的保留，搬来的用户消息放最前
        this.touch(r.session_id, (s) => { s.messages = [...moved, ...s.messages.filter((m) => !moved.some((x) => x.message_id === m.message_id))]; s.streaming = true; s.loaded = true })
        if (this.draftStop) { this.draftStop = false; this.cancel(r.session_id).catch(() => {}) } // 等 ack 时点了停止：拿到会话再停
      }
      else if (real) this.touch(at, (s) => {
        // ack 说没排队：把可能被提前到达的 chat.queue.updated 挪进 queue 的同一条拿回 messages。
        const queuedRow = s.queue.find((x) => x.message_id === real || (x.local && !!cmid && x.cmid === cmid))
        if (queuedRow) s.queue = s.queue.filter((x) => x !== queuedRow)
        if (revising && s.messages.some((m) => m.message_id === real)) {
          // 用户消息事件先到时，保留已入场的真实消息。
          s.messages = s.messages.filter((m) => m.message_id !== local.message_id)
        } else if (s.messages.some((m) => m.message_id === local.message_id || m.message_id === real)) s.messages = s.messages.map(swap)
        else if (!s.messages.some((m) => m.message_id === real)) s.messages = [...s.messages, {
          ...local, message_id: real, ...(cmid ? { cmid } : {}), ...(r.user_text != null ? { text: r.user_text } : {}),
          ...(queuedRow?.quote ? { quote: queuedRow.quote } : {}),
          ...(queuedRow?.attachments?.length ? { attachments: queuedRow.attachments } : {}),
        }]
        // 迟到 ACK：只有这条请求 / 同会话兄弟回合仍在活动集合里才点亮 streaming，绝不在 turn_done 之后把会话拉回进行中。
        s.streaming = this.hasActiveTurns(at)
        s.stopping = false; s.stopFailed = false; s.note = null
      })
      return r.session_id
    } catch (e) {
      const msg = sendError(e, !side && this.key(sid ?? MAIN) === MAIN)
      const code = (e as CoreError)?.code
      const expired = firstScreenExpired(code, (e as CoreError)?.raw)
      if (expired && this.key(at) === MAIN) invalidateFirstScreenCache()
      if (side) this.draftStop = false
      this.turnSet(at).delete(reqToken)
      if (revising) this.turnAlias.get(this.key(at))?.delete(reqToken)
      if (was && !side && method === 'chat.stream') {
        // 发送时已有活动流、且没拿到 Core 的送达 / 排队回执：失败的这条留在排队列表里可重试（不静默丢、不画两处）。
        const again = canResend(code) && !expired
        this.touch(at, (s) => {
          s.streaming = this.hasActiveTurns(at)
          s.stopping = false
          s.messages = s.messages.filter((m) => m !== local && m.message_id !== local.message_id)
          if (again || expired) s.queue = [...s.queue, {
            message_id: local.message_id, text, local: true, error: msg, ...(cmid ? { cmid } : {}),
            ...(quote ? { quote } : {}), ...(atts?.length ? { attachments: atts } : {}),
            ...(inspirationIds?.length ? { inspiration_ids: [...inspirationIds] } : {}),
            ...(firstScreenId ? { first_screen_id: firstScreenId } : {}),
            ...(firstScreenId?.startsWith('fs_annual_') ? { annual_report_trigger: true } : {}),
            ...(expired ? { no_resend: true } : {}),
          }]
        })
      } else {
        this.touch(at, (s) => {
          // 修订等回执期间原轮可能已经结束，不能用发送前的忙碌态延续占位。
          s.streaming = this.hasActiveTurns(at) || (revising
            ? s.activity !== 'idle' || !!s.pendingSlash || s.messages.some(live)
            : was && s.streaming && !side)
          s.stopping = false
          s.messages = s.messages.map((m) => m === local || m.message_id === local.message_id ? { ...m, error: msg, ...(!canResend(code) || expired ? { no_resend: true } : {}) } : m)
        })
      }
      throw new CoreError(code ?? 'internal', (e as CoreError)?.raw || '', msg, (e as CoreError)?.data)
    }
  }

  /** 离开草稿页：什么都不留（正在发的那条除外，ack 回来会搬进新旁聊） */
  /** 「这条没回复完 · 重试」点了之后去掉那条的出错标记（chat-messages E26），与 Android retryAfter 同 */
  clearFailed(sid: string | null, mid: string) {
    this.touch(sid, (s) => { s.messages = s.messages.map((m) => (m.message_id === mid && m.status === 'failed' ? { ...m, status: undefined } : m)) })
  }

  clearDraft() {
    const d = this.sessions.get(DRAFT)
    if (d && !d.streaming) { this.sessions.delete(DRAFT); this.emit() }
    sessionStorage.removeItem('pam.draft.' + DRAFT)
  }

  /** 回复出错后「重试」：为聊天里已有的这句话重新开一轮（chat.retry），不再多一条一模一样的；旧 Core 没有这个方法、或这句还没进库时退回再发一遍 */
  async retry(sid: string | null, u: Message) {
    if (u.message_id.startsWith('local_')) {
      await this.resend(sid, u)
      return
    }
    this.touch(sid, (s) => { s.streaming = true; s.note = null; s.stopFailed = false; s.stopping = false })
    try {
      await this.c.request('chat.retry', { session_id: this.real(sid), message_id: u.message_id })
      return
    } catch (e) {
      this.touch(sid, (s) => { s.streaming = false })
      const code = (e as CoreError)?.code
      if (code === 'delivered') {
        await this.load(sid).catch(() => {})
        const raw = (e as CoreError)?.raw || ''
        throw new CoreError('delivered', raw, raw || tr('这份年度总结已经生成，无需重试。'), (e as CoreError)?.data)
      }
      if (code !== 'unknown_method') throw e
    }
    await this.send(sid, u.text, false, u.quote, u.attachments, u.inspiration_ids, u.first_screen_id ? { first_screen_id: u.first_screen_id } : undefined)
  }

  /** duplicate 回执只证明 Core 已收到过；回执和终态事件可能都丢了。重新拉权威历史、队列和忙闲，清掉本地失败/乐观壳。 */
  private async reconcileDuplicate(sid: string | null, cmid?: string, ack?: { message_id?: string | null; queued?: boolean }) {
    const cleanShell = (st: any) => {
      if (cmid && Array.isArray(st.queue)) st.queue = st.queue.filter((x: any) => !((x.local || x.error) && x.cmid === cmid))
      st.messages = st.messages.filter((m: any) => !(m.role === 'user' && (m.message_id.startsWith('local_') || m.error) && (!m.cmid || !cmid || m.cmid === cmid)))
      if (cmid) st.messages = st.messages.filter((m: any, i: number, arr: any[]) => !(m.role === 'user' && m.cmid === cmid && arr.findIndex((x) => x.role === 'user' && x.message_id === cmid) >= 0 && m.message_id !== cmid))
    }
    let hist: any = null
    let superseded = false
    try { hist = await this.load(sid); superseded = hist === null } catch { /* 历史请求失败不清掉本地内容 */ }
    if (superseded) {
      // 更新的 H2/终态 load 已接管：只摘掉本地壳，不能用这份旧响应碰队列和忙闲。
      this.touch(sid, cleanShell)
      return
    }
    const staleByEvents = !!(hist && (hist as any).__staleByEvents)
    const hasHistory = !!hist && Array.isArray(hist.messages) && !staleByEvents
    const hasQueue = !!hist && Array.isArray(hist.queue) && !staleByEvents
    // 回执已确认发送入库：本地失败/乐观壳在等待忙闲前就应消失，避免已交付回答与旧排队壳同屏。
    if (hasHistory || staleByEvents) this.touch(sid, cleanShell)
    const revAfterLoad = this.revOf(sid)
    let status: string | null = null
    try {
      const revBeforeStatus = this.revOf(sid)
      const r = await this.c.request<{ sessions?: { session_id?: string; kind?: string; status?: string }[] }>('sessions.list', {})
      // 只在“本会话”期间没有新事件/新历史时才采用这次忙闲；别的会话活动不影响本会话。
      if (this.revOf(sid) === revBeforeStatus) {
        const actual = this.real(sid)
        const row = (r.sessions || []).find((x) => x.session_id === actual || x.session_id === sid || (this.key(x.session_id || '') === this.key(sid)))
        status = String(row?.status || 'idle')
      }
    } catch {
      // 查不到忙闲时按本地活动 turn 集合推断（不静默保留可能卡住的 streaming / activity）。
      status = this.hasActiveTurns(sid) ? 'working' : 'idle'
    }
    this.touch(sid, (st) => {
      if (hasHistory || staleByEvents) cleanShell(st)
      if (!staleByEvents && this.revOf(sid) === revAfterLoad) {
        // 从最终 load 到应用前本会话没有更新：H2 队列是权威；若期间出队/完成过则保留事件后的队列。
        if (hasQueue) st.queue = hist.queue.slice()
        else if (ack?.queued && ack.message_id) st.queue = st.queue.map((x) => (x.cmid === cmid || x.message_id === cmid ? { ...x, message_id: ack.message_id!, local: false, error: undefined } : x))
      }
      if (!hasHistory) {
        // 旧 Core / 轻量替身没有权威历史：duplicate ack 本身仍带真实 message_id，用它认领本地气泡。
        st.messages = st.messages.map((m) => (m.role === 'user' && (m.message_id.startsWith('local_') || m.error) && (!m.cmid || !cmid || m.cmid === cmid)
          ? { ...m, message_id: ack?.message_id || cmid || m.message_id, error: undefined, no_resend: undefined } : m))
        st.messages = st.messages.filter((m, i, arr) => !(m.role === 'user' && !!cmid && m.cmid === cmid && arr.findIndex((x) => x.message_id === cmid) !== i))
      }
      if (status !== null) {
        const needs = status === 'needs_approval'
        const working = needs || (status !== 'idle' && status !== 'done' && status !== 'cancelled' && status !== '')
        if (!working && this.hasActiveTurns(sid)) {
          // 还有本地活动 turn（兄弟流 / 刚发出的请求）：不能把整个会话置空闲
          st.activity = 'working'
          st.stopping = false
        } else {
          st.streaming = working || this.hasActiveTurns(sid)
          st.activity = needs ? 'needs_approval' : working ? 'working' : 'idle'
          st.stopping = false
          if (!working) {
            this.activeTurns.delete(this.key(sid))
            st.messages = st.messages.map((m) => (m.streaming ? { ...m, streaming: false, stepping: false } : m))
          }
        }
      }
    })
  }

  /** 发送失败后「重发」：去掉失败的那条再发一次（不留两条失败气泡）；引用的消息已删就不带引用（send 里处理） */
  async resend(sid: string | null, m: Message) {
    if (m.no_resend) return
    this.touch(sid, (s) => { s.messages = s.messages.filter((x) => x.message_id !== m.message_id) })
    return this.send(sid, m.text, false, m.quote, m.attachments, m.inspiration_ids, m.first_screen_id ? { first_screen_id: m.first_screen_id } : undefined, 'chat.stream', m.cmid || newCmid())
  }

  // ---- 排队列表（T-019，docs/design/chat-queue.md）：回复进行中发的话排在输入框上方，一轮结束按先后一条一条发 ----
  private qTouch(sid: string | null, f: (q: QueueItem[]) => QueueItem[]) { this.touch(sid, (s) => { s.queue = f([...s.queue]) }) }
  private real(sid: string | null) { return this.key(sid) === MAIN ? this.mainId || 'main' : sid }

  /** 排队里没进去的那条（本地）：再发一次，沿用同一个 client_message_id（上次其实已进库时 Core 认出同一条） */
  async queueRetry(sid: string | null, id: string) {
    const it = this.get(sid).queue.find((x) => x.message_id === id)
    if (!it || it.no_resend) return
    this.qTouch(sid, (q) => q.filter((x) => x.message_id !== id))
    const cmid = it.cmid || newCmid()
    await this.send(sid, it.text, false, it.quote, it.attachments, it.inspiration_ids, it.first_screen_id ? { first_screen_id: it.first_screen_id } : undefined, 'chat.stream', cmid)
  }

  /** 立即发送 = 停掉这一轮、马上发这一条（Core 排到最前并停当前这一轮）；这一轮在本端照停止收起 */
  async queueSendNow(sid: string | null, id: string) {
    await this.c.request('chat.queue.send_now', { message_id: id })
  }

  /** 把排着的一条改成插入（chat.queue.steer_now）：并得进当前这一轮就标成插入；会话已闲着 = 马上发出，从排队里拿掉；并不进去照旧排着。以 Core 随后的 chat.queue.updated 为准 */
  async queueSteerNow(sid: string | null, id: string) {
    const r = await this.c.request<{ delivery?: string }>('chat.queue.steer_now', { message_id: id })
    if (r?.delivery === 'steer') this.qTouch(sid, (q) => q.map((x) => (x.message_id === id ? { ...x, delivery: 'steer' } : x)))
  }

  /** 回复进行中再发话的默认处理（reply.prefs.busy_send）：设置页改了、或首次读到时更新；发送时只用它判断「另一种方式」是哪个 */
  busySend: BusySend = 'queue'
  setBusySend(b: BusySend) { if (this.busySend !== b) { this.busySend = b; this.emit() } }
  /** 每次打开聊天页读一次：设置页改了的以 Core 为准 */
  async loadBusySend() {
    try { const r = await this.c.request<{ busy_send?: string }>('reply.prefs.get', {}); this.setBusySend(r?.busy_send === 'steer' ? 'steer' : 'queue') } catch { /* 读不到就按排队 */ }
  }

  /** 删掉排着的一条（不确认）：本地先拿掉，失败放回 */
  async queueDelete(sid: string | null, id: string) {
    const before = this.get(sid).queue
    const it = before.find((x) => x.message_id === id)
    this.qTouch(sid, (q) => q.filter((x) => x.message_id !== id))
    if (!it || it.local) return
    try { await this.c.request('messages.delete', { message_id: id }) } catch (e) {
      if ((e as CoreError)?.code === 'not_found') return
      this.qTouch(sid, () => before); throw e
    }
  }

  /** 拖动后的先后：本地先排好，Core 以 chat.queue.updated 为准 */
  async queueReorder(sid: string | null, ids: string[]) {
    this.qTouch(sid, (q) => [...ids.map((id) => q.find((x) => x.message_id === id)).filter((x): x is QueueItem => !!x), ...q.filter((x) => !ids.includes(x.message_id))])
    await this.c.request('chat.queue.reorder', { session_id: this.real(sid), message_ids: ids.filter((id) => !id.startsWith('local_')) })
  }

  /** 改完保存：正文和附件整份换掉，位置不变 */
  async queueSave(sid: string | null, id: string, text: string, atts: Attachment[]) {
    const prev = this.get(sid).queue.find((x) => x.message_id === id)
    const editsTrigger = !!prev && (text !== prev.text || atts.length > 0)
    const r = await this.c.request<{ session_id: string; items: QueueItem[]; text?: string }>('chat.queue.edit', atts.length
      ? { message_id: id, items: [...(text ? [{ type: 'text', text }] : []), ...atts.map((a) => ({ type: 'file', file_id: a.file_id }))] }
      : { message_id: id, text })
    // 使用服务器返回的转换后正文（打码后），而不是客户端的原始文本
    const transformedText = r.text ?? text
    this.qTouch(sid, (q) => q.map((x) => {
      if (x.message_id !== id) return x
      const next: QueueItem = { ...x, text: transformedText, attachments: atts.length ? atts : undefined }
      if (editsTrigger && (x.annual_report_trigger || x.first_screen_id)) {
        delete next.annual_report_trigger
        delete next.first_screen_id
      }
      return next
    }))
  }

  /** 移到新旁聊：这条作为新旁聊的第一条发出；返回新旁聊 id */
  async queueToSide(sid: string | null, id: string) {
    const r = await this.c.request<{ session_id: string; title?: string; message_id?: string }>('chat.queue.to_side', { message_id: id })
    this.qTouch(sid, (q) => q.filter((x) => x.message_id !== id))
    if (r.title != null) this.sideTitles.set(r.session_id, r.title)
    return r.session_id
  }

  /** 这条消息已被删除（本端或别的端）：输入框的引用条据此清掉 */
  isDeleted(id: string) { return this.deleted.has(id) }

  /** 草稿页重发：去掉失败的那条再按新旁聊发一次 */
  async resendDraft(m: Message) {
    this.touch(DRAFT, (s) => { s.messages = s.messages.filter((x) => x.message_id !== m.message_id) })
    return this.send(null, m.text, true, undefined, m.attachments, m.inspiration_ids, undefined, 'chat.stream', m.cmid || newCmid())
  }

  /** 从某条消息分叉出旁聊（sidechat S-13）：session.fork → 新会话 id；后面有话就在新旁聊里发出 */
  async fork(sid: string | null, messageId?: string) {
    const real = this.key(sid) === MAIN ? this.mainId || 'main' : sid
    const r = await this.c.request<{ session_id: string; title: string }>('session.fork', { session_id: real, ...(messageId ? { message_id: messageId } : {}) })
    this.sideTitles.set(r.session_id, r.title)
    return r.session_id
  }

  /** 停止：状态行、三点、活动行立刻收起（乐观）；chat.cancel 失败时恢复「努力工作中」并给一行「没停下来，再试一次」，不弹原始报错 */
  async cancel(sid: string | null) {
    if (this.key(sid) === DRAFT) { // 草稿页还没有会话：先记下，ack 回来再停
      if (!this.get(DRAFT).streaming) return
      this.draftStop = true
      this.touch(DRAFT, (s) => { s.stopping = true })
      return
    }
    const before = this.get(sid)
    const active = this.turnSet(sid)
    const users = before.messages.filter(m => m.role === 'user' && !(m.steer?.target?.kind === 'turn' && m.steer.state === 'delivered')).reverse()
    const after = (users.find(m => active.has(this.resolveTurn(sid, m.message_id) || m.message_id)) ?? users[0])?.message_id
    const replies = turnReplies(before.messages, after)
    const silent = !replies.some(m => m.text && (m.streaming || m.status === 'interrupted'))
    // 乐观收起的那几条记下原样：chat.cancel 失败时还原（流式光标、状态、仍在跑的工具），不让「已停止」挂在还在长的气泡下面
    const marked = new Map(replies.filter(live).map((m) => [m.message_id, { status: m.status, streaming: !!m.streaming, stepping: !!m.stepping, running: new Set((m.tools || []).filter((t) => t.status === 'running').map((t) => t.tool_call_id)) }]))
    const turnKey = `turn:${this.key(sid)}`
    marked.forEach((_, id) => this.stopMarked.add(id)); this.stopMarked.add(turnKey)
    // 并发时等 turn_done 精确移除被停的轮次，保留其他流的归属和活动状态。
    if (active.size <= 1) this.clearTurns(sid)
    this.touch(sid, (s) => {
      s.streaming = active.size > 1; s.stopping = true; s.stopFailed = false
      s.messages = s.messages.map(m => marked.has(m.message_id)
        ? stopTools({ ...m, streaming: false, stepping: false, status: m.streaming && m.text ? 'interrupted' : m.status }) : m)
      s.note = silent && after ? { kind: 'stopped', after } : null // 一轮还没写出任何文字就停下：用户消息下写「已停止」
    })
    try {
      const r = await this.c.request<{ stopped?: boolean; how?: string; background?: number }>('chat.cancel', { session_id: sid === MAIN ? this.mainId || 'main' : sid }, 10_000) // 首次引导页后、首条 ack 前 mainId 还没拿到：用 Core 固定的主会话 id（同 fork）
      marked.forEach((_, id) => this.stopMarked.delete(id)); this.stopMarked.delete(turnKey)
      // 停完还在做的件数照回包显示（被这一轮一起停掉的手机 / 浏览器任务 Core 已经不计，端上不自己数）
      this.touch(sid, (s) => {
        s.activity = 'idle'; s.background = typeof r?.background === 'number' ? r.background : 0; s.stopping = false
        if (r?.stopped === false) {
          if (s.note?.kind === 'stopped' && s.note.after === after) s.note = null
          s.messages = s.messages.map(m => marked.has(m.message_id) && m.status === 'interrupted' ? { ...m, status: marked.get(m.message_id)!.status } : m)
        }
      })
    } catch {
      const live = new Set([...marked.keys()].filter((id) => this.stopMarked.has(id)))
      const ended = !this.stopMarked.has(turnKey) // 等 chat.cancel 期间这一轮自己结束了：不再亮回状态
      marked.forEach((_, id) => this.stopMarked.delete(id)); this.stopMarked.delete(turnKey)
      this.touch(sid, (s) => {
        s.streaming = !ended; s.stopping = false; s.stopFailed = !ended; s.note = null
        if (!ended) s.messages = s.messages.map((m) => {
          const o = marked.get(m.message_id)
          if (!o || !live.has(m.message_id)) return o ? { ...m, status: o.status } : m // 这条期间已写完：只撤掉「已停止」
          // 期间已完成的工具（有 ended_at）保持完成；只把乐观改成 ok 的还原成 running
          return { ...m, streaming: o.streaming, stepping: o.stepping, status: o.status, tools: (m.tools || []).map((t) => (o.running.has(t.tool_call_id) && t.ended_at == null ? { ...t, status: 'running' } : t)) }
        })
      })
    }
  }

  /** 状态行用：这个会话是不是在忙（Core 的 agent.status 为准；发出后、首个状态到达前用本地 streaming 兜底） */
  busy(sid: string | null | undefined): Activity {
    const s = this.get(sid)
    if (s.stopping) return 'idle'
    if (s.activity !== 'idle') return s.activity
    return this.hasActiveTurns(sid) || s.streaming ? 'working' : 'idle'
  }

  /** 状态行用：在忙且 Core 给了排队说明（「朋友的共享正忙，前面还有 1 人，稍等…」）时代替「努力工作中」；没有为 null */
  waitNote(sid: string | null | undefined): string | null {
    return this.busy(sid) === 'working' ? this.waitNotes.get(this.key(sid)) || null : null
  }

  /** 状态行用：审批优先，再看仍在执行的工具和会话阶段。 */
  turnStatus(sid: string | null | undefined): TurnStatus | null {
    const busy = this.busy(sid)
    if (busy === 'idle') return null
    const stage = this.turns.get(this.key(sid)) ?? null
    if (stage?.phase === 'approval') return stage
    if (busy === 'needs_approval') return null
    // 聊天页只传末条消息的工具。通知插入、并发工具先后结束时，从仍在执行的步骤找回动作。
    const messages = this.get(sid).messages
    for (let i = messages.length - 1; i >= 0; i--) {
      if (!messages[i].stepping) continue
      const running = runningTool(messages[i])
      if (!running) continue
      return stage?.tool_call_id === running.tool_call_id ? { ...stage, running }
        : { phase: 'tool', text: '', tool_call_id: running.tool_call_id, running }
    }
    return stage
  }

  private setTurn(sid: string, p: any) {
    const k = this.key(sid)
    if (!p.phase || p.phase === 'idle') { if (this.turns.delete(k)) this.emit(); return }
    this.turns.set(k, { phase: p.phase, text: typeof p.text === 'string' ? p.text : '', since: p.since, ...(p.tool_call_id ? { tool_call_id: p.tool_call_id } : {}) })
    this.emit()
  }

  private setStatus(sid: string, activity: Activity, background: number) {
    this.touch(sid, (s) => {
      s.activity = activity; s.background = background || 0
      if (activity === 'idle') {
        s.pendingSlash = null
        s.compacting = false
        // 多轮并发流仍在活跃时，早到的标量 agent.status idle 不把并发兄弟流全量收掉；
        // 单轮（如工具步漏了 turn_done）则由 Core 确认 idle 权威收口。
        if ((this.activeTurns.get(this.key(sid))?.size ?? 0) > 1) {
          s.streaming = true
          return
        }
        this.clearTurns(sid)
        for (const id of this.streams.list()) if (this.key(id.session_id) === this.key(sid)) this.closeStream(id.message_id)
        s.streaming = false
        s.stopping = false
        s.messages = s.messages.map(settle)
        this.turns.delete(this.key(sid))
        return
      }
      // 别的端发起、正在跑的一轮（这端没发过、快照之后才开始）：同 hello_ok 快照，算进行中，输入框换成停止键（bugs-0.3.9.2 N9）
      s.stopFailed = false
      if (!s.stopping) s.streaming = true
    })
  }

  private msg(s: SessionState, id: string, init?: Partial<Message>): Message {
    let i = s.messages.findIndex((m) => m.message_id === id)
    if (i < 0) {
      s.messages.push({ message_id: id, role: 'assistant', text: '', presentations: [], created_at: Date.now(), tools: [], streaming: true, ...init })
      i = s.messages.length - 1
    } else s.messages[i] = { ...s.messages[i] }
    return s.messages[i]
  }

  /** v2 的快照和临时帧各自使用订阅请求号，永不推进持久事件游标。 */
  private startStream(p: StreamIdentity) {
    // 整条投递的通知和任务结果没有流身份，正文由 message_done 一次下发。
    if (!p.generation || !p.epoch || !p.turn_id || !p.session_id || !p.message_id) return
    if (this.deleted.has(p.message_id) || this.gone.has(this.key(p.session_id))) return
    this.streams.start(p)
    // 重连补推可能重放已结束的开始帧。流登记处拒绝后，会话也不能把它重新计入忙态。
    if (this.streams.get(p.message_id)?.state !== 'streaming') return
    const quiet = this.hasStatus && QUIET.has((p as any).origin)
    if (!quiet) {
      const tok = (p as any).turn_id || (p as any).reply_to_message_id || p.message_id
      this.bindTurn(p.session_id, tok, p.message_id, [p.turn_id, (p as any).reply_to_message_id, p.message_id])
    }
    if (!this.streamRequests.has(p.message_id)) void this.snapshotStream(p.message_id)
    return true
  }

  private closeStream(messageId: string, deleted = false) {
    this.streamRequests.delete(messageId); this.streamPending.delete(messageId)
    if (deleted) this.streams.delete(messageId); else this.streams.finish(messageId)
  }

  private showStream(messageId: string) {
    const value = this.streams.get(messageId)
    if (!value || value.state !== 'streaming' || this.deleted.has(messageId)) return
    this.touch(value.identity.session_id, (s) => {
      const m = this.msg(s, messageId)
      m.reply_to_message_id ??= value.identity.turn_id
      m.text = value.channels.text?.text ?? ''
      const prior = m.reasoning
      m.reasoning = Object.entries(value.channels).filter(([channel]) => channel.startsWith('reasoning:')).map(([channel, data]) => {
        const rid = channel.slice('reasoning:'.length)
        return { ...prior?.find((r) => r.reasoning_id === rid), reasoning_id: rid, text: data.text }
      })
      m.streaming = true
      const tok = value.identity.turn_id || messageId
      this.addTurn(value.identity.session_id, tok)
      this.msgTurn.set(messageId, tok)
      s.streaming = true
    })
  }

  private async snapshotStream(messageId: string) {
    const value = this.streams.get(messageId)
    if (!value || value.state !== 'streaming' || this.streamPending.has(messageId)) return
    const requestId = newCmid()
    this.streamRequests.set(messageId, requestId)
    const pending = { requestId, frames: [] as (StreamFrame & { request_id: string })[] }
    this.streamPending.set(messageId, pending)
    try {
      const snap = await this.c.request<StreamSnapshot>('chat.stream.snapshot', {
        session_id: value.identity.session_id, message_id: messageId, request_id: requestId,
      })
      if (this.streamRequests.get(messageId) !== requestId) return
      this.streamPending.delete(messageId)
      this.acceptStreamSnapshot(snap)
      for (const frame of pending.frames) this.acceptStreamFrame(frame)
    } catch (e) {
      if (this.streamRequests.get(messageId) !== requestId) return
      this.streamPending.delete(messageId)
      const code = (e as CoreError).code
      // 流已不存在（含已删除）或不属于本连接：删除的消息拿掉，其余收口，以持久历史为准
      if (code === 'not_found') { this.streamRequests.delete(messageId); this.dropMsg(messageId) }
      else if (code === 'stream_client_required' || code === 'forbidden' || code === 'unauthorized' || code === 'unknown_method') this.closeStream(messageId)
      // 请求是异步订阅。瞬时失败（超时 / 断线 / 网络错误）绝不能删掉 request id，否则之后到达的 stream.frame
      // 会因 ID 不匹配全部被丢弃；保留订阅身份并放行请求期间已缓存到的帧，正文由重连补订阅或终态历史校正。
      else {
        for (const frame of pending.frames) this.acceptStreamFrame(frame)
      }
    }
  }

  private acceptStreamFrame(frame: StreamFrame & { request_id: string }) {
    if (this.streamRequests.get(frame.message_id) !== frame.request_id) return
    const pending = this.streamPending.get(frame.message_id)
    if (pending) { pending.frames.push(frame); return }
    const result = this.streams.frame(frame)
    if (result === 'applied') this.showStream(frame.message_id)
    else if (result === 'snapshot') void this.snapshotStream(frame.message_id)
  }

  private acceptStreamSnapshot(snapshot: StreamSnapshot) {
    const requestId = this.streamRequests.get(snapshot.message_id)
    if (!requestId || !this.streams.snapshot(snapshot, requestId)) {
      // 快照被拒 / 流已不在：清掉死 requestId 与挂起缓冲，避免之后一直占着订阅身份不再重订
      if (requestId) { this.streamRequests.delete(snapshot.message_id); this.streamPending.delete(snapshot.message_id) }
      return
    }
    if (snapshot.state === 'streaming') this.showStream(snapshot.message_id)
    else if (snapshot.state === 'deleted') this.dropMsg(snapshot.message_id)
    else {
      this.closeStream(snapshot.message_id)
      this.touch(snapshot.session_id, (s) => { const m = s.messages.find((x) => x.message_id === snapshot.message_id); if (m) m.streaming = false })
      void this.load(snapshot.session_id).catch(() => {}) // 断线后由 _connected 统一补拉
    }
  }

  private onEvent(e: EventFrame) {
    const p = e.payload || {}
    if (FIRST_SCREEN_CACHE_EVENTS.has(e.event)) invalidateFirstScreenCache()
    const sid: string | undefined = p.session_id
    switch (e.event) {
      case 'stream.frame':
        this.acceptStreamFrame(p); break
      case 'stream.snapshot':
        this.acceptStreamSnapshot(p); break
      case 'delta.message_start':
        if (this.deleted.has(p.message_id)) break
        if (p.role !== 'user' && p.generation && !this.startStream(p)) break
        if (p.role === 'user') {
          const sender = senderOf(p.sender)
          // 排着的（T-019）：只进排队列表，不画进聊天；轮到了（dequeued）从排队列表挪到聊天末尾
          // 本端还没收到 ack 的那条按 client_message_id 认领（ack 丢了也去掉「没进去」）；没带编号的才按文字
          if (p.queued) {
            this.touch(sid, (s) => {
              const existing = s.queue.findIndex((x) => x.message_id === p.message_id)
              if (existing >= 0) {
                const prev = s.queue[existing]
                const keep = sender ?? senderOf(prev.sender)
                s.queue[existing] = { ...withoutSender(prev), ...(keep ? { sender: keep } : {}) }
                return
              }
              const i = s.queue.findIndex((x) => x.local && (x.cmid ? x.cmid === p.message_id : !sender && x.text === p.text))
              if (i >= 0) {
                const prev = s.queue[i]
                const keep = sender ?? senderOf(prev.sender)
                s.queue[i] = { ...withoutSender(prev), message_id: p.message_id, local: false, error: undefined, ...(keep ? { sender: keep } : {}) }
              } else {
                // 停止还没回音时本端发的那条可能先以普通气泡出现在 messages：按 cmid 认领并挪进 queue，不同时显示两处。
                const bubble = s.messages.find((m) => m.role === 'user' && m.message_id?.startsWith('local_') && (m.cmid ? m.cmid === p.message_id : !sender && m.text === p.text))
                if (bubble) {
                  s.messages = s.messages.filter((m) => m !== bubble)
                  s.queue = [...s.queue, { message_id: p.message_id, text: p.text ?? bubble.text, delivery: p.steer ? 'steer' : 'queue', ...(sender ? { sender } : {}), ...(bubble.attachments?.length ? { attachments: bubble.attachments } : p.attachments?.length ? { attachments: p.attachments } : {}), ...(bubble.quote ? { quote: bubble.quote } : {}), ...(bubble.cmid ? { cmid: bubble.cmid } : {}), key: bubble.message_id }]
                } else {
                  s.queue = [...s.queue, { message_id: p.message_id, text: p.text ?? '', delivery: p.steer ? 'steer' : 'queue', ...(sender ? { sender } : {}), ...(p.attachments?.length ? { attachments: p.attachments } : {}) }]
                }
              }
            })
            break
          }
          if (p.dequeued) {
            this.touch(sid, (s) => {
              const was = s.messages.find((m) => m.message_id === p.message_id)
              const queued = s.queue.find((x) => x.message_id === p.message_id)
              // 本端在卡上点的那条（ack 还没回来）：并成同一条挪进聊天末尾，不画两遍
              const mine = was ? undefined : s.messages.find((m) => m.message_id.startsWith('local_') && m.role === 'user' && (m.cmid ? m.cmid === p.message_id : !sender && m.text === p.text))
              const base = was ?? mine ?? { message_id: p.message_id, role: 'user' as const, presentations: [] }
              const keep = sender ?? senderOf(queued?.sender) ?? senderOf((base as { sender?: unknown }).sender)
              s.queue = s.queue.filter((x) => x.message_id !== p.message_id)
              s.messages = [...s.messages.filter((m) => m.message_id !== p.message_id && m !== mine), { ...withoutSender(base), ...(mine ? { key: mine.message_id } : queued?.key ? { key: queued.key } : {}), message_id: p.message_id, text: p.text ?? (was ?? mine)?.text ?? '', created_at: e.ts_ms ?? Date.now(), ...(keep ? { sender: keep } : {}), ...(p.steer ? { steer: p.steer } : {}), ...(p.attachments?.length ? { attachments: p.attachments } : {}) }]
              if (sid && !(p.steer?.target?.kind === 'turn' && p.steer.state === 'delivered')) this.addTurn(sid, p.message_id)
              s.streaming = true; s.note = null
            })
            break
          }
          // 用 Core 的 id 替换本地乐观消息；ack 已换过就不动；别的设备发的（本端没有）补一条（chat-composer CC-39）
          this.touch(sid, (s) => {
            const existing = s.messages.findIndex((m) => m.message_id === p.message_id)
            if (existing >= 0) {
              if (sender) s.messages[existing] = { ...withoutSender(s.messages[existing]), sender }
            } else {
              // 按 client_message_id 认领本地乐观气泡（同一句话连发两遍也不认错）；没带 cmid 的本地气泡（brief.revise）才按文字
              const i = s.messages.findIndex((m) => m.message_id?.startsWith('local_') && m.role === 'user' && (m.cmid ? m.cmid === p.message_id : !sender && m.text === p.text))
              if (i >= 0) {
                const prev = s.messages[i]
                const keep = sender ?? senderOf(prev.sender)
                s.messages[i] = { ...withoutSender(prev), key: prev.message_id, message_id: p.message_id, error: undefined, ...(keep ? { sender: keep } : {}) }
              } else {
                s.messages.push({ message_id: p.message_id, role: 'user', text: p.text ?? '', presentations: [], created_at: e.ts_ms ?? Date.now(),
                  ...(sender ? { sender } : {}),
                  ...(p.attachments?.length ? { attachments: p.attachments } : {}), ...(p.inspiration_ids?.length ? { inspiration_ids: p.inspiration_ids } : {}), ...(p.reply_to && typeof p.reply_to === 'object' ? { reply_to: p.reply_to } : {}),
                  ...(p.meta?.comm ? { origin: p.origin, meta: { comm: p.meta.comm } } : {}) }) // 跨会话消息（session_comm）
              }
            }
            if (sid) this.addTurn(sid, p.message_id)
            s.streaming = true
          })
        } else if (p.slash_note || p.meta?.slash_note) {
          // 斜杠命令的持久结果提示：不点亮流式状态，并按 command_id 清掉可能残留的乐观命令气泡
          const commandId = typeof p.command_id === 'string' ? p.command_id : (typeof p.meta?.slash_command_id === 'string' ? p.meta.slash_command_id : '')
          if (commandId) this.markSlashSettled(commandId)
          this.touch(sid, (s) => {
            if (commandId) s.messages = s.messages.filter((m) => !(m.role === 'user' && m.message_id.startsWith('local_') && m.cmid === commandId))
            const noteMsg = this.msg(s, p.message_id, { role: 'assistant', created_at: e.ts_ms, text: typeof p.text === 'string' ? p.text : '', streaming: false })
            if (commandId) this.tagSlashNote(noteMsg, commandId)
            const otherLive = s.messages.some((x) => x.streaming && x.role === 'assistant' && x.message_id !== p.message_id)
            s.pendingSlash = null
            s.compacting = false
            if (!otherLive) s.streaming = false
          })
        } else if ((this.hasStatus && QUIET.has(p.origin)) ||
          (!p.origin && !p.generation && !p.turn_id && !p.user_message_id && !p.reply_to_message_id &&
           !p.meta?.bot_id && (p.meta || this.busy(sid) === 'idle'))) {
          // 整条投递不登记前台回合，也不结束正在跑的工具。旧版无来源的气泡保留到 done，断线时仍可补拉。
          this.touch(sid, (s) => { this.msg(s, p.message_id, { role: 'assistant', created_at: e.ts_ms, streaming: !this.hasStatus && !p.meta }) })
        } else {
          if (sid) {
            this.sawStart.add(this.key(sid))
            const explicit = [p.turn_id, p.user_message_id, p.reply_to_message_id].find((v) => typeof v === 'string' && v) as string | undefined
            const existing = this.activeTurns.get(this.key(sid))
            // 旧帧未带 turn_id/user_message_id/reply_to 时，若会话仅有 1 个未结束的前置用户 turn，直接复用它而不造出第 2 个幽灵并发 turn。
            const tok = explicit || (existing && existing.size === 1 ? [...existing][0] : p.message_id)
            this.bindTurn(sid, tok, p.message_id, [p.turn_id, p.user_message_id, p.reply_to_message_id, p.message_id])
          }
          this.touch(sid, (s) => {
            const m = this.msg(s, p.message_id, { role: 'assistant', created_at: e.ts_ms, ...(p.meta?.bot_id ? { bot_id: p.meta.bot_id } : {}) })
            m.reply_to_message_id = p.reply_to_message_id || p.user_message_id || (typeof p.reply_to === 'string' && p.reply_to) || p.turn_id
            const before = s.messages
            s.messages = stepStarted(before, p.message_id)
            if (sid && this.turnSet(sid).size > 1) {
              const owner = this.msgTurn.get(p.message_id)
              s.messages = s.messages.map((x, i) => this.msgTurn.get(x.message_id) === owner ? x : before[i])
            }
            s.streaming = true
          })
        }
        break
      case 'delta.reasoning_done':
        if (!p.message_id || !p.reasoning_id) break
        this.touch(sid, (s) => {
          const m = this.msg(s, p.message_id)
          const end = { ended_at: p.ended_at ?? e.ts_ms ?? Date.now(), ...(typeof p.duration_ms === 'number' ? { duration_ms: p.duration_ms } : {}) }
          m.reasoning = (m.reasoning?.some((r) => r.reasoning_id === p.reasoning_id) ? m.reasoning : [...(m.reasoning || []), { reasoning_id: p.reasoning_id, text: '', step: p.step, started_at: p.started_at }])
            .map((r) => (r.reasoning_id === p.reasoning_id ? { ...r, ...end, started_at: r.started_at ?? p.started_at } : r))
        })
        break
      case 'turn.status':
        if (sid) this.setTurn(sid, p)
        break
      case 'delta.tool_started':
        this.touch(sid, (s) => {
          const m = this.msg(s, p.message_id)
          m.tools = [...(m.tools || []), { tool_call_id: p.tool_call_id, name: p.name, args: p.args, ...(p.web ? { web: p.web } : {}), ...(p.doing ? { doing: p.doing } : {}), ...(p.label ? { label: p.label } : {}), ...(typeof p.step === 'number' ? { step: p.step } : {}), status: 'running', started_at: e.ts_ms }]
          m.stepping = true
        })
        break
      case 'delta.tool_progress':
        // 长工具（phone.use）每走一步换一句活动行：「第 3 步 · 美团 · 点了「订单」」
        if (typeof p.doing === 'string' && p.doing) this.touch(sid, (s) => {
          const m = this.msg(s, p.message_id)
          m.tools = (m.tools || []).map((t) => (t.tool_call_id === p.tool_call_id && t.status === 'running' ? { ...t, doing: p.doing } : t))
        })
        // 手机任务卡：这次调用已经回了（要你选、要你批）任务也还在走，卡照样跟着变
        if (p.phone && typeof p.phone.run_id === 'string') this.touch(sid, (s) => {
          const m = this.msg(s, p.message_id)
          m.tools = (m.tools || []).map((t) => (t.tool_call_id === p.tool_call_id ? { ...t, phone: mergeCard(t.phone, p.phone) } : t))
        })
        break
      case 'delta.tool_completed':
        this.touch(sid, (s) => {
          const stage = this.turns.get(this.key(sid))
          if (stage?.phase === 'tool' && p.tool_call_id && stage.tool_call_id === p.tool_call_id) this.turns.delete(this.key(sid))
          const m = this.msg(s, p.message_id)
          m.tools = (m.tools || []).map((t) => (t.tool_call_id === p.tool_call_id ? { ...t, status: p.status || 'ok', summary: p.summary, web: p.web ?? t.web, phone: p.phone ? mergeCard(t.phone, p.phone) : t.phone, label: p.label || t.label, step: p.step ?? t.step, ended_at: e.ts_ms } : t))
          if (!m.tools.some((t) => t.tool_call_id === p.tool_call_id)) m.tools.push({ tool_call_id: p.tool_call_id, name: p.name, status: p.status || 'ok', summary: p.summary, ...(p.web ? { web: p.web } : {}), ...(p.phone ? { phone: p.phone } : {}), ...(p.label ? { label: p.label } : {}), ...(typeof p.step === 'number' ? { step: p.step } : {}), ended_at: e.ts_ms })
        })
        break
      case 'delta.presentation':
        this.touch(sid, (s) => {
          // 浏览器任务卡在回复还没把它绑到消息上时就会推进度（host_message_id 为 null）：没有宿主就只按 presentation_id 全会话找，
          // 不能用 msg() 兜底建消息——那会塞进一条 message_id 为 undefined 的空消息，Chat 页 `message_id.startsWith` 直接抛错整页变「没加载出来」（冒烟 445975 W4）
          const host: string | undefined = p.host_message_id || p.message_id || undefined
          if (p.update) {
            // 已有卡状态变化（option 被选中、浏览器任务进度）：按 presentation_id 替换；找不到所在消息就全会话找
            const patch = (x: Message) => ({ ...x, presentations: x.presentations.map((y) => y.presentation_id === p.presentation_id ? { ...y, data: p.data ?? y.data, state: p.state ?? y.state } : y) })
            const i = host ? s.messages.findIndex((x) => x.message_id === host) : -1
            if (i >= 0 && s.messages[i].presentations.some((x) => x.presentation_id === p.presentation_id)) s.messages[i] = patch(s.messages[i])
            else s.messages = s.messages.map((x) => x.presentations.some((y) => y.presentation_id === p.presentation_id) ? patch(x) : x)
          } else if (host) {
            const m = this.msg(s, host)
            if (!m.presentations.some((x) => x.presentation_id && x.presentation_id === p.presentation_id))
              m.presentations = [...m.presentations, { presentation_id: p.presentation_id, kind: p.kind, data: p.data, state: p.state }]
          }
        })
        break
      case 'delta.message_done':
        if (this.deleted.has(p.message_id)) break
        const slashNote = !!(p.slash_note || p.meta?.slash_note)
        const slashNoteCommandId = slashNote ? (typeof p.command_id === 'string' ? p.command_id : (typeof p.meta?.slash_command_id === 'string' ? p.meta.slash_command_id : '')) : ''
        if (slashNoteCommandId) this.markSlashSettled(slashNoteCommandId)
        // 持久终态：丢掉临时内容，以持久历史校准（最后的临时帧丢了也一样）
        this.closeStream(p.message_id)
        if (sid) void this.load(sid).catch(() => {}) // 先保留终态正文，重连后再校正
        // text：Core 回复结束后改过正文（签名 emoji 兜底），用全文替换已流出的文本
        // reply_to（对象）：这条回复引用了较早的消息（B:react-core），气泡上方补画引用条（RU-Q5）
        this.stopMarked.delete(p.message_id)
        // status=tool_calls：这一步接着跑工具（Core 先发 message_done 再发 tool_started），活动行留着，回合结束时再收
        this.touch(sid, (s) => {
          const m = this.msg(s, p.message_id); m.streaming = false; m.stepping = p.status === 'tool_calls'; if (typeof p.text === 'string') m.text = p.text; if (p.reply_to && typeof p.reply_to === 'object') m.reply_to = p.reply_to; const src = sourceOf(p); if (src) m.model_source = src
          if (p.status === 'cancelled' && m.text) m.status = 'interrupted'
          if (slashNote) {
            const commandId = slashNoteCommandId
            if (commandId) s.messages = s.messages.filter((x) => !(x.role === 'user' && x.message_id.startsWith('local_') && x.cmid === commandId))
            if (commandId) this.tagSlashNote(m, commandId)
            const otherLive = s.messages.some((x) => x.streaming && x.role === 'assistant' && x.message_id !== p.message_id)
            s.pendingSlash = null; s.compacting = false
            if (!otherLive) s.streaming = false
          }
        })
        break
      case 'delta.message_patch':
        // 终态之后的元数据变化：不是终态，不关闭也不重开消息；有 text 时替换正文
        if (this.deleted.has(p.message_id)) break
        this.patchMsg(p.message_id, (m) => {
          const src = sourceOf(p)
          return { ...m, ...(typeof p.text === 'string' ? { text: p.text } : {}), ...(p.reply_to && typeof p.reply_to === 'object' ? { reply_to: p.reply_to } : {}), ...(src ? { model_source: src } : {}) }
        })
        break
      case 'delta.turn_done': {
        // 整条投递的结束帧可能带上一轮的 turn_id，不能拿它结算前台回复。
        if (p.source && !p.origin) break
        const quiet = !!(this.hasStatus && QUIET.has(p.origin))
        const key = sid ? this.key(sid) : ''
        // 回复中途才打开的会话（刷新、从别处切回来）：开头那段没收到，结束后补拉一次历史（sidechat S-11）
        if (sid && !this.sawStart.has(key) && this.get(sid).loaded && !quiet) this.load(key === MAIN ? MAIN : sid).catch(() => {})
        const aliases = [p.turn_id, p.user_message_id, p.message_id, p.reply_to_message_id].filter((x): x is string => typeof x === 'string' && !!x)
        const removed: string[] = []
        let remaining = 0
        if (sid && !quiet) {
          const set = this.turnSet(sid)
          for (const a of aliases) {
            const canon = this.resolveTurn(sid, a) || a
            // 只收到结束帧也记住该编号，迟到的修订回执不能再把它当新轮。
            if (set.size && !set.has(canon)) this.turnAlias.get(key)?.set(a, canon)
            if (set.delete(canon) && !removed.includes(canon)) removed.push(canon)
          }
          if (!aliases.length && set.size === 1) {
            const only = [...set][0]
            set.delete(only); removed.push(only)
          }
          remaining = set.size
          if (remaining === 0 && this.sawStart.has(key)) this.sawStart.delete(key)
          if (remaining === 0) {
            this.turns.delete(key)
            this.waitNotes.delete(key)
          } else if (removed.length && this.turns.get(key)?.phase === 'writing' &&
            !this.get(sid).messages.some(m => m.streaming && m.text && !removed.includes(this.msgTurn.get(m.message_id) || ''))) {
            // writing 是会话级信号。写完的那轮退出后，尚未出字的并发回复回到分析阶段。
            this.turns.delete(key)
          }
          for (const id of this.streams.list()) {
            if (this.key(id.session_id) === key && (!remaining || removed.includes(this.msgTurn.get(id.message_id) || id.turn_id))) this.closeStream(id.message_id)
          }
        } else if (sid && quiet) {
          remaining = this.turnSet(sid).size
        }
        // 只结算属于自身 turn 的消息：并发兄弟流的消息保持 streaming / stepping 原样。
        const scopeIds = new Set<string>()
        if (sid && !quiet && remaining > 0 && removed.length) {
          for (const [mid, tok] of this.msgTurn) if (removed.includes(tok)) scopeIds.add(mid)
          const stage = this.turns.get(key)
          if (stage?.phase === 'tool' && stage.tool_call_id && this.get(sid).messages.some(m =>
            scopeIds.has(m.message_id) && m.tools?.some(t => t.tool_call_id === stage.tool_call_id))) this.turns.delete(key)
        }
        this.touch(sid, (s) => {
          const allScope = !quiet && remaining === 0
          const inScope = (m: Message) => allScope || scopeIds.has(m.message_id)
          // 后台回合（投递 / handoff）的收尾不动用户这一轮的状态
          if (!quiet) {
            // 同轮正常完成先于停止回执，撤掉该轮的乐观标记，另一轮结束不影响它。
            if (p.status !== 'cancelled') {
              if (s.note?.kind === 'stopped' && (aliases.includes(s.note.after) || !aliases.length && !remaining)) s.note = null
              s.messages = s.messages.map(m => inScope(m) && this.stopMarked.has(m.message_id) && m.status === 'interrupted' ? { ...m, status: undefined } : m)
            }
            // pendingSlash / compacting 不能挡住 turn_done 清理：最后一条 turn_done 收口，或在兄弟还在跑时也只清理已经结束的状态。
            s.pendingSlash = null
            s.compacting = false
            if (remaining === 0) {
              s.streaming = false; s.stopping = false
              if (s.activity === 'working' || (p.status === 'cancelled' && !s.background)) s.activity = 'idle'
            } else s.streaming = true
          }
          const wasStreaming = new Set(s.messages.filter((m) => m.streaming && m.role === 'assistant').map((m) => m.message_id))
          if (!quiet && remaining === 0) {
            s.messages.forEach((m) => this.stopMarked.delete(m.message_id)); if (sid) this.stopMarked.delete(`turn:${key}`)
          }
          if (p.status === 'cancelled' && !quiet) s.messages = s.messages.map((m) => (inScope(m) && live(m) ? stopTools(m) : m))
          s.messages = s.messages.map((m) => (inScope(m) ? settle(m) : m))
          // 会话忙没发出去的那条：这一轮说完了，改成可以重发（E27）
          if (!quiet && remaining === 0) { const busy = busyText(); s.messages = s.messages.map((m) => (m.error === busy ? { ...m, error: tr('没发出去') } : m)) }
          if (!quiet) {
            const ended = turnEndNote(s.messages, p, wasStreaming, s.note ?? null)
            s.messages = ended.messages; s.note = ended.note
          }
        })
        break
      }
      case 'delta.compaction_started':
        this.touch(sid, (s) => { s.compacting = true })
        break
      case 'delta.compaction_done':
        this.touch(sid, (s) => {
          s.compacting = false
          if (s.pendingSlash) {
            s.pendingSlash = null
            if (!s.messages.some((m) => m.streaming && m.role === 'assistant')) s.streaming = false
          }
        })
        break
      case 'agent.status':
        if (sid) {
          this.hasStatus = true
          if (typeof p.note === 'string' && p.note && p.activity === 'working') this.waitNotes.set(this.key(sid), p.note)
          else this.waitNotes.delete(this.key(sid))
          if (p.turn && p.activity && p.activity !== 'idle') this.turns.set(this.key(sid), p.turn)
          this.setStatus(sid, p.activity || 'idle', p.background || 0)
        }
        break
      case 'bot_message':
        if (p.message_id && p.title && p.source !== 'reply') this.botTitles.set(p.message_id, p.title) // handoff 回合的回复是普通气泡，不断开分组
        if (this.sessions.has(this.key(sid))) this.load(this.key(sid) === MAIN ? MAIN : sid!).catch(() => {})
        break
      case 'message.reaction':
        // 任一方心情变化（B:react-core）：reactions 是整组，直接覆盖；本地还有没回的点击时以本地为准，等请求回来再对齐
        if (p.message_id) {
          const mine = this.reactPending.has(p.message_id)
          if (mine && p.by === 'user') break
          const list: Reaction[] | null = Array.isArray(p.reactions) ? p.reactions : null
          this.patchMsg(p.message_id, (m) => {
            const local = (m.reactions || []).filter((r) => r.by === 'user')
            const incoming = list ?? [...(m.reactions || []).filter((r) => r.by !== p.by), ...(p.emoji ? [{ by: p.by, emoji: p.emoji }] : [])]
            const next = mine ? [...local, ...incoming.filter((r) => r.by !== 'user')] : incoming
            // 我这边还有没回的点击：摘要按本地列表同步（色组等请求回来用 Core 的）；否则直接用 Core 给的
            return { ...m, reactions: next, reaction_summary: summaryOf(next, mine ? null : (p.reaction_summary as ReactionSummary | undefined)), reactLive: Date.now() }
          })
        }
        break
      case 'sessions.updated':
        if (p.change === 'deleted' && sid) this.forget(sid)
        // 混合执行同步了云端写的整条消息：不发消息事件，以历史为准重拉
        if (p.change === 'synced' && sid && this.get(sid).loaded) this.load(sid).catch(() => {})
        break
      case 'message.deleted':
        // 单条消息删除（msg-delete）：任一端删的都在这里移除；引用它的块改成「消息已删除」
        if (p.message_id) this.dropMsg(p.message_id)
        if (p.message_id && sid && this.get(sid).queue.some((x) => x.message_id === p.message_id)) this.qTouch(sid, (q) => q.filter((x) => x.message_id !== p.message_id))
        break
      case 'chat.cleared':
        // 清空对话（任一端清的、或撤销）：在线的端马上变成清空后的样子
        if (sid) this.applyCleared(p as ClearResult)
        break
      case 'chat.queue.updated':
        // 排队列表整份覆盖（T-019）；本端还没收到 ack 的、没进去的留在末尾
        if (sid && Array.isArray(p.items)) this.touch(sid, (s) => {
          // 队列事件可能早于 chat.stream ACK 到达：按 cmid 认领 messages 里的本地乐观气泡（以及它的引用 / 附件），
          // 然后把它从 messages 移走，保证同一条只在 queue 一处出现。
          const bubbles = new Map<string, Message>()
          for (const m of s.messages) if (m.role === 'user' && m.cmid) bubbles.set(m.cmid, m)
          const coreItems: QueueItem[] = (p.items as QueueItem[]).map((it) => {
            const b = bubbles.get(it.message_id) ?? (it.cmid ? bubbles.get(it.cmid) : undefined)
            if (!b) return it
            return {
              ...it,
              ...(b.quote ? { quote: b.quote } : {}),
              ...(b.attachments?.length ? { attachments: b.attachments } : {}),
              ...(b.cmid ? { cmid: b.cmid } : {}),
              key: b.message_id,
            }
          })
          s.queue = mergeQueue(s.queue, coreItems)
          const ids = new Set(s.queue.map((x) => x.message_id))
          const claimedCmids = new Set(coreItems.flatMap((x) => [x.message_id, x.cmid].filter((v): v is string => !!v)))
          s.messages = s.messages.filter((m) => !ids.has(m.message_id) && !(m.role === 'user' && !!m.cmid && claimedCmids.has(m.cmid)))
        })
        break
      case 'chat.steer.updated':
        // 排着的话并不并进这一轮 / 转给的任务收没收到：状态以 Core 为准，消息下的小字和托盘那一行跟着变（CONTRACT chat.steer.updated）
        if (sid && p.message_id && p.steer?.state) {
          this.patchMsg(p.message_id, (m) => ({ ...m, steer: p.steer }))
          if (this.get(sid).queue.some((x) => x.message_id === p.message_id)) this.qTouch(sid, (q) => q.map((x) => (x.message_id === p.message_id ? { ...x, delivery: p.steer.target && p.steer.state === 'queued' ? 'steer' : 'queue' } : x)))
        }
        break
      case 'presentation.deleted':
        // 删了消息里的一张卡：只拿掉这张，消息其余部分不动（按卡 id 找，直播时卡可能还挂在本地另一个 id 上）
        if (p.presentation_id) this.dropCard(p.presentation_id)
        break
      case 'approval.requested':
      case 'approval.decided':
      case 'approval.later': // 到点时你不在：这张卡转成「待你批准」，仍可批准 / 拒绝 / 不用了
        if (!p.auto && p.card) this.putApprovals([p]) // 自动放行的审计事件不出卡
        break
      case 'approval.deleted': // 任一端删了一张已结束的审批卡：整张拿掉
        if (p.approval_id) this.dropApproval(p.approval_id)
        break
      case '_disconnected':
        this.streamRequests.clear(); this.streamPending.clear()
        break
      case '_connected':
        this.streamRequests.clear(); this.streamPending.clear()
        this.activeTurns.clear(); this.msgTurn.clear(); this.turnAlias.clear()
        // 断线期间已结束的流不再订阅，否则历史先返回时 showStream 会把旧回合重新点亮。
        if (Array.isArray(p.active_streams)) {
          const active = new Set(p.active_streams.map((id: StreamIdentity) => id.message_id))
          for (const id of this.streams.list()) if (!active.has(id.message_id)) this.closeStream(id.message_id)
        }
        for (const identity of p.active_streams ?? []) this.startStream(identity)
        for (const identity of this.streams.list()) void this.snapshotStream(identity.message_id)
        // 端能渲染的卡（cards-widgets §2.6）：Core 只记录；只报渲染能力，不注册成设备节点
        this.c.request('client.register_capabilities', { client_id: this.c.session.node_id, platform: 'web', capabilities: { rendering: { supported_presentations: SUPPORTED_PRESENTATIONS, supported_inline_presentations: ['option'] } } }).catch(() => {})
        // 工作状态整体以 hello_ok.status 快照为准（Core 重启 / reset 后不挂着「努力工作中」）
        if (Array.isArray(p.status)) {
          this.hasStatus = true
          this.waitNotes = new Map(p.status.filter((x: any) => typeof x.note === 'string' && x.note && x.activity === 'working').map((x: any) => [this.key(x.session_id), x.note]))
          this.turns = new Map(p.status.filter((x: any) => x.turn && x.activity && x.activity !== 'idle').map((x: any) => [this.key(x.session_id), x.turn]))
          const snap = new Map<string, { activity: Activity; background: number }>(p.status.map((x: any) => [this.key(x.session_id), x]))
          for (const [k, s] of this.sessions) {
            const x = snap.get(k)
            const busy = !!x && x.activity !== 'idle'
            if (!busy) this.clearTurns(k)
            // 已空闲的会话：每条消息的流式光标也收起（Core 重启丢了回合时等不到 turn_done，同 setStatus）；
            // 重连后旧的 compacting 状态一律清掉，避免永久停在「正在整理较早的对话…」。
            this.sessions.set(k, { ...s, activity: x?.activity ?? 'idle', background: x?.background ?? 0, streaming: busy, stopping: false, compacting: false, ...(busy ? {} : { messages: s.messages.map(settle) }) })
          }
          for (const [k, x] of snap) if (!this.sessions.has(k)) this.sessions.set(k, { ...this.get(k), activity: x.activity, background: x.background, streaming: x.activity !== 'idle', compacting: false })
          this.emit()
        }
        // 重连：不管有没有状态快照，先清掉残留的整理中状态。
        if (!Array.isArray(p.status)) {
          let dirty = false
          for (const [k, s] of this.sessions) if (s.compacting) { this.sessions.set(k, { ...s, compacting: false }); dirty = true }
          if (dirty) this.emit()
        }
        // 主聊天 session_id 以 sessions.list 里 kind=main 为准
        this.c.request<{ sessions: { session_id: string; kind: string }[] }>('sessions.list').then((r) => {
          const m = r.sessions?.find((x) => x.kind === 'main')
          if (m && m.session_id !== this.mainId) {
            const stray = this.sessions.get(m.session_id); this.sessions.delete(m.session_id)
            this.setMain(m.session_id)
            if (stray) this.load(MAIN).catch(() => {})
            this.emit()
          }
        }).catch(() => {})
        this.c.request<{ approvals: Approval[] }>('approvals.list').then((r) => { this.reconcilePending(r.approvals || []) }).catch(() => {})
        // 只重拉主聊天、打开着的和还在回复的会话（回复中的要用 chat.history 的半截快照对齐）；其余标成未加载，打开时再拉
        for (const [k, s] of this.sessions) {
          if (k === MAIN || k === this.active || s.streaming || s.activity !== 'idle' || s.messages.some((m) => m.streaming)) this.load(k).catch(() => {})
          else if (s.loaded && k !== DRAFT) this.sessions.set(k, { ...s, loaded: false })
        }
        for (const id of this.reactQueued) this.flushReact(id) // 断网时点的心情：重连后补发
        this.reactQueued.clear()
        break
    }
  }

  /** 手机任务卡此刻的样子（phone.tasks.watch 的回包）：换到这件事最新那次 phone.use 上 */
  phoneCard(sid: string | null, d: PhoneCardData) {
    this.touch(sid, (s) => {
      for (let i = s.messages.length - 1; i >= 0; i--) {
        const m = s.messages[i]
        const j = (m.tools || []).map((t) => t.phone?.run_id).lastIndexOf(d.run_id)
        if (j < 0) continue
        s.messages[i] = { ...m, tools: m.tools!.map((t, k) => (k === j ? { ...t, phone: mergeCard(t.phone, d) } : t)) }
        return
      }
    })
  }

  /** 卡片作答的回执（chat.option.select / chat.list.select / 自由输入，形状同 chat.stream 的 ack）：换掉本地气泡的 id 并记成 cmid
   *  （重发沿用同一个编号、重拉历史按它去重），这一轮还在跑时 Core 把这句话排进队列（ack 另带 queued）——那条挪进排队列表，不画在聊天里。
   *  ack 之前 Core 已经推过 delta.message_start 的（本端那条气泡已被按文字认领、id 换过）这里什么都不做。 */
  private ackCard(sid: string | null, localId: string, text: string, r: { message_id?: string | null; queued?: boolean }) {
    const real = r.message_id
    if (!real) return
    this.touch(sid, (s) => {
      const mine = s.messages.some((m) => m.message_id === localId)
      if (r.queued) {
        if (mine) s.messages = s.messages.filter((m) => m.message_id !== localId)
        if (!s.queue.some((x) => x.message_id === real)) s.queue = [...s.queue, { message_id: real, text, cmid: real }]
        return
      }
      if (mine) s.messages = s.messages.map((m) => (m.message_id === localId ? { ...m, key: localId, message_id: real, cmid: real } : m))
    })
  }

  /** 一键选项：乐观设选中态 → chat.option.select；失败回滚 */
  async selectOption(sid: string | null, pid: string, index: number, text: string, optionId?: string) {
    const setState = (st: Presentation['state']) => this.touch(sid, (s) => {
      s.messages = s.messages.map((m) => m.presentations.some((p) => p.presentation_id === pid) ? { ...m, presentations: m.presentations.map((p) => p.presentation_id === pid ? { ...p, state: st } : p) } : m)
    })
    // 手机任务卡上的按钮也过主模型（M49）：卡在主模型把动作送进任务之后才变成已选（Core 推 delta.presentation），点的这一下不自己画成已选，失败了仍可点
    const phoneCard = this.get(sid).messages.some((m) => m.presentations.some((p) => p.presentation_id === pid && !!(p.data as { phone?: unknown } | undefined)?.phone))
    if (!phoneCard) setState({ selectedText: text, selectedIndex: index })
    const local: Message = { message_id: 'local_' + Date.now(), role: 'user', text, presentations: [], created_at: Date.now() }
    this.touch(sid, (s) => { s.messages.push(local); s.streaming = true })
    try {
      const params: Record<string, unknown> = optionId ? { option_id: optionId } : { presentation_id: pid, index }
      const realSid = sid === MAIN ? this.mainId : sid
      if (realSid) params.session_id = realSid
      const r = await this.c.request<{ message_id?: string | null; queued?: boolean; state: Presentation['state'] }>('chat.option.select', params)
      if (r?.state && !phoneCard) setState(r.state)
      this.ackCard(sid, local.message_id, text, r ?? {})
    } catch (e) {
      // already_selected：别处已经选过，Core 先推了 delta.presentation（服务端 state），这里不回滚成可选（CONTRACT）
      if (!phoneCard && !(e instanceof CoreError && e.code === 'already_selected')) setState(null)
      this.touch(sid, (s) => { s.streaming = false; s.messages = s.messages.filter((m) => m !== local && m.message_id !== local.message_id) })
      throw e
    }
  }

  /** 自由输入（Core 的 data.free_input）：乐观插一条用户气泡 → chat.option.select 的 {presentation_id, text} 形态；
   *  老 Core 不认这种形态（bad_request）就回滚本地气泡、退回普通聊天发送，这句回答照样进会话（不抛错） */
  async selectOptionText(sid: string | null, pid: string, text: string): Promise<void> {
    const local: Message = { message_id: 'local_' + Date.now(), role: 'user', text, presentations: [], created_at: Date.now() }
    this.touch(sid, (s) => { s.messages.push(local); s.streaming = true })
    try {
      const params: Record<string, unknown> = { presentation_id: pid, text }
      const realSid = sid === MAIN ? this.mainId : sid
      if (realSid) params.session_id = realSid
      const r = await this.c.request<{ message_id?: string | null; queued?: boolean; state: Presentation['state'] }>('chat.option.select', params)
      const st = r?.state
      if (st) this.touch(sid, (s) => {
        s.messages = s.messages.map((m) => m.presentations.some((p) => p.presentation_id === pid) ? { ...m, presentations: m.presentations.map((p) => p.presentation_id === pid ? { ...p, state: st } : p) } : m)
      })
      this.ackCard(sid, local.message_id, text, r ?? {})
    } catch (e) {
      this.touch(sid, (s) => { s.streaming = false; s.messages = s.messages.filter((m) => m !== local && m.message_id !== local.message_id) })
      // 老 Core 没有 text 形态：这句自由回答按普通聊天消息发出去（send 自己建乐观气泡、自己报错）
      if (e instanceof CoreError && e.code === 'bad_request') { await this.send(sid, text); return }
      throw e
    }
  }

  /** 清单卡点一项（cards-widgets §5.3）：乐观打勾（无 selectedAt = 发送中）→ chat.list.select；失败回滚 */
  async selectList(sid: string | null, pid: string, index: number, text: string) {
    const setState = (st: Presentation['state']) => this.touch(sid, (s) => {
      s.messages = s.messages.map((m) => m.presentations.some((p) => p.presentation_id === pid) ? { ...m, presentations: m.presentations.map((p) => p.presentation_id === pid ? { ...p, state: st } : p) } : m)
    })
    setState({ selectedText: text, selectedIndex: index })
    const local: Message = { message_id: 'local_' + Date.now(), role: 'user', text, presentations: [], created_at: Date.now() }
    this.touch(sid, (s) => { s.messages.push(local); s.streaming = true })
    try {
      const params: Record<string, unknown> = { presentation_id: pid, index }
      const realSid = sid === MAIN ? this.mainId : sid
      if (realSid) params.session_id = realSid
      const r = await this.c.request<{ message_id?: string | null; queued?: boolean; state: Presentation['state'] }>('chat.list.select', params)
      if (r?.state) setState(r.state)
      this.ackCard(sid, local.message_id, text, r ?? {})
    } catch (e) {
      // already_selected：别处已经选过，Core 先推了 delta.presentation（服务端 state），这里不回滚成可选（CONTRACT）
      if (!(e instanceof CoreError && e.code === 'already_selected')) setState(null)
      this.touch(sid, (s) => { s.streaming = false; s.messages = s.messages.filter((m) => m !== local && m.message_id !== local.message_id) })
      throw e
    }
  }

  // ---- 心情（RU-E3）：每人每条最多一个；乐观更新 → messages.react {message_id, emoji|null}；以返回的 reactions 为准，失败回滚 ----
  private reactPending = new Map<string, { want: string | null; before: Reaction[]; inflight: boolean; onFail?: () => void }>()
  private reactQueued = new Set<string>()

  /** 在所有已加载会话里找这条消息并改它（message.reaction 可能落在没打开的会话） */
  private patchMsg(id: string, f: (m: Message) => Message) {
    for (const [k, s] of this.sessions) {
      const i = s.messages.findIndex((m) => m.message_id === id)
      if (i < 0) continue
      const messages = [...s.messages]; messages[i] = f(messages[i])
      this.sessions.set(k, { ...s, messages }); this.emit(); return true
    }
    return false
  }
  private findMsg(id: string) { for (const s of this.sessions.values()) { const m = s.messages.find((x) => x.message_id === id); if (m) return m } return undefined }

  /** 用户给某条消息点心情：emoji 是最终值（null = 撤销；「点同一个撤销」由调用方用 nextReaction 算好） */
  react(mid: string, emoji: string | null, onFail?: () => void, tone?: ReactionTone | null) {
    const m = this.findMsg(mid); if (!m) return
    const cur = this.reactPending.get(mid)
    const before = cur ? cur.before : (m.reactions || [])
    this.reactPending.set(mid, { want: emoji, before, inflight: cur?.inflight ?? false, onFail })
    this.patchMsg(mid, (x) => { const next = [...(x.reactions || []).filter((r) => r.by !== 'user'), ...(emoji ? [{ by: 'user' as const, emoji, tone: tone ?? null }] : [])]; return { ...x, reactions: next, reaction_summary: summaryOf(next), reactLive: emoji ? Date.now() : x.reactLive } })
    if (!cur?.inflight) this.flushReact(mid) // 连点：上一个请求没回时只改本地，回来后再发最终值
  }

  private async flushReact(mid: string) {
    const p = this.reactPending.get(mid); if (!p) return
    const want = p.want
    p.inflight = true
    try {
      const r = await this.c.request<{ reactions?: Reaction[]; reaction_summary?: ReactionSummary }>('messages.react', { message_id: mid, emoji: want })
      const now = this.reactPending.get(mid)
      if (now && now.want !== want) { now.inflight = false; now.before = r?.reactions ?? now.before; this.flushReact(mid); return }
      this.reactPending.delete(mid)
      if (Array.isArray(r?.reactions)) this.patchMsg(mid, (x) => ({ ...x, reactions: r.reactions!, reaction_summary: summaryOf(r.reactions!, r.reaction_summary) }))
    } catch (e: any) {
      if (e?.code === 'offline') { p.inflight = false; this.reactQueued.add(mid); return } // 离线：排队等重连
      this.reactPending.delete(mid)
      this.patchMsg(mid, (x) => ({ ...x, reactions: p.before, reaction_summary: summaryOf(p.before) }))
      p.onFail?.()
    }
  }

  // ---- 删除（msg-delete）：确认后 messages.delete；成功就本地移除，不等事件（事件到了再移一次也无妨） ----
  private dropMsg(id: string) {
    this.deleted.add(id)
    this.closeStream(id, true)
    let hit = true // 引用条可能指着它（不在任何已加载的列表里也要通知）
    for (const [k, st] of this.sessions) {
      const refs = st.messages.some((m) => m.message_id === id || quoteTarget(m) === id)
      if (!refs) continue
      hit = true
      const messages = st.messages.filter((m) => m.message_id !== id).map((m) => (quoteTarget(m) === id
        ? { ...m, quote: undefined, reply_to: { message_id: id, role: undefined, excerpt: '', missing: true, deleted: true } } : m))
      this.sessions.set(k, { ...st, messages })
    }
    if (hit) this.emit()
  }

  /** 删一条消息；失败抛出（调用方按 code 出提示） */
  async deleteMessage(mid: string) {
    await this.c.request('messages.delete', { message_id: mid })
    this.dropMsg(mid)
  }

  private dropCard(pid: string) {
    let hit = false
    for (const [k, st] of this.sessions) {
      if (!st.messages.some((m) => m.presentations.some((x) => x.presentation_id === pid))) continue
      hit = true
      this.sessions.set(k, { ...st, messages: st.messages.map((m) => ({ ...m, presentations: m.presentations.filter((x) => x.presentation_id !== pid) })) })
    }
    if (hit) this.emit()
  }

  /** 删消息里的卡（同一条删除链路，messages.delete 带 presentation_id）；气泡删空了 Core 整条删（message_deleted） */
  async deleteCards(mid: string, pids: string[]) {
    for (const pid of pids) {
      const r = await this.c.request<{ message_deleted?: boolean }>('messages.delete', { message_id: mid, presentation_id: pid })
      if (r?.message_deleted) { this.dropMsg(mid); return }
      this.dropCard(pid)
    }
  }

  /** 定位消息：不在已加载历史里就往前翻页，直到找到或到头；清空过的会话翻到分界点还没找到，改成连清空前的一起往回找（搜索结果点进来） */
  async locate(sid: string | null, mid: string) {
    for (let n = 0; n < 20; n++) {
      const s = this.get(sid)
      if (s.messages.some((m) => m.message_id === mid)) return true
      if (s.loaded && !s.hasMore) {
        if (!s.clearedAt || s.wide) return false
        this.touch(sid, (x) => { x.wide = true })
        await this.load(sid)
        continue
      }
      await this.load(sid, s.loaded ? this.oldest(sid) : undefined)
    }
    return false
  }

  /** 往前翻页的游标：最早一条不是「清空前没办完的事」的消息（那几条排在最上面，但时间在分界点之前） */
  oldest(sid: string | null) { const ms = this.get(sid).messages; return (ms.find((m) => !m.kept) ?? ms[0])?.message_id }

  /** 看完清空前的消息、回到聊天：只留清空后的（和「清空前还没办完的事」） */
  narrow(sid: string | null) {
    const s = this.get(sid)
    if (!s.wide) return
    this.touch(sid, (x) => { x.wide = false })
    this.load(sid).catch(() => {})
  }

  canClear(sid: string | null) { return this.get(sid).clearedAt !== undefined }

  clearPreview(sid: string | null) {
    return this.c.request<{ busy: boolean; queued: number; open: number }>('chat.clear.preview', { session_id: this.real(sid) })
  }

  async clearChat(sid: string | null) {
    const r = await this.c.request<ClearResult>('chat.clear', { session_id: this.real(sid) })
    this.applyCleared(r)
    return r
  }

  async undoClear(sid: string | null, clearId: string) {
    const r = await this.c.request<ClearResult>('chat.clear.undo', { session_id: this.real(sid), clear_id: clearId })
    this.applyCleared(r)
    return r
  }

  /** 清空 / 撤销（本端的返回或任一端的 chat.cleared，重复到达无害）：清空 = 去掉分界点之前的（还在本机发送中的、没办完的事不动）；撤销 = 重拉 */
  private applyCleared(p: ClearResult) {
    const sid = p.session_id
    if (!sid) return
    if (this.key(sid) === MAIN) invalidateFirstScreenCache()
    if (p.undone) {
      this.touch(sid, (s) => { s.clearedAt = p.cleared_at ?? null; s.clearId = p.clear_id ?? null; s.wide = false; s.undoUntil = Date.now() + (p.undo_left_ms ?? 0) })
      if (this.get(sid).loaded) this.load(sid).catch(() => {})
      return
    }
    const at = p.cleared_at ?? 0
    const kept = new Set(p.kept ?? [])
    const isKept = (m: Message) => kept.has(m.message_id.replace(/:tools$/, ''))
    this.touch(sid, (s) => {
      s.clearedAt = at; s.clearId = p.clear_id; s.wide = false; s.hasMore = false; s.note = null; s.undoUntil = Date.now() + (p.undo_left_ms ?? 0)
      s.messages = keptFirst(s.messages.filter((m) => m.message_id.startsWith('local_') || epochMs(m.created_at) > at || isKept(m))
        .map((m) => (isKept(m) ? { ...m, cleared: true, kept: true } : m)))
    })
    const have = new Set(this.get(sid).messages.map((m) => m.message_id))
    if ([...kept].some((id) => !have.has(id)) && this.get(sid).loaded) this.load(sid).catch(() => {}) // 没办完的那条本地没加载到：重拉一次
  }

  /** 审批卡（cards-approval）：按 id 合并；已决定的留在列表里显示状态行 */
  private putApprovals(list: Approval[]) {
    if (!list.length) return
    const m = new Map(this.approvals.map((a) => [a.approval_id, a]))
    for (const a of list) if (a?.approval_id && a.card && !this.goneApprovals.has(a.approval_id)) m.set(a.approval_id, { ...m.get(a.approval_id), ...a })
    this.approvals = [...m.values()].sort((x, y) => (x.created_at ?? 0) - (y.created_at ?? 0)); this.emit()
  }

  /** 重连后对账：本地还是待批、但 Core 待批列表里已没有的卡，是断线期间被别处决定或过期的；
   *  按它们所在会话重拉一次（带 session_id 会返回已决定状态），拉到的覆盖本地，拉不到的从列表里去掉 */
  private reconcilePending(list: Approval[]) {
    const live = new Set(list.map((a) => a.approval_id))
    const stale = this.approvals.filter((a) => a.status === 'pending' && !live.has(a.approval_id))
    this.putApprovals(list)
    if (!stale.length) return
    const sids = new Set(stale.map((a) => (a.source?.kind && a.source.kind !== 'chat') || !a.session_id ? MAIN : a.session_id))
    Promise.all([...sids].map((sid) => this.loadApprovals(sid).catch(() => {}))).then(() => {
      const ids = new Set(stale.map((a) => a.approval_id))
      const left = this.approvals.filter((a) => !(ids.has(a.approval_id) && a.status === 'pending'))
      if (left.length !== this.approvals.length) { this.approvals = left; this.emit() }
    })
  }

  /** 会话的审批卡：待批 + 最近已决定（重建状态行） */
  async loadApprovals(sid: string | null) {
    const real = sid === MAIN || !sid ? this.mainId || 'main' : sid
    const r = await this.c.request<{ approvals: Approval[] }>('approvals.list', { session_id: real })
    this.putApprovals(r.approvals || [])
  }

  private dropApproval(id: string) {
    this.goneApprovals.add(id)
    if (!this.approvals.some((a) => a.approval_id === id)) return
    this.approvals = this.approvals.filter((a) => a.approval_id !== id); this.emit()
  }

  /** 删聊天里一张已结束的审批卡（approvals.delete）；还在等批准的 Core 回 pending，失败抛出（调用方按 code 出提示）。不存在（别的端已删）按删掉处理 */
  async deleteApproval(id: string) {
    try { await this.c.request('approvals.delete', { approval_id: id }) }
    catch (e: any) { if (e?.code !== 'not_found') throw e }
    this.dropApproval(id)
  }

  pendingApprovals() { return this.approvals.filter((a) => a.status === 'pending').length }

  /** optionId 是卡上下发的那个选项（option_id）：Core 按它取决定 / 范围 / 寿命；scope 只为老 Core 带着当声明，不自己拼范围 */
  async decide(id: string, decision: string, body?: string, scope?: string, keep?: { index: number; qty: number }[], optionId?: string) {
    try {
      const r = await this.c.request<{ approval?: Approval }>('approval.decide', { approval_id: id, decision, ...(optionId ? { option_id: optionId } : {}), ...(body != null ? { body } : {}), ...(scope ? { scope } : {}), ...(keep ? { keep } : {}) })
      if (r?.approval) this.putApprovals([r.approval])
    } catch (e: any) {
      if (e?.code === 'not_pending') { const a = this.approvals.find((x) => x.approval_id === id); this.loadApprovals(a?.session_id ?? null).catch(() => {}) }
      throw e
    }
  }
}

/** 「清空前还没办完的事」排在最上面，其余保持原来的先后 */
export function keptFirst(list: Message[]): Message[] {
  return list.some((m) => m.kept) ? [...list.filter((m) => m.kept), ...list.filter((m) => !m.kept)] : list
}

/** Core 给的排队列表为准；本端还没收到 ack 的（local）和没进去的（error）接在后面。
 *  去重按 cmid（CONTRACT「chat.history 合并」规则 1）：Core 拿 client_message_id 当 message_id，ack 丢了时本地那条的 id 还是 local_…，按 id 永远对不上 */
export function mergeQueue(mine: QueueItem[], core: QueueItem[]): QueueItem[] {
  const ids = new Set(core.map((x) => x.message_id))
  const keep = new Map<string, QueueItem>()
  for (const x of mine) { keep.set(x.message_id, x); if (x.cmid) keep.set(x.cmid, x) }
  return [...core.map((x) => {
    const old = keep.get(x.message_id)
    const sender = senderOf(x.sender) ?? senderOf(old?.sender)
    const keepTrigger = x.annual_report_trigger === true || !!x.first_screen_id
    return {
      ...withoutSender(x),
      ...(sender ? { sender } : {}),
      ...(old?.quote ? { quote: old.quote } : {}),
      ...(old?.cmid ? { cmid: old.cmid } : {}),
      ...(old?.key ? { key: old.key } : {}),
      ...(keepTrigger && old?.first_screen_id ? { first_screen_id: old.first_screen_id } : {}),
    }
  }),
    ...mine.filter((x) => (x.local || x.error) && !ids.has(x.message_id) && !(x.cmid && ids.has(x.cmid)))]
}

/** 拉回最新一页历史（不带 before）后与本地合并的唯一入口（CONTRACT「chat.history 合并」，用例 proto/vectors/chat-history-merge.json，Android ChatLogic.mergeHistory 同规则）。
 *  页是请求发出那一刻的快照，可能比本地旧；四条规则只看每条消息自己的单调事实，不比较哪个请求更新：
 *  1. 身份用 cmid：本端发出的用户消息在页里找到同 id（= cmid）就用页里的，找不到就留着（不论 ack 回没回）；
 *  2. 终态不倒退：本地已收口（不在 streaming）的消息，页里还标着 streaming 的不采用；
 *  3. 删过的不复活：deleted 里的 id 一律去掉；
 *  4. 更早的已翻页消息保留：页首之前本地已经翻出来的留着（清空分界点之前的除外）。
 *  另外照旧：本地还在流式 / 工具还在跑的、页里没有的留着；本地实时收到的工具耗时、思考、引用、稳定 key 不丢 */
export function mergeHistory(local: Message[], page: Message[], opts: { deleted?: ReadonlySet<string>; clearedAt?: number | null; keepUsers?: boolean } = {}): Message[] {
  const deleted = opts.deleted ?? new Set<string>()
  const pageMsgs = page.filter((m) => !deleted.has(m.message_id))
  const pageIds = new Set(pageMsgs.map((m) => m.message_id))
  const sameAs = new Map<string, Message>() // 页里的 id → 本地对应的那条（同 id，或本地乐观气泡的 cmid）
  for (const m of local) {
    if (pageIds.has(m.message_id)) sameAs.set(m.message_id, m)
    else if (m.cmid && pageIds.has(m.cmid) && !sameAs.has(m.cmid)) sameAs.set(m.cmid, m)
  }
  const firstAt = pageMsgs.length ? local.findIndex((m) => m.message_id === pageMsgs[0].message_id) : -1
  const cut = opts.clearedAt
  const older = (firstAt > 0 ? local.slice(0, firstAt) : [])
    .filter((m) => !deleted.has(m.message_id) && !pageIds.has(m.message_id) && !(m.cmid && pageIds.has(m.cmid)))
    .filter((m) => cut == null || m.kept || m.message_id.startsWith('local_') || epochMs(m.created_at) > cut)
  const merged = pageMsgs.map((h) => {
    const o = sameAs.get(h.message_id)
    if (!o) return h
    if (h.streaming && !o.streaming && o.message_id === h.message_id) return o // 规则 2：过期页里的进行中不覆盖本地已收口的
    let m: Message = { ...h, key: o.key ?? (o.message_id !== h.message_id ? o.message_id : undefined) }
    if (!m.key) delete m.key
    if (o.reasoning?.length && !m.reasoning?.length) m = { ...m, reasoning: o.reasoning } // 旧 Core 的历史不带思考：本地实时收到的留着
    if (o.stepping) m = { ...m, stepping: true, ...(o.tools?.length ? { tools: o.tools } : {}) } // 这一步还在跑工具：历史里没结果的工具不算数，以本地的为准
    else if (o.tools?.length) {
      const lt = o.tools
      m = !m.tools?.length ? { ...m, tools: lt } : { ...m, tools: m.tools.map((t, i) => (lt[i]?.name === t.name ? { ...t, ...(lt[i].started_at !== undefined ? { started_at: lt[i].started_at } : {}), ...(lt[i].ended_at !== undefined ? { ended_at: lt[i].ended_at } : {}), args: t.args ?? lt[i].args, web: t.web ?? lt[i].web, phone: t.phone ?? lt[i].phone, label: t.label ?? lt[i].label, step: t.step ?? lt[i].step, tool_call_id: lt[i].tool_call_id } : t)) }
    }
    // 本地发出时带的引用：Core 还没回 reply_to 对象时保留
    if (o.quote && !(m.reply_to && typeof m.reply_to === 'object')) m = { ...m, quote: o.quote }
    if (o.sender && !m.sender) m = { ...m, sender: o.sender }
    return m
  })
  const claimed = new Set([...sameAs.values()])
  // 页里没有、又不在页首之前的：还在流式 / 跑工具的，和本端发出的用户消息（带 cmid；历史里来的消息不带）。
  // 后者被别处删掉会进 deleted、被清空会落在分界点之前，所以留着不会留错
  const pending = local.filter((m, i) => {
    if (i < Math.max(firstAt, 0) || claimed.has(m) || pageIds.has(m.message_id) || deleted.has(m.message_id)) return false
    if (m.streaming || m.stepping) return true
    if (opts.keepUsers && m.role === 'user') return true
    const clientUser = m.role === 'user' && (!!m.cmid || (!!m.error && m.message_id.startsWith('local_')))
    return clientUser && (cut == null || m.message_id.startsWith('local_') || epochMs(m.created_at) > cut)
  })
  return [...older, ...merged, ...pending]
}

type TurnNote = SessionState['note']
/** delta.turn_done 到了之后端上挂什么提示的唯一入口（CONTRACT「回合结束 → 端上提示」，用例 proto/vectors/chat-turn-end-note.json，Android ChatLogic.turnEndNote 同规则）。
 *  后台回合（origin ∈ QUIET）不动；status=error：最后一条用户消息之后有正文的回复标 failed，没有就在用户消息下挂「失败」说明；
 *  status=cancelled：正在写的那条有正文就标 interrupted，没正文且不是因为发了新消息停的（how ≠ follow_up / interrupt）就挂「已停止」；
 *  status=max_steps：挂在最后一条有正文的回复下。wasStreaming = 收到 turn_done 前还在流式的助手消息 id */
export function turnEndNote(messages: Message[], p: { status?: string; origin?: string; how?: string; turn_id?: string; user_message_id?: string; error_message?: unknown; error?: unknown; paid_ask?: unknown },
  wasStreaming: ReadonlySet<string>, note: TurnNote): { messages: Message[]; note: TurnNote } {
  if (p.status === 'max_steps') {
    const a = [...messages].reverse().find((m) => m.role === 'assistant' && m.text)
    return { messages, note: a ? { kind: 'max_steps', after: a.message_id } : note }
  }
  if (p.origin && QUIET.has(p.origin)) return { messages, note }
  const end = p.status === 'error' ? 'failed' : p.status === 'cancelled' ? 'interrupted' : null
  if (!end) return { messages, note }
  const input = p.user_message_id || p.turn_id
  const lastU = [...messages].reverse().find(m => m.role === 'user' && (!input || m.message_id === input))
  const tail = turnReplies(messages, input || lastU?.message_id).reverse().find(m => m.text)
  if (lastU && end === 'interrupted' && p.how !== 'follow_up' && p.how !== 'interrupt') {
    messages = messages.map(m => m === lastU ? { ...m, stopped: true } : m)
  }
  // 模型调用失败：Core 给了按类型的说明（error_message），原始错误（error）只进「详情」；
  // 传输断线 / 流空闲超时的原始栈噪声换成用户可操作的连接中断说明（原文仍只进详情）。
  const cleaned = end === 'failed' ? cleanTurnFailure(p.error_message, p.error) : {}
  const hasFailure = end === 'failed' && (typeof p.error_message === 'string' || isTransportNoise(p.error))
  const why: { fail_reason?: string; fail_detail?: string; paid_ask?: PaidAsk } = hasFailure
    ? {
        ...(cleaned.reason ? { fail_reason: cleaned.reason } : {}),
        ...(cleaned.detail ? { fail_detail: cleaned.detail } : {}),
        paid_ask: paidAskOf(p.paid_ask),
      }
    : {}
  if (tail && (wasStreaming.has(tail.message_id) || end === 'failed')) return { messages: messages.map((m) => (m === tail ? { ...m, status: end, ...why } : m)), note }
  if (tail || !lastU) return { messages, note }
  if (end === 'failed') return { messages, note: { kind: 'failed', after: lastU.message_id, ...(why.fail_reason ? { reason: why.fail_reason } : {}), ...(why.fail_detail ? { detail: why.fail_detail } : {}), paid_ask: why.paid_ask } }
  // 一个字都没写出来就被停（别的端点了停止、Core 重启收尾）：同本端停止写「已停止」；因为发了新消息 / 立即发送停下的不是用户点的停止，不写
  if (!note && p.how !== 'follow_up' && p.how !== 'interrupt') return { messages, note: { kind: 'stopped', after: lastU.message_id } }
  return { messages, note }
}

/** 拖动 / 方向键：把 id 挪到第 to 位（按挪完的位置算） */
export function moveQueued(ids: string[], id: string, to: number): string[] {
  const from = ids.indexOf(id)
  if (from < 0) return ids
  const rest = ids.filter((x) => x !== id)
  const at = Math.max(0, Math.min(rest.length, to))
  return [...rest.slice(0, at), id, ...rest.slice(at)]
}

/** 排队这一行显示的字：有文字用文字；只有附件写「N 张图片 / N 个文件」 */
export function queueLabel(it: Pick<QueueItem, 'text' | 'attachments'>): string {
  if (it.text.trim()) return it.text
  const atts = it.attachments || []
  const imgs = atts.filter((a) => a.kind === 'image').length
  return imgs === atts.length && imgs ? tr('{0} 张图片', imgs) : tr('{0} 个文件', atts.length)
}

/** 思考增量接到同一段上（按 reasoning_id），没有这段就新开一段 */
export function addThought(list: Reasoning[] | undefined, d: Reasoning): Reasoning[] {
  const cur = list || []
  if (!cur.some((r) => r.reasoning_id === d.reasoning_id)) return [...cur, { ...d, ended_at: null }]
  return cur.map((r) => (r.reasoning_id === d.reasoning_id ? { ...r, text: r.text + d.text, step: r.step ?? d.step, started_at: r.started_at ?? d.started_at } : r))
}

/** 这条消息引用的目标 id（本地乐观引用或 Core 的 reply_to 对象） */
function quoteTarget(m: Message): string | null | undefined {
  if (m.quote) return m.quote.message_id
  return m.reply_to && typeof m.reply_to === 'object' ? m.reply_to.message_id : null
}
