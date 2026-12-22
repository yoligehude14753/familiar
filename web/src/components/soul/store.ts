// soul 形象的状态源（B:soul-avatar §5.1）：订阅 Core 的 soul.state、hello_ok.soul、core.status.features、delta.*（旧 Core 兼容），
// 按会话存槽；一次性动作和 emoji 作为“提示”（cue）发给正在显示这个会话的形象。输入框的本地 listening 由 lib/soul.ts 报进来。
// reason 只进内存里最近 events.reason_log 条（开发者面板用），不进界面。
import { useEffect, useSyncExternalStore } from 'react'
import type { ConnInfo, CoreClient } from '../../lib/client'
import { CONN_UI, connStuck } from '../../lib/net'
import { useCore } from '../../lib/core'
import { getPolicy, pv } from './policy'
import { apply, compatMood, fromSnapshot, playable, validate, type Slot } from './reducer'

export const MAIN_SID = 'main'
export interface Cue { sid: string; action: string | null; emoji: string | null; ttl_ms: number }
export interface ReasonLog { at: number; session_id: string; mood: string; action?: string; emoji?: string; source?: string; reason?: string }

const slots = new Map<string, Slot>()
let mainId = MAIN_SID           // Core 主聊天的 session_id（契约里是 main）
let engine = false              // core.status.features.soul_state
let helloSeq = 0
let online = false
// E8：只有真正连不上才算不可用（规则同顶部连接条：没联网、鉴权失败或被移除、过了安静期且连续 5 次失败或等了 30 s）；连接中、重连中照常循环
let unavailable = false
let downTimer: ReturnType<typeof setTimeout> | undefined
let skew: number | null = null  // 本机时钟 - Core 时钟 的估计（取最小差值）
const typingLocal = new Map<string, { on: boolean; until: number }>()
const subs = new Set<() => void>()
const cueSubs = new Set<(c: Cue) => void>()
export const reasonLog: ReasonLog[] = []
let ver = 0
let bound: CoreClient | null = null
let tick: ReturnType<typeof setTimeout> | undefined

const bump = () => { ver++; subs.forEach((f) => f()); schedule() }
const norm = (sid: unknown) => (typeof sid === 'string' && sid ? (sid === mainId ? MAIN_SID : sid) : MAIN_SID)

/** ttl 到期、去抖结束、listening 释放时要重新渲染：定一个最近的定时器 */
function schedule() {
  clearTimeout(tick)
  const now = Date.now()
  const pol = getPolicy()
  let next = Infinity
  for (const s of slots.values()) {
    if (s.ttl_ms > 0 && now - s.at < s.ttl_ms) next = Math.min(next, s.at + s.ttl_ms)
    const deb = s.changedAt + pv(pol, 'events.base_debounce_ms', 300)
    if (deb > now) next = Math.min(next, deb)
  }
  for (const t of typingLocal.values()) if (!t.on && t.until > now) next = Math.min(next, t.until)
  if (next < Infinity) tick = setTimeout(bump, Math.max(16, next - now + 5))
}

function onSoul(p: any, seq: number | null | undefined, ts: number | undefined) {
  const pol = getPolicy()
  const now = Date.now()
  if (typeof ts === 'number') { const d = now - ts; skew = skew == null ? d : Math.min(skew, d) }
  const age = typeof ts === 'number' && skew != null ? now - ts - skew : 0
  const sid = norm(p?.session_id)
  const v = validate(pol, p)
  const live = online && playable(seq, helloSeq, age, pol)
  slots.set(sid, apply(slots.get(sid), v, now, pol, !live))
  reasonLog.push({ at: now, session_id: sid, mood: v.mood, action: p?.action, emoji: p?.emoji, source: p?.source, reason: p?.reason })
  while (reasonLog.length > pv(pol, 'events.reason_log', 20)) reasonLog.shift()
  bump()
  if (live && (v.action || v.emoji)) {
    const c: Cue = { sid, action: v.action, emoji: v.emoji, ttl_ms: v.ttl_ms }
    cueSubs.forEach((f) => f(c))
  }
}

function bind(c: CoreClient) {
  if (bound === c) return
  bound = c
  const judge = (i: ConnInfo) => {
    const on = i.state === 'connected' || i.state === 'local'
    if (!on && online) {
      // 断线前的槽只算恢复状态：重连时快照到之前不能用它们重播入场动作（E4）
      for (const [k, sl] of slots) if (!sl.quiet) slots.set(k, { ...sl, quiet: true })
    }
    const net = typeof navigator === 'undefined' || navigator.onLine !== false
    // 「等了多久」和门槛同连接条（c.downSince、lib/net.ts CONN_UI）：安静期内是正常重连，之后够得上「连不上」才算
    const waited = c.downSince ? Date.now() - c.downSince : 0
    const un = !on && (!net || i.error === 'auth' || i.error === 'removed' || (waited >= CONN_UI.quietMs && connStuck(waited, i.fails, i.error)))
    clearTimeout(downTimer)
    if (!on && !un) downTimer = setTimeout(() => judge(c.info), 500) // 状态没再变也要到点改判
    if (on !== online || un !== unavailable) { online = on; unavailable = un; bump() }
  }
  c.onState(judge)
  if (typeof window !== 'undefined') { window.addEventListener('online', () => judge(c.info)); window.addEventListener('offline', () => judge(c.info)) }
  c.on((e) => {
    const p: any = e.payload
    if (e.event === '_connected') {
      const soul = p?.soul
      helloSeq = Number(soul?.seq ?? p?.seq ?? 0)
      slots.clear()
      if (Array.isArray(soul?.states)) {
        const now = Date.now()
        for (const st of soul.states) slots.set(norm(st?.session_id), fromSnapshot(getPolicy(), st, now))
      }
      engine = !!soul
      c.request<any>('core.status').then((s) => { engine = s?.features?.soul_state === true || !!soul; bump() }).catch(() => {})
      bump()
      return
    }
    if (e.event === 'soul.state') { engine = true; onSoul(p, e.seq, e.ts_ms); return }
    if (!engine) {
      const m = compatMood(e.event)
      if (m) {
        const sid = norm(p?.session_id)
        const pol = getPolicy()
        slots.set(sid, apply(slots.get(sid), validate(pol, { mood: m.mood, action: m.action, intensity: 0.5, ttl_ms: 0 }), Date.now(), pol, !(online && playable(e.seq, helloSeq, 0, pol))))
        bump()
      }
    }
  })
}

/** lib/soul.ts 的 SoulTyping 调：输入框有字且在敲 → on；清空、失焦、发送 → off，events.listening_release_ms 后释放 */
export function localTyping(sid: string | null, on: boolean) {
  const k = norm(sid ?? MAIN_SID)
  const rel = pv(getPolicy(), 'events.listening_release_ms', 1500)
  const was = typingLocal.get(k)
  if (on) typingLocal.set(k, { on: true, until: Infinity })
  else if (was?.on) typingLocal.set(k, { on: false, until: Date.now() + rel })
  else return
  bump()
}

export function isTypingLocal(sid: string): boolean {
  const t = typingLocal.get(sid)
  return !!t && (t.on || t.until > Date.now())
}

export function setMainId(id: string | null | undefined) { if (id) mainId = id }

/** online：已连上；unavailable：真正连不上（E8 静帧变淡），连接中、重连中两者都是 false */
export interface SoulSnap { slot: Slot | undefined; online: boolean; unavailable: boolean; typing: boolean; ver: number }

/** 开发者选项用：reason 最近 events.reason_log 条，随 soul.state 刷新 */
export function useSoulLog(): ReasonLog[] {
  const core = useCore()
  useEffect(() => { if (core) bind(core) }, [core])
  // 第三个参数是服务端渲染快照：不订阅、直接给当前版本号（页面里用到形象的组件做组件测试 / SSR 时必须有）
  useSyncExternalStore((f) => { subs.add(f); return () => { subs.delete(f) } }, () => ver, () => ver)
  return reasonLog
}

export function useSoulSlot(sid: string): SoulSnap {
  const core = useCore()
  useEffect(() => { if (core) bind(core) }, [core])
  useSyncExternalStore((f) => { subs.add(f); return () => { subs.delete(f) } }, () => ver, () => ver)
  return { slot: slots.get(sid), online, unavailable, typing: isTypingLocal(sid), ver }
}

export function onCue(f: (c: Cue) => void) { cueSubs.add(f); return () => { cueSubs.delete(f) } }
