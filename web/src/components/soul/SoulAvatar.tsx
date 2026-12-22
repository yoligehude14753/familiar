// mili 的顶栏、角色面板和静态头像共用同一套图集与衣橱。
// live 跟随当前会话，idle 只播放待机，其余使用动作代表帧。
// 每次只下载当前造型和动作的一张横排 WebP，不把衣服作为动画时钟的依赖。
import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent } from 'react'
import { useRoute } from '../../lib/core'
import { pv, useAvatarPolicy } from './policy'
import { bubbleHold, display } from './reducer'
import { MAIN_SID, onCue, useSoulSlot } from './store'
import { resolveMotion, sheetUrl, tapGesture, type TaskCue } from './motion'
import { useTier } from './tier'
import { useWardrobe } from './wardrobe'
import './soul.css'

export type { TaskCue }
type AvatarProps = { size?: number; live?: boolean; idle?: boolean; sessionId?: string; onTap?: () => void; label?: string; className?: string; cue?: TaskCue; face?: string }

// 被其他窗口遮住的 WKWebView 不一定进入 document.hidden。
let nativeVisible = true
if (typeof window !== 'undefined') window.addEventListener('pam-native-visible', (e) => { nativeVisible = (e as CustomEvent).detail !== false })

function usePlayback(active: boolean) {
  const root = useRef<HTMLSpanElement>(null)
  const [paused, setPaused] = useState(false)
  useEffect(() => {
    if (!active) return
    let inView = true
    const update = () => setPaused(document.hidden || !inView || !nativeVisible)
    const observer = typeof IntersectionObserver === 'function' ? new IntersectionObserver(([entry]) => {
      inView = entry.isIntersecting
      update()
    }) : null
    if (root.current) observer?.observe(root.current)
    document.addEventListener('visibilitychange', update)
    window.addEventListener('pam-native-visible', update)
    update()
    return () => {
      observer?.disconnect()
      document.removeEventListener('visibilitychange', update)
      window.removeEventListener('pam-native-visible', update)
    }
  }, [active])
  return { root, paused: active && paused }
}

function useFrame({ action, clip, still }: ReturnType<typeof resolveMotion>, animate: boolean, paused: boolean) {
  const [cursor, setCursor] = useState({ action, at: 0 })
  const at = action === cursor.action && cursor.at < clip.frames.length ? cursor.at : 0
  const frame = clip.frames[at]
  useEffect(() => {
    if (!animate || paused) return
    const timer = setTimeout(() => setCursor({ action, at: (at + 1) % clip.frames.length }), clip.msByFrame[frame])
    return () => clearTimeout(timer)
  }, [action, clip, at, frame, animate, paused])
  return animate ? frame : still
}

type Bubble = { e: string; prev: string | null; k: number; s: number; phase: 'in' | 'on' | 'out' }

export function SoulAvatar({ size = 40, live = false, idle = false, sessionId, onTap, label, className = '', cue, face }: AvatarProps) {
  const pol = useAvatarPolicy()
  const { outfit } = useWardrobe()
  const route = useRoute()
  const sid = sessionId || (route.page === 'chat' && route.q.get('s')) || MAIN_SID
  const snap = useSoulSlot(sid)
  const down = live && !snap.online
  const offline = live && snap.unavailable
  const tiny = size < 24
  const active = (live || idle) && !offline && !tiny
  const { root, paused } = usePlayback(active)
  const capability = useTier(active)
  const tier = active ? capability : 'static'
  const v = live && !down ? display(snap.slot, Date.now(), pol) : { mood: 'idle', loop: null }
  const mood = v.mood === 'idle' && live && !down && snap.typing ? 'listening' : v.mood
  const compact = size < pv(pol, 'playback.compact_below', 56)
  const [gesture, setGesture] = useState<{ name: string; sid: string } | null>(null)
  const [bubble, setBubble] = useState<Bubble | null>(null)
  const interactive = live && !down && !paused && !tiny
  const showBubble = interactive && size >= pv(pol, 'bubble.min_avatar', 24)

  // 只从实时事件播放一次性动作。换会话、隐藏或断线时取消尚未显示的反馈。
  useEffect(() => {
    setGesture(null)
    setBubble(null)
    if (!interactive) return
    let debounce: ReturnType<typeof setTimeout>, hold: ReturnType<typeof setTimeout>, out: ReturnType<typeof setTimeout>
    const off = onCue((c) => {
      if (c.sid !== sid) return
      if (c.action && !pv<string[]>(pol, 'action.loops', []).includes(c.action)) setGesture({ name: c.action, sid })
      const emoji = c.emoji
      if (!showBubble || !emoji) return
      clearTimeout(debounce)
      debounce = setTimeout(() => {
        clearTimeout(hold); clearTimeout(out)
        setBubble((b) => b && b.phase !== 'out'
          ? (b.e === emoji ? b : { e: emoji, prev: b.e, k: b.k, s: b.s + 1, phase: 'on' })
          : { e: emoji, prev: null, k: (b?.k ?? 0) + 1, s: 0, phase: 'in' })
        hold = setTimeout(() => {
          setBubble((b) => b && { ...b, phase: 'out' })
          out = setTimeout(() => setBubble(null), pv(pol, 'bubble.out_ms', 160))
        }, bubbleHold(pol, c.ttl_ms))
      }, pv(pol, 'bubble.debounce_ms', 700))
    })
    return () => { off(); clearTimeout(debounce); clearTimeout(hold); clearTimeout(out) }
  }, [interactive, showBubble, sid, pol])
  useEffect(() => {
    if (!gesture) return
    const timer = setTimeout(() => setGesture(null), pv(pol, `action.ms.${gesture.name}`, 900))
    return () => clearTimeout(timer)
  }, [gesture, pol])

  const tap = () => {
    if (interactive) setGesture({ name: tapGesture(mood, v.loop), sid })
    onTap?.()
  }
  const onKey = (e: KeyboardEvent) => {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); if (!e.repeat) tap() }
  }
  const act = interactive && gesture?.sid === sid ? gesture.name : undefined
  const motion = resolveMotion(pol, { offline, face, cue, gesture: act, loop: v.loop, mood })
  const animate = tier === 'full' || (tier === 'lite' && motion.action !== '00-idle')
  const src = sheetUrl(outfit, motion.action)
  const [failed, setFailed] = useState('')
  const icon = tiny || failed === src
  const frame = useFrame(motion, animate && !icon, paused)
  const bubbleSize = Math.max(pv(pol, 'bubble.min_px', 16), size * pv(pol, 'bubble.size_ratio', 0.42))
  const [cx, cy] = pv(pol, 'bubble.center', [82, 18])
  const clickable = live || !!onTap
  return (
    <span ref={root} className={`soul ${clickable ? 'tappable' : ''} ${className}`} style={{ width: size, height: size, opacity: offline ? pv(pol, 'events.offline_alpha', 0.6) : 1 }}
      data-action={motion.action} data-outfit={outfit} data-frame={frame} data-compact={compact || icon ? '' : undefined}
      data-mood={mood} data-face={offline ? 'idle' : face ?? (cue ? `cue.${cue}` : mood)} data-tier={tier} data-paused={paused || offline ? '' : undefined}
      data-act={act} data-loop={v.loop ?? undefined} onClick={clickable ? tap : undefined} onKeyDown={label && clickable ? onKey : undefined}
      {...(label ? { role: clickable ? 'button' : 'img', tabIndex: clickable ? 0 : undefined, 'aria-label': label } : { 'aria-hidden': true })}>
      {icon ? <img className="soul-icon" draggable={false} src="./mili/icon.png" alt="" /> :
        <span className="soul-frame" aria-hidden="true">
          <img className="soul-sheet" draggable={false} src={src} alt="" onError={() => setFailed(src)} style={{ transform: `translateX(${-20 * frame}%)` }} />
        </span>}
      {showBubble && bubble && (
        <span key={bubble.k} aria-hidden="true" className={`soul-bubble ${bubble.phase}`} style={{
          width: bubbleSize, height: bubbleSize, left: `${cx}%`, top: `${cy}%`,
          fontSize: Math.max(pv(pol, 'bubble.min_font', 11), bubbleSize * pv(pol, 'bubble.font_ratio', 0.62)),
          '--bin': `${pv(pol, 'bubble.in_ms', 220)}ms`, '--bout': `${pv(pol, 'bubble.out_ms', 160)}ms`,
          '--bswap': `${pv(pol, 'bubble.swap_ms', 120)}ms`, '--bbg': pv(pol, 'bubble.bg_light', '#FFFFFF'),
        } as CSSProperties}>
          {bubble.prev != null && <span key={`o${bubble.s}`} className="soul-bub-e old">{bubble.prev}</span>}
          <span key={`n${bubble.s}`} className={`soul-bub-e${bubble.prev != null ? ' new' : ''}`}>{bubble.e}</span>
        </span>
      )}
    </span>
  )
}
