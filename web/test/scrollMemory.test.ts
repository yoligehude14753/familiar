// 干什么：主栏列表页滚动位置记忆（G9-11）：key 规则、保存/读取/淘汰、恢复到位与超时收手。
// 怎么跑：web/node_modules/.bin/rolldown web/test/scrollMemory.test.ts --file /tmp/pam-scrollMemory.test.cjs --platform node --format cjs && node --test /tmp/pam-scrollMemory.test.cjs
// 需要：不连 Core，不需要 DOM（restoreScroll 用假元素）。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createScrollMemory, restoreScroll, scrollKey } from '../src/lib/scrollMemory'

test('key：只有列表页有；详情参数不同就是不同的页，搜索词 q 不进 key', () => {
  assert.equal(scrollKey('chat', new URLSearchParams('s=1')), '')
  assert.equal(scrollKey('goals', new URLSearchParams('')), 'goals?')
  assert.notEqual(scrollKey('goals', new URLSearchParams('g=1')), scrollKey('goals', new URLSearchParams('g=2')))
  assert.equal(scrollKey('artifacts', new URLSearchParams('q=x&a=3')), scrollKey('artifacts', new URLSearchParams('a=3')))
})

test('记忆：没记过回 0；超过上限淘汰最老的', () => {
  const m = createScrollMemory()
  assert.equal(m.get('goals?'), 0)
  m.save('goals?', 321.6); assert.equal(m.get('goals?'), 322)
  m.save('', 99); assert.equal(m.size(), 1)
  for (let i = 0; i < 45; i++) m.save(`k${i}`, i + 1)
  assert.ok(m.size() <= 40); assert.equal(m.get('goals?'), 0)
})

test('恢复：内容够高一次到位；内容不够高时重试并最终收手，不死循环', async () => {
  const g = globalThis as any
  let raf: Array<() => void> = []
  g.requestAnimationFrame = (f: () => void) => { raf.push(f); return raf.length }
  g.cancelAnimationFrame = () => {}
  const el = { _t: 0, max: 1000, get scrollTop() { return this._t }, set scrollTop(v: number) { this._t = Math.min(v, this.max) } } as any
  let done = 0
  restoreScroll(el, 400, () => done++)
  assert.equal(el.scrollTop, 400); assert.equal(done, 1)
  el.max = 0; el._t = 0; done = 0; raf = []
  restoreScroll(el, 400, () => done++)
  let guard = 0
  while (raf.length && guard++ < 100) raf.shift()!()
  assert.equal(done, 1); assert.ok(guard <= 50)
})
