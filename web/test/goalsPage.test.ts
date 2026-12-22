// 干什么：目标页层级（lib/goalsPage）：路由参数决定一级页 / 二级页 / 详情，返回只作用于最上面那一层；主动发现只有 v=discovery 一个入口。
// 怎么跑：web/node_modules/.bin/rolldown web/test/goalsPage.test.ts --file /tmp/pam-goalsPage.test.mjs --platform node --format esm && node --test /tmp/pam-goalsPage.test.mjs
// 需要：web/node_modules；纯函数，不连 Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { DISCOVERY_ROUTE, goalsBackRoute, goalsPageOf } from '../src/lib/goalsPage'

const page = (params: Record<string, string>) => goalsPageOf(new URLSearchParams(params))

test('route decides home, section and detail', () => {
  assert.deepEqual(page({}), { kind: 'home' })
  assert.deepEqual(page(DISCOVERY_ROUTE), { kind: 'section', view: 'discovery' })
  assert.deepEqual(page({ grp: 'a.b' }), { kind: 'section', view: 'projects' })
  assert.deepEqual(page({ v: 'discovery', g: 'goal_1' }), { kind: 'detail', goalId: 'goal_1' })
})

test('back acts only on the topmost page', () => {
  assert.deepEqual(goalsBackRoute(page(DISCOVERY_ROUTE)), {})
  assert.equal(goalsBackRoute(page({})), null)
  assert.equal(goalsBackRoute(page({ v: 'discovery', g: 'goal_1' })), null)
})

test('legacy d=1 is no longer a discovery entry', () => {
  assert.deepEqual(page({ d: '1' }), { kind: 'home' })
})
