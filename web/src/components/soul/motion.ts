// mili 使用打包图集，动作映射和播放时长可由头像策略覆盖。
// SoulAvatar 调用 resolveMotion，每次按播放序列中的帧号读取时长。
// 依赖默认策略 defaults.json，只允许切换到本客户端自带的动作和造型。
import defaults from './defaults.json'
import type { Policy } from './pv'

export type Tier = 'full' | 'lite' | 'static'
export type TaskCue = 'waiting' | 'done'
type Action = keyof typeof defaults.mili.states
type Pose = { mood: string; face?: string; cue?: TaskCue; gesture?: string; loop?: string | null; offline?: boolean }
const included = defaults.mili
const isAction = (v: unknown): v is Action => typeof v === 'string' && Object.hasOwn(included.states, v)
const isFrame = (n: number) => Number.isInteger(n) && n >= 0 && n < 5

export function resolveMotion(pol: Policy, { mood, face, cue, gesture, loop, offline }: Pose) {
  const mili = pol.mili ?? included
  const name = offline ? '00-idle' : (face && mili.moods?.[face]) || (cue && mili.cues?.[cue])
    || (gesture && mili.gestures?.[gesture]) || (loop && mili.gestures?.[loop]) || mili.moods?.[mood]
  const action = isAction(name) ? name : '00-idle'
  const state = mili.states?.[action]
  const valid = Array.isArray(state?.frames) && state.frames.length && state.frames.every(isFrame)
    && Array.isArray(state.msByFrame) && state.msByFrame.length === 5
    && state.msByFrame.every((ms: number) => Number.isFinite(ms) && ms > 0 && ms < 60_000)
  const clip: typeof included.states[Action] = valid ? state : included.states[action]
  const still: number = isFrame(mili.stills?.[action]) ? mili.stills[action] : included.stills[action]
  return { action, clip, still }
}

export function tapGesture(mood: string, loop: string | null) {
  if (loop === 'sleep' || mood === 'sleepy') return 'startle'
  if (mood === 'working' || mood === 'thinking' || mood === 'concerned' || mood === 'sad') return 'glance'
  return 'bounce'
}

export function sheetUrl(outfit: string, action: Action) {
  return `./mili/${Object.hasOwn(included.outfits, outfit) ? outfit : '00-white'}/${action}.webp`
}
