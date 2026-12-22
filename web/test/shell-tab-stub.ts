// 干什么：tabOrderShell.test.ts 用的 Mac 壳替身：messageHandlers.pam 记下发给壳的消息；__PAM_NATIVE__.tab_order 是壳里存的顺序，
// 本地址 localStorage 里另有一份不同的（模拟换线路后的地址）。在 env-stub 之后、业务模块之前 import。
// 怎么跑：被 tabOrderShell.test.ts 引用，不单独跑。
export const posted: unknown[] = []
const g = globalThis as any
g.webkit = { messageHandlers: { pam: { postMessage: (m: unknown) => { posted.push(m); return Promise.resolve(null) } } } }
g.__PAM_NATIVE__ = { tab_order: ['chat', 'feed', 'goals', 'artifacts', 'inspiration'] }
localStorage.setItem('pam.tab_order', JSON.stringify(['chat', 'inspiration', 'feed']))
