// Windows 壳读本机其他 AI 工具的会话（windows/src/agent-ingest.ts）和本机采集（windows/src/ingest-host.ts：浏览记录、书签、文件）：读盘 / 本机解析在壳的主进程，连 Core 的 WS 在页面里。
// 壳要调 Core 时经这里转一次，只放行 agent 会话摄取的 plan / diff / push / aggregate 和 sources.register / publish / list（proto/CONTRACT.md「其他 agent 会话摄取」「数据摄取」）；
// 每次连上 Core 告诉壳可以开始读；本机采集要的几个事件（有没有进行中的回合、开关 / 整源删除、立即同步）转给壳。
import { isElectronShell } from './bridge'

type Req = (method: string, params?: Record<string, unknown>) => Promise<unknown>
export const RELAY_METHODS = new Set(['agents.ingest.plan', 'agents.ingest.diff', 'agents.ingest.push', 'agents.ingest.aggregate', 'sources.register', 'sources.publish', 'sources.list'])
export const RELAY_EVENTS = new Set(['agent.status', 'ingest.updated', 'ingest.sync_requested'])

let current: Req | null = null
let installed = false

/** 壳发来的一次调用：不在白名单的、还没连上 Core 的都拒 */
export async function relayCall(req: Req | null, m: { method?: unknown; params?: unknown }): Promise<unknown> {
  if (typeof m?.method !== 'string' || !RELAY_METHODS.has(m.method)) throw new Error('forbidden')
  if (!req) throw new Error('offline')
  const params = m.params && typeof m.params === 'object' && !Array.isArray(m.params) ? (m.params as Record<string, unknown>) : {}
  return req(m.method, params)
}

/** client.ts 每次 hello_ok 后调 */
export function onAgentRelayConnected(req: Req) {
  current = req
  if (!isElectronShell()) return
  const w = (window as any).pamWindows
  if (!w?.onAgentRpc || !w?.agentIngestReady) return  // 旧壳没有这个能力
  if (!installed) {
    installed = true
    w.onAgentRpc((m: { method?: unknown; params?: unknown }) => relayCall(current, m))
  }
  w.agentIngestReady()
}

/** client.ts 收到每个事件都调：壳本机采集要的那几个转过去（旧壳没有 ingestEvent 就不转） */
export function relayEvent(f: { event?: unknown; payload?: unknown }) {
  if (typeof f?.event !== 'string' || !RELAY_EVENTS.has(f.event) || !isElectronShell()) return
  const w = (window as any).pamWindows
  if (typeof w?.ingestEvent === 'function') w.ingestEvent(f.event, f.payload ?? {})
}
