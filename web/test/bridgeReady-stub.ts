// 干什么：给 bridgeReady.test.ts 装假的 macOS 原生桥和已注入的会话（必须在 import bridge 之前 import）。
// 怎么跑：被 bridgeReady.test.ts 引用，不单独跑。
// 需要：先 import ./env-stub。
export const posted: Record<string, unknown>[] = []
const g = globalThis as any
g.webkit = { messageHandlers: { pam: { postMessage: (m: Record<string, unknown>) => { posted.push(m); return Promise.resolve(null) } } } }
g.__PAM_NATIVE__ = { session: { base: 'http://core', node_id: 'mac-1', access_token: 'a1', refresh_token: 'r1', saved_at: 1 } }
