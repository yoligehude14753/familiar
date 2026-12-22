// 干什么：dictationCore.test.ts / dictationNative.test.ts 用的假 Core 连接（CoreLink：request / sendBinary / on）和假麦克风；
//   handlers 里按方法名给回话（返回 Promise，测试自己决定什么时候 resolve / reject），emit 模拟 Core 推来的事件。
// 怎么跑：被上面两个测试引用，不单独跑。
// 需要：无。
import type { CoreLink } from '../src/lib/dictation'

export class FakeLink implements CoreLink {
  reqs: { method: string; params: any }[] = []
  bin: Uint8Array[] = []
  connected = true
  handlers: Record<string, (p: any) => Promise<any>> = {}
  private ls = new Set<(e: { event: string; payload?: any }) => void>()
  /** 和真 CoreClient 一样：给了 timeoutMs 且到点没回，就以 code=timeout 拒绝 */
  request(method: string, params: Record<string, unknown> = {}, timeoutMs?: number) {
    this.reqs.push({ method, params })
    const reply = this.handlers[method]?.(params) ?? Promise.resolve({})
    if (!timeoutMs) return reply
    return new Promise<any>((resolve, reject) => {
      const timer = setTimeout(() => reject({ code: 'timeout' }), timeoutMs)
      reply.then((v) => { clearTimeout(timer); resolve(v) }, (e) => { clearTimeout(timer); reject(e) })
    })
  }
  sendBinary(b: Uint8Array) { if (!this.connected) return false; this.bin.push(b); return true }
  on(l: (e: { event: string; payload?: any }) => void) { this.ls.add(l); return () => { this.ls.delete(l) } }
  emit(event: string, payload?: any) { this.ls.forEach((l) => l({ event, payload })) }
  methods() { return this.reqs.map((r) => r.method) }
}

/** 一个手动控制的 Promise */
export function deferred<T = any>() {
  let resolve!: (v: T) => void, reject!: (e: unknown) => void
  const p = new Promise<T>((a, b) => { resolve = a; reject = b })
  return { p, resolve, reject }
}

/** 假麦克风：cb 是页面给的取样回调（测试用它塞音频），stopped 数停了几次 */
export const mic = { cb: null as null | ((x: Float32Array) => void), stopped: 0, opened: 0, rate: 48000, error: null as null | { name: string } }
export async function openFakeMic(cb: (x: Float32Array) => void) {
  mic.opened++
  if (mic.error) throw mic.error
  mic.cb = cb
  let off = false // 真麦克风句柄的 stop 也是幂等的
  return { rate: mic.rate, stop() { if (!off) { off = true; mic.stopped++ } } }
}
/** 一段 100 ms 的 48 kHz 假音频 */
export const chunk = () => Float32Array.from({ length: 4800 }, (_, i) => Math.sin(i / 20) * 0.5)
