// 干什么：给要模拟「窗口失焦 / 回到前台」的单测装一个能派发的 window 事件表和可改的 document.hasFocus（在 env-stub 之前 import）。
// 怎么跑：不单独跑，由需要它的单测 import。
// 需要：无。
const g = globalThis as any
const on = new Map<string, Set<() => void>>()
g.window ??= g
g.addEventListener = (k: string, f: () => void) => { if (!on.has(k)) on.set(k, new Set()); on.get(k)!.add(f) }
g.removeEventListener = (k: string, f: () => void) => { on.get(k)?.delete(f) }
g.matchMedia ??= () => ({ matches: false, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }) // components/ui 引的主题 / 悬停检测在加载时就读
let focused = true
const el = () => ({ classList: { add() {}, remove() {}, toggle() {}, contains: () => false }, style: { setProperty() {} }, dataset: {}, setAttribute() {}, getAttribute: () => null })
g.document ??= { addEventListener: (k: string, f: () => void) => g.addEventListener(k, f), visibilityState: 'visible', hidden: false, hasFocus: () => focused,
  documentElement: el(), body: el(), querySelector: () => null, createElement: el }
/** 切窗口：改 hasFocus 并派发 blur / focus */
export function setFocused(v: boolean) { focused = v; for (const f of on.get(v ? 'focus' : 'blur') ?? []) f() }
