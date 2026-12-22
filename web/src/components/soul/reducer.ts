// soul.state 的校验与显示归并（B:soul-avatar 规格 §5.1，契约 proto/CONTRACT.md「soul 状态」）：纯函数，不碰 DOM。
// 每个会话一个槽，新事件整体替换旧的；ttl 以客户端收到时起算，到期显示 next；底色之间切换去抖 events.base_debounce_ms。
import { pv, type Policy } from './pv'

export const MOODS = ['idle', 'listening', 'thinking', 'working', 'sleepy', 'happy', 'excited', 'surprised', 'concerned', 'sad', 'proud', 'playful'] as const
export type Mood = (typeof MOODS)[number]

export interface SoulIn { mood: Mood; action: string | null; emoji: string | null; intensity: number; ttl_ms: number; next: Mood }
/** quiet：这一槽来自快照、补推或过期事件（E4），只恢复状态，mood 变了也不播入场动作 */
export interface Slot extends SoulIn { at: number; prev: Mood; changedAt: number; quiet: boolean }

const isMood = (m: unknown): m is Mood => typeof m === 'string' && (MOODS as readonly string[]).includes(m)

/** 单个 emoji：不超过 max_utf16 个 UTF-16 码元，不含字母、数字、空白 */
export function validEmoji(e: unknown, maxUtf16 = 16): string | null {
  if (typeof e !== 'string' || !e || e.length > maxUtf16) return null
  if (/[\p{L}\p{N}\s]/u.test(e)) return null
  if (!/\p{Extended_Pictographic}|\p{Regional_Indicator}/u.test(e)) return null
  return e
}

export function knownAction(pol: Policy, a: unknown): string | null {
  if (typeof a !== 'string' || !a) return null
  const ms = pv<Record<string, number>>(pol, 'action.ms', {})
  const loops = pv<string[]>(pol, 'action.loops', [])
  return a in ms || loops.includes(a) ? a : null
}

/** E1 校验：mood 不认识按 idle；action 不认识丢掉；intensity 非数字 0.6、夹 0–1；emoji 不合格丢掉；情绪类 ttl 夹到范围 */
export function validate(pol: Policy, p: any): SoulIn {
  const mood: Mood = isMood(p?.mood) ? p.mood : 'idle'
  const n = Number(p?.intensity)
  const intensity = Number.isFinite(n) && typeof p?.intensity === 'number' ? Math.min(1, Math.max(0, n)) : pv(pol, 'events.default_intensity', 0.6)
  let ttl = Number(p?.ttl_ms)
  if (!Number.isFinite(ttl) || ttl < 0) ttl = 0
  const base = pv<string[]>(pol, 'events.base_moods', ['idle', 'listening', 'thinking', 'working', 'sleepy'])
  if (!base.includes(mood)) {
    const lo = pv(pol, 'events.overlay_ttl_min_ms', 1200), hi = pv(pol, 'events.overlay_ttl_max_ms', 30000)
    ttl = ttl > 0 ? Math.min(hi, Math.max(lo, ttl)) : pv(pol, 'events.overlay_ttl_default_ms', 4000)
  }
  return {
    mood, intensity, ttl_ms: ttl,
    action: knownAction(pol, p?.action),
    emoji: validEmoji(p?.emoji, pv(pol, 'bubble.max_utf16', 16)),
    next: isMood(p?.next) ? p.next : 'idle',
  }
}

/** 收到新事件：替换槽；记下切换前显示的 mood 供去抖。quiet 见 Slot */
export function apply(prev: Slot | undefined, s: SoulIn, now: number, pol: Policy, quiet = false): Slot {
  const shown = prev ? display(prev, now, pol).mood : 'idle'
  return { ...s, at: now, prev: shown, changedAt: shown === s.mood ? (prev?.changedAt ?? now) - 1e9 : now, quiet }
}

export interface View { mood: Mood; intensity: number; loop: string | null; left_ms: number }

/** 此刻该显示什么：ttl 到了就是 next（强度回 0.5，循环动作停）；底色之间的切换在去抖期内仍显示旧的 */
export function display(s: Slot | undefined, now: number, pol: Policy): View {
  if (!s) return { mood: 'idle', intensity: 0.5, loop: null, left_ms: 0 }
  const loops = pv<string[]>(pol, 'action.loops', ['type', 'sleep'])
  if (s.ttl_ms > 0 && now - s.at >= s.ttl_ms) return { mood: s.next, intensity: 0.5, loop: null, left_ms: 0 }
  const base = pv<string[]>(pol, 'events.base_moods', [])
  const deb = pv(pol, 'events.base_debounce_ms', 300)
  if (base.includes(s.prev) && base.includes(s.mood) && s.prev !== s.mood && now - s.changedAt < deb) {
    return { mood: s.prev, intensity: 0.5, loop: null, left_ms: deb - (now - s.changedAt) }
  }
  return { mood: s.mood, intensity: s.intensity, loop: s.action && loops.includes(s.action) ? s.action : null, left_ms: s.ttl_ms > 0 ? s.ttl_ms - (now - s.at) : 0 }
}

/** E4：补推（seq ≤ hello 时的 soul.seq）或收到时已过 stale_ms 的事件，只恢复状态，不播动作、不出气泡 */
export function playable(seq: number | null | undefined, helloSeq: number, ageMs: number, pol: Policy): boolean {
  if (seq != null && seq > 0 && seq <= helloSeq) return false
  return ageMs <= pv(pol, 'events.stale_ms', 2000)
}

/** 快照（hello_ok.soul.states / soul.get）里的 ttl_ms 是剩余时间，不带 action */
export function fromSnapshot(pol: Policy, st: any, now: number): Slot {
  const v = validate(pol, { ...st, action: null, emoji: null })
  return { ...v, ttl_ms: Number(st?.ttl_ms) > 0 ? Number(st.ttl_ms) : 0, at: now, prev: v.mood, changedAt: now - 1e9, quiet: true }
}

/** E7 旧 Core 兼容：没有引擎时按 delta.* 推出底色 */
export function compatMood(event: string): { mood: Mood; action: string | null } | null {
  switch (event) {
    case 'delta.message_start': return { mood: 'thinking', action: null }
    case 'delta.tool_started': return { mood: 'working', action: null }
    case 'delta.turn_done': return { mood: 'idle', action: null }
    default: return null
  }
}

/** 气泡停留 = clamp(ttl, hold_min, hold_max)，没给 ttl 用默认 */
export function bubbleHold(pol: Policy, ttl: number): number {
  const lo = pv(pol, 'bubble.hold_min_ms', 1200), hi = pv(pol, 'bubble.hold_max_ms', 4000)
  return ttl > 0 ? Math.min(hi, Math.max(lo, ttl)) : pv(pol, 'bubble.hold_default_ms', 2400)
}
