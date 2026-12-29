// 聊天：主要聊天 / 旁聊（标题行 + ‹ 回主要聊天）/ 新旁聊草稿页（#/chat?s=new）；/side、/fork（sidechat）；流式消息（光标 / 三点）、工具卡、presentation、审批、斜杠命令、引用回复、
// 消息操作（心情 / 回复 / 复制，B:react-ui）、跳到最新 + 未读、窗口化渲染 + 向上分页、按 ?m= 定位高亮消息
import './chat.css'
import { createPortal } from 'react-dom'
import { Fragment, Suspense, lazy, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useChat } from '../App'
import { isMacShell } from '../lib/bridge'
import { DRAFT, MAIN, busyText, canResend, loadErrAfter, loadErrHere, loadFailReason, type ChatStore, type LoadErr, type Message, type QueueItem } from '../lib/chat'
import { QueueTray } from '../components/QueueTray'
import { ParticipantSharePanel } from '../components/ParticipantSharePanel'
import { busySendLabel, otherBusySend, steerNote, type BusySend } from '../lib/steer'
import { goOtherEntry } from '../components/OtherEntry'
import { CONN_UI } from '../lib/net'
import { attachNote, toFile, wantsAttach } from '../lib/longText'
import { looksLikeCredential } from '../lib/credentialHint'
import { isDevMode } from '../lib/devMode'
import { useAutoGrow } from '../lib/autoGrow'
import { go, replaceRoute, useConn, useCore, useEvents, useIdentity, useQuery, useRoute } from '../lib/core'
import { toDate, stripTokens } from '../lib/format'
import { tsLabel } from '../lib/clock'
import { anchorApprovals, showAfterClear } from '../lib/approvalAnchor'
import { CardFrame } from '../components/CardFrame'
import { ApprovalFrame, CardShell, PhoneFrame } from '../components/CardShells'
import { labelMute, mergeMenus, parseMenu, presentationMenu, uniqueMenu } from '../lib/cardMenu'
import { undoRow } from '../lib/chatClear'
import { useClearChat } from '../components/ClearChat'
import { attending, onAttentionChange } from '../lib/attention'
import { ChatMarkdown, ImageGrid, UserText, isChatImage, type Img } from '../components/ChatMedia'
import { FilesCtx, type FileRef } from '../lib/fileMentions'
import { TrayCtx, trayOf, assistantReaction, assistantTone, userTone, attachmentsPreview, bodyOf, canDeleteMsg, copyPlain, quoteOf as quoteOfMsg, quotePreview, userReaction, type Quote } from '../lib/reactions'
import { CompactCtx, MessageShell, copyMessage, useCompact, type MsgActs } from '../components/MessageActions'
import { ReactionBadge } from '../components/ReactionBadge'
import { BrowserBanner } from '../components/Browser'
import { usePageHead, usePageMenu } from '../components/TopBar'
import { QuotePreview, ReplyContext } from '../components/ReplyContext'
import type { Presentation, Session } from '../lib/types'
import { trailingTools } from '../lib/webSteps'
import { statusText, traceByShown, type TraceItem } from '../lib/trace'
import { Process, StatusLine, stepLabel } from '../components/Trace'
import { ContextInspector } from '../components/ContextInspector'
import { Icon } from '../components/Icon'
import { PresentationCard, type CardActions } from '../components/Cards'
import { StoppedNote } from '../components/WebSteps'
import { live, runningTool } from '../lib/toolStep'
import { shownMsg, shownPresentation } from '../lib/chatPresentation'
import { ApprovalBatch, ApprovalCard } from '../components/ApprovalCard'
import type { Approval } from '../lib/types'
import { Dialog, ModuleOff, reducedMotion, toast } from '../components/ui'
import { cleanTurnFailure, userMessage } from '../lib/errors'
import { fallbackNote, paidAskButtons, paidAskOf, sourceLine, visionTip, type PaidAsk, type PaidPolicy, type VisionState } from '../lib/modelSource'
import { AttachmentFile, FileBadge, fmtSize, typeName } from '../components/FileCard'
import { ProcessFold } from '../components/ProcessFold'
import { foldCount, isVideoCard, splitProcess } from '../lib/inlineVideo'
import { attach, useDrafts, type Attachment, type Draft } from '../lib/attach'
import { t as tr } from '../lib/i18n'
import { useSoulTyping } from '../lib/soul'
import { TaskLabel } from './TaskTracking'
import { LabelCtx, MsgLabel } from '../components/MsgLabel'
import { discoveryMessage } from '../lib/discovery'
import { PhoneCard, type PhoneCardActions } from '../components/PhoneCard'
import { approvalInPhoneCard, decideInPhone, latestPhoneCards, phoneToolsOf, type PhoneCardData } from '../lib/phoneCard'
import { batchable } from '../lib/ruleCard'
import { deletingHere, doingOf, useSessionActions } from '../components/SessionActions'
import { BotAvatar, StackAvatars } from '../components/BotAvatar'
import { GroupInfo } from '../components/GroupInfo'
import { dismissUsageNotice, usageNoticeSeen, type Group } from '../lib/bots'
import { ExecModeSwitch } from '../components/ExecModeSwitch'
import { cardOff, useModule } from '../lib/modules'
import { queuedFirst, takeFirst } from '../lib/firstSend'
import { micState } from '../lib/voice'
import { blocking, cancel as cancelDictation, clearReason, joinText, reasonText, refresh as refreshDictation, start as startDictation, stop as stopDictation, useDictation } from '../lib/dictation'
import { GatedComposer, ModelGate, NoModelEntry } from '../components/NoModelEntry'
import { useHealthExpiry } from '../components/ModelRecovery'
import { SETUP_ROUTE, needsModel, type ModelsView } from '../lib/modelSetup'
import { CommGroup, CommIdleLine, CommInfoButton, CommInfoDialog, CommOrigin, commOf, commPrefix, isIdle, useCommEnabled } from '../components/Comm'
import type { DetailResult } from '../lib/inspiration'
import { HANDLED_EVENT, dismissCode, findCode, getPendingCode, readClipboardCode, shortCode } from '../lib/shareCode'
import { openInspiration } from '../lib/inspirationNav'
import { BottomFollow, edgeAdjustment, observeGrowth } from '../lib/stickBottom'
import { FirstScreen } from '../components/FirstScreen'
import { InstallPhoneHint } from '../components/InstallHint'
import { BriefBar } from '../components/BriefBar'
import { Delegated } from '../components/Delegated'
import { supplementDraft } from '../lib/delegated'
import { firstScreenExpired, runParams, showFirstScreen } from '../lib/firstScreen'
// WP-3：3 步导览第 3 步（计划 §三 WP-3 / CONTRACT §3.3）：`#/chat` 的预制对话气泡（lib/tourPreview.ts 纯只读）
// 与收尾后的扫码加手机轻卡（只复用本页 InstallPhoneHint 的样式，不写 Core）。
import { demoAt, hidePhoneCard, phoneCardWanted, useTour } from '../lib/onboarding'
import { TOUR_CHAT_PLACEHOLDER, TOUR_CHAT_REPLY, TOUR_CHAT_USER, TOUR_PHONE_ACTION, TOUR_PHONE_BODY, TOUR_PHONE_DISMISS, TOUR_PHONE_TITLE, TOUR_GOALS } from '../lib/tourPreview'
import { deviceFamily, useTicketSrc } from '../lib/client'

// 照 Muse 桌面的 8 条（R7.2）；/stop 前端本地停，其余原样发给 Core（agent.SLASH）
const SLASH = [
  { cmd: '/status', desc: tr('显示当前会话状态') },
  { cmd: '/compact', desc: tr('压缩对话上下文') },
  { cmd: '/clear', desc: tr('下一条消息起使用新的上下文') },
  { cmd: '/usage', desc: tr('用量') },
  { cmd: '/subagents', desc: tr('子任务列表') },
  { cmd: '/stop', desc: tr('停止当前回复') },
  { cmd: '/latest', desc: tr('最近一次回复') },
  { cmd: '/activity', desc: tr('后台活动') },
  // 旁聊（sidechat S-12、S-13）：客户端拦截，不发给 Core
  { cmd: '/side', desc: tr('开一个旁聊，后面可以直接接问题') },
  { cmd: '/fork', desc: tr('从这里分出一个旁聊') },
]
const WINDOW = 60 // 一次渲染的消息条数；滚到顶先展开已加载的，再向 Core 要更早的

/** 新旁聊预填的 sessionStorage 键：写入后发 pam:newside（或直接跳到聊天页），新旁聊输入框填上这段文字并聚焦，不发送 */
export const NEWSIDE_PREFILL = 'pam.newside.prefill'

/** 新旁聊：先进草稿页，发出第一条（side:true）；ack 回来时还停在草稿页就换成真会话（不新增历史记录，sidechat S-02/S-03） */
export async function startSide(store: ChatStore, text: string, atts: Attachment[] = [], inspirationIds?: string[]) {
  const sid = await store.send(null, text, true, undefined, atts, inspirationIds)
  if (new URLSearchParams(location.hash.split('?')[1] || '').get('s') === DRAFT) replaceRoute('chat', { s: sid })
  return sid
}
/** 草稿页里发送失败的第一条点「重发」：去掉失败的那条，再走一次新旁聊 */
async function retryDraft(store: ChatStore, m: Message) {
  const sid = await store.resendDraft(m)
  if (new URLSearchParams(location.hash.split('?')[1] || '').get('s') === DRAFT) replaceRoute('chat', { s: sid })
}
/** 打开新旁聊草稿页（侧栏「新建」、⌘N、/side）；prefill 先填进草稿页输入框，不发送 */
export function openDraft(prefill?: string) {
  if (prefill != null) sessionStorage.setItem('pam.draft.' + DRAFT, prefill)
  const alreadyDraft = new URLSearchParams(location.hash.split('?')[1] || '').get('s') === DRAFT
  go('chat', { s: DRAFT })
  if (alreadyDraft) window.dispatchEvent(new Event('pam:focus-composer'))
}

/** 等连上 Core（含切到本机），最多 ms 毫秒；期间页顶的连接条显示“正在连接…”。返回是否连上 */
function waitOnline(c: { info: { state: string }; onState(l: (i: { state: string }) => void): () => void }, ms = 15000): Promise<boolean> {
  const ok = (st: string) => st === 'connected' || st === 'local'
  if (ok(c.info.state)) return Promise.resolve(true)
  return new Promise((res) => {
    let un = () => {}
    const t = setTimeout(() => { un(); res(false) }, ms)
    un = c.onState((i) => { if (ok(i.state)) { clearTimeout(t); setTimeout(() => un()); res(true) } })
  })
}

export function Chat() {
  const { q } = useRoute()
  const sid = q.get('s') || MAIN
  const focusMsg = q.get('m')
  const focusApr = q.get('a') // 点审批通知进来（proactive-ui PU-27/28）：滚到这张审批卡并高亮
  const store = useChat()
  const core = useCore()
  const conn = useConn()
  const isDraft = sid === DRAFT
  const browserOn = useModule('browser')
  const inspirationOn = useModule('inspiration') // 主聊天右下角「灵感」悬浮按钮（照 Today），模块关着不显示
  const st = store.get(sid)
  const isMain = store.key(sid) === MAIN
  // 进聊前的模型硬闸门（components/NoModelEntry.tsx ModelGate）：主聊天一个可用模型都没有时不放人进空聊天 ——
  // **有意**，不是没做（见 lib/modelSetup.ts 与 docs/design/onboarding.md）。闸门卡摆着（能装 → 一键安装；带不动 →
  // 算力链接 + 折叠 API Key），下面再接一条灰着的输入框（GatedComposer）：光把输入框换掉，用户读不到「为什么不能打字」。
  // 演示态照常读这一条（**不**按 touring 关掉）：它只是本地模型清单的读，不是 `models.discover` 那种要去探测来源的初始化；
  // 而收尾那一帧就要用它决定「落到闸门还是落到聊天」，关掉会让没有模型的用户在白聊天里闪一下再被闸门盖住。
  const modelsQ = useQuery<ModelsView>('models.list', {}, ['models.updated'])
  useHealthExpiry(() => void modelsQ.refetch(), modelsQ.data)
  const gate = isMain && needsModel(modelsQ.data)
  const [quote, setQuote] = useState<{ id: string; role: 'user' | 'assistant'; text: string; pid?: string } | null>(null)
  const online = conn.state === 'connected' || conn.state === 'local'
  // WP-3：3 步导览的第 3 步正在演示这个页面（预制气泡）。演示态挂起期间主聊天不许有任何真实动作。
  const tour = useTour()
  const touring = demoAt(tour, 'chat')
  // 连上之前先发的话（components/PreChat.tsx 排在 lib/firstSend）：主聊天连上、历史到了就发出，只发一次
  useEffect(() => {
    if (!isMain || !online || !st.loaded) return
    // 演示态不消费这条暂存：一拍下去就是真的 chat.stream（复审 5）。退出演示态后 effect 重跑，
    // takeFirst 没被调用过，暂存还在，照常发出。
    if (touring) return
    // 模型状态还没读到 / 读取失败 / 明确阻塞（没有可用来源或所有来源均被阻塞）时不消费预存首条消息：
    // 保留队列和这条消息，等恢复后模型状态就绪再生效一次，避免绕过 ModelGate 发一条注定失败的消息。
    if (!modelsQ.data || modelsQ.error || modelsQ.status === 'loading' || gate) return
    const first = takeFirst()
    if (first) store.send(sid, first).catch(() => {})
  }, [isMain, online, st.loaded, touring, gate, modelsQ.data, modelsQ.error, modelsQ.status])
  // 引用的那条被删了（本端或别的端，msg-delete）：引用条一起收起，同 Android removeLocal
  useEffect(() => { if (quote && store.isDeleted(quote.id)) setQuote(null) })
  const selectedId = q.get('inspiration')
  const showInspiration = isMain && inspirationOn && !selectedId
  const [selectedInspiration, setSelectedInspiration] = useState<{ id: string; name: string; enabled: boolean } | null>(null)
  const [selectionError, setSelectionError] = useState<string | null>(null)
  useEffect(() => {
    let cancelled = false
    setSelectedInspiration(null); setSelectionError(null)
    if (selectedId && online) core.request<DetailResult>('inspiration.get', { catalog_id: selectedId }).then(result => {
      if (!cancelled) setSelectedInspiration({ id: result.entry.id, name: result.entry.name, enabled: result.entry.adoption?.enabled === true })
    }).catch(e => { if (!cancelled) setSelectionError(userMessage(e)) })
    return () => { cancelled = true }
  }, [core, selectedId, online, sid])
  const clearInspiration = () => replaceRoute('chat', Object.fromEntries([...q.entries()].filter(([key]) => key !== 'inspiration')))
  const identity = useIdentity()
  const act = useSessionActions()

  // 旁聊标题行用 sessions.get（隐藏、已归档的会话也取得到，sidechat S-18）；不存在就回主聊天（S-10）
  const [me, setMe] = useState<Session | null>(null)
  const meFor = useRef<string | null>(null)
  // 冷启动时连接会在 connecting / local / connected 之间切几次：只在换会话时清空 me；没取到（offline / timeout，不是 not_found）就 1.5 s 后再取，
  // 否则 me 一直是 null，群聊的标题和作者行都出不来（以前每次 online 变化都 setMe(null) 再取，取失败不重试）
  const retryMe = useRef<number | undefined>(undefined)
  const loadMe = useCallback(() => {
    if (isMain || isDraft || !online) return
    const want = sid
    clearTimeout(retryMe.current)
    core.request<Session>('sessions.get', { session_id: sid }).then((r) => { if (meFor.current === want) setMe(r) }).catch((e) => {
      if (meFor.current !== want) return
      if ((e as { code?: string })?.code !== 'not_found') { retryMe.current = window.setTimeout(() => { if (meFor.current === want) loadMe() }, 1500); return }
      meFor.current = null; go('chat'); toast(tr('这个旁聊已经不在了'))
    })
  }, [core, sid, isMain, isDraft, online])
  useEffect(() => { meFor.current = sid; setMe(null) }, [sid])
  useEffect(() => { loadMe(); return () => clearTimeout(retryMe.current) }, [loadMe])
  // 群聊（groups 模块，CONTRACT 群聊）：会话 kind=group 时取群信息；成员、群名、正在输入的 Bot 都从这里来
  const isGroup = me?.kind === 'group'
  const groupsOn = useModule('groups')
  const botsOn = useModule('bots')
  // 关着的模块的深链（docs/design/modules.md）：群会话 / Bot 主会话显示「此功能已关闭」，数据还在
  const moduleOff = (isGroup && !groupsOn) || (!!me && me.kind === 'main' && me.session_id !== 'main' && !botsOn)
  const [group, setGroup] = useState<Group | null>(null)
  const [typingIds, setTypingIds] = useState<string[]>([])
  const [info, setInfo] = useState(false)
  const retryGroup = useRef<number | undefined>(undefined)
  const loadGroup = useCallback(() => {
    if (!isGroup || !groupsOn || !online) return
    clearTimeout(retryGroup.current)
    core.request<{ group: Group }>('groups.get', { session_id: sid }).then((r) => { if (meFor.current === sid) { setGroup(r.group); setTypingIds(r.group.typing ?? []) } }).catch((e) => {
      const code = (e as { code?: string })?.code
      if (meFor.current === sid && code !== 'not_found' && code !== 'module_disabled') retryGroup.current = window.setTimeout(() => { if (meFor.current === sid) loadGroup() }, 1500) // 同 loadMe：没连上时不放弃
    })
  }, [core, sid, isGroup, groupsOn, online])
  useEffect(() => { setGroup(null); setTypingIds([]); setInfo(false) }, [sid])
  useEffect(() => { loadGroup(); return () => clearTimeout(retryGroup.current) }, [loadGroup])
  useEvents(['groups.updated', 'bots.updated'], (e) => { const p = e.payload as { group_id?: string }; if (isGroup && (!p?.group_id || p.group_id === group?.group_id)) loadGroup() })
  useEvents(['groups.typing'], (e) => { const p = e.payload as { session_id?: string; bot_ids?: string[] }; if (p?.session_id === sid) setTypingIds(p.bot_ids ?? []) })
  // 群聊的归档状态挂在群上（core groups.set_archived 同时把会话标成 archived）：恢复要走 groups.unarchive，
  // session.unarchive 只翻会话那一份、群还是归档的，下次列表又把它划回去
  const restoreArchived = async () => {
    if (isGroup && group) {
      try { await core.request('groups.unarchive', { group_id: group.group_id }); toast(tr('已恢复'), { tone: 'ok' }) } catch { toast(tr('没能完成，请稍后再试'), { tone: 'bad' }) }
      return
    }
    if (me) await act.restore(me)
  }
  const [usageSeen, setUsageSeen] = useState(usageNoticeSeen)
  // 加载失败不弹原始报错：列表顶部一行「没加载出来 · 重试」（chat-messages E28）
  const [loadErr, setLoadErr] = useState<LoadErr>({ sid, n: 0 })
  const [loadTry, setLoadTry] = useState(0)
  useEffect(() => { store.setActive(sid); return () => store.setActive(null) }, [store, sid])
  useEffect(() => {
    // 演示态是纯只读预制页（TourChat 只用 lib/tourPreview 里的固定气泡）：这一拍不拉会话数据（chat.history / approvals.list）。
    // 用户看的是预制对话，真实请求只会白跑一趟，还会让「演示态不依赖会话/网络」这条约定在实现上站不住。
    // touring 变假（走完 / 跳过）后 effect 因依赖变化重跑，chat.history / approvals.list 照常加载，什么都没丢。
    if (touring) return
    if (online && !st.loaded && !isDraft) store.load(sid).then(() => setLoadErr((e) => loadErrAfter(e, sid, true))).catch(() => setLoadErr((e) => loadErrAfter(e, sid, false)))
  }, [online, sid, st.loaded, store, loadTry, isDraft, touring])
  useEffect(() => { if (online && !isDraft && !touring) store.loadApprovals(sid).catch(() => {}) }, [online, sid, store, isDraft, touring])
  useEffect(() => setQuote(null), [sid])
  useEvents(['sessions.updated'], (e) => {
    const p = e.payload as { session_id?: string; change?: string }
    // 正停在的旁聊被删除（别的端或侧栏菜单）：回主聊天（sessions-rpc W-05）
    // 本端删的跳过：落点与提示由 SessionActions 在成功后处理，避免两条提示
    if (p?.change === 'deleted' && p.session_id === sid && !isMain) { if (deletingHere.has(sid)) return; meFor.current = null; go('chat'); toast(tr('这条旁聊已删除')); return }
    if (p?.session_id === sid) loadMe()
  })

  // 离开草稿页什么都不留：文字、没发出的那条、附件条（sidechat S-02）
  useEffect(() => { if (isDraft) return () => { store.clearDraft(); attach(core).clear(DRAFT) } }, [isDraft, store, core])
  // 旧入口（目标页「创建目标」/「追踪」写 sessionStorage['pam.newside.prefill'] 再发 pam:newside）：转进草稿页，输入框先填好，不发送
  useEffect(() => {
    const f = () => { const pre = sessionStorage.getItem(NEWSIDE_PREFILL); sessionStorage.removeItem(NEWSIDE_PREFILL); openDraft(pre ?? undefined) }
    if (sessionStorage.getItem(NEWSIDE_PREFILL) != null) f()
    window.addEventListener('pam:newside', f); return () => window.removeEventListener('pam:newside', f)
  }, [])

  const fork = async (rest: string, anchor?: string) => {
    try {
      const ns = await store.fork(sid, anchor)
      await store.load(ns).catch(() => {})
      go('chat', { s: ns })
      if (rest) await store.send(ns, rest).catch(() => {})
    } catch (e) {
      const code = (e as { code?: string })?.code
      toast(code === 'not_found' ? tr('找不到这段聊天了') : code === 'message_gone' ? tr('这条消息已不在聊天记录里') : tr('没能分出旁聊，稍后再试'), { tone: 'bad' })
    }
  }

  // 排队列表（T-019）：编辑一条 = 它的字和附件带回输入框（独立草稿键，原来没发的草稿留着），编辑不暂停处理；保存成功才替换原条
  const [editing, setEditing] = useState<QueueItem | null>(null)
  const [editUnavailable, setEditUnavailable] = useState(false)
  const [editSaving, setEditSaving] = useState(false)
  const editKey = store.key(sid) + '#edit'
  const endEdit = () => { sessionStorage.removeItem('pam.draft.' + editKey); attach(core).clear(editKey); setEditing(null) }
  const cancelEdit = () => { if (editing && !editSaving) endEdit() }
  const startEdit = (it: QueueItem) => {
    if (editSaving) return
    setEditUnavailable(false)
    if (it.text) sessionStorage.setItem('pam.draft.' + editKey, it.text); else sessionStorage.removeItem('pam.draft.' + editKey)
    attach(core).restore(editKey, it.attachments ?? [])
    setEditing(it)
  }
  const saveEdit = async (text: string, atts: Attachment[]) => {
    if (!editing || editUnavailable || editSaving) throw new Error('Queue edit unavailable')
    setEditSaving(true)
    try { await store.queueSave(sid, editing.message_id, text.trim(), atts); endEdit() }
    catch (e) {
      const gone = (e as { code?: string })?.code === 'not_found'
      if (gone) setEditUnavailable(true)
      toast(gone ? tr('这条已经开始处理或已移除，改动未保存，草稿已保留') : userMessage(e), { tone: 'bad' })
      throw e
    } finally { setEditSaving(false) }
  }
  // 原条出队只禁用保存；本地正文和附件留在输入框供复制。
  useEffect(() => {
    if (editing && !editSaving && !editUnavailable && st.loaded && !st.queue.some((x) => x.message_id === editing.message_id)) {
      setEditUnavailable(true)
      toast(tr('这条已经开始处理或已移除，改动未保存，草稿已保留'))
    }
  }, [st.queue, st.loaded, editing, editSaving, editUnavailable])
  // 切会话只退出本地编辑；不发 RPC，也不删除草稿。
  useEffect(() => () => { setEditing(null) }, [sid])
  // 这一条**不**按演示态跳过：reply.prefs.get 只是本地忙时偏好的读，既不需要模型也不碰会话数据；
  // 收尾后真输入框马上就要用它，留着比「跳过再补一次」少一次状态来回。
  useEffect(() => { store.loadBusySend() }, [store])
  const queueActs = {
    sendNow: (id: string) => { store.queueSendNow(sid, id).catch((e) => toast(userMessage(e), { tone: 'bad' })) },
    steerNow: (id: string) => { store.queueSteerNow(sid, id).catch((e) => toast(userMessage(e), { tone: 'bad' })) },
    edit: startEdit,
    remove: (id: string) => { store.queueDelete(sid, id).catch((e) => toast(userMessage(e), { tone: 'bad' })) },
    reorder: (ids: string[]) => { store.queueReorder(sid, ids).catch((e) => toast(userMessage(e), { tone: 'bad' })) },
    toSide: (id: string) => {
      store.queueToSide(sid, id).then((ns) => toast(tr('已移到新旁聊'), { action: { label: tr('去看看'), run: () => go('chat', { s: ns }) } }))
        .catch((e) => toast(userMessage(e), { tone: 'bad' }))
    },
    retry: (id: string) => { store.queueRetry(sid, id).catch(() => {}) },
  }

  // 发送失败一般只在气泡下标一行；重发也没用的那种（正文超长）再抛给 Composer，把文字放回输入框让用户改
  const keepText = (e: unknown) => { if (!canResend((e as { code?: string })?.code)) throw e }
  const send = async (text: string, atts: Attachment[] = [], flip = false) => {
    const t = normCmd(text.trim())
    if (!t && !atts.length) return
    if (t === '/stop') { store.cancel(sid); return }
    if (isGroup && t.startsWith('/')) { toast(tr('群聊里不能用斜杠命令')); throw new Error('slash') } // 文字放回输入框
    const cmd = t.split(/\s+/)[0]
    const rest = t.slice(cmd.length).trim()
    if (cmd === '/side') { // S-12：只有 /side 打开草稿页；后面带问题就直接在新旁聊里发出。新旁聊不带引用（Core 不收 side+reply_to），引用条清掉并说一句
      if (quote) { setQuote(null); toast(tr('新旁聊不带引用')) }
      if (!rest && !atts.length) { openDraft(); return }
      go('chat', { s: DRAFT }); await startSide(store, rest, atts).catch(keepText); return
    }
    if (cmd === '/fork') { const anchor = quote?.id.startsWith('local') ? undefined : quote?.id; setQuote(null); await fork(rest, anchor); return } // 引用的是还没 ack 的本地消息：退回从最新一条分（同 Android） // S-13：先点“回复”引用那条再 /fork，没引用就从最新一条分
    if (selectedId && !t.startsWith('/') && (!selectedInspiration?.enabled || selectedInspiration.id !== selectedId)) {
      toast(selectionError || tr('所选灵感尚未就绪，请移除或重新选择'), { tone: 'bad' }); throw new Error('inspiration_unavailable')
    }
    const inspirationIds = selectedId && selectedInspiration?.enabled && !t.startsWith('/') ? [selectedId] : undefined
    if (inspirationIds) clearInspiration()
    if (isDraft) { await startSide(store, t, atts, inspirationIds).catch(keepText); return }
    const q: Quote | undefined = quote ? { message_id: quote.id, role: quote.role, text: quote.text, ...(quote.pid ? { presentation_id: quote.pid } : {}) } : undefined
    setQuote(null)
    // 回复进行中按住修饰键发送 = 用另一种方式发这一条（排队 ⇄ 插入）；不按就不带 mode，Core 按设置定
    const mode = flip && st.streaming && !t.startsWith('/') ? { mode: otherBusySend(store.busySend) } : undefined
    await store.send(sid, t, false, q, atts, inspirationIds, mode).catch(keepText)
  }

  // 头像 + 名字胶囊 + 状态行在全局顶部栏（A:shell TopBar，不换成旁聊标题，sidechat S-05）；旁聊标题在下面的标题行
  const sideTitle = isGroup && group ? group.display_name : isDraft ? tr('新旁聊') : (me?.title ?? store.sideTitles.get(sid) ?? '') || (me ? tr('未命名') : '')
  const members = (group?.members ?? []).map((m) => ({ id: m.bot_id, name: m.name, avatar: m.avatar, label: m.label }))
  // 桌面工具栏：旁聊标题进顶栏左侧，群信息 / 会话信息按钮进顶栏工具槽，不再另画一行标题（回主要聊天用侧栏）；没有工具槽（手机）照旧画标题行
  const tools = usePageHead(isMain ? null : { title: sideTitle, sub: isGroup && group ? tr('{0} 个 Bot', group.members.length) : null })
  // 手机没有工具栏槽：主聊天的「会话信息」进 ⋯，不再单独占一行
  const commOn = useCommEnabled()
  const [commInfo, setCommInfo] = useState(false)
  const teamOn = useModule('team')
  // 非群聊 / 个人核（teamOn === false）不调 member.me；群聊才查成员身份。
  const member = useQuery<{ me: { member_id: string } }>('member.me', {}, ['modules.updated'], !!(teamOn && isGroup && online && !touring))
  const shareSid = isMain ? store.mainId || 'main' : sid
  const memberOk = !teamOn || member.data?.me?.member_id === 'mem_owner' || !isGroup
  const canShare = online && !touring && !isDraft && st.loaded && memberOk
    && (isMain || (me?.session_id === sid && me.kind === 'side' && !me.archived))
  const [sharing, setSharing] = useState<string | null>(null)
  useEffect(() => { setSharing(null) }, [core, shareSid])
  const shareLabel = tr('邀请参与者')
  const openShare = () => setSharing(shareSid)
  const shareButton = canShare && <button className="icon-btn" onClick={openShare} aria-label={shareLabel} title={shareLabel}><Icon name="people" /></button>
  // 清空对话：只在主聊天给入口（能力是会话通用的）；旧 Core 的 chat.history 不带 cleared_at，不显示
  const clear = useClearChat(store, sid, identity.name)
  usePageMenu([
    browserOn && { label: tr('浏览器'), onSelect: () => go('browser', { from: 'app' }) },
    isMain && !tools && commOn && { label: tr('会话信息'), onSelect: () => setCommInfo(true) },
    canShare && isMain && !tools && { label: shareLabel, onSelect: openShare },
    isMain && online && st.loaded && store.canClear(sid) && { label: tr('清空对话'), onSelect: clear.open },
  ])
  // 导览第 3 步：整页换成预制对话（一问一答与三张只读卡片）；收尾立刻回真实空聊天
  // （tour / touring 在上面 online 旁边就算好了：那条 takeFirst 的 effect 要用它挡住真实发送）
  // 扫码加手机轻卡：只有「开始使用」正常走完（tour.outcome === 'used'）+ 桌面端 + 还没绑手机时才问设备表
  const askPhone = tour.phase === 'done' && tour.outcome === 'used' && !tour.phoneDismissed && deviceFamily() !== 'phone'
  const devs = useQuery<{ this_node_id: string | null; devices: { node_id: string; device_family?: string; platform?: string }[] }>('devices.list', {}, ['devices.updated'], isMain && askPhone).data
  const hasPhone = (devs?.devices ?? []).some((d) => d.device_family === 'phone' || d.platform === 'android' || d.platform === 'ios')
  const phoneCard = isMain && !!devs && phoneCardWanted(tour, { desktop: deviceFamily() !== 'phone', hasPhone })
  // ---- 整页渲染优先级：下面这几行从上到下就是优先级，顺序别调（回归见 web/test/chatTourPriority.test.ts）----
  //   ① 模块关闭（群 / Bot 深链）→ 「此功能已关闭」；
  //   ② Spotlight 演示态（第 3 步的 touring）→ TourChat，**无条件**、不看模型：这一步走的正是「已连上 Familiar、
  //      还没配模型」的用户（onboarding.ts 的「必须先有可用模型」前置锁撤掉之后就是这样），闸门抢在前面的话
  //      TourChat 永远显示不出来，Spotlight 打在第 3 步的气泡没有落点，3 步等于白走；
  //   ③ 其余情况进下面那段真实聊天，没可用模型就在其中落到 gate 分支（ModelGate + 灰着的 GatedComposer）——
  //      这是**期望**行为：收了尾（touring 变假）还没模型，就该看到闸门，别为了「看起来顺」把它藏掉。
  if (moduleOff) return <ModuleOff />
  if (touring) return <TourChat />
  return (
    <div className={'chat' + (isMain ? ' main-chat' : '')}>
      {!isDraft && browserOn && <BrowserBanner same={(x) => store.key(x) === store.key(sid)} />}
      {tools && createPortal(<>
        {shareButton}
        {isGroup && <button className="icon-btn" onClick={() => setInfo(true)} aria-label={tr('群信息')} title={tr('群信息')}><Icon name="info" /></button>}
        {!isDraft && !isGroup && <CommInfoButton sid={sid} />}
      </>, tools)}
      {!isMain && !tools && (
        <div className="side-title-row">
          <button className="icon-btn" onClick={() => go('chat')} aria-label={tr('回到主要聊天')} title={tr('回到主要聊天')}><Icon name="back" /></button>
          {isGroup && group && (group.avatar ? <BotAvatar name={group.display_name} avatar={group.avatar} size="md" /> : <StackAvatars members={group.members} />)}
          {isGroup && group ? (
            <span className="grow group-title"><h1 className="t-card-title ellipsis">{sideTitle}</h1><span className="t-caption">{tr('{0} 个 Bot', group.members.length)}</span></span>
          ) : <h1 className="t-card-title ellipsis grow">{sideTitle}</h1>}
          {shareButton}
          {isGroup && <button className="icon-btn" onClick={() => setInfo(true)} aria-label={tr('群信息')} title={tr('群信息')}><Icon name="info" /></button>}
          {!isDraft && !isGroup && <CommInfoButton sid={sid} />}
        </div>
      )}
      {commInfo && <CommInfoDialog sid={sid} onClose={() => setCommInfo(false)} />}
      {canShare && sharing === shareSid && <Dialog title={isMain ? tr('共享主要聊天') : tr('共享旁聊「{0}」', sideTitle)} onClose={() => setSharing(null)}>
        <ParticipantSharePanel key={shareSid} core={core} sessionId={shareSid} />
      </Dialog>}
      {clear.dialog}
      {info && group && <GroupInfo group={group} onClose={() => setInfo(false)} onChanged={(g) => setGroup(g)} />}
      {phoneCard && <TourPhoneCard />}
      <Thread key={store.key(sid)} sid={sid} showInspiration={showInspiration} group={isGroup ? group ?? undefined : undefined} focusMsg={focusMsg} focusApr={focusApr} name={identity.name} forkedFrom={me?.forked_from} gated={gate} loadFailed={loadErrHere(loadErr, sid) > 0 && !st.loaded} onRetryLoad={() => setLoadTry((n) => n + 1)} onQuote={(m, text, pid) => isGroup ? toast(tr('群聊里还不能引用回复')) : setQuote({ id: m.message_id, role: m.role === 'user' ? 'user' : 'assistant', text: text ?? quotePreview(bodyOf(m)), ...(pid ? { pid } : {}) })} />
      <div className="chat-dock">
        <div className="chat-context">
          {isGroup && group && typingIds.length > 0 && (
            <div className="group-typing t-caption" role="status" aria-live="polite">
              {typingIds.map((id) => { const m = group.members.find((x) => x.bot_id === id); return m ? <div key={id} className="group-typing-row"><BotAvatar botId={m.bot_id} name={m.name} avatar={m.avatar} size="sm" /><span className="typing-dots" aria-hidden="true"><i /><i /><i /></span><span>{tr('{0} 正在输入…', m.name)}</span></div> : null })}
            </div>
          )}
          {isGroup && !usageSeen && (
            <div className="group-usage t-caption" role="note">
              <Icon name="info" size={18} /><span className="grow">{tr('群聊里每条消息会由多个 Bot 处理，用量更多')}</span>
              <button className="icon-btn" onClick={() => { dismissUsageNotice(); setUsageSeen(true) }} aria-label={tr('关闭群聊用量提示')} title={tr('关闭群聊用量提示')}><Icon name="close" size={16} /></button>
            </div>
          )}
          {st.stopFailed && <div className="t-caption stop-failed" role="alert">{tr('没停下来，再试一次')}</div>}
          {/* 已归档的旁聊 / 群聊：说明发消息会恢复，也可直接恢复（群聊的归档挂在群上，恢复要走 groups.unarchive） */}
          {!isMain && !isDraft && me?.archived && (
            <div className="side-archived t-caption" role="status">
              <span className="grow">{isGroup ? tr('这个群聊已归档，发消息会把它恢复到群聊列表') : tr('这条旁聊已归档，发消息会把它恢复到旁聊列表')}</span>
              <button className="btn sm" onClick={() => restoreArchived()}>{tr('恢复')}</button>
            </div>
          )}
          {selectedId && <div className="inspiration-selection" role="status"><Icon name="sparkle" /><span className="grow">{selectionError || (selectedInspiration?.id === selectedId ? (selectedInspiration.enabled ? tr('仅下一条消息选用：{0}', selectedInspiration.name) : tr('所选灵感已停用')) : tr('正在检查所选灵感…'))}</span><button className="btn sm" onClick={clearInspiration} aria-label={tr('移除所选灵感')}>{tr('移除')}</button></div>}
          {!isDraft && !isGroup && <BriefBar sessionId={isMain ? null : sid} isMine={(x) => store.key(x) === store.key(sid)} online={online}
            onRevise={async (patch, goal) => { await store.send(sid, tr('按这个理解重新来：{0}', goal), false, undefined, undefined, undefined, patch, 'brief.revise') }} />}
          {isMain && !gate && <ClipShare />}
          {isMain && !gate && <NoModelEntry variant="chat" />}
          {!isDraft && !isGroup && <Delegated sessionId={isMain ? null : sid} onJump={(m) => go('chat', isMain ? { m } : { s: sid, m })}
            onSupplement={(x) => window.dispatchEvent(new CustomEvent('pam:focus-composer', { detail: { draftKey: store.key(sid), prefill: supplementDraft(x), target: { kind: x.kind, key: x.key } } }))} />}
          {!isDraft && !isGroup && <QueueTray items={st.queue} editingId={editing?.message_id ?? null} acts={queueActs} />}
        </div>
        {gate && !editing ? <><ModelGate /><GatedComposer /></>
          : editing
          ? <Composer key={editKey + editing.message_id} draftKey={editKey} streaming={st.streaming} disabled={!online} blockedReason={editUnavailable ? tr('这条已经开始处理或已移除，改动未保存，草稿已保留') : editSaving ? tr('正在保存…') : undefined} onSend={saveEdit} quote={null} name={identity.name} onClearQuote={() => {}}
              onStop={() => store.cancel(sid)} noSlash execMode={false} onCancelEdit={cancelEdit} queued={st.queue.length > 0} />
          : <Composer key={store.key(sid)} draftKey={store.key(sid)} streaming={st.streaming} disabled={!online} blockedReason={selectedId && (selectedInspiration?.id !== selectedId || !selectedInspiration.enabled) ? selectionError || tr('所选灵感尚未就绪，请移除或重新选择') : undefined} onSend={send} busySend={store.busySend} quote={quote} name={identity.name} onClearQuote={() => setQuote(null)}
              onStop={() => store.cancel(sid)} placeholder={isGroup ? tr('发给群') : undefined} noSlash={isDraft || isGroup} noAttach={isGroup} execMode={!isGroup} mentions={isGroup ? members : undefined} queued={st.queue.length > 0} />}
      </div>
    </div>
  )
}

/** 历史没拉到：说清原因（正在换线路重连 / 当前网络连不上你的 Familiar / 线上服务暂时没响应），给「重试」和「换个地址」两个出口 */
function LoadFailedNote({ onRetry }: { onRetry?: () => void }) {
  const info = useConn()
  const reason = loadFailReason(info.state, info.fails, CONN_UI.unreachableFails)
  const why = reason === 'switching' ? tr('正在换线路重新连接，连上后会自动加载。')
    : reason === 'no_network' ? tr('当前网络连不上你的 Familiar。检查一下网络，或换个网络再试。')
    : tr('线上服务暂时没有响应。稍后再试，或换个地址。')
  return (
    <div className="load-failed t-caption" role="status">
      <span>{why}</span>{' '}
      <button className="link-btn" onClick={onRetry}>{tr('没加载出来 · 重试')}</button>{' '}
      <button className="link-btn" onClick={goOtherEntry}>{tr('换个地址')}</button>
    </div>
  )
}

function updateEdges(el: HTMLElement) {
  el.toggleAttribute('data-above', el.scrollTop > 1)
  el.toggleAttribute('data-below', el.scrollHeight - el.clientHeight - el.scrollTop > 1)
}

// 下一条出队会清空 note。只在收到取消结果时记住原消息，并发时以回合的输入 ID 为准。
function stoppedTurnId(store: ChatStore, sid: string, p: { session_id: string; status: string; how?: string; turn_id?: string; user_message_id?: string }) {
  if (store.key(p.session_id) !== store.key(sid) || p.status !== 'cancelled' || p.how === 'follow_up' || p.how === 'interrupt') return
  const { note, messages } = store.get(sid)
  if (note?.kind !== 'stopped') return // 有正文时由中断的助手消息自己标注
  const id = p.user_message_id || p.turn_id
  return id && messages.some(m => m.role === 'user' && m.message_id === id) ? id : note.after
}

function hasStoppedFooter(m: Message) {
  return m.role === 'assistant' && m.status === 'interrupted' && !m.streaming
}

// 同一轮分段输出的每一段都可能是 interrupted，只在最后一段显示页脚。对象 reply_to 只是引用。
function stoppedFooters(visible: Message[], turnMids: ReadonlyMap<string, string>) {
  const footers = new Map<string, string>()
  for (const m of visible) {
    const stopped = hasStoppedFooter(m)
    if (!stopped) continue
    const id = m.reply_to_message_id || (typeof m.reply_to === 'string' && m.reply_to) || m.turn_id || turnMids.get(m.message_id)
    footers.set(id || m.message_id, m.message_id)
  }
  return footers
}

function standaloneStops(visible: Message[], turnMids: ReadonlyMap<string, string>, stopped: ReadonlySet<string>, pending?: string, footers = stoppedFooters(visible, turnMids)) {
  const rows = new Set(stopped)
  if (pending) rows.add(pending)
  for (const m of visible) if (m.role === 'user' && m.stopped) rows.add(m.message_id)
  for (const id of footers.keys()) rows.delete(id)
  return rows
}

/** gated：主聊天正被模型闸门挡着（pages/Chat.tsx 的 gate）——首屏那几条「点一下就跑」的示例这时点了发不出去（没有模型），
 *  改成把人送到 设置 › 模型（同一句说明 + 一次跳转），别留一个点了没反应的按钮。 */
function Thread({ sid, showInspiration, group, focusMsg, focusApr, onQuote, name, loadFailed, onRetryLoad, forkedFrom, gated }: { sid: string; showInspiration: boolean; group?: Group; focusMsg: string | null; focusApr?: string | null; onQuote: (m: Message, text?: string, pid?: string) => void; name: string; loadFailed?: boolean; onRetryLoad?: () => void; forkedFrom?: Session['forked_from']; gated?: boolean }) {
  const store = useChat()
  const st = store.get(sid)
  const { messages, streaming } = st
  const [stopped, setStopped] = useState(() => new Set<string>(st.note?.kind === 'stopped' && !st.stopping ? [st.note.after] : []))
  useEvents(['delta.turn_done'], ({ payload }) => {
    const id = stoppedTurnId(store, sid, payload)
    if (id) setStopped(prev => new Set(prev).add(id))
  })
  const hasMore = st.hasMore && st.loaded
  const ref = useRef<HTMLDivElement>(null)
  const [follow] = useState(() => new BottomFollow())
  const [atBottom, setAtBottom] = useState(true)
  const [shown, setShown] = useState(WINDOW)
  const [loadingMore, setLoadingMore] = useState(false)
  const restore = useRef<number | null>(null)
  const [pending, setPending] = useState<string | null>(null)
  const compact = useCompact(ref)
  const status = useQuery<any>('core.status', {}, ['design.updated'])
  const tray = useMemo(() => trayOf(status.data), [status.data]) // 快捷心情按 policy 下发（core.status.reactions.tray）
  // 点引用条跳回原消息（RU-Q4）：必要时往前翻页，滚到居中，闪 2 秒（Muse B13）；目标还没渲染时每 50ms 重试，最多 10 次
  const [flash, setFlash] = useState<string | null>(null)
  const jumpTo = useCallback(async (mid: string) => {
    follow.stick = false
    const found = await store.locate(sid, mid).catch(() => false)
    if (!found) { toast(tr('这条消息已不在聊天记录里')); return }
    const idx = store.get(sid).messages.findIndex((m) => m.message_id === mid)
    setShown((s) => Math.max(s, store.get(sid).messages.length - idx + 5))
    for (let n = 0; n < 10; n++) {
      const el = document.getElementById('msg-' + mid)
      if (el) { el.scrollIntoView({ block: 'center' }); setFlash(null); requestAnimationFrame(() => setFlash(mid)); setTimeout(() => setFlash((f) => (f === mid ? null : f)), 2000); return }
      await new Promise((r) => setTimeout(r, 50))
    }
  }, [sid, store])

  const last = messages[messages.length - 1]
  if (last?.message_id?.startsWith('local_') && !focusMsg) follow.sent(last.message_id) // 自己发消息回到底部（每条一次，之后用户往上滚就不再拉回）
  // 未读：在底部时记下最后一条助手消息；之后追加在它后面的助手消息算未读（向上翻页加载的旧消息不算）
  const lastAssistantId = [...messages].reverse().find((m) => m.role === 'assistant')?.message_id ?? null
  const seenId = useRef<string | null>(null)
  if (st.loaded && (follow.stick || seenId.current == null)) seenId.current = lastAssistantId
  const seenIdx = seenId.current ? messages.findIndex((m) => m.message_id === seenId.current) : -1
  // 只算显示出来的助手消息（有正文或卡片），只有工具往来的不算（E24，与 Android ChatLogic.unreadCount 同）
  const unread = seenIdx < 0 ? 0 : messages.slice(seenIdx + 1).filter((m) => m.role === 'assistant' && (!!m.text?.trim() || m.presentations.length > 0)).length

  // 已读（sessions-rpc W-06 最小版，sidechat S-21 合并后以它为准）：历史加载完、或停在底部时来了新回复，且用户真在看（lib/attention：
  // macOS 壳以原生推来的窗口状态为准，MN1）→ chat.mark_seen。Core 随后广播 seen，各端据此撤掉这个会话的通知，所以不能在窗口被挡住时就发
  const core = useCore()
  const realSid = store.key(sid) === MAIN ? store.mainId : sid === DRAFT ? null : sid
  const seenSent = useRef<string | null>(null)
  useEffect(() => {
    const mark = () => {
      if (!st.loaded || streaming || !atBottom || !realSid || !attending()) return
      // 最后一帧和回复结束可能同批到达，此时 atBottom 仍是上一次渲染的值。
      if (!follow.stick && (!ref.current || !follow.isAtBottom(ref.current))) return
      const k = `${realSid}:${lastAssistantId}`
      if (seenSent.current === k) return
      seenSent.current = k
      core.request('chat.mark_seen', { session_id: realSid }).catch(() => {})
    }
    mark()
    return onAttentionChange(mark)
  }, [core, realSid, st.loaded, streaming, atBottom, lastAssistantId, follow])

  useLayoutEffect(() => {
    const el = ref.current; if (!el) return
    const top = restore.current != null ? el.scrollHeight - restore.current : follow.resized(el)
    restore.current = null
    if (top != null) el.scrollTop = top
    follow.reflow(el)
    if (!follow.stick) setAtBottom(follow.isAtBottom(el))
    updateEdges(el)
  })
  // 图片 / 卡片后到、重载或重连后补拉：内容变高时不会重渲染 Thread，贴底就跟到底（0.3.9.1 M1：重载后停在两小时前）
  useLayoutEffect(() => {
    const el = ref.current
    if (!el || typeof ResizeObserver === 'undefined') return
    let width = 0, viewportHeight = 0
    const ro = new ResizeObserver(entries => {
      if (entries.some(entry => entry.target === el)) {
        // 只在触屏键盘压缩视口时保留原尺寸，转屏、输入框增高仍按消息区重排。
        const typing = document.activeElement?.matches('.composer textarea') && matchMedia('(pointer: coarse)').matches
        if (!typing || el.clientWidth !== width || window.innerHeight >= viewportHeight) {
          width = el.clientWidth
          viewportHeight = window.innerHeight
          el.style.setProperty('--thread-height', el.clientHeight + 'px')
        }
      }
      if (restore.current != null) return
      const top = follow.resized(el)
      if (top != null) el.scrollTop = top
      follow.reflow(el)
      if (!follow.stick) setAtBottom(follow.isAtBottom(el))
      updateEdges(el)
    })
    observeGrowth(el, ro)
    return () => ro.disconnect()
  }, [follow])

  // 只在停滚后调整一次。长消息自由滚动，选字、拖动、搜索定位和翻页时不移动视口。
  useEffect(() => {
    const el = ref.current
    if (!el || focusMsg || focusApr || loadingMore) return
    let timer: number | undefined
    let adjusted = -1
    let lastTarget = el.scrollTop
    const settle = () => {
      if (follow.stick || restore.current != null || el.scrollTop <= 60 || el.matches(':active') || window.getSelection()?.isCollapsed === false) return
      const end = el.getBoundingClientRect().bottom
      for (const node of el.querySelectorAll('.bubble-wrap > .bubble:not(.card-host), .option-frame .opt')) {
        const rect = node.getBoundingClientRect()
        if (rect.bottom <= end || rect.top >= end) continue
        const delta = edgeAdjustment(el, end - rect.top, rect.height, lastTarget)
        if (delta) {
          el.scrollTop += delta
          adjusted = el.scrollTop
        }
        break
      }
    }
    const schedule = () => {
      window.clearTimeout(timer)
      if (el.scrollTop !== adjusted) timer = window.setTimeout(() => {
        settle()
        lastTarget = el.scrollTop
      }, 120)
      adjusted = -1
    }
    el.addEventListener('scroll', schedule)
    return () => { el.removeEventListener('scroll', schedule); window.clearTimeout(timer) }
  }, [follow, focusMsg, focusApr, loadingMore, sid])

  // 搜索点进清空前的消息看完、回到聊天（地址里没有 ?m= 了）：只留清空后的
  useEffect(() => { if (!focusMsg) store.narrow(sid) }, [focusMsg, sid, store])
  // 定位 ?m=：必要时向上翻页加载，展开渲染窗口，滚过去并高亮
  useEffect(() => {
    if (!focusMsg) return
    let off = false
    follow.stick = false
    // 从通知冷启动时可能还没连上：先等连接，最多 15 秒（PU-34），超时回主聊天
    waitOnline(core).then((ok) => {
      if (off) return Promise.resolve(null)
      if (!ok) { toast(tr('没能打开那条消息，稍后再试')); go('chat'); return Promise.resolve(null) }
      return store.locate(sid, focusMsg)
    }).then((found) => {
      if (off || found == null) return
      if (!found) { toast(tr('这条消息已不在聊天记录里')); return }
      const idx = store.get(sid).messages.findIndex((m) => m.message_id === focusMsg)
      const need = store.get(sid).messages.length - idx
      setShown((s) => Math.max(s, need + 5))
      setPending(focusMsg)
    }).catch(() => toast(tr('没能打开那条消息，稍后再试'), { tone: 'bad' }))
    return () => { off = true }
  }, [focusMsg, sid, store, core])

  // 定位 ?a=：等连上、拉一次这个会话的审批，还在等批就滚过去并高亮（和消息落点一样闪 2 秒）；已经处理过就提示一句（同 Android，notifications-delivery §7）
  const [aprHl, setAprHl] = useState<string | null>(null)
  useEffect(() => {
    if (!focusApr) return
    let off = false
    follow.stick = false
    waitOnline(core).then((ok) => {
      if (off) return
      if (!ok) { toast(tr('没能打开那条消息，稍后再试')); return }
      return store.loadApprovals(sid).catch(() => {}).then(() => {
        if (off) return
        if (!store.approvals.some((a) => a.approval_id === focusApr && a.status === 'pending')) { toast(tr('这项审批已经处理过了')); return }
        let n = 0
        const tick = () => {
          if (off) return
          const el = document.getElementById('apr-' + focusApr)
          if (el) { el.scrollIntoView({ block: 'center' }); setAprHl(focusApr); setTimeout(() => setAprHl((h) => (h === focusApr ? null : h)), 2000); return }
          if (++n < 20) setTimeout(tick, 50)
        }
        tick()
      })
    })
    return () => { off = true }
  }, [focusApr, sid, store, core])

  // 渲染窗口展开后再滚过去（瞬移到中间，避免平滑滚动被后续布局打断）
  useEffect(() => {
    if (!pending) return
    const el = document.getElementById('msg-' + pending)
    if (!el) return
    el.scrollIntoView({ block: 'center' })
    // 定位高亮（chat-messages E30）与点引用跳回同一个整条闪 2 秒，不加文字（react-ui D-21 统一时长）
    const mid = pending
    setPending(null); setFlash(null); requestAnimationFrame(() => setFlash(mid)); setTimeout(() => setFlash((f) => (f === mid ? null : f)), 2000)
  }, [pending, shown, messages.length])

  // 手机任务卡（docs/design/phone-card.md）：每件事只画最新那次 phone.use 的卡；只有这次调用、没有正文的那步也要显示
  const phoneRuns = useMemo(() => latestPhoneCards(messages), [messages])
  const shows = useCallback((m: Message) => shownMsg(m, phoneRuns), [phoneRuns])
  const visible = messages.slice(-shown).filter(shows)
  const traces = useMemo(() => traceByShown(messages, shows), [messages, shows]) // 每条显示出来的回复前面这一段的思考和步骤（lib/trace）
  const tailTools = useMemo(() => trailingTools(messages, shows), [messages, shows]) // 停下时还没归到回复上的工具：「已停止」那行带上停在哪一步（MC23）
  // 上下文清单持久化在本轮用户输入消息上；普通助手回复映射到同一轮最近的用户消息，找不到再交回助手自己的 id（Core 兜底）
  const turnMids = useMemo(() => {
    const out = new Map<string, string>()
    let userMid: string | undefined
    for (const m of messages) {
      if (m.role === 'user') userMid = m.message_id
      else if (m.role === 'assistant' && userMid && !m.source && !m.task_id && !m.label && !commOf(m)) out.set(m.message_id, userMid)
    }
    return out
  }, [messages])
  const footers = stoppedFooters(visible, turnMids)
  const footerIds = new Set(footers.values())
  const stopRows = standaloneStops(visible, turnMids, stopped, st.note?.kind === 'stopped' ? st.note.after : undefined, footers)
  const stoppedAfter = (m: Message) => stopRows.has(m.message_id)
  const commOn = useCommEnabled()
  const touchY = useRef(0)
  const onScroll = () => {
    const el = ref.current!
    follow.reflow(el)
    updateEdges(el)
    const near = follow.scrolled(el)
    setAtBottom(near && follow.stick)
    if (el.scrollTop < 60 && !loadingMore) {
      if (shown < messages.length) { restore.current = el.scrollHeight - el.scrollTop; setShown(shown + WINDOW) }
      else if (hasMore && messages[0]) {
        setLoadingMore(true)
        // load 通知订阅者时就可能先插入一部分历史。只提前记录高度，位置等返回时再读。
        const height = el.scrollHeight
        const before = store.oldest(sid)
        store.load(sid, before).then((page) => {
          if (!page || store.oldest(sid) === before) return
          // 浏览器可能已为加载提示补过滚动量，按消息本身的位置判断是否还在顶部。
          const top = Math.max(0, el.scrollTop - (el.querySelector('.older-spin')?.clientHeight ?? 0))
          if (top < 60 && !follow.stick) restore.current = height - top
          setShown((s) => s + WINDOW)
        }).catch(() => {}).finally(() => setLoadingMore(false))
      }
    }
  }
  const toBottom = () => {
    const el = ref.current!
    follow.jump()
    el.focus({ preventScroll: true })
    // WKWebView 在按钮收起时可能中断平滑滚动，导致末条消息仍在视区外。
    el.scrollTo({ top: follow.resized(el)!, behavior: isMacShell() || reducedMotion() ? 'instant' : 'smooth' })
  }

  // 分组（E06 E22）：同作者连续的条目成一组；时间分隔（第一条、间隔超过 10 分钟、跨天）、推送 / 定时任务消息断开
  const items = useMemo(() => {
    const gapAt = visible.map((m, i) => i === 0 || tsBreak(visible[i - 1].created_at, m.created_at))
    const solo = (m: Message) => !!m.bot || !!m.source || !!m.task_id || !!m.label || !!commOf(m) // 跨会话消息不和用户自己的消息合成一组
    // 同一次定时任务运行的几条成一组（tasks-tracking D6），不和前后普通消息合并
    const sameRun = (a: Message, b: Message) => !!a.task_id && a.task_id === b.task_id && (a.run_id ?? '') === (b.run_id ?? '')
    const joins = (i: number) => i > 0 && !gapAt[i] && !stoppedAfter(visible[i - 1]) && visible[i - 1].role === visible[i].role && (visible[i - 1].bot_id ?? '') === (visible[i].bot_id ?? '') // 群聊：不同 Bot 不并组
      && visible[i - 1].sender?.participant_id === visible[i].sender?.participant_id
      && ((!solo(visible[i]) && !solo(visible[i - 1])) || sameRun(visible[i - 1], visible[i]))
    return visible.map((m, i) => {
      const prev = visible[i - 1]
      return { m, gap: gapAt[i], joinP: joins(i), joinN: i + 1 < visible.length && joins(i + 1),
        taskHead: !!m.task_id && !(prev?.task_id && prev.task_id === m.task_id && (prev.run_id ?? '') === (m.run_id ?? '')) }
    })
  }, [visible])

  // 审批卡（cards-approval CA-04）：插在发起它的那条消息后面，没有对得上的消息按时间挂（lib/approvalAnchor）
  const isMainS = store.key(sid) === MAIN
  // 连上之前已经发了第一句话（排着，马上自动发出）：这次不画首屏，免得闪一下又被消息顶掉
  const [firstQueued] = useState(() => !!queuedFirst())
  const phoneState = useMemo(() => {
    const out = new Map<string, PhoneCardData>()
    for (const m of messages) for (const t of m.tools || []) if (t.phone && phoneRuns.get(t.phone.run_id) === t.tool_call_id) out.set(t.phone.run_id, t.phone)
    return out
  }, [messages, phoneRuns])
  // 手机任务的审批卡嵌在手机卡里：卡正停在「等你批」时、以及已经批过的（手机卡上收成一行、点开看回原卡），不再单独画（卡还没跟上时照常单独画，免得看不到）
  const inPhone = (a: Approval) => approvalInPhoneCard(a, phoneRuns) && (a.status !== 'pending' || phoneState.get((a.card as any).phone_run)?.state === 'approve')
  const mine = store.approvals.filter((a) => (store.key(a.session_id) === store.key(sid) || (isMainS && !!a.source && a.source.kind !== 'chat')) && !inPhone(a) && (st.wide || showAfterClear(a, st.clearedAt)))
  const anchored = useMemo(() => anchorApprovals(visible, messages, mine, !hasMore && shown >= messages.length), [visible, messages, mine, hasMore, shown])
  // 规则确认卡（card.rule）也是 kind=send，但它问的是「要不要记下这条规则」：不进「全部允许」批量行（lib/ruleCard 的 batchable）
  const pendingSends = mine.filter(batchable)
  const firstPending = pendingSends[0]?.approval_id
  const renderCards = (list: Approval[]) => list.map((a) => (
    <Fragment key={a.approval_id}>
      {pendingSends.length >= 2 && a.approval_id === firstPending && <ApprovalBatch items={pendingSends} onDecide={(x, d, b) => store.decide(x.approval_id, d, b)} />}
      <div id={'apr-' + a.approval_id} className={aprHl === a.approval_id ? 'apr-hl' : undefined}><ApprovalFrame a={a}><ApprovalCard a={a} onDecide={(d, b, sc, k, oid) => store.decide(a.approval_id, d, b, sc, k, oid)} /></ApprovalFrame></div>
    </Fragment>
  ))

  // 三点（S03）：在忙，且列表最后一项不是正在流式增长的文字、也不是活动提示行；有卡片但正文未出时也显示
  const busy = store.busy(sid)
  const lastA = last?.role === 'assistant' ? last : undefined
  // 实时状态行（design-trace）：最后一条在做的回复自己的过程块顶上；还没有在做的回复时单独一行（代替原来的三个点）
  const statusHost = busy !== 'idle' && lastA && live(lastA) && shows(lastA) ? lastA.message_id : null
  const liveText = busy !== 'idle' ? (store.get(sid).compacting ? tr('正在整理较早的对话…') : busy === 'needs_approval' && !store.turnStatus(sid) ? tr('等你确认') : statusText(store.turnStatus(sid), lastA ? activityOf(lastA) : undefined, stepLabel)) : ''
  const waiting = busy === 'working' && !statusHost && !group // 群聊用「X 正在输入…」，不画状态行
  const turnFrom = messages.map((m) => m.role).lastIndexOf('user') // 这一轮从最后一条用户消息之后算
  // 分叉旁聊（sidechat S-13）：复制来的消息和之后的消息之间画一行「从「…」分出」，样式同时间分隔行
  const lastForked = forkedFrom ? [...visible].reverse().find((m) => m.forked)?.message_id : undefined
  const forkLabel = forkedFrom?.main ? tr('从主要聊天分出') : tr('从「{0}」分出', forkedFrom?.title || tr('未命名'))
  // 清空对话：清空前的消息（搜索点进来时、或还没办完的那几条）和之后的之间画一行；最上面是没办完的事时先写一行标题
  const firstKept = visible.find((m) => m.kept)?.message_id
  const lastCleared = st.clearedAt ? visible.filter((m, i) => m.cleared && !visible[i + 1]?.cleared).pop()?.message_id : undefined
  // 顶部「已清空 · 撤销」：撤销时间内一直在（刷新、换设备也在），过了时间或清空后发了消息就不画；到点自己收起
  const [, expire] = useState(0)
  const undoId = isMainS ? undoRow(st) : null
  useEffect(() => {
    if (!undoId || !st.undoUntil) return
    const t = setTimeout(() => expire((n) => n + 1), Math.max(0, st.undoUntil - Date.now()) + 50)
    return () => clearTimeout(t)
  }, [undoId, st.undoUntil])
  const onOption = useCallback((pid: string, index: number, text: string, optionId?: string) => { follow.stick = true; return store.selectOption(sid, pid, index, text, optionId) }, [sid, store])
  const onOptionText = useCallback((pid: string, text: string) => { follow.stick = true; return store.selectOptionText(sid, pid, text) }, [sid, store])
  const onList = useCallback((pid: string, index: number, text: string) => { follow.stick = true; return store.selectList(sid, pid, index, text) }, [sid, store])
  const cardsById = useMemo(() => new Map(messages.flatMap((m) => m.presentations.filter((p) => p.presentation_id).map((p) => [p.presentation_id!, p] as const))), [messages])
  const phoneAct: PhoneCardActions = useMemo(() => ({
    approvals: store.approvals,
    findCard: (pid) => cardsById.get(pid),
    busy: busy !== 'idle', // 这一轮还在回复：卡上的按钮和选项卡片一起置灰（这时点了只会排到下一轮，动作进不了任务）
    cardsOf: (run) => [...cardsById.values()].filter((p) => p.kind === 'option' && (p.data as any)?.phone?.run_id === run),
    onOption: (pid, index, text) => onOption(pid, index, text),
    onDecide: decideInPhone(store),
    onLive: (d) => store.phoneCard(sid, d),
  }), [store, store.approvals, cardsById, onOption, sid, busy])
  // 播报（E32）：流式期间不读碎片，一条助手气泡写完后用隐藏 live region 完整读一次；历史加载出来的不读
  const [said, setSaid] = useState('')
  const streamed = useRef(new Set<string>())
  useEffect(() => {
    for (const m of messages) {
      if (m.role !== 'assistant') continue
      if (m.streaming) streamed.current.add(m.message_id)
      else if (streamed.current.delete(m.message_id) && m.text) setSaid(tr('{0}：{1}', name, copyPlain(stripTokens(bodyOf(m))))) // 去 markdown 记号；英文渠道前缀是「Familiar: 」
    }
  }, [messages, name])
  const retry = useCallback((after: string) => {
    const i = messages.findIndex((x) => x.message_id === after)
    const u = [...messages.slice(0, i + 1)].reverse().find((x) => x.role === 'user')
    if (!u) return
    // 带上原来的附件（E26）：只发了附件的问题也能重试
    follow.stick = true; store.clearFailed(sid, after); store.retry(sid, u).catch((e) => toast(userMessage(e), { tone: 'bad' }))
  }, [messages, sid, store])
  // 流式每帧 messages 都换新：文件没变就沿用上一份，各气泡的 markdown 不跟着重算
  const filesRef = useRef<{ key: string; list: FileRef[] }>({ key: '', list: [] })
  const files = useMemo(() => {
    const list = threadFiles(messages), key = list.map((f) => f.path + '\0' + f.artifact_id).join('\n')
    if (key !== filesRef.current.key) filesRef.current = { key, list }
    return filesRef.current.list
  }, [messages])
  return (
    <CompactCtx.Provider value={compact}><TrayCtx.Provider value={tray}><FilesCtx.Provider value={files}>
    <div className="thread" ref={ref} tabIndex={-1} onScroll={onScroll}
      onWheel={(e) => follow.userWheel(e.deltaY, e.currentTarget)}
      onTouchStart={(e) => { touchY.current = e.touches[0].clientY; follow.userMoved() }}
      onTouchMove={(e) => {
        const y = e.touches[0].clientY
        follow.userWheel(touchY.current - y, e.currentTarget)
        touchY.current = y
      }}
      onKeyDown={(e) => {
        if (e.target === e.currentTarget && ['PageUp', 'ArrowUp', 'Home'].includes(e.key)) follow.userWheel(-1, e.currentTarget)
        else follow.userMoved()
      }}>
      <div className="sr-only" aria-live="polite">{said}</div>
      <div className="thread-inner" role="log" aria-live="off" aria-label={tr('聊天记录')} aria-busy={streaming}>
        {loadFailed && <LoadFailedNote onRetry={onRetryLoad} />}
        {loadingMore && <div className="older-spin" role="status" aria-label={tr('正在加载更早的消息')}><span className="spin sm" aria-hidden="true" /></div>}
        {sid === DRAFT && messages.length === 0 && (
          <div className="side-draft-hint">
            <Icon name="side" size={28} />
            <h2 className="t-card-title">{tr('开一个旁聊')}</h2>
          </div>
        )}
        {!st.loaded && !loadFailed && messages.length === 0 && sid !== DRAFT && <ThreadSkeleton />}
        {undoId && (
          <div className="ts-row clear-undo-row">
            {tr('已清空')} · <button className="link-btn" onClick={() => store.undoClear(sid, undoId).catch(() => toast(tr('没能撤销，稍后再试'), { tone: 'bad' }))}>{tr('撤销')}</button>
          </div>
        )}
        {renderCards(anchored.head)}
        {!firstQueued && st.queue.length === 0 && showFirstScreen({ isMain: isMainS, group: !!group, loaded: st.loaded && !loadFailed, count: messages.length }) && (
          <FirstScreen onRun={(s) => {
            if (gated) { toast(tr('先在 设置 › 模型 里配一个模型')); go(SETUP_ROUTE.page, SETUP_ROUTE.q); return } // 闸门下发了也没用：直接送到配模型的地方
            follow.stick = true; store.send(sid, s.prompt, false, undefined, undefined, undefined, runParams(s)).catch((e) => {
              if (firstScreenExpired((e as { code?: string })?.code, (e as { raw?: string })?.raw)) toast(tr('这条首屏推荐已失效，请重新选择。'), { tone: 'bad' })
            })
          }} />
        )}
        {/* 首轮回复之后才轻柔浮出「手机扫码接着用」（互装建议，Core home.install_hint 管着关掉就不再出）：
            首屏不放这张卡，新装的人先看到问候和一键首问，不被装 App 的大卡片挡住 */}
        {!firstQueued && isMainS && !group && messages.some((m) => m.role === 'assistant') && <InstallPhoneHint className="fs-hint-after" />}
        {commRuns(items, commOn).map((run) => {
          const one = ({ m, gap, joinP, joinN, taskHead }: (typeof items)[number], inGroup = false) => (
            <Fragment key={m.key ?? m.message_id}>
              {gap && !inGroup && <div className="ts-row">{tsLabel(m.created_at)}</div>}
              {m.message_id === firstKept && <div className="ts-row" role="separator">{tr('清空前还没办完的事')}</div>}
              {group && m.role === 'assistant' && !joinP && <AuthorRow group={group} botId={m.bot_id} />}
              {commOn && isIdle(m) ? <CommIdleLine m={m} /> :
                <MessageView m={m} sid={sid} stopped={footerIds.has(m.message_id)} turnMid={turnMids.get(m.message_id)} joinP={joinP} joinN={joinN} cls={`${joinP ? '' : 'first'} ${flash === m.message_id ? 'reply-hl' : ''}`} taskHead={taskHead} name={name} trace={traces.get(m.message_id)} traceLive={busy !== 'idle' && messages.indexOf(m) > turnFrom} status={m.message_id === statusHost ? liveText : null} phoneRuns={phoneRuns} phoneAct={phoneAct} onJump={jumpTo} onOption={onOption} onOptionText={onOptionText} onList={onList} replying={busy !== 'idle'} onQuote={onQuote} onRetry={retry} />}
              {anchored.by.has(m.message_id) && renderCards(anchored.by.get(m.message_id)!)}
              {stoppedAfter(m) && <div className="msg assistant first"><StoppedNote tools={m === visible.at(-1) ? tailTools : []} /></div>}
              {m.message_id === lastForked && <div className="ts-row" role="separator">{forkLabel}</div>}
              {m.message_id === lastCleared && <div className="ts-row" role="separator">{tr('以上是清空前的对话')}</div>}
            </Fragment>
          )
          if (run.length === 1) return one(run[0])
          // 连续的跨会话消息折叠成一组（session_comm）；组里的时间分隔只看第一条
          return (
            <Fragment key={'cg-' + run[0].m.message_id}>
              {run[0].gap && <div className="ts-row">{tsLabel(run[0].m.created_at)}</div>}
              <CommGroup count={run.length}>{run.map((it) => one(it, true))}</CommGroup>
            </Fragment>
          )
        })}
        {renderCards(anchored.tail)}
        {st.note?.kind === 'failed' && st.note.after === visible[visible.length - 1]?.message_id && !streaming && (
          <div className="msg assistant first"><FailNote reason={st.note.reason} detail={st.note.detail} ask={st.note.paid_ask} onRetry={() => retry(st.note!.after)} /></div>
        )}
        {st.note?.kind === 'max_steps' && st.note.after === visible[visible.length - 1]?.message_id && !streaming && (
          <div className="msg assistant first"><div className="t-caption status-note">{tr('这件事步骤太多，先做到这里')} · <button className="link-btn" onClick={() => store.send(sid, tr('继续')).catch(() => {})}>{tr('继续')}</button></div></div>
        )}
        {waiting && <Thinking text={liveText} />}
      </div>
    </div>
    {(showInspiration || !atBottom) && (
      <div className="thread-tools insp-fab-row">
        {!atBottom && <div className="jump show">
          <button type="button" className="jump-btn" onClick={toBottom} aria-label={unread ? tr('跳到最新，有新消息') : tr('跳到最新')} title={tr('跳到最新')}>
            <Icon name="down" size={18} /><span>{tr('跳到最新')}</span>{unread > 0 && <span className="jump-dot" aria-hidden="true" />}
          </button>
        </div>}
        {showInspiration && <button type="button" className="insp-fab" onClick={openInspiration} aria-label={tr('打开灵感库')} title={tr('打开灵感库')}>
          <Icon name="inspiration" size={18} />{tr('灵感')}
        </button>}
      </div>
    )}
    </FilesCtx.Provider></TrayCtx.Provider></CompactCtx.Provider>
  )
}

/** 跨会话通信（session_comm）：把连续 2 条以上的跨会话消息（含空闲通知）并成一段；模块关着时不折叠 */
function commRuns<T extends { m: Message }>(items: T[], on: boolean): T[][] {
  const out: T[][] = []
  for (const it of items) {
    const prev = out[out.length - 1]
    if (on && commOf(it.m) && prev && commOf(prev[prev.length - 1].m)) prev.push(it)
    else out.push([it])
  }
  return out
}

/** 回复出错时保留可操作的原因和重试，原始诊断信息只在开发者模式显示。 */
function FailNote({ reason, detail, onRetry, ask }: { reason?: string; detail?: string; onRetry: () => void; ask?: PaidAsk }) {
  const clean = cleanTurnFailure(reason, detail)
  if (!clean.reason) return <div className="t-caption status-note"><button className="link-btn" onClick={onRetry}>{tr('这条没回复完 · 重试')}</button></div>
  return (
    <div className="t-caption status-note fail-note">
      <span>{clean.reason}</span> · {ask ? <PaidAskButtons ask={ask} onAllowed={onRetry} /> : <><NoModelFix /><button className="link-btn" onClick={onRetry}>{tr('重试')}</button></>}
      {clean.detail && isDevMode() && <> · <details className="fail-detail"><summary>{tr('详情')}</summary><code className="small">{clean.detail}</code></details></>}
    </div>
  )
}

/** 这次失败是因为一个能用的模型来源都没有（新用户装完还没接模型）：失败说明旁直接给「添加模型来源」（设置 › 模型 › 添加，key 和朋友的口令都在那一页），不让他自己去找 */
function NoModelFix() {
  const { data } = useQuery<ModelsView>('models.list', {}, ['models.updated'])
  if (!needsModel(data)) return null
  return <><button className="link-btn" onClick={() => go(SETUP_ROUTE.page, SETUP_ROUTE.q)}>{tr('添加模型来源')}</button> · </>
}

/** 主力不可用、被拦在付费来源前（CONTRACT「付费来源闸门」）：「换成 X」记住并重试这一轮，「不换」记住；答一次就不再问 */
function PaidAskButtons({ ask, onAllowed }: { ask: PaidAsk; onAllowed?: () => void }) {
  const c = useCore()
  const [done, setDone] = useState<PaidPolicy | null>(null)
  const b = paidAskButtons(ask)
  const answer = async (policy: PaidPolicy) => {
    try {
      await c.request('models.paid_fallback.set', { policy })
      setDone(policy)
      if (policy === 'allow') onAllowed?.()
      else toast(tr('好，主力不可用时不改用付费来源。可以在 设置 › 模型 里改'))
    } catch (e) { toast(userMessage(e), { tone: 'bad' }) }
  }
  if (done) return <span>{done === 'allow' ? tr('已改用「{0}」', ask.source.name) : tr('不改用付费来源')}</span>
  return <><button className="link-btn" onClick={() => void answer('allow')}>{b.allow}</button> · <button className="link-btn" onClick={() => void answer('never')}>{b.never}</button></>
}

/** 三点气泡：只有三个跳动的点（Muse），没有文字、秒数；屏幕阅读器读「<助理名字> 正在努力工作」（与 Android working_hard_a11y 同） */
function Thinking({ text }: { text: string }) {
  const { name } = useIdentity()
  return (
    <div className="msg assistant first">
      {/* live region 播报的是内容变化，不读 aria-label：用一段只给读屏器的文字 */}
      <span className="sr-only">{tr('{0} 正在努力工作', name)}</span>
      <StatusLine text={text} />
    </div>
  )
}

/** 本会话出过文件卡的产物（正文里提到它们时变芯片，lib/fileMentions）：同一路径只留最新一张 */
const threadFiles = (ms: Message[]): FileRef[] => {
  const by = new Map<string, FileRef>()
  for (const m of ms) for (const p of m.presentations) {
    const d = p.data || {}
    const path = d.path || d.name
    if (p.kind === 'file' && d.artifact_id && typeof path === 'string' && path) by.set(path, { path, artifact_id: d.artifact_id, title: d.title || d.name, ext: d.ext, viewer: d.viewer, pages: d.pages, page_unit: d.page_unit })
  }
  return [...by.values()]
}

/** 正在跑的工具对应的活动行（正文写完后这一步的工具步也算，lib/toolStep） */
const activityOf = runningTool

function ThreadSkeleton() {
  return <div aria-hidden="true" className="thread-skel">{[60, 40, 75, 30].map((w, i) => <div key={i} className={`msg ${i % 2 ? 'user' : 'assistant'} first`}><i className="skel bubble-skel" style={{ width: w + '%' }} /></div>)}</div>
}

/** 时间分隔要不要另起（E22）：与上一条间隔超过 10 分钟，或跨天 */
const tsBreak = (a: string | number, b: string | number) => {
  const x = toDate(a), y = toDate(b); if (!x || !y) return false
  return +y - +x > 10 * 60_000 || x.toDateString() !== y.toDateString()
}

// 能点心情 / 回复的消息要有 Core 给的稳定 id：本地乐观消息、斜杠命令结果、合成 id（…:tools）都不行；id 为 undefined 时也返回 false（防御 message_id 缺失）
const stableId = (id: string | undefined) => !!id && !id.startsWith('local_') && !id.includes(':')

/** 一组 presentation 里连续的图片（image 卡、viewer=image 的文件卡）并成一个网格（E21） */
type Piece = { kind: 'card'; p: Presentation } | { kind: 'images'; images: Img[]; caption?: string; key: string; pids: string[] }
  | { kind: 'fold'; items: Presentation[]; count: number; key: string } // 有成片时其余文件卡收成一行「过程文件 N 个」（lib/inlineVideo）
const imagesOf = (p: Presentation): Img[] | null => {
  const d = p.data || {}
  if (p.kind === 'image') return (d.images || []).map((x: any) => ({ url: x.url, alt: x.alt, width: x.width, height: x.height, name: x.name }))
  // 白名单外的（svg / tiff…）照文件卡显示、点开进产物预览（media-images M3）
  if (p.kind === 'file' && d.viewer === 'image' && d.artifact_id && isChatImage(d.name || d.path)) return [{ url: d.url || `/v1/artifacts/${d.artifact_id}/file`, alt: d.title, name: d.name }]
  return null
}
function piecesOf(ps: Presentation[]): Piece[] {
  const out: Piece[] = []
  // 选项卡始终在最底（§2.5、Muse F3）：直播时后到的文件卡 / 简报卡也不能排到它下面
  // 这条消息里有成片（可内嵌播放的视频）：成片内嵌播放，其余文件卡（含接触表 jpg、清单卡）不各占一张卡，折叠成一行放在最后一个成片后面
  const { keep, fold } = splitProcess([...ps.filter((x) => x.kind !== 'option'), ...ps.filter((x) => x.kind === 'option')])
  for (const p of keep) {
    const im = imagesOf(p)
    const prev = out[out.length - 1]
    if (im && p.kind === 'file' && prev?.kind === 'images' && !prev.caption) { prev.images.push(...im); if (p.presentation_id) prev.pids.push(p.presentation_id) }
    else if (im) out.push({ kind: 'images', images: im, caption: p.kind === 'image' ? p.data?.caption : undefined, key: p.presentation_id ?? String(out.length), pids: p.presentation_id ? [p.presentation_id] : [] })
    else out.push({ kind: 'card', p })
  }
  if (fold.length) {
    const at = out.reduce((i, pc, j) => (pc.kind === 'card' && isVideoCard(pc.p) ? j : i), -1)
    out.splice(at + 1, 0, { kind: 'fold', items: fold, count: foldCount(fold), key: 'fold:' + (fold[0].presentation_id ?? fold.length) })
  }
  return out
}
/** 角帽（E06）：组内贴邻一侧的角收小；cap-t / cap-b 表示上 / 下还有同组条目 */
const cap = (top: boolean, bottom: boolean) => `${top ? 'cap-t' : ''} ${bottom ? 'cap-b' : ''}`

function MessageView({ m, sid, stopped, turnMid, cls, joinP, joinN, taskHead, name, trace, traceLive, status, phoneRuns, phoneAct, onJump, onOption, onOptionText, onList, replying, onQuote, onRetry }: { m: Message; sid: string; stopped: boolean; turnMid?: string | null; cls: string; joinP: boolean; joinN: boolean; taskHead?: boolean; name: string; trace?: TraceItem[]; traceLive: boolean; status?: string | null; phoneRuns: Map<string, string>; phoneAct: PhoneCardActions; onJump: (id: string) => void; onOption: CardActions['onOption']; onOptionText: CardActions['onOptionText']; onList: CardActions['onList']; replying: boolean; onQuote: (m: Message, text?: string, pid?: string) => void; onRetry: (after: string) => void }) {
  const store = useChat()
  const c = useCore()
  const { on: reactOn, tones } = useContext(TrayCtx) // core.status.features.reactions=false：不出心情入口
  const [muted, setMuted] = useState(false)
  const err = m.error
  const isTask = m.role === 'assistant' && !!m.task_id // 只有定时任务结果；主动推送不标（tasks-tracking D3）
  const phones = phoneToolsOf(m, phoneRuns)
  const isA = m.role === 'assistant'
  const comm = commOf(m)
  const commOn = useCommEnabled()
  const body = comm && !commOn ? commPrefix(m) + bodyOf(m) : bodyOf(m) // 跨会话通信关着：正文前加「来自 X：」（session_comm）；气泡画的是 body
  // 只有卡片 token 的回复不显示空气泡；主动出口卡的正文只给推送和不支持卡片的端看（CONTRACT「主动出口卡」），卡上已有同样的话
  const discovery = discoveryMessage(m.presentations, m.label, !!m.label && cardOff('proactive_card'))
  const shown = isA ? (discovery.hasCard ? '' : stripTokens(body)) : body
  const quote = quoteOfMsg(m)
  const mine = isA ? userReaction(m) : null // Familiar 气泡上：我点的（可撤销）
  const theirs = isA ? null : assistantReaction(m) // 我的气泡上：Familiar 回的（不可点）
  const ok = !m.streaming && !err && stableId(m.message_id)
  // 带卡的消息能不能整条删：新 Core 看卡上 menu（有一张卡没有删除项 = 还在进行 / 是这条消息的问题本身，不给删）；旧 Core 没给 menu 才用「挂了选项卡的普通回合不能删、主动消息能删」（lib/reactions canDeleteMsg）
  const cardMenus = m.presentations.map((p) => parseMenu(p.menu))
  const coreMenus = cardMenus.some(Boolean)
  const blockedByCard = coreMenus ? cardMenus.some((x) => !!x && !x.some((i) => i.id === 'delete')) : m.presentations.some((p) => p.kind === 'option')
  const acts: MsgActs = {
    role: isA ? 'assistant' : 'user', time: m.created_at, reaction: mine,
    canReact: isA && ok && reactOn, canReply: ok, canCopy: !m.streaming && !err && !!shown, // 发送失败的本地消息不出栏（RU-W1-5）
    onReact: (e) => store.react(m.message_id, e, () => toast(tr('没能留下心情，稍后再试'), { tone: 'bad' }), e ? tones[e] : null),
    onReply: () => onQuote(m),
    onCopy: () => copyMessage(shown, isA),
    // msg-delete：这条文字消息能不能删（lib/reactions canDeleteMsg）；卡上的删除 / 不再提醒不在这里，在各张卡的 menu 里（Core 声明）
    canDelete: canDeleteMsg({ stable: stableId(m.message_id), streaming: m.streaming, failed: !!err, body: shown, attachments: isA ? 0 : m.attachments?.length, option: blockedByCard, proactive: !coreMenus && m.source === 'proactive' }),
    onDelete: () => store.deleteMessage(m.message_id), deletePreview: () => doingOf(c, 'messages.delete_preview', { message_id: m.message_id }), name,
    source: isA && !m.streaming && m.model_source ? sourceLine(m.model_source) : undefined,
    // 没有卡的 mili 自己发起的消息：Core 在标签上给的「不再提醒」(label.mute) 变成同一种菜单项，点了成功才记成「已经不管了」（等 Core 回话，不先改）
    menu: isA && !m.streaming ? labelMute(m.message_id, m.label?.mute ? { label: m.label.mute.label, done: m.label.mute.done || muted } : null) : undefined,
    onMenuResult: (it) => { if (it.id === 'mute') setMuted(true) },
  }
  const menuOf = (p: Presentation) => presentationMenu(p, { assistant: isA, stable: stableId(m.message_id), streaming: m.streaming, messageId: m.message_id })
  const imagesMenu = (pids: string[]) => mergeMenus(pids.map((pid) => menuOf(m.presentations.find((x) => x.presentation_id === pid) ?? { presentation_id: pid, kind: 'image', data: {} })))
  const badge = mine ? <ReactionBadge emoji={mine} interactive tone={userTone(m)} live={m.reactLive} onRemove={() => acts.onReact(null)} /> : theirs ? <ReactionBadge emoji={theirs} tone={assistantTone(m)} live={m.reactLive} name={name} /> : null
  // 可见条目：助手的卡片 / 图片在文字下方（前后顺序由 Core 分气泡决定，E19）；用户附件（chat-composer 的 UserAttachments）在文字上方，也算组内一项（E06）
  const pieces = piecesOf(m.presentations.filter((p) => shownPresentation(p, phoneRuns)))
  const hasAtts = !isA && !!m.attachments?.length
  const n = (hasAtts ? 1 : 0) + (shown ? 1 : 0) + pieces.length
  let k = 0
  // 引用块：这条有引用就画，不论这条自己是正文、卡片还是只有附件（B12 的「没有正文不显示」指被引的那条）
  const showQuote = !!quote && (!!shown || pieces.length > 0 || hasAtts)
  // 上方有引用条时首项顶角不收（引用条压在它上面，与 Android 同）
  const topJoin = joinP && !showQuote
  const next = () => { const i = k++; return cap(topJoin || i > 0, joinN || i < n - 1) }
  const attsCls = hasAtts ? next() : ''
  const bubbleCls = shown ? next() : ''
  const pieceCls = pieces.map(() => next())
  // 徽标挂在这条消息的最后一项上（正文后面跟着卡片 / 图片时挂在最后那张上，不压住下一项）；只有附件的用户消息挂在附件上
  const lastPiece = pieces.length - 1
  const badgeOnBody = !!badge && !!shown && lastPiece < 0
  const badgeOnAtts = !!badge && !shown && lastPiece < 0
  const failed = isA && m.status === 'failed' && !m.streaming
  const ctxMid = m.role === 'user' ? m.message_id : (turnMid || m.message_id)
  return (
    <div className={`msg ${comm ? 'assistant comm-msg' : m.role} ${cls} ${badge ? 'has-react' : ''}`} id={'msg-' + m.message_id}>
      {m.role === 'user' && m.sender?.role === 'participant' && !joinP &&
        <div className="t-caption status-note">{tr('参与者')} · <bdi>{m.sender.display_name}</bdi></div>}
      {isA && discovery.label ? <MsgLabel label={discovery.label} /> : isTask && taskHead && <TaskLabel m={m} /> /* 旧 Core 不给 label：定时任务结果照旧画小标签 */}
      {comm && commOn && <CommOrigin m={m} />}
      {isA && (!!trace?.length || !!status) && <Process items={trace ?? []} live={traceLive} status={status} end={m.status} sid={sid} mid={ctxMid} />}
      {showQuote && <ReplyContext from={isA ? 'assistant' : 'user'} quote={quote} name={name} onJump={onJump} />}
      {hasAtts ? (
        // 只发了附件的消息也能回复 / 删除（CONTRACT：可被 reply_to、可删）；用户消息没有心情入口（RU-M3）。有正文时栏只在正文上
        <MessageShell wide rail={!shown} after={badgeOnAtts ? badge : null} a={{ ...acts, canCopy: false, onReply: () => onQuote(m, shown ? undefined : attachmentsPreview(m.attachments!)) }}>
          <UserAttachments list={m.attachments!} className={attsCls} />
        </MessageShell>
      ) : null}
      {shown && (
        <MessageShell a={acts} after={badgeOnBody ? badge : null}>
          <div className={`bubble ${bubbleCls}`}>
            {isA ? <ChatMarkdown text={body} streaming={m.streaming} /> : <UserText text={body} />}
          </div>
        </MessageShell>
      )}
      {phones.map((t) => <div key={t.tool_call_id} className="card-slot phone-slot"><PhoneFrame data={t.phone!}><PhoneCard data={t.phone!} act={phoneAct} /></PhoneFrame></div>)}
      {stopped && <div className="t-caption status-note">{tr('已停止')}</div>}
      {failed && <FailNote reason={m.fail_reason} detail={m.fail_detail} ask={m.paid_ask} onRetry={() => onRetry(m.message_id)} />}
      {isA && !failed && !m.streaming && paidAskOf(m.paid_ask) && <div className="t-caption status-note"><PaidAskButtons ask={m.paid_ask!} /></div>}
      {!isA && !err && steerNote(m.steer) && <div className="t-caption status-note">{steerNote(m.steer)}</div>}
      {err && (err === busyText() || m.no_resend) && <div className="t-caption send-failed">{err}</div>}
      {err && err !== busyText() && !m.no_resend && <div className="t-caption send-failed">{err} · <button className="link-btn" onClick={() => (sid === DRAFT ? retryDraft(store, m) : store.resend(sid, m)).catch(() => {})}>{tr('重发')}</button></div>}
      {pieces.map((pc, i) => {
        const after = badge && i === lastPiece ? badge : null
        // 栏：正文有就只在正文上；没有正文时只在第一个非选项条目（卡片或图片）上
        // Core 的 menu 里有删除项的卡各自出栏（删的是这一张）；文件卡自己的 ⋯ 里有删除，不再加栏
        const rail = (!shown && i === pieces.findIndex((x) => x.kind !== 'card' || x.p.kind !== 'option')) || (pc.kind === 'images' ? imagesMenu(pc.pids).some((x) => x.id === 'delete') : pc.kind === 'card' && pc.p.kind !== 'file' && menuOf(pc.p).some((x) => x.id === 'delete'))
        // 过程文件：一行折叠，点开才展开成原来的文件卡（各自的 ⋯ 里仍有预览 / 下载 / 删除）
        if (pc.kind === 'fold') return (
          <div key={pc.key} className={`card-slot ${pieceCls[i]}`}>
            <ProcessFold count={pc.count}>
              {pc.items.map((p, j) => <div key={p.presentation_id ?? j} className="card-slot"><LabelCtx.Provider value={discovery.cardLabel}><CardShell p={p} acts={acts} menu={menuOf(p)} rail={false} onQuote={(t, pid) => onQuote(m, t, pid)}><PresentationCard p={p} busy={replying} onOption={onOption} onOptionText={onOptionText} onList={onList} /></CardShell></LabelCtx.Provider></div>)}
            </ProcessFold>
            {after}
          </div>
        )
        // 图片也能点心情 / 回复（只有图片的 Familiar 消息，RU-W1-5）：回复发这张图卡的 presentation_id，引用条写说明文字，没有就写「图片」
        if (pc.kind === 'images') return (
          <MessageShell key={pc.key} wide rail={rail} after={after} a={{ ...acts, canCopy: false, canDelete: false, framed: true, menu: uniqueMenu(imagesMenu(pc.pids), acts.menu ?? []), onReply: () => onQuote(m, quotePreview(pc.caption || '') || tr('图片'), pc.key.startsWith('wgt_') ? pc.key : undefined) }}>
            <CardFrame menu={imagesMenu(pc.pids)}><ImageGrid images={pc.images} caption={pc.caption} className={pieceCls[i]} /></CardFrame>
          </MessageShell>
        )
        return <div key={pc.p.presentation_id ?? i} className={`card-slot ${pieceCls[i]}`}><LabelCtx.Provider value={discovery.cardLabel}><CardShell p={pc.p} acts={acts} menu={menuOf(pc.p)} rail={rail} after={after} onQuote={(t, pid) => onQuote(m, t, pid)}><PresentationCard p={pc.p} busy={replying} onOption={onOption} onOptionText={onOptionText} onList={onList} /></CardShell></LabelCtx.Provider></div>
      })}
      {/* 回复下面不标来源（用户 11-11：多余）；只有这条没用上本该用的来源时说一句（Core 的 instead_of）。用了哪个来源在「⋯」菜单里看 */}
      {isA && !joinN && !m.streaming && m.model_source && fallbackNote(m.model_source) && <div className="t-caption status-note msg-fallback" role="note">{fallbackNote(m.model_source)}</div>}
      {isDevMode() && !m.streaming && stableId(m.message_id) && (m.role === 'user' || !(trace?.length || status)) &&
        <div className="msg-context-inspector"><ContextInspector sessionId={sid} messageId={ctxMid} /></div>}
    </div>
  )
}

// 回复进行中仍能发出的：已知斜杠命令（Core 先认命令再判忙）；/history 是 /latest 的别名，菜单不单列
// 大小写不论（和 Core、Android 一致）：「/Status」「/STOP」也算命令
const isCommand = (t: string) => { const c = t.trim().split(/\s+/)[0].toLowerCase(); return c === '/history' || SLASH.some((s) => s.cmd === c) }
/** 已知命令的命令名统一成小写，后面的参数原样 */
const normCmd = (t: string) => { if (!isCommand(t)) return t; const c = t.split(/\s+/)[0]; return c.toLowerCase() + t.slice(c.length) }

/** 忙时「用另一种方式发」的修饰键：Mac 是 Option，其余是 Alt */
const MOD_KEY = /Mac/.test(navigator.platform) ? 'Option' : 'Alt'

export function Composer({ draftKey, streaming, disabled, onSend, onStop, placeholder, quote, name, onClearQuote, noSlash, noAttach, execMode = true, mentions, blockedReason, onCancelEdit, queued, busySend = 'queue' }: {
  draftKey: string; streaming: boolean; disabled: boolean; onSend: (t: string, atts: Attachment[], flip?: boolean) => Promise<void>; onStop: () => void; placeholder?: string
  quote: { id: string; role: 'user' | 'assistant'; text: string } | null; name: string; onClearQuote: () => void
  noSlash?: boolean // 新旁聊草稿页：不弹斜杠菜单，硬打命令也不发（sidechat S-02）
  noAttach?: boolean // 群聊、新建群聊：不收附件（CONTRACT 群聊：附件不支持）
  execMode?: boolean // 执行权限入口：只在本机 Agent 的单聊里出现（群聊、编辑保存栏没有工作区可放权，同 Android showExecutionMode）
  mentions?: { id: string; name: string; avatar?: string | null; label?: string | null }[] // 群聊 @ 菜单：输入 @ 列成员 Bot，选中插入「@名字 」（collab §3.7）
  blockedReason?: string // 发送键不可点的原因（新建群聊还没选 Bot），代替「还没连上」
  onCancelEdit?: () => void // 正在编辑排着的一条（T-019）：发送 = 保存，旁边「取消编辑」，Esc 也取消
  queued?: boolean // 有排着的消息：停止键说明下一条会接上
  busySend?: BusySend // 回复进行中发送的默认方式（设置 reply.prefs）；按住修饰键发送用另一种
}) {
  const c = useCore()
  const masking = useConn().credentialMasking
  const dk = 'pam.draft.' + draftKey
  const [text, setTextRaw] = useState(() => sessionStorage.getItem(dk) ?? '')
  const setText = (t: string) => { setTextRaw(t); if (t) sessionStorage.setItem(dk, t); else sessionStorage.removeItem(dk) }
  const typing = useSoulTyping(draftKey) // soul.typing：形象在用户敲字时切到 listening
  const drafts = useDrafts(c, draftKey)
  const store = attach(c)
  const [sel, setSel] = useState(0)
  const [dismissed, setDismissed] = useState(false)
  const [micTip, setMicTip] = useState<string | null>(null)
  const voiceOn = useModule('voice_input')
  const dict = useDictation()
  const dictBase = useRef<string | null>(null) // 这次语音输入开始前框里的字；null = 没在听写（结果不再往框里填）
  const tried = useRef(false) // 用户点过麦克风：之后来的不可用原因要提示
  const [over, setOver] = useState(false)
  const ta = useAutoGrow(text)
  const pick = useRef<HTMLInputElement>(null)
  const slashOpen = /^\/\S*$/.test(text) && !dismissed && !noSlash
  const matches = slashOpen ? SLASH.filter((s) => s.cmd.startsWith(text.toLowerCase())) : []
  const at = mentions && !dismissed ? /(^|\s)@([^\s@]*)$/.exec(text) : null
  const mentionHits = at ? mentions!.filter((m) => m.name.toLowerCase().startsWith(at[2].toLowerCase())) : []
  const insertMention = (n: string) => { setText(text.slice(0, text.length - at![2].length - 1) + '@' + n + ' '); ta.current?.focus() }
  useEffect(() => { setSel(0); setDismissed(false) }, [text])
  useEffect(() => { if (quote) ta.current?.focus() }, [quote])
  useLayoutEffect(() => { if (draftKey === DRAFT || draftKey.endsWith('#edit')) ta.current?.focus({ preventScroll: true }) }, [draftKey])
  useEffect(() => {
    const f = (ev: Event) => {
      const detail = (ev as CustomEvent<{ draftKey?: string; prefill?: string }>).detail
      if (detail?.draftKey && detail.draftKey !== draftKey) return
      if (typeof detail?.prefill === 'string') {
        const prefill = detail.prefill
        setTextRaw((prev) => {
          const next = prev.includes(prefill) ? prev : prefill + prev
          if (next) sessionStorage.setItem(dk, next); else sessionStorage.removeItem(dk)
          return next
        })
      } else if (draftKey === DRAFT) {
        const prefill = sessionStorage.getItem(dk)
        if (prefill != null) setTextRaw(prefill)
      }
      ta.current?.focus({ preventScroll: true })
    }
    window.addEventListener('pam:focus-composer', f); return () => window.removeEventListener('pam:focus-composer', f)
  }, [dk, draftKey])
  const selectedOption = matches.length ? 'slash-' + Math.min(sel, matches.length - 1) : mentionHits.length ? 'mention-' + Math.min(sel, mentionHits.length - 1) : undefined
  useEffect(() => { if (selectedOption) document.getElementById(selectedOption)?.scrollIntoView({ block: 'nearest' }) }, [selectedOption])
  useEffect(() => { if (!micTip) return; const t = setTimeout(() => setMicTip(null), 4000); return () => clearTimeout(t) }, [micTip])
  // 语音输入：打开页面、窗口回到前台时查一次能不能用（权限在系统设置里改了能跟上）；离开页面作废这次听写
  useEffect(() => {
    if (!voiceOn) return
    refreshDictation()
    const f = () => refreshDictation()
    window.addEventListener('focus', f)
    return () => { window.removeEventListener('focus', f); if (dictBase.current != null) { dictBase.current = null; cancelDictation() } }
  }, [voiceOn])
  useEffect(() => { if (dict.reason && tried.current) { tried.current = false; setMicTip(reasonText(dict.reason)); clearReason() } }, [dict.reason])
  useEffect(() => { if (dict.phase === 'idle') { dictBase.current = null; tried.current = false } }, [dict.phase])
  useEffect(() => () => { if (dictBase.current != null) { dictBase.current = null; cancelDictation() } }, [draftKey]) // 切会话：停，已写的字留在原会话的草稿里
  // 拖文件进聊天页 = 加入附件条；整个窗口都拦下默认行为（WKWebView 默认会把文件当成导航打开）
  useEffect(() => {
    const has = (e: DragEvent) => Array.from(e.dataTransfer?.types ?? []).includes('Files')
    let n = 0
    const enter = (e: DragEvent) => { if (has(e)) { n++; setOver(true) } }
    const leave = (e: DragEvent) => { if (has(e) && --n <= 0) { n = 0; setOver(false) } }
    const dragover = (e: DragEvent) => { if (has(e)) e.preventDefault() }
    const drop = (e: DragEvent) => { if (!has(e)) return; e.preventDefault(); n = 0; setOver(false); if (e.dataTransfer?.files.length && !noAttach) { store.add(draftKey, e.dataTransfer.files); ta.current?.focus() } }
    window.addEventListener('dragenter', enter); window.addEventListener('dragleave', leave); window.addEventListener('dragover', dragover); window.addEventListener('drop', drop)
    return () => { window.removeEventListener('dragenter', enter); window.removeEventListener('dragleave', leave); window.removeEventListener('dragover', dragover); window.removeEventListener('drop', drop) }
  }, [store, draftKey, noAttach])

  const uploading = drafts.some((d) => d.status === 'uploading' || d.status === 'waiting')
  const failedAtt = drafts.some((d) => d.status === 'error') // 有没传上去的附件：先重试或移除再发，不静默丢掉
  const ready = drafts.some((d) => d.status === 'done')
  const canSend = !disabled && !blockedReason && !uploading && !failedAtt && (!!text.trim() || ready)
  const cmd = isCommand(text)
  const busyTip = tr('发送：{0}（{1} + 发送：{2}）', busySendLabel(busySend), MOD_KEY, busySendLabel(otherBusySend(busySend)))
  const stopMode = streaming // 回复进行中：输入为空时右侧动作槽显示暂停键；有内容时仍显示可点击的发送键
  const hasInput = !!text.trim() || ready
  const mic = micState({ moduleOn: voiceOn, hasEngine: dict.engine !== 'none', blocked: blocking(dict), phase: dict.phase, downloading: !!dict.progress })
  const micWait = dict.progress ? tr('正在准备 {0}%', dict.progress.size > 0 ? Math.min(99, Math.floor(dict.progress.have * 100 / dict.progress.size)) : 0) : tr('正在准备本机识别，再点一下取消')
  const onMic = () => {
    if (mic === 'finishing') return
    if (mic === 'preparing') { dictBase.current = null; cancelDictation(); return }
    if (mic === 'listening') { stopDictation(); return }
    if (mic === 'off') { setMicTip(reasonText(dict.reason)); return }
    tried.current = true
    setMicTip(null)
    dictBase.current = text
    startDictation((_, said) => { if (dictBase.current != null) setText(joinText(dictBase.current, said)) })
    ta.current?.focus()
  }

  /** 超长文字转成 txt 附件；不收附件（群聊）或附件条已满时返回 false，文字照原样走 */
  const attachLong = (s: string, from: 'pasted' | 'typed') => {
    if (!wantsAttach(s, !noAttach, drafts.length)) return false
    store.add(draftKey, [toFile(s, from)])
    toast(attachNote(from))
    return true
  }
  const submit = async (flip = false) => {
    if (!canSend) return
    if (dictBase.current != null) { dictBase.current = null; cancelDictation() } // 边听边发：先停，后面的识别结果不再写回已清空的框（同 Android）
    const t = text.trim()
    if (noSlash && cmd && (noAttach || t.split(/\s+/)[0].toLowerCase() !== '/side')) { toast(noAttach ? tr('群聊里不能用斜杠命令') : tr('先发一条消息开始这个旁聊')); return }
    // 正文超过 ATTACH_FROM 字：不直接发，转成 txt 附件放进附件条（lib/longText.ts，与 Android 同），传完再点一次发送
    if (!cmd && attachLong(t, 'typed')) { setText(''); typing.stop(); return }
    const atts = onCancelEdit ? drafts.flatMap((d) => d.status === 'done' && d.att ? [d.att] : []) : cmd && !/^\/side\s+\S/i.test(t) ? [] : store.take(draftKey) // /side 带问题：附件跟着进新旁聊
    typing.stop()
    if (onCancelEdit) {
      try { await onSend(t, atts); setText('') } catch { /* 保存失败保留原草稿和附件 */ }
      return
    }
    setText('')
    try { await onSend(t, atts, flip && stopMode && !cmd) } catch {
      // 等待发送结果时可能已经开始写下一条，恢复原文时保留后写的草稿。
      const next = sessionStorage.getItem(dk)
      setText(next ? `${text}\n${next}` : text)
    }
  }
  const onKey = (e: React.KeyboardEvent) => {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return
    if (matches.length) {
      const i = Math.min(sel, matches.length - 1)
      if (e.key === 'ArrowDown') { e.preventDefault(); setSel((sel + 1) % matches.length); return }
      if (e.key === 'ArrowUp') { e.preventDefault(); setSel((sel - 1 + matches.length) % matches.length); return }
      if (!e.shiftKey && (e.key === 'Tab' || (e.key === 'Enter' && text.toLowerCase() !== matches[i].cmd))) { e.preventDefault(); setText(matches[i].cmd + ' '); return }
      if (e.key === 'Escape') { e.preventDefault(); setDismissed(true); return }
    }
    if (mentionHits.length) {
      const i = Math.min(sel, mentionHits.length - 1)
      if (e.key === 'ArrowDown') { e.preventDefault(); setSel((i + 1) % mentionHits.length); return }
      if (e.key === 'ArrowUp') { e.preventDefault(); setSel((i - 1 + mentionHits.length) % mentionHits.length); return }
      if (!e.shiftKey && (e.key === 'Tab' || e.key === 'Enter')) { e.preventDefault(); insertMention(mentionHits[i].name); return }
      if (e.key === 'Escape') { e.preventDefault(); setDismissed(true); return }
    }
    if (e.key === 'Escape' && quote) { e.preventDefault(); onClearQuote(); return }
    if (e.key === 'Escape' && onCancelEdit) { e.preventDefault(); onCancelEdit(); return }
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit(e.altKey) }
  }
  // 粘贴：剪贴板里有文件（截图等）就作为附件加入，文字照常粘贴；超长的纯文字也转成附件
  const onPaste = (e: React.ClipboardEvent) => {
    const files = Array.from(e.clipboardData?.files ?? [])
    // 一大段纯文字（> ATTACH_FROM 字）不进输入框，转成 txt 附件
    if (!files.length) { if (attachLong(e.clipboardData?.getData('text/plain') ?? '', 'pasted')) e.preventDefault(); return }
    if (noAttach) return
    store.add(draftKey, files)
    // 同时带文字的（有的 App 复制图片时附一段说明）：文字照常进输入框，只有纯文件时才拦下默认粘贴
    if (!(e.clipboardData?.getData('text/plain') ?? '').trim()) e.preventDefault()
  }
  return (
    <div className="composer-wrap">
      {matches.length > 0 && (
        <div className="slash sq" role="listbox" id="slash-list" aria-label={tr('斜杠命令')}>
          {matches.map((s, i) => (
            <button key={s.cmd} id={'slash-' + i} role="option" tabIndex={-1} aria-selected={i === sel} onMouseEnter={() => setSel(i)} onMouseDown={(e) => e.preventDefault()} onClick={() => { setText(s.cmd + ' '); ta.current?.focus() }}>
              <code>{s.cmd}</code><span className="small muted grow">{s.desc}</span>{i === sel && <kbd className="xs">Tab</kbd>}
            </button>
          ))}
        </div>
      )}
      {mentionHits.length > 0 && (
        <div className="slash sq mention-menu" role="listbox" id="mention-list" aria-label={tr('提到群里的 Bot')}>
          <div className="t-caption mention-head">{tr('Bot')}</div>
          {mentionHits.map((m, i) => (
            <button key={m.id} id={'mention-' + i} role="option" tabIndex={-1} aria-selected={i === Math.min(sel, mentionHits.length - 1)} onMouseEnter={() => setSel(i)} onMouseDown={(e) => e.preventDefault()} onClick={() => insertMention(m.name)}>
              <BotAvatar botId={m.id} name={m.name} avatar={m.avatar} size="sm" /><span className="t-body">{m.name}</span>{m.label && <span className="t-caption mention-label">{m.label}</span>}
            </button>
          ))}
        </div>
      )}
      {micTip && <div className="composer-tip t-caption" role="status">{micTip}</div>}
      {onCancelEdit && <div className="composer-edit-bar"><span className="t-caption grow">{blockedReason}</span><button className="btn sm" onClick={onCancelEdit}>{tr('取消编辑')}</button></div>}
      {!cmd && looksLikeCredential(text) && <div className="composer-tip t-caption" role="status">{masking === false ? tr('这像是密码或验证码，建议不要发送。') : tr('这像是密码或验证码，发送时会隐去。')}</div>}
      {drafts.some((d) => d.kind === 'image') && <VisionTip />}
      <div className={`composer sq ${quote ? 'has-quote' : ''} ${over ? 'drop-over' : ''}`}>
        {(quote || drafts.length > 0) && <div className="composer-context">
          {quote && <QuotePreview role={quote.role} text={quote.text} name={name} onDismiss={() => { onClearQuote(); ta.current?.focus() }} />}
          {drafts.length > 0 && <AttachStrip k={draftKey} drafts={drafts} />}
        </div>}
        <textarea ref={ta} rows={1} value={text} onChange={(e) => { if (dictBase.current != null) { dictBase.current = null; stopDictation() } setText(e.target.value); typing.input(e.target.value) }} onBlur={() => typing.stop()} onKeyDown={onKey} onPaste={onPaste} placeholder={mic === 'listening' && !text ? tr('正在听…') : mic === 'preparing' && !text ? tr('正在准备…') : placeholder} aria-label={tr('消息')}
          aria-autocomplete="list" aria-controls={matches.length ? 'slash-list' : mentionHits.length ? 'mention-list' : undefined} aria-activedescendant={selectedOption} />
        <div className="composer-row">
          {!noAttach && <button className="icon-btn composer-add" onClick={() => pick.current?.click()} aria-label={tr('添加附件')} title={tr('添加附件')}><Icon name="plus" /></button>}
          <input ref={pick} type="file" multiple hidden onChange={(e) => { if (e.target.files?.length) store.add(draftKey, e.target.files); e.target.value = ''; ta.current?.focus() }} />
          {execMode && <ExecModeSwitch />}
          <span className="grow" />
          {/* 无本机识别引擎时隐藏麦克风。缺权限时保留说明入口。 */}
          {mic !== 'hidden' && <button className={'icon-btn composer-mic' + (mic === 'listening' || mic === 'finishing' || mic === 'preparing' ? ' on' : '') + (mic === 'finishing' || mic === 'preparing' ? ' finishing' : '') + (mic === 'off' ? ' off' : '')}
            onClick={onMic} aria-pressed={mic === 'listening'} aria-disabled={mic === 'off' || mic === 'finishing' || undefined}
            aria-label={mic === 'listening' ? tr('停止语音输入') : mic === 'finishing' ? tr('正在识别') : mic === 'preparing' ? micWait : mic === 'off' ? tr('语音输入不可用：{0}', reasonText(dict.reason)) : tr('语音输入')}
            title={mic === 'listening' ? tr('停止语音输入') : mic === 'finishing' ? tr('正在识别') : mic === 'preparing' ? micWait : mic === 'off' ? reasonText(dict.reason) : tr('语音输入')}><Icon name="mic" /></button>}
          <span className="send-slot">
            {(!onCancelEdit && !hasInput && stopMode) ? (
              <button key="stop" className="send stop" onClick={onStop} aria-label={queued ? tr('停止这一轮，排着的下一条会接上') : tr('停止回复')} title={queued ? tr('停止这一轮，排着的下一条会接上') : tr('停止回复')}><Icon name="stop" fill /></button>
            ) : (
              <button key="send" className="send" onMouseDown={(e) => e.preventDefault()} onClick={(e) => submit(e.altKey)} disabled={!canSend} aria-label={disabled ? tr('还没连上，暂时发不出去') : blockedReason || (failedAtt ? tr('有附件没传上去，重试或移除后再发') : onCancelEdit ? tr('保存') : stopMode && !cmd ? busyTip : tr('发送'))} title={disabled ? tr('还没连上，暂时发不出去') : blockedReason || (failedAtt ? tr('有附件没传上去，重试或移除后再发') : onCancelEdit ? tr('保存') : stopMode && !cmd ? busyTip : tr('发送'))}><Icon name={onCancelEdit ? 'check' : 'send'} /></button>
            )}
          </span>
        </div>
      </div>
    </div>
  )
}

// 整轮对话共用一个高光。复用文件卡的图标和布局，不挂载打开、下载或菜单动作。
function TourChat() {
  return (
    <div className="chat main-chat tour-chat">
      <div className="thread tour-thread">
        <div className="thread-inner" role="log" aria-live="off" aria-label={tr('聊天记录')}>
          <div data-tour="chat-aha">
            <div className="msg user first">
              <div className="bubble-wrap"><div className="bubble tour-bubble-text">{TOUR_CHAT_USER}</div></div>
            </div>
            <div className="msg assistant first">
              <div className="bubble-wrap"><div className="bubble tour-bubble-text">{TOUR_CHAT_REPLY}</div></div>
              {TOUR_GOALS.map(({ goal_id, title, card }) => (
                <div key={goal_id} className="card-slot">
                  <div className="bubble card-host">
                    <div className="pcard sq file-card">
                      <div className="file-row">
                        <div className="file-main">
                          <span className="file-open">
                            <FileBadge ext={card.ext} />
                            <span className="file-name">{card.ready ? title + '.' + card.ext : title}</span>
                          </span>
                          <span className="t-caption muted">{card.ready && typeName(card.ext) + ' · '}{card.status}</span>
                        </div>
                      </div>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>
      <div className="chat-dock">
        <div className="composer sq tour-composer">
          <textarea rows={1} readOnly value="" disabled aria-label={TOUR_CHAT_PLACEHOLDER} />
          <div className="composer-row">
            <span className="send-slot"><button className="send" type="button" disabled aria-label={tr('发送')}><Icon name="send" /></button></span>
          </div>
        </div>
      </div>
    </div>
  )
}

/** 二维码弹窗在设备页里（带整页依赖）：点开才加载，不进主聊天首屏（同 components/InstallHint.tsx 的做法） */
const AddPhone = lazy(() => import('./Devices').then((m) => ({ default: m.AddPhone })))

/** 收尾轻卡（只有「开始使用」正常走完才出现）：复用本页 InstallPhoneHint 的样式，不锁输入框，也不写 Core。 */
function TourPhoneCard() {
  const devs = useQuery<{ this_node_id: string | null; devices: { node_id: string }[] }>('devices.list', {}, ['devices.updated']).data
  const [open, setOpen] = useState(false)
  // 打开二维码时已有的设备：新接入的那台不在里面，AddPhone 据此提示「手机已接入」并关掉
  const known = [...(devs?.devices ?? []).map((d) => d.node_id), ...(devs?.this_node_id ? [devs.this_node_id] : [])]
  return (
    <div className="fs-doing fs-hint tour-phone-card">
      <span className="t-card-title">{TOUR_PHONE_TITLE}</span>
      <div className="t-caption fs-doing-progress">{TOUR_PHONE_BODY}</div>
      <div className="fs-hint-actions">
        <button type="button" className="btn sm primary" onClick={() => setOpen(true)}><Icon name="phone" size={16} />{TOUR_PHONE_ACTION}</button>
        <button type="button" className="btn sm ghost" onClick={() => hidePhoneCard()}>{TOUR_PHONE_DISMISS}</button>
      </div>
      {open && <Suspense fallback={null}><AddPhone known={known} onClose={() => setOpen(false)} /></Suspense>}
    </div>
  )
}

/** 选了图、现在用的模型看不了图又没有别的来源能转述：发之前说一句只送文字（models.vision；旧 Core 没有这个方法时不提示） */
function VisionTip() {
  const { data } = useQuery<VisionState>('models.vision', {}, ['models.updated'])
  const tip = visionTip(data)
  return tip ? <div className="composer-tip t-caption" role="status">{tip}</div> : null
}

/** 已选附件条（§2.3）：图片缩略图 / 文件色块 + 名称 + 大小；上传中进度环，失败红边点一下重传，× 移除 */
/** 草稿图片预览：本地刚选的是 blob: 地址；编辑排队消息 restore 回来的是 /v1/files 相对地址，
 *  图片标签带不了 Authorization 头，必须像聊天气泡里的图一样走短期票据（P1-3）。 */
function DraftImage({ preview, alt }: { preview: string; alt: string }) {
  const c = useCore()
  const remote = preview.startsWith('/')
  const [retry, setRetry] = useState(0)
  const [bad, setBad] = useState(false)
  const src = useTicketSrc(c, remote ? preview : '', retry)
  if (remote && bad) return <FileBadge ext="img" size={36} />
  return <img src={remote ? src || undefined : preview} alt={alt} onError={() => {
    if (!remote) return
    if (retry < 1) { c.dropTicket(preview); setRetry((n) => n + 1); return }
    setBad(true)
  }} />
}

function AttachStrip({ k, drafts }: { k: string; drafts: Draft[] }) {
  const c = useCore()
  const s = attach(c)
  return (
    <div className="attach-strip" role="list" aria-label={tr('附件')}>
      {drafts.map((d) => {
        const busy = d.status === 'uploading'
        const label = d.status === 'error' ? d.err || tr('没传上去，点一下重试') : d.status === 'waiting' ? tr('等待上传') : busy ? tr('正在上传') : ''
        const ext = (d.name.split('.').pop() || '').toLowerCase()
        const content = <>
          {d.kind === 'image' && d.preview
            ? <DraftImage preview={d.preview} alt={d.name} />
            : <><FileBadge ext={ext} size={36} /><span className="attach-meta"><span className="ell">{d.name}</span><span className="xs muted ell">{label || fmtSize(d.size)}</span></span></>}
          {busy && <span className="attach-ring" style={{ ['--p' as string]: Math.round(d.progress * 100) }} aria-hidden="true" />}
        </>
        return (
          <div key={d.id} role="listitem" className={`attach-item ${d.kind} ${d.status}`} title={label ? `${d.name} · ${label}` : d.name}>
            {d.status === 'error'
              ? <button type="button" className="attach-body" onClick={() => s.retry(k, d.id)} aria-label={tr('重新上传 {0}', d.name)}>{content}</button>
              : <div className="attach-body">{content}</div>}
            <button className="attach-x" onClick={() => s.remove(k, d.id)} aria-label={tr('移除 {0}', d.name)}><Icon name="close" size={12} /></button>
          </div>
        )
      })}
    </div>
  )
}

/** 图片走 inline 显示：保留原查询串（以后可能带 access_token 等），只追加 inline=1（和 Android withInline 一致） */
const withInline = (u: string) => (/[?&]inline=/.test(u) ? u : u + (u.includes('?') ? '&' : '?') + 'inline=1')

/** 用户气泡里的附件（§2.19）：图片 1 张大图、2–4 张两列、超过 4 张第 4 格「+N」，点开看大图；文件同文件卡样式（AttachmentFile） */
function UserAttachments({ list, after, className = '' }: { list: NonNullable<Message['attachments']>; after?: ReactNode; className?: string }) {
  const imgs = list.filter((a) => a.kind === 'image')
  const files = list.filter((a) => a.kind !== 'image')
  // 用户发的图与助手的图同一套（E21）：单张按比例、高不超过 320，两列网格 +N，骨架、失败重试，全屏看图有关闭 / 保存
  const images: Img[] = imgs.map((a) => ({ url: withInline(a.url), alt: a.name, name: a.name, width: a.width, height: a.height }))
  return (
    <div className={`user-atts ${className} ${imgs.length ? 'has-img' : ''}`}>
      {imgs.length > 0 && <ImageGrid images={images} />}
      {/* 文件附件（media-file-packages MF-10）：同产物的点按规则与预览页，⋯ 里下载（macOS 另有打开 / 在 Finder 中显示 / 分享），下载中 / 失败显示在卡上 */}
      {files.map((a) => <AttachmentFile key={a.file_id} a={a} />)}
      {after}
    </div>
  )
}


/** 群聊作者行（照 Grok sand-group-author）：Bot 头像 + 名字，连续同一个 Bot 只画一次；成员已移除时写「已离开的 Bot」 */
function AuthorRow({ group, botId }: { group: Group; botId?: string }) {
  const m = group.members.find((x) => x.bot_id === botId)
  const name = m?.name ?? tr('已离开的 Bot')
  return <div className="group-author t-caption"><BotAvatar botId={m?.bot_id} name={name} avatar={m?.avatar} size="sm" /><span>{name}</span></div>
}

/** C1：剪贴板里有共享算力口令时在输入框上方提示（share_receive 模块；Figma「11 共享算力」C1）。回到前台 / 聚焦时读一次，点 × 这个口令不再提示 */
function ClipShare() {
  const on = useModule('share_receive')
  const [code, setCode] = useState<string | null>(null)
  useEffect(() => {
    if (!on) { setCode(null); return }
    let alive = true
    // 暂存着、等 Core 连上就弹「接受算力分享」的那个口令不再出提示条：两个同时在屏幕上，确认框的遮罩还挡住提示条（S29）
    const check = () => { if (document.visibilityState === 'visible') readClipboardCode().then((x) => { if (alive) setCode(x && findCode(getPendingCode()) === x ? null : x) }) }
    const handled = (e: Event) => setCode((c) => (c === (e as CustomEvent<string>).detail ? null : c))
    check()
    window.addEventListener('focus', check); document.addEventListener('visibilitychange', check); window.addEventListener(HANDLED_EVENT, handled)
    return () => { alive = false; window.removeEventListener('focus', check); document.removeEventListener('visibilitychange', check); window.removeEventListener(HANDLED_EVENT, handled) }
  }, [on])
  if (!code) return null
  const close = () => { dismissCode(code); setCode(null) }
  return (
    <div className="clip-share-row">
      <div className="clip-share" role="status">
        <Icon name="link" />
        <span className="grow"><span className="t-body shr-strong">{tr('识别到算力链接')}</span>
          {/* 缩短显示的口令带省略号：这一行不许手选复制，免得把省略号当成口令的一部分抄走 */}
          <span className="t-caption muted" style={{ userSelect: 'none' }}>{tr('{0} · 添加后就能用对方分享的算力', shortCode(code))}</span></span>
        <button className="btn primary sm" onClick={() => { dismissCode(code); setCode(null); go('settings', { p: 'model', s: 'new', code }) }}>{tr('添加')}</button>
        <button className="icon-btn" onClick={close} aria-label={tr('不再提示这个口令')} title={tr('不再提示这个口令')}><Icon name="close" size={16} /></button>
      </div>
    </div>
  )
}
