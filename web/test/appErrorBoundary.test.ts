// 干什么：顶层错误边界出错后，换路由（hash 变）就复位，不把一页的异常带到后面每一页；还在原路由上保持错误页。
// 怎么跑：web/test/run_all.sh appErrorBoundary
// 需要：web/node_modules；不连 Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { resetOnRoute } from '../src/lib/routeReset'

test('出错后换了路由：复位', () => {
  assert.deepEqual(resetOnRoute({ failed: true, at: '#/diaries' }, '#/settings'), { failed: false, at: '#/settings' })
})
test('还在出错的路由上：保持错误页（不能刷成无限重试）', () => {
  const s = { failed: true, at: '#/diaries' }
  assert.equal(resetOnRoute(s, '#/diaries'), s)
})
test('没出错：状态不动', () => {
  const s = { failed: false, at: '' }
  assert.equal(resetOnRoute(s, '#/chat'), s)
})
