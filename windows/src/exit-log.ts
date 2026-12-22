// 壳自己的运行记录：%APPDATA%\Familiar\logs\familiar.log（app.getPath('logs')）。打包后 console 输出没处看，
// Familiar 中途整个没了时（11-12 实机：没有窗口、没有托盘、应用日志 / WER / Crashpad 都没记录）靠这里看是哪条路退的。
// 记：启动、谁要退出（托盘 / 更新 / 多开 / 关窗）、before-quit / will-quit / quit、渲染或子进程没了、未捕获的异常、关机注销，以及 console.warn / error。
// 被外部强杀（任务管理器、taskkill /F）不会走到这里：最后一行停在正常运行中，就是被杀的。
import { appendFileSync, mkdirSync, renameSync, statSync } from 'node:fs'
import * as path from 'node:path'
import { format } from 'node:util'

const MAX_BYTES = 1024 * 1024

let file: string | null = null

/** 一行：本地时间 + pid + 内容；超过 1 MB 换到 <文件名>.1（只留一份旧的） */
export function logLine(...parts: unknown[]): void {
  if (!file) return
  const now = new Date()
  const ts = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')} ${now.toTimeString().slice(0, 8)}.${String(now.getMilliseconds()).padStart(3, '0')}`
  try {
    if ((statSync(file, { throwIfNoEntry: false })?.size ?? 0) > MAX_BYTES) renameSync(file, `${file}.1`)
    appendFileSync(file, `${ts} [${process.pid}] ${format(...parts)}\n`)
  } catch { /* 写不了日志不影响运行 */ }
}

export function logFile(): string | null { return file }

/** dir：日志目录（app.getPath('logs')）；之后 console.warn / error 也写一份进来。本机核看护另写 core-keeper.log */
export function openLog(dir: string, name = 'familiar.log'): void {
  try { mkdirSync(dir, { recursive: true }) } catch { return }
  file = path.join(dir, name)
  for (const k of ['warn', 'error'] as const) {
    const orig = console[k].bind(console)
    console[k] = (...a: unknown[]) => { logLine(k, ...a); orig(...a) }
  }
}
