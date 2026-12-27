// Startup capability probes and permission policy for Windows / Linux node commands.
import { accessSync, constants, statSync } from 'node:fs'
import * as path from 'node:path'
import { CLIPBOARD_COMMANDS, COMPUTER_COMMANDS, NodePermissionState } from './commands'

export type NodePlatform = 'windows' | 'linux'

export interface ProbeDeps {
  env?: Record<string, string | undefined>
  which?: (name: string) => string | undefined
  platform?: NodePlatform
  fileExists?: (p: string) => boolean
}

export function nodePlatform(platform: string = process.platform): NodePlatform {
  return platform === 'linux' ? 'linux' : 'windows'
}

export function findExecutable(name: string, env: Record<string, string | undefined> = process.env, platform: NodePlatform = nodePlatform()): string | undefined {
  if (!name) return undefined
  const exts = platform === 'windows'
    ? (String(env.PATHEXT || '.EXE;.CMD;.BAT;.COM').split(';').map((x) => x.trim()).filter(Boolean))
    : ['']
  const pathKey = platform === 'windows'
    ? (Object.keys(env).find((k) => k.toLowerCase() === 'path') || 'PATH')
    : 'PATH'
  const dirs = String(env[pathKey] || '').split(platform === 'windows' ? ';' : ':').filter(Boolean)
  const hasExt = /\.[A-Za-z0-9]+$/.test(name)
  for (const dir of dirs) {
    const candidates = hasExt ? [name] : exts.map((ext) => `${name}${ext.toLowerCase()}`)
    for (const candidate of candidates) {
      const full = path.join(dir, candidate)
      try {
        const st = statSync(full)
        if (!st.isFile()) continue
        if (platform !== 'windows') accessSync(full, constants.X_OK)
        return full
      } catch { /* next */ }
    }
  }
  return undefined
}

export function isWaylandEnvironment(env: Record<string, string | undefined> = process.env): boolean {
  const session = String(env.XDG_SESSION_TYPE || '').toLowerCase()
  if (session === 'wayland') return true
  return !env.DISPLAY && !!env.WAYLAND_DISPLAY
}

export function hasX11Display(env: Record<string, string | undefined> = process.env): boolean {
  if (isWaylandEnvironment(env)) return false
  return typeof env.DISPLAY === 'string' && env.DISPLAY.trim().length > 0
}

export interface ComputerSupport {
  supported: boolean
  pointer: boolean
  keyboard: boolean
  windows: boolean
  screenshot: boolean
  screen: boolean
  screenshotTool?: string
  windowTool?: string
  code?: 'unsupported'
  message?: string
}

export function probeComputerSupport(platform: NodePlatform, deps: ProbeDeps = {}): ComputerSupport {
  const env = deps.env ?? process.env
  const which = deps.which ?? ((name: string) => findExecutable(name, env, platform))
  if (platform === 'windows') {
    const ps = which('powershell.exe') || which('powershell') || which('pwsh.exe') || which('pwsh')
    if (!ps) {
      return { supported: false, pointer: false, keyboard: false, windows: false, screenshot: false, screen: false, code: 'unsupported', message: 'PowerShell not found on PATH' }
    }
    return { supported: true, pointer: true, keyboard: true, windows: true, screenshot: true, screen: true }
  }
  if (isWaylandEnvironment(env)) {
    return {
      supported: false, pointer: false, keyboard: false, windows: false, screenshot: false, screen: false,
      code: 'unsupported', message: 'Wayland session is not supported for computer control yet (use an X11 session)',
    }
  }
  if (!hasX11Display(env)) {
    return {
      supported: false, pointer: false, keyboard: false, windows: false, screenshot: false, screen: false,
      code: 'unsupported', message: 'No X11 DISPLAY is available (headless session)',
    }
  }
  const xdotool = which('xdotool')
  const wmctrl = which('wmctrl')
  const shot = ['gnome-screenshot', 'scrot', 'import'].map((n) => ({ n, p: which(n) })).find((x) => x.p)
  const pointer = !!xdotool
  const keyboard = !!xdotool
  const windows = !!(wmctrl || xdotool)
  const screenshot = !!shot
  const supported = pointer || keyboard || windows || screenshot
  if (!supported) {
    return {
      supported: false, pointer: false, keyboard: false, windows: false, screenshot: false, screen: false,
      code: 'unsupported', message: 'No supported X11 automation tools found (install xdotool / wmctrl / a screenshot tool)',
    }
  }
  return {
    supported: true,
    pointer,
    keyboard,
    windows,
    screenshot,
    screen: false,
    ...(shot ? { screenshotTool: shot.n } : {}),
    ...(wmctrl ? { windowTool: 'wmctrl' } : xdotool ? { windowTool: 'xdotool' } : {}),
    ...(pointer ? {} : { code: 'unsupported', message: 'xdotool is not installed' }),
  }
}

export function advertisedCommands(platform: NodePlatform, deps: ProbeDeps = {}): string[] {
  const out: string[] = []
  const support = probeComputerSupport(platform, deps)
  if (support.supported) {
    const skip = new Set<string>()
    if (!support.screen) skip.add('computer.read_screen').add('computer.find_element')
    if (!support.windows) skip.add('computer.window.list').add('computer.window.focus')
    if (!support.screenshot) skip.add('computer.screenshot')
    if (!support.pointer) { skip.add('computer.click'); skip.add('computer.move'); skip.add('computer.drag'); skip.add('computer.scroll') }
    if (!support.keyboard) { skip.add('computer.type'); skip.add('computer.key') }
    for (const cmd of COMPUTER_COMMANDS) if (!skip.has(cmd)) out.push(cmd)
  }
  out.push(...CLIPBOARD_COMMANDS)
  return out
}

export interface NodePermissionsMap {
  computer_control: NodePermissionState
  clipboard_read: NodePermissionState
  clipboard_write: NodePermissionState
  system_run: NodePermissionState
  files_read: NodePermissionState
  files_write: NodePermissionState
}

export function nodePermissions(platform: NodePlatform, deps: ProbeDeps = {}): NodePermissionsMap {
  const support = probeComputerSupport(platform, deps)
  return {
    computer_control: support.supported ? 'granted' : 'denied',
    clipboard_read: 'granted',
    clipboard_write: 'granted',
    system_run: 'denied',
    files_read: 'denied',
    files_write: 'denied',
  }
}

export function mergePermissions(modules: Array<{ permissions(): NodePermissionsMap }>): NodePermissionsMap {
  const merged: NodePermissionsMap = {
    computer_control: 'denied',
    clipboard_read: 'denied',
    clipboard_write: 'denied',
    system_run: 'denied',
    files_read: 'denied',
    files_write: 'denied',
  }
  for (const m of modules) {
    const p = m.permissions()
    for (const key of Object.keys(merged) as Array<keyof NodePermissionsMap>) {
      if (p[key] === 'granted') merged[key] = 'granted'
    }
  }
  return merged
}

export const NodePolicy = {
  findExecutable,
  isWaylandEnvironment,
  hasX11Display,
  probeComputerSupport,
  advertisedCommands,
  nodePermissions,
  mergePermissions,
}
