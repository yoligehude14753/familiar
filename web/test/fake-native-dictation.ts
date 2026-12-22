// 干什么：dictationNative.test.ts 用的假 Mac 壳听写桥（webkit.messageHandlers.pam + pamNative.dictation 回推）；必须在 import dictation 之前 import。
// 怎么跑：被 dictationNative.test.ts 引用，不单独跑。
// 需要：无。
import './env-stub'

const g = globalThis as any
/** 页面发给壳的每条消息；dictation.start 要等测试调 answer() 才回（模拟权限框还开着） */
export const shell = { sent: [] as { type: string }[], answer: null as null | ((r: unknown) => void), status: { available: true } as unknown }
g.__PAM_NATIVE__ = { platform: 'macos', capabilities: ['dictation', 'mic'] }
g.webkit = { messageHandlers: { pam: { postMessage: (m: { type: string }) => {
  shell.sent.push(m)
  if (m.type === 'dictation.start') return new Promise((res) => { shell.answer = res })
  if (m.type === 'dictation.status') return Promise.resolve(shell.status)
  return Promise.resolve(null)
} } } }
g.pamNative = {}
/** 壳推一条识别事件 */
export const push = (e: Record<string, unknown>) => g.pamNative.dictation(e)
export const sentTypes = () => shell.sent.map((m) => m.type)
