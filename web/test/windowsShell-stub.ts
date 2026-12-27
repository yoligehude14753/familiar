// 干什么：给 windowsShell.test.ts 装假的 Windows 壳（windows/src/preload.ts 挂的 webkit.messageHandlers.pam + __PAM_NATIVE__.platform='windows'），必须在 import bridge 之前 import。
// 怎么跑：被 windowsShell.test.ts 引用，不单独跑。
// 需要：先 import ./env-stub。
export const posted: Record<string, unknown>[] = []
const g = globalThis as any
g.webkit = { messageHandlers: { pam: { postMessage: (m: Record<string, unknown>) => { posted.push(m); return Promise.resolve(m.type === 'entry.custom.set' || m.type === 'session.save' ? { ok: true } : null) } } } }
g.__PAM_NATIVE__ = { platform: 'windows', node_id: 'win-1', session: null, capabilities: ['custom_entry', 'local_core', 'exec_mode_confirmation'] }
