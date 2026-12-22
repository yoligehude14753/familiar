// 干什么：给要 import 界面模块（components/ui 等）的 node 单测补 matchMedia / URL.createObjectURL 桩（在 env-stub 之后、业务模块之前 import）。
// 怎么跑：不单独跑，由需要它的单测 import。
// 需要：无。
const g = globalThis as any
g.matchMedia ??= () => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {}, addListener: () => {}, removeListener: () => {} })
URL.revokeObjectURL ??= () => {}
const el = () => ({ classList: { toggle: () => {}, add: () => {}, remove: () => {} }, style: { setProperty: () => {} }, setAttribute: () => {}, appendChild: () => {} })
g.document.documentElement ??= el()
g.document.createElement ??= el
g.document.head ??= el()
g.document.querySelector ??= () => null
export {}
