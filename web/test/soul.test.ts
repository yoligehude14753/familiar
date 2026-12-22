// 干什么：验证会话状态、mili 动作映射、逐帧时序、换装与旧配置回退。
// 怎么跑（web/ 下）：npx rolldown test/soul.test.ts --file /tmp/soul.test.mjs --platform node && node --test /tmp/soul.test.mjs
// 需要：web/node_modules（rolldown 随 vite 装好）；不依赖 React、Core，不碰 DOM。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import defaults from '../src/components/soul/defaults.json'
import { MOODS, apply, display, fromSnapshot, playable, validate } from '../src/components/soul/reducer'
import { resolveMotion, sheetUrl, tapGesture } from '../src/components/soul/motion'
import delivery from '../public/mili/motion.json'

const pol = defaults as Record<string, any>
const clone = () => JSON.parse(JSON.stringify(pol))

test('快照和补推的槽是 quiet，实时事件不是', () => {
  const now = 1_000_000
  const snap = fromSnapshot(pol, { mood: 'excited', ttl_ms: 3000 }, now)
  assert.equal(snap.quiet, true)
  assert.equal(display(snap, now, pol).mood, 'excited')
  const replay = playable(5, 10, 0, pol)
  assert.equal(replay, false)
  const stale = playable(11, 10, 5000, pol)
  assert.equal(stale, false)
  const live = playable(11, 10, 0, pol)
  assert.equal(live, true)
  const s1 = apply(undefined, validate(pol, { mood: 'sad', ttl_ms: 3000 }), now, pol, !replay)
  assert.equal(s1.quiet, true)
  const s2 = apply(s1, validate(pol, { mood: 'happy', ttl_ms: 3000 }), now + 10, pol, !live)
  assert.equal(s2.quiet, false)
})

test('mili 的 12 种情绪和任务提示能覆盖全部 10 个动作，兼容引擎手势及循环', () => {
  const actions = MOODS.map(mood => resolveMotion(pol, { mood }).action)
  for (const cue of ['waiting', 'done'] as const) actions.push(resolveMotion(pol, { mood: 'idle', cue }).action)
  assert.deepEqual(new Set(actions), new Set(Object.keys(delivery.states)))
  for (const gesture of [...Object.keys(pol.action.ms), ...pol.action.loops]) {
    assert.ok(pol.mili.gestures[gesture])
    assert.equal(resolveMotion(pol, { mood: 'idle', gesture }).action, pol.mili.gestures[gesture])
  }
  assert.equal(resolveMotion(pol, { mood: 'idle', loop: 'sleep' }).action, '07-rest')
  assert.equal(resolveMotion(pol, { mood: 'idle', loop: 'type' }).action, '03-work')
})

test('离线静帧、小窝手势、任务和情绪不互相覆盖，点击有相应反应', () => {
  const input = { mood: 'thinking', gesture: 'bounce', cue: 'waiting' as const }
  assert.equal(resolveMotion(pol, { ...input, offline: true }).action, '00-idle')
  assert.equal(resolveMotion(pol, { ...input, face: 'playful' }).action, '09-drool')
  assert.equal(resolveMotion(pol, input).action, '06-remind')
  assert.equal(resolveMotion(pol, { mood: 'working', gesture: 'wave' }).action, '06-remind')
  assert.equal(resolveMotion(pol, { mood: 'listening' }).action, '02-focus')
  assert.equal(tapGesture('idle', null), 'bounce')
  assert.equal(tapGesture('working', null), 'glance')
  assert.equal(tapGesture('idle', 'sleep'), 'startle')
})

test('换装不改变动作帧序或时间，保留交付的往返帧、定格帧和 13 套图集路径', () => {
  assert.deepEqual(pol.mili.outfits, delivery.outfits)
  for (const mood of MOODS) {
    const { action, clip, still } = resolveMotion(pol, { mood })
    assert.deepEqual(clip, delivery.states[action])
    assert.ok(clip.frames.includes(still))
    for (const outfit of Object.keys(delivery.outfits)) {
      assert.equal(sheetUrl(outfit, action), `./mili/${outfit}/${action}.webp`)
      assert.equal(resolveMotion(pol, { mood }).clip, clip)
    }
  }
  const { clip } = resolveMotion(pol, { mood: 'thinking' })
  assert.deepEqual(clip.frames.map(n => clip.msByFrame[n]), [220, 140, 150, 160, 600, 160, 150, 140])
})

test('未知动作、错误覆盖、非法资源路径回退到包内配置', () => {
  const bad = clone()
  bad.mili.moods.happy = '../unknown'
  bad.mili.states['00-idle'].frames = [18]
  bad.mili.stills['00-idle'] = -1
  assert.deepEqual(resolveMotion(bad, { mood: 'happy' }), resolveMotion(pol, { mood: 'idle' }))
  assert.equal(resolveMotion(pol, { mood: 'unknown' }).action, '00-idle')
  assert.equal(sheetUrl('../unknown', '00-idle'), './mili/00-white/00-idle.webp')
  const custom = clone()
  custom.mili.states['00-idle'].msByFrame[0] = 500
  assert.equal(resolveMotion(custom, { mood: 'idle' }).clip.msByFrame[0], 500)
})
