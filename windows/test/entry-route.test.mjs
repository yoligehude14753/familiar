// 入口状态机（src/entry-route.ts）：启动挑哪个入口、加载失败往哪走。
// 这一组用例把 beta28 L2-llmin 的 P0（本机核退休后 entry.json 还指着 127.0.0.1 不能永久重试）和
// 中继远端锁定问题（中继只转 Noise WS，不是可加载网页 → 包内前端 kind=relay，绝不被 preferLiveLocal 劫持）钉住。
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { FIRST_OPEN_URL } from '../dist/entry.js'
import { bundledPage, isShellDocument } from '../dist/entry-route.js'
import { hostUrl, pendingCoreBase, setPendingCoreBase } from '../dist/host.js'
import { GROUP_DISABLED_URL } from '../dist/features.js'
import { resolveLoadFailure, resolveStart, resolveTarget, retiredRoute } from '../dist/entry-route.js'
import { SOLO_URL } from '../dist/local-core.js'

const SOLO = `${SOLO_URL}/`
const REMOTE = 'https://core.example/'
const RELAY = 'https://relay.example/h/ovfhx4r6tihnqhrg/'
const RELAY_BARE = 'https://relay.example/h/ovfhx4r6tihnqhrg'
const JOINED = { base: 'https://core.example', host_id: 'core-host' }
const JOINED_RELAY = { base: RELAY_BARE, host_id: 'ovfhx4r6tihnqhrg' }

test('启动：本机核退休、入口还指着本机 → 分流页（不再加载 127.0.0.1）', () => {
  const r = resolveStart({ entry: SOLO, sessionBase: undefined, installed: false })
  assert.deepEqual(r, { kind: 'first-open', url: FIRST_OPEN_URL, reason: 'local-retired' })
})

test('启动：本机核退休、会话里有非中继远端 → 直接去远端（local-retired-repair，那是真入口）', () => {
  const r = resolveStart({ entry: SOLO, sessionBase: JOINED.base, installed: false })
  assert.deepEqual(r, { kind: 'remote', url: REMOTE, reason: 'local-retired-repair' })
})

test('启动：本机核退休、会话是中继 → 包内前端连中继（kind=relay，绝不加载中继网页）', () => {
  const r = resolveStart({ entry: SOLO, sessionBase: JOINED_RELAY.base, installed: false })
  assert.deepEqual(r, { kind: 'relay', url: FIRST_OPEN_URL, reason: 'local-retired-repair' })
  assert.equal(retiredRoute({ sessionBase: JOINED_RELAY.base }).kind, 'relay')
  assert.equal(retiredRoute({ sessionBase: JOINED_RELAY.base }).url, FIRST_OPEN_URL)
  assert.equal(retiredRoute({ sessionBase: JOINED_RELAY.base }).reason, 'local-retired-repair')
})

test('启动：会话地址就是退休的本机核 / 本机核地址 → 分流页', () => {
  assert.equal(resolveStart({ entry: SOLO, sessionBase: SOLO_URL, installed: false }).url, FIRST_OPEN_URL)
  assert.equal(retiredRoute({ sessionBase: SOLO_URL }).reason, 'local-retired')
  assert.equal(retiredRoute({ sessionBase: SOLO_URL }).kind, 'first-open')
  assert.equal(retiredRoute({ sessionBase: JOINED.base }).kind, 'remote')
})

test('启动：本机核还在 → 照旧走本机核入口', () => {
  assert.deepEqual(resolveStart({ entry: SOLO, installed: true }), { kind: 'local', url: SOLO, reason: 'local' })
})

test('启动：退休后 entry.json 是空的，但会话是远端 → 去会话（和没退休时同一份顺序）', () => {
  assert.equal(resolveStart({ entry: null, sessionBase: JOINED.base, installed: false }).url, REMOTE)
  assert.equal(resolveStart({ entry: null, sessionBase: JOINED.base, installed: false }).kind, 'remote')
})

test('启动：有效目标只有中继地址 → kind=relay 加载包内前端，绝不加载中继 URL', () => {
  const expected = { kind: 'relay', url: FIRST_OPEN_URL, reason: 'relay' }
  assert.deepEqual(resolveStart({ entry: RELAY, installed: true }), expected, '脏 entry.json 指向中继')
  assert.deepEqual(resolveStart({ entry: RELAY_BARE, installed: false }), expected)
  assert.deepEqual(resolveStart({ entry: null, sessionBase: RELAY_BARE, installed: true }), expected, '会话是中继、没有 entry')
  assert.deepEqual(resolveStart({ entry: null, sessionBase: RELAY_BARE, installed: false }), expected)
  assert.deepEqual(resolveStart({ entry: FIRST_OPEN_URL, sessionBase: RELAY_BARE, installed: false }), expected, '分流页 + 中继会话仍需连中继，不能被活核快路径劫持')
  assert.deepEqual(resolveStart({ entry: RELAY_BARE, sessionBase: JOINED.base, installed: true }), expected, 'entry 本身就是中继：永远不是网页入口')
  assert.deepEqual(resolveStart({ bootstrap: [RELAY_BARE], installed: true }), expected, '出厂入口是中继也不能加载中继网页')
})

test('启动：非中继 entry 优先于中继会话；分流页 / 开发覆盖 / 出厂入口照旧', () => {
  const entryWins = resolveStart({ entry: 'https://mine.example/', sessionBase: RELAY_BARE, installed: false })
  assert.deepEqual(entryWins, { kind: 'remote', url: 'https://mine.example/', reason: 'entry' })
  assert.equal(resolveStart({ entry: FIRST_OPEN_URL, installed: false }).kind, 'first-open')
  assert.equal(resolveStart({ entry: FIRST_OPEN_URL, installed: false }).reason, 'first-open')
  assert.deepEqual(resolveStart({ env: 'http://127.0.0.1:5173', installed: true }), { kind: 'dev', url: 'http://127.0.0.1:5173/', reason: 'env' })
  const bootstrap = resolveStart({ entry: null, installed: true, bootstrap: ['https://owner.example'] })
  assert.deepEqual(bootstrap, { kind: 'remote', url: 'https://owner.example/', reason: 'bootstrap' })
})

test('load 之前过一道：中继一律改写成包内前端；本机核退休换地址，其余原样', () => {
  assert.deepEqual(resolveTarget(RELAY, { installed: true }), { kind: 'relay', url: FIRST_OPEN_URL, reason: 'relay' })
  assert.deepEqual(resolveTarget(RELAY_BARE, { installed: false, sessionBase: JOINED.base }), { kind: 'relay', url: FIRST_OPEN_URL, reason: 'relay' })
  assert.deepEqual(resolveTarget(`${RELAY}#join=abc`, { installed: true }), { kind: 'relay', url: FIRST_OPEN_URL, reason: 'relay' })
  assert.equal(resolveTarget(SOLO_URL, { installed: false }).url, FIRST_OPEN_URL)
  assert.deepEqual(resolveTarget(SOLO_URL, { installed: false }), { kind: 'first-open', url: FIRST_OPEN_URL, reason: 'local-retired' })
  assert.equal(resolveTarget(SOLO_URL, { installed: false, sessionBase: JOINED.base }).url, REMOTE)
  assert.equal(resolveTarget(SOLO_URL, { installed: false, sessionBase: RELAY_BARE }).url, FIRST_OPEN_URL)
  assert.equal(resolveTarget(SOLO_URL, { installed: false, sessionBase: RELAY_BARE }).kind, 'relay')
  assert.equal(resolveTarget(SOLO_URL, { installed: true }).url, SOLO_URL)
  assert.equal(resolveTarget('https://mine.example/', { installed: false }).url, 'https://mine.example/')
  assert.equal(resolveTarget(`${FIRST_OPEN_URL}#own`, { installed: false, sessionBase: JOINED.base }).url, `${FIRST_OPEN_URL}#own`, '分流页不因为会话存在被顶掉，hash（#own / #join=）也不许丢')
})

test('加载失败：本机核退休 + 候选只有它 → divert 到分流页 / 会话远端，不轮换回死地址', () => {
  const act = resolveLoadFailure({ url: SOLO_URL, installed: false, candidates: [SOLO] })
  assert.deepEqual(act, { action: 'divert', url: FIRST_OPEN_URL, reason: 'local-retired' })
  const repair = resolveLoadFailure({ url: SOLO_URL, installed: false, candidates: [SOLO], sessionBase: JOINED.base })
  assert.deepEqual(repair, { action: 'divert', url: REMOTE, reason: 'local-retired-repair' })
  const relay = resolveLoadFailure({ url: SOLO_URL, installed: false, candidates: [SOLO], sessionBase: JOINED_RELAY.base })
  assert.deepEqual(relay, { action: 'divert', url: FIRST_OPEN_URL, reason: 'local-retired-repair' })
})

test('加载失败：候选里的本机地址在退休后剔掉，中继地址永远剔除', () => {
  const act = resolveLoadFailure({ url: REMOTE, installed: false, candidates: [REMOTE, SOLO] })
  assert.deepEqual(act, { action: 'rotate', url: REMOTE })
  const both = resolveLoadFailure({ url: 'https://a.example/', installed: true, candidates: ['https://a.example/', SOLO] })
  assert.deepEqual(both, { action: 'rotate', url: SOLO }, '本机核还在时照旧轮到它')
  const relayOnly = resolveLoadFailure({ url: REMOTE, installed: true, candidates: [REMOTE, RELAY] })
  assert.deepEqual(relayOnly, { action: 'rotate', url: REMOTE }, '不会轮换去加载中继网页')
  const relayBetween = resolveLoadFailure({ url: 'https://a.example/', installed: true, candidates: ['https://a.example/', RELAY, 'https://b.example/'] })
  assert.deepEqual(relayBetween, { action: 'rotate', url: 'https://b.example/' })
  const failedOnRelay = resolveLoadFailure({ url: RELAY, installed: true, candidates: [RELAY, REMOTE] })
  assert.deepEqual(failedOnRelay, { action: 'rotate', url: REMOTE }, '加载中继失败后换到可加载的远端')
  const noUsable = resolveLoadFailure({ url: 'https://a.example/', installed: false, candidates: [SOLO, RELAY] })
  assert.equal(noUsable.action, 'divert')
  assert.equal(noUsable.url, FIRST_OPEN_URL)
  const relaySession = resolveLoadFailure({ url: 'https://a.example/', installed: false, candidates: [RELAY], sessionBase: RELAY_BARE })
  assert.deepEqual(relaySession, { action: 'divert', url: FIRST_OPEN_URL, reason: 'local-retired-repair' })
})

test('加载失败：自己的页面 / 正在切入口都不动', () => {
  assert.deepEqual(resolveLoadFailure({ url: FIRST_OPEN_URL, installed: false, candidates: [] }), { action: 'ignore', why: 'own-page' })
  assert.deepEqual(resolveLoadFailure({ url: REMOTE, installed: false, candidates: [REMOTE], switching: true }), { action: 'ignore', why: 'switching' })
})

test('P0 回归：退休后的启动 + 失败循环里，127.0.0.1 只碰一次（就是那次启动），之后停在分流页', () => {
  // 复刻 main.ts 的两处：启动按 resolveStart 挑地址，did-fail-load 按 resolveLoadFailure 决定往哪走
  const facts = { entry: SOLO, sessionBase: undefined, installed: false }
  let candidates = [resolveStart(facts).url]
  let url = candidates[0]
  const loads = []
  const actions = []
  for (let i = 0; i < 6; i++) {
    loads.push(url)
    const act = resolveLoadFailure({ url, installed: false, candidates })
    actions.push(act.action)
    if (act.action === 'ignore') break
    if (act.action === 'divert') { candidates = [act.url]; url = act.url; break }
    url = act.url
  }
  assert.deepEqual(loads, [FIRST_OPEN_URL], '启动根本不去加载退休的本机核')
  assert.deepEqual(actions, ['ignore'], '分流页加载失败也不轮换（不会再有 3 秒一条 ERR_CONNECTION_REFUSED）')
  assert.equal(loads.filter((u) => u.includes('127.0.0.1')).length, 0)
})

test('中继回归：启动落到 kind=relay 后只加载包内前端，失败循环也不会碰中继或 127.0.0.1', () => {
  const facts = { entry: RELAY_BARE, sessionBase: undefined, installed: true }
  let candidates = [resolveStart(facts).url]
  let url = candidates[0]
  const loads = []
  for (let i = 0; i < 4; i++) {
    loads.push(url)
    const act = resolveLoadFailure({ url, installed: true, candidates })
    if (act.action === 'ignore') break
    if (act.action === 'divert') { candidates = [act.url]; url = act.url; break }
    url = act.url
  }
  assert.deepEqual(loads, [FIRST_OPEN_URL])
  assert.ok(loads.every((u) => !u.includes('/h/') && !u.includes('127.0.0.1')))
})

test('启动自愈：main.ts 在 route.kind=relay 时把脏 entry.json 修成 FIRST_OPEN_URL', () => {
  const src = readFileSync(new URL('../src/main.ts', import.meta.url), 'utf8')
  assert.match(src, /route\.kind === 'relay'[\s\S]{0,500}saveEntry\(FIRST_OPEN_URL\)/)
})

// ---- NEW-03 的优判：开发覆盖 PAM_WEB_URL 在状态机最前面，不许被「本机核退休」那条规则改掉 ----
test('开发覆盖优先：PAM_WEB_URL 指着本机核端口、本机核又退休了，也照它加载（kind=dev，reason=env）', () => {
  const env = `${SOLO}/`
  for (const installed of [true, false]) {
    assert.deepEqual(resolveStart({ env, entry: SOLO, sessionBase: JOINED.base, installed }), { kind: 'dev', url: env, reason: 'env' }, String(installed))
  }
  // 开发覆盖连不上：就地重试它自己，不转分流页、不换本机核（不然调试时永远看不到那个地址的真错误）
  for (const installed of [true, false]) {
    assert.deepEqual(
      resolveLoadFailure({ url: env, installed, candidates: [env], sessionBase: JOINED.base, env }),
      { action: 'rotate', url: env },
      String(installed),
    )
  }
})

test('开发覆盖只影响它自己：别的地址失败照旧按原来的规则走', () => {
  const env = 'http://127.0.0.1:5173/'
  assert.deepEqual(
    resolveLoadFailure({ url: REMOTE, installed: false, candidates: [REMOTE], env }),
    { action: 'rotate', url: REMOTE },
  )
  // 本机核退休、地址是本机核（不是开发覆盖那个）：仍然直接回分流页
  assert.deepEqual(
    resolveLoadFailure({ url: SOLO, installed: false, candidates: [SOLO], sessionBase: undefined, env }),
    { action: 'divert', url: FIRST_OPEN_URL, reason: 'local-retired' },
  )
  // 没有开发覆盖时行为一个字不变
  assert.deepEqual(resolveStart({ entry: SOLO, sessionBase: undefined, installed: false }), { kind: 'first-open', url: FIRST_OPEN_URL, reason: 'local-retired' })
})

test('localhost 与 127.0.0.1 同端口均拉起本机核，协议或端口不同仍为远端', async () => {
  const { SOLO_URL, isLocalCoreUrl } = await import('../dist/local-core.js')
  const local = SOLO_URL.replace('127.0.0.1', 'localhost')
  assert.equal(isLocalCoreUrl(local), true)
  assert.equal(resolveTarget(local, { installed: true }).kind, 'local')
  assert.equal(resolveTarget(local, { installed: false }).url, FIRST_OPEN_URL)
  assert.equal(isLocalCoreUrl(local.replace('http:', 'https:')), false)
  assert.equal(isLocalCoreUrl('http://localhost:1234'), false)
})

// ---- Wave5 bundled-page 安全闸：网络入口从来不是窗口文档 - do not remove ----
const targets = ['http://127.0.0.1:18820/', 'http://192.168.1.25:18820/', 'http://100.64.5.1:18820/', 'https://remote.example/', 'https://relay.example/h/ovfhx4r6tihnqhrg/']

test('所有网络入口固定加载包内首页，设置和清理登录地址不会改变授权来源', () => {
  for (const target of targets) {
    assert.equal(isShellDocument(target), false)
    assert.equal(bundledPage(target), FIRST_OPEN_URL)
    setPendingCoreBase(target)
    assert.equal(pendingCoreBase(), target.slice(0, -1))
    assert.equal(hostUrl(), FIRST_OPEN_URL)
    setPendingCoreBase(null)
    assert.equal(pendingCoreBase(), null)
    assert.equal(hostUrl(), FIRST_OPEN_URL)
  }
})

test('包内的加入链接、设置页、首启子页和无团队说明页保留原路由', () => {
  for (const page of [FIRST_OPEN_URL, `${FIRST_OPEN_URL}#join=abc`, `${FIRST_OPEN_URL}?_r=123#/settings`, `${FIRST_OPEN_URL}#own`, GROUP_DISABLED_URL]) {
    assert.equal(isShellDocument(page), true)
    assert.equal(bundledPage(page), page)
  }
})

test('只有指定的包内文档可进入主框架，其他资源不能替代首页', () => {
  for (const page of ['app://elsewhere/index.html', 'app://familiar:80/index.html', 'app://user@familiar/index.html', 'app://familiar/other.html', 'app://familiar/assets/index.js', 'data:text/plain,x', 'file:///index.html', 'about:blank', '']) {
    assert.equal(isShellDocument(page), false, page)
    assert.equal(bundledPage(page), FIRST_OPEN_URL, page)
  }
})
