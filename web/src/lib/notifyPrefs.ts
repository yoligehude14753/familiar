// 通知偏好与“这个事件要不要弹系统通知”的判定（specs/settings-notify-appearance.md §3.4–§3.8）。
// 偏好只存本机：浏览器 localStorage['pam.notify']；macOS 壳以原生注入的 __PAM_NATIVE__.notify_prefs 为准，改动经桥 notify.prefs.set 交原生保存，
// 授权状态读原生 permissions.get、申请走 notify.auth.request、去开启走 permissions.open{kind:'notifications'}；
// 系统通知由原生按自己那条连接弹（AppState.handleEvent），页面不再弹。推不推由 Core 的 push 戳定（docs/design/push.md），端上只照做，Familiar 在前台时再压掉。用法：设置 → 通知页读写 notifyPrefs；client.ts 收到事件调 handleNotifyEvent。
import { useSyncExternalStore } from 'react'
import { isElectronShell, nativeCall, nativePost, nodeId as selfNode, notifyRoute, shellCan } from './bridge'
import { t } from './i18n'
import { attending } from './attention'
import { displayTitle } from './labelText'

/** macOS 壳自己按 Core 事件弹通知、授权问原生；Windows 壳和浏览器一样由页面弹（Notification API） */
const nativeNotifies = () => shellCan('native_notify')

export interface NotifyPrefs { enabled: boolean }
const DEFAULTS: NotifyPrefs = { enabled: true }
const KEY = 'pam.notify'
/** 只为这么久以内的事件弹通知，防重连补推（三端统一 10 分钟） */
const FRESH_MS = 10 * 60_000
/** Core 钟减本机钟（毫秒）：hello_ok.now_ms 到时记下（client.ts 调 noteCoreNow）。事件的 ts_ms 是 Core 钟，本机钟快慢多少都按 Core 钟比（G-C8-07）；旧 Core 不给时为 0 */
let coreSkewMs = 0
export function noteCoreNow(nowMs: unknown, localNow = Date.now()) {
  coreSkewMs = typeof nowMs === 'number' && nowMs > 0 ? nowMs - localNow : 0
}
/** 这个事件是不是 10 分钟内的（按 Core 钟）；不带 ts_ms 的当旧事件 */
export function freshEvent(tsMs: number | undefined, localNow = Date.now()) {
  return !!tsMs && localNow + coreSkewMs - tsMs < FRESH_MS  // 边界同 Android / macOS：正好 10 分钟算旧（r2 S20-F2）
}

const clean = (o: any): Partial<NotifyPrefs> =>
  Object.fromEntries(Object.entries(o && typeof o === 'object' ? o : {}).filter(([k, v]) => k in DEFAULTS && typeof v === 'boolean'))
function load(): NotifyPrefs {
  const n = (window as any).__PAM_NATIVE__?.notify_prefs
  if (n && typeof n === 'object') return { ...DEFAULTS, ...clean(n) }
  try { return { ...DEFAULTS, ...clean(JSON.parse(localStorage.getItem(KEY) || '{}')) } } catch { return { ...DEFAULTS } }
}
let prefs = load()
const subs = new Set<() => void>()
const emit = () => subs.forEach((f) => f())
export const notifyPrefs = {
  get: () => prefs,
  set(patch: Partial<NotifyPrefs>) {
    prefs = { ...prefs, ...patch }
    try { localStorage.setItem(KEY, JSON.stringify(prefs)) } catch { /* 存不上就只在本次生效 */ }
    nativePost({ type: 'notify.prefs.set', prefs })
    emit()
  },
  subscribe(f: () => void) { subs.add(f); return () => { subs.delete(f) } },
}
export const useNotifyPrefs = () => useSyncExternalStore(notifyPrefs.subscribe, notifyPrefs.get)

// ---- 系统授权（§3.5）
/** granted 已授权；default 未决定（还没向系统申请过）；denied 浏览器拒绝（网页打不开浏览器设置）；system_denied macOS 上用户拒绝了 / 系统设置里关了；
 *  request_failed macOS 申请过但系统没弹授权框、直接报错（app 不在「应用程序」里、被系统隔离运行等），状态仍是未决定；
 *  insecure 非安全上下文（http:// 的局域网 / IP 地址，浏览器不给通知，换 https 地址就行）；unsupported 浏览器没有 Notification */
export type AuthState = 'granted' | 'default' | 'denied' | 'system_denied' | 'request_failed' | 'insecure' | 'unsupported'
// 思路出处：nanoMuse web/src/push.ts 的 PushState（unsupported / insecure / denied 分开说）（GPL-3.0-or-later，commit f86708a）
const browserAuth = (): AuthState | null => !window.isSecureContext ? 'insecure' : !('Notification' in window) ? 'unsupported' : null
/** permissions.get 的结果 → AuthState：先认 notifications_state（granted / denied / not_determined / request_failed），
 *  旧版原生只有 notifications（granted / denied / unknown）；都不认识就当已授权（不提示） */
export function nativeAuthOf(r: { notifications?: string; notifications_state?: string } | null | undefined): AuthState {
  switch (r?.notifications_state) {
    case 'granted': return 'granted'
    case 'denied': return 'system_denied'
    case 'not_determined': return 'default'
    case 'request_failed': return 'request_failed'
  }
  const v = r?.notifications
  return v === 'denied' ? 'system_denied' : v === 'unknown' ? 'default' : 'granted'
}
async function nativeAuth(): Promise<AuthState> {
  return nativeAuthOf(await nativeCall<{ notifications?: string; notifications_state?: string }>({ type: 'permissions.get' }))
}
/** 能同步读到的授权状态（浏览器）；macOS 壳要问原生，返回 null（页面先按本机偏好显示，不闪成灰） */
export function authStateSync(): AuthState | null {
  if (nativeNotifies()) return null
  return browserAuth() ?? Notification.permission as AuthState
}
export async function authState(): Promise<AuthState> {
  if (nativeNotifies()) return nativeAuth()
  return browserAuth() ?? Notification.permission as AuthState
}
/** 只能在用户手势里调（打开总开关时） */
export async function requestAuth(): Promise<AuthState> {
  if (nativeNotifies()) { await nativeCall({ type: 'notify.auth.request' }); return nativeAuth() }
  const no = browserAuth()
  if (no) return no
  try { return (await Notification.requestPermission()) as AuthState } catch { return Notification.permission as AuthState }
}
export function openSystemSettings() { nativePost({ type: 'permissions.open', kind: 'notifications' }) }

// ---- 判定（§3.8）：只在浏览器里弹；macOS 壳由原生弹
const shown = new Set<string>()
const live = new Map<string, Notification>()  // 还挂着的通知：tag → 通知
const liveSid = new Map<string, string>()  // 通知 tag → 所在会话：别的设备读过撤消息、会话被归档 / 删除时全撤（T-154）
const focused = () => attending()  // 同已读判定（lib/attention）
const route = () => location.hash.replace(/^#\/?/, '')
const sidOf = (s?: string | null) => s || 'main'

/** id 只防同一件事弹两次；tag 相同的新通知替换旧的（同会话同一类消息只留一条，替换时不再响）；sticky=blocked：卡在你身上的，留在屏幕上直到点掉（审批级）；
 *  sid：所在会话，读过 / 归档 / 删除时撤掉。返回弹没弹出来 */
function show(id: string, title: string, body: string, open: () => void, alert = true, sticky = false, sid?: string, tag = id): boolean {
  if (shown.has(id)) return false
  shown.add(id)
  try {
    const n = new Notification(title, { body, icon: './mili/icon.png', tag, silent: !alert, requireInteraction: sticky })
    n.onclick = () => { window.focus(); if (isElectronShell()) nativePost({ type: 'window.show' }); open(); n.close() }
    n.onclose = () => { if (live.get(tag) === n) { live.delete(tag); liveSid.delete(tag) } }
    live.set(tag, n)
    if (sid) liveSid.set(tag, sid); else liveSid.delete(tag)
    return true
  } catch { return false /* 部分移动浏览器只允许 ServiceWorker 通知，忽略 */ }
}
function close(tag: string) { live.get(tag)?.close(); live.delete(tag); liveSid.delete(tag) }

/** 这个会话弹过、还挂着的通知全部撤掉；onlyMsgs：只撤消息通知（同 macOS Notifier.clearSession、Android sessions.updated） */
export function closeSessionNotes(sid: string, onlyMsgs = false) {
  for (const [tag, s] of [...liveSid]) if (s === sid && (!onlyMsgs || tag.startsWith('msg:'))) close(tag)
}

/** Core 的站外通知判定（docs/design/push.md）：bot_message / approval.requested 带 push = {cls, alert} 或 null。
 *  null = 只在站内，不弹；undefined = 旧 Core 没盖这个戳，按旧规则。 */
export type Push = { cls: 'blocked' | 'asked' | 'urgent' | 'security'; alert: boolean; key?: string }
export function pushOf(p: any): Push | null | undefined {
  return p && 'push' in p ? (p.push ?? null) : undefined
}
/** Core 放行的这条，端上还要不要弹：Familiar 此刻在前台就不弹（站内看得到）；你要的提醒只有正看着那个会话才不弹 */
export function pushNow(push: Push, foreground: boolean, viewing: boolean): boolean {
  if (push.cls === 'security') return true // 登录安全通知（新设备加入、口令变更…）：在前台也弹，不受档位和安静时段限制
  return !(foreground && (push.cls !== 'asked' || viewing))
}

/** 断线超过这么久再连上，补推来的事件只弹还在等他点头的（blocked） */
export const LONG_OFFLINE_MS = 10 * 60_000
/** 这条是离线超过 10 分钟后重连补推来的：只有卡在你身上的还弹，到点提醒、任务结果、主动消息不补、不汇总（同 Android / macOS PushGate.replaySkips）。
 *  「补推来的」按 seq 判：seq ≤ hello_ok.seq（连上那一刻 Core 的最大 seq）就是连上之前产生的。不拿事件的 ts_ms（Core 钟）比本机钟，钟差多大都不会误判（r2 S20-F1）。
 *  用例：proto/vectors/notify_replay.json */
export function replaySkips(seq: number | undefined, helloSeq: number, offlineMs: number, cls?: string): boolean {
  return offlineMs > LONG_OFFLINE_MS && !!seq && seq <= helloSeq && cls !== 'blocked' && cls !== 'security'
}
/** 通知标题：Core 给了标签（mili 自己发起的那几类，msg_label）就用它的一行「哪一类 · 哪一件 · 状态」；
 *  没给的按来源（定时任务结果写「定时任务」、到点提醒写「提醒」）；响到什么程度另按 push.cls */
export function noteTitle(p: any, assistant: string): string {
  if (typeof p.label?.text === 'string' && p.label.text) {
    // text 中的主题已被 Core 截短。先看未截短的标题，避免仅剩几位的编号绕过过滤。
    const { title, cat, status } = p.label
    if (title && !displayTitle(title) && cat) return [cat, status].filter(Boolean).join(' · ')
    const text = p.label.text.split(' · ').map((part: string) =>
      part.split(' › ').map(displayTitle).filter(Boolean).join(' › ')).filter(Boolean).join(' · ')
    if (text) return text
  }
  if (p.notify_kind === 'reminder') return t('提醒')
  if (p.source === 'task') return t('定时任务')
  return displayTitle(p.title) || assistant
}

// ---- 连接（client.ts 在 hello_ok 时调）：窗口不在前台时补弹仍在等的审批（同 macOS / Android backfillApprovals）；
// 在前台时页面里的审批卡就看得到，不一次弹一串
let assistantName = 'mili'
type Req = <T = any>(method: string, params?: any) => Promise<T>
let req: Req | null = null
let offlineSince: number | null = null
/** 连上那一刻 Core 的最大 seq（hello_ok.seq）：seq 不大于它的事件是重连补推来的（replaySkips） */
let helloSeq = 0
let offlineMs = 0
/** 连着时断了（client.ts）：记下从什么时候开始离线 */
export function onNotifyDisconnected() { if (offlineSince == null) offlineSince = Date.now() }
/** 真弹出来了才告诉 Core 记一笔（push.shown）：没弹的不占后面的间隔和去重。旧 Core 没有 key、没有这个方法，忽略 */
function reportShown(push: Push | null | undefined, event: string, sid?: string) {
  if (!push?.key || !req) return
  req('push.shown', { key: push.key, cls: push.cls, alert: push.alert, event, session_id: sid || '' }).catch(() => {})
}
// 「推到系统通知的事」含不含等你处理的（push.settings 的 classes，连上时读、push.settings.updated 时换）；读不到按含
let blockedOn = true
/** Windows 壳下好新版时问（windows/src/main.ts）：「新版本准备好了」这条系统通知能不能发——通知总开关开着、等你处理的那类推到系统通知 */
export const updateNotifyAllowed = () => prefs.enabled && blockedOn
;(window as any).pamNative && ((window as any).pamNative.updateNotifyAllowed = updateNotifyAllowed)

/** seq：hello_ok.seq（连上那一刻 Core 的最大 seq）；离线时长仍用本机钟的两次差值，没有钟差问题 */
export function onNotifyConnected(r: Req, assistant: string, seq?: unknown) {
  assistantName = assistant
  req = r
  r<{ classes?: string[] }>('push.settings').then((s) => { if (Array.isArray(s?.classes)) blockedOn = s.classes.includes('blocked') }, () => {})
  offlineMs = offlineSince == null ? 0 : Date.now() - offlineSince
  helloSeq = typeof seq === 'number' && seq > 0 ? seq : 0
  offlineSince = null
  if (nativeNotifies() || !('Notification' in window)) return
  // 重连对账（S10-F1）：Core 的待批列表是权威。断线期间被别处决定 / 删掉的卡，approval.decided / deleted 可能永远补不到，
  // 所以每次连上都按列表撤掉不在待批里的 ap:*；请求失败不对账（不能把失败当成空列表、撤掉真待批的）
  const backfill = Notification.permission === 'granted' && prefs.enabled && !focused()
  // 补弹断线期间漏掉的审批：设置里把「卡在你身上的事」关了（push.settings 不含 blocked）就不补；旧 Core 没有这个方法照旧补
  r<{ classes?: string[] }>('push.settings').then((s) => s?.classes?.includes('blocked') ?? true, () => true).then((on) => {
    r<{ approvals?: any[] }>('approvals.list').then((x) => reconcileApprovals(x?.approvals || [], backfill && on)).catch(() => {})
  })
}

/** 审批通知按 Core 的待批列表对齐：不在待批里的 ap:* 撤掉，backfill 时把还在等的补弹出来。返回撤掉了哪些 approval_id */
export function reconcileApprovals(approvals: any[], backfill: boolean): string[] {
  const pending = new Set(approvals.filter((a) => a?.approval_id && (!a.status || a.status === 'pending')).map((a) => String(a.approval_id)))
  const closed: string[] = []
  for (const tag of [...live.keys()]) {
    if (tag.startsWith('ap:') && !pending.has(tag.slice(3))) { close(tag); closed.push(tag.slice(3)) }
  }
  if (backfill) approvals.forEach((a) => showApproval(a))
  return closed
}

function showApproval(p: any, alert = true): boolean {
  if (!prefs.enabled || p.auto || (p.status && p.status !== 'pending') || !p.approval_id) return false
  // 通知的标题和正文是 Core 按界面语言拼好的（approval.requested.notify.title / body），端上只显示
  if (!p.notify?.title) return false
  return show('ap:' + p.approval_id, String(p.notify.title), String(p.notify.body ?? ''),
    // 落点 = 审批卡所在会话：来源不是聊天（定时任务 / 点子 / 动态 / 主动）的卡在主聊天，不去隐藏的执行会话（同 Android）
    () => { location.hash = notifyRoute({ session_id: (p.source?.kind ?? 'chat') === 'chat' ? p.session_id : null, approval_id: p.approval_id }) }, alert, true, p.session_id)
}

/** 对应内容此刻就在前台可见（§3.8）：窗口有焦点，且停在这条消息所在的会话（不带 s 的聊天路由是主聊天 main） */
function inViewSession(sid?: string) {
  if (!focused()) return false
  const [path, qs = ''] = route().split('?')
  if (path !== 'chat') return false
  return (new URLSearchParams(qs).get('s') || 'main') === (sid || 'main')
}

/** 收到 Core 事件时调用；决定弹不弹、弹什么、点了去哪 */
export function handleNotifyEvent(ev: { event: string; payload?: any; ts_ms?: number; seq?: number }, assistant = assistantName) {
  if (ev.event === 'push.settings.updated' && Array.isArray(ev.payload?.classes)) blockedOn = ev.payload.classes.includes('blocked')
  if (nativeNotifies() || !('Notification' in window)) return
  const p = ev.payload || {}
  if (ev.event === 'approval.decided' || ev.event === 'approval.deleted') { close('ap:' + p.approval_id); return }
  if (ev.event === 'sessions.updated') {
    // 别的设备读过：只撤消息（审批还等着批）；归档 / 删除：这个会话弹过的全撤
    if (p.change === 'seen') closeSessionNotes(sidOf(p.session_id), true)
    else if (p.change === 'archived' || p.change === 'deleted') closeSessionNotes(sidOf(p.session_id))
    return
  }
  if (Notification.permission !== 'granted' || !prefs.enabled) return
  // 不带 ts_ms 的事件当作旧事件，不弹（三端统一，§3.8）
  if (!ev.ts_ms || !freshEvent(ev.ts_ms)) return
  // 推不推由 Core 定（push）；动态更新、做完的结果、后台进展只在站内，不弹
  const push = pushOf(p)
  switch (ev.event) {
    case 'bot_message': {
      if (push === null) return
      if (push === undefined && (p.route === 'in_app' || inViewSession(p.session_id))) return  // 旧 Core
      if (push && (!pushNow(push, focused(), inViewSession(p.session_id)) || replaySkips(ev.seq, helloSeq, offlineMs, push.cls))) return
      const id = 'msg:' + (p.message_id || ev.ts_ms)
      const sid = sidOf(p.session_id)
      const open = () => { location.hash = notifyRoute(p) }
      // 标题按来源（noteTitle）；响到什么程度按 Core 给的类：卡在你身上的留在屏幕上直到点掉（审批级），你要的提醒照响
      if (show(id, noteTitle(p, assistant), String(p.notify_body ?? ''), open, push?.alert ?? true, push?.cls === 'blocked', sid,
        `msg:${sid}:${push?.cls ?? 'msg'}`)) reportShown(push, ev.event, p.session_id)
      return
    }
    case 'security.notice': {
      // 登录安全通知（新设备加入、口令变更、恢复码被用、其他设备被退出）：文案由 Core 写好；做这件事的就是这台设备时不弹；留到点掉
      if (push === null || !p.event_id || !(p.notify_title || p.notify_body)) return
      if (p.actor_node_id && p.actor_node_id === selfNode()) return
      if (replaySkips(ev.seq, helloSeq, offlineMs, push?.cls)) return
      if (show('sec:' + p.event_id, String(p.notify_title || t('登录动态')), String(p.notify_body || ''), () => { location.hash = '#/settings?p=devices' }, push?.alert ?? true, true)) reportShown(push, ev.event)
      return
    }
    case 'approval.requested': {
      if (push === null || (push && !pushNow(push, focused(), false))) return
      // 离线超过 10 分钟重连补推来的旧审批可能早就批过了：以连上时 approvals.list 补弹的为准
      if (offlineMs > LONG_OFFLINE_MS && !!ev.seq && ev.seq <= helloSeq) return
      if (showApproval(p, push?.alert ?? true)) reportShown(push, ev.event, p.session_id)
      return
    }
  }
}
