// 干什么：0.3.9.1 M1 回归——聊天贴底时内容后来变高（图片 / 卡片到了、重载重连后补拉）也跟到底；「跳到最新」平滑滚动途中不丢贴底，用户自己滚才算离开；
//         内容变高先于 scroll 事件被读到时不误判成离开（bugs-0.3.9.3 MC26）。
// 怎么跑（仓库根）：web/test/run_all.sh stickBottom
// 需要：web/node_modules；不依赖 React、Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { BottomFollow, edgeAdjustment, isNear, observeGrowth } from '../src/lib/stickBottom'

const box = (scrollHeight: number, scrollTop: number, clientHeight = 500) => ({ scrollHeight, scrollTop, clientHeight })

test('停滚时补齐半行，靠近贴底区不抢走历史位置，长文和已完整的气泡不动', () => {
  assert.equal(edgeAdjustment(box(1000, 620, 236), 22, 46), 34)
  assert.equal(edgeAdjustment(box(1000, 402), 22, 46), -24)
  assert.equal(edgeAdjustment(box(1000, 340), 6, 46), -8)
  assert.equal(edgeAdjustment(box(1000, 340), 14, 34), 30)
  assert.equal(edgeAdjustment(box(1000, 340), 100, 260), 0)
  assert.equal(edgeAdjustment(box(1000, 340), 46, 46), 0)
  assert.equal(edgeAdjustment(box(1000, 620, 236), 22, 46, 654), -24)
  assert.equal(edgeAdjustment(box(1000, 340), 10, 46, 328), 0)
  assert.equal(edgeAdjustment(box(3000, 2414), 35, 46, 2426), 0)
})

test('转屏时先派发的 scroll 不会让贴底失效，也不会将历史位置夹到最新', () => {
  const f = new BottomFollow()
  f.reflow({ ...box(4069, 3857, 212), clientWidth: 320 })
  const short = { ...box(3587, 3421, 80), clientWidth: 390 }
  f.reflow(short)
  assert.equal(f.scrolled(short), true)
  assert.equal(short.scrollTop, 3507)
  const portrait = { ...box(4037, 3070, 462), clientWidth: 390 }
  f.scrolled(portrait)
  f.reflow(portrait)
  const landscape = { ...box(2761, 2575, 186), clientWidth: 844 }
  f.reflow(landscape)
  assert.equal(f.scrolled(landscape), false)
  assert.equal(Math.round(landscape.scrollTop), Math.round(3070 * 2575 / 3575))
})

test('贴底时内容变高：跟到新的底部', () => {
  const f = new BottomFollow()
  assert.equal(f.scrolled(box(1000, 500)), true)
  assert.equal(f.resized(box(1600, 500)), 1600)
})

test('状态刷新不重复贴底；同高度的首屏、每次新发送、跳到最新各贴一次', () => {
  const f = new BottomFollow()
  const b = box(1000, 500)
  assert.equal(f.resized(b), 1000)
  for (let i = 0; i < 30; i++) assert.equal(f.resized(b), null)
  f.sent('local_1')
  assert.equal(f.resized(b), 1000)
  f.sent('local_1')
  assert.equal(f.resized(b), null)
  f.jump()
  assert.equal(f.resized(b), 1000)
  assert.equal(f.resized(b), null)
  assert.equal(f.resized(box(1020, 500)), 1020)
  assert.equal(f.resized(box(1020, 520)), null)
})

test('短会话上滚没有 scroll 事件，回复长出首屏后仍贴底', () => {
  for (const height of [500, 501]) {
    const f = new BottomFollow()
    const short = box(height, 0)
    f.resized(short)
    f.userWheel(-20, short)
    assert.equal(f.stick, true)
    assert.equal(f.resized(box(640, 0)), 640)
    assert.equal(f.resized(box(900, 140)), 900)
  }
})

test('暂停跟随后即使没有 scroll 事件，视口下方的新增内容也不算已到底', () => {
  const f = new BottomFollow()
  const b = box(1000, 500)
  f.resized(b)
  f.userWheel(-0.1, b)
  assert.equal(f.stick, false)
  assert.equal(f.isAtBottom(b), true)
  for (const height of [1020, 1200]) {
    const grown = box(height, 500)
    assert.equal(f.resized(grown), null)
    assert.equal(f.isAtBottom(grown), false)
  }
})

test('小幅上滚先于 scroll 解除跟随，80px 内的惯性和重复事件不吸底，向下滚回后继续跟', () => {
  const f = new BottomFollow()
  f.resized(box(1000, 0))
  f.scrolled(box(1000, 500))
  f.userWheel(-20, box(1000, 500))
  assert.equal(f.stick, false)
  assert.equal(f.resized(box(1010, 500)), null)
  for (const top of [500, 498, 480, 480]) {
    assert.equal(f.scrolled(box(1010, top)), true)
    assert.equal(f.stick, false)
  }
  for (let i = 1; i <= 30; i++) assert.equal(f.resized(box(1010 + 5 * i, 480)), null)
  f.userWheel(-0.1, box(1160, 480)) // 不足一像素，没有对应的 scroll
  f.userWheel(200, box(1160, 480))
  f.scrolled(box(1160, 660))
  assert.equal(f.stick, true)
  assert.equal(f.resized(box(1180, 660)), 1180)
})

test('上滑取消排队中的发送和跳转，不让旧贴底位置盖过用户操作', () => {
  const f = new BottomFollow()
  f.resized(box(1000, 0))
  f.sent('local_1')
  f.userWheel(-1, box(1000, 500))
  f.sent('local_1')
  assert.equal(f.resized(box(1000, 499)), null)
  f.jump()
  f.userWheel(-1, box(1000, 499))
  f.scrolled(box(1200, 499))
  assert.equal(f.stick, false)
  assert.equal(f.resized(box(1200, 499)), null)
})

test('MC26 只保护实际增高的内容，原高度下不能用旧贴底位置维持跟随', () => {
  const f = new BottomFollow()
  f.resized(box(1000, 0))
  assert.equal(f.scrolled(box(1000, 500, 380)), false)
  assert.equal(f.stick, false)
})

test('用户往上翻了：内容变高不拽回底部', () => {
  const f = new BottomFollow()
  f.userMoved()
  assert.equal(f.scrolled(box(3000, 1000)), false)
  assert.equal(f.stick, false)
  assert.equal(f.resized(box(3600, 1000)), null)
})

test('跳到最新：平滑滚动中途的 scroll 事件不算离开，途中内容变高继续跟，到底后恢复正常判断', () => {
  const f = new BottomFollow()
  f.userMoved(); f.scrolled(box(5000, 0))
  assert.equal(f.stick, false)
  f.jump()
  assert.equal(f.scrolled(box(5000, 2000)), false)
  assert.equal(f.stick, true)
  assert.equal(f.resized(box(5400, 2000)), 5400)
  assert.equal(f.scrolled(box(5400, 4900)), true)
  f.scrolled(box(5400, 3000))
  assert.equal(f.stick, false, '到底之后再往上滚就是离开')
})

test('跳到最新途中用户自己滚：立刻不再追', () => {
  const f = new BottomFollow()
  f.jump(); f.userMoved()
  f.scrolled(box(5000, 2000))
  assert.equal(f.stick, false)
})

test('贴底时内容先变高、scroll 事件后到：位置没往上走不算离开，接着跟到新底部（MC26 引导后不贴底）', () => {
  const f = new BottomFollow()
  assert.equal(f.resized(box(5000, 0)), 5000) // 挂载时设到底：实际 scrollTop 落在 4500
  // 浏览器先派 scroll 事件、后回调 ResizeObserver：这时审批卡 / 图片已把内容撑到 6000，位置还在 4500
  assert.equal(f.scrolled(box(6000, 4500)), false)
  assert.equal(f.stick, true)
  assert.equal(f.resized(box(6000, 4500)), 6000)
  assert.equal(f.scrolled(box(6000, 5500)), true)
})

test('贴底之后往上滚（拖滚动条也算）：离开，之后内容变高不拽回', () => {
  const f = new BottomFollow()
  f.resized(box(5000, 0))
  f.scrolled(box(5000, 4500))
  f.scrolled(box(5000, 4000))
  assert.equal(f.stick, false)
  assert.equal(f.resized(box(5600, 4000)), null)
  f.scrolled(box(5600, 4600)) // 往回滚了一点但没到底：上次贴底的位置已作废，不算回到底部
  assert.equal(f.stick, false)
})

test('isNear：80 px 以内算底部', () => {
  assert.equal(isNear(box(1000, 421)), true)
  assert.equal(isNear(box(1000, 420)), false)
})

test('盯尺寸：滚动容器和每个直接子元素都盯，消息列表不在第一个也能收到变高（N10）', () => {
  const live = { name: 'sr-only 播报区' }, list = { name: 'thread-inner 消息列表' }, jump = { name: '跳到最新' }
  const thread: any = { name: 'thread', children: [live, list, jump] }
  const seen: unknown[] = []
  observeGrowth(thread, { observe: (t) => { seen.push(t) } })
  assert.deepEqual(seen, [thread, live, list, jump])
})

test('自己发的消息只拉回底部一次：之后往上滚，重渲染（「正在思考…」计时、思考增量、步骤、正文）都不再拽回', () => {
  const f = new BottomFollow()
  f.sent('local_1')
  assert.equal(f.stick, true)
  f.userMoved(); f.scrolled(box(3000, 800))
  assert.equal(f.stick, false)
  for (let i = 0; i < 5; i++) { f.sent('local_1'); assert.equal(f.resized(box(3000 + i * 40, 800)), null) }
  f.sent('local_2')
  assert.equal(f.stick, true)
  assert.equal(f.resized(box(3400, 800)), 3400)
})

test('往上滚过以后自己回到底部：重新跟到底', () => {
  const f = new BottomFollow()
  f.sent('local_1'); f.userMoved(); f.scrolled(box(3000, 800))
  assert.equal(f.resized(box(3100, 800)), null)
  f.userMoved(); f.scrolled(box(3100, 2580))
  assert.equal(f.resized(box(3200, 2580)), 3200)
})
