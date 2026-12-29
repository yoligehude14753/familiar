// 干什么：Participant 公开访客页的契约单测（不连真实 Core / API，全部合成数据）：
//   ① `/#/participant?invite=token` 的路由解析与地址栏邀请擦除；
//   ② invite URL 解析（route.q / hash fallback，512 上限）与页面接线；
//   ③ redeem 本地校验、表单字段、响应映射与只落 4 个访客字段；
//   ④ scoped fetch 的 headers / credentials omit / 无 token URL；
//   ⑤ session_id 范围校验（loadSession 与 send ack）在页面层拒绝；
//   ⑥ revoked fail closed + 本地 sessionStorage 清除；
//   ⑦ 不触碰 owner 全局 API / CoreClient。
// 怎么跑（web/ 下）：bash test/run_all.sh participant
// 需要：web/node_modules；不依赖 Core，不依赖真实浏览器（SSR + 注入 fetcher / 假 router）。
import './focus-stub'
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import {
  PARTICIPANT_STORAGE_KEY,
  ParticipantApiError,
  clearParticipantCredential,
  createParticipantApi,
  isParticipantRoute,
  participantRevoked,
  readParticipantCredential,
  startupMode,
  type ParticipantCredential,
  type ParticipantFetch,
} from '../src/lib/participant'
import { buildHash, createRouter, parseHash, routeKey, router, type RouterDeps } from '../src/lib/router'
import { ParticipantMessageView, ParticipantPage } from '../src/pages/Participant'

const CRED: ParticipantCredential = {
  accessToken: 'pt_secret_token_123',
  participantId: 'p_1',
  sessionId: 's_a',
  displayName: '小王',
}

function memoryStorage() {
  const values = new Map<string, string>()
  const removed: string[] = []
  return {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => { values.set(key, value) },
    removeItem: (key: string) => { removed.push(key); values.delete(key) },
    values,
    removed,
  }
}

const json = (payload: unknown, status = 200) =>
  new Response(JSON.stringify(payload), { status, headers: { 'content-type': 'application/json' } })

/** 只看代码、不看注释：注释里出现 CoreClient 是说明「不使用它」，不是引用。 */
const codeOf = (path: string) =>
  readFileSync(path, 'utf8').replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/.*$/gm, '')

type RecordedCall = { path: string; init?: RequestInit }
function fakeFetch(respond: (path: string, init?: RequestInit) => Response | Promise<Response>) {
  const calls: RecordedCall[] = []
  const fetcher: ParticipantFetch = async (input, init) => {
    const path = String(input)
    calls.push({ path, init })
    return respond(path, init)
  }
  return { calls, fetcher }
}

function fakeRouterDeps(initialHash: string) {
  const calls: Array<{ kind: 'push' | 'replace'; state?: unknown; url?: string | null }> = []
  let entries: Array<{ state: unknown; url: string }> = [{ state: null, url: initialHash }]
  let at = 0
  const history = {
    get state(): unknown { return entries[at].state },
    pushState(state: unknown, _title: string, url?: string | null) {
      calls.push({ kind: 'push', state, url })
      entries = entries.slice(0, at + 1)
      entries.push({ state, url: url ?? entries[at].url })
      at = entries.length - 1
    },
    replaceState(state: unknown, _title: string, url?: string | null) {
      calls.push({ kind: 'replace', state, url })
      entries[at] = { state, url: url ?? entries[at].url }
    },
    back() {},
    go() {},
  }
  const location = { get hash(): string { return entries[at].url } }
  const store = new Map<string, string>()
  const sessionStorage = {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => { store.set(key, value) },
  }
  const deps: RouterDeps = { history, location, sessionStorage, events: null }
  return {
    deps,
    calls,
    get url() { return entries[at].url },
    get count() { return entries.length },
  }
}

test('hash parse：/#/participant?invite=token 解析成 participant 路由与 invite 查询参数', () => {
  const loc = parseHash('#/participant?invite=token_abc')
  assert.deepEqual(loc, { page: 'participant', q: { invite: 'token_abc' } })
  assert.equal(isParticipantRoute(loc.page), true)
  assert.equal(routeKey(loc), routeKey({ page: 'participant', q: { invite: 'token_abc' } }))
  assert.deepEqual(parseHash('#/participant?invite=tok%2B1%3D&from=x'), {
    page: 'participant',
    q: { invite: 'tok+1=', from: 'x' },
  })
  assert.deepEqual(parseHash('#/participant'), { page: 'participant', q: {} })
  assert.equal(buildHash({ page: 'participant' }), '#/participant')
  for (const page of ['chat', 'sessions', 'participant-public', '']) assert.equal(isParticipantRoute(page), false)
  assert.equal(startupMode('participant'), 'participant_public')
  for (const page of ['chat', 'settings', 'participant-public', '']) {
    assert.equal(startupMode(page), 'owner_core')
  }
})

test('invite URL redaction：replace("participant") 原地擦掉 invite，不新增历史也不留 token', () => {
  const nav = fakeRouterDeps('#/participant?invite=invite_secret_456')
  const r = createRouter(nav.deps)
  try {
    assert.deepEqual(r.getLocation(), { page: 'participant', q: { invite: 'invite_secret_456' } })
    assert.equal(nav.url, '#/participant?invite=invite_secret_456')
    r.replace('participant')
    assert.equal(nav.url, '#/participant')
    assert.ok(!nav.url.includes('invite') && !nav.url.includes('invite_secret_456'))
    assert.deepEqual(r.getLocation(), { page: 'participant', q: {} })
    assert.equal(r.getLocation().q?.invite, undefined)
    assert.equal(nav.count, 1, 'replace 不压栈')
    assert.equal(nav.calls.at(-1)?.kind, 'replace')
    assert.equal(nav.calls.at(-1)?.url, '#/participant')
    assert.equal(buildHash(r.getLocation()), '#/participant')
  } finally {
    r.destroy()
  }
})

test('ParticipantPage SSR：route.q.invite 显示加入表单且不把邀请 token 渲染进页面', () => {
  const prevHash = window.location.hash
  sessionStorage.clear()
  try {
    router.replace('participant', { invite: 'invite_route_secret' })
    const html = renderToStaticMarkup(h(ParticipantPage))
    assert.ok(html.includes('加入共享会话'))
    assert.ok(html.includes('你的显示名称'))
    assert.ok(!html.includes('invite_route_secret'))
    assert.ok(!html.includes('需要会话邀请'))
  } finally {
    router.replace('chat')
    sessionStorage.clear()
    window.location.hash = prevHash
  }
})

test('SSR 回归：存在有效 A 凭据时载入 B 邀请，显式邀请优先显示 B 加入表单且不显示 A 会话/名字/登录状态', () => {
  const prevHash = window.location.hash
  sessionStorage.clear()
  try {
    const oldA: ParticipantCredential = {
      accessToken: 'pt_old_a_token',
      participantId: 'p_old_a',
      sessionId: 's_old_a',
      displayName: '旧访客甲',
    }
    sessionStorage.setItem(PARTICIPANT_STORAGE_KEY, JSON.stringify(oldA))
    router.replace('participant', { invite: 'invite_fresh_b_987' })
    let html = renderToStaticMarkup(h(ParticipantPage))
    assert.ok(html.includes('加入共享会话'), 'B 邀请应显示加入表单')
    assert.ok(html.includes('你的显示名称'))
    assert.ok(!html.includes('invite_fresh_b_987'), '邀请 token 不渲染进页面')
    assert.ok(!html.includes(oldA.displayName), '不能显示 A 的显示名称')
    assert.ok(!html.includes(oldA.accessToken), '不能显示 A 的凭据')
    assert.ok(!html.includes('正在打开共享会话'), '不能停留在 A 的旧会话加载/登录状态')
    assert.ok(!html.includes('以 旧访客甲 的身份发言'))
    assert.ok(!html.includes('需要会话邀请'))

    // hash fallback 的新邀请同样优先于旧 sessionStorage 凭据
    router.replace('chat')
    window.location.hash = '#/participant?invite=invite_fallback_b_654'
    html = renderToStaticMarkup(h(ParticipantPage))
    assert.ok(html.includes('加入共享会话'))
    assert.ok(!html.includes('invite_fallback_b_654'))
    assert.ok(!html.includes(oldA.displayName))
    assert.ok(!html.includes('正在打开共享会话'))
  } finally {
    router.replace('chat')
    sessionStorage.clear()
    window.location.hash = prevHash
  }
})

test('inviteFromUrl fallback：hash 里的 invite 可解析，超过 512 字符拒绝，无 invite 显示提示', () => {
  const prevHash = window.location.hash
  sessionStorage.clear()
  try {
    router.replace('chat')
    window.location.hash = '#/participant?invite=fallback_tok_789'
    let html = renderToStaticMarkup(h(ParticipantPage))
    assert.ok(html.includes('加入共享会话'))
    assert.ok(!html.includes('fallback_tok_789'))

    window.location.hash = `#/participant?invite=${'x'.repeat(513)}`
    html = renderToStaticMarkup(h(ParticipantPage))
    assert.ok(html.includes('需要会话邀请'))
    assert.ok(html.includes('请打开邀请人发送的会话链接。'))

    window.location.hash = ''
    html = renderToStaticMarkup(h(ParticipantPage))
    assert.ok(html.includes('需要会话邀请'))
    assert.ok(!html.includes('加入共享会话'))
  } finally {
    router.replace('chat')
    window.location.hash = prevHash
    sessionStorage.clear()
  }
})

test('invite URL parse/redaction 接线：页面读 route.q/fallback 并在挂载与兑换成功后 replaceRoute("participant")', () => {
  const src = readFileSync('src/pages/Participant.tsx', 'utf8')
  assert.match(src, /const routeInvite = route\.q\.get\('invite'\) \?\? inviteFromUrl\(\)/)
  assert.match(src, /const \[invite, setInvite\] = useState<string \| null>\(\(\) => routeInvite\)/)
  assert.match(src, /useState<ParticipantCredential \| null>\(\(\) => \(routeInvite \? null : api\.restore\(\)\)\)/)
  assert.match(src, /window\.location\.hash\.split\('\?'\)\[1\]/)
  assert.match(src, /const value = params\.get\('invite'\)/)
  assert.match(src, /value && value\.length <= 512 \? value : null/)
  assert.match(src, /if \(invite\) replaceRoute\('participant'\)/)
  const redeem = src.slice(src.indexOf('const redeem = async'), src.indexOf('const send = async'))
  assert.ok(redeem.includes("replaceRoute('participant')"), '兑换成功后也要擦掉地址栏里的 invite')
  assert.ok(!/location\.hash\s*=/.test(src), '页面不直接改 location.hash，统一走 replaceRoute')
})

test('SSR 回归：无 invite 刷新仍按有效 sessionStorage 恢复会话，不显示邀请表单或需要邀请提示', () => {
  const prevHash = window.location.hash
  sessionStorage.clear()
  try {
    sessionStorage.setItem(PARTICIPANT_STORAGE_KEY, JSON.stringify(CRED))
    router.replace('participant')
    const html = renderToStaticMarkup(h(ParticipantPage))
    assert.ok(html.includes('正在打开共享会话'))
    assert.ok(!html.includes('加入共享会话'))
    assert.ok(!html.includes('需要会话邀请'))
    assert.ok(!html.includes(CRED.accessToken))
  } finally {
    router.replace('chat')
    sessionStorage.clear()
    window.location.hash = prevHash
  }
})

test('Participant 消息卡显示安全折叠工具过程和 Owner 已记录的模型来源', () => {
  const html = renderToStaticMarkup(h(ParticipantMessageView, { message: {
    message_id: 'assistant_trace_1',
    role: 'assistant',
    text: '报告已整理。',
    created_at: 1,
    model_source: { id: 'source-safe', kind: 'user', name: '合成模型', paid: true },
    model: 'model-safe',
    tools: [
      { label: '读了：报告.txt', status: 'ok', step: 1 },
      { label: '搜索了：预算口径', status: 'ok', step: 2 },
    ],
  } }))
  assert.ok(html.includes('合成模型'))
  assert.ok(html.includes('model-safe'))
  assert.ok(html.includes('付费'))
  assert.ok(html.includes('过程 · 2 步'))
  assert.ok(html.includes('读了：报告.txt'))
  assert.ok(html.includes('搜索了：预算口径'))
  assert.ok(!html.includes('tool_call_id'))
  assert.ok(!html.includes('tool_result'))
})

test('同 tab 长驻页切到新 invite：清空旧页面/草稿/轮询，异步加载回写与旧 token 不串到新邀请', () => {
  const src = readFileSync('src/pages/Participant.tsx', 'utf8')
  const switchBlock = src.slice(
    src.indexOf('if (routeInvite && routeInvite !== invite'),
    src.indexOf('useEffect(() => {\n    alive.current = true'),
  )
  assert.ok(switchBlock.length > 0, '必须在渲染期响应路由里的新 invite')
  for (const line of [
    'authEpoch.current += 1',
    'sendLock.current = false',
    'setInvite(routeInvite)',
    'setCredential(null)',
    'setSession(null)',
    "setDisplayName('')",
    "setDraft('')",
    'setCursor(0)',
    'setOlder(false)',
    "setNotice('')",
    "setError('')",
    'setLoading(true)',
    'setBusy(false)',
  ]) assert.ok(switchBlock.includes(line), `切换邀请必须清理旧状态：${line}`)

  const inviteEffect = src.slice(
    src.indexOf('if (invite) api.clear()'),
    src.indexOf('const revokeLocalAccess'),
  )
  assert.ok(inviteEffect.includes('if (invite) api.clear()'), '新邀请要先清掉旧 sessionStorage 凭据')
  assert.ok(inviteEffect.includes("if (invite) replaceRoute('participant')"), '邀请只留在内存状态，立刻从 URL 擦除')

  const loadEffect = src.slice(
    src.indexOf('if (!credential && !invite)'),
    src.indexOf('const poll = async'),
  )
  assert.ok(!loadEffect.includes('api.restore()'), '初始化之外不得在 effect 里二次 restore 旧凭据')

  const load = src.slice(src.indexOf('const loadSession = async'), src.indexOf('const redeem = async'))
  const poll = src.slice(src.indexOf('const poll = async'), src.indexOf('const redeem = async'))
  const redeem = src.slice(src.indexOf('const redeem = async'), src.indexOf('const send = async'))
  const send = src.slice(src.indexOf('const send = async'), src.indexOf('if (!credential) {'))
  for (const block of [load, poll, redeem, send]) {
    assert.ok(block.includes('authEpoch.current !== epoch'), '异步请求返回前必须校验当前凭据代次')
  }
  assert.ok(load.indexOf('authEpoch.current !== epoch') < load.indexOf('setSession('), '旧会话异步回写必须早于 setSession 拦截')
  assert.ok(send.indexOf('authEpoch.current !== epoch') < send.indexOf('setNotice('), '旧发送异步回写不得污染新状态')
  assert.ok(poll.includes('stopped') && poll.includes('alive.current'), '轮询必须在卸载/token 切换后停止并丢弃旧回包')
  assert.ok(src.includes('alive.current = false'), '组件卸载时接管异步请求为失效')
})

test('兑换与撤权收口：成功后不留 invite token，撤权清空本地状态且不再显示旧邀请加入表单', () => {
  const src = readFileSync('src/pages/Participant.tsx', 'utf8')
  const redeem = src.slice(src.indexOf('const redeem = async'), src.indexOf('const send = async'))
  assert.ok(redeem.includes("replaceRoute('participant')"), '兑换成功 URL 不泄露 token')
  assert.ok(!src.includes('dismissedInvites') && redeem.includes('setInvite(null)'), '兑换后消费掉邀请，不再可重放')
  const revoke = src.slice(src.indexOf('const revokeLocalAccess = () =>'), src.indexOf('const loadSession = async'))
  for (const line of [
    'api.clear()',
    'setCredential(null)',
    'setSession(null)',
    "setDraft('')",
    "setDisplayName('')",
    'setInvite(null)',
  ]) assert.ok(revoke.includes(line), `撤权必须清空旧状态：${line}`)
  assert.ok(
    src.includes('if (!credential) {\n    if (!invite) return <PageState kind="info" graceMs={0} title={t(\'需要会话邀请\')}'),
    '凭据与邀请都清空后只能显示需要邀请提示，不能回落到旧邀请加入表单',
  )
})

test('redeem 本地校验：空 invite/name 与超长字段不发请求，前后空白先 trim', async () => {
  const storage = memoryStorage()
  const { calls, fetcher } = fakeFetch(() => json({
    participant_token: 'pt_1', participant_id: 'p_1', session_id: 's_a',
  }))
  const api = createParticipantApi(fetcher, storage)
  const bad: Array<[string, string, string]> = [
    ['', '小王', 'invalid_invite'],
    ['   ', '小王', 'invalid_invite'],
    ['x'.repeat(513), '小王', 'invalid_invite'],
    ['invite_ok', '', 'invalid_name'],
    ['invite_ok', '   ', 'invalid_name'],
    ['invite_ok', 'x'.repeat(65), 'invalid_name'],
  ]
  for (const [invite, name, code] of bad) {
    await assert.rejects(() => api.redeem(invite, name), (e: unknown) => {
      assert.ok(e instanceof ParticipantApiError)
      assert.equal(e.code, code)
      assert.equal(e.status, 400)
      return true
    })
  }
  assert.equal(calls.length, 0)
  const credential = await api.redeem('  invite_once  ', '  小王  ')
  assert.equal(calls.length, 1)
  assert.deepEqual(JSON.parse(String(calls[0].init?.body)), {
    invite_token: 'invite_once',
    display_name: '小王',
  })
  assert.equal(credential.displayName, '小王')
  assert.equal(storage.values.size, 1)
})

test('redeem 字段与 scope：POST 只带 invite_token/display_name，响应只落 4 个访客字段', async () => {
  const storage = memoryStorage()
  const { calls, fetcher } = fakeFetch(() => json({
    participant_token: 'pt_123',
    participant_id: 'p_1',
    session_id: 's_a',
    display_name: '小王',
    owner_token: 'owner_must_not_leak',
    owner_id: 'o_1',
  }))
  const api = createParticipantApi(fetcher, storage)
  const credential = await api.redeem('invite_once', ' 小王 ')
  assert.deepEqual(credential, {
    accessToken: 'pt_123',
    participantId: 'p_1',
    sessionId: 's_a',
    displayName: '小王',
  })
  assert.equal(calls.length, 1)
  const call = calls[0]
  assert.equal(call.path, '/v1/participant/redeem')
  assert.equal(call.init?.method, 'POST')
  assert.equal(call.init?.credentials, 'omit')
  assert.equal(call.init?.cache, 'no-store')
  assert.equal(call.init?.redirect, 'error')
  assert.equal(call.init?.referrerPolicy, 'no-referrer')
  const headers = new Headers(call.init?.headers)
  assert.equal(headers.get('accept'), 'application/json')
  assert.equal(headers.get('content-type'), 'application/json')
  assert.equal(headers.get('authorization'), null)
  assert.equal(headers.get('cookie'), null)
  assert.deepEqual(JSON.parse(String(call.init?.body)), {
    invite_token: 'invite_once',
    display_name: '小王',
  })
  assert.equal(call.path.includes('invite_once'), false, 'invite token 只在 POST body，不进 URL')
  assert.equal(Object.keys(credential).sort().join(','), 'accessToken,displayName,participantId,sessionId')
  const raw = storage.values.get(PARTICIPANT_STORAGE_KEY)!
  assert.deepEqual(JSON.parse(raw), credential)
  assert.equal(storage.values.size, 1)
  assert.ok(!raw.includes('owner_must_not_leak') && !raw.includes('owner_id') && !raw.includes('owner_token'))
  assert.equal(readParticipantCredential(storage)?.accessToken, 'pt_123')
})

test('redeem 响应：access_token 优先、display_name 回退，坏形状报 bad_shape 且不写存储', async () => {
  const storage = memoryStorage()
  const { fetcher } = fakeFetch(() => json({
    access_token: 'at_1',
    participant_token: 'pt_old',
    participant_id: 'p_1',
    session_id: 's_a',
  }))
  const api = createParticipantApi(fetcher, storage)
  const credential = await api.redeem('invite_once', ' 小李 ')
  assert.deepEqual(credential, {
    accessToken: 'at_1',
    participantId: 'p_1',
    sessionId: 's_a',
    displayName: '小李',
  })
  const shapes = [
    { participant_token: 'pt', participant_id: 'p_1' },
    { participant_token: 'pt', session_id: 's_a' },
    { participant_id: 'p_1', session_id: 's_a' },
    { participant_token: 'x'.repeat(2049), participant_id: 'p_1', session_id: 's_a' },
  ]
  for (const payload of shapes) {
    const s = memoryStorage()
    const { fetcher: f } = fakeFetch(() => json(payload))
    const a = createParticipantApi(f, s)
    await assert.rejects(() => a.redeem('invite_once', '小李'), (e: unknown) => {
      assert.ok(e instanceof ParticipantApiError)
      assert.equal(e.code, 'bad_shape')
      assert.equal(e.status, 200)
      return true
    })
    assert.equal(s.values.size, 0)
    assert.equal(s.removed.length, 0)
  }
})

test('scoped fetch：bearer 头 + credentials omit，所有 token 不进 URL', async () => {
  const storage = memoryStorage()
  const { calls, fetcher } = fakeFetch((path) => {
    if (path.startsWith('/v1/participant/session')) {
      return json({ session_id: 's_a', title: 'A', messages: [], has_more: false, server_cursor: 7 })
    }
    if (path.startsWith('/v1/participant/events')) return json({ events: [], cursor: 3, revoked: false })
    return json({ message_id: 'm_1', session_id: 's_a', queued: true, duplicate: false })
  })
  const api = createParticipantApi(fetcher, storage)
  const session = await api.session(CRED)
  assert.equal(session.server_cursor, 7)
  await api.session(CRED, { limit: 20, before: 'm_prev' })
  const events = await api.events(CRED, -2.7)
  assert.equal(events.cursor, 3)
  await api.events(CRED, 9.9)
  const ack = await api.send(CRED, 'cm_1', '  hello  ')
  assert.equal(ack.message_id, 'm_1')
  assert.deepEqual(calls.map((c) => c.path), [
    '/v1/participant/session?limit=50',
    '/v1/participant/session?limit=20&before=m_prev',
    '/v1/participant/events?after=0&wait=1',
    '/v1/participant/events?after=9&wait=1',
    '/v1/participant/messages',
  ])
  const allowedQuery: Record<string, string[]> = {
    '/v1/participant/session': ['limit', 'before'],
    '/v1/participant/events': ['after', 'wait'],
    '/v1/participant/messages': [],
  }
  for (const call of calls) {
    const init = call.init!
    const headers = new Headers(init.headers)
    assert.equal(headers.get('authorization'), `Bearer ${CRED.accessToken}`)
    assert.equal(headers.get('accept'), 'application/json')
    assert.equal(headers.get('cookie'), null)
    assert.equal(init.credentials, 'omit')
    assert.equal(init.cache, 'no-store')
    assert.equal(init.redirect, 'error')
    assert.equal(init.referrerPolicy, 'no-referrer')
    const isPost = call.path === '/v1/participant/messages'
    assert.equal(headers.get('content-type'), isPost ? 'application/json' : null)
    assert.equal(init.method, isPost ? 'POST' : 'GET')
    assert.ok(call.path.startsWith('/v1/participant/'))
    assert.ok(!call.path.includes(CRED.accessToken))
    assert.ok(!/https?:\/\//.test(call.path))
    assert.ok(!/[?&](?:access_token|token|invite)=/.test(call.path))
    const parsed = new URL(call.path, 'https://same-origin.invalid')
    assert.equal(parsed.origin, 'https://same-origin.invalid')
    assert.equal(parsed.pathname, isPost ? '/v1/participant/messages' : call.path.split('?')[0])
    for (const key of parsed.searchParams.keys()) {
      assert.ok(allowedQuery[parsed.pathname].includes(key), `URL 查询参数只允许白名单：${key}`)
    }
  }
  assert.deepEqual(JSON.parse(String(calls[4].init?.body)), {
    client_message_id: 'cm_1',
    text: 'hello',
  })
})

test('send 本地校验：空白/超长文本拒绝且不发请求', async () => {
  const storage = memoryStorage()
  const { calls, fetcher } = fakeFetch(() => json({
    message_id: 'm_1', session_id: 's_a', queued: true, duplicate: false,
  }))
  const api = createParticipantApi(fetcher, storage)
  await assert.rejects(() => api.send(CRED, 'cm_1', '   '), (e: unknown) =>
    e instanceof ParticipantApiError && e.code === 'empty_message' && e.status === 400)
  await assert.rejects(() => api.send(CRED, 'cm_2', 'x'.repeat(60_001)), (e: unknown) =>
    e instanceof ParticipantApiError && e.code === 'text_too_long' && e.status === 413)
  assert.equal(calls.length, 0)
})

test('revoked fail closed：events 返回 revoked=true 或 401/403/410 都抛终端错误并判定为不可继续', async () => {
  const storage = memoryStorage()
  const revoked = createParticipantApi(fakeFetch(() =>
    json({ events: [], cursor: 4, revoked: true })).fetcher, storage)
  await assert.rejects(() => revoked.events(CRED, 0), (e: unknown) => {
    assert.ok(e instanceof ParticipantApiError)
    assert.equal(e.code, 'participant_revoked')
    assert.equal(e.status, 403)
    assert.equal(participantRevoked(e), true)
    return true
  })
  const expired = createParticipantApi(fakeFetch(() =>
    json({ error: { code: 'participant_expired', message: '已过期' } }, 401)).fetcher, storage)
  await assert.rejects(() => expired.session(CRED), (e: unknown) => {
    assert.ok(e instanceof ParticipantApiError)
    assert.equal(e.code, 'participant_expired')
    assert.equal(e.status, 401)
    assert.equal(e.message, '已过期')
    assert.equal(participantRevoked(e), true)
    return true
  })
  const gone = createParticipantApi(fakeFetch(() => json({ code: 'other' }, 410)).fetcher, storage)
  await assert.rejects(() => gone.session(CRED), (e: unknown) => {
    assert.ok(e instanceof ParticipantApiError)
    assert.equal(e.code, 'other')
    assert.equal(e.status, 410)
    assert.equal(participantRevoked(e), true)
    return true
  })
  for (const status of [401, 403, 410]) {
    assert.equal(participantRevoked(new ParticipantApiError('x', status)), true)
  }
  for (const code of ['participant_revoked', 'participant_expired']) {
    assert.equal(participantRevoked(new ParticipantApiError(code, 400)), true)
  }
  assert.equal(participantRevoked(new ParticipantApiError('not_found', 404)), false)
  assert.equal(participantRevoked(new Error('participant_revoked')), false)
  assert.equal(participantRevoked(null), false)
})

test('api 响应非 JSON 或非对象形状一律 bad_shape，不返回伪造数据', async () => {
  const bad = [
    () => new Response('not-json', { status: 200 }),
    () => json(null),
    () => json('text'),
  ]
  for (const make of bad) {
    const api = createParticipantApi(fakeFetch(make).fetcher, memoryStorage())
    await assert.rejects(() => api.session(CRED), (e: unknown) => {
      assert.ok(e instanceof ParticipantApiError)
      assert.equal(e.code, 'bad_shape')
      assert.equal(e.status, 200)
      return true
    })
  }
  const api500 = createParticipantApi(
    fakeFetch(() => new Response('boom', { status: 500 })).fetcher,
    memoryStorage(),
  )
  await assert.rejects(() => api500.session(CRED), (e: unknown) => {
    assert.ok(e instanceof ParticipantApiError)
    assert.equal(e.code, 'http_500')
    assert.equal(e.status, 500)
    assert.equal(participantRevoked(e), false)
    return true
  })
})

test('本地存储：坏/超长凭据读取即清除；有效凭据按 4 字段精确返回', () => {
  const cases = [
    '{not json',
    'null',
    '[]',
    JSON.stringify({ accessToken: 'pt', participantId: 'p', sessionId: 's' }),
    JSON.stringify({ ...CRED, accessToken: '' }),
    JSON.stringify({ ...CRED, accessToken: 'x'.repeat(2049) }),
    JSON.stringify({ ...CRED, participantId: 'x'.repeat(257) }),
    JSON.stringify({ ...CRED, sessionId: 'x'.repeat(257) }),
    JSON.stringify({ ...CRED, displayName: 'x'.repeat(65) }),
  ]
  for (const raw of cases) {
    const s = memoryStorage()
    s.setItem(PARTICIPANT_STORAGE_KEY, raw)
    assert.equal(readParticipantCredential(s), null, `应拒绝非法凭据：${raw.slice(0, 40)}`)
    assert.equal(s.values.has(PARTICIPANT_STORAGE_KEY), false)
    assert.ok(s.removed.includes(PARTICIPANT_STORAGE_KEY))
  }
  const s = memoryStorage()
  s.setItem(PARTICIPANT_STORAGE_KEY, JSON.stringify(CRED))
  assert.deepEqual(readParticipantCredential(s), CRED)
  assert.deepEqual(s.removed, [])
  const edge = {
    accessToken: 'a'.repeat(2048),
    participantId: 'p'.repeat(256),
    sessionId: 's'.repeat(256),
    displayName: 'n'.repeat(64),
  }
  s.setItem(PARTICIPANT_STORAGE_KEY, JSON.stringify(edge))
  assert.deepEqual(readParticipantCredential(s), edge)
})

test('clear 只清 participant key；默认存储是 sessionStorage 而非 localStorage', async () => {
  const s = memoryStorage()
  s.setItem(PARTICIPANT_STORAGE_KEY, JSON.stringify(CRED))
  s.setItem('pam.owner.keep', 'owner-value')
  const api = createParticipantApi(async () => json({}), s)
  api.clear()
  assert.equal(s.values.has(PARTICIPANT_STORAGE_KEY), false)
  assert.equal(s.values.get('pam.owner.keep'), 'owner-value')
  assert.deepEqual(s.removed, [PARTICIPANT_STORAGE_KEY])
  clearParticipantCredential(s)
  assert.equal(s.values.get('pam.owner.keep'), 'owner-value')

  sessionStorage.clear()
  localStorage.removeItem(PARTICIPANT_STORAGE_KEY)
  const defaultApi = createParticipantApi(async () => json({
    participant_token: 'pt_s', participant_id: 'p_s', session_id: 's_s',
  }))
  try {
    const credential = await defaultApi.redeem('invite_once', '小周')
    assert.equal(credential.accessToken, 'pt_s')
    assert.ok(sessionStorage.getItem(PARTICIPANT_STORAGE_KEY))
    assert.equal(localStorage.getItem(PARTICIPANT_STORAGE_KEY), null)
    defaultApi.clear()
    assert.equal(sessionStorage.getItem(PARTICIPANT_STORAGE_KEY), null)
    assert.equal(localStorage.getItem(PARTICIPANT_STORAGE_KEY), null)
  } finally {
    sessionStorage.clear()
    localStorage.removeItem(PARTICIPANT_STORAGE_KEY)
  }
})

test('owner 全局 API 不被调用：只发 /v1/participant/* 相对请求，不依赖 CoreClient 上下文', async () => {
  const storage = memoryStorage()
  const { calls, fetcher } = fakeFetch((path) => {
    if (path.startsWith('/v1/participant/session')) {
      return json({ session_id: 's_a', title: 'A', messages: [], has_more: false, server_cursor: 0 })
    }
    if (path.startsWith('/v1/participant/events')) return json({ events: [], cursor: 0, revoked: false })
    if (path === '/v1/participant/redeem') {
      return json({
        participant_token: 'pt_owner_check', participant_id: 'p_1', session_id: 's_a', owner_token: 'owner_secret',
      })
    }
    return json({ message_id: 'm_1', session_id: 's_a', queued: false, duplicate: false })
  })
  const api = createParticipantApi(fetcher, storage)
  const realFetch = globalThis.fetch
  let globalFetchCalls = 0
  globalThis.fetch = (async () => {
    globalFetchCalls += 1
    throw new Error('global fetch must not be called')
  }) as typeof fetch
  try {
    const credential = await api.redeem('invite_once', '小王')
    await api.session(credential)
    await api.events(credential, 0)
    await api.send(credential, 'cm_1', 'hello')
  } finally {
    globalThis.fetch = realFetch
  }
  assert.equal(globalFetchCalls, 0)
  assert.deepEqual(
    calls.map((c) => new URL(c.path, 'https://same-origin.invalid').pathname),
    ['/v1/participant/redeem', '/v1/participant/session', '/v1/participant/events', '/v1/participant/messages'],
  )
  for (const c of calls) {
    assert.ok(c.path.startsWith('/v1/participant/'))
    assert.ok(!c.path.startsWith('/v1/auth') && !c.path.includes('/v1/chat') &&
      !c.path.includes('/v1/rpc') && !c.path.includes('sessions.list'))
  }
  const participantSrc = readFileSync('src/lib/participant.ts', 'utf8')
  const participantCode = codeOf('src/lib/participant.ts')
  assert.ok(!/\bCoreClient\b/.test(participantCode))
  assert.ok(!participantCode.includes("from './client'"))
  assert.ok(participantSrc.includes("credentials: 'omit'"))
  assert.ok(!/credentials:\s*'include'/.test(participantSrc))
  const pageCode = codeOf('src/pages/Participant.tsx')
  for (const forbidden of ['CoreClient', 'useCore', 'useQuery', 'useEvents', 'ChatStore', 'client.request', 'localStorage']) {
    assert.ok(!pageCode.includes(forbidden), `Participant 页面不能引用 owner 全局层：${forbidden}`)
  }
  const main = readFileSync('src/main.tsx', 'utf8')
  assert.ok(/import \{[^}]*\bstartupMode\b[^}]*\} from '\.\/lib\/participant'/.test(main), 'main.tsx 从 participant 模块取路由边界判定')
  const entry = main.slice(main.indexOf('function Entry()'), main.indexOf('installChunkReload()'))
  assert.ok(entry.includes('const route = useRoute()'))
  assert.ok(entry.includes("if (startupMode(route.page) === 'participant_public') return <ParticipantPage />"))
  assert.ok(entry.includes('return <Root />'))
  for (const ownerCall of ['ensureSession(', 'new CoreClient', 'deviceLogin', 'autoLogin', 'fetch(', 'loadSession(']) {
    assert.ok(!entry.includes(ownerCall), `Entry 路由边界不能触发 owner 连接：${ownerCall}`)
  }
  assert.ok(entry.indexOf('<ParticipantPage />') < entry.indexOf('<Root />'), 'participant 分支必须先于 Root')
  assert.ok(/createRoot\(document\.getElementById\('root'\)!\)\.render\(<StrictMode><AppErrorBoundary><Entry \/>/.test(main))
  assert.ok(
    main.indexOf('function Root()') > 0 && main.indexOf('function Entry()') > main.indexOf('function Root()'),
    '路由边界 Entry 独立于带 owner hooks 的 Root',
  )
})

test('session_id 范围校验：session/load 与 send ack 不匹配时在页面层拒绝，不采用越界会话', () => {
  const src = readFileSync('src/pages/Participant.tsx', 'utf8')
  const load = src.slice(src.indexOf('const loadSession = async'), src.indexOf('const redeem = async'))
  assert.ok(load.includes('const next = await api.session(current, { limit: 50, before })'))
  const mismatch = load.indexOf('next.session_id !== current.sessionId')
  assert.ok(mismatch > 0, 'loadSession 必须比对 next.session_id 与当前凭据 sessionId')
  const guardThrow = load.indexOf("throw new Error('participant_scope_mismatch')")
  assert.ok(guardThrow > mismatch)
  assert.ok(load.includes('!Array.isArray(next.messages)'))
  assert.ok(load.includes("typeof next.server_cursor !== 'number'"))
  assert.ok(load.includes('Number.isSafeInteger(next.server_cursor)') && load.includes('next.server_cursor < 0'))
  const setSessionAt = load.indexOf('setSession(')
  assert.ok(setSessionAt > guardThrow, '范围校验必须早于任何 setSession')
  const send = src.slice(src.indexOf('const send = async'), src.indexOf('if (!credential) {'))
  assert.ok(send.includes('const ack = await api.send(credential, clientMessageId, text)'))
  const ackGuard = send.indexOf("if (ack.session_id !== credential.sessionId) throw new Error('participant_scope_mismatch')")
  assert.ok(ackGuard > 0, 'send ack 的 session_id 也必须与凭据一致')
  assert.ok(ackGuard < send.indexOf('setNotice('))
})

test('revoke 页面收口：清除本地凭据/会话、停止展示，token 不留在组件状态', () => {
  const src = readFileSync('src/pages/Participant.tsx', 'utf8')
  const revoke = src.slice(src.indexOf('const revokeLocalAccess = () =>'), src.indexOf('const loadSession = async'))
  assert.ok(revoke.includes('api.clear()'))
  assert.ok(revoke.includes('setCredential(null)'))
  assert.ok(revoke.includes('setSession(null)'))
  assert.ok(revoke.includes("setDraft('')"))
  assert.ok(revoke.includes("setError(t('你已无法访问这个会话。'))"))
  const load = src.slice(src.indexOf('const loadSession = async'), src.indexOf('const redeem = async'))
  assert.ok(load.includes('if (participantRevoked(e)) revokeLocalAccess()'))
  const poll = src.slice(src.indexOf('const poll = async'), src.indexOf('const redeem = async'))
  assert.ok(poll.includes('if (result.revoked) { revokeLocalAccess(); return }'))
  assert.ok(poll.includes('if (participantRevoked(e)) { revokeLocalAccess(); return }'))
  const send = src.slice(src.indexOf('const send = async'), src.indexOf('if (!credential) {'))
  assert.ok(send.includes('if (participantRevoked(e)) revokeLocalAccess()'))
})

test('旧邀请晚到的兑换结果不能覆盖同一标签页刚加入的新会话', async () => {
  const storage = memoryStorage()
  let resolveOld!: (r: Response) => void
  const late = new Promise<Response>((resolve) => { resolveOld = resolve })
  const old = createParticipantApi(() => late, storage)
  const recent = createParticipantApi(async () => json({
    participant_token: 'new_token', participant_id: 'new_user', session_id: 'new_session',
  }), storage)
  let current = true
  const pending = old.redeem('old_invite', '原参与者', () => current)
  current = false
  const active = await recent.redeem('new_invite', '新参与者')
  resolveOld(json({ participant_token: 'old_token', participant_id: 'old_user', session_id: 'old_session' }))
  await pending
  assert.deepEqual(recent.restore(), active)
})
