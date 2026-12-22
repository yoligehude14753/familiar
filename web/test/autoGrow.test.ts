// 输入框按实际折行伸缩，验证末尾追加的性能和替换、转屏后的高度。
// 怎么跑（web/ 下）：npx rolldown test/autoGrow.test.ts --file /tmp/autoGrow.test.mjs --platform node && node --test /tmp/autoGrow.test.mjs
// 需要：web/node_modules；不用 DOM，用假元素记录每次写 height。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { autoGrow } from '../src/lib/autoGrow'

function fake(content: number, height: number) {
  const writes: string[] = []
  let h = height + 'px'
  const el = {
    content,
    get scrollHeight() { return h === 'auto' ? this.content : Math.max(this.content, parseInt(h)) },
    get clientHeight() { return h === 'auto' ? this.content : parseInt(h) },
    style: { get height() { return h }, set height(v: string) { writes.push(v); h = v } },
  }
  return { el, writes }
}

test('typing within the current line writes nothing', () => {
  const { el, writes } = fake(36, 36)
  autoGrow(el, '拼音', '拼')
  assert.deepEqual(writes, [])
})

test('text overflowing grows straight to the content height, no auto pass', () => {
  const { el, writes } = fake(36, 36)
  el.content = 56
  autoGrow(el, '拼音', '拼')
  assert.deepEqual(writes, ['56px'])
})

test('shorter text re-measures from auto and settles to the new height', () => {
  const { el, writes } = fake(56, 56)
  el.content = 36
  autoGrow(el, '一', '一\n二')
  assert.deepEqual(writes, ['auto', '36px'])
  assert.equal(el.style.height, '36px')
})

for (const [name, text, previous] of [
  ['same-length replacement', 'abc', 'a\nb'],
  ['longer single line', 'abcdef', 'a\nb'],
  ['clearing the draft', '', 'a\nb'],
  ['wider viewport', 'abc', undefined],
]) {
  test(`${name} measures the new line layout`, () => {
    const { el, writes } = fake(36, 56)
    autoGrow(el, text!, previous)
    assert.deepEqual(writes, ['auto', '36px'])
  })
}
