// 干什么：给 linuxShell.test.ts 装假的 Linux 壳（linux/，Electron：preload 挂的 webkit.messageHandlers.pam + __PAM_NATIVE__.platform='linux'），必须在 import bridge 之前 import。
// 怎么跑：被 linuxShell.test.ts 引用，不单独跑。
// 需要：先 import ./env-stub。
export const posted: Record<string, unknown>[] = []
const g = globalThis as any
g.webkit = { messageHandlers: { pam: { postMessage: (m: Record<string, unknown>) => { posted.push(m); return Promise.resolve(null) } } } }
g.__PAM_NATIVE__ = { platform: 'linux', node_id: 'linux-1', session: null, capabilities: ['local_core', 'share_check', 'update_on_connect'], firstOpen: true }
