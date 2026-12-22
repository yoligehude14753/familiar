// 只测试有理由的非关键操作失败可以继续，且不返回业务结果。
// 用法：沿 web 既有 test/*.test.ts 打包后运行 node --test。
// 需要现有 Web 测试依赖。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { bestEffort } from '../src/lib/bestEffort'

test('失败记录理由，成功和失败都不返回业务结果', async () => {
  const old = console.warn
  const seen: unknown[][] = []
  console.warn = (...args) => { seen.push(args) }
  try {
    assert.equal(await bestEffort(Promise.resolve('业务值'), '统计不影响操作'), undefined)
    assert.equal(await bestEffort(Promise.reject(new Error('offline')), '通知不影响已保存结果'), undefined)
    assert.match(String(seen[0][0]), /通知不影响已保存结果/)
    await assert.rejects(bestEffort(Promise.resolve(), ''), /必须说明/)
  } finally {
    console.warn = old
  }
})
