// 读本机其他 AI 工具会话（agent-ingest.ts）和本机采集（ingest-host.ts：浏览记录、书签、文件）在壳里的接线：读盘在主进程，连 Core 的 WS 在页面里。
// 页面连上 Core 后发 pam:agent-ingest-ready → 开始一轮轮读；要调 Core 时发 pam:agent-rpc 给页面，页面（web lib/agentRelay.ts，只放行 agents.ingest.* 和 sources.register / publish / list）
// 转发后回 pam:agent-rpc-reply；页面收到的 agent.status / ingest.* 事件经 pam:ingest-event 转给本机采集。
import { ipcMain, IpcMainEvent, WebContents } from 'electron'
import { homedir } from 'node:os'
import { AgentIngestLoop, Call } from './agent-ingest'
import type { IngestHub } from './ingest-host'

const CALL_TIMEOUT_MS = 120_000

export function setupAgentIngest(o: { contents: () => WebContents | null; fromHost: (e: IpcMainEvent) => boolean; deviceId: () => string; ingest?: IngestHub }): AgentIngestLoop {
  let seq = 0
  const waiting = new Map<number, { resolve: (v: any) => void; reject: (e: Error) => void; timer: NodeJS.Timeout }>()

  const call: Call = (method, params) => {
    const wc = o.contents()
    if (!wc || wc.isDestroyed()) return Promise.reject(new Error('offline'))
    const id = ++seq
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => { waiting.delete(id); reject(new Error('timeout')) }, CALL_TIMEOUT_MS)
      waiting.set(id, { resolve, reject, timer })
      wc.send('pam:agent-rpc', { id, method, params })
    })
  }

  ipcMain.on('pam:agent-rpc-reply', (e, r: any) => {
    if (!o.fromHost(e)) return
    const w = waiting.get(r?.id)
    if (!w) return
    waiting.delete(r.id)
    clearTimeout(w.timer)
    if (r.ok) w.resolve(r.result)
    else w.reject(new Error(String(r.error || 'failed')))
  })

  const loop = new AgentIngestLoop(() => ({ call, deviceId: o.deviceId(), home: homedir(), env: process.env, log: (m) => console.warn(m) }))
  ipcMain.on('pam:agent-ingest-ready', (e) => {
    if (!o.fromHost(e)) return
    loop.start()
    o.ingest?.attach(call, o.deviceId)
    o.ingest?.start()
  })
  ipcMain.on('pam:ingest-event', (e, m: any) => {
    if (o.fromHost(e) && typeof m?.name === 'string') o.ingest?.noteEvent(m.name, m.payload)
  })
  return loop
}
