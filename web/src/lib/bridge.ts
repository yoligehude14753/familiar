// macOS 原生桥：window.webkit.messageHandlers.pam 存在时，凭证与通知交给原生；否则用 localStorage / Web Notification。
// 原生 → 页面：在页面加载前注入 window.__PAM_NATIVE__ = {session:{...}}，或之后调用 window.pamNative.setSession(obj)。
// 页面 → 原生：postMessage({type:'ready'|'session.save', ...})；通知偏好的桥消息见 lib/notifyPrefs.ts。
// 原生注入的 __PAM_NATIVE__.node_id：web 层自动登录时沿用原生的 node_id，刷新令牌两层共用。
// 通知（proactive-ui）：原生壳里 bot_message / 审批通知由原生按 Core 事件弹，点开按 hash 路由落点；页面不再发 notify 桥消息。
//   通知授权用 permissions.get 的 notifications 字段（granted/denied/default），「去开启」发 permissions.open{kind:'notifications'}。
// OTA：原生把“已下载并校验好的新版”推给页面（__PAM_NATIVE__.update / pamNative.setUpdate / 回复 update.get），侧边栏显示小标记；点了 postMessage({type:'update.install'})。
import type { LoginResult } from './types'

declare const __PAM_VERSION__: string // vite.config.ts define：仓库 VERSION
declare const __PAM_BUILD__: string // vite.config.ts define：环境变量 PAM_BUILD，没有为空串
declare const __PAM_NOTES__: string // vite.config.ts define：这一版的更新说明（PAM_RELEASE_NOTES / 英文构建的 PAM_RELEASE_NOTES_EN，「；」分隔），没有为空串

export interface StoredSession extends LoginResult { base: string; node_id: string; saved_at: number }

const KEY = 'pam.session'
const handler = (): { postMessage(m: unknown): void } | undefined => (window as any).webkit?.messageHandlers?.pam

export const isNative = () => !!handler()
/** Windows 壳（windows/，Electron）：会话、入口、更新走原生桥，但它不听 Core 事件弹通知、也不是 Mac 节点——通知由页面弹，向 Core 报 web */
export const isWindowsShell = () => isNative() && (window as any).__PAM_NATIVE__?.platform === 'windows'
/** Linux 壳（linux/，Electron：.deb / AppImage，D3）：和 Windows 壳同一套职责——会话、入口、更新走原生桥，通知由页面弹，向 Core 报 web，
 *  本机核安装走壳的 localcore.*；它一样不是 Mac 节点（没有本机凭据文件、本机权限页、Finder 那些 macOS 原生实现） */
export const isLinuxShell = () => isNative() && (window as any).__PAM_NATIVE__?.platform === 'linux'
/** Electron 外壳（Windows / Linux 桌面壳）：它们共有的那些行为（回包内分流页、页面弹通知、shell 自己处理更新失败）按这一条判 */
export const isElectronShell = () => isWindowsShell() || isLinuxShell()
/** iPhone 壳（ios/）：连用户自己 Core 的窗口；能力全按 __PAM_NATIVE__.capabilities 声明，不带 Mac 壳自带的那些 */
export const isIosShell = () => isNative() && (window as any).__PAM_NATIVE__?.platform === 'ios'
/** Mac 壳：本机凭据（0600 文件）、本机权限、ssh 装服务器、dev.get 这些只有 macOS 原生实现（Electron 壳都不是 Mac 壳） */
export const isMacShell = () => isNative() && !isElectronShell() && !isIosShell()

// ---- 壳的能力：走原生还是走浏览器做法，按壳声明的能力（__PAM_NATIVE__.capabilities）定，不按「在不在壳里」。
// Mac 壳只声明了后来加的几项（app_lock / dictation / own_machine_ssh），下面这些是它一直就有的，按 Mac 壳自带算。
export type ShellCap =
  | 'files'          // 文件下载 / 打开 / 快速查看 / 在 Finder 中显示 / 分享 / 拖出（file.*）；没有就交浏览器下载
  | 'custom_entry'   // 自选入口交壳保存并在下次启动注入（entry.custom.set）；没有就存本页 localStorage
  | 'tab_order'      // 选项卡顺序交壳保存（各线路地址不同、localStorage 分开）
  | 'native_notify'  // 壳按 Core 事件自己弹系统通知、授权问壳；没有就由页面弹
  | 'exec_mode_confirmation' // 壳同步落盘完全权限风险确认，按主机和账号隔离
  | 'permissions'    // 本机权限页（三档、系统授权、屏蔽文件夹）
  | 'share_code'     // 壳读剪贴板里的分享口令、记下启动时的口令；没有就用浏览器剪贴板
  | 'share_check'    // 壳在装本机服务之前先问分享通道：这个口令还能不能用（share.check，windows/src/share-check.ts）；没有就不预检，装好后的确认框再验
  | 'first_run'      // 壳的首次运行流程
  | 'dev'            // 开发者选项（本地核、前端覆盖）
  | 'vault'          // 服务器凭据存本机（0600 文件）
  | 'app_lock' | 'dictation' | 'own_machine_ssh' | 'local_core'
  | 'device_verify'  // 重置、恢复前弹系统验证（device.verify）；没有就按 Core 要求输登录口令
  | 'own_familiar'       // 被移除页「用我自己的 Familiar」：壳丢掉原来的入口和会话，回分流页在这台电脑上运行（own_familiar）
  | 'privacy_notice' // 设置 › 关于「内容会发到哪里」：壳弹原生的告知与同意说明页（iPhone，privacy.show）
  | 'update_on_connect' // 页面连上 Core（含重连）时告诉壳查一次更新（update.connected）：Windows 壳自己不连 Core，发版重启 Core 后的重连就是「可能有新版」的信号
  | 'login_item'     // 设置 › 设备「开机自启」：这台电脑在跑 Familiar 时才显示；login_item.get/set 登记 / 移除开机自启（Windows login-item.ts 管 Run 键，Mac KeepAwake.swift 管登录项）
  | 'mcp_oauth'      // 远程 MCP 服务的浏览器登录在壳里做（mcp.oauth.login）：本机 127.0.0.1 临时监听 /callback、换令牌，结果交 Core 的 connectors.login_save
  | 'keep_awake'     // 设置 › 设备「保持这台电脑常开」：这台电脑在跑 Familiar 时不让系统空闲睡眠，由本机服务自己持有（keep_awake.get/set 只写开关，Mac KeepAwake.swift + run_core.sh、Windows core-keeper.ts）
const MAC_BUILTIN: ShellCap[] = ['files', 'custom_entry', 'tab_order', 'native_notify', 'permissions', 'share_code', 'first_run', 'dev', 'vault']
const declaredCaps = (): string[] => (window as any).__PAM_NATIVE__?.capabilities ?? []
/** 壳有没有这项能力：声明了，或是 Mac 壳自带的 */
export const shellCan = (cap: ShellCap) => isNative() && (declaredCaps().includes(cap) || (isMacShell() && MAC_BUILTIN.includes(cap)))

/** 页面发给原生壳的每一条消息和它要的能力（null = 各个壳都认）。新消息先登记在这里，否则 nativePost / nativeCall 编不过。
 *  Mac 壳收到不认识的消息只会 reject，照发；别的壳缺这项能力就不发、调用方拿到 null 走浏览器做法。
 *  web/test/windowsShell.test.ts 拿这张表对 windows/src/bridge.ts 认识的消息。 */
export const NATIVE_MESSAGES = {
  'ready': null, 'session.save': null, 'session.clear': null, 'app.get': null, 'update.get': null, 'update.check': null, 'update.install': null,
  'update.connected': 'update_on_connect',
  'permissions.get': null, 'permissions.open': null, 'window.show': null, 'url.open': null,
  'share.pending.set': 'share_code', 'firstopen.entry': null, 'firstopen.show': null, 'firstopen.done': null, 'localcore.install': 'local_core', 'localcore.progress': 'local_core', 'own_familiar': 'own_familiar',
  'file.open': 'files', 'file.reveal': 'files', 'file.drag': 'files', 'file.evict': 'files',
  'entry.custom.set': 'custom_entry',
  'tab_order.set': 'tab_order',
  'notify.prefs.set': 'native_notify', 'notify.auth.request': 'native_notify',
  'exec_mode.confirmation.get': 'exec_mode_confirmation', 'exec_mode.confirmation.save': 'exec_mode_confirmation',
  'permissions.set': 'permissions', 'permissions.request': 'permissions', 'permissions.blocked.add': 'permissions',
  'permissions.blocked.remove': 'permissions', 'app.relaunch': 'permissions',
  'clipboard.share_code': 'share_code', 'share.pending.clear': 'share_code', 'share.check': 'share_check',
  'firstopen': 'first_run',
  'reset': 'first_run', // 连不上时的「重置本机设置」：Mac 壳确认后忘掉入口和会话回分流页（WebView reset → AppState.resetThisMac）
  'dev.get': 'dev', 'dev.web_override.clear': 'dev',
  'vault.list': 'vault', 'vault.save': 'vault', 'vault.delete': 'vault',
  'ownmachine.open': 'own_machine_ssh',
  'app_lock.get': 'app_lock', 'app_lock.set': 'app_lock', 'app_lock.verify': 'app_lock', 'device.verify': 'device_verify',
  'privacy.show': 'privacy_notice',
  'keep_awake.get': 'keep_awake', 'keep_awake.set': 'keep_awake',
  'login_item.get': 'login_item', 'login_item.set': 'login_item',
  'mcp.oauth.login': 'mcp_oauth',
  'dictation.status': 'dictation', 'dictation.start': 'dictation', 'dictation.stop': 'dictation', 'dictation.cancel': 'dictation',
} as const satisfies Record<string, ShellCap | null>
export type NativeType = keyof typeof NATIVE_MESSAGES
export type NativeMessage = { type: NativeType } & Record<string, unknown>
/** 当前壳收不收这条消息 */
export function shellAccepts(type: NativeType): boolean {
  if (!isNative()) return false
  const cap: ShellCap | null = NATIVE_MESSAGES[type]
  return cap === null || isMacShell() || declaredCaps().includes(cap)
}

/** 发给原生、不等回复；壳不收或旧版原生不认识（reject）都忽略 */
export function nativePost(m: NativeMessage) {
  const h = handler() as any
  // 壳里 postMessage 失败只可能是壳正在退出 / 换页：不影响页面，但要留痕（吞错棘轮：空 catch 只减不增）
  if (h && shellAccepts(m.type)) Promise.resolve(h.postMessage(m)).catch((e) => console.warn('[pam] 发给原生失败:', e))
}
/** 发给原生并等回复；不在壳里、壳不收或旧版原生不认识 → null */
export async function nativeCall<T>(m: NativeMessage): Promise<T | null> {
  const h = handler() as any
  if (!h || !shellAccepts(m.type)) return null
  try { return ((await h.postMessage(m)) ?? null) as T | null } catch { return null }
}

let nativeSession: StoredSession | null = (window as any).__PAM_NATIVE__?.session ?? null
const waiters: ((s: StoredSession | null) => void)[] = []
const sessionSubs = new Set<(s: StoredSession) => void>()
/** 原生换了令牌（自己刷新 / 重新登录）后推来的新会话：CoreClient 据此换掉手里已作废的令牌（F77） */
export function onNativeSession(f: (s: StoredSession) => void) { sessionSubs.add(f); return () => { sessionSubs.delete(f) } }

;(window as any).pamNative = {
  setSession(s: StoredSession | null) { nativeSession = s; waiters.splice(0).forEach((w) => w(s)); if (s) sessionSubs.forEach((f) => f(s)) },
  setUpdate(u: NativeUpdate | null) { setUpdate(u) },
  setUpdateStatus(st: UpdateStatus | null) { setStatus(st) },
  setPermissions(v: NativePermissions | null) { setPerms(v) },
}

/** 原生壳已下载好、等安装的新版（只有 macOS 壳会给；浏览器里恒为 null） */
export interface NativeUpdate { version: string; build: number }
let nativeUpdate: NativeUpdate | null = (window as any).__PAM_NATIVE__?.update ?? null
const updateSubs = new Set<() => void>()
function setUpdate(u: NativeUpdate | null) {
  if ((u?.build ?? 0) === (nativeUpdate?.build ?? 0)) return
  nativeUpdate = u; updateSubs.forEach((f) => f())
}
export const nativeUpdateStore = {
  get: () => nativeUpdate,
  subscribe(f: () => void) { updateSubs.add(f); return () => { updateSubs.delete(f) } },
}
// 页面重载后注入值可能是旧的：主动问一次（旧版原生不认识这条消息，会 reject，忽略）
;(async () => {
  const h = handler() as any
  if (!h) return
  try { setUpdate((await h.postMessage({ type: 'update.get' })) || null) } catch { /* 旧版原生 */ }
})()
export function installUpdate() { handler()?.postMessage({ type: 'update.install' }) }

// 设置 → 关于（specs/settings-structure.md §6）：原生 App 的版本 / build，和“检查更新”的状态。
// 自动检查和手动检查在原生里走同一个 check()，状态经 __PAM_NATIVE__.update_status / pamNative.setUpdateStatus / update.check 的回复推过来。
export interface AppInfo { version: string; build: string; notes?: string }
let appInfo: AppInfo | null = (window as any).__PAM_NATIVE__?.app ?? null
/** 壳内 = 原生 App 的版本；普通浏览器 = 构建时注入的 VERSION / PAM_BUILD（没给 build 就是空串） */
export const appVersion = (): AppInfo => appInfo ?? { version: __PAM_VERSION__, build: isNative() ? '' : __PAM_BUILD__, notes: isNative() ? '' : __PAM_NOTES__ }
/** 更新说明（发版脚本用「；」拼的提交标题）拆成条目；兜底的 "update" 不算说明 */
/** 更新说明拆成条：同一条（忽略大小写和标点前后空白）只留第一次，发版说明里同一件事被几次提交写了几遍时不在更新页重复显示 */
export const noteItems = (notes?: string) => {
  const seen = new Set<string>()
  return (notes ?? '').split(/[；;]/).map((x) => x.trim()).filter((x) => {
    const k = x.toLowerCase()
    return !!x && x !== 'update' && !seen.has(k) && !!seen.add(k)
  })
}

/** idle 还没查过；checking；latest 已是最新；downloading 正在下载 version；ready 已就绪（同 nativeUpdate）；failed 连不上 / 校验失败；
 *  off 这个安装没有更新服务（自编译 / open 档、或更新检查被关了），reason：dev_build / no_channel / disabled —— 不是检查失败，
 *      关于页照它说「不提供自动更新」，不给重试；
 *  install_failed 下好的新版没装上，reason：translocated（Mac 从下载位置 / 磁盘映像直接打开）/ not_writable（Mac 所在文件夹写不进）/
 *  swap_failed（Mac 新包没放进去，已恢复旧版）/ launch_failed（Windows 安装程序没起来）/ not_applied（Windows 安装程序跑过但版本没变）/ installer_busy（Windows 上一个安装程序还没退出） */
export interface UpdateStatus { state: 'idle' | 'checking' | 'latest' | 'downloading' | 'ready' | 'failed' | 'off' | 'install_failed'; version?: string; reason?: string }
let status: UpdateStatus | null = (window as any).__PAM_NATIVE__?.update_status ?? null
const statusSubs = new Set<() => void>()
function setStatus(st: UpdateStatus | null) {
  if (st?.state === status?.state && st?.version === status?.version && st?.reason === status?.reason) return
  status = st; statusSubs.forEach((f) => f())
}
// useSyncExternalStore 要求快照引用稳定：idle 用模块级常量，ready 按 nativeUpdate 缓存，否则每次 get() 都是新对象 → 无限重渲染
const IDLE: UpdateStatus = { state: 'idle' }
let readyFor: NativeUpdate | null = null
let readySnap: UpdateStatus = IDLE
export const updateStatusStore = {
  // 旧版原生不推状态：只按“有没有就绪的新版”给 ready / idle
  get: (): UpdateStatus => {
    if (status) return status
    if (!nativeUpdate) return IDLE
    if (readyFor !== nativeUpdate) { readyFor = nativeUpdate; readySnap = { state: 'ready', version: nativeUpdate.version } }
    return readySnap
  },
  subscribe(f: () => void) { statusSubs.add(f); updateSubs.add(f); return () => { statusSubs.delete(f); updateSubs.delete(f) } },
}
;(async () => {
  const h = handler() as any
  if (!h) return
  try { const a = await h.postMessage({ type: 'app.get' }); if (a?.version) { appInfo = a; statusSubs.forEach((f) => f()) } } catch { /* 旧版原生 */ }
})()
export async function checkUpdate() {
  const h = handler() as any
  if (!h) return
  setStatus({ state: 'checking' })
  try { const r = await h.postMessage({ type: 'update.check' }); if (r?.state) setStatus(r) } catch { setStatus({ state: 'failed' }) }
}

// ready：原生据此撤加载遮罩、回推会话（setSession）、执行页面就绪前排队的菜单动作 / 通知落点（Shell.flush）。
// 每次页面加载发且只发一次；重载后模块重新执行，会再发一次，原生按新页面处理。
let readySent = false
function postReady(h: { postMessage(m: unknown): void }) {
  if (readySent) return
  readySent = true
  h.postMessage({ type: 'ready' })
}

export async function loadSession(): Promise<StoredSession | null> {
  const h = handler()
  if (!h) {
    try { return JSON.parse(localStorage.getItem(KEY) || 'null') } catch { return null }
  }
  postReady(h) // 原生已注入会话也要发，否则菜单动作永远卡在原生的 pending 里
  if (nativeSession) return nativeSession
  // 原生没回就当没有令牌（随后自动登录）
  return new Promise((res) => { waiters.push(res); setTimeout(() => res(nativeSession), 800) })
}

/** 丢掉保存的会话：浏览器删 localStorage；壳里通知原生清会话并回首启。
 *  401 / 会话失效时页面不能只在内存里丢会话——原生下次还会把旧会话注回来，必须走两端壳都认识的桥消息：
 *  - Electron（Windows / Linux）：session.clear 清会话 + firstopen.show{drop:true} 回包内分流页（与「换个地址」同一套既有协议）；
 *  - Mac / iOS 原生壳：session.clear 清本机凭据（Mac 含 Keychain 刷新令牌 / 设备凭据），再发 firstopen 回原生分流页。 */
export function clearSession() {
  nativeSession = null
  if (!handler()) { localStorage.removeItem(KEY); return }
  void (async () => {
    await nativeCall({ type: 'session.clear' })
    if (isElectronShell()) await nativeCall({ type: 'firstopen.show', drop: true })
    else await nativeCall({ type: 'firstopen' })
  })()
}

/** 设置里「退出登录」（Core 已作废这台的令牌）：浏览器丢会话；壳里通知原生丢掉令牌（session.clear），原生重新走登录。入口、名册不动 */
export function signOutLocal() {
  if (handler()) { nativeSession = null; nativePost({ type: 'session.clear' }) } else localStorage.removeItem(KEY)
}

export function saveSession(s: StoredSession) {
  const h = handler()
  if (h) { nativeSession = s; h.postMessage({ type: 'session.save', session: s }) }
  else localStorage.setItem(KEY, JSON.stringify(s))
}

/** 点开通知要去的地方：hash 路由（#/chat?s=…&m=… 或 #/chat?s=…&a=<审批>） */
export function notifyRoute(d: { session_id?: string | null; message_id?: string | null; approval_id?: string | null }) {
  const q = new URLSearchParams()
  if (d.session_id) q.set('s', d.session_id)
  if (d.message_id) q.set('m', d.message_id)
  if (d.approval_id) q.set('a', d.approval_id)
  const qs = q.toString()
  return '#/chat' + (qs ? '?' + qs : '')
}

// 浏览器里弹不弹、弹什么：lib/notifyPrefs.ts handleNotifyEvent（settings-notify-appearance §3.8，按「设置 → 通知」的本机偏好）。
// 不在非用户手势里申请授权：只在用户打开「允许通知」时申请。

export type NotifyStatus = 'granted' | 'denied' | 'default' | 'unsupported'
/** 系统通知授权：原生壳问原生 permissions.get（旧版原生不认识就当已授权，不提示）；浏览器看 Notification.permission */
export async function notifyStatus(): Promise<NotifyStatus> {
  const h = handler() as any
  if (h) {
    try { const r = await h.postMessage({ type: 'permissions.get' }); const v = r?.notifications; return v === 'denied' ? 'denied' : v === 'unknown' ? 'default' : 'granted' } catch { return 'granted' }
  }
  return 'Notification' in window ? Notification.permission : 'unsupported'
}
/** 「去开启」：原生打开 系统设置 › 通知；浏览器还能问就弹授权框，被拒过只能靠页面上的说明 */
export async function openNotifySettings(): Promise<NotifyStatus> {
  const h = handler() as any
  if (h) { try { await h.postMessage({ type: 'permissions.open', kind: 'notifications' }) } catch { /* 旧版原生 */ } return 'default' }
  if ('Notification' in window && Notification.permission === 'default') return Notification.requestPermission()
  return notifyStatus()
}

export function nodeId(): string {
  const native: string | undefined = (window as any).__PAM_NATIVE__?.node_id
  if (native) return native
  let id = localStorage.getItem('pam.node_id')
  // crypto.randomUUID 只在安全上下文有；手机走 http://局域网IP 时没有，用 getRandomValues
  if (!id) { id = 'web-' + [...crypto.getRandomValues(new Uint8Array(4))].map((b) => b.toString(16).padStart(2, '0')).join(''); localStorage.setItem('pam.node_id', id) }
  return id
}

// ---- 权限页（settings-permissions 4.15）：本机三档 + 系统授权状态。只在 macOS 壳里有；浏览器里不调。
// permissions.get → {actions:{<能力>: ask/allow/deny}, system:{<项>: granted/denied/not_determined/restricted}, needs_restart:[项]}
//   （另有旧的扁平键 notifications/screen 等，给通知提示条用）；permissions.set {key, value}；permissions.request {item}；
//   permissions.open {item}；app.relaunch。原生在状态变化、回到前台时推 pamNative.setPermissions(obj)。
export type PermPolicy = 'ask' | 'allow' | 'deny'
export type SysState = 'granted' | 'denied' | 'not_determined' | 'restricted' | 'unknown'  // unknown = 系统没有可读的状态（自动化），只给跳转
export interface NativePermissions {
  actions: Record<string, PermPolicy>; system: Record<string, SysState>; needs_restart?: string[]
  /** 被屏蔽的文件夹（SP-24）；老版本原生壳没有这个字段，页面不显示这一段 */
  blocked_folders?: { path: string; name: string }[]
}
let perms: NativePermissions | null = null
/** 老版本原生壳：permissions.get 只回旧的扁平键、没有 actions / system，权限页改成提示更新（不显示空白行和猜的档位） */
let permsLegacy = false
const permSubs = new Set<() => void>()
function setPerms(v: NativePermissions | null) { perms = v && v.actions && v.system ? v : perms; permSubs.forEach((f) => f()) }
export const permissionsStore = {
  get: () => perms,
  legacy: () => permsLegacy,
  subscribe(f: () => void) { permSubs.add(f); return () => { permSubs.delete(f) } },
}
const ask = (m: NativeMessage): Promise<any> => nativeCall(m)
/** 重新读一遍（进入页面、回到前台时调；不缓存“已开启”） */
export async function refreshPermissions() {
  const r = await ask({ type: 'permissions.get' })
  if (r?.actions && r?.system) { permsLegacy = false; setPerms(r) } else if (r && !perms) { permsLegacy = true; permSubs.forEach((f) => f()) }
}
export async function setPermission(key: string, value: PermPolicy) {
  if (perms) setPerms({ ...perms, actions: { ...perms.actions, [key]: value } })
  await ask({ type: 'permissions.set', key, value }); await refreshPermissions()
}
export async function requestPermission(item: string) { await ask({ type: 'permissions.request', item }); await refreshPermissions() }
export async function openPermission(item: string) { await ask({ type: 'permissions.open', item }) }
/** 被屏蔽的文件夹：原生弹选文件夹面板，选了就加；remove 按 permissions.get 给的 path */
/** 不带 path 弹选文件夹面板；带 path 直接加（撤销移除）。回 {status: added/exists/covered/cancelled, name}，老版本壳回 true/null */
export async function addBlockedFolder(path?: string): Promise<{ status?: string; name?: string } | null> {
  const r = await ask(path ? { type: 'permissions.blocked.add', path } : { type: 'permissions.blocked.add' }); await refreshPermissions()
  return r && typeof r === 'object' ? r : null
}
export async function removeBlockedFolder(path: string) {
  if (perms?.blocked_folders) setPerms({ ...perms, blocked_folders: perms.blocked_folders.filter((f) => f.path !== path) })
  await ask({ type: 'permissions.blocked.remove', path }); await refreshPermissions()
}
export function relaunchApp() { nativePost({ type: 'app.relaunch' }) }

// ---- 应用锁（app-lock §3.13）：只在原生壳声明了 capabilities 含 "app_lock" 时有；浏览器和旧版原生壳里不显示。
// app_lock.get → {enabled, after_s, available, biometry: touch_id/face_id/none, module_off?}；app_lock.set {enabled?, after_s?} → {ok, reason?: cancelled/not_available/failed/module_off}；
// app_lock.verify 这一版页面不再调（原生壳还留着，给旧版页面用）。验证全部在原生，页面不碰密码。
// 「应用锁」模块关掉只是不能再打开：这台设备的锁还开着时设置行照常显示（__PAM_NATIVE__.app_lock_on，之后以 get / set 的结果为准），进去解锁后自己关。
export interface AppLockState { enabled: boolean; after_s: number; available: boolean; biometry: 'touch_id' | 'face_id' | 'none'; module_off?: boolean }
export const hasAppLock = () => shellCan('app_lock')
let appLockOn: boolean = !!(window as any).__PAM_NATIVE__?.app_lock_on
/** 这台设备的应用锁开着（原生开关，不看模块） */
export const appLockConfigured = () => hasAppLock() && appLockOn
// 设置 › 用我自己的机器「帮我装到服务器」：原生壳声明 own_machine_ssh 时才有（Mac 原生 ssh 安装流程，postMessage ownmachine.open 打开）
/** Windows 壳带了本机核（「在这台电脑上运行」，壳 bridge localcore.install） */
export const hasLocalCore = () => shellCan('local_core')
/** 桌面壳正在显示包内分流页（app://familiar）：入口、配对完成、本机安装都交给壳换页面。
 *  三端同一页（P14/P7）：Windows / Linux（Electron）与 macOS 壳都加载 app://familiar/index.html，
 *  Mac 壳不是 Electron 壳，但它的包内首屏同样由 __PAM_NATIVE__.firstOpen 声明（macos WebView.swift 注入）。 */
export const isShellFirstOpen = () => (isElectronShell() || isMacShell()) && !!(window as any).__PAM_NATIVE__?.firstOpen
export const hasOwnMachineSsh = () => shellCan('own_machine_ssh')
// ---- 设置 › 设备「保持这台电脑常开」：壳声明 keep_awake 才有；keep_awake.get → {hosting, on}，keep_awake.set {on} → {ok, hosting, on}。
// hosting＝这台电脑在跑 Familiar（自己当主机），不是时页面不显示这一行；on＝开关开着（本机服务据此拦着系统空闲睡眠）。默认开、不问，用户关掉以后记住。
export interface KeepAwakeState { hosting: boolean; on: boolean; ok?: boolean }
export const keepAwakeGet = () => nativeCall<KeepAwakeState>({ type: 'keep_awake.get' })
export const keepAwakeSet = (on: boolean) => nativeCall<KeepAwakeState>({ type: 'keep_awake.set', on })
// ---- 设置 › 设备「开机自启」：壳声明 login_item 才有；login_item.get → {hosting, on}，login_item.set {on} → {ok, hosting, on}。
// hosting＝这台电脑在跑 Familiar（自己当主机）才显示这一行；on＝开机时 Familiar 会自己起来。默认开、不问（壳第一次运行时登记），用户在这里关掉就移除登记，开回去就重新登记。
export const loginItemGet = () => nativeCall<KeepAwakeState>({ type: 'login_item.get' })
export const loginItemSet = (on: boolean) => nativeCall<KeepAwakeState>({ type: 'login_item.set', on })
export const appLockGet = async () => {
  const s = await nativeCall<AppLockState>({ type: 'app_lock.get' })
  if (s) appLockOn = !!s.enabled
  return s
}
export const appLockSet = async (v: { enabled?: boolean; after_s?: number }) => {
  const r = await nativeCall<{ ok: boolean; reason?: string }>({ type: 'app_lock.set', ...v })
  if (r?.ok && v.enabled !== undefined) appLockOn = v.enabled
  return r
}
/** 备份与重置页重置、恢复前的系统验证（R3-37）：应用锁关着也弹；壳没有这项能力 → null */
export const hasDeviceVerify = () => shellCan('device_verify')
export const deviceVerify = () => nativeCall<{ ok: boolean }>({ type: 'device.verify' })

// ---- 开发者选项（settings-structure §8.2）：macOS 壳的本地核、前端地址覆盖、名册，只读。原生设置窗口已去掉（macos-native §4.4），
// 改值仍用 defaults write dev.yoli.pam.mac <local_cmd|local_url|web_override|core_url> …。不在壳里或旧版原生 → null
// web_override_down：覆盖地址连不上、原生已忽略；dev.web_override.clear 清掉覆盖并重新加载（旧版原生没有 → null）
export interface NativeDevInfo { local_cmd: string; local_url: string; launchd: string; log: string; web_override: string; web_override_down?: boolean; node_id: string; roster: { core_id: string; url: string; priority: number }[] }
export const nativeDevInfo = () => nativeCall<NativeDevInfo>({ type: 'dev.get' })

// ---- 自选入口（设置 › 用我自己的机器，pages/OwnMachine.tsx）：配对成功后的 <relay>/h/<host_id>，连接时排在出厂入口和名册前面（client.ts entryOrder）。
// 壳声明了 custom_entry（Mac 壳自带）就交壳存：Mac 存 UserDefaults（Store.customEntry），Windows 存数据目录（windows/src/store.ts）；
// 都经 __PAM_NATIVE__.custom_entry 注入、entry.custom.set 写。其余（浏览器、旧版 Windows 壳）存 localStorage。
// core_pub：中继 /wait 给了 Core 的 Noise 公钥就带上，连这条入口时用它钉握手；没给为空。
export interface CustomEntry { url: string; host_id?: string; core_pub?: string; saved_at: number }
const CUSTOM_KEY = 'pam.custom_entry'
let nativeCustom: CustomEntry | null = (window as any).__PAM_NATIVE__?.custom_entry ?? null
export function customEntry(): CustomEntry | null {
  if (shellCan('custom_entry')) return nativeCustom?.url ? nativeCustom : null
  try { const v = JSON.parse(localStorage.getItem(CUSTOM_KEY) || 'null'); return v?.url ? v : null } catch { return null }
}
/** 写入（null = 清掉）；壳内同时交给原生持久化，原生随后按新名册重连 */
export async function saveCustomEntry(e: CustomEntry | null) {
  if (shellCan('custom_entry')) { nativeCustom = e; await nativeCall({ type: 'entry.custom.set', entry: e }); return }
  if (e) localStorage.setItem(CUSTOM_KEY, JSON.stringify(e)); else localStorage.removeItem(CUSTOM_KEY)
}
export const clearWebOverride = () => nativeCall<boolean>({ type: 'dev.web_override.clear' })

// ---- 服务器凭据 Vault（own-machine §vault）：仅 Mac 原生壳；Web 永远拿不到明文密码。
// vault.list → {items: ServerCredentialSummary[]}（不含 password）
// vault.save → {ok, id?}（只写不回显，不在壳里时返回 {ok:false}）
// vault.delete → {ok}
export interface ServerCredentialSummary {
  id: string           // "host:port:username"
  host: string
  port: number
  username: string
  authKind: 'password' | 'privateKey'
  privateKeyPath?: string
  label?: string
  updatedAt: string    // ISO 8601
}
export interface ServerCredentialInput {
  host: string
  port: number
  username: string
  authKind: 'password' | 'privateKey'
  password?: string    // 只传给原生写本机凭据文件（0600），不从 list 取回
  privateKeyPath?: string
  label?: string
}
/** 列出已保存凭据摘要（不含密码）；不在原生壳里返回空数组 */
export async function vaultList(): Promise<ServerCredentialSummary[]> {
  const r = await nativeCall<{ items: ServerCredentialSummary[] }>({ type: 'vault.list' })
  return r?.items ?? []
}
/** 保存凭据到本机（0600 文件）；不在原生壳里返回 {ok:false}；成功时返回 {ok:true, id} */
export async function vaultSave(c: ServerCredentialInput): Promise<{ ok: boolean; id?: string }> {
  const r = await nativeCall<{ ok: boolean; id?: string }>({ type: 'vault.save', ...c })
  return r ?? { ok: false }
}
/** 从本机（0600 文件）删除凭据；不在原生壳里返回 {ok:false} */
export async function vaultDelete(id: string): Promise<{ ok: boolean }> {
  const r = await nativeCall<{ ok: boolean }>({ type: 'vault.delete', id })
  return r ?? { ok: false }
}
