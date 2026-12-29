// 设置 › 设备 › 本设备「开机自启」开关（Mac 是 KeepAwake.swift 的登录项）：这台电脑在跑本机核（自己当主机）时才有。
// 开机自启靠两条 HKCU Run 登记：Familiar 本体（--hidden，只进托盘）和本机核看护（--core-keeper，core-keeper.ts）。默认开、不问：第一次运行 / 第一次起本机核时
// main.ts 各登记一次（store 里的标记保证只做一次）；之后用户在这里关掉就把两条都移除，开回去就都登记；标记保持「已做过」，不会被静默登记回来。
// 「开着」以系统里的实际登记为准（Electron getLoginItemSettings().launchItems，含用户在任务管理器 › 启动应用里禁用的），不是自己记的标记。
// Linux 上没有 HKCU Run / 登录项：同一个开关写成 XDG autostart（~/.config/autostart/<id>.desktop，桌面环境按它启动），
// 「开着」同样以磁盘上的那两个 .desktop 为准（用户从「启动应用程序」里删掉/关掉，这里立刻读成关）。
// 不依赖 Electron，测试直接调。
import { mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import * as path from 'node:path'

export const APP_LOGIN_ARGS = ['--hidden']
export const KEEPER_LOGIN_ARGS = ['--core-keeper']

/** XDG autostart 目录：$XDG_CONFIG_HOME/autostart，没有就是 ~/.config/autostart */
export function autostartDir(env: Record<string, string | undefined> = process.env): string {
  const config = env.XDG_CONFIG_HOME?.trim() || path.posix.join(env.HOME || homedir(), '.config')
  return path.posix.join(config, 'autostart')
}

/** 两个 .desktop 的文件名：本体 `familiar.desktop`、看护 `<appId>.core.desktop`（看护名形如 com.yoliyoli.familiar.core） */
export const appEntryFile = (_keeperName?: string): string => 'familiar.desktop'
export const keeperEntryFile = (keeperName: string): string => `${keeperName}.desktop`
export const linuxExecPath = (execPath: string, env: Record<string, string | undefined> = process.env): string =>
  env.APPIMAGE?.trim() || execPath

/** .desktop 的 Exec 值：带空格 / 引号 / 反斜杠的参数按 freedesktop 的规则用双引号包起来并转义（否则桌面环境启动时会切错参数） */
export const execValue = (exec: string, args: string[]): string =>
  [exec, ...args].map((a) => (/[\s"'\\$`]/.test(a) ? `"${a.replace(/(["\\$`])/g, '\\$1')}"` : a)).join(' ')

/** 写一个 autostart 条目（同桌面环境自己生成的那份：Type=Application + Exec + 不做终端） */
export function desktopEntry(o: { name: string; exec: string; args: string[]; comment?: string }): string {
  return [
    '[Desktop Entry]',
    'Type=Application',
    `Name=${o.name}`,
    ...(o.comment ? [`Comment=${o.comment}`] : []),
    `Exec=${execValue(o.exec, o.args)}`,
    'Terminal=false',
    'X-GNOME-Autostart-enabled=true',
    '',
  ].join('\n')
}

/** 把 Exec= 那一行按 freedesktop 的引号规则切成 argv（找不到 / 读不动返回 undefined） */
export function autostartExec(file: string): string[] | undefined {
  let text: string
  try { text = readFileSync(file, 'utf8') } catch { return undefined }
  const line = text.split(/\r?\n/).find((l) => /^\s*Exec\s*=/.test(l))
  if (!line) return undefined
  const raw = line.replace(/^\s*Exec\s*=\s*/, '')
  const out: string[] = []
  for (let i = 0; i < raw.length;) {
    if (/\s/.test(raw[i])) { i++; continue }
    let arg = ''
    if (raw[i] === '"') {
      for (i++; i < raw.length && raw[i] !== '"'; i++) {
        if (raw[i] === '\\' && i + 1 < raw.length) i++
        arg += raw[i]
      }
      i++
    } else {
      for (; i < raw.length && !/\s/.test(raw[i]); i++) arg += raw[i]
    }
    out.push(arg)
  }
  return out.length ? out : undefined
}

/** 这条 autostart 在不在、带的是不是这几个参数（第一个是程序本身） */
export function autostartOn(file: string, args: string[]): boolean {
  const argv = autostartExec(file)
  if (!argv) return false
  return args.every((a) => argv.slice(1).includes(a))
}

export interface LaunchItem { name?: string; path?: string; args?: string[]; scope?: string; enabled?: boolean }

export interface LoginApi {
  list(): LaunchItem[]
  set(o: { openAtLogin: boolean; name?: string; path?: string; args?: string[] }): void
}

/** LoginItem 在 Linux 上要的东西（platform / autostart 目录 / env 可替，测试用） */
export interface LoginItemOptions {
  locale?: string
  platform?: NodeJS.Platform
  dir?: string
  env?: Record<string, string | undefined>
}

const samePath = (a?: string, b?: string) => !!a && !!b && path.win32.normalize(a).toLowerCase() === path.win32.normalize(b).toLowerCase()
const hasArg = (it: LaunchItem, arg: string) => (it.args ?? []).includes(arg)

/**
 * Familiar 本体的 Run 登记在（用户级）、路径是这个安装、且没被系统「启动应用」里关掉。
 * 注意：Electron 43 在 Windows 上 getLoginItemSettings().launchItems 的 args 恒为 []（sunny 实测，Run 值明明是 `"…\\Familiar.exe" --hidden`），
 * 所以不能再用「args 含 --hidden」判断——那样读状态永远是关，开关点了也回读成关。改为：路径对 + 不是看护那条（按名字，兜底按 args）；
 * args 有内容时（别的 Electron 版本会给）仍要求是 --hidden，空的当作认不出、放行。
 */
export function appLoginOn(items: LaunchItem[], execPath: string, keeperName?: string): boolean {
  return items.some((i) => {
    if ((i.scope ?? 'user') !== 'user' || !samePath(i.path, execPath) || i.enabled === false) return false
    if (keeperName && i.name === keeperName) return false
    if (hasArg(i, KEEPER_LOGIN_ARGS[0])) return false
    const args = i.args ?? []
    return args.length === 0 || hasArg(i, APP_LOGIN_ARGS[0])
  })
}

export function writeLinuxAutostart(opts: {
  locale?: string
  keeperName: string
  execPath: string
  app?: boolean
  keeper?: boolean
  dir?: string
  env?: Record<string, string | undefined>
}): void {
  const env = opts.env ?? process.env
  const dir = opts.dir ?? autostartDir(env)
  mkdirSync(dir, { recursive: true })
  const exec = linuxExecPath(opts.execPath, env)
  const name = path.posix.basename(exec)
  const en = /^en/i.test(opts.locale ?? '')
  if (opts.app) {
    writeFileSync(path.posix.join(dir, appEntryFile(opts.keeperName)), desktopEntry({
      name, exec, args: APP_LOGIN_ARGS, comment: en ? 'Start Familiar in the system tray' : '登录时在托盘启动 Familiar',
    }))
  }
  if (opts.keeper) {
    writeFileSync(path.posix.join(dir, keeperEntryFile(opts.keeperName)), desktopEntry({
      name: `${name} Agent Computer`, exec, args: KEEPER_LOGIN_ARGS,
      comment: en ? 'Run the Familiar Agent Computer in the background' : '在后台运行 Familiar Agent Computer',
    }))
  }
}

export class LoginItem {
  constructor(
    private readonly api: LoginApi,
    private readonly execPath: string,
    private readonly keeperName: string,
    /** 本机核装着（且是安装版）：不是就没有这个开关 */
    private readonly hosting: () => boolean,
    /** 开关动过：记「已登记过」标记，之后不再静默登记 */
    private readonly mark: () => void = () => {},
    private readonly opt: LoginItemOptions = {},
  ) {}

  get(): { hosting: boolean; on: boolean } {
    const hosting = this.hosting()
    return { hosting, on: hosting && (this.linux ? this.linuxOn() : appLoginOn(this.api.list(), this.execPath, this.keeperName)) }
  }

  set(on: boolean): { ok: boolean; hosting: boolean; on: boolean } {
    let ok = true
    if (this.hosting()) {
      try {
        if (this.linux) {
          this.setLinux(on)
        } else {
          this.api.set({ openAtLogin: on, path: this.execPath, args: APP_LOGIN_ARGS })
          this.api.set({ openAtLogin: on, name: this.keeperName, path: this.execPath, args: KEEPER_LOGIN_ARGS })
        }
        this.mark()
      } catch {
        ok = false
      }
    } else ok = false
    return { ok, ...this.get() }
  }

  private get linux(): boolean { return (this.opt.platform ?? process.platform) === 'linux' }
  private get env(): Record<string, string | undefined> { return this.opt.env ?? process.env }
  private get dir(): string { return this.opt.dir ?? autostartDir(this.env) }

  /** Linux：本体和看护两个条目都在才算开（同一个开关管两条，同 Windows 的 Run 值） */
  private linuxOn(): boolean {
    return autostartOn(path.posix.join(this.dir, appEntryFile(this.keeperName)), APP_LOGIN_ARGS)
      && autostartOn(path.posix.join(this.dir, keeperEntryFile(this.keeperName)), KEEPER_LOGIN_ARGS)
  }

  private setLinux(on: boolean): void {
    const dir = this.dir
    const app = path.posix.join(dir, appEntryFile(this.keeperName))
    const keeper = path.posix.join(dir, keeperEntryFile(this.keeperName))
    if (!on) {
      rmSync(app, { force: true })
      rmSync(keeper, { force: true })
      return
    }
    writeLinuxAutostart({ keeperName: this.keeperName, execPath: this.execPath, app: true, keeper: true, dir, env: this.env, locale: this.opt.locale })
  }
}
