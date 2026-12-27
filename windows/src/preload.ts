import { contextBridge, ipcRenderer } from 'electron'

// 页面脚本跑之前就要在：web lib/bridge.ts 模块加载时读 __PAM_NATIVE__.session / node_id
// init 整包原样交给页面（bridge.ts nativeInit），update_status 连 reason 一起过去：off 的原因码（dev_build / no_channel /
// disabled / Core 的 no_update_service reason）在这一层不读字段、不改写，页面才能分清「没有更新服务」和「检查失败」
const init = ipcRenderer.sendSync('pam:native-init')
if (init) contextBridge.exposeInMainWorld('__PAM_NATIVE__', init)

// 模拟 macOS webkit.messageHandlers.pam 接口
contextBridge.exposeInMainWorld('webkit', {
  messageHandlers: {
    pam: {
      postMessage: (message: any) => {
        return ipcRenderer.invoke('pam:bridge', message)
      }
    }
  }
})

// 不能占 window.pamNative：contextBridge 挂的属性只读，web lib/bridge.ts 加载时要给它赋值（原生 → 页面回调）
contextBridge.exposeInMainWorld('pamWindows', {
  getMorningOptInDone: async (): Promise<boolean> => {
    const result = await ipcRenderer.invoke('pam:morning-get')
    return result?.done || false
  },
  setMorningOptInDone: async (): Promise<void> => {
    await ipcRenderer.invoke('pam:morning-set')
  },
  // 重新配置设备：清除本地会话和标记
  reconfigureClearLocal: async (): Promise<{ ok: boolean; error?: string }> => {
    return ipcRenderer.invoke('pam:reconfigure-clear')
  },
  // 读本机其他 AI 工具的会话（壳 agent-ingest.ts）：壳要调 Core 时经页面转发 plan / diff / push / aggregate 与本机采集（web lib/agentRelay.ts）
  onAgentRpc: (handler: (m: { method: string; params: Record<string, unknown> }) => Promise<unknown>) => {
    ipcRenderer.removeAllListeners('pam:agent-rpc')
    ipcRenderer.on('pam:agent-rpc', async (_e, m: { id: number; method: string; params: Record<string, unknown> }) => {
      try {
        ipcRenderer.send('pam:agent-rpc-reply', { id: m.id, ok: true, result: await handler({ method: m.method, params: m.params }) })
      } catch (err: any) {
        ipcRenderer.send('pam:agent-rpc-reply', { id: m.id, ok: false, error: String(err?.code || err?.message || err) })
      }
    })
  },
  agentIngestReady: () => ipcRenderer.send('pam:agent-ingest-ready'),
  // 主进程报本机解析状态（runtime_missing / local_parser_unavailable / ok 等）：页面只读，不反向写
  onAgentIngestStatus: (handler: (status: { status: string; state?: string; reason?: string }) => void) => {
    ipcRenderer.removeAllListeners('pam:agent-ingest-status')
    ipcRenderer.on('pam:agent-ingest-status', (_e, status: { status: string; state?: string; reason?: string }) => {
      try { handler(status) } catch { /* 页面回调抛错不影响主进程 */ }
    })
  },
  // 本机采集（壳 ingest-host.ts）要的 Core 事件：有没有进行中的回合、开关 / 整源删除、「立即同步」
  ingestEvent: (name: string, payload: unknown) => ipcRenderer.send('pam:ingest-event', { name, payload }),
  // Unified Native Transport Bridge v1 pushes (contract native_to_page messages). The page's window.pamNative
  // callbacks subscribe here (Electron main additionally invokes them via executeJavaScript for bootstrap compatibility).
  onTransportEvent: (handler: (e: any) => void) => listenPush('event', handler),
  onTransportState: (handler: (s: any) => void) => listenPush('state', handler),
  onTransportHello: (handler: (h: any) => void) => listenPush('hello', handler),
  onTransportHttp: (handler: (d: any) => void) => listenPush('http', handler),
  onTransportWs: (handler: (d: any) => void) => listenPush('ws', handler),
  onTransportSession: (handler: (s: any) => void) => listenPush('session', handler),
  onOwnMachine: (handler: (e: any) => void) => listenPush('ownMachine', handler),
})

function listenPush(kind: string, handler: (payload: any) => void): void {
  const channel = `pam:transport-${kind}`
  ipcRenderer.removeAllListeners(channel)
  ipcRenderer.on(channel, (_e, payload) => {
    try { handler(payload) } catch { /* 页面回调抛错不影响主进程 */ }
  })
}
