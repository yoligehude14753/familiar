import { app, ipcMain, net, shell, clipboard, Notification, IpcMainEvent, IpcMainInvokeEvent } from 'electron'
import { hostname } from 'node:os'
import {
  clearLocalForReconfigure as clearLocalFiles,
  clearSession,
  handledShareStore, loadHandledShares,
  loadPendingShare, savePendingShare, clearPendingShare, loadPendingJoin,
  loadBinding,
  loadNodeId,
  loadSession,
  morningOptInDone,
  saveCustomEntry,
  saveSession,
  setMorningOptInDone,
} from './store'
import { clipboardReply, clearPending, setPending } from './share-pending'
import { checkShare, resolveShareRelay } from './share-check'
import { readFamiliarEnv } from './familiar-env'
import { join as joinPath } from 'node:path'
import { isReadableSession, isStoredSession, type StoredSession } from './session-store'
import { EXTERNAL_URL } from './navigation'
import { coreBaseKey, sameLoopbackOrigin } from './transport/route'
import { isShellDocument } from './entry-route'
import { APP_ORIGIN, choosingHost, pendingCoreBase, setChoosingHost } from './host'
import { FIRST_OPEN_URL, entryUrl, pageEntryUrl, probeEntry } from './entry'
import { installFailure, LocalCore, type LocalProgress } from './local-core'
import { BuildInfo } from './build-info'
import { Updater } from './update'
import { shellCapabilities, shellPlatform } from './capabilities'
import { nativeTransportDescriptor } from './capabilities'
import { execModeConfirmation } from './exec-mode-confirmation'
import { GROUP_ENABLED } from './features'
import { decodeBase64, errorEnvelope, isRecord, isRelativeRequestPath, transportErrorReply } from './transport/contract'
import { BOOT_CACHE_KEY, PARTICIPANT_STORAGE_KEY } from './transport/contract'

export type TransportPushKind = 'event' | 'state' | 'hello' | 'http' | 'ws' | 'session' | 'ownMachine'
type WebContentsLike = { send?(channel: string, ...args: unknown[]): void; executeJavaScript?(code: string): Promise<unknown> }

export interface TransportBridgeLike {
  start?(session: any, opts?: { lastSeq?: number; role?: 'control' | 'reader' }): Promise<any>
  stop?(reason?: 'logout' | 'rebind' | 'user'): Promise<any> | any
  status?(): any
  rpc?(id: string, method: string, params: Record<string, unknown>, timeoutMs?: number): Promise<unknown>
  cancel?(id: string): void
  httpOpen?(req: any): Promise<any>
  httpChunk?(id: string, seq: number, data: Buffer): Promise<any>
  httpEnd?(id: string): Promise<any>
  httpAck?(id: string, bytes: number): void
  httpCancel?(id: string): void
  sendBinary?(data: Buffer): boolean
  wsOpen?(id: string, path: string, protocols?: string[]): Promise<any>
  wsSend?(id: string, data: Buffer | string, text: boolean): Promise<any>
  wsClose?(id: string, code?: number, reason?: string): void
  authLogin?(p: any): Promise<any>
  authDevice?(p: any): Promise<any>
  authRefresh?(): Promise<any>
  authJoin?(p: any): Promise<any>
  authCancel?(id?: string): void
  clearSession?(): Promise<any>
  saveSession?(session: any, opts?: { refresh_token?: string; device_secret?: string }): any
}

export interface NodeServiceLike {
  projects?(): Promise<Array<{ project_id: string; name: string; path: string }>>
  addProject?(path?: string): Promise<{ project_id: string; name: string; path: string } | null>
  removeProject?(projectId: string): Promise<boolean>
  stop?(): Promise<void> | void
  start?(): Promise<void> | void
}

export interface BridgeContext {
  /** 选择登录地址或回到包内首启页。登录前的地址只保存在内存中。 */
  navigate(url: string): void
  /** 会话存下来之后让入口跟着走（entry-switch.ts：先切入口成功后退休本机核；失败整体回滚并给可重试提示）。
   *  首启登录后重载包内页；兼容 Wave5 的 reload 标记与事务式切换的 before 快照。 */
  entryFollowSession(session: StoredSession, beforeOrReload?: StoredSession | null | boolean): void
  switching?(): boolean
  clearLocalStorage?(): Promise<void>
  localCore: LocalCore
  info: BuildInfo
  updater: Updater
  /** 依次查更新的地方（当前入口、公开下载站） */
  updateSources(): string[]
  /** 启动下好的安装包并退出；没有就绪的新版返回 false */
  installUpdate(): boolean
  /** 点系统通知时把窗口从托盘里拿出来 */
  showWindow(): void
  /** 设置 › 设备「保持这台电脑常开」：hosting＝这台在跑本机核，on＝开关开着；只写开关（keep-awake-off），拦睡眠的是看护（core-keeper.ts） */
  keepAwake: { get(): { hosting: boolean; on: boolean }; set(on: boolean): { ok: boolean; hosting: boolean; on: boolean } }
  /** 设置 › 设备「开机自启」：hosting＝这台在跑本机核（安装版）才显示，on＝壳和看护的开机登记都在；set 关掉就移除登记、开回去重新登记（login-item.ts） */
  loginItem: { get(): { hosting: boolean; on: boolean }; set(on: boolean): { ok: boolean; hosting: boolean; on: boolean } }
  /** Native Contract v1 transport (Electron main); omitted in legacy tests / old shells. */
  transport?: TransportBridgeLike
  /** Windows / Linux node command service. */
  node?: NodeServiceLike
  getWebContents?: () => WebContentsLike | null
  transportPush?: (kind: TransportPushKind, payload: unknown) => void
}

const appInfo = (info: BuildInfo) => ({ version: info.version, build: String(info.build || ''), notes: info.notes })

// shellPlatform 移到纯模块 capabilities.ts（单测不用加载 Electron 也能测）；这里保留 re-export 兼容旧引用
export { shellPlatform } from './capabilities'

const PUSH_METHODS: Record<TransportPushKind, string> = {
  event: 'onTransportEvent',
  state: 'onTransportState',
  hello: 'onTransportHello',
  http: 'onTransportHttp',
  ws: 'onTransportWs',
  session: 'onTransportSession',
  ownMachine: 'onOwnMachine',
}

function safeJsJson(value: unknown): string {
  return JSON.stringify(value ?? null).replace(/\u2028/g, '\\u2028').replace(/\u2029/g, '\\u2029')
}

/** Push a contract v1 native → page message: IPC channel for preload listeners + main-world window.pamNative callback. */
export function pushTransportToContents(contents: WebContentsLike | null | undefined, kind: TransportPushKind, payload: unknown): void {
  if (!contents) return
  try { contents.send?.(`pam:transport-${kind}`, payload) } catch { /* page gone */ }
  if (typeof contents.executeJavaScript === 'function') {
    const method = PUSH_METHODS[kind]
    const js = `window.pamNative?.${method}?.(${safeJsJson(payload)})`
    void contents.executeJavaScript(js).catch(() => { /* page navigating / gone */ })
  }
}

/** Clear Web storage owned by the signed-out account; preserve participant key and never nuke unrelated storage. */
export const CLEAR_PAGE_STORAGE_SCRIPT = `(() => {
  const bootKey = ${JSON.stringify(BOOT_CACHE_KEY)};
  const participant = ${JSON.stringify(PARTICIPANT_STORAGE_KEY)};
  const fixed = ['pam.boot.v1', 'pam.session', 'pam.device_secret', 'pam.main_session',
    'pam.first_send', 'pam.memory.from', 'pam.memory.search_q', 'pam.search_back', 'pam.settings.page',
    'pam.open_agent_panel', 'pam.newside.prefill', 'pam.newgroup', 'pam.router.session'];
  const prefixes = ['pam.draft.', 'pam.memory.draft.', 'pam.carry.'];
  const removeKey = (storage, key) => { if (!key || key === participant) return; try { storage.removeItem(key); } catch {} };
  try { for (const key of fixed) removeKey(localStorage, key); } catch {}
  try {
    const drop = [];
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (key && prefixes.some((p) => key.startsWith(p))) drop.push(key);
    }
    for (const key of drop) removeKey(localStorage, key);
  } catch {}
  try {
    const drop = [];
    for (let i = 0; i < sessionStorage.length; i++) {
      const key = sessionStorage.key(i);
      if (key && (fixed.includes(key) || prefixes.some((p) => key.startsWith(p)))) drop.push(key);
    }
    for (const key of drop) removeKey(sessionStorage, key);
  } catch {}
  try { return localStorage.getItem(bootKey) === null; } catch { return false; }
})()`

function stripSessionSecrets<T extends Record<string, unknown>>(session: T): T {
  const out: Record<string, unknown> = { ...session }
  delete out.refresh_token
  delete out.device_secret
  return out as T
}

function pushFromContext(ctx: BridgeContext, kind: TransportPushKind, payload: unknown): void {
  if (ctx.transportPush) {
    try { ctx.transportPush(kind, payload) } catch { /* ignore */ }
    return
  }
  let contents: WebContentsLike | null | undefined = null
  try { contents = ctx.getWebContents?.() ?? null } catch { contents = null }
  pushTransportToContents(contents, kind, payload)
}

/** Normalize a transport auth reply into a public NativeSession (never forward refresh_token / device_secret). */
function publicAuthReply(reply: unknown): any {
  if (isRecord(reply) && isRecord(reply.session)) {
    return { ok: true, session: stripSessionSecrets(reply.session) }
  }
  if (isRecord(reply)) {
    const raw = isRecord(reply.session) ? reply.session : reply
    return { ok: true, session: stripSessionSecrets(raw) }
  }
  return errorEnvelope('invalid_session', 'auth reply missing session')
}

/** 桥只听当前入口的主页面；导航守卫之外再挡一道 */
export function fromHost(event: IpcMainEvent | IpcMainInvokeEvent): boolean {
  const frame = event.senderFrame
  if (!frame) return false
  // Electron 总是带 sender.mainFrame；测试替身没有 sender 时只按帧文档判定（仍是包内文档才放行）。
  const main = (event as unknown as { sender?: { mainFrame?: unknown } }).sender?.mainFrame
  if (main && frame !== main) return false
  return isShellDocument(frame.url)
}

/** 这台设备的 node_id：会话里的优先（页面登录时用的就是它） */
export function deviceId(session: StoredSession | null): string {
  return (typeof session?.node_id === 'string' && session.node_id) || loadNodeId()
}

/** preload 在页面脚本执行前注入一次完整快照。 */
export function nativeInit(ctx: BridgeContext) {
  const binding = loadBinding(ctx.localCore)
  const boundSession = choosingHost ? null : binding?.session ?? null
  // With the native transport bridge refresh_token and device_secret live only in Electron main; never inject them into the page.
  const session = boundSession && ctx.transport ? stripSessionSecrets(boundSession) : boundSession
  const pending = session ? null : pendingCoreBase()
  return {
    session,
    node_id: deviceId(binding?.session ?? null),
    pending_share_code: loadPendingShare(),
    pending_join_link: loadPendingJoin(),
    // windows / linux：同一份 Electron 壳（windows/ 这个包）出的两种包，web 按它分壳（lib/bridge.ts 的 isWindowsShell）
    platform: shellPlatform(process.platform),
    // 这一包有没有团队功能（features.ts，构建期 build-info.json 的 group）：web 据此不渲染团队 / 项目入口，
    // 设置里的团队项也不出现；页面不给这个值时按「有」处理（旧包 / 开发态）
    group: GROUP_ENABLED,
    // 登录上报的设备名（web client.ts displayName）；不给的话设备页显示「未命名设备」
    display_name: hostname(),
    app: appInfo(ctx.info),
    update_status: ctx.updater.status,
    update: ctx.updater.ready ? { version: ctx.updater.ready.version, build: ctx.updater.ready.build } : null,
    firstOpen: !session && !pending,
    core_base: session?.base ?? pending,
    session_pending: false,
    // 能力列表见 capabilities.ts（含 mic：网页录音）
    capabilities: shellCapabilities(ctx.localCore.bundled),
    custom_entry: choosingHost ? null : binding?.custom ?? null,
    ...(ctx.transport ? { transport: nativeTransportDescriptor() } : {}),
  }
}

let installing: Promise<unknown> | null = null
/** 最近一次「在这台电脑上运行」的进度：页面离开再回来（或刷新）也读得到，失败的原因留在分流页上 */
let localProgress: LocalProgress | null = null

export function setupBridge(ctx: BridgeContext): void {
  const bindingChanged = (before: StoredSession | null, next: StoredSession) =>
    !before || before.host_id !== next.host_id ||
    coreBaseKey(entryUrl(before.base) ?? '') !== coreBaseKey(entryUrl(next.base) ?? '')
  type TransportClearResult = { ok: boolean; generation?: number }
  const clearTransportSession = async (mode: 'clear' | 'stop', stopReason: 'logout' | 'rebind' | 'user' = mode === 'clear' ? 'logout' : 'rebind'): Promise<TransportClearResult> => {
    try {
      if (mode === 'clear' && ctx.transport?.clearSession) {
        const r = await ctx.transport.clearSession()
        if (r && typeof r === 'object') {
          if ((r as { ok?: unknown }).ok === false) return { ok: false }
          const generation = typeof (r as { generation?: unknown }).generation === 'number'
            ? (r as { generation: number }).generation : undefined
          return { ok: true, ...(generation !== undefined ? { generation } : {}) }
        }
        return { ok: true }
      }
      if (ctx.transport?.stop) {
        const r = await ctx.transport.stop(stopReason)
        const generation = r && typeof r === 'object' && typeof (r as { generation?: unknown }).generation === 'number'
          ? (r as { generation: number }).generation : undefined
        return { ok: true, ...(generation !== undefined ? { generation } : {}) }
      }
      return { ok: true }
    } catch {
      return { ok: false }
    }
  }
  const clearLocalForReconfigure = async (clearPage = true, transportMode: 'clear' | 'stop' | 'none' = 'clear') => {
    if (ctx.switching?.()) return { ok: false, error: 'switch_in_progress' }
    if (transportMode !== 'none') {
      const tr = await clearTransportSession(transportMode)
      if (!tr.ok) return { ok: false, error: 'clear_failed' }
    }
    if (clearPage && ctx.clearLocalStorage) {
      try { await ctx.clearLocalStorage() }
      catch (err) {
        console.error('Failed to clear shell storage:', err)
        return { ok: false, error: 'clear_failed' }
      }
    }
    return clearLocalFiles(ctx.localCore.layout?.home)
  }
  // 换入口在回复送出之后再做，免得页面那头的 invoke 因为页面被换掉而报错
  let selection = 0
  let sessionGeneration = 0
  let resetting = false
  let retiring = false
  const go = (url: string) => {
    const request = ++selection
    setImmediate(() => { if (request === selection) ctx.navigate(url) })
  }
  // 只清本应用的页面数据。设备凭据在 localStorage 和 IndexedDB 各有一份。
  const reset = async (event: IpcMainInvokeEvent) => {
    ++selection
    resetting = true
    if (ctx.switching?.()) { resetting = false; return { ok: false, error: 'switch_in_progress' } }
    const transport = await clearTransportSession('clear')
    try {
      // Electron 的 clearStorageData 不清当前标签页的 sessionStorage，里面可能还有未完成的配对。
      const frame = event.senderFrame as unknown as { executeJavaScript?: (code: string) => Promise<unknown> } | undefined
      const pageSession = (event as unknown as { sender?: { session?: { clearStorageData?: (opts: unknown) => Promise<unknown> } } }).sender?.session
      if (typeof frame?.executeJavaScript === 'function') await frame.executeJavaScript('sessionStorage.clear()')
      if (typeof pageSession?.clearStorageData === 'function') {
        await pageSession.clearStorageData({ origin: APP_ORIGIN, storages: ['localstorage', 'indexdb', 'cachestorage'] })
      } else if (ctx.clearLocalStorage) {
        await ctx.clearLocalStorage()
      }
    } catch (err) {
      resetting = false
      console.error('Failed to clear shell storage:', err)
      return { ok: false, error: 'clear_failed' }
    }
    const result = await clearLocalForReconfigure(false, 'none')
    if (!result.ok) { resetting = false; return result }
    if (!transport.ok) { resetting = false; return { ok: false, error: 'clear_failed' } }
    setChoosingHost(false)
    localProgress = null
    go(FIRST_OPEN_URL)
    return result
  }

  ipcMain.on('pam:native-init', (event) => {
    if (!fromHost(event)) { event.returnValue = null; return }
    resetting = false
    event.returnValue = nativeInit(ctx)
  })

  ipcMain.handle('pam:bridge', async (event, message: any) => {
    if (!fromHost(event)) return { ok: false, error: 'forbidden' }
    const { type } = message ?? {}
    if (resetting) return { ok: false, error: 'resetting' }

    switch (type) {
      case 'ready':
        return { ok: true }

      case 'session.save': {
        // web 发 {type, session}；旧写法字段平铺在消息上
        const { type: _type, ...rawSession } = (message.session ?? message) as Record<string, unknown>
        const session = { ...rawSession }
        if (session.transport_protocol === 1 && session.refresh_token === '') delete session.refresh_token
        const modern = !!ctx.transport || typeof (ctx.localCore as unknown as { url?: unknown })?.url === 'string'
        if (!modern) {
          // 旧壳测试 / 兼容路径：会话原样落盘，变更时交给入口切换事务。
          if (!isReadableSession(session)) return { ok: false, error: 'invalid session' }
          const before = loadSession()
          const changed = bindingChanged(before, session)
          if (changed && ctx.switching?.()) return { ok: false, error: 'switch_in_progress' }
          const saved = saveSession(session)
          if (saved && changed) ctx.entryFollowSession(session, before)
          return { ok: saved }
        }
        if (ctx.transport) delete session.device_secret
        if (!isStoredSession(session)) return errorEnvelope('invalid_session', 'invalid session')
        const before = loadBinding(ctx.localCore)
        const saved = saveSession(session, before, ctx.localCore)
        if (!saved) return errorEnvelope('session_save_failed')
        if (saved && ctx.transport?.saveSession) {
          try {
            const nativeResult = ctx.transport.saveSession(session, {
              ...(typeof session.refresh_token === 'string' && session.refresh_token ? { refresh_token: session.refresh_token } : {}),
              ...(typeof rawSession.device_secret === 'string' && rawSession.device_secret ? { device_secret: rawSession.device_secret } : {}),
            })
            if (isRecord(nativeResult) && nativeResult.ok === false) {
              return errorEnvelope('session_save_failed')
            }
          } catch (e) { return transportErrorReply(e, 'session_save_failed') }
        }
        const changed = bindingChanged(before?.session ?? null, session)
        if (saved && changed) {
          ++selection
          const reload = !before || choosingHost || !!pendingCoreBase()
          setChoosingHost(false)
          ctx.entryFollowSession(session, reload)
        }
        return { ok: true, ...(ctx.transport ? { generation: ++sessionGeneration } : {}) }
      }

      case 'exec_mode.confirmation.get':
      case 'exec_mode.confirmation.save':
        return execModeConfirmation(joinPath(app.getPath('userData'), 'exec-mode-confirmations.json'),
          loadSession(ctx.localCore), message.key, type === 'exec_mode.confirmation.save')

      case 'session.clear': {
        // Contract v1 logout parity: stop transport/tunnel, cancel in-flight work, delete refresh token + device secret +
        // session store, clear page localStorage pam.boot.v1 (preserving pam.participant.v1), then reply with the exact ack.
        const scope = message.scope ?? 'local'
        if (scope !== 'local') return errorEnvelope('bad_request', 'session.clear only supports scope=local')
        ++selection
        const transport = await clearTransportSession('clear')
        const transportOk = transport.ok
        const transportGeneration = transport.generation
        // Worker shutdown must not block the logout ack; signal it and let the child exit/kill asynchronously.
        try {
          const stopping = ctx.node?.stop?.()
          if (stopping && typeof (stopping as Promise<void>).catch === 'function') {
            void (stopping as Promise<void>).catch(() => { /* best effort */ })
          }
        } catch { /* best effort */ }
        const sessionCleared = clearSession()
        let bootCacheCleared = false
        let pageCleared = true
        try {
          const frame = event.senderFrame as unknown as { executeJavaScript?: (code: string) => Promise<unknown> } | undefined
          if (typeof frame?.executeJavaScript === 'function') {
            const cleared = await frame.executeJavaScript(CLEAR_PAGE_STORAGE_SCRIPT)
            bootCacheCleared = cleared !== false
            pageCleared = true
          } else {
            bootCacheCleared = false
          }
        } catch {
          pageCleared = false
        }
        try {
          const pageSession = (event as unknown as { sender?: { session?: { clearStorageData?: (opts: unknown) => Promise<unknown> } } }).sender?.session
          if (typeof pageSession?.clearStorageData === 'function') {
            await pageSession.clearStorageData({ origin: APP_ORIGIN, storages: ['indexdb', 'cachestorage'] })
          }
        } catch {
          pageCleared = false
        }
        if (!transportOk || !sessionCleared || !pageCleared) {
          return { ok: false, error: 'clear_failed', retryable: true }
        }
        return {
          ok: true,
          cleared: { transport: true, session: true, device_secret: true, tunnel: true, boot_cache: bootCacheCleared },
          generation: transportGeneration ?? ++sessionGeneration,
        }
      }

      // ---- Unified Native Transport Bridge contract v1 ----
      case 'transport.start': {
        if (!ctx.transport?.start) return errorEnvelope('unsupported', 'native transport unavailable')
        try {
          const r = await ctx.transport.start(message.session, {
            ...(message.last_seq !== undefined ? { lastSeq: Number(message.last_seq) } : {}),
            ...(message.role === 'control' || message.role === 'reader' ? { role: message.role } : {}),
          })
          if (isRecord(r) && isRecord(r.session)) {
            return { ok: true, ...r, session: stripSessionSecrets(r.session) }
          }
          return { ok: true, ...(isRecord(r) ? r : {}) }
        } catch (e) { return transportErrorReply(e) }
      }
      case 'transport.stop': {
        if (!ctx.transport?.stop) return errorEnvelope('unsupported', 'native transport unavailable')
        try {
          const reason = message.reason === 'logout' || message.reason === 'rebind' || message.reason === 'user' ? message.reason : 'user'
          const r = await ctx.transport.stop(reason)
          return { ok: true, ...(isRecord(r) ? r : {}) }
        } catch (e) { return transportErrorReply(e) }
      }
      case 'transport.status': {
        if (!ctx.transport?.status) return errorEnvelope('unsupported', 'native transport unavailable')
        try {
          const st = ctx.transport.status()
          return { ok: true, ...(isRecord(st) ? st : {}) }
        } catch (e) { return transportErrorReply(e) }
      }
      case 'transport.rpc': {
        if (!ctx.transport?.rpc) return errorEnvelope('unsupported', 'native transport unavailable')
        if (typeof message.id !== 'string' || !message.id || typeof message.method !== 'string' || !message.method) {
          return errorEnvelope('bad_request', 'transport.rpc requires id and method')
        }
        const params = isRecord(message.params) ? message.params : {}
        try {
          const result = await ctx.transport.rpc(message.id, message.method, params,
            typeof message.timeout_ms === 'number' ? message.timeout_ms : undefined)
          return { ok: true, result: result ?? null }
        } catch (e) { return transportErrorReply(e) }
      }
      case 'transport.cancel': {
        if (typeof message.id === 'string') ctx.transport?.cancel?.(message.id)
        return { ok: true }
      }
      case 'transport.http.open': {
        if (!ctx.transport?.httpOpen) return errorEnvelope('unsupported', 'native transport unavailable')
        if (typeof message.id !== 'string' || !message.id || typeof message.path !== 'string') {
          return errorEnvelope('bad_request', 'transport.http.open requires id and path')
        }
        if (!isRelativeRequestPath(message.path)) return errorEnvelope('bad_request', 'http path must be relative and start with /')
        const method = String(message.method || 'GET').toUpperCase()
        if (!['GET', 'POST', 'PUT', 'DELETE', 'HEAD'].includes(method)) return errorEnvelope('bad_request', 'unsupported HTTP method')
        try {
          const r = await ctx.transport.httpOpen({
            id: message.id,
            method: method as any,
            path: message.path,
            ...(isRecord(message.headers) ? { headers: message.headers as Record<string, string> } : {}),
            ...(message.auth === 'none' || message.auth === 'session' ? { auth: message.auth } : {}),
            ...(message.body_mode === 'chunks' || message.body_mode === 'none' ? { body_mode: message.body_mode } : {}),
            ...(typeof message.total_bytes === 'number' ? { total_bytes: message.total_bytes } : {}),
            ...(typeof message.timeout_ms === 'number' ? { timeout_ms: message.timeout_ms } : {}),
          })
          return { ok: true, ...(isRecord(r) ? r : {}) }
        } catch (e) { return transportErrorReply(e) }
      }
      case 'transport.http.chunk': {
        if (!ctx.transport?.httpChunk) return errorEnvelope('unsupported', 'native transport unavailable')
        if (typeof message.id !== 'string' || !message.id) return errorEnvelope('bad_request', 'missing http id')
        try {
          await ctx.transport.httpChunk(message.id, Number(message.seq) || 0, decodeBase64(message.data_base64))
          return { ok: true }
        } catch (e) { return transportErrorReply(e) }
      }
      case 'transport.http.end': {
        if (!ctx.transport?.httpEnd) return errorEnvelope('unsupported', 'native transport unavailable')
        try {
          await ctx.transport.httpEnd(String(message.id ?? ''))
          return { ok: true }
        } catch (e) { return transportErrorReply(e) }
      }
      case 'transport.http.ack': {
        ctx.transport?.httpAck?.(String(message.id ?? ''), Number(message.bytes) || 0)
        return { ok: true }
      }
      case 'transport.http.cancel': {
        ctx.transport?.httpCancel?.(String(message.id ?? ''))
        return { ok: true }
      }
      case 'transport.binary': {
        if (!ctx.transport?.sendBinary) return errorEnvelope('unsupported', 'native transport unavailable')
        try {
          const sent = ctx.transport.sendBinary(decodeBase64(message.data_base64))
          return sent ? { ok: true } : errorEnvelope('disconnected', 'binary transport not connected')
        } catch (e) { return transportErrorReply(e) }
      }
      case 'transport.ws.open': {
        if (!ctx.transport?.wsOpen) return errorEnvelope('unsupported', 'native transport unavailable')
        if (typeof message.id !== 'string' || !message.id || typeof message.path !== 'string') {
          return errorEnvelope('bad_request', 'transport.ws.open requires id and path')
        }
        if (!isRelativeRequestPath(message.path)) return errorEnvelope('bad_request', 'ws path must be relative and start with /')
        try {
          const protocols = Array.isArray(message.protocols) ? message.protocols.filter((x: unknown): x is string => typeof x === 'string') : []
          const r = await ctx.transport.wsOpen(message.id, message.path, protocols)
          return { ok: true, ...(isRecord(r) ? r : {}) }
        } catch (e) { return transportErrorReply(e) }
      }
      case 'transport.ws.send': {
        if (!ctx.transport?.wsSend) return errorEnvelope('unsupported', 'native transport unavailable')
        try {
          const data = decodeBase64(message.data_base64)
          await ctx.transport.wsSend(String(message.id ?? ''), message.text === true ? data.toString('utf8') : data, message.text === true)
          return { ok: true }
        } catch (e) { return transportErrorReply(e) }
      }
      case 'transport.ws.close': {
        ctx.transport?.wsClose?.(String(message.id ?? ''), typeof message.code === 'number' ? message.code : 1000,
          typeof message.reason === 'string' ? message.reason : '')
        return { ok: true }
      }
      case 'transport.auth.login': {
        if (!ctx.transport?.authLogin) return errorEnvelope('unsupported', 'native transport unavailable')
        if (typeof message.base !== 'string' || !message.base) return errorEnvelope('bad_request', 'auth.login requires base')
        try {
          return publicAuthReply(await ctx.transport.authLogin(message))
        } catch (e) { return transportErrorReply(e) }
      }
      case 'transport.auth.device': {
        if (!ctx.transport?.authDevice) return errorEnvelope('unsupported', 'native transport unavailable')
        try {
          return publicAuthReply(await ctx.transport.authDevice(message))
        } catch (e) { return transportErrorReply(e) }
      }
      case 'transport.auth.refresh': {
        if (!ctx.transport?.authRefresh) return errorEnvelope('unsupported', 'native transport unavailable')
        try {
          return publicAuthReply(await ctx.transport.authRefresh())
        } catch (e) { return transportErrorReply(e) }
      }
      case 'transport.auth.join': {
        if (!ctx.transport?.authJoin) return errorEnvelope('unsupported', 'native transport unavailable')
        try {
          return publicAuthReply(await ctx.transport.authJoin(message))
        } catch (e) { return transportErrorReply(e) }
      }
      case 'transport.auth.cancel': {
        ctx.transport?.authCancel?.(typeof message.id === 'string' ? message.id : undefined)
        return { ok: true }
      }

      // ---- Node project mappings (Worker) ----
      case 'node.projects.get': {
        if (!ctx.node?.projects) return errorEnvelope('unsupported', 'node projects unavailable')
        try {
          const projects = await ctx.node.projects()
          return { ok: true, projects }
        } catch (e) {
          const code = e instanceof Error && e.message === 'invalid_project' ? 'invalid_project' : 'failed'
          return errorEnvelope(code)
        }
      }

      case 'clearSession': {
        // web clearSessionForReconfigure()：清完会话 + 入口回到分流页（没有 session 后 nativeInit.firstOpen 恢复 true）
        const r = await clearLocalForReconfigure()
        if (r.ok) go(FIRST_OPEN_URL)
        return r
      }
      case 'node.projects.add': {
        if (!ctx.node?.addProject) return errorEnvelope('unsupported', 'node projects unavailable')
        try {
          const project = await ctx.node.addProject(typeof message.path === 'string' && message.path ? message.path : undefined)
          if (!project) return errorEnvelope('cancelled', 'project selection cancelled')
          return { ok: true, project }
        } catch (e) {
          const code = e instanceof Error && e.message === 'invalid_project' ? 'invalid_project' : 'failed'
          return errorEnvelope(code)
        }
      }
      case 'node.projects.remove': {
        if (!ctx.node?.removeProject) return errorEnvelope('unsupported', 'node projects unavailable')
        if (typeof message.project_id !== 'string' || !message.project_id) return errorEnvelope('bad_request', 'node.projects.remove requires project_id')
        try {
          const removed = await ctx.node.removeProject(message.project_id)
          if (!removed) return errorEnvelope('not_found', 'project mapping not found')
          return { ok: true, removed: true }
        } catch {
          return errorEnvelope('failed')
        }
      }

      // ---- 首次打开分流页（FirstOpen.tsx） ----
      case 'share.pending.get': {
        // 乙来源（2.4）：首次打开时记下的口令，Core 就绪后页面拿去自动兑换（macOS WebView.swift 同一形状）。
        // 以前这条在 Windows 上落进 default、回「未知消息」—— 桌面端就少了一条把口令取回来的路（P15 缺口）。
        return { code: loadPendingShare() }
      }
      case 'share.pending.set': {
        // 现贴进来的这份口令也顺手从已处理清单里拿掉（用户反悔 / 又贴一次，同 macOS handledCodes(removing:)）
        return { ok: !!setPending(handledShareStore, message.code, savePendingShare) }
      }
      case 'share.pending.clear': {
        // web 的 markAsked 发 {handled: code}：把它记进 Windows 侧的已处理清单，再清掉待接收那份（剪贴板里的同一条码不再触发弹窗）
        clearPending(handledShareStore, message.handled, clearPendingShare)
        return { ok: true }
      }
      case 'share.check': {
        // 朋友口令一粘贴就先问一次分享通道（share-check.ts），不等本机服务装完才发现口令不对；通道地址读数据目录的 familiar.env（同 core，唯一来源）；写成空 = 不用分享通道，跳过预检
        const relay = resolveShareRelay(readFamiliarEnv(ctx.localCore.layout.home, ctx.localCore.layout.runtime))
        if (!relay) return { ok: true, label: '', ownerOnline: false, skipped: true }
        return checkShare(message.code, {
          fetch: (url, init) => net.fetch(url, init as any),
          keyFile: joinPath(ctx.localCore.layout.home, 'keys', 'share_ed25519.key'),
          relay,
          log: (m) => console.warn(m),
        })
      }
      case 'clipboard.share_code': {
        // 回 {code, from?}（和 macOS 同一个形状：以前把署名拼成 CODE&from=xx 塞进 code，web 的 findCode 会把它吃掉，署名就丢了）；
        // 已处理过的口令回 {code: null}
        return clipboardReply(clipboard.readText(), loadHandledShares())
      }
      case 'firstopen.entry': {
        // 手填地址只用于直连登录。中继需通过加入链接兑换，不能直接用 HTTP 登录。
        const url = pageEntryUrl(message.base)
        if (!url) return { ok: false, error: 'bad_url' }
        // 先探一下：填错的地址当场告诉用户，不换过去再干等一轮连接超时、还回不来（probeEntry 也拒绝中继）
        const request = ++selection
        if (!(await probeEntry(url, (u, init) => net.fetch(u, init)))) return { ok: false, error: 'unreachable' }
        if (request !== selection) return { ok: false, error: 'cancelled' }
        go(url)
        return { ok: true }
      }

      case 'firstopen.show':
        // 换地址期间仍保留磁盘绑定。只有明确重置才清除会话和页面数据。
        if (message.drop === true && message.reset === true) return reset(event)
        if (message.drop !== true && !choosingHost && loadSession(ctx.localCore)) return { ok: false, error: 'has_session' }
        const tr = await clearTransportSession('stop')
        if (!tr.ok) return { ok: false, error: 'clear_failed' }
        if (message.drop === true) setChoosingHost(true)
        go(FIRST_OPEN_URL)
        return { ok: true }

      case 'own_familiar': {
        // 本机配置也要等握手和保存成功后才能替换原绑定；旧壳没有会话时才直接清掉入口回分流页。
        if (!ctx.localCore.bundled) return { ok: false, error: 'no_local_core' }
        if (!choosingHost && !loadSession(ctx.localCore)) {
          const r = await clearLocalForReconfigure()
          if (r.ok) go(FIRST_OPEN_URL + '#own')
          return r
        }
        const tr = await clearTransportSession('stop')
        if (!tr.ok) return { ok: false, error: 'clear_failed' }
        setChoosingHost(true)
        go(FIRST_OPEN_URL + '#own')
        return { ok: true }
      }
      case 'firstopen.done': {
        // 与 session.save 合并为同一次包内页重载。写盘失败时不允许拿空会话继续。
        const session = choosingHost ? null : loadSession(ctx.localCore)
        if (!entryUrl(session?.base)) return { ok: false, error: 'no_session' }
        ctx.entryFollowSession(session!)
        return { ok: true }
      }

      case 'localcore.status':
        return { bundled: ctx.localCore.bundled, installed: ctx.localCore.installed, serving: await ctx.localCore.serving() }

      case 'localcore.progress':
        // interrupted：上次安装做到一半 Familiar 就没了（被杀 / 关机），现在没在装、也还没服务起来：页面据此说「正在继续安装」并接着装
        return { installing: !!installing, progress: localProgress, interrupted: !installing && !localProgress && ctx.localCore.interrupted && !(await ctx.localCore.serving()) }

      case 'localcore.install': {
        // 「在这台电脑上运行」：首次要下载 uv / Python / 依赖，几分钟；重复点击共用同一次安装
        const request = ++selection
        installing ??= ctx.localCore.installAndWait(120_000, (p) => {
          localProgress = p
          // 装的时候可能已经离开了这一页：失败发一条系统通知，回到分流页还能看到原因
          if (p.state === 'failed' && Notification.isSupported()) new Notification({ title: 'Familiar', body: ctx.info.locale === 'en' ? "Familiar on this computer didn't install. Open Familiar to see why." : '这台电脑上的 Familiar 没装成，打开 Familiar 看看是怎么回事。' }).show()
        }).finally(() => { installing = null })
        try {
          const url = (await installing) as string
          if (request !== selection) return { ok: false, error: 'cancelled' }
          const base = entryUrl(url)
          if (!base) return { ok: false, error: 'bad_url' }
          go(base)
          return { ok: true, url }
        } catch (err) {
          return { ok: false, error: installFailure(err).message }
        }
      }

      case 'entry.custom.set':
        // 设置 › 用我自己的机器：{entry: {url, host_id?, core_pub?, saved_at?} | null}；下次启动经 custom_entry 注入
        return { ok: !choosingHost && saveCustomEntry(message.entry ?? null, ctx.localCore) }

      case 'keep_awake.get':
        return ctx.keepAwake.get()

      case 'keep_awake.set':
        if (typeof message.on !== 'boolean') return { ok: false, error: 'bad_value' }
        return ctx.keepAwake.set(message.on)

      case 'login_item.get':
        return ctx.loginItem.get()

      case 'login_item.set':
        if (typeof message.on !== 'boolean') return { ok: false, error: 'bad_value' }
        return ctx.loginItem.set(message.on)

      case 'clipboard.get':
        return { text: clipboard.readText() }

      case 'clipboard.set':
        clipboard.writeText(message.text || '')
        return { ok: true }

      case 'notify':
        if (Notification.isSupported()) {
          new Notification({ title: message.title || 'Familiar', body: message.body || '' }).show()
        }
        return { ok: true }

      case 'window.show':
        // 页面弹的系统通知被点了（web lib/notifyPrefs.ts）：窗口可能收在托盘里
        ctx.showWindow()
        return { ok: true }

      case 'permissions.get':
        // Windows 没有 TCC：通知能不能弹看系统支不支持，其余返回 granted
        return {
          notifications: Notification.isSupported() ? 'granted' : 'denied',
          clipboard: 'granted',
          screencapture: 'granted'
        }

      case 'permissions.open': {
        // 只有 Windows 有 ms-settings: 这套 URI；Linux 没有对应页面，回 unsupported 让页面自己说明（别拉起一个不存在的 scheme）
        if (process.platform !== 'win32') return { ok: false, error: 'unsupported' }
        const kind = message.kind
        if (kind === 'notifications') {
          shell.openExternal('ms-settings:notifications')
        } else if (kind === 'screencapture') {
          shell.openExternal('ms-settings:privacy-screencapture')
        }
        return { ok: true }
      }

      case 'url.open':
        // 只把 http(s) 交给系统浏览器，别的 scheme 可能拉起任意本机程序
        if (typeof message.url === 'string' && EXTERNAL_URL.test(message.url)) {
          await shell.openExternal(message.url)
          return { ok: true }
        }
        return { ok: false }

      case 'app.get':
        return appInfo(ctx.info)

      case 'update.get': {
        const r = ctx.updater.ready
        return r ? { version: r.version, build: r.build } : null
      }

      case 'update.check':
        return await ctx.updater.check(ctx.updateSources(), true)

      case 'update.install':
        return { ok: ctx.installUpdate() }

      case 'update.connected': {
        // 只有 Web 收到新主机的 hello_ok 才能退休旧核。包内页面加载成功不能证明已连接。
        const hostId = message.host_id
        const request = selection
        const stillBound = () => {
          if (choosingHost || resetting || request !== selection) return false
          const session = loadSession(ctx.localCore)
          return !!session && session.host_id === hostId && !sameLoopbackOrigin(session.base, ctx.localCore.url)
            && ctx.localCore.hostId.toLowerCase() !== String(hostId).toLowerCase()
        }
        if (typeof hostId === 'string' && hostId && !retiring && ctx.localCore.installed && stillBound()) {
          retiring = true
          void ctx.localCore.retireIfOther(hostId, stillBound)
            .catch((err) => console.error('Failed to retire previous local Core:', err))
            .finally(() => { retiring = false })
        }
        void ctx.updater.check(ctx.updateSources(), false, true)
        return { ok: true }
      }

      default:
        console.warn('Unknown bridge message type:', type)
        return { ok: false, error: 'Unknown message type' }
    }
  })

  ipcMain.handle('pam:morning-set', async (event) => {
    if (!fromHost(event)) return { ok: false }
    return { ok: setMorningOptInDone() }
  })

  ipcMain.handle('pam:morning-get', async (event) => {
    if (!fromHost(event)) return { done: false }
    return { done: morningOptInDone() }
  })

  ipcMain.handle('pam:reconfigure-clear', async (event) => {
    if (!fromHost(event)) return { ok: false, error: 'forbidden' }
    return reset(event)
  })
}
