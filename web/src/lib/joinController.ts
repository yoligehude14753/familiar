// 加入的唯一入口：扫码、粘贴、手填、深链预填后点「连接」都只能经这里发起 joinWithLink（lib/join.ts）。
// 它持有「本次加入」的状态（idle → joining → done / failed）：同一时间只跑一个，joining / done 时再来的请求直接忽略，failed 后可以重试；
// 页面卸掉（dispose）后到达的结果丢掉不回调；扫码取景这类子来源用 openScope() 拿一个作用域，关掉作用域后它那边迟到的异步结果（读剪贴板等）不能再发起加入。
// 页面离开后停止提交候选会话。已送达 Core 的一次性加入码可能已被消费。
import { useEffect, useRef, useState } from 'react'
import { findJoinLink, joinWithLink, parseJoinLink } from './join'
import type { StoredSession } from './bridge'

export type JoinPhase = 'idle' | 'joining' | 'done' | 'failed'
export type JoinOutcome = { kind: 'done'; link: string; session: StoredSession } | { kind: 'failed'; link: string; error: unknown }
export type JoinRunner = (link: string) => Promise<StoredSession>

export type JoinControllerOptions = {
  /** 真正去加入；只给测试注入假的 */
  join?: JoinRunner
  onPhase?: (phase: JoinPhase) => void
  onSettled?: (outcome: JoinOutcome) => void
}

/** 某个来源（一次扫码取景）的作用域：关掉后，这个来源迟到的结果一律丢弃 */
export type JoinScope = {
  readonly signal: AbortSignal
  /** 发起加入；作用域已关、控制器已卸、或已有加入在进行 / 已成功时返回 false */
  request: (link: string) => boolean
  /** 等一个异步读取（如剪贴板）；等到时作用域已关就返回 null */
  read: <Value>(reader: (signal: AbortSignal) => Promise<Value>) => Promise<Value | null>
  close: () => void
}

export class JoinController {
  private currentPhase: JoinPhase = 'idle'
  private active = true
  /** dispose 一次加一：旧一代发起的加入，结果回来时一代已过就丢掉 */
  private generation = 0
  private readonly openScopes = new Set<AbortController>()

  constructor(private readonly options: JoinControllerOptions = {}) {}

  get phase(): JoinPhase { return this.currentPhase }

  request(link: string): boolean {
    if (!this.active || this.currentPhase === 'joining' || this.currentPhase === 'done') return false
    const requestGeneration = this.generation
    this.setPhase('joining')
    const isCurrent = () => this.active && this.generation === requestGeneration
    const runJoin = this.options.join ?? ((value: string) => joinWithLink(value, undefined, { stillWanted: isCurrent }))
    void Promise.resolve().then(() => runJoin(link)).then(
      (session) => {
        if (!isCurrent()) return
        this.setPhase('done')
        this.options.onSettled?.({ kind: 'done', link, session })
      },
      (error: unknown) => {
        if (!isCurrent()) return
        this.setPhase('failed')
        this.options.onSettled?.({ kind: 'failed', link, error })
      },
    )
    return true
  }

  openScope(): JoinScope {
    const scopeAbort = new AbortController()
    // 不在这里看 active：StrictMode 下子组件的 effect 先于页面的 activate() 重跑，这时开的作用域不能一出生就是关的；卸掉后发起加入由 request 拦
    this.openScopes.add(scopeAbort)
    const close = () => { scopeAbort.abort(); this.openScopes.delete(scopeAbort) }
    return {
      signal: scopeAbort.signal,
      request: (link) => !scopeAbort.signal.aborted && this.request(link),
      read: async (reader) => {
        if (scopeAbort.signal.aborted) return null
        const value = await readUntilAborted(reader, scopeAbort.signal)
        return scopeAbort.signal.aborted ? null : value
      },
      close,
    }
  }

  /** 页面挂上（React StrictMode 会卸了再挂，所以能重新激活） */
  activate() { this.active = true }

  /** 页面卸掉：关掉所有作用域，进行中的加入结果不再回调 */
  dispose() {
    this.active = false
    this.generation += 1
    for (const scopeAbort of this.openScopes) scopeAbort.abort()
    this.openScopes.clear()
    if (this.currentPhase === 'joining') this.currentPhase = 'idle'
  }

  private setPhase(phase: JoinPhase) {
    this.currentPhase = phase
    this.options.onPhase?.(phase)
  }
}

/** reader 本身不认取消（如 navigator.clipboard.readText）时，取消一到就先返回 null，读取的结果到了也不用 */
function readUntilAborted<Value>(reader: (signal: AbortSignal) => Promise<Value>, signal: AbortSignal): Promise<Value | null> {
  return new Promise<Value | null>((resolve) => {
    const onAbort = () => resolve(null)
    signal.addEventListener('abort', onAbort, { once: true })
    reader(signal).then(
      (value) => { signal.removeEventListener('abort', onAbort); resolve(signal.aborted ? null : value) },
      () => { signal.removeEventListener('abort', onAbort); resolve(null) },
    )
  })
}

export const readClipboardText = (): Promise<string | null> => {
  try { return navigator.clipboard.readText().catch(() => null) } catch { return Promise.resolve(null) }
}

export type PasteResult = 'joining' | 'no_link' | 'ignored'
/** 「粘贴加入链接」：读剪贴板 → 有合法链接就经作用域发起加入。作用域在读取期间被关掉（用户点了取消 / 取景卸掉）= 'ignored'，什么都不做 */
export async function pasteJoinLink(scope: JoinScope, readText: () => Promise<string | null> = readClipboardText): Promise<{ result: PasteResult; link?: string }> {
  const clipboardText = await scope.read(() => readText())
  if (scope.signal.aborted) return { result: 'ignored' }
  const link = findJoinLink(clipboardText)
  if (!link || !parseJoinLink(link)) return { result: 'no_link' }
  return scope.request(link) ? { result: 'joining', link } : { result: 'ignored' }
}

/** 组件里用：返回控制器和是否正在加入；onSettled 每次渲染取最新的，卸掉后不会再被调 */
export function useJoinController(onSettled: (outcome: JoinOutcome) => void): { controller: JoinController; joining: boolean } {
  const onSettledRef = useRef(onSettled)
  onSettledRef.current = onSettled
  const [phase, setPhase] = useState<JoinPhase>('idle')
  const [controller] = useState(() => new JoinController({ onPhase: setPhase, onSettled: (outcome) => onSettledRef.current(outcome) }))
  useEffect(() => {
    controller.activate()
    return () => controller.dispose()
  }, [controller])
  return { controller, joining: phase === 'joining' }
}
