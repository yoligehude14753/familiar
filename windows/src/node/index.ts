// Windows / Linux desktop node service: node.register, invoke dispatch, computer_use + clipboard, project mappings,
// DSH Worker lifecycle and local model facts.
import { execFile } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import { existsSync, mkdirSync, statSync, statfsSync } from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import type { NativeCoreTransport } from '../transport/native-transport'
import type { NodePlatform } from '../transport/contract'
import type { LocalCore } from '../local-core'
import {
  ALL_NODE_COMMANDS, CLIPBOARD_COMMANDS, COMPUTER_COMMANDS, NODE_COMMAND_SPECS, NodeCommandContext, NodeCommandError,
  NodeCommandModule, NodeCommandSpec, toNodeCommandError,
} from './commands'
import { ClipboardModule } from './clipboard'
import { ComputerUseModule } from './computer-use'
import { advertisedCommands, findExecutable, mergePermissions, nodePermissions, nodePlatform, ProbeDeps } from './policy'
import { ProjectMapping, ProjectMappings, ProjectMappingOptions } from './project-mappings'
import { resolveLocalModelFacts, workerRuntimeEnv, LocalModelFacts } from './local-model'
import { AgentWorkerProcess, resolveWorkerMaxConcurrency, type WorkerTransportLike } from './worker'

export * from './commands'
export * from './policy'
export * from './clipboard'
export * from './computer-use'
export * from './project-mappings'
export * from './local-model'
export * from './worker'

export interface NodeServiceTransportLike extends WorkerTransportLike {
  setInvokeHandlers?(handlers: {
    onInvoke?: (frame: { id: string; command: string; params?: Record<string, unknown>; timeout_ms?: number }) =>
      Promise<{ ok: boolean; result?: unknown; error?: { code: string; message?: string } }>
    onCancel?: (id: string) => void
  }): void
}

export interface NodeServiceOptions {
  transport: NativeCoreTransport | NodeServiceTransportLike
  platform: NodePlatform | string
  nodeId: string | (() => string)
  displayName: string
  userData: string
  localCore: LocalCore | { layout?: any; url?: string; port?: number; bundled?: boolean; installed?: boolean; runtimeEnv?: () => Record<string, string>; pythonExecutable?: () => string; baseEnv?: Record<string, string | undefined> }
  modules?: NodeCommandModule[]
  probe?: ProbeDeps
  env?: Record<string, string | undefined>
  mappings?: ProjectMappings
  mappingOptions?: ProjectMappingOptions
  chooseDirectory?: () => Promise<string | null> | string | null
  workerTransport?: NodeServiceTransportLike
  workerSpawn?: any
  workerPython?: string
  workerDshCommand?: string[]
  workerMaxConcurrency?: number
  workerWorkspace?: string
}

const DEFAULT_NODE_SPECS: Record<string, NodeCommandSpec> = NODE_COMMAND_SPECS
const GIB = 1024 ** 3

export interface HardwareGpu {
  name: string
  vram_total_gb?: number
  vram_used_gb?: number
}

export interface HardwareInfo {
  ram_total_gb?: number
  ram_avail_gb?: number
  disk_total_gb?: number
  disk_free_gb?: number
  chip?: string
  cpu_cores?: number
  gpus?: HardwareGpu[]
  unified_memory?: boolean
}

export interface ProbeRunResult {
  code: number | null
  stdout: string | Buffer
  stderr?: string | Buffer
}

export interface HardwareProbeOptions {
  platform?: NodePlatform | string
  env?: Record<string, string | undefined>
  which?: (name: string) => string | undefined
  run?: (cmd: string, args: string[], opts: { timeoutMs: number }) => Promise<ProbeRunResult>
  totalmem?: () => number
  freemem?: () => number
  cpus?: () => Array<{ model?: string }>
  statfs?: (target: string) => unknown
  path?: string
  gpuTimeoutMs?: number
}

function round1(value: number): number {
  return Math.round(value * 10) / 10
}

function textOf(value: string | Buffer | undefined): string {
  if (value == null) return ''
  return Buffer.isBuffer(value) ? value.toString('utf8') : String(value)
}

function finiteNumber(value: unknown, minimum = 0): number | undefined {
  if (typeof value === 'boolean' || value == null || (typeof value === 'string' && !value.trim())) return undefined
  const n = typeof value === 'number' ? value : Number(String(value).trim())
  if (!Number.isFinite(n) || n < minimum) return undefined
  return n
}

function withProbeTimeout<T>(promise: Promise<T>, timeoutMs: number): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    let settled = false
    const timer = setTimeout(() => {
      if (settled) return
      settled = true
      reject(Object.assign(new Error('GPU probe timeout'), { code: 'ETIMEDOUT' }))
    }, timeoutMs)
    promise.then((value) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      resolve(value)
    }, (error) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      reject(error)
    })
  })
}

function defaultProbeRun(cmd: string, args: string[], timeoutMs: number): Promise<ProbeRunResult> {
  return new Promise<ProbeRunResult>((resolve, reject) => {
    execFile(cmd, args, {
      timeout: timeoutMs, windowsHide: true, maxBuffer: 1024 * 1024, encoding: 'utf8',
    }, (error, stdout) => {
      if (!error) resolve({ code: 0, stdout })
      else if (error.killed && error.signal === 'SIGTERM') resolve({ code: 124, stdout: '' })
      else reject(error)
    })
  })
}

function findWindowsNvidiaSmi(env: Record<string, string | undefined>): string | undefined {
  const candidates = [
    path.join(env.SystemRoot || 'C:\\Windows', 'System32', 'nvidia-smi.exe'),
    path.join(env.ProgramFiles || 'C:\\Program Files', 'NVIDIA Corporation', 'NVSMI', 'nvidia-smi.exe'),
  ]
  for (const candidate of candidates) {
    try { if (existsSync(candidate)) return candidate } catch { /* next */ }
  }
  return undefined
}

export function parseNvidiaSmiOutput(stdout: string): HardwareGpu[] {
  const out: HardwareGpu[] = []
  for (const raw of String(stdout || '').split(/\r?\n/)) {
    const line = raw.trim()
    if (!line) continue
    const parts = line.split(',').map((x) => x.trim())
    if (parts.length < 2) continue
    const usedText = parts.length >= 3 ? parts[parts.length - 1] : undefined
    const totalText = parts.length >= 3 ? parts[parts.length - 2] : parts[parts.length - 1]
    const name = (parts.length >= 3 ? parts.slice(0, parts.length - 2).join(', ') : parts[0]).trim()
    if (!name) continue
    const gpu: HardwareGpu = { name }
    const totalMiB = finiteNumber(totalText)
    const usedMiB = finiteNumber(usedText)
    if (totalMiB !== undefined && totalMiB > 0) gpu.vram_total_gb = round1(totalMiB / 1024)
    if (usedMiB !== undefined) gpu.vram_used_gb = round1(usedMiB / 1024)
    out.push(gpu)
  }
  return out
}

const WINDOWS_GPU_QUERY = 'Get-CimInstance Win32_VideoController | Select-Object Name,AdapterRAM | ConvertTo-Json -Compress'

function parseWindowsGpuOutput(stdout: string): HardwareGpu[] {
  const text = String(stdout || '').trim()
  if (!text) return []
  const out: HardwareGpu[] = []
  const parsed = JSON.parse(text) as unknown
  const rows = Array.isArray(parsed) ? parsed : [parsed]
  for (const row of rows) {
    if (!row || typeof row !== 'object') continue
    const item = row as { Name?: unknown; name?: unknown; AdapterRAM?: unknown; adapterRam?: unknown }
    const rawName = item.Name ?? item.name
    const name = typeof rawName === 'string' ? rawName.trim() : ''
    if (!name) continue
    const gpu: HardwareGpu = { name }
    const bytes = finiteNumber(item.AdapterRAM ?? item.adapterRam)
    if (bytes !== undefined && bytes > 0) gpu.vram_total_gb = round1(bytes / GIB)
    out.push(gpu)
  }
  const real = out.filter((g) => !/virtual\s+display|microsoft\s+basic\s+display/i.test(g.name))
  return real.length ? real : out
}

/** 没有探测工具时省略 GPU。命令超时或失败时记录原因，Windows 仍可继续查询系统显卡。 */
export async function probeGpus(o: HardwareProbeOptions = {}): Promise<HardwareGpu[]> {
  const platform = nodePlatform(o.platform ?? process.platform)
  const env = o.env ?? process.env
  const which = o.which ?? ((name: string) => findExecutable(name, env, platform))
  const timeoutMs = typeof o.gpuTimeoutMs === 'number' && o.gpuTimeoutMs > 0 ? o.gpuTimeoutMs : 2000
  const run = o.run ?? ((cmd: string, args: string[], opts: { timeoutMs: number }) => defaultProbeRun(cmd, args, opts.timeoutMs))
  async function probe(source: string, cmd: string, args: string[], parse: (s: string) => HardwareGpu[]) {
    try {
      const result = await withProbeTimeout(run(cmd, args, { timeoutMs }), timeoutMs)
      if (result.code === 124) console.warn(`[pam-node] GPU ${source} timeout (${timeoutMs} ms)`)
      else if (result.code !== 0) console.warn(`[pam-node] GPU ${source} failed: exit ${result.code}`)
      else {
        const rows = parse(textOf(result.stdout))
        if (!rows.length) console.warn(`[pam-node] GPU ${source} failed: no usable rows`)
        return rows
      }
    } catch (error) {
      if ((error as NodeJS.ErrnoException)?.code === 'ETIMEDOUT') console.warn(`[pam-node] GPU ${source} timeout (${timeoutMs} ms)`)
      else console.warn(`[pam-node] GPU ${source} failed:`, error instanceof Error ? error.message : String(error))
    }
    return []
  }
  const smi = which('nvidia-smi') || (platform === 'windows' ? findWindowsNvidiaSmi(env) : undefined)
  if (smi) {
    const rows = await probe('nvidia-smi', smi, ['--query-gpu=name,memory.total,memory.used', '--format=csv,noheader,nounits'], parseNvidiaSmiOutput)
    if (rows.length) return rows
  }
  if (platform === 'windows') {
    const ps = which('powershell.exe') || which('powershell') || which('pwsh.exe') || which('pwsh')
    if (ps) return probe('PowerShell', ps, ['-NoProfile', '-NonInteractive', '-Command', WINDOWS_GPU_QUERY], parseWindowsGpuOutput)
  }
  return []
}

/** 采集本机真实硬件：内存 / 磁盘 / CPU / 芯片 / GPU；采不到的项省略，不编数字。 */
export async function collectHardware(o: HardwareProbeOptions = {}): Promise<HardwareInfo> {
  const out: HardwareInfo = {}
  const totalmem = o.totalmem ?? (() => os.totalmem())
  const freemem = o.freemem ?? (() => os.freemem())
  const cpus = o.cpus ?? (() => os.cpus())
  try {
    const total = finiteNumber(totalmem())
    if (total !== undefined && total > 0) out.ram_total_gb = round1(total / GIB)
  } catch { /* ignore */ }
  try {
    const free = finiteNumber(freemem())
    if (free !== undefined) out.ram_avail_gb = round1(free / GIB)
  } catch { /* ignore */ }
  let cpuRows: Array<{ model?: string }> = []
  try {
    const got = cpus()
    if (Array.isArray(got)) cpuRows = got
  } catch { cpuRows = [] }
  if (cpuRows.length > 0) out.cpu_cores = cpuRows.length
  const chip = typeof cpuRows[0]?.model === 'string' ? cpuRows[0].model.trim() : ''
  if (chip) out.chip = chip
  try {
    const target = o.path ?? (typeof os.homedir === 'function' ? os.homedir() : process.cwd())
    const raw = (o.statfs ?? ((p: string) => statfsSync(p)))(target) as {
      bsize?: number | bigint; blocks?: number | bigint; bavail?: number | bigint; bfree?: number | bigint
    }
    const bsize = finiteNumber(raw?.bsize)
    const blocks = finiteNumber(raw?.blocks)
    const freeBlocks = finiteNumber(raw?.bavail ?? raw?.bfree)
    if (bsize !== undefined && blocks !== undefined && blocks > 0) {
      const total = bsize * blocks
      if (Number.isFinite(total) && total > 0) out.disk_total_gb = round1(total / GIB)
      if (freeBlocks !== undefined) out.disk_free_gb = round1((bsize * freeBlocks) / GIB)
    }
  } catch { /* ignore */ }
  out.unified_memory = false
  try {
    const gpus = await probeGpus(o)
    if (gpus.length) out.gpus = gpus
  } catch (error) { console.warn('[pam-node] GPU detection failed:', error) }
  return out
}

/** 本机真实存在的 dsh 命令（PATH 或 ~/.local/bin）；找不到就不启动 DSH Worker，避免登记空能力。 */
export function detectDshCommand(o: {
  env?: Record<string, string | undefined>
  platform?: NodePlatform | string
  home?: string
  which?: (name: string) => string | undefined
} = {}): string | undefined {
  const platform = nodePlatform(o.platform ?? process.platform)
  const env = o.env ?? process.env
  const home = o.home ?? env.HOME ?? env.USERPROFILE ?? os.homedir()
  const explicit = (env.PAM_DSH_BIN || env.DSH_BIN || '').trim()
  if (explicit) {
    try { if (statSync(explicit).isFile()) return explicit } catch { return undefined }
  }
  const homeCandidates = platform === 'windows'
    ? [path.join(home, '.local', 'bin', 'dsh.exe'), path.join(home, '.local', 'bin', 'dsh.cmd'), path.join(home, '.local', 'bin', 'dsh')]
    : [path.join(home, '.local', 'bin', 'dsh')]
  for (const candidate of homeCandidates) {
    if (!existsSync(candidate)) continue
    try { if (statSync(candidate).isFile()) return candidate } catch { /* next */ }
  }
  const which = o.which ?? ((name: string) => findExecutable(name, env, platform))
  if (platform === 'windows') return which('dsh.cmd') || which('dsh.exe') || which('dsh')
  return which('dsh')
}

export class NodeService {
  private readonly transport: NodeServiceTransportLike
  private readonly platform: NodePlatform
  private nodeIdProvider: () => string
  private readonly displayName: string
  private readonly userData: string
  private readonly localCore: NodeServiceOptions['localCore']
  private readonly modules: NodeCommandModule[]
  private readonly probe: ProbeDeps
  private readonly mappings: ProjectMappings
  private worker: AgentWorkerProcess | null = null
  private started = false
  private registered = false
  private inflight = new Map<string, AbortController>()
  private rpcCounter = 0
  private workerRestartTimer: NodeJS.Timeout | null = null
  private workerRestartDelay = 200
  private workerStopped = false

  constructor(o: NodeServiceOptions) {
    this.transport = o.transport
    this.platform = nodePlatform(o.platform)
    this.nodeIdProvider = typeof o.nodeId === 'function' ? o.nodeId : () => o.nodeId as string
    this.displayName = o.displayName
    this.userData = o.userData
    this.localCore = o.localCore
    const env = o.env ?? process.env
    this.probe = { ...(o.probe ?? {}), env: o.probe?.env ?? env, platform: this.platform }
    this.modules = o.modules ?? [
      new ComputerUseModule({ platform: this.platform, env, which: this.probe.which }),
      new ClipboardModule(),
    ]
    this.mappings = o.mappings ?? new ProjectMappings({
      userData: this.userData,
      ...(o.chooseDirectory ? { chooseDirectory: o.chooseDirectory } : {}),
      ...(o.mappingOptions ?? {}),
    })
    this.workerSpawn = o.workerSpawn
    this.workerPython = o.workerPython
    this.workerDshCommand = o.workerDshCommand
    this.workerMaxConcurrency = o.workerMaxConcurrency
    this.workerWorkspace = o.workerWorkspace
    this.workerTransport = o.workerTransport
    this.installInvokeHandlers()
  }

  setNodeId(nodeId: string | (() => string)): void {
    this.nodeIdProvider = typeof nodeId === 'function' ? nodeId : () => nodeId
  }

  private currentNodeId(): string {
    return this.nodeIdProvider()
  }

  private installInvokeHandlers(): void {
    if (!this.transport.setInvokeHandlers) return
    this.transport.setInvokeHandlers({
      onInvoke: async (frame) => {
        const controller = new AbortController()
        this.inflight.set(frame.id, controller)
        try {
          if (frame.timeout_ms && frame.timeout_ms > 0) {
            const timer = setTimeout(() => controller.abort(), frame.timeout_ms)
            if (typeof (timer as NodeJS.Timeout).unref === 'function') (timer as NodeJS.Timeout).unref()
          }
          const result = await this.invoke(frame.command, frame.params ?? {}, controller.signal)
          return { ok: true, result }
        } catch (e) {
          const err = toNodeCommandError(e)
          return { ok: false, error: { code: err.code, message: err.message } }
        } finally {
          this.inflight.delete(frame.id)
        }
      },
      onCancel: (id) => {
        const ctrl = this.inflight.get(id)
        if (ctrl) ctrl.abort()
      },
    })
  }

  commandSpecs(): NodeCommandSpec[] {
    const advertised = new Set<string>()
    for (const m of this.modules) {
      const names = m.advertised ? m.advertised() : m.specs().map((s) => s.name)
      for (const n of names) advertised.add(n)
    }
    // Policy probe filters computer commands when the platform session cannot execute them.
    const platformAdvertised = new Set(advertisedCommands(this.platform, this.probe))
    const out: NodeCommandSpec[] = []
    const seen = new Set<string>()
    for (const m of this.modules) {
      for (const spec of m.specs()) {
        if (!advertised.has(spec.name) || !platformAdvertised.has(spec.name) || seen.has(spec.name)) continue
        seen.add(spec.name)
        out.push(spec)
      }
    }
    return out
  }

  commandNames(): string[] {
    return this.commandSpecs().map((s) => s.name)
  }

  permissions() {
    return mergePermissions(this.modules)
  }

  private async register(): Promise<void> {
    const commands = this.commandSpecs()
    let hardware: HardwareInfo | undefined
    try {
      hardware = await collectHardware({
        platform: this.platform,
        env: this.probe.env,
        ...(this.probe.which ? { which: this.probe.which } : {}),
      })
    } catch {
      hardware = undefined
    }
    this.rpcCounter++
    const id = `node-register-${this.rpcCounter}`
    await this.transport.rpc(id, 'node.register', {
      node_id: this.currentNodeId(),
      display_name: this.displayName,
      platform: this.platform,
      commands,
      permissions: this.permissions(),
      ...(hardware ? { hardware } : {}),
    })
    this.registered = true
  }

  async start(): Promise<void> {
    this.started = true
    await this.register()
  }

  async stop(): Promise<void> {
    this.started = false
    this.registered = false
    this.workerStopped = true
    if (this.workerRestartTimer) { clearTimeout(this.workerRestartTimer); this.workerRestartTimer = null }
    this.workerRestartDelay = 200
    for (const [, ctrl] of this.inflight) {
      try { ctrl.abort() } catch { /* ignore */ }
    }
    this.inflight.clear()
    const w = this.worker
    this.worker = null
    if (w) {
      if (typeof (w as { requestStop?: (graceMs?: number) => void }).requestStop === 'function') {
        w.requestStop(500)
      } else {
        void w.stop().catch(() => { /* best effort */ })
      }
    }
  }

  async invoke(command: string, params: Record<string, unknown>, signal: AbortSignal): Promise<unknown> {
    if (!command || typeof command !== 'string') throw new NodeCommandError('bad_request', 'command is required')
    const specs = this.commandSpecs()
    const spec = specs.find((s) => s.name === command)
    if (!spec) {
      const known = ALL_NODE_COMMANDS.includes(command as (typeof ALL_NODE_COMMANDS)[number])
      if (known) throw new NodeCommandError('unsupported', `${command} is not available in this platform/session`)
      throw new NodeCommandError('no_command', `unknown command ${command}`)
    }
    const module = this.modules.find((m) => m.specs().some((s) => s.name === command))
    if (!module) throw new NodeCommandError('no_command', `no module provides ${command}`)
    const ctx: NodeCommandContext = { signal, timeoutMs: spec.timeout_ms }
    try {
      return await module.run(command, params ?? {}, ctx)
    } catch (e) {
      throw toNodeCommandError(e)
    }
  }

  // ------------------------------------------------------------------ projects
  async projects(): Promise<Array<{ project_id: string; name: string; path: string }>> {
    return this.mappings.list().map((p) => ({ project_id: p.project_id, name: p.name, path: p.path }))
  }

  async addProject(projectPath?: string): Promise<{ project_id: string; name: string; path: string } | null> {
    const hadWorker = !!this.worker
    const beforeRoots = JSON.stringify(this.mappings.roots())
    const hit = await this.mappings.add(projectPath)
    if (!hit) return null
    if (hadWorker && JSON.stringify(this.mappings.roots()) !== beforeRoots) await this.restartWorker()
    return { project_id: hit.project_id, name: hit.name, path: hit.path }
  }

  async removeProject(projectId: string): Promise<boolean> {
    const hadWorker = !!this.worker
    const removed = this.mappings.remove(projectId)
    if (removed && hadWorker) await this.restartWorker()
    return removed
  }

  private async restartWorker(): Promise<void> {
    if (!this.worker) return
    await this.stopAgentWorker()
    await this.startAgentWorker()
  }

  projectMappings(): ProjectMapping[] {
    return this.mappings.list()
  }

  localModel(): LocalModelFacts {
    return resolveLocalModelFacts({
      platform: this.platform,
      localCore: this.localCore as any,
      env: this.probe.env,
      nodeId: this.currentNodeId(),
      coreUrl: (this.localCore as { url?: string }).url,
    })
  }

  // ------------------------------------------------------------------ agent worker
  async startAgentWorker(): Promise<void> {
    const transport = this.workerTransport ?? this.transport
    if (transport.canSendRpc?.() === false) return
    this.workerStopped = false
    if (this.worker) return
    if (this.workerRestartTimer) { clearTimeout(this.workerRestartTimer); this.workerRestartTimer = null }
    const localCore = this.localCore as { layout?: any; runtimeEnv?: () => Record<string, string>; pythonExecutable?: () => string; url?: string }
    const platform = this.platform
    const home = localCore?.layout?.home ?? path.join(this.userData, 'worker')
    const workspace = this.workerWorkspace ?? path.join(home, 'workspace')
    try { mkdirSync(workspace, { recursive: true }) } catch { /* worker start will report errors */ }
    const workerEnv = workerRuntimeEnv({
      platform,
      localCore: localCore as any,
      env: this.probe.env ?? process.env,
      nodeId: this.currentNodeId(),
      coreUrl: localCore?.url,
    })
    let python = this.workerPython
    if (!python && typeof localCore?.pythonExecutable === 'function') {
      try { python = localCore.pythonExecutable() || undefined } catch { python = undefined }
    }
    const dsh = this.workerDshCommand && this.workerDshCommand.length ? this.workerDshCommand : ['dsh']
    const maxConcurrency = this.workerMaxConcurrency ?? resolveWorkerMaxConcurrency({
      env: this.probe.env ?? process.env,
      platform,
    })
    const processRunner = new AgentWorkerProcess({
      transport,
      workerId: this.currentNodeId(),
      workspace,
      projectRoots: this.mappings.roots(),
      dshCommand: dsh,
      maxConcurrency,
      ...(python ? { python } : {}),
      env: workerEnv,
      platform,
      ...(this.workerSpawn ? { spawn: this.workerSpawn } : {}),
      onExit: () => { this.handleWorkerExit(processRunner) },
    })
    this.worker = processRunner
    try {
      await processRunner.start()
      this.workerRestartDelay = 200
    } catch (e) {
      if (this.worker === processRunner) this.worker = null
      throw e
    }
  }

  async stopAgentWorker(): Promise<void> {
    this.workerStopped = true
    if (this.workerRestartTimer) { clearTimeout(this.workerRestartTimer); this.workerRestartTimer = null }
    this.workerRestartDelay = 200
    const w = this.worker
    this.worker = null
    if (w) await w.stop()
  }

  private async unregisterAgentWorker(runner: AgentWorkerProcess): Promise<void> {
    try {
      await runner.unregister()
    } catch (e) {
      console.warn('[pam-node] agent worker unregister failed:', e instanceof Error ? e.message : String(e))
    }
  }

  private handleWorkerExit(runner: AgentWorkerProcess): void {
    if (this.worker !== runner) return
    this.worker = null
    if ((this.workerTransport ?? this.transport).canSendRpc?.() === false) return
    void this.unregisterAgentWorker(runner).then(() => this.scheduleWorkerRestart())
  }

  private scheduleWorkerRestart(): void {
    if (this.workerStopped || this.worker || this.workerRestartTimer || (this.workerTransport ?? this.transport).canSendRpc?.() === false) return
    const delay = this.workerRestartDelay
    this.workerRestartDelay = Math.min(30_000, Math.max(200, delay * 2))
    this.workerRestartTimer = setTimeout(() => {
      this.workerRestartTimer = null
      if (this.worker || this.workerStopped) return
      void this.startAgentWorker().catch((e) => {
        console.warn('[pam-node] agent worker restart failed:', e instanceof Error ? e.message : String(e))
        if (!this.workerStopped) this.scheduleWorkerRestart()
      })
    }, delay)
  }

  agentWorkerState() {
    return this.worker?.status() ?? { running: false, requests: 0 }
  }

  private workerSpawn?: any
  private workerPython?: string
  private workerDshCommand?: string[]
  private workerMaxConcurrency?: number
  private workerWorkspace?: string
  private workerTransport?: NodeServiceTransportLike

  setWorkerOptions(o: {
    spawn?: any
    python?: string
    dshCommand?: string[]
    maxConcurrency?: number
    workspace?: string
    transport?: NodeServiceTransportLike
  }): void {
    this.workerSpawn = o.spawn ?? this.workerSpawn
    this.workerPython = o.python ?? this.workerPython
    this.workerDshCommand = o.dshCommand ?? this.workerDshCommand
    this.workerMaxConcurrency = o.maxConcurrency ?? this.workerMaxConcurrency
    this.workerWorkspace = o.workspace ?? this.workerWorkspace
    this.workerTransport = o.transport ?? this.workerTransport
  }
}

// keep imports referenced for downstream builds / tests
void COMPUTER_COMMANDS
void CLIPBOARD_COMMANDS
void nodePermissions
void DEFAULT_NODE_SPECS
void randomBytes
void os
