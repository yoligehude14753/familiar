// 入口状态机（src/entry-route.ts）：启动挑哪个入口、加载失败往哪走。
// 这一组用例把 beta28 L2-llmin 的 P0 钉住：本机核退休后 entry.json 还指着 127.0.0.1:<port> 时，
// 窗口不能再加载那个死地址、也不能每 3 秒轮换回它（就是那次「永久停在正在重试」）。
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { FIRST_OPEN_URL } from '../dist/entry.js'
import { resolveLoadFailure, resolveStart, resolveTarget, retiredRoute } from '../dist/entry-route.js'
import { SOLO_URL } from '../dist/local-core.js'

const SOLO = `${SOLO_URL}/`
const REMOTE = 'https://relay.example/h/ovfhx4r6tihnqhrg/'
const JOINED = { base: 'https://relay.example/h/ovfhx4r6tihnqhrg', host_id: 'ovfhx4r6tihnqhrg' }

test('启动：本机核退休、入口还指着本机 → 分流页（不再加载 127.0.0.1）', () => {
  const r = resolveStart({ entry: SOLO, sessionBase: undefined, installed: false })
  assert.deepEqual(r, { kind: 'first-open', url: FIRST_OPEN_URL, reason: 'local-retired' })
})

test('启动：本机核退休、会话里有远端 → 直接去远端（local-retired-repair，那是真入口）', () => {
  const r = resolveStart({ entry: SOLO, sessionBase: JOINED.base, installed: false })
  assert.deepEqual(r, { kind: 'remote', url: REMOTE, reason: 'local-retired-repair' })
})

test('启动：会话地址就是退休的本机核（没有别的去处）→ 分流页', () => {
  assert.equal(resolveStart({ entry: SOLO, sessionBase: SOLO_URL, installed: false }).url, FIRST_OPEN_URL)
  assert.equal(retiredRoute({ sessionBase: SOLO_URL }).reason, 'local-retired')
})

test('启动：本机核还在 → 照旧走本机核入口', () => {
  assert.deepEqual(resolveStart({ entry: SOLO, installed: true }), { kind: 'local', url: SOLO, reason: 'local' })
})

test('启动：退休后 entry.json 是空的，但会话是远端 → 去会话（和没退休时同一份顺序）', () => {
  assert.equal(resolveStart({ entry: null, sessionBase: JOINED.base, installed: false }).url, REMOTE)
})

test('启动：分流页 / 开发覆盖 / 出厂入口都照旧', () => {
  assert.equal(resolveStart({ entry: FIRST_OPEN_URL, installed: false }).kind, 'first-open')
  assert.deepEqual(resolveStart({ env: 'http://127.0.0.1:5173', installed: true }), { kind: 'dev', url: 'http://127.0.0.1:5173/', reason: 'env' })
  const bootstrap = resolveStart({ entry: null, installed: true, bootstrap: ['https://owner.example'] })
  assert.deepEqual(bootstrap, { kind: 'remote', url: 'https://owner.example/', reason: 'bootstrap' })
})

test('load 之前过一道：本机核退休了就换地址，其余原样（调用方明确要的地址不偷偷改）', () => {
  assert.equal(resolveTarget(SOLO_URL, { installed: false }).url, FIRST_OPEN_URL)
  assert.equal(resolveTarget(SOLO_URL, { installed: false, sessionBase: JOINED.base }).url, REMOTE)
  assert.equal(resolveTarget(SOLO_URL, { installed: true }).url, SOLO_URL)
  assert.equal(resolveTarget('https://mine.example/', { installed: false }).url, 'https://mine.example/')
  assert.equal(resolveTarget(`${FIRST_OPEN_URL}#own`, { installed: false, sessionBase: JOINED.base }).url, `${FIRST_OPEN_URL}#own`, '分流页不因为会话存在被顶掉，hash（#own / #join=）也不许丢')
})

test('加载失败：本机核退休 + 候选只有它 → divert 到分流页，不轮换回死地址', () => {
  const act = resolveLoadFailure({ url: SOLO_URL, installed: false, candidates: [SOLO] })
  assert.deepEqual(act, { action: 'divert', url: FIRST_OPEN_URL, reason: 'local-retired' })
  const repair = resolveLoadFailure({ url: SOLO_URL, installed: false, candidates: [SOLO], sessionBase: JOINED.base })
  assert.deepEqual(repair, { action: 'divert', url: REMOTE, reason: 'local-retired-repair' })
})

test('加载失败：候选里的本机地址在退休后剔掉，不轮换到它', () => {
  const act = resolveLoadFailure({ url: REMOTE, installed: false, candidates: [REMOTE, SOLO] })
  assert.deepEqual(act, { action: 'rotate', url: REMOTE })
  const both = resolveLoadFailure({ url: 'https://a.example/', installed: true, candidates: ['https://a.example/', SOLO] })
  assert.deepEqual(both, { action: 'rotate', url: SOLO }, '本机核还在时照旧轮到它')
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
    resolveLoadFailure({ url: 'https://relay.example/h/ovfhx4r6tihnqhrg/', installed: false, candidates: ['https://relay.example/h/ovfhx4r6tihnqhrg/'], env }),
    { action: 'rotate', url: 'https://relay.example/h/ovfhx4r6tihnqhrg/' },
  )
  // 本机核退休、地址是本机核（不是开发覆盖那个）：仍然直接回分流页
  assert.deepEqual(
    resolveLoadFailure({ url: SOLO, installed: false, candidates: [SOLO], sessionBase: undefined, env }),
    { action: 'divert', url: FIRST_OPEN_URL, reason: 'local-retired' },
  )
  // 没有开发覆盖时行为一个字不变
  assert.deepEqual(resolveStart({ entry: SOLO, sessionBase: undefined, installed: false }), { kind: 'first-open', url: FIRST_OPEN_URL, reason: 'local-retired' })
})
