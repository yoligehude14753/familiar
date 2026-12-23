import { app, ipcMain, net, shell, clipboard, Notification, IpcMainEvent, IpcMainInvokeEvent } from 'electron'
import { hostname } from 'node:os'
import {
  clearLocalForReconfigure as clearLocalFiles,
  clearSession,
  handledShareStore, loadHandledShares,
  loadPendingShare, savePendingShare, clearPendingShare, loadPendingJoin,
  loadCustomEntry,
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
import { isStoredSession, type StoredSession } from './session-store'
import { EXTERNAL_URL, sameOrigin } from './navigation'
import { hostUrl } from './host'
import { FIRST_OPEN_URL, entryUrl, isFirstOpen, pageEntryUrl, probeEntry } from './entry'
import { LocalCore, type LocalProgress } from './local-core'
import { BuildInfo } from './build-info'
import { Updater } from './update'
import { shellCapabilities, shellPlatform } from './capabilities'
import { execModeConfirmation } from './exec-mode-confirmation'
import { GROUP_ENABLED } from './features'

export interface BridgeContext {
  /** 换入口：存下并让窗口加载它 */
  navigate(url: string): void
  /** 会话存下来之后让入口跟着走（entry-switch.ts：先切入口成功后退休本机核；失败整体回滚并给可重试提示）。
   *  第一次加入 / 换了一台 Familiar / 配对完成都走这一条，自己会去重（同一时刻只有一次切换在跑） */
  entryFollowSession(session: StoredSession, before?: StoredSession | null): void
  switching(): boolean
  clearLocalStorage(): Promise<void>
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
}

const appInfo = (info: BuildInfo) => ({ version: info.version, build: String(info.build || ''), notes: info.notes })

// shellPlatform 移到纯模块 capabilities.ts（单测不用加载 Electron 也能测）；这里保留 re-export 兼容旧引用
export { shellPlatform } from './capabilities'

/** 桥只听当前入口的主页面；导航守卫之外再挡一道 */
export function fromHost(event: IpcMainEvent | IpcMainInvokeEvent): boolean {
  return sameOrigin(event.senderFrame?.url ?? '', hostUrl())
}

/** preload 同步取，在页面脚本跑之前挂成 window.__PAM_NATIVE__（web lib/bridge.ts 模块加载时就读） */
/** 这台设备的 node_id：会话里的优先（页面登录时用的就是它） */
export function deviceId(): string {
  const session = loadSession()
  return (typeof session?.node_id === 'string' && session.node_id) || loadNodeId()
}

export function nativeInit(ctx: BridgeContext) {
  const session = loadSession()
  return {
    session,
    node_id: deviceId(),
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
    // 包内分流页（没有任何入口）：web main.tsx 据此显示 FirstOpen；
    // 已有 session（例如经中继加入的远端 Core）时 firstOpen:false + session，页面直接进主界面经 Noise WS 连中继
    firstOpen: isFirstOpen(hostUrl()) && !session,
    // 能力列表见 capabilities.ts（含 mic：网页录音）
    capabilities: shellCapabilities(ctx.localCore.bundled),
    custom_entry: loadCustomEntry(),
  }
}

let installing: Promise<unknown> | null = null
/** 最近一次「在这台电脑上运行」的进度：页面离开再回来（或刷新）也读得到，失败的原因留在分流页上 */
let localProgress: LocalProgress | null = null

export function setupBridge(ctx: BridgeContext): void {
  const clearLocalForReconfigure = async () => {
    if (ctx.switching()) return { ok: false, error: 'switch_in_progress' }
    try { await ctx.clearLocalStorage() }
    catch (err) { return { ok: false, error: String(err) } }
    return clearLocalFiles(ctx.localCore.layout.home)
  }
  // 换入口在回复送出之后再做，免得页面那头的 invoke 因为页面被换掉而报错
  const go = (url: string) => setImmediate(() => ctx.navigate(url))

  ipcMain.on('pam:native-init', (event) => {
    event.returnValue = fromHost(event) ? nativeInit(ctx) : null
  })

  ipcMain.handle('pam:bridge', async (event, message: any) => {
    if (!fromHost(event)) return { ok: false, error: 'forbidden' }
    const { type } = message ?? {}

    switch (type) {
      case 'ready':
        return { ok: true }

      case 'session.save': {
        // web 发 {type, session}；旧写法字段平铺在消息上
        const { type: _type, ...session } = (message.session ?? message) as Record<string, unknown>
        if (!isStoredSession(session)) return { ok: false, error: 'invalid session' }
        const before = loadSession()
        const changed = before?.host_id !== session.host_id || entryUrl(before?.base) !== entryUrl(session.base)
        if (changed && ctx.switching()) return { ok: false, error: 'switch_in_progress' }
        const saved = saveSession(session)
        if (saved && changed) ctx.entryFollowSession(session, before)
        return { ok: saved }
      }

      case 'exec_mode.confirmation.get':
      case 'exec_mode.confirmation.save':
        return execModeConfirmation(joinPath(app.getPath('userData'), 'exec-mode-confirmations.json'),
          loadSession(), message.key, type === 'exec_mode.confirmation.save')

      case 'session.clear':
        clearSession()
        return { ok: true }

      case 'clearSession': {
        // web clearSessionForReconfigure()：清完会话 + 入口回到分流页（没有 session 后 nativeInit.firstOpen 恢复 true）
        const r = await clearLocalForReconfigure()
        if (r.ok) go(FIRST_OPEN_URL)
        return r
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
        // web 的 markAsked 发 {handled: code}：把它记进 Windows 侧的已处理清单，再清掉待接收那份（以前全清不看参数，
        // 于是「不用这条算力」在 Windows 上等于没生效——装完核换了 origin，web 那份清单读不到，剪贴板里那条码还在）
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
        // 「我已经有入口」：页面在 app://familiar 跨域登录不了（Core 登录接口不带 CORS），交给壳换到那个入口，由那边的页面走正常登录。
        // 中继地址不是可加载的网页入口（只转 Noise WS，GET 404）：pageEntryUrl 直接拒绝，绝不 go(relay)
        const url = pageEntryUrl(message.base)
        if (!url) return { ok: false, error: 'bad_url' }
        // 先探一下：填错的地址当场告诉用户，不换过去再干等一轮连接超时、还回不来（probeEntry 也拒绝中继）
        if (!(await probeEntry(url, (u, init) => net.fetch(u, init)))) return { ok: false, error: 'unreachable' }
        go(url)
        return { ok: true }
      }

      case 'firstopen.show':
        // 还没登录的确认页 / 连不上页「换一个入口」：回包内分流页（已有会话的不给退，免得误点丢了入口）；
        // 已移除整屏、续期要确认的确认卡带 drop:true（用户点的「没有其他设备？」）：旧会话已用不了，丢掉再回分流页
        // （清掉会话后 nativeInit.firstOpen 恢复 true，分流页才能真正显示）
        if (loadSession()) {
          if (message.drop !== true) return { ok: false, error: 'has_session' }
          clearSession()
        }
        go(FIRST_OPEN_URL)
        return { ok: true }

      case 'own_familiar': {
        // 已移除页「用我自己的 Familiar」：丢掉原来的入口（含中继）和会话（包里的入口随之不再生效，见 entry.ts trustedBootstrap），
        // 回包内分流页直接到「在这台电脑上运行」（清掉会话后 firstOpen 恢复 true）
        if (!ctx.localCore.bundled) return { ok: false, error: 'no_local_core' }
        const r = await clearLocalForReconfigure()
        if (r.ok) go(FIRST_OPEN_URL + '#own')
        return r
      }

      case 'firstopen.done': {
        // 「接上我的服务器」配对 / 加入链接兑换完成，会话已经 session.save 过：入口按会话切（和 session.save 同一套逻辑，
        // 两个调用并到同一次切换上，不会各自写一遍 entry.json；失败时这里也正好是「重试」的入口）。
        // 中继会话也走这里：entry-switch 会把 entry.json 写成 FIRST_OPEN_URL、custom-entry 留中继，并重新加载包内前端（firstOpen:false + session）
        const session = loadSession()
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
        installing ??= ctx.localCore.installAndWait(120_000, (p) => {
          localProgress = p
          // 装的时候可能已经离开了这一页：失败发一条系统通知，回到分流页还能看到原因
          if (p.state === 'failed' && Notification.isSupported()) new Notification({ title: 'Familiar', body: ctx.info.locale === 'en' ? "Familiar on this computer didn't install. Open Familiar to see why." : '这台电脑上的 Familiar 没装成，打开 Familiar 看看是怎么回事。' }).show() // 原始报错只在页面的「查看详情」里
        }).finally(() => { installing = null })
        try {
          const url = (await installing) as string
          go(entryUrl(url)!)
          return { ok: true, url }
        } catch (err) {
          return { ok: false, error: err instanceof Error ? err.message : String(err) }
        }
      }

      case 'entry.custom.set':
        // 设置 › 用我自己的机器：{entry: {url, host_id?, core_pub?, saved_at?} | null}；下次启动经 custom_entry 注入
        return { ok: saveCustomEntry(message.entry ?? null) }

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

      case 'update.connected':
        // 页面连上 Core（含发版重启后的重连）：后台查一次，1 分钟内只查一次（update.ts autoThrottled）
        void ctx.updater.check(ctx.updateSources(), false, true)
        return { ok: true }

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
    const r = await clearLocalForReconfigure()
    if (r.ok) go(FIRST_OPEN_URL)
    return r
  })
}
