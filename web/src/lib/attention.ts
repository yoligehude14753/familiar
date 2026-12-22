// 用户是不是真在看这个页面（bugs-0.3.9.3 MN1）：已读判定、前台不弹通知都以它为准。
// macOS 壳里以原生推来的为准（Shell.pushAttention：App 活跃 + 主窗口是 key window + 没被挡住 + 没最小化 + 应用锁没锁），
// 因为 WKWebView 在窗口被挡住或 App 不在前台时 visibilityState 仍是 visible、hasFocus 也不可靠；
// 浏览器里用 visibilityState === 'visible' 且 document.hasFocus()。
type Env = { win?: object; doc?: { visibilityState?: string; hasFocus?: () => boolean } }

export function attending(env: Env = { win: globalThis.window, doc: globalThis.document }): boolean {
  const a = (env.win as { __pamAttention?: unknown } | undefined)?.__pamAttention
  if (typeof a === 'boolean') return a
  const d = env.doc
  if (!d) return false
  return d.visibilityState === 'visible' && (typeof d.hasFocus !== 'function' || d.hasFocus())
}

/** 看 / 不看可能变了（原生推送、切标签页、窗口得失焦点）时调 cb；返回取消订阅 */
export function onAttentionChange(cb: () => void): () => void {
  const wins = ['pam-attention', 'focus', 'blur'] as const
  wins.forEach((e) => window.addEventListener(e, cb))
  document.addEventListener('visibilitychange', cb)
  return () => {
    wins.forEach((e) => window.removeEventListener(e, cb))
    document.removeEventListener('visibilitychange', cb)
  }
}
