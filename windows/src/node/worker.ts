// DSH Agent Worker process supervisor for Windows / Linux nodes.
// Spawns `python -m pam.tools.subagent.agent_worker_client`, performs the Contract v1 stdio RPC proxy
// (`rpc` frames from worker → transport.rpc → `reply` frames back), and forwards project roots computed locally.
import { spawn, ChildProcess } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import * as os from 'node:os'
import { PassThrough } from 'node:stream'
import { workerRuntimeEnv, LocalModelOptions } from './local-model'

export interface WorkerTransportLike {
  rpc(id: string, method: string, params: Record<string, unknown>, timeoutMs?: number): Promise<unknown>
}

export interface AgentWorkerOptions {
  transport: WorkerTransportLike
  workerId: string
  workspace: string
  projectRoots?: Record<string, string>
  dshCommand?: string[]
  maxConcurrency?: number
  python?: string
  env?: Record<string, string>
  platform?: string
  localModel?: LocalModelOptions
  spawn?: (cmd: string, args: string[], opts: Record<string, unknown>) => ChildProcess
  onExit?: (code: number | null, signal: NodeJS.Signals | null) => void
  onLog?: (line: string) => void
  startTimeoutMs?: number
}

export interface WorkerState {
  running: boolean
  pid?: number
  requests: number
  startedAt?: number
}

function defaultSpawn(cmd: string, args: string[], opts: Record<string, unknown>): ChildProcess {
  const flags = getattrFlags()
  return spawn(cmd, args, { ...opts, ...flags })
}

function getattrFlags(): Record<string, unknown> {
  const flag = (process as unknown as { platform?: string }).platform === 'win32'
    ? 0x08000000 // CREATE_NO_WINDOW (available on Windows node builds)
    : 0
  return flag ? { creationflags: flag, windowsHide: true } : {}
}

function splitLines(onLine: (line: string) => void): PassThrough {
  const stream = new PassThrough()
  let buf = ''
  stream.on('data', (chunk: Buffer | string) => {
    buf += chunk.toString()
    for (;;) {
      const idx = buf.indexOf('\n')
      if (idx < 0) break
      let line = buf.slice(0, idx)
      buf = buf.slice(idx + 1)
      if (line.endsWith('\r')) line = line.slice(0, -1)
      if (line.length) onLine(line)
    }
    if (buf.length > 2 * 1024 * 1024) buf = ''
  })
  stream.on('end', () => {
    const rest = buf.trim()
    buf = ''
    if (rest) onLine(rest)
  })
  return stream
}

export class AgentWorkerProcess {
  private readonly opts: AgentWorkerOptions
  private child: ChildProcess | null = null
  private running = false
  private stopping = false
  private requests = 0
  private startedAt = 0
  private pending = new Set<Promise<void>>()
  private exitPromise: Promise<void> | null = null

  constructor(opts: AgentWorkerOptions) {
    this.opts = opts
  }

  status(): WorkerState {
    return {
      running: this.running,
      ...(this.child?.pid ? { pid: this.child.pid } : {}),
      requests: this.requests,
      ...(this.startedAt ? { startedAt: this.startedAt } : {}),
    }
  }

  async start(): Promise<void> {
    if (this.running) return
    const platform = this.opts.platform ?? process.platform
    const env: Record<string, string> = {
      ...(this.opts.env ?? workerRuntimeEnv({ ...(this.opts.localModel ?? {}), platform, nodeId: this.opts.workerId })),
      PYTHONUTF8: '1',
      PYTHONUNBUFFERED: '1',
    }
    const isWindows = platform === 'win32' || platform === 'windows'
    const python = this.opts.python
      || env.PAM_WORKER_PYTHON
      || (isWindows ? 'python.exe' : 'python3')
    const args = ['-m', 'pam.tools.subagent.agent_worker_client']
    const spawnFn = this.opts.spawn ?? defaultSpawn
    let child: ChildProcess
    try {
      child = spawnFn(python, args, {
        cwd: this.opts.workspace,
        env,
        stdio: ['pipe', 'pipe', 'pipe'],
        windowsHide: true,
      })
    } catch (e) {
      throw new Error(`failed to spawn agent worker: ${e instanceof Error ? e.message : String(e)}`)
    }
    this.child = child
    this.running = true
    this.stopping = false
    this.startedAt = Date.now()
    let stdoutBuffer = ''
    const onLine = (line: string) => {
      if (line.endsWith('\r')) line = line.slice(0, -1)
      if (!line) return
      let frame: any
      try { frame = JSON.parse(line) } catch { return }
      if (!frame || typeof frame !== 'object') return
      if (frame.type === 'rpc') {
        const task = this.handleRpc(frame)
        this.pending.add(task)
        void task.finally(() => { this.pending.delete(task) })
      } else if (frame.type === 'log' || frame.type === 'progress') {
        if (typeof frame.message === 'string') this.opts.onLog?.(frame.message.slice(0, 400))
      }
    }
    child.stdout?.on('data', (chunk: Buffer) => {
      stdoutBuffer += chunk.toString('utf8')
      for (;;) {
        const idx = stdoutBuffer.indexOf('\n')
        if (idx < 0) break
        const line = stdoutBuffer.slice(0, idx)
        stdoutBuffer = stdoutBuffer.slice(idx + 1)
        onLine(line)
      }
    })
    child.stderr?.on('data', () => { /* worker stderr never contains task bodies; keep quiet */ })
    child.on('exit', (code, signal) => {
      this.running = false
      this.child = null
      this.opts.onExit?.(code, signal)
    })
    child.on('error', () => {
      this.running = false
      this.child = null
    })
    const startFrame = {
      type: 'start',
      worker_id: this.opts.workerId,
      dsh_command: this.opts.dshCommand && this.opts.dshCommand.length ? this.opts.dshCommand : ['dsh'],
      workspace: this.opts.workspace,
      project_roots: this.opts.projectRoots ?? {},
      max_concurrency: this.opts.maxConcurrency ?? 1,
    }
    try {
      child.stdin?.write(JSON.stringify(startFrame) + '\n')
    } catch (e) {
      await this.stop()
      throw new Error(`failed to write worker start frame: ${e instanceof Error ? e.message : String(e)}`)
    }
  }

  private async handleRpc(frame: { id?: unknown; method?: unknown; params?: unknown }): Promise<void> {
    const id = frame.id
    const method = typeof frame.method === 'string' ? frame.method : ''
    const params = frame.params && typeof frame.params === 'object' && !Array.isArray(frame.params)
      ? frame.params as Record<string, unknown> : {}
    if (id === undefined || id === null || !method) return
    this.requests++
    const rpcId = `worker-${randomBytes(6).toString('hex')}`
    try {
      const result = await this.opts.transport.rpc(rpcId, method, params, 30_000)
      this.writeReply({ type: 'reply', id, ok: true, result: result ?? {} })
    } catch (e) {
      const err = e as { code?: unknown; message?: unknown; raw?: unknown }
      this.writeReply({
        type: 'reply', id, ok: false,
        error: {
          code: typeof err?.code === 'string' && err.code ? err.code : 'remote_error',
          message: typeof err?.message === 'string' ? err.message : (typeof err?.raw === 'string' ? err.raw : String(e)),
        },
      })
    }
  }

  private writeReply(frame: Record<string, unknown>): void {
    try {
      if (this.child?.stdin && !this.child.stdin.destroyed) {
        this.child.stdin.write(JSON.stringify(frame) + '\n')
      }
    } catch { /* exit race */ }
  }

  async stop(graceMs = 2000): Promise<void> {
    const child = this.child
    if (!child) {
      this.running = false
      return
    }
    this.stopping = true
    try {
      if (child.stdin && !child.stdin.destroyed) {
        child.stdin.write(JSON.stringify({ type: 'stop' }) + '\n')
        child.stdin.end()
      }
    } catch { /* ignore */ }
    const waitForExit = new Promise<void>((resolve) => {
      let settled = false
      const done = () => { if (!settled) { settled = true; resolve() } }
      child.once('exit', done)
      const timer = setTimeout(done, graceMs)
      if (typeof timer.unref === 'function') timer.unref()
      this.exitPromise = new Promise<void>((r) => { child.once('exit', () => { clearTimeout(timer); r() }) })
    })
    await waitForExit
    if (this.child || child.exitCode === null) {
      try { child.kill() } catch { /* ignore */ }
    }
    this.child = null
    this.running = false
    // Wait briefly for in-flight RPC proxying to settle (never reject tasks here).
    await Promise.allSettled([...this.pending])
  }

  /** Signal stop and schedule a forced kill without blocking the caller (logout ack must not wait for grace). */
  requestStop(graceMs = 500): void {
    const child = this.child
    if (!child) {
      this.running = false
      return
    }
    this.stopping = true
    try {
      if (child.stdin && !child.stdin.destroyed) {
        child.stdin.write(JSON.stringify({ type: 'stop' }) + '\n')
        child.stdin.end()
      }
    } catch { /* ignore */ }
    const timer = setTimeout(() => {
      if (this.child === child || child.exitCode === null) {
        try { child.kill() } catch { /* already gone */ }
      }
    }, Math.max(0, graceMs))
    if (typeof (timer as NodeJS.Timeout).unref === 'function') (timer as NodeJS.Timeout).unref()
    child.once('exit', () => { clearTimeout(timer) })
  }
}

export const AgentWorker = AgentWorkerProcess

// re-export to help tests that import line splitter helpers
export { splitLines }
