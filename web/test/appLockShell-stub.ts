// 干什么：给 appLockModule.test.ts 装一个 Mac 壳替身：声明 app_lock 能力、这台设备的应用锁开着（必须在 import bridge 之前执行）。
// 怎么跑：被 appLockModule.test.ts 引用，不单独跑。
// 需要：先 import './env-stub'。
const g = globalThis as any
g.webkit = { messageHandlers: { pam: { postMessage: (m: unknown) => g.__nativeReply?.(m) } } } // 用例设 __nativeReply 当原生回包
g.__PAM_NATIVE__ = { platform: 'macos', capabilities: ['app_lock'], app_lock_on: true }
export {}
