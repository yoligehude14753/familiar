// 这台电脑在跑本机核（自己当主机）时不让系统空闲睡眠：手机、别的电脑随时连得上，后台的事不断。屏幕照常熄灭。
// 持有者是本机核看护（core-keeper.ts，登录自启、和本机核同生命周期），不是 Familiar 窗口：退出 Familiar、本机核照跑，就照样不睡；
// 看护退出（本机核卸掉、注销）就交还。看护跑在 Node 模式下没有 Electron API，于是起一个隐藏的 PowerShell 子进程调
// SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)（不带 ES_DISPLAY_REQUIRED：屏幕可以熄），它等看护进程结束就退出，系统随即收回。
// Linux 上没有 SetThreadExecutionState：同一件事交给 systemd-inhibit（--what=idle:sleep，模式 block），它同样等看护进程结束就退出；
// 那台机器上没有 systemd-inhibit（非 systemd 发行版、精简容器）就降级：只记一行日志，本机核照跑，只是不拦空闲睡眠。
// 开关：设置 › 设备「保持这台电脑常开」。默认开、不问（最多一次同意）；关掉时 Familiar 在数据目录写 keep-awake-off，看护下一轮（≤10 秒）看到就停。
// 合盖、电池电量低这类系统强制睡眠拦不住，设置里提示接电源。不依赖 Electron，测试直接调。
import { existsSync } from 'node:fs'
import * as path from 'node:path'

/** 关掉开关时写的标记文件（本机核数据目录里），看护和 Familiar 都读它 */
export const keepAwakeOffFile = (home: string, platform: NodeJS.Platform = process.platform) =>
  (platform === 'win32' ? path.win32 : path.posix).join(home, 'keep-awake-off')

/** 本机核装着、用户没关就要拿着；只连别人服务器的电脑没有本机核，不会走到这里 */
export function keepAwakeWanted(hosting: boolean, off: boolean): boolean {
  return hosting && !off
}

// ES_CONTINUOUS 0x80000000 | ES_SYSTEM_REQUIRED 0x00000001；Wait-Process 等看护（$env:PAM_KEEP_AWAKE_PID）退出，PowerShell 一退系统就收回
const HOLD_SCRIPT = [
  "Add-Type -Namespace Familiar -Name Power -MemberDefinition '[DllImport(\"kernel32.dll\")] public static extern uint SetThreadExecutionState(uint f);'",
  '[void][Familiar.Power]::SetThreadExecutionState([uint32]2147483649)',
  'Wait-Process -Id $env:PAM_KEEP_AWAKE_PID -ErrorAction SilentlyContinue',
].join('; ')

export interface HoldCommand { cmd: string; args: string[]; env: Record<string, string> }

/** PATH 上有没有这个程序（纯 Node 找一遍，不 spawn `which`）：systemd-inhibit 在不在决定 Linux 上能不能接这活 */
export function onPath(name: string, env: Record<string, string | undefined> = process.env): boolean {
  for (const dir of (env.PATH ?? '').split(path.posix.delimiter)) {
    if (dir && existsSync(path.posix.join(dir, name))) return true
  }
  return false
}

/** 这台机器上能不能接「不让空闲睡眠」：Windows 走 SetThreadExecutionState，Linux 走 systemd-inhibit，其它平台没有 */
export function holdAvailable(platform: NodeJS.Platform = process.platform, env: Record<string, string | undefined> = process.env): boolean {
  if (platform === 'win32') return true
  if (platform === 'linux') return onPath('systemd-inhibit', env)
  return false
}

/** 起持有者的命令：Windows 是隐藏 PowerShell（看护 pid 经环境变量传），Linux 是 systemd-inhibit 拦住 idle/sleep，
 *  它跑的那个 sh 循环同样盯着看护 pid（看护没了就退出，系统随即收回）。这台机器没有可用的持有手段时返回 null。
 *  platform 默认 'win32'：这是这个开关最初的行为，本机核看护起进程时显式传 process.platform。 */
export function holdCommand(waitPid: number, platform: NodeJS.Platform = 'win32', locale = 'zh'): HoldCommand | null {
  if (platform === 'win32') {
    return {
      cmd: 'powershell.exe',
      args: ['-NoProfile', '-NonInteractive', '-WindowStyle', 'Hidden', '-Command', HOLD_SCRIPT],
      env: { PAM_KEEP_AWAKE_PID: String(waitPid) },
    }
  }
  if (platform !== 'linux' || !holdAvailable('linux')) return null
  return {
    cmd: 'systemd-inhibit',
    args: ['--what=idle:sleep', '--who=Familiar', /^en/i.test(locale) ? '--why=Keep the Familiar Agent Computer available to other devices' : '--why=让其他设备随时能连接 Familiar Agent Computer', '--mode=block',
      'sh', '-c', `while kill -0 ${waitPid} 2>/dev/null; do sleep 30; done`],
    env: { PAM_KEEP_AWAKE_PID: String(waitPid) },
  }
}

export interface Holder { stop(): void }

/** 看护每一轮调 apply：该拿就起持有者，不该拿就结束它；持有者自己退了（被杀）下一轮重起 */
export class KeepAwake {
  private holder: Holder | null = null
  /** 这台机器上没有可用的持有手段（Linux 缺 systemd-inhibit）：试一次就不再试，免得每 10 秒记一行一样的日志 */
  private useless = false

  /** start 返回 null = 这台机器上没法持有（降级，不是失败） */
  constructor(private readonly start: () => Holder | null, private readonly log: (m: string) => void = () => {}) {}

  get holding(): boolean { return this.holder !== null }

  apply(hosting: boolean, off: boolean): boolean {
    const want = keepAwakeWanted(hosting, off)
    if (want && !this.holder && !this.useless) {
      try {
        const h = this.start()
        if (h) {
          this.holder = h
          this.log('不让系统空闲睡眠：开')
        } else {
          this.useless = true
          this.log('这台电脑上没法不让系统空闲睡眠（没有 systemd-inhibit）：跳过，其余照常')
        }
      } catch (e) {
        this.log(`不让系统空闲睡眠没开成：${e instanceof Error ? e.message : String(e)}`)
      }
    } else if (!want && this.holder) {
      this.holder.stop()
      this.holder = null
      this.log('不让系统空闲睡眠：关')
    }
    return this.holding
  }

  /** 持有者进程自己没了：忘掉它，下一轮 apply 重起 */
  lost(): void { this.holder = null }

  release(): void { this.apply(false, false) }
}
