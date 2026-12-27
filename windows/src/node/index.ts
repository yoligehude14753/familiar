// Windows / Linux desktop node service: node.register, invoke dispatch, computer_use + clipboard, project mappings,
// DSH Worker lifecycle and local model facts.
import { randomBytes } from 'node:crypto'
import { mkdirSync } from 'node:fs'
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
import { advertisedCommands, mergePermissions, nodePermissions, nodePlatform, ProbeDeps } from './policy'
import { ProjectMapping, ProjectMappings, ProjectMappingOptions } from './project-mappings'
import { resolveLocalModelFacts, workerRuntimeEnv, LocalModelFacts } from './local-model'
import { AgentWorkerProcess } from './worker'

export * from './commands'
export * from './policy'
export * from './clipboard'
export * from './computer-use'
export * from './project-mappings'
export * from './local-model'
export * from './worker'

export interface NodeServiceTransportLike {
  rpc(id: string, method: string, params: Record<string, unknown>, timeoutMs?: number): Promise<unknown>
  setInvokeHandlers?(handlers: {
    onInvoke?: (frame: { id: string; command: string; params?: Record<string, unknown>; timeout_ms?: number }) =>
      Promise<{ ok: boolean; result?: unknown; error?: { code: string; message?: string } }>
    onCancel?: (id: string) => void
  }): void
}

export interface NodeServiceOptions {
  transport: NativeCoreTransport | NodeServiceTransportLike
  platform: NodePlatform | string
  nodeId: string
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

export class NodeService {
  private readonly transport: NodeServiceTransportLike
  private readonly platform: NodePlatform
  private readonly nodeId: string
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

  constructor(o: NodeServiceOptions) {
    this.transport = o.transport
    this.platform = nodePlatform(o.platform)
    this.nodeId = o.nodeId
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
    this.rpcCounter++
    const id = `node-register-${this.rpcCounter}`
    await this.transport.rpc(id, 'node.register', {
      node_id: this.nodeId,
      display_name: this.displayName,
      platform: this.platform,
      commands,
      permissions: this.permissions(),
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
      nodeId: this.nodeId,
      coreUrl: (this.localCore as { url?: string }).url,
    })
  }

  // ------------------------------------------------------------------ agent worker
  async startAgentWorker(): Promise<void> {
    if (this.worker) return
    const localCore = this.localCore as { layout?: any; runtimeEnv?: () => Record<string, string>; pythonExecutable?: () => string; url?: string }
    const platform = this.platform
    const home = localCore?.layout?.home ?? path.join(this.userData, 'worker')
    const workspace = this.workerWorkspace ?? path.join(home, 'workspace')
    try { mkdirSync(workspace, { recursive: true }) } catch { /* worker start will report errors */ }
    const workerEnv = workerRuntimeEnv({
      platform,
      localCore: localCore as any,
      env: this.probe.env ?? process.env,
      nodeId: this.nodeId,
      coreUrl: localCore?.url,
    })
    let python = this.workerPython
    if (!python && typeof localCore?.pythonExecutable === 'function') {
      try { python = localCore.pythonExecutable() || undefined } catch { python = undefined }
    }
    const dsh = this.workerDshCommand && this.workerDshCommand.length ? this.workerDshCommand : ['dsh']
    const transport = this.workerTransport ?? (this.transport as unknown as AgentWorkerProcess['opts']['transport'])
    const processRunner = new AgentWorkerProcess({
      transport,
      workerId: this.nodeId,
      workspace,
      projectRoots: this.mappings.roots(),
      dshCommand: dsh,
      maxConcurrency: this.workerMaxConcurrency ?? 1,
      ...(python ? { python } : {}),
      env: workerEnv,
      platform,
      ...(this.workerSpawn ? { spawn: this.workerSpawn } : {}),
      onExit: () => { if (this.worker === processRunner) this.worker = null },
    })
    this.worker = processRunner
    await processRunner.start()
  }

  async stopAgentWorker(): Promise<void> {
    const w = this.worker
    this.worker = null
    if (w) await w.stop()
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
