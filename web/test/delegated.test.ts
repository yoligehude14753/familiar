// 交办列表的排队和停止状态。
// 在 web 下运行 bash test/run_all.sh delegated。
// 需要 web/node_modules。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { itemLine, stateText } from '../src/lib/delegated'

test('排队不累计已做时间', () => {
  assert.equal(itemLine({ state: 'queued', started_at: 1 }, 120001), '排着，前面的做完就开始')
})

test('请求停止后等待进程退出，刷新仍显示正在停止', () => {
  assert.equal(stateText('stopping'), '正在停止')
  assert.equal(itemLine({ state: 'stopping', started_at: 1 }, 120001), '已做 2 分钟 · 正在停止')
  assert.equal(stateText('running'), '在做')
})
