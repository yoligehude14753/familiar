// 干什么：给要真跳转的 node 单测补浏览器导航宿主桩（在 env-stub / dom-stub 之后、业务模块之前 import）。
// 为什么：R2 之后唯一的导航原语是 lib/router（docs/ui-remediation/CONTRACT.md §3、spec §3.2）——go / replaceRoute 走
// history.pushState，不再直接赋 location.hash。router 单例首次导航时从 window.history / window.location 取宿主
// （lib/router.ts 的 browserDeps），所以单测要断言地址栏，就得让 history 与 location.hash 指向同一条内存栈，
// 并在 pushState / replaceState / back / 赋 hash 时派发 popstate + hashchange，和浏览器里的语义一致。
// 怎么跑：不单独跑，由需要它的单测 import（放在其他 import 之前）。
// 需要：无。
const g = globalThis as any

/** 内存历史栈：最后一项 = 当前地址栏，states 与之一一对应（router 往 history.state 里写 __familiarSessionId / __familiarIdx） */
const stack: string[] = ['']
const states: unknown[] = [null]

/** 事件源：router 监听 popstate / hashchange，业务侧的 window.addEventListener('hashchange') 也接到这里 */
const events = new EventTarget()
const emit = (): void => { events.dispatchEvent(new Event('popstate')); events.dispatchEvent(new Event('hashchange')) }

g.addEventListener = (type: string, fn: (e: Event) => void, opts?: unknown) => events.addEventListener(type, fn as EventListener, opts as AddEventListenerOptions)
g.removeEventListener = (type: string, fn: (e: Event) => void, opts?: unknown) => events.removeEventListener(type, fn as EventListener, opts as AddEventListenerOptions)
g.dispatchEvent = (e: Event) => events.dispatchEvent(e)

g.location = {
  href: 'http://localhost/',
  get hash() { return stack[stack.length - 1] },
  /** 浏览器里赋 location.hash = 会压一条新历史并派发 hashchange（深链 / 外部跳转的效果） */
  set hash(value: string) {
    if (value === stack[stack.length - 1]) return
    stack.push(value); states.push(null); emit()
  },
}

g.history = {
  get state() { return states[states.length - 1] },
  get length() { return stack.length },
  pushState(state: unknown, _title: string, url?: string | null) {
    stack.push(url ?? stack[stack.length - 1]); states.push(state)
  },
  replaceState(state: unknown, _title: string, url?: string | null) {
    stack[stack.length - 1] = url ?? stack[stack.length - 1]; states[states.length - 1] = state
  },
  back() {
    if (stack.length <= 1) return
    stack.pop(); states.pop(); emit()
  },
}

/** 单测用：把历史栈整条换成 hashes（最后一项是当前 hash），并像浏览器那样通知一遍路由 */
export const navHost = {
  /** 地址栏历史栈（可读可写；最后一项 = 当前 hash）。router 已经接在上面，改完记得走 reset 才会通知 */
  stack,
  reset(...hashes: string[]): void {
    stack.splice(0, stack.length, ...hashes)
    states.splice(0, states.length, ...hashes.map(() => null))
    emit()
  },
}
export {}
