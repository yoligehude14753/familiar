// soul.typing（proto/CONTRACT.md「soul 状态」，B:soul-engine）：输入框有内容且正在敲字时，每 typing_ping_ms 发一次 typing:true；
// 发送、清空、失焦、离开页面、页面切到后台（visibilitychange）时发一次 typing:false。Core 据此把形象切到 listening。形象的渲染与 soul.state 消费归 B:soul-avatar。
// 用法：const typing = useSoulTyping(sessionKey)；onChange 里 typing.input(text)；失焦 typing.stop()；发送前 typing.stop()
import { useEffect, useMemo } from 'react'
import { DRAFT, MAIN } from './chat'
import type { CoreClient } from './client'
import { useCore } from './core'
import { localTyping } from '../components/soul/store'

let pingMs = 3000 // hello_ok.soul.typing_ping_ms 下发；没收到用默认

export class SoulTyping {
  private last = 0
  private on = false
  constructor(private core: CoreClient, private sid: string | null) {}
  private send(typing: boolean) {
    localTyping(this.sid, typing) // 形象本地先切 listening，不等 Core（B:soul-avatar E6）
    const p: Record<string, unknown> = { typing }
    if (this.sid === DRAFT) return // 新旁聊草稿页还没有会话 id：只切本地形象（槽键 DRAFT，顶部形象在草稿页读这个槽），不发给 Core；Android 同（ChatViewModel.typing）
    if (this.sid) p.session_id = this.sid
    this.core.request('soul.typing', p, 5_000).catch(() => {})
  }
  input(text: string) {
    if (!text.trim()) return this.stop()
    const now = Date.now()
    if (!this.on || now - this.last >= pingMs) { this.on = true; this.last = now; this.send(true) }
  }
  stop() {
    if (!this.on) return
    this.on = false; this.last = 0
    this.send(false)
  }
}

export function useSoulTyping(sessionKey: string): SoulTyping {
  const core = useCore()
  const t = useMemo(() => new SoulTyping(core, sessionKey === MAIN ? null : sessionKey), [core, sessionKey])
  useEffect(() => core.on((e) => {
    if (e.event === '_connected') { const v = (e.payload as any)?.soul?.typing_ping_ms; if (typeof v === 'number' && v > 0) pingMs = v }
  }), [core])
  useEffect(() => {
    // 切到别的标签页、最小化、WKWebView 所在窗口退到后台：立刻发 typing:false，不等 Core 的 6 s 超时
    const hide = () => { if (document.visibilityState === 'hidden') t.stop() }
    document.addEventListener('visibilitychange', hide)
    window.addEventListener('pagehide', hide)
    return () => { document.removeEventListener('visibilitychange', hide); window.removeEventListener('pagehide', hide); t.stop() }
  }, [t])
  return t
}
