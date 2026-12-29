// 加入 / 换一台 Familiar 之后的入口切换（src/entry-switch.ts）：先切成功，再退休本机核；失败整体回滚。
// 用例直接对着真文件跑（private-json / custom-entry 都是壳里同一份实现），只有导航与退休是假的 —— 那两件是窗口和看护的事。
// 直连 HTTP/HTTPS 远端：entry.json 与窗口加载都指向远端；
// 中继远端（<relay>/h/<host_id>）：只转 Noise WS，没有可加载网页 —— entry.json 与加载都写/加载包内前端 FIRST_OPEN_URL，
// custom-entry 保留中继 url + host_id + core_pub，绝不 loadURL(relay)。
import assert from 'node:assert/strict'
import { existsSync } from 'node:fs'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { cleanCustomEntry, readCustomEntry, writeCustomEntry } from '../dist/custom-entry.js'
import { FIRST_OPEN_URL } from '../dist/entry.js'
import { readPrivateJson, writePrivateJson } from '../dist/private-json.js'
import { customEntryFor, switchFailedText, switchToJoinedCore } from '../dist/entry-switch.js'

const SOLO = 'http://127.0.0.1:18820/'
const DIRECT = 'https://core.example/'
const DIRECT_BARE = 'https://core.example'
const RELAY = 'https://relay.example/h/ovfhx4r6tihnqhrg/'
const RELAY_BARE = 'https://relay.example/h/ovfhx4r6tihnqhrg'
const SESSION_DIRECT = { base: DIRECT_BARE, host_id: 'core-host', core_pub: 'pub-ed25519', access: 'a', refresh: 'r' }
const SESSION_RELAY = { base: RELAY_BARE, host_id: 'ovfhx4r6tihnqhrg', core_pub: 'pub-ed25519', access: 'a', refresh: 'r' }

/** 入口 / 自选入口落到临时目录里的真文件；load / retire 是假的，并把调用顺序记下来 */
async function withDeps(init, body) {
  const dir = await mkdtemp(join(tmpdir(), 'familiar-entry-switch-'))
  const entryFile = join(dir, 'entry.json')
  const customFile = join(dir, 'custom-entry.json')
  const order = []
  const loads = []
  const retires = []
  const logs = []
  if (init.entry) writePrivateJson(entryFile, { url: init.entry })
  if (init.custom) writeCustomEntry(customFile, init.custom)
  const deps = {
    entry: () => readPrivateJson(entryFile, (raw) => (typeof raw?.url === 'string' && raw.url ? raw.url : undefined)) ?? null,
    customEntry: () => readCustomEntry(customFile),
    saveEntry: (url) => {
      order.push(`entry:${url}`)
      if (init.entryWriteFails) return false // 写不进去：文件不动（磁盘满 / 权限）
      writePrivateJson(entryFile, { url })
      return true
    },
    saveCustomEntry: (e) => {
      order.push(e === null ? 'custom:null' : `custom:${e.url}`)
      if (init.customWriteFails) return false
      writeCustomEntry(customFile, e ?? null)
      return true
    },
    load: async (url) => { order.push(`load:${url}`); loads.push(url); return init.loadOk ?? true },
    retire: async (hostId) => { order.push(`retire:${hostId}`); retires.push(hostId); return init.retireOk ?? true },
    log: (message) => logs.push(message),
  }
  try {
    await body({ deps, dir, entryFile, customFile, order, loads, retires, logs })
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
}

test('本机入口仅改为 IPv6 环回别名时不重复写入或加载', () => withDeps({ entry: SOLO }, async ({ deps, order }) => {
  const base = 'http://[::1]:18820'
  const out = await switchToJoinedCore({ ...SESSION_DIRECT, base }, deps)
  assert.equal(out.switched, false)
  assert.deepEqual(order, ['retire:core-host'])
}))

// ---- 直连 HTTP/HTTPS 远端：照旧切到远端页面 ----
test('join 直连远端成功：entry.json 与 custom-entry 都指向远端，窗口真的 loadURL 远端，然后才退休本机核', () => withDeps({ entry: SOLO }, async ({ deps, entryFile, customFile, order, loads, retires }) => {
  const out = await switchToJoinedCore(SESSION_DIRECT, deps)
  assert.deepEqual(out, { ok: true, url: DIRECT, switched: true, retired: true })
  // 入口两处都指向远端（entry.json 带尾斜杠；custom-entry 是设置页那个形状，去尾斜杠）
  assert.deepEqual(readPrivateJson(entryFile, (r) => r), { url: DIRECT })
  assert.deepEqual(readCustomEntry(customFile), { url: DIRECT_BARE, host_id: 'core-host', core_pub: 'pub-ed25519', saved_at: readCustomEntry(customFile).saved_at })
  assert.equal(typeof readCustomEntry(customFile).saved_at, 'number')
  assert.deepEqual(loads, [DIRECT], '窗口加载的就是远端地址')
  assert.deepEqual(retires, ['core-host'], '本机核按绑定退休')
  assert.deepEqual(order, [`entry:${DIRECT}`, `custom:${DIRECT}`, `load:${DIRECT}`, 'retire:core-host'], '顺序：先切入口，再退休')
}))

test('切直连远端失败（页面没加载出来）：入口回滚原样，本机核不退休，返回可重试', () => withDeps({ entry: SOLO, loadOk: false }, async ({ deps, entryFile, customFile, order, loads, retires, logs }) => {
  const out = await switchToJoinedCore(SESSION_DIRECT, deps)
  assert.deepEqual(out, { ok: false, reason: 'load', url: DIRECT })
  assert.deepEqual(readPrivateJson(entryFile, (r) => r), { url: SOLO }, 'entry.json 退回原样')
  assert.equal(existsSync(customFile), false, '自选入口回到「没有」')
  assert.deepEqual(loads, [DIRECT], '只试了一次，没有偷偷重试')
  assert.deepEqual(retires, [], '本机核没退休（还能用）')
  assert.deepEqual(order, [`entry:${DIRECT}`, `custom:${DIRECT}`, `load:${DIRECT}`, `entry:${SOLO}`, 'custom:null'], '先回滚 entry，再回滚 custom')
  assert.match(logs.join('\n'), /回滚/)
}))

test('回滚还原原来的自选入口（不是一律清空）', () => withDeps({ entry: SOLO, custom: { url: 'https://mine.example', host_id: 'aaaaaaaaaaaaaaaa' }, loadOk: false }, async ({ deps, customFile }) => {
  const out = await switchToJoinedCore(SESSION_DIRECT, deps)
  assert.equal(out.ok, false)
  assert.equal(readCustomEntry(customFile).url, 'https://mine.example')
}))

test('entry.json 写不进去：什么都不动（不 load、不退休）', () => withDeps({ entry: SOLO, entryWriteFails: true }, async ({ deps, entryFile, loads, retires, logs }) => {
  const out = await switchToJoinedCore(SESSION_DIRECT, deps)
  assert.deepEqual(out, { ok: false, reason: 'write', url: DIRECT })
  assert.deepEqual(readPrivateJson(entryFile, (r) => r), { url: SOLO })
  assert.deepEqual(loads, [])
  assert.deepEqual(retires, [])
  assert.match(logs.join('\n'), /entry\.json/)
}))

test('custom-entry 写不进去：entry.json 回滚，不 load、不退休', () => withDeps({ entry: SOLO, customWriteFails: true }, async ({ deps, entryFile, loads, retires }) => {
  const out = await switchToJoinedCore(SESSION_DIRECT, deps)
  assert.deepEqual(out, { ok: false, reason: 'write', url: DIRECT })
  assert.deepEqual(readPrivateJson(entryFile, (r) => r), { url: SOLO })
  assert.deepEqual(loads, [])
  assert.deepEqual(retires, [])
}))

test('直连远端：已经在这台 Familiar 上（刷新令牌 / 同一条链接又来一次）：不切入口，但绑定换了照旧退休本机核', () => withDeps({ entry: DIRECT }, async ({ deps, loads, retires, order }) => {
  const out = await switchToJoinedCore(SESSION_DIRECT, deps)
  assert.deepEqual(out, { ok: true, url: DIRECT, switched: false, retired: true })
  assert.deepEqual(order, ['retire:core-host'], '一次写入都没有')
  assert.deepEqual(loads, [])
  assert.deepEqual(retires, ['core-host'])
}))

// ---- 中继远端：加载包内前端，绝不加载中继网页 ----
test('join 中继远端成功：entry.json=FIRST_OPEN_URL、custom-entry=中继（裸 url + host_id + core_pub），load(FIRST_OPEN_URL)，绝不 load(relay)，再退休', () => withDeps({ entry: SOLO }, async ({ deps, entryFile, customFile, order, loads, retires }) => {
  const out = await switchToJoinedCore(SESSION_RELAY, deps)
  assert.deepEqual(out, { ok: true, url: FIRST_OPEN_URL, switched: true, retired: true })
  assert.deepEqual(readPrivateJson(entryFile, (r) => r), { url: FIRST_OPEN_URL }, 'entry.json 绝不写中继 URL')
  assert.deepEqual(readCustomEntry(customFile), { url: RELAY_BARE, host_id: 'ovfhx4r6tihnqhrg', core_pub: 'pub-ed25519', saved_at: readCustomEntry(customFile).saved_at })
  assert.deepEqual(loads, [FIRST_OPEN_URL], '窗口加载的是包内前端')
  assert.equal(loads.includes(RELAY), false)
  assert.equal(loads.includes(RELAY_BARE), false)
  assert.deepEqual(retires, ['ovfhx4r6tihnqhrg'])
  assert.deepEqual(order, [`entry:${FIRST_OPEN_URL}`, `custom:${RELAY}`, `load:${FIRST_OPEN_URL}`, 'retire:ovfhx4r6tihnqhrg'])
}))

test('join 中继远端：before 已经是 FIRST_OPEN_URL 也必须重新 load 包内前端（preload 重注入 firstOpen:false + session、清掉 #join= hash）', () => withDeps({ entry: FIRST_OPEN_URL }, async ({ deps, entryFile, customFile, order, loads, retires }) => {
  const out = await switchToJoinedCore(SESSION_RELAY, deps)
  assert.deepEqual(out, { ok: true, url: FIRST_OPEN_URL, switched: true, retired: true })
  assert.deepEqual(readPrivateJson(entryFile, (r) => r), { url: FIRST_OPEN_URL })
  assert.equal(readCustomEntry(customFile).url, RELAY_BARE)
  assert.deepEqual(loads, [FIRST_OPEN_URL], '即使已经在分流页也重新加载')
  assert.deepEqual(retires, ['ovfhx4r6tihnqhrg'])
  assert.deepEqual(order, [`entry:${FIRST_OPEN_URL}`, `custom:${RELAY}`, `load:${FIRST_OPEN_URL}`, 'retire:ovfhx4r6tihnqhrg'])
}))

test('join 中继远端：before 为 null 也必须 load 包内前端并写入 entry.json=FIRST_OPEN_URL', () => withDeps({}, async ({ deps, entryFile, customFile, loads, retires }) => {
  const out = await switchToJoinedCore(SESSION_RELAY, deps)
  assert.deepEqual(out, { ok: true, url: FIRST_OPEN_URL, switched: true, retired: true })
  assert.deepEqual(readPrivateJson(entryFile, (r) => r), { url: FIRST_OPEN_URL })
  assert.equal(readCustomEntry(customFile).url, RELAY_BARE)
  assert.deepEqual(loads, [FIRST_OPEN_URL])
  assert.deepEqual(retires, ['ovfhx4r6tihnqhrg'])
}))

test('join 中继远端：旧脏 entry.json 就是中继 URL 时也不走「已在那台 Familiar」捷径，改写 entry.json 并 load 包内前端', () => withDeps({ entry: RELAY_BARE }, async ({ deps, entryFile, customFile, loads, retires }) => {
  const out = await switchToJoinedCore(SESSION_RELAY, deps)
  assert.deepEqual(out, { ok: true, url: FIRST_OPEN_URL, switched: true, retired: true })
  assert.deepEqual(readPrivateJson(entryFile, (r) => r), { url: FIRST_OPEN_URL }, '脏中继 entry.json 被修成包内前端')
  assert.equal(readCustomEntry(customFile).url, RELAY_BARE)
  assert.deepEqual(loads, [FIRST_OPEN_URL])
  assert.deepEqual(retires, ['ovfhx4r6tihnqhrg'])
}))

test('join 中继远端加载失败：entry.json / custom-entry 完整回滚，本机核不退休', () => withDeps({ entry: SOLO, loadOk: false }, async ({ deps, entryFile, customFile, order, loads, retires, logs }) => {
  const out = await switchToJoinedCore(SESSION_RELAY, deps)
  assert.deepEqual(out, { ok: false, reason: 'load', url: FIRST_OPEN_URL })
  assert.deepEqual(readPrivateJson(entryFile, (r) => r), { url: SOLO })
  assert.equal(existsSync(customFile), false)
  assert.deepEqual(loads, [FIRST_OPEN_URL], '只加载包内前端，绝不重试中继 URL')
  assert.deepEqual(retires, [])
  assert.deepEqual(order, [`entry:${FIRST_OPEN_URL}`, `custom:${RELAY}`, `load:${FIRST_OPEN_URL}`, `entry:${SOLO}`, 'custom:null'])
  assert.match(logs.join('\n'), /回滚/)
}))

test('join 中继远端回滚还原原来的自选入口', () => withDeps({ entry: SOLO, custom: { url: 'https://mine.example', host_id: 'aaaaaaaaaaaaaaaa' }, loadOk: false }, async ({ deps, customFile }) => {
  const out = await switchToJoinedCore(SESSION_RELAY, deps)
  assert.equal(out.ok, false)
  assert.equal(readCustomEntry(customFile).url, 'https://mine.example')
}))

test('join 中继远端 entry.json 写不进去：不 load、不退休', () => withDeps({ entry: SOLO, entryWriteFails: true }, async ({ deps, entryFile, loads, retires }) => {
  const out = await switchToJoinedCore(SESSION_RELAY, deps)
  assert.deepEqual(out, { ok: false, reason: 'write', url: FIRST_OPEN_URL })
  assert.deepEqual(readPrivateJson(entryFile, (r) => r), { url: SOLO })
  assert.deepEqual(loads, [])
  assert.deepEqual(retires, [])
}))

test('join 中继远端 custom-entry 写不进去：entry.json 回滚，不 load、不退休', () => withDeps({ entry: SOLO, customWriteFails: true }, async ({ deps, entryFile, loads, retires }) => {
  const out = await switchToJoinedCore(SESSION_RELAY, deps)
  assert.deepEqual(out, { ok: false, reason: 'write', url: FIRST_OPEN_URL })
  assert.deepEqual(readPrivateJson(entryFile, (r) => r), { url: SOLO })
  assert.deepEqual(loads, [])
  assert.deepEqual(retires, [])
}))

test('join 中继远端退休失败不影响「切成功」的结论（连接是好的，只记日志）', () => withDeps({ entry: SOLO, retireOk: false }, async ({ deps, loads, retires }) => {
  const out = await switchToJoinedCore(SESSION_RELAY, deps)
  assert.deepEqual(out, { ok: true, url: FIRST_OPEN_URL, switched: true, retired: false })
  assert.deepEqual(loads, [FIRST_OPEN_URL])
  assert.deepEqual(retires, ['ovfhx4r6tihnqhrg'])
}))

test('会话里没有可用地址：入口不动、本机核不退休', () => withDeps({ entry: SOLO }, async ({ deps, entryFile, retires, logs }) => {
  for (const session of [null, { base: '' }, { base: 'file:///etc/passwd' }]) {
    const out = await switchToJoinedCore(session, deps)
    assert.deepEqual(out, { ok: false, reason: 'no_base' })
  }
  assert.deepEqual(readPrivateJson(entryFile, (r) => r), { url: SOLO })
  assert.deepEqual(retires, [])
  assert.match(logs.join('\n'), /没有可用的入口地址/)
}))

test('可重试：第一次没切过去（回滚、本机核没退休），网络好了再走一遍就能成', () => withDeps({ entry: SOLO, loadOk: false }, async ({ deps, entryFile, customFile, retires }) => {
  const first = await switchToJoinedCore(SESSION_DIRECT, deps)
  assert.equal(first.ok, false)
  assert.deepEqual(retires, [])
  deps.load = async () => true // 用户点了「重试」，这次远端通了
  const again = await switchToJoinedCore(SESSION_DIRECT, deps)
  assert.deepEqual(again, { ok: true, url: DIRECT, switched: true, retired: true })
  assert.deepEqual(readPrivateJson(entryFile, (r) => r), { url: DIRECT })
  assert.equal(readCustomEntry(customFile).url, DIRECT_BARE)
  assert.deepEqual(retires, ['core-host'], '只有成功的那次才退休本机核')
}))

test('退休时抛错也只记日志：入口照样算切好了', () => withDeps({ entry: SOLO }, async ({ deps, logs }) => {
  deps.retire = async () => { throw new Error('powershell 不听话') }
  const out = await switchToJoinedCore(SESSION_DIRECT, deps)
  assert.equal(out.ok, true)
  assert.equal(out.retired, false)
  assert.match(logs.join('\n'), /退休本机核失败/)
}))

test('自选入口的形状过 cleanCustomEntry 那一关（设置页读得到）', () => {
  assert.deepEqual(cleanCustomEntry(customEntryFor(RELAY, SESSION_RELAY, 1700000000000)), {
    url: RELAY_BARE, host_id: 'ovfhx4r6tihnqhrg', core_pub: 'pub-ed25519', saved_at: 1700000000000,
  })
  assert.deepEqual(cleanCustomEntry(customEntryFor(DIRECT, SESSION_DIRECT, 1)), { url: DIRECT_BARE, host_id: 'core-host', core_pub: 'pub-ed25519', saved_at: 1 })
  assert.deepEqual(cleanCustomEntry(customEntryFor(RELAY, { base: RELAY_BARE }, 1)), { url: RELAY_BARE, saved_at: 1 }, '没有 host_id / core_pub 就不带这两个字段')
})

test('失败提示：中英各一条，带「重试」', () => {
  assert.match(switchFailedText('zh-CN').message, /没能切到/)
  assert.equal(switchFailedText('zh-CN').retry, '重试')
  assert.match(switchFailedText('en').message, /Could not switch/)
  assert.equal(switchFailedText('en').retry, 'Try again')
  assert.equal(switchFailedText('zh').detail, '请重试，或在设置里选择其他 Agent Computer。')
  assert.equal(switchFailedText('en-US').detail, 'Try again or choose another Agent Computer in Settings.')
})

test('挂起的 loadURL 超时只停止一次，先恢复会话再加载包内页，释放锁后能再次加入', () => withDeps({ entry: SOLO }, async ({ deps, retires }) => {
  const { JoinSwitch } = await import('../dist/entry-switch.js')
  const gate = new JoinSwitch()
  const calls = []
  const win = {
    loadURL(url) { calls.push(url); return url === DIRECT ? new Promise(() => {}) : Promise.resolve(true) },
    webContents: { stop() { calls.push('stop') } },
  }
  Object.assign(deps, { timeoutMs: 15, load: win.loadURL, stop: win.webContents.stop, restoreSession: () => calls.push('restore') })
  const first = gate.run(SESSION_DIRECT, deps)
  assert.equal(gate.run(SESSION_DIRECT, deps), first)
  assert.equal((await first).reason, 'load')
  assert.deepEqual(calls, [DIRECT, 'stop', 'restore', FIRST_OPEN_URL])
  assert.equal(deps.entry(), SOLO)
  assert.equal(gate.active, null)
  assert.deepEqual(retires, [])
  deps.load = async () => true
  assert.equal((await gate.run(SESSION_RELAY, deps)).ok, true)
  assert.equal(gate.active, null)
}))

test('写入口、写自选入口或导航取消都只恢复一次旧会话', async () => {
  for (const init of [{ entryWriteFails: true }, { customWriteFails: true }, {}]) {
    await withDeps({ entry: SOLO, ...init }, async ({ deps, retires }) => {
      let restored = 0
      deps.restoreSession = () => restored++
      deps.load = async () => { throw new Error('ERR_ABORTED') }
      assert.equal((await switchToJoinedCore(SESSION_DIRECT, deps)).ok, false)
      assert.equal(restored, 1)
      assert.equal(deps.entry(), SOLO)
      assert.deepEqual(retires, [])
    })
  }
})

test('包内回落也挂起时，第二次超时仍释放切换锁', () => withDeps({ entry: SOLO }, async ({ deps }) => {
  const { JoinSwitch } = await import('../dist/entry-switch.js')
  const gate = new JoinSwitch()
  let stops = 0
  Object.assign(deps, { timeoutMs: 10, load: () => new Promise(() => {}), stop: () => stops++ })
  assert.equal((await gate.run(SESSION_DIRECT, deps)).reason, 'load')
  assert.equal(stops, 2)
  assert.equal(gate.active, null)
}))

// ---- Wave5 兼容路径：只用 load/log 的调用方 - do not remove ----
const direct = { base: 'http://192.168.1.7:18820', host_id: 'ovfhx4r6tihnqhrg', core_pub: 'pub', node_id: 'win-fixture', access_token: 'a', refresh_token: 'r' }
const relay = { ...direct, base: `https://relay.example/h/${direct.host_id}` }
function recorded() {
  const calls = []
  return {
    calls,
    load: async (url) => { calls.push(['load', url]); return true },
    log: () => {},
  }
}

for (const session of [direct, relay]) {
  test(`${session.base} 首启只重载包内页面，窗口不参与退休本机核`, async () => {
    const deps = recorded()
    assert.deepEqual(await switchToJoinedCore(session, deps), { ok: true })
    assert.deepEqual(deps.calls, [['load', FIRST_OPEN_URL]])
  })
  test(`${session.base} 包内页失败保留本机核，再点重试才能切换`, async () => {
    const deps = recorded()
    for (const load of [async () => false, async () => { throw Error('load') }]) {
      assert.deepEqual(await switchToJoinedCore(session, { ...deps, load }), { ok: false, reason: 'load' })
      assert.deepEqual(deps.calls, [])
    }
    assert.equal((await switchToJoinedCore(session, deps)).ok, true)
    assert.deepEqual(deps.calls, [['load', FIRST_OPEN_URL]])
  })
}

test('运行中切主机由 Web 保留现场，不重载页面', async () => {
  const deps = recorded()
  assert.deepEqual(await switchToJoinedCore(direct, deps, false), { ok: true })
  assert.deepEqual(deps.calls, [])
})

test('脏会话不切换、不退休，缺主机身份的旧直连只重载页面', async () => {
  const deps = recorded()
  for (const bad of [null, {}, { ...direct, base: 'file:///x' }, { ...direct, access_token: '' }, { ...relay, core_pub: '' }]) {
    assert.deepEqual(await switchToJoinedCore(bad, deps), { ok: false, reason: 'invalid_session' })
  }
  assert.deepEqual(deps.calls, [])
  assert.equal((await switchToJoinedCore({ ...direct, host_id: undefined }, deps)).ok, true)
  assert.deepEqual(deps.calls, [['load', FIRST_OPEN_URL]])
})
