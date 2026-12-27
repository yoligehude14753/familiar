// 干什么：给 node 里跑的 web 单测补 window / localStorage 桩（必须最先 import，ES import 先于语句执行）。
// 怎么跑：不单独跑，由需要它的单测 import。
// 需要：无。
const mem = new Map<string, string>()
const ls = { getItem: (k: string) => mem.get(k) ?? null, setItem: (k: string, v: string) => { mem.set(k, v) }, removeItem: (k: string) => { mem.delete(k) }, key: () => null, length: 0 }
const g = globalThis as any
// Node 25 起默认暴露一个空的 Web Storage 全局（对象存在但没有 getItem/setItem），
// `??=` 会因为它“已有值”而不装桩，测试于是打到空壳上：这里必须无条件覆盖，
// 同时保留一个判断，将来 Node 若真实现了可用 Storage 也不至于把它踩掉。
if (typeof (g.localStorage as any)?.getItem !== 'function') g.localStorage = ls
const smem = new Map<string, string>()
g.sessionStorage ??= { getItem: (k: string) => smem.get(k) ?? null, setItem: (k: string, v: string) => { smem.set(k, v) }, removeItem: (k: string) => { smem.delete(k) }, clear: () => smem.clear(), key: (i: number) => Array.from(smem.keys())[i] ?? null, get length() { return smem.size } }
g.window ??= g
g.isSecureContext ??= true // 安全上下文（https / localhost）：lib/dictation 的 web / core 引擎只在这里可用
g.__PAM_LOCALE__ ??= 'zh'
g.__PAM_VERSION__ ??= '0.0.0-test'; g.__PAM_BUILD__ ??= ''; g.__PAM_NOTES__ ??= ''   // vite.config.ts define 的常量，node 里没有
g.addEventListener ??= () => {}; g.removeEventListener ??= () => {}; g.dispatchEvent ??= () => true
g.navigator ??= { userAgent: 'node', onLine: true }
// removeEventListener 必须一起给：lib/poll 的 startPoll 用 document.addEventListener 订可见性、取消时用
// document.removeEventListener 退订（lib/onboarding 的 watchInstall 包的就是它），少了这一个，单测一 stop() 就抛。
g.document ??= { addEventListener: () => {}, removeEventListener: () => {}, visibilityState: 'visible', hidden: false }
g.location ??= { href: 'http://localhost/', hash: '', search: '', protocol: 'http:', host: 'localhost', origin: 'http://localhost' }
export {}
