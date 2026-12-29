import { app, BrowserWindow, dialog, nativeTheme, net, Notification, protocol, shell } from 'electron'
import { execFile, spawn } from 'child_process'
import { closeSync, existsSync, fsyncSync, mkdirSync, openSync, readFileSync, rmSync, writeFileSync, writeSync } from 'fs'
import * as os from 'os'
import * as path from 'path'
import { pathToFileURL } from 'url'
import { createTray, destroyTray, refreshTrayMenu, setTrayUpdate } from './tray'
import { deviceId, fromHost, pushTransportToContents, setupBridge, type TransportPushKind } from './bridge'
import { setupAgentIngest } from './agent-ingest-host'
import { IngestHub } from './ingest-host'
import { choosingHost, hostUrl, setPendingCoreBase } from './host'
import { PLATFORM_SHARE_UA_TOKEN, handleWindowOpen, installNavigationGuard, navigationGuard } from './navigation'
// 本机核身份用回环同源（localhost / [::1] / 127.0.0.1 同协议同端口等价）；navigation.sameOrigin 仍严格
import { sameLoopbackOrigin as sameOrigin } from './transport/route'
import { installWindowPermissions } from './window-permissions'
import { FIRST_OPEN_URL, appFile, appReloadUrl, joinLoadUrl, joinedAlreadyText, pageEntryUrl, teamInviteLoadUrl } from './entry'
import { bundledPage, resolveStart, resolveTarget, trustedBootstrap, type Route } from './entry-route'
import { GROUP_ENABLED, shellPage } from './features'
import { JoinSwitch, switchFailedText, type SwitchOutcome } from './entry-switch'
import type { StoredSession } from './session-store'
import { LocalCore, defaultHome, pamLocalHeaders, setInstallLang } from './local-core'
import { KEEPER_LOGIN_NAME, haltKeeper, keeperEndpoint, keeperKillCommand, launchKeeper } from './core-keeper'
import { installCoreUpdate } from './core-maintenance'
import {
  clearEntry, discardSwitchBackups, loadBinding, loadCustomEntry, loadEntry, loadSession, restoreSession,
  saveCustomEntry, saveEntry, saveSession, savePendingJoin, savePendingShare,
  keeperLoginDone, hasLocalBinding, loginItemDone, setKeeperLoginDone, setLoginItemDone,
} from './store'
import { keepAwakeOffFile, keepAwakeWanted } from './keep-awake'
import { LoginItem, writeLinuxAutostart } from './login-item'
import { loadBuildInfo } from './build-info'
import { updateSitesFrom, readFamiliarEnv } from './familiar-env'
import { VARIANT, acceptedSchemes } from './variant'
import { INSTALLER_TIMEOUT_MS, UPDATE_OFF, Updater, installLinuxPackage, installerBusyCommand, isUpdateInstaller, replaceFileAtomic, updateBases, updateOff, updatePlatform, type ReadyUpdate } from './update'
import { Reminder, remindsUpdate, updateLabels } from './update-remind'
import { judge, readSignature } from './signature'
import { REOPEN_URL, SPLASH_BG, splashUrl } from './splash'
import { shareInvite } from './share-code'
import { describeLink, inviteLink, joinLink, redactArgs, shareLink } from './deep-link'
import { logLine, openLog } from './exit-log'
import { GPU_SOFT_SWITCHES, gpuAfterCrash, gpuAfterHealthyLoad, gpuAfterQuit, gpuBootPlan, gpuBootSentinel, parseGpuState, shouldRelaunchForGpu, type GpuCrashState } from './gpu-heal'
import { shellPlatform } from './capabilities'
import { NativeCoreTransport } from './transport/native-transport'
import { NodeService, detectDshCommand, resolveWorkerMaxConcurrency } from './node'

const APP_ID = VARIANT.appId
// 认 / 登记的深链 scheme 全集：本档协议 + 构建期注入的历史别名（build-info.json 的 variant.legacy_schemes）。
// 旧包注册过的旧 scheme、旧包发出去的链接在新包里都还要能用；生成侧仍只有 VARIANT.protocol（Core 按 BUILD_INFO.json 的 url_scheme 生成）。
const SCHEMES = acceptedSchemes(VARIANT)
const UPDATE_FIRST_MS = 60_000
// 定时再查一次兜底：主要靠页面连上 Core 时的 update.connected（发版会重启 Core，重连就是信号）
const UPDATE_EVERY_MS = 30 * 60_000
// 包内页面只由本机壳供：CSP 与 Mac AppSchemeHandler 对齐，并允许前端需要的 inline style / blob worker/media / B 站嵌入播放。
const APP_CSP = [
  "default-src 'self'",
  "script-src 'self' 'unsafe-inline' blob:",
  "style-src 'self' 'unsafe-inline' blob:",
  "img-src 'self' data: blob: http: https:",
  "media-src 'self' data: blob: http: https:",
  "font-src 'self' data:",
  "connect-src 'self' http: https: ws: wss: blob:",
  "frame-src 'self' data: blob: http: https: https://player.bilibili.com",
  "worker-src 'self' blob:",
  "object-src 'none'",
  "base-uri 'none'",
  "form-action 'none'",
].join('; ')
const LOGIN_EXEC_PATH = process.platform === 'linux' && process.env.APPIMAGE ? process.env.APPIMAGE : process.execPath

let mainWindow: BrowserWindow | null = null
let windowReady = false
let nativeTransport: NativeCoreTransport | null = null
let nodeService: NodeService | null = null
/** 冷启动时命令行 / open-url 带来的壳内地址（`app://familiar/index.html#join=…` 的加入链接，或无团队档的团队邀请说明页）：
 *  窗口还没建，createWindow 首次加载就用它。链接原文不落盘（带令牌），这里只存壳要加载的地址。 */
let pendingLinkUrl: string | null = null
let quitting = false

// 发版写的版本 / build / 出厂入口（scripts/build_win.mjs）；开发时没有，取默认值
const buildInfo = loadBuildInfo(path.join(__dirname, '..', 'resources', 'build-info.json'))

// Linux 的配置根跟 XDG_CONFIG_HOME 走：桌面会话 / 发行版常把它改到别处，日志、入口、会话、更新缓存都该落在
// 用户以为的那个目录里（Electron 的 appData 在 Linux 上就是这个变量，这里显式对齐，不是另立一套）。
if (process.platform === 'linux') {
  const xdg = (process.env.XDG_CONFIG_HOME || '').trim()
  if (path.isAbsolute(xdg)) {
    app.setPath('appData', xdg)
    app.setPath('userData', path.join(xdg, app.getName()))
  }
}

// 退出前留一行原因（exit-log.ts）：Familiar 整个没了时看最后几行是哪条路退的、还是被外部结束的
openLog(app.getPath('logs'))
// ---- P10 Linux GPU 自愈：标记文件 + 启动哨兵 + 启动期开关 ----
// GPU 进程连崩是 Linux 上 SIGTRAP ImmediateCrash 的前兆（GNOME 会话重建、远程桌面、老 Mesa）。
// app.commandLine 只在 ready 之前有效，所以「降级」这件事只能靠一份标记 + 下一次启动带上开关。
// 但「一次都没画出界面就整壳 Abort」那条路上 JS 回调根本没机会跑、计数永远是 0 —— 所以还有一份**建窗前就落盘的哨兵**
// （booting: true，状态机见 gpu-heal.ts 的头注）。读标记必须在 ready 之前、开关必须在 ready 之前加，所以这两步在这里。
const gpuStateFile = path.join(app.getPath('userData'), 'gpu-crash.json')
const readGpuState = (): GpuCrashState => parseGpuState(readTextFile(gpuStateFile))
/** 落盘并 fsync：哨兵必须真到盘上才算证据 —— 整壳 SIGTRAP 时进程缓冲里那几十字节会跟着一起没。
 *  写不下去（数据目录不可写）只是退回旧口径「下次还得再崩一次才知道」，不影响启动。 */
function writeGpuState(state: GpuCrashState): void {
  let fd = -1
  try {
    mkdirSync(path.dirname(gpuStateFile), { recursive: true })
    fd = openSync(gpuStateFile, 'w')
    writeSync(fd, JSON.stringify(state))
    fsyncSync(fd)
  } catch (err) {
    logLine('linux gpu: 标记文件写不下去（这一轮的 GPU 自愈证据只能算了）', err)
  } finally {
    if (fd >= 0) try { closeSync(fd) } catch { /* 已经关掉 */ }
  }
}
/** 壳自己的启动底 / 重试底（data: 页）：它画出来不算「界面真的出来了」，不能拿来撤 GPU 哨兵 */
const isSplashUrl = (url: string): boolean => url.startsWith('data:')
// 启动期判定：上次留着哨兵且没 soft = 上次没出帧就整壳暴毙 → 这一轮直接按软渲染起（阈值 1，用户点第二次就稳）
const gpuOnBoot = readGpuState()
const gpuBoot = gpuBootPlan(gpuOnBoot, Date.now())
for (const s of gpuBoot.switches) app.commandLine.appendSwitch(s)
logLine(`start ${buildInfo.version}+${buildInfo.build} args=${redactArgs(process.argv.slice(1), SCHEMES).join(' ')}`)
if (gpuBoot.abandoned && gpuBoot.softAlready) {
  logLine(`linux gpu: 上次启动（哨兵写在 ${gpuOnBoot.bootStartedAt}）已经按软件渲染还是没画出界面就整个进程没了：继续软渲染，不再加码、也不重启自己`)
} else if (gpuBoot.abandoned) {
  logLine(`linux gpu: 上次启动（哨兵写在 ${gpuOnBoot.bootStartedAt}）没画出界面就整个进程没了 → 这次直接按软件渲染启动（--${GPU_SOFT_SWITCHES.join(' --')}）`)
} else if (gpuBoot.switches.length) {
  logLine(`linux gpu: 上次 GPU 进程连崩 ${gpuOnBoot.count} 次，这次按软件渲染启动（--${gpuBoot.switches.join(' --')}）`)
}
process.on('uncaughtExceptionMonitor', (err, origin) => logLine(`${origin}:`, err))
process.on('unhandledRejection', (reason) => logLine('unhandledRejection:', reason))
app.on('render-process-gone', (_e, _wc, d) => logLine(`render-process-gone reason=${d.reason} exitCode=${d.exitCode}`))
app.on('child-process-gone', (_e, d) => {
  logLine(`child-process-gone type=${d.type} name=${d.name ?? ''} reason=${d.reason} exitCode=${d.exitCode}`)
  // P10：只认 GPU 进程（渲染 / 工具进程崩是另一类问题，靠 render-process-gone 那一套重载）。窗口期内连崩到阈值就把
  // 「下次按软件渲染启动」落成标记，然后重启自己——开关只有在 ready 之前加上才生效。
  if (process.platform !== 'linux' || d.type !== 'GPU') return
  const prev = readGpuState()
  const next = gpuAfterCrash(prev, Date.now())
  writeGpuState(next)
  if (shouldRelaunchForGpu(prev, next)) {
    logLine(`linux gpu: GPU 进程窗口期内连崩 ${next.count} 次 → 落软渲染标记并重启自己（--${GPU_SOFT_SWITCHES.join(' --')}）`)
    quitting = true
    app.relaunch()
    setImmediate(() => quitFor('gpu soft render'))
    return
  }
  if (next.soft) logLine(`linux gpu: 已经按软件渲染在跑，GPU 进程还是崩了（窗口期内 ${next.count} 次）：不再自动重启，只记日志`)
})
app.on('will-quit', () => {
  logLine('will-quit')
  // 正常退出（托盘退出 / 装更新 / 注销关机）：撤哨兵。不撤的话「打开就关掉」会被下一次启动当成「没出帧就暴毙」，
  // 平白丢掉硬件加速。count / soft 不动——它们记的是真崩过的事。
  const state = readGpuState()
  if (state.booting) writeGpuState(gpuAfterQuit(state))
})
app.on('quit', (_e, code) => logLine(`quit exitCode=${code}`))

const CRASH_RELOAD_GAP_MS = 5 * 60_000

const PAGE_TIMEOUT_MS = 3000

/** 自己要退出的地方都走这里，日志里写明是谁要退 */
function quitFor(reason: string): void {
  logLine(`quit requested: ${reason}`)
  app.quit()
}
// 包内 Core（core/diary 源、uv.lock、web）：打包后在 resources/Core（electron-builder extraResources），开发时在 windows/resources/Core
const runtimeDir = process.env.PAM_CORE_RUNTIME
  || (app.isPackaged ? path.join(process.resourcesPath, 'Core') : path.join(__dirname, '..', 'resources', 'Core'))
const webDir = path.join(runtimeDir, 'web')
setInstallLang(uiLocale()) // 安装失败的详情（「查看详情」）en 包出英文
const localCore = new LocalCore(
  { runtime: runtimeDir, home: defaultHome(os.homedir(), process.platform), platform: process.platform, build: buildInfo.build },
  undefined, undefined, undefined, undefined,
  () => haltKeeper(keeperEndpoint(os.userInfo().username)))
// 「保持这台电脑常开」由本机核看护持有（core-keeper.ts / keep-awake.ts）：退出 Familiar 也照样不睡。这里只管开关——关掉写 keep-awake-off，打开删掉，看护 ≤10 秒跟上
const keepAwakeOff = () => keepAwakeOffFile(localCore.layout.home)
const keepAwakeState = () => {
  const hosting = hasLocalBinding(localCore)
  return { hosting, on: keepAwakeWanted(hosting, existsSync(keepAwakeOff())) }
}
function setKeepAwake(on: boolean): { ok: boolean; hosting: boolean; on: boolean } {
  let ok = true
  try {
    if (on) rmSync(keepAwakeOff(), { force: true })
    else writeFileSync(keepAwakeOff(), '1', 'utf-8')
  } catch (err) {
    console.error('Failed to save keep-awake choice:', err)
    ok = false
  }
  return { ok, ...keepAwakeState() }
}
// 设置 › 设备「开机自启」：开 = 壳本体和本机核看护的 Run 登记都在（login-item.ts）；关掉就移除、开回去就登记，标记置「已做过」不再静默登记
const loginItem = new LoginItem(
  {
    list: () => app.getLoginItemSettings({ path: process.execPath }).launchItems ?? [],
    set: (o) => app.setLoginItemSettings(o),
  },
  LOGIN_EXEC_PATH,
  KEEPER_LOGIN_NAME,
  () => app.isPackaged && hasLocalBinding(localCore),
  () => { setLoginItemDone(); setKeeperLoginDone() },
  { locale: uiLocale() },
)
// 登录时随壳启动：带 --hidden 只进托盘
const launchedHidden = process.argv.includes('--hidden')
/** 包内 Core 的界面语言（package_core.mjs --locale），没带 Core 时用发版写的语言 */
function uiLocale(): typeof buildInfo.locale {
  const f = path.join(runtimeDir, 'locale')
  const locale = readTextFile(f).trim()
  return locale === 'en' || locale === 'zh' ? locale : buildInfo.locale
}

/** 读一个小文本文件（读不到就是空串：调用方只拿它当线索，不能因为文件不在就抛） */
function readTextFile(f: string): string {
  try { return readFileSync(f, 'utf8') } catch { return '' }
}

/** 查更新的地方：当前入口（不是本机核时），再是公开下载站；分流页上、本机核上也能收到新版。
 *  公开下载站读数据目录 familiar.env 的 PAM_UPDATE_SITES / PAM_SITE_URL（唯一来源，没写 = 内置默认，familiar-env.ts）；
 *  写成 off = 这一包不查更新（治理版与自建者自己关）：一个地方都不问。每次查更新时现读，改了文件下次就生效 */
const updateSources = (): string[] => {
  const env = readFamiliarEnv(localCore.layout.home, localCore.layout.runtime)
  if (updateOff(env.PAM_UPDATE_SITES)) return [UPDATE_OFF]
  return updateBases(loadSession(localCore)?.base, localCore.url, updateSitesFrom(env, VARIANT.publicUpdate !== false))
}

const updater = new Updater({
  dir: path.join(app.getPath('userData'), 'updates'),
  build: buildInfo.build,
  locale: VARIANT.otaChannel,
  // 这一包跑在哪个平台的更新通道上：AppImage / .deb 各问各的 platform=linux / linux-deb，Windows 只认 .exe
  platform: updatePlatform(process.platform, process.env.APPIMAGE),
  fetch: (url, init) => net.fetch(url, init),
  // B1 / 跨路契约第 1 条：W01 之后本机核对回环也校验口令（core/src/pam/cli_local.py），问本机核的 /v1/app/manifest
  // 与它自己的安装包都要带 X-Pam-Local，否则一律 401、桌面端永远问不到自己的更新。**只给本机核那一份**：
  // 口令是这台机器这次 Core 进程的，跟着请求跑到中继 / 公网入口 / 局域网上就是泄漏（与 macOS LocalAuth.apply 同构）。
  localHeaders: (url) => (sameOrigin(url, localCore.url) ? pamLocalHeaders(localCore.layout.home) : {}),
  verify: async (file) => process.platform === 'win32' ? judge(await readSignature(process.execPath), await readSignature(file), uiLocale()) : null,
  onChange: (status, ready) => {
    setTrayUpdate(ready ? { version: short(ready.version), install: () => { installUpdate() } } : null)
    const w = mainWindow
    if (!w || w.isDestroyed()) return
    // 整个 status 原样推给页面（含 off 的 reason：dev_build / no_channel / disabled / Core 给的码），
    // 「设置 › 关于」按 state + reason 说话（web lib/aboutUpdate.ts），壳这一层不翻译、不改写
    const js = `window.pamNative?.setUpdateStatus(${JSON.stringify(status)});`
      + `window.pamNative?.setUpdate(${JSON.stringify(ready ? { version: ready.version, build: ready.build } : null)})`
    void w.webContents.executeJavaScript(js).catch(() => {})
    // 只有真下好了一版才提醒；off（这条路上没有更新服务）/ failed（连不上）/ latest 都不弹（update-remind.ts remindsUpdate）
    if (remindsUpdate(status)) void remindUpdate()
  },
})

/** 下好的新版提醒你装（update-remind.ts）：窗口在前台就问「立即更新 / 稍后」，不在前台发一条系统通知、点了直接装 */
const reminder = new Reminder()
let readyNote: Notification | null = null // 留着引用：被回收后点通知没反应
const short = (v: string) => v.split('+')[0]
async function remindUpdate(): Promise<void> {
  const r = updater.ready, w = mainWindow
  if (!r || !w || w.isDestroyed()) return
  const L = updateLabels(uiLocale())
  if (w.isVisible() && w.isFocused()) {
    if (!reminder.shouldAsk(r.build, Date.now())) return
    reminder.asked(r.build)
    const { response } = await dialog.showMessageBox(w, { type: 'info', message: L.ask(short(r.version)), detail: L.askDetail, buttons: [L.now, L.later], defaultId: 0, cancelId: 1, noLink: true })
    if (response === 0 && updater.ready?.build === r.build) { installUpdate(); return }
    reminder.snooze(r.build, Date.now())
    return
  }
  if (!reminder.shouldNotify(r.build, Date.now()) || !Notification.isSupported()) return
  // 跟页面的通知设置：总开关关着、「推到系统通知的事」不含等你处理的就不发（旧页面没有这个函数时照发）
  const allowed = await w.webContents.executeJavaScript('window.pamNative?.updateNotifyAllowed?.() ?? true').catch(() => true)
  if (allowed === false) return
  reminder.notified(r.build, Date.now())
  readyNote = new Notification({ title: L.readyTitle, body: L.readyBody(short(r.version)) })
  readyNote.on('click', () => { readyNote = null; showWindow(); if (updater.ready?.build === r.build) installUpdate() })
  readyNote.show()
}

/** 启动下好的安装包，起来了再退出（起不来 updater 报 install_failed，页面说原因）；没有就绪的新版返回 false。
 *  顺序由 core-maintenance.ts 钉死：**先停本机核与看护 → 再让安装程序整棵替换 resources\Core → 再拉起**。
 *  不停核就换文件，就是 V4 覆盖安装窗口（09:10:35–09:10:47）里那 6 次 KeyError 的来源：核的 PYTHONPATH
 *  指着 resources\Core\core\src，安装程序边解压它边 import，「旧模块 + 新文件」必然对不上。
 *  Linux 不走 NSIS：AppImage 就地原子替换后自己重启，.deb 交给系统安装器（装完用户自己重开） */
function installUpdate(): boolean {
  const r = updater.ready
  if (!r || !existsSync(r.file)) return false
  if (process.platform === 'linux') return installLinuxUpdate(r)
  void installCoreUpdate({
    stop: () => stopCoreForUpdate(),
    // 安装程序带 --force-run：装完它自己拉起新版、由新版自带的看护起核，所以这一侧不用 start
    replace: async () => (await updater.install((file, args) => spawn(file, args, { detached: true, stdio: 'ignore', windowsHide: true }), installerBusy))
      ? 'taken-over' : 'failed',
    // 安装程序起不来：把停掉的那份核与看护拉回来，别让用户落到「壳开着、核没了」
    rollback: () => startCoreAfterUpdate(),
    // 安装程序自己会拉起新版（--force-run）：这一侧从不 replaced，也就从不由我们重启壳
    relaunch: () => { logLine('更新：安装程序已接管，这一侧不重启壳') },
    // 停不干净（blocked）界面必须收到失败；failed 那条路上 updater.install 已经报过 launch_failed 并撤掉了就绪包，
    // ready 已经是 null —— 再报一次只会把版本号冲成 undefined，所以按 ready 去重
    fail: (reason) => { if (updater.ready) updater.installFailed(reason) },
  }, logLine).then((outcome) => {
    if (outcome !== 'installing') return
    quitting = true
    setImmediate(() => quitFor('installing update'))
  })
  return true
}

/** 覆盖安装前先停：看护 → 本机核。先看护：它每 10 s 一拍，核停了就再起一只（core-keeper.ts CHECK_MS），
 *  那样下面停掉的核会在解压到一半时又活过来。喊不动（老版本看护不认 halt）就按进程兜底，兜不住就抛——
 *  宁可不装这一版，也不让正在跑的核读半新源码。 */
async function stopCoreForUpdate(): Promise<void> {
  const how = await haltKeeper(keeperEndpoint(os.userInfo().username))
  logLine(`更新：看护 ${how === 'halted' ? '已按 halt 停掉本机核并退出' : how === 'absent' ? '没在跑' : '不认 halt（老版本），按进程结束'}`)
  if (how === 'refused') {
    const [cmd, args] = keeperKillCommand(path.basename(process.execPath))
    const killed = await new Promise<boolean>((res) => execFile(cmd, args, { windowsHide: true, timeout: 20_000 }, (err) => res(!err)))
    logLine(`更新：老看护${killed ? '已结束' : '结束失败'}`)
    if (!killed) throw new Error('看护停不掉：它会边装边把核拉起来')
  }
  await localCore.quiesce(15_000, 250, true)
  if (await localCore.serving()) throw new Error('本机 Familiar 还在答话（端口没放开）')
  logLine('更新：本机核已停，端口已放开，可以替换 resources/Core 了')
}

/** 覆盖安装没成：把看护与核按这一版拉回来（安装程序接管时不走这里，新版自己会起） */
async function startCoreAfterUpdate(): Promise<void> {
  if (!hasLocalBinding(localCore)) return
  await startKeeper()
  if (!(await localCore.waitServing(30_000))) throw new Error('30 秒内没有就绪')
  logLine('更新：本机核已按这一版重新拉起')
}

/** Linux 装新版（update.ts 的 installLinuxPackage 决定走哪条）：AppImage 换掉正在运行的那个文件后重启自己，
 *  .deb 交给系统安装器。两条都不静默失败：换不动、或者核停不干净，都当 launch_failed 报给页面（「再试一次」还在）；
 *  而且只有真换掉了才重启壳——回滚那一趟要留在原地把核拉起来，重启了壳等于把失败汇报一起带走。 */
function installLinuxUpdate(r: ReadyUpdate): boolean {
  // 同一个顺序：先停核（.deb 会就地替换 /opt 下那棵 Core 树，跑着的核一样是边 import 边被换），再换，再起
  void installCoreUpdate({
    stop: () => stopCoreForUpdate(),
    replace: async () => {
      const how = await installLinuxPackage(r.file, {
        appImage: process.env.APPIMAGE,
        replace: replaceFileAtomic,
        open: async (f) => {
          const error = await shell.openPath(f)
          if (error) throw new Error(error)
          return error
        },
      })
      if (how === 'failed') {
        logLine(`更新：${path.basename(r.file)} 没能交给系统安装器`)
        return 'failed'
      }
      logLine(`更新：${path.basename(r.file)} ${how === 'replaced' ? '已就地替换，重启后生效' : '交给系统安装器'}`)
      if (how !== 'replaced') return 'taken-over'  // 系统安装器起来了：装完用户自己重开 Familiar
      updater.installed(r.version)
      return 'replaced'
    },
    // 只有 replaced 走这里：文件已经换好，AppImage 只能重启自己才生效
    relaunch: () => {
      quitting = true
      if (process.env.APPIMAGE) app.relaunch({ execPath: process.env.APPIMAGE })
      else app.relaunch()
      setImmediate(() => quitFor('installing update'))
    },
    // failed 走这里：没换成、已经回滚。壳**不重启**，留在原地把这一版的核拉回可用（否则用户落到「壳开着、核没了」）
    rollback: async () => {
      if (!hasLocalBinding(localCore)) return
      if (process.platform === 'win32') { await startCoreAfterUpdate(); return }
      try {
        await startKeeper()
        if (await localCore.waitServing(30_000)) return
      } catch (err) {
        logLine('更新：回滚时看护没能拉起本机核，直接启动本机核', err)
      }
      await localCore.start()
      if (!(await localCore.waitServing(30_000))) throw new Error('30 秒内没有就绪')
    },
    fail: (reason) => updater.installFailed(reason),
  }, logLine)
  return true
}

function installerBusy(): Promise<boolean> {
  if (process.platform !== 'win32') return Promise.resolve(false)
  const [cmd, args] = installerBusyCommand()
  return new Promise((res) => execFile(cmd, args, { windowsHide: true, timeout: 15_000 }, (err, out) => res(!err && /busy/.test(String(out)))))
}

/** 上次自动更新交出去的安装程序超时还没退出：结束它（它占着安装程序的互斥量，之后双击哪个 Familiar 安装包都装不了） */
function endStuckInstaller(pid: number): void {
  execFile('tasklist', ['/FI', `PID eq ${pid}`, '/FO', 'CSV', '/NH'], { windowsHide: true }, (err, out) => {
    if (err || !isUpdateInstaller(String(out))) return
    console.warn(`Update installer ${pid} still running after ${INSTALLER_TIMEOUT_MS / 60_000} min, ending it`)
    execFile('taskkill', ['/PID', String(pid), '/T', '/F'], { windowsHide: true }, (e) => { if (e) console.error('Failed to end the update installer:', e) })
  })
}

function showWindow(): void {
  const w = mainWindow
  if (!w || w.isDestroyed()) return
  if (!windowReady) {
    w.webContents.once('did-finish-load', showWindow)
    return
  }
  if (w.isMinimized()) w.restore()
  w.show()
  // Windows 防抢焦点：从托盘 / 第二个实例拉起时单独 focus() 常常只闪任务栏，窗口留在别的程序后面
  if (process.platform === 'win32') { w.setAlwaysOnTop(true); w.setAlwaysOnTop(false) }
  w.focus()
}

protocol.registerSchemesAsPrivileged([
  { scheme: 'app', privileges: { standard: true, secure: true, supportFetchAPI: true } }
])

// 系统通知按这个 id 归到「Familiar」名下（NSIS 装的开始菜单快捷方式带同一个 id），不设 Windows 不弹
if (process.platform === 'win32') app.setAppUserModelId(APP_ID)

// 单例锁：防止多开
const gotTheLock = app.requestSingleInstanceLock()

if (!gotTheLock) {
  quitFor('another Familiar is already running')
} else {
  const receiveLink = (args: string[]) => {
    const seen = describeLink(args, SCHEMES)
    if (seen !== 'none') logLine(`deep link: ${seen}`) // 只记种类和长度，不记内容（含一次性令牌 / 口令）
    const join = joinLink(args, SCHEMES)
    if (join && (choosingHost || !loadSession(localCore))) {
      setPendingCoreBase(null)
      savePendingJoin(join)
      // 两种写法都只把载荷交给包内前端。令牌不进日志或绑定记录。
      const target = joinLoadUrl(join)
      if (!target) return
      if (mainWindow && !mainWindow.isDestroyed()) void load(target)
      else pendingLinkUrl = target
      return
    }
    if (join) { // 已登录：不覆盖现有账户，但要告诉用户为什么没反应（与 Mac 一致）
      const t = joinedAlreadyText(uiLocale())
      const w = mainWindow
      void (w && !w.isDestroyed() ? dialog.showMessageBox(w, { type: 'info', message: t.message, detail: t.detail, noLink: true }) : dialog.showMessageBox({ type: 'info', message: t.message, detail: t.detail, noLink: true })).catch(() => {})
      return
    }
    // ---- 团队邀请（`<scheme>://invite#<token>`）：纯 Group 功能，与上面的设备配对链接是两条路 ----
    const invite = inviteLink(args, SCHEMES)
    const inviteTarget = teamInviteLoadUrl(invite)
    if (inviteTarget) {
      // 无团队档：令牌不兑换、不进日志、不弹框，窗口只显示包内说明页（地址里没有 hash）
      logLine('group: 这一版没有团队功能，团队邀请不兑换（只显示说明页）')
      if (mainWindow && !mainWindow.isDestroyed()) void load(inviteTarget)
      else pendingLinkUrl = inviteTarget
      return
    }
    const link = shareLink(args, SCHEMES)
    const code = shareInvite(link)
    if (!code) return
    savePendingShare(code)
    const w = mainWindow
    if (w && !w.isDestroyed()) void w.webContents.executeJavaScript(`window.dispatchEvent(new CustomEvent('pam-share-code', { detail: ${JSON.stringify(code)} }))`).catch(() => {})
  }
  app.on('second-instance', (_event, args) => { receiveLink(args); showWindow() })
  app.on('open-url', (event, url) => {
    event.preventDefault()
    // 加密会话要等系统存储就绪后才能判断，冷启动不能提前把已绑定用户当作首启。
    void app.whenReady().then(() => { receiveLink([url]); showWindow() })
  })

  app.whenReady().then(() => {
    nativeTheme.themeSource = 'light' // 标题栏、菜单和包内 Web 共用固定的浅暖色外观
    // 每个 scheme 都登记（本档协议 + 历史别名）：安装包里 electron-builder 已经把 protocols[].schemes 全写进注册表，
    // 这里再按运行时身份登记一遍，管的是「注册表被别的程序改过 / 便携版没走安装包注册」的情况。
    for (const scheme of SCHEMES) app.setAsDefaultProtocolClient(scheme)
    receiveLink(process.argv)
    protocol.handle('app', (req) => {
      // 壳自己的包内页在前（无团队档的说明页不依赖 web 产物，换了哪个 web 包都是同一句话）；其余落回 web 目录
      const own = shellPage(req.url, { group: GROUP_ENABLED, locale: uiLocale() })
      if (own) {
        return new Response(own.body, {
          headers: {
            'content-type': own.type,
            'Content-Security-Policy': APP_CSP,
            'X-Content-Type-Options': 'nosniff',
            'Referrer-Policy': 'no-referrer',
          },
        })
      }
      const file = appFile(webDir, req.url)
      if (!file) return new Response('not found', { status: 404 })
      return net.fetch(pathToFileURL(file).href).then((res) => {
        const headers = new Headers(res.headers)
        headers.set('Content-Security-Policy', APP_CSP)
        headers.set('X-Content-Type-Options', 'nosniff')
        headers.set('Referrer-Policy', 'no-referrer')
        return new Response(res.body, { status: res.status, statusText: res.statusText, headers })
      })
    })
    const pushTransport = (kind: TransportPushKind, payload: unknown): void => {
      const contents = mainWindow && !mainWindow.isDestroyed() ? mainWindow.webContents : null
      pushTransportToContents(contents, kind, payload)
    }
    const nodePlatform = shellPlatform(process.platform)
    nativeTransport = new NativeCoreTransport({
      platform: nodePlatform,
      locale: uiLocale(),
      userData: app.getPath('userData'),
      getWebContents: () => (mainWindow && !mainWindow.isDestroyed() ? mainWindow.webContents : null),
      onSession: (session, _reason) => {
        pushTransport('session', session)
        if (session) {
          try {
            const binding = loadBinding(localCore)
            const stored = { ...session, base: session.base } as StoredSession
            saveSession(stored, binding, localCore)
          } catch (err) {
            logLine('原生会话落盘失败（原生存储仍持有刷新令牌）', err)
          }
        }
      },
      onState: (state) => {
        pushTransport('state', state)
        if (quitting) return
        if (state.state === 'idle') void nodeService?.stop()
        if ((state.state === 'connected' || state.state === 'local') && nodeService) {
          const service = nodeService
          void service.start()
            .then(() => {
              if (quitting) return
              // 本机真实存在 dsh 才启动 DSH Worker，避免在没装 dsh 的机器上登记空能力；并发读真实配置。
              const dshCommand = detectDshCommand({ env: process.env, platform: nodePlatform, home: os.homedir() })
              if (!dshCommand) return
              service.setWorkerOptions({
                dshCommand: [dshCommand],
                maxConcurrency: resolveWorkerMaxConcurrency({ env: process.env, platform: nodePlatform }),
              })
              return service.startAgentWorker()
            })
            .catch((err) => logLine('节点服务注册失败', err))
        }
      },
      onHello: (hello) => pushTransport('hello', hello),
      onEvent: (event) => pushTransport('event', event),
      onHttpPush: (push) => pushTransport('http', push),
      onWsPush: (push) => pushTransport('ws', push),
      localCoreUrl: localCore.url,
      localCoreHeaders: () => pamLocalHeaders(localCore.layout.home),
      displayName: () => os.hostname(),
      build: String(buildInfo.build || ''),
    })
    nodeService = new NodeService({
      transport: nativeTransport,
      platform: nodePlatform,
      nodeId: () => deviceId(loadSession(localCore)),
      displayName: os.hostname(),
      userData: app.getPath('userData'),
      localCore,
    })
    setupBridge({
      navigate,
      entryFollowSession,
      switching: () => !!joinSwitch.active,
      clearLocalStorage: async () => {
        if (!mainWindow) throw new Error('window unavailable')
        await mainWindow.webContents.session.clearStorageData({ storages: ['localstorage'] })
      },
      localCore,
      info: { ...buildInfo, locale: uiLocale() },
      updater,
      updateSources,
      installUpdate,
      showWindow,
      keepAwake: { get: keepAwakeState, set: setKeepAwake },
      loginItem: { get: () => loginItem.get(), set: (on) => loginItem.set(on) },
      transport: nativeTransport,
      node: nodeService,
      getWebContents: () => (mainWindow && !mainWindow.isDestroyed() ? mainWindow.webContents : null),
    })
    // 读本机其他 AI 工具的会话传给 Core（页面连上 Core 后开始，Core 就在本机时它会说不用）；浏览记录、书签、文件同 Mac 一样采集后推给 Core
    const ingest = IngestHub.create({
      home: os.homedir(),
      localAppData: process.env.LOCALAPPDATA || path.join(os.homedir(), 'AppData', 'Local'),
      dataDir: path.join(app.getPath('userData'), 'ingest'),
      log: (m) => console.warn(m),
    })
    setupAgentIngest({ contents: () => (mainWindow && !mainWindow.isDestroyed() ? mainWindow.webContents : null), fromHost, deviceId: () => deviceId(loadSession(localCore)), ingest })
    // 安装版第一次运行登记开机自启（--hidden 只进托盘，后台收通知）；之后以用户在系统「启动应用」里的设置为准，不再改
    if (app.isPackaged && !loginItemDone()) {
      if (process.platform === 'linux') {
        writeLinuxAutostart({ keeperName: KEEPER_LOGIN_NAME, execPath: LOGIN_EXEC_PATH, app: true, keeper: false, locale: uiLocale() })
      } else {
        app.setLoginItemSettings({ openAtLogin: true, args: ['--hidden'] })
      }
      setLoginItemDone()
    }
    updater.takePending() // 上次静默安装没装上：状态随 __PAM_NATIVE__.update_status 进页面
    const last = updater.lastInstaller
    if (last && process.platform === 'win32') setTimeout(() => endStuckInstaller(last.pid), Math.max(0, last.at + INSTALLER_TIMEOUT_MS - Date.now()))
    createWindow()
    if (app.isPackaged) {
      const check = () => void updater.check(updateSources())
      setTimeout(check, UPDATE_FIRST_MS)
      setInterval(check, UPDATE_EVERY_MS)
    }
  })
}

let stoppingWorker = false
app.on('before-quit', (event) => {
  quitting = true
  if (stoppingWorker) { event.preventDefault(); return }
  logLine('before-quit')
  // The worker sends its final unregister over this socket. Electron does not await listeners.
  if (nodeService?.agentWorkerState().running && nativeTransport?.canSendRpc()) {
    event.preventDefault()
    stoppingWorker = true
    void nodeService.stopAgentWorker()
      .catch((err) => logLine('Worker shutdown failed', err))
      .finally(() => { stoppingWorker = false; app.quit() })
    return
  }
  void nodeService?.stop()
  try { nativeTransport?.stopSync('user') } catch { /* exiting */ }
})

/** 登录前只把用户明确选的地址传给包内 Web，关闭进程后不会恢复半份绑定。 */
function navigate(url: string): void {
  const base = pageEntryUrl(url)
  setPendingCoreBase(base)
  void load(url)
}

// 只有绑定在这台电脑上的 Core 才需要唤起。启动和恢复由 Web 展示进度，加载静态页面不等服务。
function startBoundCore(): void {
  if (!hasLocalBinding(localCore)) return
  const start = async () => {
    try {
      if (process.platform === 'win32') await startKeeper()
      else await localCore.start()
      if (await localCore.waitServing(30_000)) return
    } catch (err) { logLine('本机 Familiar 启动失败', err) }
    // 看护在另一个进程里自愈失败时保留具体修复建议，不把已加载的 Web 换成原生遮罩。
    const notice = localCore.failureNotice(uiLocale())
    const win = mainWindow
    if (!notice || !win || win.isDestroyed() || !hasLocalBinding(localCore)) return
    logLine(`本机 Familiar 没能起来：${notice}`)
    await dialog.showMessageBox(win, { type: 'warning', message: notice })
  }
  void start().catch((err) => logLine('本机 Familiar 状态提示失败', err))
}

/** 加载本地资源失败时提供手动重开；过时的加载结果不得覆盖新的页面。 */
let loading = 0
async function load(target: string, _joining = false): Promise<boolean> {
  const win = mainWindow
  if (!win || win.isDestroyed()) return false
  const attempt = ++loading
  // 地址先过入口状态机：中继 / 已退休的本机核地址都不作为页面地址；真正加载的永远收口到包内页面。
  const route = resolveTarget(target, { installed: localCore.installed, sessionBase: loadSession(localCore)?.base })
  if (route.url !== target) logLine(`route: ${target} → ${route.url}（${route.reason}）`)
  const page = bundledPage(route.url)
  let timer: ReturnType<typeof setTimeout> | undefined
  const opened = win.loadURL(appReloadUrl(win.webContents.getURL(), page)).then(async () => {
    if (attempt !== loading || win.isDestroyed()) return false
    if (!page.startsWith(FIRST_OPEN_URL)) return true // 无团队版的说明页自带返回按钮
    // did-finish-load 也会在 index.html 引用的 JS 缺失时触发。确认占位已经被接管，避免空白页。
    return win.webContents.executeJavaScript(`new Promise(resolve => {
      const ready = () => document.querySelector('#root > :not(.boot-hold)') || window.pamNative
      if (ready()) return resolve(true)
      const observer = new MutationObserver(() => {
        if (ready()) { observer.disconnect(); resolve(true) }
      })
      observer.observe(document.documentElement, { childList: true, subtree: true })
    })`) as Promise<boolean>
  })
  const timeout = new Promise<false>((done) => { timer = setTimeout(() => done(false), PAGE_TIMEOUT_MS) })
  const ok = await Promise.race([opened, timeout]).catch(() => false)
  clearTimeout(timer)
  if (attempt !== loading || mainWindow !== win || win.isDestroyed()) return false
  if (!ok) {
    logLine('包内页面未能就绪，等待用户重新打开')
    void win.loadURL(splashUrl({ locale: uiLocale() })).catch(() => {})
  }
  return ok
}

/** 本机核交给看护起和重起（core-keeper.ts），第一次用时登记它的登录自启；已有看护在跑时新起的那个自己退出 */
function startKeeper(): Promise<void> {
  if (app.isPackaged && !keeperLoginDone()) {
    if (process.platform === 'linux') {
      writeLinuxAutostart({ keeperName: KEEPER_LOGIN_NAME, execPath: LOGIN_EXEC_PATH, app: false, keeper: true, locale: uiLocale() })
    } else {
      app.setLoginItemSettings({ openAtLogin: true, name: KEEPER_LOGIN_NAME, path: LOGIN_EXEC_PATH, args: ['--core-keeper'] })
    }
    setKeeperLoginDone()
  }
  // 直接 detached spawn（不经 PowerShell Start-Process：那条路在 Windows 上会卡在 shell 里永不返回，见 core-keeper.ts）
  return launchKeeper(process.execPath, path.join(__dirname, 'core-keeper.js'), process.env).then(() => undefined)
}

// ---- 加入 / 换了一台 Familiar：入口跟着会话切（entry-switch.ts），切成功之后本机核才退休 ----
/** 同一时刻只跑一次切换：session.save 和 firstopen.done 都会喊（页面两个都发），重复的并到同一次上 */
const joinSwitch = new JoinSwitch()

function entryFollowSession(session: StoredSession, beforeOrReload?: StoredSession | null | boolean): void {
  const reloadArg = typeof beforeOrReload === 'boolean' ? beforeOrReload : undefined
  const before = beforeOrReload && typeof beforeOrReload === 'object' ? beforeOrReload : undefined
  setPendingCoreBase(null)
  // Wave5：运行中换主机由 Web 保留现场，不重载页面、不写入口。
  if (reloadArg === false) {
    if (process.platform === 'win32' && sameOrigin(session.base, localCore.url)) startBoundCore()
    refreshTrayMenu()
    return
  }
  if (joinSwitch.active) return
  if (process.platform === 'win32' && sameOrigin(session.base, localCore.url)) startBoundCore()
  const win = mainWindow
  let attempt = 0
  void joinSwitch.run(session, {
    entry: loadEntry, customEntry: loadCustomEntry, saveEntry, saveCustomEntry, clearEntry, discardSwitchBackups,
    restoreSession: before === undefined ? undefined : () => restoreSession(before),
    load: async (url) => {
      if (!win || mainWindow !== win) return false
      const pending = load(url, true)
      attempt = loading
      return await pending
    },
    stop: () => {
      if (attempt !== loading || !win || win.isDestroyed()) return
      ++loading
      win.webContents.stop()
    },
    retire: (hostId) => localCore.retireIfOther(hostId),
    log: (message) => logLine(message),
  }).then((outcome) => {
    if (outcome.ok) logLine(`join: 入口 → ${outcome.url}（切换=${outcome.switched} 退休=${outcome.retired}）`)
    else if (win && mainWindow === win) void offerRetry(session, outcome)
    refreshTrayMenu()
  }).catch((err) => logLine('join: 切入口出错', err))
}

/** 切入口失败：一句话说清楚 + 一个真的能重试的按钮（重试＝再走一遍同一条切换） */
async function offerRetry(session: StoredSession, outcome: SwitchOutcome): Promise<void> {
  if (outcome.ok) return
  const t = switchFailedText(uiLocale())
  const w = mainWindow
  try {
    const { response } = await (w && !w.isDestroyed()
      ? dialog.showMessageBox(w, { type: 'warning', message: t.message, detail: t.detail, buttons: [t.retry, t.later], defaultId: 0, cancelId: 1, noLink: true })
      : dialog.showMessageBox({ type: 'warning', message: t.message, detail: t.detail, buttons: [t.retry, t.later], defaultId: 0, cancelId: 1, noLink: true }))
    if (response === 0 && !joinSwitch.active) {
      const before = loadSession(localCore)
      if (saveSession(session, loadBinding(localCore), localCore)) entryFollowSession(session, before)
    }
  } catch (err) {
    logLine('切入口失败后弹提示失败：', err)
  }
}

function createWindow(): void {
  const preloadPath = path.join(__dirname, 'preload.js')
  // P10 启动哨兵：建窗**之前**同步落盘 booting: true（open → writeSync → fsyncSync → close，见 writeGpuState；
  // writeFileSync 拿不到 fd、没法 fsync，所以这里走文件描述符那一套）。整壳在画出界面之前 SIGTRAP / Abort 时
  // JS 回调根本没机会跑，文件里这一行 true 就是唯一证据 —— 下一次启动据此直接按软渲染起。
  // 每次都按当下的状态重举一次（activate 再开窗也一样）：哨兵记的是「这一次启动有没有走到界面」。
  // 用启动时算好的 gpuBoot.state：这里再 readGpuState() 重读磁盘会把 gpuBootPlan 刚算出的
  // soft:true / count 丢掉（真机实测：第 3 次启动就没软渲染开关了，GPU 真坏的机器会隔一次崩一次）。
  writeGpuState(gpuBootSentinel(gpuBoot.state, Date.now()))

  const win = new BrowserWindow({
    width: 1200,
    height: 800,
    title: VARIANT.productName,
    // Linux 的窗口图标不来自 exe（那是 Windows 的做法），要单独给一份 PNG：打包时 files 里带着 resources/icon.png
    icon: process.platform === 'linux' ? path.join(__dirname, '..', 'resources', 'icon.png') : undefined,
    autoHideMenuBar: true,
    // 页面载入前后底色一致，避免从入口切到聊天时闪屏。
    backgroundColor: SPLASH_BG,
    webPreferences: {
      preload: preloadPath,
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      // 关窗收进托盘后页面还要连着 Core、按事件弹通知
      backgroundThrottling: false
    },
    show: false
  })
  mainWindow = win
  // 把能力标记告诉 web（不新增 IPC）：旧壳没有它时 web 会隐藏无法兑现的平台快捷按钮并改为复制后手动粘贴。
  win.webContents.setUserAgent(`${win.webContents.getUserAgent()} ${PLATFORM_SHARE_UA_TOKEN}`)

  // 出处：nanoMuse harness/desktop/src/main.ts createWindow 的 open handler / will-navigate（GPL-3.0-or-later，commit f86708a）
  win.webContents.setWindowOpenHandler(({ url }) => {
    return handleWindowOpen(url, (target) => { void shell.openExternal(target).catch(() => {}) })
  })
  // 主框架只允许包内文档。链接与重定向共用一处判定。
  installNavigationGuard(win.webContents as unknown as Parameters<typeof installNavigationGuard>[0], navigationGuard({
    openExternal: (url) => void shell.openExternal(url),
    special: (url) => {
      if (url === REOPEN_URL) {
        reloadedAt = Date.now()
        void load(FIRST_OPEN_URL)
        return true
      }
      return false
    },
  }))
  installWindowPermissions(win.webContents, hostUrl)

  // 页面进程崩了窗口只剩白板（原因 app 级 render-process-gone 已记进 familiar.log）：先自己重新加载一次；
  // 重新加载后 5 分钟内又崩就不再自动来，停在带「重新打开」的那一页，免得崩了又开、开了又崩
  let reloadedAt = -Infinity
  win.webContents.on('render-process-gone', (_e, d) => {
    if (mainWindow !== win || d.reason === 'clean-exit') return
    if (Date.now() - reloadedAt > CRASH_RELOAD_GAP_MS) {
      reloadedAt = Date.now()
      void load(FIRST_OPEN_URL)
      return
    }
    void win.loadURL(splashUrl({ locale: uiLocale() })).catch(() => {})
  })

  // 包内页面加载后即显示。Core 离线、重试和切换路线都不触发浏览器导航。
  win.webContents.on('did-finish-load', () => {
    if (!isSplashUrl(win.webContents.getURL())) {
      const gpu = readGpuState()
      if (gpu.booting || gpu.count) writeGpuState(gpuAfterHealthyLoad(gpu, Date.now()))
    }
    showOnce()
  })

  // 关窗收进托盘，已绑定的包内首页才能响应设置和旁聊菜单。
  const hasTray = createTray(win, { locale: uiLocale(), hasSession: () => !choosingHost && !!loadSession(localCore) })
  win.webContents.on('did-navigate', () => refreshTrayMenu())
  let shown = false
  // 登录自启带 --hidden 时只进托盘；没有可用托盘则必须显示窗口。
  const showOnce = (): void => {
    if (shown || windowReady || mainWindow !== win || win.isDestroyed()) return
    shown = true
    windowReady = true
    if (!(launchedHidden && hasTray)) win.show()
  }
  const entry = loadEntry()
  const sessionBase = loadSession(localCore)?.base
  const facts = { env: process.env.PAM_WEB_URL, entry, sessionBase, bootstrap: trustedBootstrap(buildInfo.bootstrap, [entry, sessionBase]), installed: localCore.installed }
  const route: Route = resolveStart(facts)
  // 老用户升级自愈：旧磁盘里可能留着脏的 entry.json（比如指向 https://relay.../h/... 的中继 URL）。
  if (route.kind === 'relay') {
    const stored = loadEntry()
    if (stored !== FIRST_OPEN_URL) {
      if (saveEntry(FIRST_OPEN_URL)) logLine(`route: 旧 entry.json（${stored ?? '空'}）不是可加载的网页入口，已改写为 ${FIRST_OPEN_URL}`)
      else logLine('route: entry.json 自愈写不进去（不影响这次加载包内前端）')
    }
  }
  logLine(`route: 启动 ${route.kind} ${route.url}（${route.reason}）`)
  const firstPage = pendingLinkUrl ?? route.url
  pendingLinkUrl = null
  setPendingCoreBase(null)
  void load(firstPage).then(showOnce)
  startBoundCore()
  win.on('close', (e) => {
    if (hasTray && !quitting) {
      e.preventDefault()
      win.hide()
    }
  })

  win.on('blur', () => reminder.left())
  win.on('hide', () => reminder.left())
  win.on('focus', () => void remindUpdate()) // 回到窗口：「稍后」过了一阵、或下好了更新的一版，再问一次
  win.on('session-end', () => logLine('session-end（注销或关机）'))
  win.on('closed', () => {
    logLine('main window closed')
    mainWindow = null
    windowReady = false
    destroyTray()
  })
}

app.on('window-all-closed', () => {
  logLine('window-all-closed')
  if (process.platform !== 'darwin') quitFor('all windows closed')
})

app.on('activate', () => {
  if (BrowserWindow.getAllWindows().length === 0) {
    createWindow()
  }
})
