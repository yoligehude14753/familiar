// 干什么：dictationWeb.test.ts 用的假浏览器本机识别（SpeechRecognition + processLocally）和能发事件的 document；必须在 import dictation 之前 import。
// 怎么跑：被 dictationWeb.test.ts 引用，不单独跑。
// 需要：无。
import './env-stub'

const g = globalThis as any
const docSubs: Record<string, (() => void)[]> = {}
g.document = { hidden: false, visibilityState: 'visible', addEventListener: (k: string, f: () => void) => { (docSubs[k] ??= []).push(f) }, removeEventListener: () => {} }
/** 把页面切到后台 / 前台 */
export function setHidden(h: boolean) { g.document.hidden = h; g.document.visibilityState = h ? 'hidden' : 'visible'; (docSubs.visibilitychange ?? []).forEach((f) => f()) }

/** 测试控制：available() 回什么、install() 成不成，install 要等 release() 才回 */
export const sr = { avail: 'available' as string, installOk: true, made: 0, last: null as FakeSR | null, release: null as null | (() => void) }

export class FakeSR {
  static async available() { return sr.avail }
  static install() { return new Promise<boolean>((res) => { sr.release = () => res(sr.installOk) }) }
  lang = ''; interimResults = false; continuous = false
  onresult: ((ev: unknown) => void) | null = null
  onerror: ((ev: unknown) => void) | null = null
  onend: (() => void) | null = null
  started = false; stopped = false; aborted = false
  constructor() { sr.made++; sr.last = this }
  start() { this.started = true }
  /** 真浏览器停了以后才回最后结果和 onend；这里不回，用来测等不到最终结果 */
  stop() { this.stopped = true }
  abort() { this.aborted = true }
  say(text: string, isFinal = false) { this.onresult?.({ resultIndex: 0, results: [Object.assign([{ transcript: text }], { isFinal })] }) }
  end() { this.onend?.() }
}
Object.defineProperty(FakeSR.prototype, 'processLocally', { value: false, writable: true })
g.SpeechRecognition = FakeSR
