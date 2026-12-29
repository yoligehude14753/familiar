// Windows / Linux computer-use node commands.
// Windows: PowerShell + Win32 user32 (SendInput / SetCursorPos / mouse_event) and .NET screen capture.
// Linux: X11 via xdotool / wmctrl / screenshot tools; Wayland and headless sessions return an explicit `unsupported`.
import { spawn } from 'node:child_process'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import * as path from 'node:path'
import {
  COMPUTER_COMMANDS, NODE_COMMAND_SPECS, NodeCommandContext, NodeCommandError, NodeCommandModule, NodeCommandSpec,
  NodePermissionState,
} from './commands'
import { ComputerSupport, ProbeDeps, findExecutable, nodePlatform, probeComputerSupport } from './policy'

export interface RunnerResult {
  code: number | null
  stdout: string | Buffer
  stderr?: string | Buffer
}

export type CommandRunner = (cmd: string, args: string[], opts?: { timeoutMs?: number; env?: Record<string, string | undefined>; input?: Buffer | string }) => Promise<RunnerResult>

export interface ComputerUseOptions {
  platform?: string
  env?: Record<string, string | undefined>
  run?: CommandRunner
  which?: (name: string) => string | undefined
  capture?: (params: Record<string, unknown>, ctx: NodeCommandContext) => Promise<unknown>
  tmpdir?: string
}

const OK_RESULT = { ok: true }

function textOf(v: string | Buffer | undefined): string {
  if (v == null) return ''
  return Buffer.isBuffer(v) ? v.toString('utf8') : String(v)
}

function bufferOf(v: string | Buffer | undefined): Buffer {
  if (v == null) return Buffer.alloc(0)
  return Buffer.isBuffer(v) ? v : Buffer.from(v, 'utf8')
}

async function defaultRun(cmd: string, args: string[], opts: { timeoutMs?: number; env?: Record<string, string | undefined>; input?: Buffer | string } = {}): Promise<RunnerResult> {
  return new Promise((resolve, reject) => {
    let child: ReturnType<typeof spawn>
    try {
      child = spawn(cmd, args, {
        env: opts.env as NodeJS.ProcessEnv,
        windowsHide: true,
        stdio: [opts.input !== undefined ? 'pipe' : 'ignore', 'pipe', 'pipe'],
      })
    } catch (e) {
      reject(e)
      return
    }
    const out: Buffer[] = []
    const err: Buffer[] = []
    let settled = false
    let timer: NodeJS.Timeout | undefined
    if (opts.timeoutMs && opts.timeoutMs > 0) {
      timer = setTimeout(() => {
        if (settled) return
        try { child.kill() } catch { /* ignore */ }
        settled = true
        reject(new Error('timeout'))
      }, opts.timeoutMs)
      if (typeof timer.unref === 'function') timer.unref()
    }
    child.stdout?.on('data', (d: Buffer) => out.push(Buffer.from(d)))
    child.stderr?.on('data', (d: Buffer) => err.push(Buffer.from(d)))
    child.on('error', (e) => {
      if (settled) return
      settled = true
      if (timer) clearTimeout(timer)
      reject(e)
    })
    child.on('close', (code) => {
      if (settled) return
      settled = true
      if (timer) clearTimeout(timer)
      resolve({ code, stdout: Buffer.concat(out), stderr: Buffer.concat(err) })
    })
    if (opts.input !== undefined && child.stdin) {
      child.stdin.end(opts.input)
    }
  })
}

function numberOf(params: Record<string, unknown>, key: string, required = false): number | undefined {
  const v = params[key]
  if (v === undefined || v === null) {
    if (required) throw new NodeCommandError('bad_request', `missing ${key}`)
    return undefined
  }
  const n = Number(v)
  if (!Number.isFinite(n)) throw new NodeCommandError('bad_request', `invalid ${key}`)
  return n
}

function stringOf(params: Record<string, unknown>, key: string, required = false): string | undefined {
  const v = params[key]
  if (v === undefined || v === null) {
    if (required) throw new NodeCommandError('bad_request', `missing ${key}`)
    return undefined
  }
  if (typeof v !== 'string') throw new NodeCommandError('bad_request', `invalid ${key}`)
  return v
}

function pngSize(buf: Buffer): { width: number; height: number } {
  if (buf.length >= 24 && buf[0] === 0x89 && buf[1] === 0x50 && buf[2] === 0x4e && buf[3] === 0x47) {
    return { width: buf.readUInt32BE(16), height: buf.readUInt32BE(20) }
  }
  return { width: 0, height: 0 }
}

function psQuote(text: string): string {
  return `'${text.replace(/'/g, "''")}'`
}

function translateKeys(keys: string): string {
  return keys
    .replace(/\bcmd\b/gi, 'ctrl')
    .replace(/\bcommand\b/gi, 'ctrl')
    .replace(/\boption\b/gi, 'alt')
    .replace(/\breturn\b/gi, 'Return')
    .replace(/\besc\b/gi, 'Escape')
    .replace(/\benter\b/gi, 'Return')
    .replace(/\btab\b/gi, 'Tab')
    .replace(/\bspace\b/gi, 'space')
    .replace(/\bdelete\b/gi, 'Delete')
    .replace(/\bbackspace\b/gi, 'BackSpace')
}

const SENDKEYS_NAMES: Record<string, string> = {
  return: '{ENTER}', enter: '{ENTER}', esc: '{ESC}', escape: '{ESC}', tab: '{TAB}', space: ' ',
  delete: '{DELETE}', del: '{DELETE}', backspace: '{BACKSPACE}', insert: '{INSERT}', ins: '{INSERT}',
  home: '{HOME}', end: '{END}', pageup: '{PGUP}', pagedown: '{PGDN}', up: '{UP}', down: '{DOWN}',
  left: '{LEFT}', right: '{RIGHT}', printscreen: '{PRTSC}', pause: '{PAUSE}', capslock: '{CAPSLOCK}',
  numlock: '{NUMLOCK}', scrolllock: '{SCROLLLOCK}', help: '{HELP}',
}

/** Translate normalized key combos (cmd+c, ctrl+shift+t, return) into WinForms SendKeys syntax (^c, ^+t, {ENTER}). */
export function toSendKeys(keys: string): string {
  const tokens = keys.split('+').map((t) => t.trim()).filter(Boolean)
  if (!tokens.length) throw new NodeCommandError('bad_request', 'keys must not be empty')
  let prefix = ''
  const body: string[] = []
  for (const token of tokens) {
    const low = token.toLowerCase()
    if (low === 'cmd' || low === 'command' || low === 'ctrl' || low === 'control') { prefix += '^'; continue }
    if (low === 'shift') { prefix += '+'; continue }
    if (low === 'alt' || low === 'option') { prefix += '%'; continue }
    if (SENDKEYS_NAMES[low]) { body.push(SENDKEYS_NAMES[low]); continue }
    if (/^f([1-9]|1[0-2])$/.test(low)) { body.push(`{${low.toUpperCase()}}`); continue }
    if (token.startsWith('{') && token.endsWith('}')) { body.push(token); continue }
    if (token.length === 1) {
      body.push('+^%~(){}[]'.includes(token) ? `{${token}}` : token)
      continue
    }
    throw new NodeCommandError('bad_request', `unsupported key: ${token}`)
  }
  return prefix + body.join('')
}

const PS_ADD_TYPES = `
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
if (-not ([System.Management.Automation.PSTypeName]'FamNative').Type) {
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class FamNative {
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, uint dx, uint dy, uint dwData, UIntPtr dwExtraInfo);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
  [DllImport("user32.dll")] public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
}
"@
}
[void][FamNative]::SetProcessDPIAware()
`

export class ComputerUseModule implements NodeCommandModule {
  private readonly platform: 'windows' | 'linux'
  private readonly env: Record<string, string | undefined>
  private readonly runner: CommandRunner
  private readonly which: (name: string) => string | undefined
  private readonly capture?: (params: Record<string, unknown>, ctx: NodeCommandContext) => Promise<unknown>
  private readonly tempRoot: string
  private supportCache: ComputerSupport | null = null

  constructor(opts: ComputerUseOptions | string = {}) {
    const o: ComputerUseOptions = typeof opts === 'string' ? { platform: opts } : (opts || {})
    this.platform = nodePlatform(o.platform ?? process.platform)
    this.env = o.env ?? process.env
    this.runner = o.run ?? defaultRun
    this.which = o.which ?? ((name: string) => findExecutable(name, this.env, this.platform))
    this.capture = o.capture
    this.tempRoot = o.tmpdir ?? tmpdir()
  }

  support(): ComputerSupport {
    if (!this.supportCache) {
      const deps: ProbeDeps = { env: this.env, which: this.which, platform: this.platform }
      this.supportCache = probeComputerSupport(this.platform, deps)
    }
    return this.supportCache
  }

  specs(): NodeCommandSpec[] {
    return COMPUTER_COMMANDS.map((name) => NODE_COMMAND_SPECS[name])
  }

  advertised(): string[] {
    const s = this.support()
    if (!s.supported) return []
    const out: string[] = []
    if (s.screenshot) out.push('computer.screenshot')
    if (s.pointer) out.push('computer.click', 'computer.move', 'computer.drag', 'computer.scroll')
    if (s.keyboard) out.push('computer.type', 'computer.key')
    if (s.windows) out.push('computer.window.list', 'computer.window.focus')
    if (s.screen) out.push('computer.read_screen', 'computer.find_element')
    return out
  }

  permissions(): Record<'computer_control' | 'clipboard_read' | 'clipboard_write' | 'system_run' | 'files_read' | 'files_write', NodePermissionState> {
    const supported = this.support().supported
    return {
      computer_control: supported ? 'granted' : 'denied',
      clipboard_read: 'denied',
      clipboard_write: 'denied',
      system_run: 'denied',
      files_read: 'denied',
      files_write: 'denied',
    }
  }

  private ensureSupported(): ComputerSupport {
    const s = this.support()
    if (!s.supported) throw new NodeCommandError('unsupported', s.message || 'computer control is not supported in this session')
    return s
  }

  private async runChecked(cmd: string, args: string[], ctx: NodeCommandContext, timeoutMs = ctx.timeoutMs || 60_000): Promise<RunnerResult> {
    if (ctx.signal?.aborted) throw new NodeCommandError('cancelled', 'computer command cancelled')
    let r: RunnerResult
    try {
      r = await this.runner(cmd, args, { timeoutMs, env: this.env })
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e)
      if (/timeout/i.test(msg)) throw new NodeCommandError('timeout', msg, 'unknown')
      if (/abort|cancel/i.test(msg)) throw new NodeCommandError('cancelled', msg)
      throw new NodeCommandError('failed', msg)
    }
    if (ctx.signal?.aborted) throw new NodeCommandError('cancelled', 'computer command cancelled')
    if (r.code !== 0) {
      const stderr = textOf(r.stderr).trim()
      const stdout = textOf(r.stdout).trim()
      const msg = (stderr || stdout || `command exited ${r.code}`).slice(-500)
      if (/not found|no such file|cannot open display|not supported/i.test(msg)) throw new NodeCommandError('unsupported', msg)
      throw new NodeCommandError('failed', msg)
    }
    return r
  }

  private async powershell(script: string, ctx: NodeCommandContext): Promise<RunnerResult> {
    const ps = this.which('powershell.exe') || this.which('powershell') || this.which('pwsh.exe') || this.which('pwsh') || 'powershell.exe'
    return this.runChecked(ps, ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', script], ctx)
  }

  private async xdotool(args: string[], ctx: NodeCommandContext): Promise<RunnerResult> {
    return this.runChecked(this.which('xdotool') || 'xdotool', args, ctx)
  }

  private buttonNumber(button: string | undefined): number {
    const b = String(button || 'left').toLowerCase()
    return b === 'right' ? 3 : b === 'middle' ? 2 : 1
  }

  async run(command: string, params: Record<string, unknown>, ctx: NodeCommandContext): Promise<unknown> {
    if (!(COMPUTER_COMMANDS as readonly string[]).includes(command)) {
      throw new NodeCommandError('no_command', `unknown computer command ${command}`)
    }
    const support = this.ensureSupported()
    try {
      if (command === 'computer.screenshot') return await this.screenshot(params, ctx, support)
      if (command === 'computer.click') return await this.click(params, ctx)
      if (command === 'computer.move') return await this.move(params, ctx)
      if (command === 'computer.drag') return await this.drag(params, ctx)
      if (command === 'computer.scroll') return await this.scroll(params, ctx)
      if (command === 'computer.type') return await this.type(params, ctx)
      if (command === 'computer.key') return await this.key(params, ctx)
      if (command === 'computer.window.list') return await this.windowList(ctx, support)
      if (command === 'computer.window.focus') return await this.windowFocus(params, ctx, support)
      if (command === 'computer.read_screen' || command === 'computer.find_element') {
        return await this.readScreen(command, params, ctx)
      }
      throw new NodeCommandError('no_command', `unknown computer command ${command}`)
    } catch (e) {
      if (e instanceof NodeCommandError) throw e
      throw new NodeCommandError('failed', e instanceof Error ? e.message : String(e))
    }
  }

  private async screenshot(params: Record<string, unknown>, ctx: NodeCommandContext, support: ComputerSupport): Promise<unknown> {
    const rect = {
      x: numberOf(params, 'x'),
      y: numberOf(params, 'y'),
      width: numberOf(params, 'width'),
      height: numberOf(params, 'height'),
    }
    if (this.capture) {
      return await this.capture({ ...rect }, ctx)
    }
    if (this.platform === 'windows') {
      const x = Math.round(rect.x ?? 0)
      const y = Math.round(rect.y ?? 0)
      const w = rect.width !== undefined ? Math.round(rect.width) : 0
      const h = rect.height !== undefined ? Math.round(rect.height) : 0
      const script = `${PS_ADD_TYPES}
$bounds = [System.Windows.Forms.SystemInformation]::VirtualScreen
$x = ${x}; $y = ${y}; $w = ${w}; $h = ${h}
if ($w -le 0) { $w = $bounds.Width - [Math]::Max(0, $x) }
if ($h -le 0) { $h = $bounds.Height - [Math]::Max(0, $y) }
$bmp = New-Object System.Drawing.Bitmap $w, $h
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($bounds.Left + $x, $bounds.Top + $y, 0, 0, (New-Object System.Drawing.Size $w, $h))
$g.Dispose()
$ms = New-Object System.IO.MemoryStream
$bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png)
$bytes = $ms.ToArray()
[Console]::Out.Write((@{png_base64=[Convert]::ToBase64String($bytes); width=$w; height=$h} | ConvertTo-Json -Compress))
`
      const r = await this.powershell(script, ctx)
      const raw = textOf(r.stdout).trim()
      let parsed: any = null
      for (const line of raw.split(/\r?\n/).reverse()) {
        try { parsed = JSON.parse(line); break } catch { /* next line */ }
      }
      if (!parsed || typeof parsed.png_base64 !== 'string') {
        throw new NodeCommandError('unsupported', 'screen capture returned no image (is this an interactive desktop session?)')
      }
      return { png_base64: parsed.png_base64, width: Number(parsed.width) || 0, height: Number(parsed.height) || 0 }
    }
    // Linux X11: write a temp file with whichever screenshot tool is installed.
    const x = rect.x !== undefined ? Math.round(rect.x) : 0
    const y = rect.y !== undefined ? Math.round(rect.y) : 0
    const w = rect.width !== undefined ? Math.round(rect.width) : 0
    const h = rect.height !== undefined ? Math.round(rect.height) : 0
    const region = w > 0 && h > 0
    const tool = (region ? ['scrot', 'import'].find((n) => this.which(n)) : undefined)
      || support.screenshotTool
      || (region ? undefined : ['gnome-screenshot', 'scrot', 'import'].find((n) => this.which(n)))
      || (region ? 'gnome-screenshot' : undefined)
    if (!tool) throw new NodeCommandError('unsupported', 'no screenshot tool available (install gnome-screenshot / scrot / imagemagick)')
    const dir = mkdtempSync(path.join(this.tempRoot, 'fam-shot-'))
    const file = path.join(dir, 'shot.png')
    try {
      let outFile = file
      if (tool === 'gnome-screenshot') {
        // gnome-screenshot -a 是交互式框选，会卡死等待用户拖框；非交互只拍全屏，区域图再用 ImageMagick 裁剪。
        await this.runChecked(this.which(tool) || tool, ['-f', file], ctx)
        if (region) {
          const crop = this.which('magick') || this.which('convert')
          if (crop) {
            outFile = path.join(dir, 'shot-crop.png')
            await this.runChecked(crop, [file, '-crop', `${w}x${h}+${x}+${y}`, '+repage', outFile], ctx)
          }
        }
      } else if (tool === 'scrot') {
        const args = [file]
        if (w > 0 && h > 0) args.unshift('-a', `${x},${y},${w},${h}`)
        await this.runChecked(this.which(tool) || tool, args, ctx)
      } else if (tool === 'import') {
        const args = ['-window', 'root']
        if (w > 0 && h > 0) args.push('-crop', `${w}x${h}+${x}+${y}`)
        args.push(file)
        await this.runChecked(this.which(tool) || tool, args, ctx)
      } else {
        throw new NodeCommandError('unsupported', `unsupported screenshot tool: ${tool}`)
      }
      const buf = readFileSync(outFile)
      const size = pngSize(buf)
      return { png_base64: buf.toString('base64'), width: size.width, height: size.height }
    } finally {
      try { rmSync(dir, { recursive: true, force: true }) } catch { /* ignore */ }
    }
  }

  private async click(params: Record<string, unknown>, ctx: NodeCommandContext): Promise<unknown> {
    const x = numberOf(params, 'x', true)!
    const y = numberOf(params, 'y', true)!
    const button = String(params.button || 'left')
    const double = params.double === true
    if (this.platform === 'windows') {
      const flagsDown = button === 'right' ? 0x0008 : button === 'middle' ? 0x0020 : 0x0002
      const flagsUp = button === 'right' ? 0x0010 : button === 'middle' ? 0x0040 : 0x0004
      const times = double ? 2 : 1
      const script = `${PS_ADD_TYPES}
[void][FamNative]::SetCursorPos(${Math.round(x)}, ${Math.round(y)})
for ($i = 0; $i -lt ${times}; $i++) {
  [FamNative]::mouse_event(${flagsDown}, 0, 0, 0, [UIntPtr]::Zero)
  [FamNative]::mouse_event(${flagsUp}, 0, 0, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 60
}
`
      await this.powershell(script, ctx)
      return OK_RESULT
    }
    const args = ['mousemove', '--sync', String(Math.round(x)), String(Math.round(y))]
    if (double) args.push('click', '--repeat', '2', '--delay', '120', String(this.buttonNumber(button)))
    else args.push('click', String(this.buttonNumber(button)))
    await this.xdotool(args, ctx)
    return OK_RESULT
  }

  private async move(params: Record<string, unknown>, ctx: NodeCommandContext): Promise<unknown> {
    const x = numberOf(params, 'x', true)!
    const y = numberOf(params, 'y', true)!
    if (this.platform === 'windows') {
      await this.powershell(`${PS_ADD_TYPES}\n[void][FamNative]::SetCursorPos(${Math.round(x)}, ${Math.round(y)})\n`, ctx)
      return OK_RESULT
    }
    await this.xdotool(['mousemove', '--sync', String(Math.round(x)), String(Math.round(y))], ctx)
    return OK_RESULT
  }

  private async drag(params: Record<string, unknown>, ctx: NodeCommandContext): Promise<unknown> {
    const x1 = numberOf(params, 'x1', true)!
    const y1 = numberOf(params, 'y1', true)!
    const x2 = numberOf(params, 'x2', true)!
    const y2 = numberOf(params, 'y2', true)!
    const button = String(params.button || 'left')
    if (this.platform === 'windows') {
      const flagsDown = button === 'right' ? 0x0008 : button === 'middle' ? 0x0020 : 0x0002
      const flagsUp = button === 'right' ? 0x0010 : button === 'middle' ? 0x0040 : 0x0004
      const script = `${PS_ADD_TYPES}
[void][FamNative]::SetCursorPos(${Math.round(x1)}, ${Math.round(y1)})
[FamNative]::mouse_event(${flagsDown}, 0, 0, 0, [UIntPtr]::Zero)
Start-Sleep -Milliseconds 50
[void][FamNative]::SetCursorPos(${Math.round(x2)}, ${Math.round(y2)})
Start-Sleep -Milliseconds 50
[FamNative]::mouse_event(${flagsUp}, 0, 0, 0, [UIntPtr]::Zero)
`
      await this.powershell(script, ctx)
      return OK_RESULT
    }
    const b = String(this.buttonNumber(button))
    await this.xdotool(['mousemove', '--sync', String(Math.round(x1)), String(Math.round(y1)), 'mousedown', b,
      'mousemove', '--sync', String(Math.round(x2)), String(Math.round(y2)), 'mouseup', b], ctx)
    return OK_RESULT
  }

  private async scroll(params: Record<string, unknown>, ctx: NodeCommandContext): Promise<unknown> {
    const x = numberOf(params, 'x')
    const y = numberOf(params, 'y')
    const direction = String(params.direction || 'down').toLowerCase()
    const amount = Math.max(1, Math.round(numberOf(params, 'amount') ?? 1))
    const hasPosition = x !== undefined && y !== undefined
    if (this.platform === 'windows') {
      const delta = direction === 'up' ? 120 : direction === 'down' ? -120 : 0
      const hdelta = direction === 'right' ? 120 : direction === 'left' ? -120 : 0
      const position = hasPosition ? `[void][FamNative]::SetCursorPos(${Math.round(x)}, ${Math.round(y)})` : ''
      const script = `${PS_ADD_TYPES}
${position}
for ($i = 0; $i -lt ${amount}; $i++) {
  ${delta ? `[FamNative]::mouse_event(0x0800, 0, 0, [uint32](${delta >>> 0}), [UIntPtr]::Zero)` : ''}
  ${hdelta ? `[FamNative]::mouse_event(0x01000, 0, 0, [uint32](${hdelta >>> 0}), [UIntPtr]::Zero)` : ''}
}
`
      await this.powershell(script, ctx)
      return OK_RESULT
    }
    const btn = direction === 'up' ? 4 : direction === 'down' ? 5 : direction === 'left' ? 6 : 7
    const args = hasPosition
      ? ['mousemove', '--sync', String(Math.round(x)), String(Math.round(y)), 'click', '--repeat', String(amount), '--delay', '25', String(btn)]
      : ['click', '--repeat', String(amount), '--delay', '25', String(btn)]
    await this.xdotool(args, ctx)
    return OK_RESULT
  }

  private async type(params: Record<string, unknown>, ctx: NodeCommandContext): Promise<unknown> {
    const text = stringOf(params, 'text', true)!
    if (this.platform === 'windows') {
      // Encode text as base64 so Unicode / Chinese survives PowerShell argument parsing without quoting issues.
      const b64 = Buffer.from(text, 'utf8').toString('base64')
      // Use Win32 SendInput style unicode key events via a small C# helper compiled at runtime when needed.
      const unicodeScript = `${PS_ADD_TYPES}
if (-not ([System.Management.Automation.PSTypeName]'FamType').Type) {
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class FamType {
  [StructLayout(LayoutKind.Sequential)] public struct MOUSEINPUT { public int dx; public int dy; public uint mouseData; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }
  [StructLayout(LayoutKind.Sequential)] public struct KEYBDINPUT { public ushort wVk; public ushort wScan; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }
  [StructLayout(LayoutKind.Sequential)] public struct HARDWAREINPUT { public uint uMsg; public ushort wParamL; public ushort wParamH; }
  [StructLayout(LayoutKind.Explicit)] public struct INPUT {
    [FieldOffset(0)] public uint type;
    [FieldOffset(8)] public MOUSEINPUT mi;
    [FieldOffset(8)] public KEYBDINPUT ki;
    [FieldOffset(8)] public HARDWAREINPUT hi;
  }
  [DllImport("user32.dll", SetLastError=true)] public static extern uint SendInput(uint n, INPUT[] inputs, int size);
  private static void SendOne(INPUT input) {
    uint sent = SendInput(1, new INPUT[] { input }, Marshal.SizeOf(typeof(INPUT)));
    if (sent != 1) throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error(), "SendInput failed");
  }
  public static void Type(string s) {
    foreach (char ch in s) {
      SendOne(new INPUT { type = 1, ki = new KEYBDINPUT { wScan = ch, dwFlags = 0x0004, time = 0, dwExtraInfo = IntPtr.Zero } });
      SendOne(new INPUT { type = 1, ki = new KEYBDINPUT { wScan = ch, dwFlags = 0x0004 | 0x0002, time = 0, dwExtraInfo = IntPtr.Zero } });
      System.Threading.Thread.Sleep(8);
    }
  }
}
"@
}
$text = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String(${psQuote(b64)}))
try { [FamType]::Type($text) } catch { [Console]::Error.Write($_.Exception.Message); exit 1 }
`
      await this.powershell(unicodeScript, ctx)
      return OK_RESULT
    }
    await this.xdotool(['type', '--delay', '12', '--', text], ctx)
    return OK_RESULT
  }

  private async key(params: Record<string, unknown>, ctx: NodeCommandContext): Promise<unknown> {
    const keys = stringOf(params, 'keys', true)!
    if (this.platform === 'windows') {
      const normalized = toSendKeys(keys)
      const script = `${PS_ADD_TYPES}
[System.Windows.Forms.SendKeys]::SendWait(${psQuote(normalized)})
`
      await this.powershell(script, ctx)
      return OK_RESULT
    }
    await this.xdotool(['key', '--clearmodifiers', translateKeys(keys)], ctx)
    return OK_RESULT
  }

  private async windowList(ctx: NodeCommandContext, support: ComputerSupport): Promise<unknown> {
    if (this.platform === 'windows') {
      const script = `${PS_ADD_TYPES}
$rows = @()
foreach ($p in Get-Process | Where-Object { $_.MainWindowTitle -and $_.MainWindowHandle -ne 0 }) {
  $rows += @{ title = $p.MainWindowTitle; app = $p.ProcessName; id = [int64]$p.MainWindowHandle }
}
[Console]::Out.Write((@{windows=$rows} | ConvertTo-Json -Compress -Depth 4))
`
      const r = await this.powershell(script, ctx)
      const raw = textOf(r.stdout).trim()
      try {
        const parsed = JSON.parse(raw.split(/\r?\n/).filter(Boolean).pop() || '{}')
        return { windows: Array.isArray(parsed.windows) ? parsed.windows : (parsed.windows ? [parsed.windows] : []) }
      } catch {
        return { windows: [] }
      }
    }
    const wmctrl = this.which('wmctrl')
    if (wmctrl) {
      const r = await this.runChecked(wmctrl, ['-lp'], ctx)
      const windows = textOf(r.stdout).split(/\r?\n/).map((line) => line.trim()).filter(Boolean).map((line) => {
        const parts = line.split(/\s+/)
        const title = parts.slice(4).join(' ')
        let app = ''
        const pid = parts[2] || ''
        if (/^\d+$/.test(pid)) {
          try { app = readFileSync(`/proc/${pid}/comm`, 'utf8').trim() } catch { /* process vanished */ }
        }
        if (!app) app = parts[3] || ''
        return { id: parts[0], app, title }
      })
      return { windows }
    }
    const xdotool = this.which('xdotool') || support.windowTool
    if (xdotool) {
      const r = await this.xdotool(['search', '--onlyvisible', '--name', ''], ctx)
      const ids = textOf(r.stdout).split(/\s+/).filter(Boolean)
      const windows: Array<Record<string, unknown>> = []
      for (const id of ids.slice(0, 200)) {
        try {
          const n = await this.xdotool(['getwindowname', id], ctx)
          const title = textOf(n.stdout).trim()
          if (title) windows.push({ id, title })
        } catch { /* window vanished */ }
      }
      return { windows }
    }
    throw new NodeCommandError('unsupported', 'no window listing tool available (install wmctrl or xdotool)')
  }

  private async windowFocus(params: Record<string, unknown>, ctx: NodeCommandContext, support: ComputerSupport): Promise<unknown> {
    const app = stringOf(params, 'app', true)!
    if (this.platform === 'windows') {
      const script = `${PS_ADD_TYPES}
$target = ${psQuote(app)}
$p = Get-Process | Where-Object { $_.MainWindowTitle -and ($_.MainWindowTitle -like "*$target*" -or $_.ProcessName -like "*$target*") } | Select-Object -First 1
if (-not $p) { [Console]::Error.Write("window not found: $target"); exit 1 }
[void][FamNative]::ShowWindow($p.MainWindowHandle, 9)
[void][FamNative]::SetForegroundWindow($p.MainWindowHandle)
`
      await this.powershell(script, ctx)
      return OK_RESULT
    }
    if (support.windowTool === 'xdotool' || this.which('xdotool')) {
      for (const flag of ['--class', '--classname', '--name']) {
        try {
          await this.xdotool(['search', '--onlyvisible', flag, app, 'windowactivate', '--sync'], ctx)
          return OK_RESULT
        } catch { /* try next matcher */ }
      }
    }
    const wmctrl = this.which('wmctrl')
    if (wmctrl) {
      await this.runChecked(wmctrl, ['-a', app], ctx)
      return OK_RESULT
    }
    throw new NodeCommandError('unsupported', 'no window focus tool available (install wmctrl or xdotool)')
  }

  private async readScreen(command: string, params: Record<string, unknown>, ctx: NodeCommandContext): Promise<unknown> {
    if (this.platform === 'windows') {
      const text = String(params.text || '')
      const role = String(params.role || '')
      const limit = Math.max(1, Math.min(200, Math.round(Number(params.limit) || 50)))
      const script = `${PS_ADD_TYPES}
try {
  Add-Type -AssemblyName UIAutomationClient
  Add-Type -AssemblyName UIAutomationTypes
  $root = [System.Windows.Automation.AutomationElement]::RootElement
  $nodes = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
  $out = @()
  foreach ($n in $nodes) {
    $cur = $n.Current
    if ($cur.Name -or $cur.ControlType.ProgrammaticName) {
      $x = 0; $y = 0; $w = 0; $h = 0
      try {
        $rect = $cur.BoundingRectangle
        if (-not [double]::IsInfinity($rect.X) -and -not [double]::IsInfinity($rect.Y)) {
          $x = [int]($rect.X + ($rect.Width / 2))
          $y = [int]($rect.Y + ($rect.Height / 2))
          $w = [int]$rect.Width
          $h = [int]$rect.Height
        }
      } catch {}
      $out += @{ role = $cur.ControlType.ProgrammaticName; text = $cur.Name; id = $cur.AutomationId; x = $x; y = $y; width = $w; height = $h }
      if ($out.Count -ge ${limit * 5}) { break }
    }
  }
  [Console]::Out.Write((@{elements=$out} | ConvertTo-Json -Compress -Depth 4))
} catch {
  [Console]::Error.Write("accessibility unavailable: $($_.Exception.Message)")
  exit 2
}
`
      const r = await this.powershell(script, ctx)
      const raw = textOf(r.stdout).trim()
      let els: any[] = []
      try {
        const parsed = JSON.parse(raw.split(/\r?\n/).filter(Boolean).pop() || '{}')
        els = Array.isArray(parsed.elements) ? parsed.elements : (parsed.elements ? [parsed.elements] : [])
      } catch {
        els = []
      }
      els = els.map((e) => ({
        ...e,
        x: Number.isFinite(Number(e?.x)) ? Math.round(Number(e.x)) : 0,
        y: Number.isFinite(Number(e?.y)) ? Math.round(Number(e.y)) : 0,
        width: Number.isFinite(Number(e?.width)) ? Math.round(Number(e.width)) : 0,
        height: Number.isFinite(Number(e?.height)) ? Math.round(Number(e.height)) : 0,
      }))
      if (command === 'computer.find_element') {
        const found = els.filter((e) => (typeof e.text === 'string' && e.text.includes(text)) && (!role || String(e.role || '').includes(role))).slice(0, limit)
        return { elements: found, matches: found, count: found.length }
      }
      const result: Record<string, unknown> = { elements: els.slice(0, limit * 5), count: els.length }
      if (params.screenshot !== false && this.support().screenshot) {
        try {
          result.screenshot = await this.screenshot({}, ctx, this.support())
        } catch (e) {
          result.screenshot_error = e instanceof Error ? e.message : String(e)
        }
      }
      return result
    }
    throw new NodeCommandError('unsupported', 'screen reading / UI element search is not supported on this Linux build')
  }
}
