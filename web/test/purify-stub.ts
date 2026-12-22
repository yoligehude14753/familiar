// 干什么：让 DOMPurify(window) 在 node 里能建出来（lib/format.ts 顶层要调 purify.addHook），好渲染带 markdown 的组件；只在 import 时补桩，不做真净化。
// 怎么跑：被 muteMenu.test.ts 引用，不单独跑。必须在 env-stub 之后、业务模块之前 import。
const g = globalThis as any
class El { cloneNode() { return new El() } get nextSibling() { return null } get parentNode() { return null } get childNodes() { return [] } }
g.Element ??= El
g.document ??= {}
Object.assign(g.document, { nodeType: 9, implementation: { createHTMLDocument: () => ({}) }, createElement: () => ({}), createNodeIterator: () => ({}), createTreeWalker: () => ({}) })
for (const k of ['DocumentFragment', 'HTMLTemplateElement', 'Node', 'NodeFilter', 'NamedNodeMap', 'HTMLFormElement', 'DOMParser']) g[k] ??= k === 'NodeFilter' ? {} : class {}
export {}
