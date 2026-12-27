// 读本机其他 AI 工具会话（agent-ingest.ts）和本机采集（ingest-host.ts：浏览记录、书签、文件）在壳里的接线：读盘 / 本机 worker 在主进程，连 Core 的 WS 在页面里。
// 页面连上 Core 后发 pam:agent-ingest-ready → 开始 central transcript plan/diff/push 与本机 annual worker/aggregate；要调 Core 时发 pam:agent-rpc 给页面，
// 页面（web lib/agentRelay.ts，只放行 agent ingest 的 plan/diff/push/aggregate 和 sources.register / publish / list）转发后回 pam:agent-rpc-reply；
// 本机解析状态（含 runtime_missing / local_parser_unavailable）经 pam:agent-ingest-status 发给页面；
// 页面收到的 agent.status / ingest.* 事件经 pam:ingest-event 转给本机采集；退出时停循环、杀在跑的本机 worker 并清掉待回包。
import { app, ipcMain, IpcMainEvent, WebContents } from 'electron'
import { homedir } from 'node:os'
import { join } from 'node:path'
import { AgentIngestLoop, Call } from './agent-ingest'
import type { Deps, IngestStatus, RuntimeSelector, SpawnFn } from './agent-ingest'
import { defaultHome, defaultRuntimeDir, type CoreLayout } from './local-core'
import type { IngestHub } from './ingest-host'

const CALL_TIMEOUT_MS = 120_000

export type AgentIngestHostOptions = {
  contents: () => WebContents | null
  fromHost: (e: IpcMainEvent) => boolean
  deviceId: () => string
  ingest?: IngestHub
  /** 以下为测试 / 不同运行时的注入点：默认从包内 Core 与机器本地 Runtime 目录算 */
  layout?: CoreLayout
  runtime?: string
  runtimeDir?: string
  runtimeSelector?: RuntimeSelector
  coreSrc?: string
  diarySrc?: string
  home?: string
  env?: Record<string, string | undefined>
  platform?: 'windows' | 'linux'
  nodePlatform?: NodeJS.Platform
  timeoutMs?: number
  sleep?: (ms: number) => Promise<void>
  spawnImpl?: SpawnFn
  log?: (msg: string) => void
  onStatus?: (status: IngestStatus) => void
}

function hostLayout(o: AgentIngestHostOptions): CoreLayout {
  if (o.layout) return o.layout
  const platform = o.nodePlatform ?? process.platform
  const env = o.env ?? process.env
  const runtime = o.runtime ?? env.PAM_CORE_RUNTIME ?? (
    app.isPackaged ? join(process.resourcesPath, 'Core') : join(__dirname, '..', 'resources', 'Core')
  )
  return {
    runtime,
    home: env.PAM_HOME || defaultHome(homedir(), platform),
    platform,
    runtimeDir: o.runtimeDir ?? defaultRuntimeDir(platform, env),
  }
}

export function setupAgentIngest(o: AgentIngestHostOptions): AgentIngestLoop {
  let seq = 0
  const waiting = new Map<number, { resolve: (v: any) => void; reject: (e: Error) => void; timer: NodeJS.Timeout }>()

  const call: Call = (method, params) => {
    const wc = o.contents()
    if (!wc || wc.isDestroyed()) return Promise.reject(new Error('offline'))
    const id = ++seq
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => { waiting.delete(id); reject(new Error('timeout')) }, CALL_TIMEOUT_MS)
      waiting.set(id, { resolve, reject, timer })
      try {
        wc.send('pam:agent-rpc', { id, method, params })
      } catch {
        waiting.delete(id)
        clearTimeout(timer)
        reject(new Error('offline'))
      }
    })
  }

  const onReply = (e: IpcMainEvent, r: any): void => {
    if (!o.fromHost(e)) return
    const w = waiting.get(r?.id)
    if (!w) return
    waiting.delete(r.id)
    clearTimeout(w.timer)
    if (r.ok) w.resolve(r.result)
    else w.reject(new Error(String(r.error || 'failed')))
  }
  ipcMain.on('pam:agent-rpc-reply', onReply)

  let layout: CoreLayout | null = null
  const getLayout = (): CoreLayout => {
    if (!layout) layout = hostLayout(o)
    return layout
  }

  const sendStatus = (status: IngestStatus): void => {
    o.onStatus?.(status)
    const wc = o.contents()
    if (wc && !wc.isDestroyed()) {
      try { wc.send('pam:agent-ingest-status', status) } catch { /* 页面刚销毁 */ }
    }
  }

  const deps = (): Deps => ({
    call,
    deviceId: o.deviceId(),
    home: o.home ?? homedir(),
    env: o.env ?? process.env,
    platform: o.platform,
    nodePlatform: o.nodePlatform ?? process.platform,
    layout: getLayout(),
    runtime: o.runtime,
    runtimeDir: o.runtimeDir,
    coreSrc: o.coreSrc,
    diarySrc: o.diarySrc,
    runtimeSelector: o.runtimeSelector,
    timeoutMs: o.timeoutMs,
    sleep: o.sleep,
    spawnImpl: o.spawnImpl,
    log: o.log ?? ((m) => console.warn(m)),
    onStatus: sendStatus,
  })

  const loop = new AgentIngestLoop(deps)
  ipcMain.on('pam:agent-ingest-ready', (e) => {
    if (!o.fromHost(e)) return
    loop.start()
    o.ingest?.attach(call, o.deviceId)
    o.ingest?.start()
  })
  ipcMain.on('pam:ingest-event', (e, m: any) => {
    if (o.fromHost(e) && typeof m?.name === 'string') o.ingest?.noteEvent(m.name, m.payload)
  })

  let cleaned = false
  const cleanup = (): void => {
    if (cleaned) return
    cleaned = true
    loop.stop()
    for (const [id, w] of waiting) {
      clearTimeout(w.timer)
      waiting.delete(id)
      w.reject(new Error('offline'))
    }
    ipcMain.removeListener('pam:agent-rpc-reply', onReply)
  }
  try { app.once('will-quit', cleanup) } catch { /* 非 Electron 环境（单测） */ }
  return loop
}
