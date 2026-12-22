// 干什么：给 iosShell.test.ts 装假的 iPhone 壳（ios/Familiar 注入的 webkit.messageHandlers.pam + __PAM_NATIVE__.platform='ios'），必须在 import bridge 之前 import。
// 怎么跑：被 iosShell.test.ts 引用，不单独跑。
// 需要：先 import ./env-stub。
export const posted: Record<string, unknown>[] = []
const g = globalThis as any
g.webkit = { messageHandlers: { pam: { postMessage: (m: Record<string, unknown>) => { posted.push(m); return Promise.resolve(null) } } } }
g.__PAM_NATIVE__ = { platform: 'ios', node_id: 'ios-1', session: null, capabilities: ['app_lock', 'files', 'custom_entry', 'tab_order', 'appearance', 'share_code'] }
