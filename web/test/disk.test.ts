// 干什么：磁盘低水位档的单测（hello_ok.disk / storage.level 读档，旧 Core 和不认识的档当 ok；每档一句提示，ok 不出条）。
// 怎么跑（web/ 下）：npx rolldown test/disk.test.ts --file /tmp/disk.test.mjs --platform node && node --test /tmp/disk.test.mjs
// 需要：web/node_modules；不依赖 React、Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { diskHint, levelOf } from '../src/lib/disk'

test('levelOf: hello_ok.disk / storage.level 读档；缺字段、不认识的值当 ok', () => {
  assert.equal(levelOf({ level: 'low', free: 1 }), 'low')
  assert.equal(levelOf({ level: 'readonly' }), 'readonly')
  assert.equal(levelOf(undefined), 'ok')
  assert.equal(levelOf({ level: 'weird' }), 'ok')
})

test('diskHint: ok 不出条，其余每档一句且各不相同', () => {
  assert.equal(diskHint('ok'), null)
  const hints = (['low', 'critical', 'readonly'] as const).map(diskHint)
  assert.equal(new Set(hints).size, 3)
  assert.ok(hints.every((h) => !!h))
})
