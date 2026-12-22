// 干什么：前端版本门控（WP-01）的单测——parseEdition 的默认关/回落后备、standard 下企业版路由表为空、enterprise 下恰好三条且路径带 /admin/ 前导斜杠、standard 下 adminRouteOf 永远 null。
// 怎么跑（web/ 下）：npx rolldown test/edition.test.ts --file /tmp/x.mjs --platform node && node --test /tmp/x.mjs
// 需要：web/node_modules；不依赖 React、Core。env-stub 只为补 vite define 的全局量（routes.ts 的标签走 t()，lib/i18n 顶层读 __PAM_LOCALE__），
// node 里也没有 import.meta.env，edition.ts 自己要能兜住（取不到就当 standard）。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { EDITION, isEnterprise, parseEdition } from '../src/config/edition'
import { ADMIN_ROUTES, adminRouteOf, buildAdminRoutes } from '../src/enterprise/routes'

test('parseEdition：缺省、空串、标准版都是 standard', () => {
  assert.equal(parseEdition(undefined), 'standard')
  assert.equal(parseEdition(''), 'standard')
  assert.equal(parseEdition('standard'), 'standard')
})

test('parseEdition：只有精确的 enterprise 才是企业版', () => {
  assert.equal(parseEdition('enterprise'), 'enterprise')
})

test('parseEdition：拼错一律回落 standard（硬门控默认关，不能因为写错就变企业版）', () => {
  for (const bad of ['ENTERPRISE', 'Enterprise', 'enterprise ', ' enterprise', 'true', '1', 1, true, null, {}, []]) {
    assert.equal(parseEdition(bad), 'standard', String(bad))
  }
})

test('standard：企业版路由表为空（侧栏一条都不画、管理页不会挂）', () => {
  assert.equal(buildAdminRoutes('standard').length, 0)
  assert.deepEqual(buildAdminRoutes('standard'), [])
})

test('enterprise：恰好三条，路径都以 /admin/ 开头，标签是「实例」「审计」「管理」', () => {
  const rs = buildAdminRoutes('enterprise')
  assert.equal(rs.length, 3)
  assert.deepEqual(rs.map((r) => r.page), ['admin/instances', 'admin/audit', 'admin/console'])
  assert.deepEqual(rs.map((r) => r.path), ['/admin/instances', '/admin/audit', '/admin/console'])
  assert.deepEqual(rs.map((r) => r.label), ['实例', '审计', '管理'])
  for (const r of rs) {
    assert.ok(r.path.startsWith('/admin/'), r.path)
    assert.equal(r.path, '/' + r.page) // path 是带前导斜杠的完整路径，page 是 hash 里 #/ 后面的路径段
    assert.ok(r.icon, r.page)
  }
})

test('adminRouteOf：standard 构建下永远 null（含带前导斜杠 / 带 # 的写法）', () => {
  assert.equal(isEnterprise(), false) // 单测不注入 VITE_EDITION，构建期默认值是 standard
  assert.equal(EDITION, 'standard')
  assert.equal(ADMIN_ROUTES.length, 0)
  for (const p of ['admin/instances', 'admin/audit', 'admin/console', '/admin/audit', '#/admin/audit', 'admin', 'chat', '']) {
    assert.equal(adminRouteOf(p), null, p)
  }
})
