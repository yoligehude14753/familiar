// 干什么：401（AuthN）与 403（AuthZ）全栈分流的单测（规范 §2.2 契约 A、§3 WP-02 的 DoD「前端 403 拦截确认不跳转配对页」）。
//   ① 401 的三个码（token_invalid / token_expired / device_revoked）→ 清会话 + 跳配对页，且只跳一次；
//   ② 403 的八个码 → 只弹提示，会话与当前页面原样不动，绝不 relogin；
//   ③ 兜底：没有 code 的 5xx（500 / 502 / 503 / 504）不许判成 AuthN——Core 重启一次不该把所有人踢回加入页；
//   ④ 老 Core 不带码时按 HTTP 状态兜底（401 → authn，403 → authz）；
//   ⑤ failureCode 认 {error:{code}} 与平铺 {code} 两种形状。
// 怎么跑（web/ 下）：npx rolldown test/http-status.test.ts --file /tmp/x.mjs --platform node && node --test /tmp/x.mjs
// 需要：web/node_modules；不连 Core、不碰 React（lib/http.ts 只依赖 lib/i18n，界面层通过 setHttpHandlers 注入）。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  AUTHN_CODES, AUTHZ_CODES, AUTHN_QUIET_MS, authzText, classifyFailure, failureCode, httpFetch, interceptFailure,
  isAuthnCode, isAuthzCode, resetInterceptors, setHttpHandlers,
} from '../src/lib/http'

/** 一台「前端」的最小模型：会话、当前页面、配对页跳转次数、提示条内容。和 main.tsx 里 setHttpHandlers 的语义一一对应 */
type Fake = {
  token: string
  route: string
  relogin: number
  notices: string[]
  cleared: number
}
function harness(): Fake {
  const f: Fake = { token: 'tok_live', route: 'chat', relogin: 0, notices: [], cleared: 0 }
  resetInterceptors()
  setHttpHandlers({
    // main.tsx：clearSession() + bootClear() + setSession(null) + setReconnect(true)
    relogin: () => { f.relogin++; f.cleared++; f.token = ''; f.route = 'pairing' },
    // main.tsx：toast(authzText(code), { tone: 'bad' }) —— 不碰会话、不碰路由
    notice: (text) => { f.notices.push(text) },
  })
  return f
}

// ---------------------------------------------------------------------------
// ① AuthN：401 清会话 + 跳配对页
// ---------------------------------------------------------------------------

test('401：token_invalid / token_expired / device_revoked 都清会话并跳配对页', () => {
  for (const code of AUTHN_CODES) {
    const f = harness()
    assert.equal(interceptFailure(401, code), 'authn', code)
    assert.equal(f.relogin, 1, `${code} 应该清态跳一次配对页`)
    assert.equal(f.token, '', `${code} 之后本地令牌必须清掉`)
    assert.equal(f.route, 'pairing', `${code} 之后应该在配对页`)
    assert.deepEqual(f.notices, [], `${code} 是 AuthN，不该只弹一句提示`)

    const again = interceptFailure(401, code, Date.now() + AUTHN_QUIET_MS + 1)
    assert.equal(again, 'authn')
    assert.equal(f.relogin, 2, '过了静默窗口，再收到 401 仍然要重新接一次')
  }
})

test('401：一次失败风暴只跳一次配对页（断网回来一堆请求同时 401）', () => {
  const f = harness()
  const t0 = 1_000_000
  for (let i = 0; i < 5; i++) assert.equal(interceptFailure(401, 'token_expired', t0 + i * 10), 'authn')
  assert.equal(f.relogin, 1, '同一个窗口里的 5 次 401 只该跳一次')
  assert.equal(f.cleared, 1)
  interceptFailure(401, 'token_expired', t0 + AUTHN_QUIET_MS + 1)
  assert.equal(f.relogin, 2, '窗口之外的 401 照常处理')
})

// ---------------------------------------------------------------------------
// ② AuthZ：403 只弹提示，不清态、不跳转、不重新登录
// ---------------------------------------------------------------------------

test('403：八个授权码都只弹提示，会话保留、页面不动、绝不重新登录', () => {
  assert.equal(AUTHZ_CODES.length, 8)
  for (const code of AUTHZ_CODES) {
    assert.equal(classifyFailure(403, code), 'authz', `${code} 必须先分流为 AuthZ`)
    const f = harness()
    assert.equal(interceptFailure(403, code), 'authz', code)
    assert.equal(f.relogin, 0, `${code} 绝不能触发重新登录`)
    assert.equal(f.cleared, 0, `${code} 绝不能清会话`)
    assert.equal(f.token, 'tok_live', `${code} 之后本地令牌必须还在`)
    assert.equal(f.route, 'chat', `${code} 之后必须留在当前页，不跳配对页`)
    assert.equal(f.notices.length, 1, `${code} 应该弹一句提示`)
    assert.ok(f.notices[0] && f.notices[0].length > 0)
    assert.ok(!f.notices[0].includes(code), `${code} 不该把错误码原样上屏`)
  }
})

test('403：三个高频码各说各的话（围栏 / 云端检视 / 角色不足），不是同一句通用文案', () => {
  for (const code of ['fence_denied', 'cloud_review_disabled', 'role_insufficient']) {
    const f = harness()
    interceptFailure(403, code)
    assert.equal(f.notices.length, 1)
    assert.equal(f.route, 'chat')
    assert.equal(f.relogin, 0)
  }
  const texts = ['fence_denied', 'cloud_review_disabled', 'role_insufficient'].map((c) => authzText(c))
  assert.equal(new Set(texts).size, 3, '三个码要给三句不同的话')
})

test('403：同一个 403 连着来几次就弹几次（提示不节流，只有 401 才节流）', () => {
  const f = harness()
  const t0 = 5_000
  for (let i = 0; i < 3; i++) interceptFailure(403, 'fence_denied', t0 + i * 10)
  assert.equal(f.notices.length, 3)
  assert.equal(f.relogin, 0)
})

// ---------------------------------------------------------------------------
// ③ 兜底：没有 code 的 5xx 不许当 401
// ---------------------------------------------------------------------------

test('5xx：没有码的 500 / 502 / 503 / 504 一律 other，不清会话也不弹授权提示', () => {
  for (const status of [500, 502, 503, 504]) {
    const f = harness()
    assert.equal(classifyFailure(status, undefined), 'other', `HTTP ${status} 不是 AuthN`)
    assert.equal(interceptFailure(status, undefined), 'other')
    assert.equal(f.relogin, 0, `${status} 不许踢回配对页`)
    assert.equal(f.token, 'tok_live', `${status} 之后令牌必须还在`)
    assert.equal(f.route, 'chat')
    assert.deepEqual(f.notices, [], `${status} 不是授权拒绝，不该弹「不允许」`)
  }
})

test('兜底：404 / 429 / 超时 / 断网（无状态码）都不是 AuthN，也不是 AuthZ', () => {
  const f = harness()
  for (const s of [400, 404, 409, 413, 422, 429]) assert.equal(interceptFailure(s, undefined), 'other', String(s))
  assert.equal(interceptFailure(undefined, 'timeout'), 'other')
  assert.equal(interceptFailure(undefined, 'disconnected'), 'other')
  assert.equal(interceptFailure(undefined, 'too_many'), 'other')
  assert.equal(f.relogin, 0)
  assert.equal(f.notices.length, 0)
  assert.equal(f.token, 'tok_live')
})

test('码优先于状态码：403 配 AuthN 码按 AuthN 处理，401 配 AuthZ 码按 AuthZ 处理', () => {
  assert.equal(classifyFailure(403, 'token_expired'), 'authn')
  assert.equal(classifyFailure(401, 'fence_denied'), 'authz')
})

test('老 Core 不带码时按状态兜底：401 → authn，403 → authz', () => {
  const f = harness()
  assert.equal(interceptFailure(401, undefined), 'authn')
  assert.equal(f.route, 'pairing')
  const g = harness()
  assert.equal(interceptFailure(403, undefined), 'authz')
  assert.equal(g.route, 'chat')
  assert.equal(g.relogin, 0)
  assert.equal(g.notices.length, 1)
})

// ---------------------------------------------------------------------------
// ④ 码表与取码
// ---------------------------------------------------------------------------

test('码表：AuthN 三码、AuthZ 八码，互不重叠；isAuthnCode / isAuthzCode 一致', () => {
  assert.deepEqual([...AUTHN_CODES], ['token_invalid', 'token_expired', 'device_revoked'])
  assert.deepEqual([...AUTHZ_CODES], ['fence_denied', 'role_insufficient', 'os_permission_denied', 'cloud_review_disabled', 'policy_locked', 'project_frozen', 'readonly_admin_violation', 'device_limit'])
  for (const c of AUTHN_CODES) { assert.equal(isAuthnCode(c), true); assert.equal(isAuthzCode(c), false) }
  for (const c of AUTHZ_CODES) { assert.equal(isAuthzCode(c), true); assert.equal(isAuthnCode(c), false) }
  for (const c of ['device_removed', 'lan_only', 'wrong_core', 'not_found', 'internal', '']) {
    assert.equal(isAuthnCode(c), false, c)
    assert.equal(isAuthzCode(c), false, c)
  }
})

test('failureCode：认 {error:{code}} 与平铺 {code}；非 JSON 与坏 JSON 都返回 undefined', async () => {
  const nested = new Response(JSON.stringify({ error: { code: 'fence_denied' } }), { status: 403, headers: { 'content-type': 'application/json' } })
  assert.equal(await failureCode(nested), 'fence_denied')
  const flat = new Response(JSON.stringify({ code: 'token_expired' }), { status: 401, headers: { 'content-type': 'application/json' } })
  assert.equal(await failureCode(flat), 'token_expired')
  const html = new Response('<html>bad gateway</html>', { status: 502, headers: { 'content-type': 'text/html' } })
  assert.equal(await failureCode(html), undefined)
  const broken = new Response('{', { status: 500, headers: { 'content-type': 'application/json' } })
  assert.equal(await failureCode(broken), undefined)
  // 读错误码不能把原来的 Response 吃掉：调用方还要接着用它
  assert.equal(nested.ok, false)
  assert.match(await nested.text(), /fence_denied/)
})

test('httpFetch（真正发请求的地方）：5xx 不清态、403 只提示、401 才清态跳转', async () => {
  const g = globalThis as any
  const tick = () => new Promise((r) => setTimeout(r, 5))
  const f = harness()

  // ① 没有码的 503：Core 正在重启 / 前面挡着网关 → 什么都不做，会话和页面原样
  g.fetch = async () => new Response('{}', { status: 503 })
  await httpFetch('http://core.lan/v1/projects')
  await tick()
  assert.equal(f.relogin, 0, '503 不许踢回配对页')
  assert.equal(f.token, 'tok_live')
  assert.equal(f.route, 'chat')
  assert.deepEqual(f.notices, [])

  // ② 403 + fence_denied：只弹一句，不清会话
  g.fetch = async () => new Response(JSON.stringify({ error: { code: 'fence_denied' } }), { status: 403 })
  await httpFetch('http://core.lan/v1/projects/../.ssh/id_rsa')
  await tick()
  assert.equal(f.relogin, 0)
  assert.equal(f.token, 'tok_live')
  assert.equal(f.notices.length, 1)

  // ③ 401 + device_revoked：清态 + 跳配对页
  g.fetch = async () => new Response(JSON.stringify({ error: { code: 'device_revoked' } }), { status: 401 })
  await httpFetch('http://core.lan/v1/projects')
  await tick()
  assert.equal(f.relogin, 1)
  assert.equal(f.route, 'pairing')
  assert.equal(f.token, '')

  // ④ 成功的请求不碰任何状态
  const before = { ...f }
  g.fetch = async () => new Response('{"ok":true}', { status: 200 })
  await httpFetch('http://core.lan/v1/projects')
  await tick()
  assert.deepEqual({ ...f }, before)
  delete g.fetch
})

test('没挂 handler 时不抛错（启动早期 / 访客页）：分类照常返回', () => {
  resetInterceptors()
  assert.equal(interceptFailure(401, 'device_revoked'), 'authn')
  assert.equal(interceptFailure(403, 'policy_locked'), 'authz')
  assert.equal(interceptFailure(503, undefined), 'other')
})
