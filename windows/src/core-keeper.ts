// 本机核看护：同 macOS launchd 的 RunAtLoad + KeepAlive（macos/scripts/install_core.py）。Familiar.exe 以 Node 模式（ELECTRON_RUN_AS_NODE=1）跑这个文件，
// 登录后由 HKCU Run 拉起（boot.ts --core-keeper 转一手：Run 值带不了环境变量），Familiar 用本机核时也会确保它在跑。
// 每 10 秒看一次：本机核没在服务、pid 文件里也没有在启动的进程，就重新起（local-core.ts start），两次至少隔 10 秒（同 launchd ThrottleInterval）。
// Familiar 退出、更新时 Core 不停；Core 计划内重启自己起接班进程（PAM_SELF_RESTART），接班进程的 pid 写回 pid 文件，这里看到它活着就不插手。
// 更新：安装程序结束旧看护、装完再起新看护（build/installer.nsh）；新看护看到在跑的 Core 是别的 build 起的（core-build），停掉用新代码重起一次。
// 覆盖安装的停核：壳在起安装程序之前先经占位喊 halt（haltKeeper → runKeeper 的 KEEPER_HALT），看护把核停掉才退。
// 只结束看护不停核是不够的：安装程序整棵替换 resources\Core，而核的 PYTHONPATH 就指着这棵树（local-core.ts coreEnv）。
// 同一用户只留一个（命名管道占位）；本机核卸掉（config 没了）就退出。日志：%APPDATA%\Familiar\logs\core-keeper.log。不依赖 Electron，测试直接调。
// Linux：占位从命名管道换成 UNIX socket（$XDG_RUNTIME_DIR/，没有就落 tmpdir），日志去 ${XDG_STATE_HOME:-~/.local/state}/familiar/logs；
// 进程被杀留下的陈旧 socket 在 listen 之前先清掉（否则新看护永远占不到，「已有看护在运行」而其实一个都没有）。
import { connect, createServer, type Socket } from 'node:net'
import { spawn, type ChildProcess } from 'node:child_process'
import { existsSync, rmSync } from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { loadBuildInfo } from './build-info'
import { logLine, openLog } from './exit-log'
import { KeepAwake, holdCommand, keepAwakeOffFile } from './keep-awake'
import { type Command, LocalCore, defaultHome } from './local-core'
import { VARIANT } from './variant'

export const KEEPER_LOGIN_NAME = `${VARIANT.appId}.core`
export const CHECK_MS = 10_000
export const RESTART_GAP_MS = 10_000
const QUIESCE_MS = 10_000
const QUIESCE_STEP_MS = 250

export const keeperPipe = (user: string, protocol = VARIANT.protocol) => `\\\\.\\pipe\\${protocol}-core-keeper-${user}`

/** Linux 上同一个「只留一个看护」的占位：UNIX socket，放 $XDG_RUNTIME_DIR（登录会话结束随目录一起清），没有就落 tmpdir */
export const keeperSocket = (user: string, protocol = VARIANT.protocol, env: Record<string, string | undefined> = process.env): string =>
  path.posix.join(env.XDG_RUNTIME_DIR || os.tmpdir(), `${protocol}-core-keeper-${user}.sock`)

/** 这台机器上看护的占位：Windows 命名管道 / Linux（及其它 posix）UNIX socket */
export const keeperEndpoint = (user: string, protocol = VARIANT.protocol, platform: NodeJS.Platform = process.platform): string =>
  platform === 'win32' ? keeperPipe(user, protocol) : keeperSocket(user, protocol)

/** 上次被杀的看护留下的 socket 文件：还在但没人接，先删掉（不删 listen 就永远 EADDRINUSE）。
 *  连得上 = 那个看护还活着，什么都不做。返回是否清掉了 */
export function clearStaleSocket(file: string, probe = (p: string) => socketAlive(p)): Promise<boolean> {
  if (!existsSync(file)) return Promise.resolve(false)
  return probe(file).then((alive) => {
    if (alive) return false
    try { rmSync(file, { force: true }); return true } catch { return false }
  })
}

/** socket 上有人在听（能连上）：判断陈旧 socket 用，拒绝 / 超时都当成没人 */
function socketAlive(file: string, timeoutMs = 300): Promise<boolean> {
  return new Promise((resolve) => {
    const s = connect(file)
    const done = (v: boolean) => { s.destroy(); resolve(v) }
    s.setTimeout(timeoutMs, () => done(false))
    s.once('connect', () => done(true))
    s.once('error', () => done(false))
  })
}

/** 看护的控制口令（走它占着的那个 pipe / socket，一行一答）。halt：覆盖安装要整棵替换 resources\Core，
 *  请它先把本机核停掉再自己退出 —— 这就是「不能一边 import 一边被换文件」的那一半（另一半在 update.ts / main.ts）。 */
export const KEEPER_HALT = 'halt'
/** 只探活，不动核（排障 / 判断这个占位上有没有看护） */
export const KEEPER_PING = 'ping'
/** 等看护回话的上限：它每一拍之间最坏要 10 s，加上停核那几秒 */
export const KEEPER_HALT_TIMEOUT_MS = 25_000

/** 让看护停掉本机核并退出（覆盖安装前必做）。
 *  halted = 它答应并停了核 | absent = 这个占位上没有看护（不用停）| refused = 有人在听但不会 halt（老版本看护 / 别的程序），要按进程兜底。
 *  以前只「结束看护进程」（build/installer.nsh 的 customCheckAppRunning）：核不停，正是 V4 覆盖安装窗口里那 6 次 KeyError 的来源。 */
export type KeeperHalt = 'halted' | 'absent' | 'refused'

export function haltKeeper(endpoint: string, timeoutMs = KEEPER_HALT_TIMEOUT_MS): Promise<KeeperHalt> {
  return new Promise((resolve) => {
    let done = false
    const sock = connect(endpoint)
    const finish = (v: KeeperHalt) => {
      if (done) return
      done = true
      clearTimeout(timer)
      try { sock.destroy() } catch { /* 已经断了 */ }
      resolve(v)
    }
    const timer = setTimeout(() => finish('refused'), timeoutMs)
    sock.setEncoding('utf8')
    // 连不上（没有占位 / 拒绝）= 没有看护；连上了却一直不回 ok = 有人占着但不懂 halt
    sock.once('error', () => finish('absent'))
    sock.on('data', (d: string) => { if (String(d).includes('ok')) finish('halted') })
    sock.once('close', () => finish('refused'))
    sock.once('connect', () => { try { sock.write(`${KEEPER_HALT}\n`) } catch { finish('refused') } })
  })
}

/** 老版本看护不认 halt（它那时根本没有 pipe 控制）：按进程结束它。
 *  判据同 build/installer.nsh 的 customCheckAppRunning —— 只认命令行里带 core-keeper.js 的 Familiar.exe，本机核不动；
 *  自己（$PID）跳过。给 Windows 用；其它平台由 haltKeeper 的 socket 那条路覆盖。 */
export function keeperKillScript(exeName: string): string {
  return `$p=$PID; Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $p -and $_.Name -eq '${exeName}' -and $_.CommandLine -like '*core-keeper.js*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }`
}

export function keeperKillCommand(exeName: string, platform: NodeJS.Platform = process.platform): [string, string[]] {
  if (platform === 'win32') return ['powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', keeperKillScript(exeName)]]
  return ['pkill', ['-f', 'core-keeper.js']]
}

export interface KeptCore {
  readonly installed: boolean
  readonly starting: boolean
  /** 在跑的是更新前那版 Familiar 起的（local-core.ts stale） */
  readonly stale: boolean
  serving(): Promise<boolean>
  start(): Promise<void>
  /** 停掉本机核的唯一入口（local-core.ts quiesce）：pid 文件里的、占着端口的旧核（计划任务或旧版本拉起的）都停，最多等 waitMs 端口放开 */
  quiesce(waitMs: number, stepMs: number, force: boolean): Promise<void>
}

/** updated：Familiar 更新过，旧代码的 Core 停了、换这一版起；gone：本机核没装（或卸掉了），看护退出 */
export type KeepState = 'serving' | 'starting' | 'started' | 'updated' | 'waiting' | 'failed' | 'gone'

const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms))

export class Keeper {
  private lastStart = -Infinity

  constructor(private readonly core: KeptCore, private readonly log: (m: string) => void, private readonly now: () => number = Date.now,
              private readonly wait: (ms: number) => Promise<void> = sleep) {}

  async tick(): Promise<KeepState> {
    if (!this.core.installed) return 'gone'
    if (await this.core.serving()) {
      if (!this.core.stale) return 'serving'
      // 同 Mac：更新时 Core 不停；这里是更新后第一次看到它，换成新代码（被打断的回合 Core 下次启动接着做）
      this.log('Familiar 更新过，这台电脑上的 Familiar 还是旧代码：停掉换新的')
      // 以前只停 pid 文件里的进程：旧核不在 pid 文件里时杀不到，start() 看端口还在服务就直接返回，每拍都谎报 updated（r2 S03-F3）
      await this.core.quiesce(QUIESCE_MS, QUIESCE_STEP_MS, true)
      if (!(await this.startNow())) return 'failed'
      if ((await this.core.serving()) && !this.core.stale) return 'updated'
      this.log('旧代码的 Familiar 没能停掉，还在占着端口：这次没换成新代码')
      return 'failed'
    }
    if (this.core.starting) return 'starting'
    if (this.now() - this.lastStart < RESTART_GAP_MS) return 'waiting'
    return (await this.startNow()) ? 'started' : 'failed'
  }

  private async startNow(): Promise<boolean> {
    this.lastStart = this.now()
    try {
      await this.core.start()
      return true
    } catch (e) {
      this.log(`这台电脑上的 Familiar 没能启动：${e instanceof Error ? e.message : String(e)}`)
      return false
    }
  }
}

/** 占住 pipe 就一直看下去，占不到（已有看护）直接返回；状态变了才记一行。
 *  everyTick：每一轮之后调一次（真看护用来拿住 / 交还「不让系统空闲睡眠」，keep-awake.ts）；看护退出前以 gone=true 再调一次 */
export async function runKeeper(core: KeptCore, log: (m: string) => void, pipe: string, everyMs = CHECK_MS,
                                everyTick: (gone: boolean) => void = () => {}): Promise<void> {
  // Linux：上次被杀的看护留下的 socket 文件先清掉，否则 listen 只会 EADDRINUSE，永远以为自己不是那一个
  if (process.platform !== 'win32') await clearStaleSocket(pipe)
  const server = createServer()
  const own = await new Promise<boolean>((res) => {
    server.once('error', () => res(false))
    server.listen(pipe, () => res(true))
  })
  if (!own) {
    log('已有这台电脑上的 Familiar 看护在运行')
    return
  }
  log('开始看护这台电脑上的 Familiar')
  const keeper = new Keeper(core, log)
  let last: KeepState | undefined
  // 占位上的控制口令：覆盖安装前壳会连上来喊 halt（haltKeeper）。收到就先把本机核停掉，
  // 不然安装程序整棵替换 resources\Core 时这只 Python 正从这棵树里 import（V4 09:10:35–09:10:47 的 6 次 KeyError）
  let halted = false
  let haltDone = false
  const haltSocks: Socket[] = []
  const finishHalt = async () => {
    if (haltDone) return
    haltDone = true
    log('收到 halt：停掉本机 Familiar、看护退出（安装程序要整棵替换 resources/Core）')
    let stopped = true
    try {
      await core.quiesce(QUIESCE_MS, QUIESCE_STEP_MS, true)
    } catch (e) {
      stopped = false
      log(`halt：本机 Familiar 没停干净：${e instanceof Error ? e.message : String(e)}`)
    }
    // 停完核才回 ok：haltKeeper 解析时看护已经不再会拉起下一拍，调用方紧接着 quiesce 不会和看护抢
    for (const s of haltSocks.splice(0)) { try { s.end(stopped ? 'ok\n' : 'no\n') } catch { /* 对端先走 */ } }
  }
  const wake: Array<() => void> = []
  const pause = (ms: number) => new Promise<void>((res) => {
    const done = () => {
      clearTimeout(timer)
      const i = wake.indexOf(done)
      if (i >= 0) wake.splice(i, 1)
      res()
    }
    const timer = setTimeout(done, ms)
    wake.push(done)
  })
  server.on('connection', (sock) => {
    let buf = ''
    sock.setEncoding('utf8')
    sock.on('error', () => { /* 对端先走：无所谓 */ })
    sock.on('data', (d: string) => {
      buf += d
      if (!buf.includes('\n')) {
        if (buf.length > 256) sock.destroy()  // 不是口令：别让人往这里灌东西
        return
      }
      const cmd = buf.split('\n')[0].trim().toLowerCase()
      if (cmd === KEEPER_HALT) {
        haltSocks.push(sock)
        if (!halted) {
          halted = true
          wake.splice(0).forEach((f) => f())  // 不等这一拍睡完
        }
      } else if (cmd === KEEPER_PING) sock.end('ok\n')
      else sock.end('no\n')
    })
  })
  try {
    for (;;) {
      if (halted) {
        await finishHalt()
        return
      }
      const s = await keeper.tick()
      if (s !== last) log(`这台电脑上的 Familiar：${s}`)
      last = s
      if (s === 'gone') {
        if (halted) await finishHalt()
        return
      }
      everyTick(false)
      // halt 可能是在 tick 进行中到达的：别再多睡一拍（否则要多等 10 秒才退出）
      if (halted) continue
      await pause(everyMs)
    }
  } finally {
    everyTick(true)
    server.close()
  }
}

/** 起看护要带的环境：壳的 env 原样带过去（PAM_PORT 这类要跨到看护那一头，D-3），Electron 走 Node 模式。
 *  PAM_KEEPER_EXE / PAM_KEEPER_ARGS 是老版本把参数经 PowerShell 环境变量传参留下的两个名字，不再需要，出现就清掉。 */
export function keeperEnv(env: Record<string, string | undefined>): Record<string, string> {
  const e: Record<string, string> = {}
  for (const [k, v] of Object.entries(env)) if (v !== undefined) e[k] = v
  e.ELECTRON_RUN_AS_NODE = '1'
  delete e.PAM_KEEPER_EXE
  delete e.PAM_KEEPER_ARGS
  return e
}

/** 起看护：Node 自己的 detached spawn —— 直接 CreateProcess，不经 PowerShell 的 Start-Process。
 *  为什么不用 Start-Process（sunny 真机实测，win-corefix 记录）：Windows 上 `Start-Process -FilePath Familiar.exe`
 *  会卡在 shell 里永不返回，进程也建不出来（同类调用 cmd/notepad/python 都是 100 ms 级；.NET 直接 CreateProcess 22 ms）。
 *  30 s 后 execFile 的 timeout 把 PowerShell 杀掉，本机核于是永远起不来。stdio 全 ignore + detached + unref：
 *  不占父进程的管道，壳退出后看护照样活着。
 *  PID 曝光早于 'spawn' 事件，所以 spawnKeeper 本身不 unref —— 由调用方决定「等它建出来」还是「不等」。 */
export function spawnKeeper(exe: string, script: string, env: Record<string, string | undefined>): ChildProcess {
  return spawn(exe, [script], { env: keeperEnv(env), detached: true, stdio: 'ignore', windowsHide: true })
}

/** 起看护、不等它：返回 pid（boot.ts 的 --core-keeper 与 Linux/macOS 都是这条路）。壳退出后看护照样活着。
 *  起不来会抛（boot.ts 只记日志就退，登录时那一轮失败下次登录再来） */
export function startKeeperDetached(exe: string, script: string, env: Record<string, string | undefined>): number | undefined {
  const child = spawnKeeper(exe, script, env)
  child.unref()
  return child.pid
}

/** 起看护并等到进程真的被创建出来（'spawn' 事件）：壳要能区分「已经起来了」和「起不来」。
 *  timeoutMs 只等内核把进程建出来（毫秒级），不是等看护干活 —— 看护起来后自己看护本机核。 */
export function launchKeeper(exe: string, script: string, env: Record<string, string | undefined>, timeoutMs = 10_000): Promise<number> {
  return new Promise((resolve, reject) => {
    const child = spawnKeeper(exe, script, env)
    const timer = setTimeout(() => reject(new Error(`看护进程 ${timeoutMs} ms 内没有被创建出来（${exe}）`)), timeoutMs)
    child.once('spawn', () => {
      clearTimeout(timer)
      child.unref()
      resolve(child.pid ?? 0)
    })
    child.once('error', (e) => {
      clearTimeout(timer)
      reject(e)
    })
  })
}

/** 看护日志在哪：Windows 是 %APPDATA%\Familiar\logs，Linux 是 ${XDG_STATE_HOME:-~/.local/state}/familiar/logs */
export function keeperLogDir(platform: NodeJS.Platform = process.platform, env: Record<string, string | undefined> = process.env): string {
  if (platform === 'win32') return path.win32.join(env.APPDATA || path.win32.join(os.homedir(), 'AppData', 'Roaming'), VARIANT.productName, 'logs')
  return path.posix.join(env.XDG_STATE_HOME?.trim() || path.posix.join(os.homedir(), '.local', 'state'), VARIANT.productName.toLowerCase(), 'logs')
}

if (require.main === module) {
  // 只给自己用的变量不往 Core 传
  for (const k of ['ELECTRON_RUN_AS_NODE', 'PAM_KEEPER_EXE', 'PAM_KEEPER_ARGS']) delete process.env[k]
  openLog(keeperLogDir(), 'core-keeper.log')
  process.on('uncaughtExceptionMonitor', (err, origin) => logLine(`${origin}:`, err))
  process.on('unhandledRejection', (reason) => logLine('unhandledRejection:', reason))
  // 打包后 Familiar.exe 旁边的 resources/Core（同 main.ts runtimeDir）
  const runtime = process.env.PAM_CORE_RUNTIME || path.join(path.dirname(process.execPath), 'resources', 'Core')
  const { build, locale } = loadBuildInfo(path.join(__dirname, '..', 'resources', 'build-info.json'))
  const core = new LocalCore({ runtime, home: defaultHome(os.homedir(), process.platform), platform: process.platform, build })
  // 不让系统空闲睡眠由看护持有（keep-awake.ts）：本机核装着、数据目录里没有 keep-awake-off 就起持有者，看护退出时它跟着退
  // Linux 上是 systemd-inhibit（holdCommand 返回 null = 这台机器没有，KeepAwake 记一行就降级，不影响看护本身）
  const offFile = keepAwakeOffFile(core.layout.home)
  const awake = new KeepAwake(() => {
    const c = holdCommand(process.pid, process.platform, locale)
    if (!c) return null
    const child = spawn(c.cmd, c.args, { env: { ...process.env, ...c.env }, stdio: 'ignore', windowsHide: true })
    child.on('exit', () => awake.lost())
    child.on('error', (e) => { logLine(`不让系统空闲睡眠的进程起不来：${e.message}`); awake.lost() })
    return { stop: () => { child.removeAllListeners('exit'); child.kill() } }
  }, (m) => logLine(m))
  const everyTick = (gone: boolean) => { if (gone) awake.release(); else awake.apply(core.installed, existsSync(offFile)) }
  void runKeeper(core, (m) => logLine(m), keeperEndpoint(os.userInfo().username), CHECK_MS, everyTick).then(() => logLine('看护退出'))
}
