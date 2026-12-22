// 顶层错误边界：渲染异常不再让整棵树卸载成白屏，居中显示「没加载出来 + 重试」（复用 ErrorState）。
// 另外处理部署后旧懒加载 chunk 不存在（Core 对缺失的 /assets/* 回 404）：vite:preloadError 或动态 import 失败时自动整页刷新一次，
// sessionStorage 记一次时间戳防止刷新循环（60 s 内不再自动刷，改为显示重试）。
import { Component, type ErrorInfo, type ReactNode } from 'react'
import { ErrorState } from './ui'
import { resetOnRoute, type BoundaryState } from '../lib/routeReset'

const KEY = 'pam.chunkReloadAt'
const WINDOW_MS = 60_000

const isChunkError = (e: unknown) => {
  const m = String((e as { message?: unknown })?.message ?? e ?? '')
  return /Failed to fetch dynamically imported module|error loading dynamically imported module|Importing a module script failed|Unable to preload CSS|ChunkLoadError|Loading chunk \S+ failed/i.test(m)
}

/** 自动刷新一次；60 s 内已经刷过就返回 false（交给错误页的重试按钮） */
function reloadOnce(): boolean {
  try {
    const last = Number(sessionStorage.getItem(KEY) || 0)
    if (Date.now() - last < WINDOW_MS) return false
    sessionStorage.setItem(KEY, String(Date.now()))
  } catch { return false }
  location.reload()
  return true
}

export function installChunkReload() {
  window.addEventListener('vite:preloadError', (ev) => { if (reloadOnce()) ev.preventDefault() })
  window.addEventListener('unhandledrejection', (ev) => { if (isChunkError(ev.reason)) reloadOnce() })
}

const here = () => (typeof location === 'undefined' ? '' : location.hash)

export class AppErrorBoundary extends Component<{ children: ReactNode }, BoundaryState> {
  state: BoundaryState = { failed: false, at: '' }
  static getDerivedStateFromError() { return { failed: true, at: here() } }
  private onRoute = () => this.setState((s) => resetOnRoute(s, here()))
  componentDidMount() { window.addEventListener('hashchange', this.onRoute) }
  componentWillUnmount() { window.removeEventListener('hashchange', this.onRoute) }
  componentDidCatch(error: unknown, info: ErrorInfo) {
    if (isChunkError(error) && reloadOnce()) return
    console.error('[AppErrorBoundary]', error, info.componentStack)
  }
  render() {
    if (!this.state.failed) return this.props.children
    return (
      <main className="app-crash">
        <ErrorState onRetry={() => { try { sessionStorage.removeItem(KEY) } catch { /* 隐私模式不可写，直接刷新 */ } location.reload() }} />
      </main>
    )
  }
}
