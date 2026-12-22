// 加入 / 换一台 Familiar 之后的入口切换（src/entry-switch.ts）：先切成功，再退休本机核；失败整体回滚。
// 用例直接对着真文件跑（private-json / custom-entry 都是壳里同一份实现），只有导航与退休是假的 —— 那两件是窗口和看护的事。
import assert from 'node:assert/strict'
import { existsSync } from 'node:fs'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { cleanCustomEntry, readCustomEntry, writeCustomEntry } from '../dist/custom-entry.js'
import { readPrivateJson, writePrivateJson } from '../dist/private-json.js'
import { customEntryFor, switchFailedText, switchToJoinedCore } from '../dist/entry-switch.js'

const SOLO = 'http://127.0.0.1:18820/'
const REMOTE = 'https://relay.example/h/ovfhx4r6tihnqhrg/'
const REMOTE_BARE = 'https://relay.example/h/ovfhx4r6tihnqhrg'
const SESSION = { base: REMOTE_BARE, host_id: 'ovfhx4r6tihnqhrg', core_pub: 'pub-ed25519', access: 'a', refresh: 'r' }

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

test('join 成功：entry.json 与 custom-entry 都指向远端，窗口真的 loadURL 远端，然后才退休本机核', () => withDeps({ entry: SOLO }, async ({ deps, entryFile, customFile, order, loads, retires }) => {
  const out = await switchToJoinedCore(SESSION, deps)
  assert.deepEqual(out, { ok: true, url: REMOTE, switched: true, retired: true })
  // 入口两处都指向远端（entry.json 带尾斜杠；custom-entry 是设置页那个形状，去尾斜杠）
  assert.deepEqual(readPrivateJson(entryFile, (r) => r), { url: REMOTE })
  assert.deepEqual(readCustomEntry(customFile), { url: REMOTE_BARE, host_id: 'ovfhx4r6tihnqhrg', core_pub: 'pub-ed25519', saved_at: readCustomEntry(customFile).saved_at })
  assert.equal(typeof readCustomEntry(customFile).saved_at, 'number')
  assert.deepEqual(loads, [REMOTE], '窗口加载的就是远端地址')
  assert.deepEqual(retires, ['ovfhx4r6tihnqhrg'], '本机核按绑定退休')
  assert.deepEqual(order, [`entry:${REMOTE}`, `custom:${REMOTE}`, `load:${REMOTE}`, 'retire:ovfhx4r6tihnqhrg'], '顺序：先切入口，再退休')
}))

test('切入口失败（远端页面没加载出来）：入口回滚原样，本机核不退休，返回可重试', () => withDeps({ entry: SOLO, loadOk: false }, async ({ deps, entryFile, customFile, order, loads, retires, logs }) => {
  const out = await switchToJoinedCore(SESSION, deps)
  assert.deepEqual(out, { ok: false, reason: 'load', url: REMOTE })
  assert.deepEqual(readPrivateJson(entryFile, (r) => r), { url: SOLO }, 'entry.json 退回原样')
  assert.equal(existsSync(customFile), false, '自选入口回到「没有」')
  assert.deepEqual(loads, [REMOTE], '只试了一次，没有偷偷重试')
  assert.deepEqual(retires, [], '本机核没退休（还能用）')
  assert.deepEqual(order, [`entry:${REMOTE}`, `custom:${REMOTE}`, `load:${REMOTE}`, `entry:${SOLO}`, 'custom:null'], '先回滚 entry，再回滚 custom')
  assert.match(logs.join('\n'), /回滚/)
}))

test('回滚还原原来的自选入口（不是一律清空）', () => withDeps({ entry: SOLO, custom: { url: 'https://mine.example', host_id: 'aaaaaaaaaaaaaaaa' }, loadOk: false }, async ({ deps, customFile }) => {
  const out = await switchToJoinedCore(SESSION, deps)
  assert.equal(out.ok, false)
  assert.equal(readCustomEntry(customFile).url, 'https://mine.example')
}))

test('entry.json 写不进去：什么都不动（不 load、不退休）', () => withDeps({ entry: SOLO, entryWriteFails: true }, async ({ deps, entryFile, loads, retires, logs }) => {
  const out = await switchToJoinedCore(SESSION, deps)
  assert.deepEqual(out, { ok: false, reason: 'write', url: REMOTE })
  assert.deepEqual(readPrivateJson(entryFile, (r) => r), { url: SOLO })
  assert.deepEqual(loads, [])
  assert.deepEqual(retires, [])
  assert.match(logs.join('\n'), /entry\.json/)
}))

test('custom-entry 写不进去：entry.json 回滚，不 load、不退休', () => withDeps({ entry: SOLO, customWriteFails: true }, async ({ deps, entryFile, loads, retires }) => {
  const out = await switchToJoinedCore(SESSION, deps)
  assert.deepEqual(out, { ok: false, reason: 'write', url: REMOTE })
  assert.deepEqual(readPrivateJson(entryFile, (r) => r), { url: SOLO })
  assert.deepEqual(loads, [])
  assert.deepEqual(retires, [])
}))

test('已经在这台 Familiar 上（刷新令牌 / 同一条链接又来一次）：不切入口，但绑定换了照旧退休本机核', () => withDeps({ entry: REMOTE }, async ({ deps, loads, retires, order }) => {
  const out = await switchToJoinedCore(SESSION, deps)
  assert.deepEqual(out, { ok: true, url: REMOTE, switched: false, retired: true })
  assert.deepEqual(order, ['retire:ovfhx4r6tihnqhrg'], '一次写入都没有')
  assert.deepEqual(loads, [])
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

test('退休失败不影响「切成功」的结论（连接是好的，只记日志）', () => withDeps({ entry: SOLO, retireOk: false }, async ({ deps, retires }) => {
  const out = await switchToJoinedCore(SESSION, deps)
  assert.deepEqual(out, { ok: true, url: REMOTE, switched: true, retired: false })
  assert.deepEqual(retires, ['ovfhx4r6tihnqhrg'])
}))

test('可重试：第一次没切过去（回滚、本机核没退休），网络好了再走一遍就能成', () => withDeps({ entry: SOLO, loadOk: false }, async ({ deps, entryFile, customFile, retires }) => {
  const first = await switchToJoinedCore(SESSION, deps)
  assert.equal(first.ok, false)
  assert.deepEqual(retires, [])
  deps.load = async () => true // 用户点了「重试」，这次远端通了
  const again = await switchToJoinedCore(SESSION, deps)
  assert.deepEqual(again, { ok: true, url: REMOTE, switched: true, retired: true })
  assert.deepEqual(readPrivateJson(entryFile, (r) => r), { url: REMOTE })
  assert.equal(readCustomEntry(customFile).url, REMOTE_BARE)
  assert.deepEqual(retires, ['ovfhx4r6tihnqhrg'], '只有成功的那次才退休本机核')
}))

test('退休时抛错也只记日志：入口照样算切好了', () => withDeps({ entry: SOLO }, async ({ deps, logs }) => {
  deps.retire = async () => { throw new Error('powershell 不听话') }
  const out = await switchToJoinedCore(SESSION, deps)
  assert.equal(out.ok, true)
  assert.equal(out.retired, false)
  assert.match(logs.join('\n'), /退休本机核失败/)
}))

test('自选入口的形状过 cleanCustomEntry 那一关（设置页读得到）', () => {
  assert.deepEqual(cleanCustomEntry(customEntryFor(REMOTE, SESSION, 1700000000000)), {
    url: REMOTE_BARE, host_id: 'ovfhx4r6tihnqhrg', core_pub: 'pub-ed25519', saved_at: 1700000000000,
  })
  assert.deepEqual(cleanCustomEntry(customEntryFor(REMOTE, { base: REMOTE_BARE }, 1)), { url: REMOTE_BARE, saved_at: 1 }, '没有 host_id / core_pub 就不带这两个字段')
})

test('失败提示：中英各一条，带「重试」', () => {
  assert.match(switchFailedText('zh-CN').message, /没能切到/)
  assert.equal(switchFailedText('zh-CN').retry, '重试')
  assert.match(switchFailedText('en').message, /Could not switch/)
  assert.equal(switchFailedText('en').retry, 'Try again')
})
