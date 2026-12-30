// 应用内更新：先问当前入口的 Core /v1/app/manifest?platform=<windows|linux|linux-deb>&channel=<zh|en>（发版流程每次写的 windows-zh / windows-en、linux-zh / linux-en、linux-deb-zh / linux-deb-en），
// 没有入口（分流页）、入口是本机核、入口不发安装包（404）或连不上时，问公开下载站（DOWNLOAD_SITES，下载页读的同一份 manifest）；
// 下载站只取 manifest 和安装包，不登录、不当入口（安装包不写服务器入口，入口由发版流程决定，不在安装包里）。
// 包的地址可以是入口下的相对路径、也可以是绝对 https:// 直链（R2 / 对象存储的 OTA 包，BUG-28）；http:// 明文不收。
// 这一包跑在哪个平台就只认那个平台的包：Windows 认 .exe，AppImage 认 .AppImage（就地原子替换），.deb 认 .deb（交给系统安装器）。
// PAM_UPDATE_SITES=off（familiar.env，治理版 / 自建者自己关）：一个地方都不问，状态是 off。
// build 比自己大就把安装包下到 userData/updates、核对大小和 sha256（清单没写 sha256 当作没有更新）、再核签名（verify），就绪后推给页面（web lib/bridge.ts 的 update.get / pamNative.setUpdate / update.check）；
// 什么时候查：启动后 1 分钟、之后每 30 分钟，以及页面连上 Core 时（update.connected，含发版重启 Core 后的重连；auto，1 分钟内只查一次）。
// 已下好的一版在更新的一版下好、核过之前一直保留、照样能装；「一个地方都不问」（配置关掉 / 没有可问的站点）也不作废它。
// 下好后的提醒（前台问、后台发系统通知、「稍后」）在 update-remind.ts。
// 问本机核（回环 + 本机核端口）的那几条请求带 X-Pam-Local（B1 / 跨路契约第 1 条）：W01 之后回环也要口令，不带一律 401；
// 头由 main.ts 按地址注入（只在目标是本机核时才给值，别的入口绝不带 —— 与 macOS Updater.swift 的 LocalAuth.apply 同口径）。
// 用户点了 update.install 才静默安装（NSIS /S --force-run 装完自己再打开）并退出。不依赖 Electron（fetch / 启动安装包由调用方注入），测试直接调。
// 静默安装看不到结果：安装程序真起来了才退出，起不来当场报 launch_failed；退出前记下要装哪一版（<dir>.pending.json），
// 下次启动 takePending 核对 build，没变就报 not_applied。两种都撤掉就绪的包，这次运行里自动检查不再重下这一版，用户点重试（check retry）才再来。
// 「没有更新服务」是第三种结论，既不是「已是最新」也不是「检查失败」（settings-structure §6.3）：本机 build 读不到报 off+dev_build，
// 一个能问的地方都没有（没有入口也不发公开站点）报 off+no_channel，配置把更新关掉报 off+disabled，
// 入口的 Core 明确回 404 + error.code = no_update_service 时按它给的 reason 报 off。
import { VARIANT } from './variant'
import { createHash } from 'node:crypto'
import { chmodSync, copyFileSync, createReadStream, createWriteStream, existsSync, mkdirSync, readdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from 'node:fs'
import * as path from 'node:path'
import { entryUrl, isRelayUrl } from './entry'
import { DEFAULT_SITE, MIRROR_SITE } from './familiar-env'

/** mirror：国内下载口 / 对象存储上同一个包（中文渠道才有），先试它，不通或校验不过再从 url 下 */
export interface Manifest { version: string; build: number; url: string; sha256: string; size: number; notes?: string; mirror?: string }
/** install_failed：下好的新版没装上，reason 见 web lib/bridge.ts UpdateStatus；
 *  off：这条路上根本没有更新服务（reason：dev_build 自编译或 build 读不到 / no_channel 没有任何可问的地方 /
 *  disabled 配置把更新关掉了 / Core 的 no_update_service 给的原因码）—— 不能说成「已是最新」，也不能说成「检查失败」 */
export interface UpdateStatus { state: 'idle' | 'checking' | 'latest' | 'downloading' | 'ready' | 'failed' | 'off' | 'install_failed'; version?: string; reason?: string }
export interface ReadyUpdate { version: string; build: number; file: string }

/** 公开下载站（同 web lib/noServer.ts DOWNLOAD_URL），按顺序试。
 *  两项都只是「没写 familiar.env 时的默认值」：条目本身在 familiar-env.ts（DEFAULT_SITE / MIRROR_SITE，与配置表
 *  core/src/pam/data/config_table.json 的 PAM_UPDATE_SITES 默认值逐字对账）。这里不再钉一份字面量 ——
 *  备用站换线路时只改配置表那一处，更新器跟着走（BUG-28：以前这里硬写了一个 IP 形式的域名）。
 *  用户 / 治理版在 PAM_UPDATE_SITES 里写了就只用写的那几条（写成 off = 不查更新）。 */
export const DOWNLOAD_SITES = [`${DEFAULT_SITE}/`, `${MIRROR_SITE}/`]

/** 更新通道关掉（familiar.env 写成 PAM_UPDATE_SITES=off，治理版与自建者自己关）：一个地方都不问，页面显示「不检查更新」 */
export const UPDATE_OFF = 'off'
export const updateOff = (v: unknown): boolean => typeof v === 'string' && v.trim().toLowerCase() === UPDATE_OFF

/** Core 的 /v1/app/manifest 说「这个安装没有更新服务」时用的错误码（core/src/pam/entry/release_http.py 的 h_app_manifest）：
 *  404 + {"error":{"code":no_update_service,"reason":"dev_build|no_channel|disabled"}}。端上据此把 404 分成两种：
 *  没发布本渠道（换个地方问），和这条路上压根没有更新服务（结论就定在 off，不是 unreachable） */
export const NO_UPDATE_SERVICE = 'no_update_service'

/** 壳跑在哪个平台的更新通道上：manifest 的 platform 取值和能装的包后缀都按它分开（Windows / AppImage / deb 各认各的） */
export type UpdatePlatform = 'win32' | 'linux' | 'linux-deb'
/** Linux 从 AppImage 跑（process.env.APPIMAGE 有值）问 linux 通道；否则是按 .deb 装的，问 linux-deb 通道 */
export const updatePlatform = (platform: unknown, appImage?: string): UpdatePlatform =>
  (platform !== 'linux' ? 'win32' : appImage ? 'linux' : 'linux-deb')

/** OTA 传输策略（对齐 Mac UpdatePolicy.transportAllowed）：只认 https，以及回环 / 局域网 / tailscale 的 http。
 *  公网明文 http 一律拒绝：中途谁都能把安装包换掉，而清单里的 sha256 也是同一份明文里拿的。 */
export function isLocalOrLanHost(raw: string): boolean {
  const host = String(raw || '').toLowerCase().replace(/^\[|\]$/g, '')
  if (!host) return false
  if (host === 'localhost' || host === '::1' || host.endsWith('.local') || host.endsWith('.lan')) return true
  const p = host.split('.')
  if (p.length === 4 && p.every((x) => /^\d+$/.test(x))) {
    const a = Number(p[0]), b = Number(p[1]), c = Number(p[2]), d = Number(p[3])
    if (a > 255 || b > 255 || c > 255 || d > 255) return false
    if (a === 127 || a === 10) return true
    if (a === 172 && b >= 16 && b < 32) return true
    if (a === 192 && b === 168) return true
    if (a === 169 && b === 254) return true
    if (a === 100 && b >= 64 && b < 128) return true
    return false
  }
  if (host.includes(':')) return host.startsWith('fc') || host.startsWith('fd') || host.startsWith('fe80')
  return false
}

export function transportAllowed(raw: string): boolean {
  try {
    const u = new URL(String(raw || '').trim())
    if (u.username || u.password) return false
    const scheme = u.protocol.toLowerCase()
    if (scheme === 'https:') return !!u.hostname
    if (scheme !== 'http:') return false
    return isLocalOrLanHost(u.hostname)
  } catch {
    return false
  }
}

export const updateTransportAllowed = transportAllowed
/** 各平台能装的包：Windows 是 NSIS 安装包；AppImage 只认 .AppImage，deb 安装只认 .deb */
export const PACKAGE_SUFFIXES: Record<UpdatePlatform, readonly string[]> = {
  win32: ['.exe'], linux: ['.AppImage'], 'linux-deb': ['.deb'],
}
/** 契约里 platform= 的取值（Core 的 dist/ota-manifest.json 键也是 windows-zh / linux-zh / linux-deb-zh） */
const channelOf = (p: UpdatePlatform): string => (p === 'win32' ? 'windows' : p)

const pathOf = (url: string): string => {
  try { return url.startsWith('/') ? url.split(/[?#]/)[0] : new URL(url).pathname } catch { return '' }
}
/** 文件名要以这一档平台的包后缀结尾（大小写不敏感：AppImage 是驼峰） */
const fileOk = (url: string, platform: UpdatePlatform): boolean => {
  const p = pathOf(url).toLowerCase()
  return !!p && PACKAGE_SUFFIXES[platform].some((s) => p.endsWith(s.toLowerCase()))
}

/** 这个地址能不能当安装包下：入口下的相对路径（/v1/app/<file>）或受信任的绝对 http(s) 直链。
 *  相对路径继承入口的传输策略（传了 base 时校验）；公网明文 http:// 不收。 */
export function downloadable(url: unknown, platform: UpdatePlatform = 'win32', base?: string): boolean {
  if (typeof url !== 'string' || !url) return false
  if (url.startsWith('/')) return fileOk(url, platform) && (base === undefined || transportAllowed(base))
  return /^https?:\/\//i.test(url) && transportAllowed(url) && fileOk(url, platform)
}

const MODELSCOPE_RAW_PREFIX_RE = /^https:\/\/(?:www\.)?modelscope\.cn\/api\/v1\/datasets\/(?!\.\.?(?:\/|$))[\w.-]+\/(?!\.\.?(?:\/|$))[\w.-]+\/repo\?/
const MODELSCOPE_DATASET_RE = /^https:\/\/(?:www\.)?modelscope\.cn\/api\/v1\/datasets\/(?!\.\.?(?:\/|$))[\w.-]+\/(?!\.\.?(?:\/|$))[\w.-]+\/repo$/
const RAW_EXPLICIT_PORT_RE = /^https:\/\/[^/?#]+:\d*(?:[/?#]|$)/i
const CN_FILE_ALIASES: Record<string, readonly string[]> = {
  'windows-zh.exe': ['windows-zh.exe', 'familiar-windows-zh.exe'],
}

/** mirror 的合法形状：国内下载口的内容寻址地址（http(s)://<源站>/v1/app/i/<sha16>/<file>）、
 *  HTTPS 302 跳转/对象存储直链（路径以安装包后缀结尾），或魔搭数据集 API HTTPS 直链（FilePath 以安装包后缀结尾、不含 auth_key 与 ..）。
 *  不带用户信息、非内容寻址的明文 http 地址一律不收 —— 它绕过了清单的来源校验。 */
export function mirrorLink(url: unknown, platform: UpdatePlatform = 'win32', expectedFile?: string): boolean {
  if (typeof url !== 'string' || !url || !/^[\x21-\x7e]+$/.test(url) || url.includes('\\')) return false
  let u: URL
  try { u = new URL(url) } catch { return false }
  if (u.username || u.password) return false
  if (u.protocol === 'https:') {
    const host = u.hostname.toLowerCase().replace(/\.+$/, '')
    if (host === 'modelscope.cn' || host === 'www.modelscope.cn') {
      if (RAW_EXPLICIT_PORT_RE.test(url) || u.port || u.hash || url.includes('/file/master/') || !MODELSCOPE_RAW_PREFIX_RE.test(url)) return false
      if (!MODELSCOPE_DATASET_RE.test(`${u.origin}${u.pathname}`)) return false
      for (const k of u.searchParams.keys()) if (k.toLowerCase() === 'auth_key') return false
      const fps = u.searchParams.getAll('FilePath')
      if (fps.length !== 1 || !fps[0] || fps[0].includes('..') || fps[0].includes('\\')) return false
      const fname = fps[0].split('/').pop() || ''
      if (!expectedFile) return fileOk(`/${fps[0]}`, platform)
      const allowed = CN_FILE_ALIASES[expectedFile] ?? [expectedFile]
      return allowed.includes(fname)
    }
    const baseName = u.pathname.split('/').pop() || ''
    return fileOk(u.pathname, platform) && (!expectedFile || baseName === expectedFile)
  }
  if (u.protocol !== 'http:') return false
  const baseName = u.pathname.split('/').pop() || ''
  return /^\/v1\/app\/i\/[0-9a-f]{16}\/[A-Za-z0-9._-]+$/.test(u.pathname) && fileOk(u.pathname, platform) && (!expectedFile || baseName === expectedFile)
}

/** 依次查更新的地方：当前入口（本机核不发安装包，跳过），再是公开下载站 */
export function updateBases(entry: string | null | undefined, solo: string, sites: readonly string[] = DOWNLOAD_SITES): string[] {
  // 站点写成 off（PAM_UPDATE_SITES=off）：一个地方都不查，连当前入口也不问，原样把 off 交给 Updater
  if (sites.length && sites.every(updateOff)) return [UPDATE_OFF]
  const e = entryUrl(entry)
  // 中继入口不是可问更新服务的入口（中继只转 Noise WS，不提供 /v1/app/manifest）：直接过滤，只问公开下载站
  const out = e && e !== entryUrl(solo) && !isRelayUrl(e) && transportAllowed(e) ? [e] : []
  for (const s of sites.map(entryUrl)) if (s && !isRelayUrl(s) && transportAllowed(s) && !out.includes(s)) out.push(s)
  return out
}

/** 入口地址 → 它的 manifest 地址；入口不是 http(s)（分流页）或者是中继入口（只转 Noise WS，不提供 /v1/app/manifest）返回 null */
export function manifestUrl(base: string, locale: string, platform: UpdatePlatform = 'win32'): string | null {
  const b = entryUrl(base)
  if (!b || isRelayUrl(b) || !transportAllowed(b)) return null
  return `${b}v1/app/manifest?platform=${channelOf(platform)}&channel=${locale}`
}

/** manifest 里的 url（Core 回 /v1/app/<file>）相对入口解析 */
export function packageUrl(base: string, url: string): string | null {
  const b = entryUrl(base)
  if (!b || typeof url !== 'string' || !url) return null
  if (!transportAllowed(b)) return null
  if (/^https?:\/\//i.test(url)) return transportAllowed(url) ? url : null
  return b + url.replace(/^\/+/, '')
}

/** 能用、且比当前 build 新的 manifest 才返回 */
export function newerManifest(raw: unknown, currentBuild: number, platform: UpdatePlatform = 'win32', base?: string): Manifest | null {
  if (!raw || typeof raw !== 'object') return null
  const m = raw as Record<string, unknown>
  const build = Number(m.build), size = Number(m.size)
  if (!Number.isInteger(build) || build <= currentBuild || currentBuild <= 0) return null
  const url = m.url
  if (typeof url !== 'string' || !downloadable(url, platform, base)) return null
  if (typeof m.sha256 !== 'string' || !/^[0-9a-f]{64}$/i.test(m.sha256)) return null
  if (!Number.isInteger(size) || size <= 0) return null
  const out: Manifest = { version: String(m.version ?? '').split('+')[0], build, url, sha256: m.sha256.toLowerCase(), size, notes: typeof m.notes === 'string' ? m.notes : '' }
  const expectedFile = pathOf(url).split('/').pop() || undefined
  if (mirrorLink(m.mirror, platform, expectedFile)) out.mirror = String(m.mirror)
  return out
}

/** 下好的包在更新目录里的名字：Windows `Familiar-Setup-<build>.exe`（main.ts 靠这个前缀认自己的安装程序），
 *  Linux `Familiar-<build>.AppImage` / `Familiar-<build>.deb` */
export function packageFile(m: Pick<Manifest, 'url' | 'build'>, platform: UpdatePlatform = 'win32'): string {
  const name = pathOf(m.url).split('/').pop() ?? ''
  const ext = PACKAGE_SUFFIXES[platform].find((s) => name.toLowerCase().endsWith(s.toLowerCase())) ?? PACKAGE_SUFFIXES[platform][0]
  return platform === 'win32' ? `Familiar-Setup-${m.build}${ext}` : `Familiar-${m.build}${ext}`
}

export type UpdateNext = 'no_version' | 'unreachable' | 'latest' | 'ready' | 'download'
/** 更新判定（契约 OTA「更新判定」，三端同一条规则，用例 proto/vectors/ota-decide.json）：
 *  manifestBuild = null 是清单读不到；readyBuild = null 是手上没有下好的包；currentBuild ≤ 0 是本机 build 读不到（不升级）。
 *  清单读得到时它是唯一真相：手上的包只有正好是清单这一版、或比清单旧（新的核过之前先留着）才保留。 */
export function decideUpdate(manifestBuild: number | null, currentBuild: number, readyBuild: number | null): { next: UpdateNext; keepReady: boolean } {
  if (currentBuild <= 0) return { next: 'no_version', keepReady: true }
  if (manifestBuild === null) return { next: readyBuild !== null ? 'ready' : 'unreachable', keepReady: true }
  if (manifestBuild <= currentBuild) return { next: 'latest', keepReady: false }
  if (readyBuild === manifestBuild) return { next: 'ready', keepReady: true }
  return { next: 'download', keepReady: readyBuild === null || readyBuild < manifestBuild }
}

type Fetch = (url: string, init?: { signal?: AbortSignal; headers?: Record<string, string> }) => Promise<Response>
/** 起安装程序（main.ts 用 child_process.spawn）：'spawn' = 真起来了，'error' = 起不来 */
export type Launch = (file: string, args: string[]) => { pid?: number; once(ev: 'spawn' | 'error', f: (...a: unknown[]) => void): unknown; unref?(): void }

export class Updater {
  status: UpdateStatus = { state: 'idle' }
  ready: ReadyUpdate | null = null
  /** 装不上的那一版（只记这次运行） */
  failed: { build: number; version: string; reason: string } | null = null
  /** 上一次交出去的安装程序（takePending 读出）：pid、什么时候起的 */
  lastInstaller: { pid: number; at: number } | null = null
  private running: Promise<UpdateStatus> | null = null
  private get pendingFile() { return `${this.o.dir}.pending.json` }

  constructor(private readonly o: {
    dir: string
    build: number
    locale: string
    fetch: Fetch
    /** 这一包跑在哪个平台的更新通道上（Linux 包下 .deb / .AppImage，Windows 包下 .exe）；不传按 Windows */
    platform?: UpdatePlatform
    onChange?: (status: UpdateStatus, ready: ReadyUpdate | null) => void
    /** 这条地址要不要带本机回环口令（B1 / 跨路契约第 1 条）：main.ts 注入，只有目标是本机核（回环 + 本机核端口）
     *  才给 X-Pam-Local（值取 <数据目录>/core.json 的 token）。**别的入口一律空**——口令是这台机器这次 Core 进程的，
     *  跟着请求跑到中继 / 公网就是泄漏。与 macOS Updater.swift 的 LocalAuth.apply 同一口径。 */
    localHeaders?: (url: string) => Record<string, string>
    /** 核过 sha256 之后、就绪之前再核一道（Windows 上是 Authenticode，src/signature.ts）：返回拒收原因，null = 通过 */
    verify?: (file: string) => Promise<string | null>
  }) {}

  private get platform(): UpdatePlatform { return this.o.platform ?? 'win32' }

  /** 一条请求要带的头：本机核那一份带 X-Pam-Local（W01 之后回环也要口令，不带就 401），其余入口空 */
  private headersFor(url: string): Record<string, string> {
    try { return this.o.localHeaders?.(url) ?? {} } catch { return {} }
  }

  /** 手上已下好、文件还在的那一版（侧栏标记、关于页的安装按钮、提醒都挂在它上面）；没有、文件被删掉是 null。
   *  「配置关掉」「一个能问的地方都没有」说的是这一轮问不出东西，不等于手上这一版作废 —— 这个判定只写在这里一份。 */
  private get held(): ReadyUpdate | null { return this.ready && existsSync(this.ready.file) ? this.ready : null }

  private set(status: UpdateStatus): UpdateStatus {
    this.status = status
    this.o.onChange?.(status, this.ready)
    return status
  }

  /** 自动检查和手动检查共用；正在查就等同一次。retry = 用户点的，没装上的那一版也重新来；
   *  auto = 页面连上 Core（含发版重启后的重连，update.connected）触发的：AUTO_GAP_MS 内只查一次、不显示「正在检查」，
   *  连不上（unreachable）不改状态；问不到能问的地方 / 配置关掉（no_channel / disabled）照旧落结论，不因为它是后台触发的就停在「检查更新」 */
  check(bases: string | string[], retry = false, auto = false, now = Date.now()): Promise<UpdateStatus> {
    if (retry) this.failed = null
    const list = typeof bases === 'string' ? [bases] : bases
    // 这一包不查更新（PAM_UPDATE_SITES=off）：一个地方都不问，页面按 off+disabled 显示「自动更新已关闭」，不弹「连不上」。
    // 这里的 disabled 是「配置关掉的」，和 run() 里「没有可问的地方」的 no_channel 不是一回事，不能混。
    // 但「不问」不等于手上那版作废：已经下好、核过的包照样能装（否则关于页说「自动更新已关闭」而托盘还挂着「重启更新到 x」）。
    // auto 走这条路也照样落这个结论：治理档 / 分流页首屏就该说「关闭」，不能因为它是后台触发就一直停在「检查更新」（口径有意为之，用例钉住）。
    if (list.length && list.every(updateOff)) {
      const held = this.held
      return Promise.resolve(held ? this.set({ state: 'ready', version: held.version }) : this.set({ state: 'off', reason: 'disabled' }))
    }
    if (auto && !this.running) {
      if (autoThrottled(now, this.lastAuto)) return Promise.resolve(this.status)
      this.lastAuto = now
    }
    this.running ??= this.run(list, auto).finally(() => { this.running = null })
    return this.running
  }
  private lastAuto = -Infinity

  /** 装上了（Linux 就地换掉 AppImage、或用户用系统安装器装完）：清掉下好的包，状态回「已是最新」，
   *  侧栏标记和关于页的安装按钮跟着消失 */
  installed(version?: string): UpdateStatus {
    const v = version ?? this.ready?.version
    this.ready = null
    this.failed = null
    this.clearDownloads()
    return this.set(v ? { state: 'latest', version: v } : { state: 'latest' })
  }

  /** 启动下好的安装包：安装程序真起来了才记下待装的版本和安装程序的 pid、回 true（调用方随后退出）；起不来撤掉就绪的包，报 launch_failed、回 false。
   *  busy：已有 Familiar 安装程序在跑（它占着安装程序的互斥量，新起的会直接退出，Familiar 却已经退了）：不起、报 installer_busy */
  async install(launch: Launch, busy?: () => Promise<boolean>): Promise<boolean> {
    const r = this.ready
    if (!r || !existsSync(r.file)) return false
    if (await busy?.().catch(() => false)) { this.installFailed('installer_busy'); return false }
    return new Promise((res) => {
      const fail = (err: unknown) => { console.error('Update installer failed to start:', err); this.installFailed('launch_failed'); res(false) }
      try {
        const child = launch(r.file, INSTALL_ARGS)
        child.once('error', fail)
        child.once('spawn', () => {
          try { writeFileSync(this.pendingFile, JSON.stringify({ build: r.build, version: r.version, pid: child.pid, at: Date.now() })) } catch { /* 记不下只是下次启动不核对 */ }
          child.unref?.()
          res(true)
        })
      } catch (err) { fail(err) }
    })
  }

  /** 没装上：撤掉就绪的包（侧栏标记、关于页的安装按钮跟着没了），这次运行里自动检查不再重下这一版 */
  installFailed(reason: string): UpdateStatus {
    const r = this.ready
    this.ready = null
    if (r) { rmSync(r.file, { force: true }); this.failed = { build: r.build, version: r.version, reason } }
    return this.set({ state: 'install_failed', version: r?.version, reason })
  }

  /** 启动时调（页面加载前）：上次交给安装程序的那版没装上（自己的 build 还比它小）就报 not_applied；装上了、没记过返回 null。记录读完就删。
   *  上次的安装程序记在 lastInstaller（调用方超时后结束它）；装上了就删掉下好的安装包（安装程序拉起新版时往往还没退出、删不掉，查到已是最新时再删） */
  takePending(): UpdateStatus | null {
    let p: { build?: unknown; version?: unknown; pid?: unknown; at?: unknown } | null = null
    try { p = JSON.parse(readFileSync(this.pendingFile, 'utf8')) } catch { /* 没记过 */ }
    rmSync(this.pendingFile, { force: true })
    const pid = Number(p?.pid), at = Number(p?.at)
    this.lastInstaller = Number.isInteger(pid) && pid > 0 && Number.isFinite(at) ? { pid, at } : null
    const build = Number(p?.build)
    if (!Number.isInteger(build)) return null
    if (build <= this.o.build) {
      this.clearDownloads()
      return null
    }
    const version = String(p?.version ?? '')
    this.failed = { build, version, reason: 'not_applied' }
    return this.set({ state: 'install_failed', version, reason: 'not_applied' })
  }

  /** 按顺序问每个地方的 manifest：第一个答得上来的说了算；404（不发本渠道的安装包）或连不上就问下一个。
   *  三态结论：问到清单 → latest / ready / downloading 等；问不到 → failed（真连不上）；这条路上没有更新服务 → off+reason */
  private async run(bases: string[], auto = false): Promise<UpdateStatus> {
    // 本机 build 读不到（自编译 / 开发目录）：不升级，也不能说成「已是最新」（settings-structure §6.3）
    // 这一路不用看手上的包：build <= 0 时 newerManifest 恒为 null，ready 根本不会被建出来
    if (decideUpdate(null, this.o.build, null).next === 'no_version') return this.set({ state: 'off', reason: 'dev_build' })
    // 手上已下好、文件还在的那一版：这一轮问不出来（配置关掉 / 没有可问的站点 / 连不上）都不作废它
    const held = this.held
    const sources = bases
      .map((base) => ({ base, url: manifestUrl(base, this.o.locale, this.platform) }))
      .filter((s): s is { base: string; url: string } => !!s.url)
    // 一个能问的地方都没有（没有入口、也没配公开站点、条目也不是 http(s)）：没有更新服务，不是「检查失败」。
    // 但「配置关掉 / 没有可问的站点」不等于「手上那版作废」：包已经下好、核过了，照样能装（不然关于页说「不提供自动更新」、
    // 托盘却还挂着「重启更新到 x」，提醒又被 remindsUpdate(off) 压掉，两处界面自相矛盾）。
    // auto 走这条路也照样落结论：治理档（VARIANT.publicUpdate === false）与分流页首屏就该这么说，不能因为它是后台触发就停在「检查更新」
    if (!sources.length) return held ? this.set({ state: 'ready', version: held.version }) : this.set({ state: 'off', reason: 'no_channel' })
    let unreachable = false
    /** 有地方明说「这个安装没有更新服务」时给的原因码（no_update_service）；所有候选都问完还没清单才用它 */
    let offReason: string | null = null
    for (const { base, url } of sources) {
      if (!auto) this.set({ state: 'checking' })
      try {
        const r = await this.o.fetch(url, { signal: AbortSignal.timeout(20_000), headers: this.headersFor(url) })
        if (r.status === 404) {
          // 404 有两种：这个站点没发布本渠道（照旧问下一个、最终落 failed），或这条路上根本没有更新服务（记下原因码）。
          // 正文读不出来（被中间设备撕掉 / 读超时）只是「这一路没答上来」：不能算成 no_update_service，也不能无声无息地
          // 混进下面那句「连不上」里 —— 留一条带 url 的 warn，结论仍按问不到（最终 failed）走
          unreachable = true
          try {
            const off = await noServiceReason(r)
            if (off) offReason = off // 多个地方各说各的：以最后一个收到的为准
          } catch (err) { console.warn('Update manifest 404 body unreadable:', url, err) }
          continue
        }
        if (r.ok) return await this.found(base, newerManifest(await r.json(), this.o.build, this.platform, base))
      } catch (err) { console.warn('Update manifest unreachable:', url, err) /* 连不上 / 正文不是 JSON：这一路没答上来，换下一个 */ }
      unreachable = true
    }
    // 手上已下好的包照样能装：比「没有服务」优先，用户不该因为换了个网络就丢掉能装的版本
    if (unreachable && held) return this.set({ state: 'ready', version: held.version })
    // 后台那一次（auto）没连上 / 只问到纯 404：关于页照旧。这一行必须留在 offReason 之前 —— 挪到后面
    // 每次页面连上 Core 都会把「已是最新」改写成 off（no_update_service 的原因码）。顺序由 test/update-decide 钉住
    if (auto && unreachable) return this.status
    if (offReason) return this.set({ state: 'off', reason: offReason })
    return this.set({ state: unreachable ? 'failed' : 'latest' })
  }

  /** m = null：清单读到了但没有比本机新、能用的一版（撤回、或没写 sha256），按「清单就是本机这一版」判 */
  private async found(base: string, m: Manifest | null): Promise<UpdateStatus> {
    const held = this.held
    const d = decideUpdate(m ? m.build : this.o.build, this.o.build, held ? held.build : null)
    if (!d.keepReady && this.ready) { rmSync(this.ready.file, { force: true }); this.ready = null }
    if (d.next === 'latest' || !m) { this.clearDownloads(); return this.set({ state: 'latest' }) }
    if (this.failed?.build === m.build) return this.set({ state: 'install_failed', version: m.version, reason: this.failed.reason })
    if (d.next === 'ready') return this.set({ state: 'ready', version: m.version })
    const src = packageUrl(base, m.url)
    if (!src) return this.set({ state: 'failed' })
    // 手上已有下好的旧一版：它照样能装（侧栏标记、关于页按钮、提醒都还在），新的下好并核过才替换（docs/design/ota-sync.md §5）
    const old = this.held
    if (!old) this.set({ state: 'downloading', version: m.version })
    for (const s of m.mirror ? [m.mirror, src] : [src]) {
      try {
        const file = await this.download(s, m, old?.file)
        if (old && old.file !== file) rmSync(old.file, { force: true })
        this.ready = { version: m.version, build: m.build, file }
        return this.set({ state: 'ready', version: m.version })
      } catch (err) {
        console.error('Update download failed:', err)
      }
    }
    if (old) return this.set({ state: 'ready', version: old.version })
    return this.set({ state: 'failed', version: m.version })
  }

  /** 删掉下载目录里的旧安装包（上一次没装的、下了一半的、已经装上的），只留 keep */
  private clearDownloads(...keep: (string | undefined)[]): void {
    try { for (const f of readdirSync(this.o.dir)) if (!keep.includes(path.join(this.o.dir, f))) rmSync(path.join(this.o.dir, f), { force: true }) } catch { /* 没有或被占着 */ }
  }

  /** also：手上已下好、还能装的旧一版，新的下好之前不删 */
  private async download(src: string, m: Manifest, also?: string): Promise<string> {
    if (!transportAllowed(src) && !mirrorLink(src, this.platform)) {
      throw new Error(`拒绝从未受信任的更新源下载：${src}`)
    }
    mkdirSync(this.o.dir, { recursive: true })
    const file = path.join(this.o.dir, packageFile(m, this.platform))
    this.clearDownloads(file, also)
    if (existsSync(file) && statSync(file).size === m.size && (await sha256File(file)) === m.sha256) return this.checked(file)
    const part = `${file}.part`
    // 安装包在本机核自己的包目录下（回环入口）时同样要带本机口令：与 macOS 从本机核下包那一趟一致
    const r = await this.o.fetch(src, { signal: AbortSignal.timeout(30 * 60_000), headers: this.headersFor(src) })
    if (!r.ok || !r.body) throw new Error(`下载 ${src} 失败：HTTP ${r.status}`)
    const hash = createHash('sha256')
    const out = createWriteStream(part)
    let got = 0
    try {
      const reader = r.body.getReader()
      for (;;) {
        const { done, value } = await reader.read()
        if (done) break
        got += value.byteLength
        hash.update(value)
        if (!out.write(value)) await new Promise<void>((res) => out.once('drain', () => res()))
      }
    } finally {
      await new Promise<void>((res) => out.end(() => res()))
    }
    const digest = hash.digest('hex')
    if (got !== m.size || digest !== m.sha256) {
      rmSync(part, { force: true })
      throw new Error(`安装包校验失败：${got} 字节 / sha256 ${digest}，应为 ${m.size} / ${m.sha256}`)
    }
    renameSync(part, file)
    return this.checked(file)
  }

  private async checked(file: string): Promise<string> {
    const why = await this.o.verify?.(file)
    if (why) {
      rmSync(file, { force: true })
      throw new Error(why)
    }
    return file
  }
}

async function sha256File(file: string): Promise<string> {
  const h = createHash('sha256')
  for await (const chunk of createReadStream(file)) h.update(chunk as Buffer)
  return h.digest('hex')
}

/** 这个 404 的正文是不是「这个安装没有更新服务」（Core 的 h_app_manifest 这么回时带 error.code = no_update_service + reason）。
 *  是就返回原因码（Core 没给 reason 就用 no_channel），不是返回 null。
 *  正文读不出来照旧往上抛（这一路就是没答上来；run() 单独接住并留一条带 url 的 warn，结论按问不到走，不算 no_update_service）；
 *  只有「不是 JSON」在这里吞掉：
 *  404 的正文可能是任何东西（错误页、中间设备），那只是「不是这个码」，不能因此把整个 404 分支放过去。 */
export async function noServiceReason(r: Pick<Response, 'text'>): Promise<string | null> {
  const text = await r.text()
  if (!text) return null
  let body: unknown
  try { body = JSON.parse(text) } catch { return null }
  const err = (body as { error?: { code?: unknown; reason?: unknown } } | null)?.error
  if (err?.code !== NO_UPDATE_SERVICE) return null
  return typeof err.reason === 'string' && err.reason ? err.reason : 'no_channel'
}

/** 自动检查（update.connected）的最短间隔：同一次重连页面和隧道可能连着报几次 */
export const AUTO_GAP_MS = 60_000
export const autoThrottled = (now: number, last: number): boolean => now - last >= 0 && now - last < AUTO_GAP_MS

/** 静默升级的安装参数：NSIS 安装包 /S 不弹界面、装回原来的目录，--updated / --force-run 装完重新打开 Familiar */
export const INSTALL_ARGS = ['--updated', '/S', '--force-run']

/** Linux 装新版的两条路：AppImage 就地原子替换（'replaced'，调用方随后重启自己），
 *  .deb（以及不是 AppImage 运行时的 AppImage 包）交给系统安装器（'opened'，用户点「安装」，Familiar 不退）。
 *  替换与打开都从参数进来（main.ts 给 copyFileSync+rename / shell.openPath），所以这里能直接测。 */
export type LinuxInstall = 'replaced' | 'opened' | 'failed'
export function installLinuxPackage(file: string, o: {
  /** 正在运行的那个 AppImage（Electron 给的 process.env.APPIMAGE）；不是 AppImage 运行时是空 */
  appImage?: string
  replace?: (from: string, to: string) => void
  open?: (file: string) => unknown | Promise<unknown>
}): LinuxInstall | Promise<LinuxInstall> {
  if (/\.AppImage$/i.test(file) && o.appImage) {
    (o.replace ?? replaceFileAtomic)(file, o.appImage)
    return 'replaced'
  }
  if (!o.open) return 'failed'
  try {
    const result = o.open(file)
    const finish = (value: unknown): LinuxInstall => (typeof value === 'string' && value.trim() ? 'failed' : 'opened')
    if (result && typeof (result as Promise<unknown>).then === 'function') {
      return (result as Promise<unknown>).then(finish, () => 'failed')
    }
    return finish(result)
  } catch {
    return 'failed'
  }
}

/** 原子替换：同目录写完再 rename 覆盖目标（同一文件系统上 rename 是原子的）。
 *  正在运行的旧 AppImage 带着自己的 inode 继续跑，下次打开就是新版；中途断电也不会留下半个可执行文件。 */
export function replaceFileAtomic(from: string, to: string): void {
  const tmp = `${to}.new`
  copyFileSync(from, tmp)
  renameSync(tmp, to)
  chmodSync(to, 0o755)
}

/** 安装程序的互斥量名 = package.json build.nsis.guid（electron-builder 的 APP_GUID，也是卸载项的键名） */
export const INSTALLER_GUID = VARIANT.nsisGuid
/** 静默安装正常半分钟内装完退出；交出去这么久还在的安装程序算卡住，下次启动时结束它 */
export const INSTALLER_TIMEOUT_MS = 5 * 60_000

/** 有没有 Familiar 安装程序在跑：PowerShell 能打开它的互斥量就是有，输出 busy */
export const installerBusyCommand = (): [string, string[]] => ['powershell.exe',
  ['-NoProfile', '-NonInteractive', '-Command', `$m=$null; if ([Threading.Mutex]::TryOpenExisting('${INSTALLER_GUID}', [ref]$m)) { 'busy' }`]]

/** tasklist /FI "PID eq <pid>" /FO CSV /NH 的输出是不是自动更新下的安装程序（updates 里的 Familiar-Setup-<build>.exe）：pid 被别的程序复用了就不动 */
export const isUpdateInstaller = (tasklistCsv: string): boolean => /^"Familiar-Setup-\d+\.exe"/im.test(tasklistCsv.trim())
