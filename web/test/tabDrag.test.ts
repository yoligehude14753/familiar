// 干什么：侧栏选项卡「点击还是拖动排序」的判定：瞬时点击不算拖动、过阈值才拖、松开事件丢了也能结束（0.3.8 B2）。
// 怎么跑（web/ 下）：npx rolldown test/tabDrag.test.ts --file /tmp/tabDrag.test.mjs --platform node && node --test /tmp/tabDrag.test.mjs
// 需要：web/node_modules；不依赖 React、DOM、Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { DRAG_PX, HOLD_MS, dragStep, press } from '../src/lib/tabDrag'

const down = (pointerType = 'mouse') => press('feed', { pointerId: 1, clientX: 100, clientY: 100, timeStamp: 1000, pointerType })
const mv = (dy: number, dt: number, buttons = 1, pointerId = 1) => ({ pointerId, clientX: 100, clientY: 100 + dy, buttons, timeStamp: 1000 + dt })

test('瞬时点击：按下后立刻到的移动事件不管多远都不算拖动', () => {
  const s = down()
  assert.equal(dragStep(s, mv(0, 0)), 'ignore')
  assert.equal(dragStep(s, mv(76, 1)), 'ignore') // 光标瞬移带来的远距离移动
  assert.equal(dragStep(s, mv(76, HOLD_MS - 1)), 'ignore')
  assert.equal(s.on, false)
})

test('按住但没移出阈值：仍是点击', () => {
  const s = down()
  assert.equal(dragStep(s, mv(DRAG_PX - 1, 500)), 'ignore')
  assert.equal(dragStep(s, mv(-(DRAG_PX - 1), 2000)), 'ignore')
})

test('按住并移出阈值：开始拖动；开始后小幅移动也继续拖', () => {
  const s = down()
  assert.equal(dragStep(s, mv(DRAG_PX, HOLD_MS)), 'drag')
  s.on = true
  assert.equal(dragStep(s, mv(1, HOLD_MS + 10)), 'drag')
  assert.equal(dragStep({ ...down(), on: false }, { pointerId: 1, clientX: 100 + DRAG_PX, clientY: 100, buttons: 1, timeStamp: 1000 + HOLD_MS }), 'drag') // 横向也算位移
})

test('松开事件没到：之后不带按键的移动结束这次按压，不会变成拖动', () => {
  const s = down()
  assert.equal(dragStep(s, mv(38, 3000, 0)), 'end')
  const d = { ...down(), on: true }
  assert.equal(dragStep(d, mv(38, 3000, 0)), 'end') // 拖动中键已松开也结束
})

test('别的指针的移动不理会', () => {
  assert.equal(dragStep(down(), mv(50, 500, 1, 2)), 'ignore')
})

test('触屏：没长按就滑走不是排序；长按开始后跟手拖', () => {
  const s = down('touch')
  assert.equal(dragStep(s, mv(DRAG_PX - 1, 50, 1)), 'ignore')
  assert.equal(dragStep(s, mv(30, 100, 1)), 'end')
  const d = { ...down('touch'), on: true }
  assert.equal(dragStep(d, mv(30, 400, 1)), 'drag')
})
