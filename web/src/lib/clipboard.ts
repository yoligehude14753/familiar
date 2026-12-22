// 写剪贴板（media-chat-content MC-01）：点击当下同步 execCommand('copy')，WKWebView 加载局域网 http Core（非安全上下文，没有 navigator.clipboard）也能用；
// 不行再走 Clipboard API。用法：copyNow(纯文本, 可选 html)，必须在点击的同一次激活里调用（Safari / WKWebView 跨过 await 会拒）
// 依赖：浏览器 DOM；聊天整条复制、复制代码、产物页复制链接共用

/** 同步写入纯文本（有 html 时一并写 text/html）；成功 resolve，失败 reject */
export function copyNow(plain: string, html?: string): Promise<void> {
  const ta = document.createElement('textarea')
  ta.value = plain; ta.setAttribute('readonly', ''); ta.style.position = 'fixed'; ta.style.opacity = '0'
  // copy 事件里自己写数据：纯文本 + html 一次写进去（不写 html 时浏览器取选区里的纯文本）
  const onCopy = (e: ClipboardEvent) => {
    if (!e.clipboardData) return
    e.clipboardData.setData('text/plain', plain)
    if (html) e.clipboardData.setData('text/html', html)
    e.preventDefault()
  }
  const active = document.activeElement as HTMLElement | null
  document.body.appendChild(ta); ta.select()
  document.addEventListener('copy', onCopy)
  let ok = false
  try { ok = document.execCommand('copy') } catch { /* 下面再试 */ }
  document.removeEventListener('copy', onCopy)
  ta.remove(); active?.focus?.({ preventScroll: true })
  if (ok) return Promise.resolve()
  const cb = navigator.clipboard
  if (!cb) return Promise.reject(new Error('copy'))
  const CI = (window as unknown as { ClipboardItem?: typeof ClipboardItem }).ClipboardItem
  if (html && CI && cb.write) {
    return cb.write([new CI({ 'text/plain': new Blob([plain], { type: 'text/plain' }), 'text/html': new Blob([html], { type: 'text/html' }) })])
      .catch(() => cb.writeText(plain))
  }
  return cb.writeText(plain)
}
