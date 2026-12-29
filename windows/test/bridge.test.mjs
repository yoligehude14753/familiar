// 壳给网页的能力列表：含 mic（Windows 网页录音，语音输入走 Core）；不含 dictation（壳不内置识别引擎）
import assert from "node:assert/strict";
import { test } from "node:test";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { execModeConfirmation } from "../dist/exec-mode-confirmation.js";
import { shellCapabilities } from "../dist/capabilities.js";
import { FIRST_OPEN_URL, setPendingCoreBase, setChoosingHost } from "../dist/host.js";
import { createRequire } from 'node:module'
import { readdirSync } from 'node:fs'
import { setImmediate as nextTurn } from 'node:timers/promises'


test("capabilities always include mic, with or without the bundled Core", () => {
  assert.ok(shellCapabilities(false).includes("mic"));
  assert.ok(shellCapabilities(true).includes("mic"));
  assert.ok(shellCapabilities(false).includes("native_transport"));
  assert.ok(shellCapabilities(false).includes("node_projects"));
  assert.ok(shellCapabilities(true).includes("native_transport"));
  assert.ok(shellCapabilities(true).includes("node_projects"));
});

test("capabilities never claim a native dictation engine", () => {
  assert.equal(shellCapabilities(true).includes("dictation"), false);
});

test("local-Core capabilities only come with the bundled Core", () => {
  assert.equal(shellCapabilities(false).includes("local_core"), false);
  assert.deepEqual(shellCapabilities(true).slice(-4), ["local_core", "own_familiar", "keep_awake", "login_item"]);
});

test('full access confirmations are durable and scoped to the current host and owner', (t) => {
  for (const bundled of [false, true]) assert.ok(shellCapabilities(bundled).includes('exec_mode_confirmation'))
  const dir = mkdtempSync(join(tmpdir(), 'familiar-confirm-'))
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  const path = join(dir, 'exec-mode-confirmations.json')
  const session = { base: 'https://example.org', host_id: 'host-A', owner_id: 'owner-A', token: 'secret' }
  const key = 'pam.execMode.full.["host-A","owner-A"]'
  const other = { ...session, owner_id: 'owner-B' }
  const otherKey = 'pam.execMode.full.["host-A","owner-B"]'
  for (const invalid of [null, other, { ...session, host_id: 'host-B' }, { ...session, owner_id: '' }]) {
    assert.equal(execModeConfirmation(path, invalid, key, true).ok, false)
    assert.equal(execModeConfirmation(path, invalid, key, false).ok, false)
  }
  assert.deepEqual(execModeConfirmation(path, session, key, false), { ok: true, confirmed: false })
  assert.deepEqual(execModeConfirmation(path, session, key, true), { ok: true })
  const file = JSON.parse(readFileSync(path, 'utf8'))
  assert.equal(file.length, 1)
  assert.match(file[0], /^[0-9a-f]{64}$/)
  assert.equal(execModeConfirmation(path, other, otherKey, false).confirmed, false)
  assert.equal(execModeConfirmation(path, other, otherKey, true).ok, true)
  assert.equal(execModeConfirmation(path, session, key, false).confirmed, true)
  assert.equal(execModeConfirmation(path, other, otherKey, false).confirmed, true)
})

test('a failed write cannot be acknowledged as a saved confirmation', (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-confirm-'))
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  writeFileSync(join(dir, 'blocked'), '')
  const result = execModeConfirmation(join(dir, 'blocked', 'record.json'),
    { base: '', host_id: 'a', owner_id: 'b' }, 'pam.execMode.full.["a","b"]', true)
  assert.deepEqual(result, { ok: false, error: 'write_failed' })
})

// 使用正式 IPC 注册函数和磁盘实现，测试替身只提供 Electron 进程接口与独立目录。
const require = createRequire(import.meta.url)
const handlers = new Map()
let dir
const electronPath = require.resolve('electron')
require.cache[electronPath] = { exports: {
  app: { getPath: name => { assert.equal(name, 'userData'); return dir } },
  safeStorage: {
    isEncryptionAvailable: () => true,
    encryptString: x => Buffer.from(x).reverse(),
    decryptString: x => Buffer.from(x).reverse().toString(),
  },
  ipcMain: { handle: (name, fn) => handlers.set(name, fn), on: (name, fn) => handlers.set(name, fn) },
} }
const { setupBridge } = require('../dist/bridge.js')
const { savePendingJoin } = require('../dist/store.js')
delete require.cache[electronPath]
const relay = { base: 'https://relay.example/h/ovfhx4r6tihnqhrg', host_id: 'ovfhx4r6tihnqhrg', core_pub: 'pub', node_id: 'win-fixture', access_token: 'a', refresh_token: 'r' }
function fixture(t) {
  dir = mkdtempSync(join(tmpdir(), 'familiar-win-bridge-'))
  const root = dir
  t.after(() => { rmSync(root, { recursive: true, force: true }); setChoosingHost(false) })
  const calls = []
  const ctx = {
    localCore: { installed: false, bundled: true, url: 'http://127.0.0.1:18820', hostId: relay.host_id }, info: {}, updater: {},
    navigate: url => { calls.push(['go', url]); setPendingCoreBase(null) },
    entryFollowSession: (s, reload) => { calls.push(['follow', s.base, reload]); setPendingCoreBase(null) },
  }
  setupBridge(ctx)
  const frame = { url: FIRST_OPEN_URL, async executeJavaScript(script) { calls.push(['script', script]) } }
  const event = { senderFrame: frame, sender: { mainFrame: frame, session: {
    async clearStorageData(options) { calls.push(['clear', options]) },
  } } }
  return {
    ctx, event, calls,
    init() { handlers.get('pam:native-init')(event); return event.returnValue },
    send: (type, options = {}) => handlers.get('pam:bridge')(event, { type, ...options }),
    write: (name, data) => writeFileSync(join(root, name), JSON.stringify(data)),
    files: () => readdirSync(root).sort(),
  }
}

test('原生启动快照从完整绑定迁移，旧 entry 和跨主机自选项不能劫持会话', t => {
  const f = fixture(t)
  f.write('session.json', relay)
  f.write('entry.json', { url: f.ctx.localCore.url })
  f.write('custom-entry.json', { url: 'https://other.invalid', host_id: 'other' })
  f.write('session.json.bak', { ...relay, access_token: 'old' })
  const init = f.init()
  assert.deepEqual(init.session, relay)
  assert.equal(init.node_id, relay.node_id)
  assert.equal(init.core_base, relay.base)
  assert.equal(init.firstOpen, false)
  assert.equal(init.session_pending, false)
  assert.equal(init.custom_entry, null)
  assert.deepEqual(f.files(), ['session.json'])
  assert.equal(JSON.parse(readFileSync(join(dir, 'session.json'), 'utf8')).enc, 'safeStorage')
  f.write('custom-entry.json', { url: relay.base })
  assert.equal(f.init().custom_entry, null, '已经迁移的会话不会再读回残留自选项')
  rmSync(join(dir, 'session.json'))
  f.write('session.json.bak', relay)
  assert.equal(f.init().firstOpen, true)
  assert.equal(f.init().session, null)
})

test('迁移同主机自选路线，刷新令牌保留选择，手动清除后不复活，换机器不重载页面', async t => {
  const f = fixture(t)
  const entry = { url: relay.base, host_id: relay.host_id, core_pub: relay.core_pub, saved_at: 4 }
  f.write('session.json', relay)
  f.write('custom-entry.json', entry)
  assert.deepEqual(f.init().custom_entry, entry)
  assert.deepEqual(await f.send('session.save', { session: { ...relay, access_token: 'new' } }), { ok: true })
  assert.deepEqual(f.init().custom_entry, entry)
  assert.deepEqual(await f.send('entry.custom.set', { entry: null }), { ok: true })
  assert.equal((await f.send('session.save', { session: relay })).ok, true)
  assert.equal(f.init().custom_entry, null)
  assert.equal((await f.send('entry.custom.set', { entry: { ...entry, host_id: 'wrong' } })).ok, false)
  const other = { ...relay, base: 'https://other.invalid', host_id: 'mmg42klgyqzwneis', core_pub: 'AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8' }
  const incoming = { url: other.base, host_id: other.host_id, core_pub: other.core_pub, saved_at: 5 }
  const old = readFileSync(join(dir, 'session.json'))
  for (const custom_entry of [undefined, entry, { ...incoming, host_id: relay.host_id }, { ...incoming, url: relay.base }, { ...incoming, core_pub: 'bad' }]) {
    assert.equal((await f.send('session.save', { session: { ...other, custom_entry } })).ok, false)
    assert.deepEqual(readFileSync(join(dir, 'session.json')), old)
    assert.deepEqual(f.calls, [])
  }
  assert.equal((await f.send('session.save', { session: { ...other, custom_entry: incoming } })).ok, true)
  assert.deepEqual(f.calls, [['follow', other.base, false]])
  assert.deepEqual(f.init().custom_entry, incoming)
  assert.equal((await f.send('session.save', { session: relay })).ok, false, '迟到的旧主机刷新不得反向切换')
  assert.deepEqual(f.init().session, other)
  assert.deepEqual(f.files(), ['session.json'])
})

test('无令牌、退休的本机核和旧入口回首启，手填地址仅暂存于内存，空会话不能切换', async t => {
  const f = fixture(t)
  f.write('entry.json', { url: 'https://old.invalid' })
  f.write('session.json', { ...relay, base: f.ctx.localCore.url })
  assert.equal(f.init().firstOpen, true)
  f.ctx.localCore.installed = true
  assert.equal(f.init().firstOpen, false)
  f.write('session.json', { ...relay, access_token: ' ' })
  assert.equal(f.init().firstOpen, true)
  assert.equal((await f.send('firstopen.done')).ok, false)
  assert.equal((await f.send('firstopen.entry', { base: relay.base })).error, 'bad_url')
  setPendingCoreBase('https://new.invalid/')
  assert.equal(f.init().core_base, 'https://new.invalid')
  assert.equal(f.init().firstOpen, false)
  assert.equal(f.init().session, null)
  setPendingCoreBase(null)
  assert.equal(f.init().firstOpen, true)
  assert.equal((await f.send('session.save', { session: { ...relay, refresh_token: '' } })).ok, false)
  assert.deepEqual(f.calls, [])
  assert.equal((await f.send('session.save', { session: relay })).ok, true)
  assert.deepEqual(f.calls, [['follow', relay.base, true]])
  assert.deepEqual(f.init().session, relay)
  assert.equal((await f.send('firstopen.show')).error, 'has_session')
})

test('重置清两份页面存储和历史配置，保留本机节点，防止旧页面在重载前写回绑定', async t => {
  const f = fixture(t)
  const id = f.init().node_id
  for (const name of ['session.json', 'session.json.bak', 'custom-entry.json', 'custom-entry.json.bak', 'entry.json', 'entry.json.bak', 'pending-share.json', 'handled-share.json', 'first_run', 'morning_opt_in_done']) f.write(name, relay)
  savePendingJoin('fixture')
  setPendingCoreBase('https://new.invalid')
  assert.equal((await f.send('firstopen.show', { drop: true, reset: true })).ok, true)
  assert.equal((await f.send('session.save', { session: relay })).ok, false)
  await nextTurn()
  assert.deepEqual(f.calls, [['script', 'sessionStorage.clear()'], ['clear', { origin: 'app://familiar', storages: ['localstorage', 'indexdb', 'cachestorage'] }], ['go', FIRST_OPEN_URL]])
  assert.deepEqual(f.files(), ['node.json'])
  const init = f.init()
  assert.equal(init.firstOpen, true)
  assert.equal(init.node_id, id)
  assert.equal(init.pending_join_link, null)
  assert.equal(init.session, null)
  assert.equal(init.core_base, null)
})

test('raw setup errors never cross the installation bridge', async t => {
  const f = fixture(t)
  const raw = 'EACCES: open C:\\Users\\user\\private.txt'
  f.ctx.localCore.installAndWait = async () => { throw new Error(raw) }
  const warn = t.mock.method(console, 'warn', () => {})
  assert.deepEqual(await f.send('localcore.install'), { ok: false, error: 'Familiar 读不到本机的数据文件夹，请检查文件夹权限后重试。' })
  assert.equal(warn.mock.calls.at(-1).arguments[1].message, raw)
})

test('离开安装页面后，迟到的安装结果不会把窗口重新带回本机核', async t => {
  const f = fixture(t)
  let finish
  f.ctx.localCore.installAndWait = () => new Promise(resolve => { finish = resolve })
  const installing = f.send('localcore.install')
  assert.equal((await f.send('firstopen.show')).ok, true)
  finish(f.ctx.localCore.url)
  assert.equal((await installing).error, 'cancelled')
  await nextTurn()
  assert.deepEqual(f.calls, [['go', FIRST_OPEN_URL]])
})

test('子框架和外部页面不能拿到绑定或经桥修改它', async t => {
  const f = fixture(t)
  f.write('session.json', relay)
  f.event.senderFrame = { url: FIRST_OPEN_URL }
  assert.equal(f.init(), null)
  assert.equal((await f.send('session.clear')).ok, false)
  f.event.senderFrame = f.event.sender.mainFrame = { url: 'https://other.invalid/' }
  assert.equal(f.init(), null)
  assert.equal((await f.send('session.clear')).ok, false)
  assert.deepEqual(f.files(), ['session.json'])
})

test('只在新主机确认连接后才可退休异机核，迟到或重复的确认无效，换地址会取消在途退休', async t => {
  const f = fixture(t)
  const retired = []
  let release, current
  f.ctx.localCore.installed = true
  f.ctx.localCore.retireIfOther = async (hostId, stillBound) => {
    current = stillBound
    retired.push(hostId)
    await new Promise(done => { release = done })
  }
  f.ctx.updater.check = async () => {}
  f.ctx.updateSources = () => []
  assert.equal((await f.send('session.save', { session: relay })).ok, true)
  assert.equal((await f.send('firstopen.done')).ok, true)
  assert.deepEqual(retired, [])
  await f.send('update.connected')
  await f.send('update.connected', { host_id: 'other' })
  assert.deepEqual(retired, [])
  await f.send('update.connected', { host_id: relay.host_id })
  assert.deepEqual(retired, [], '同一台本机核经中继连入时不能退休自己')
  f.ctx.localCore.hostId = 'aaaaaaaaaaaaaaaa'
  await f.send('update.connected', { host_id: relay.host_id })
  await f.send('update.connected', { host_id: relay.host_id })
  assert.deepEqual(retired, [relay.host_id])
  assert.equal(current(), true)
  const old = readFileSync(join(dir, 'session.json'))
  await f.send('firstopen.show', { drop: true })
  assert.equal(current(), false)
  assert.equal(f.init().firstOpen, true)
  assert.equal(f.init().session, null)
  assert.equal(f.init().custom_entry, null)
  assert.equal((await f.send('firstopen.done')).ok, false)
  assert.deepEqual(readFileSync(join(dir, 'session.json')), old)
  release()
  await nextTurn()
  await f.send('update.connected', { host_id: relay.host_id })
  assert.deepEqual(retired, [relay.host_id])
})

test('从远端切回本机只在确认时提交，重启不把本机误报成外部主机', async t => {
  const f = fixture(t)
  f.write('session.json', relay)
  f.init()
  const before = readFileSync(join(dir, 'session.json'))
  assert.equal((await f.send('own_familiar')).ok, true)
  await nextTurn()
  assert.equal(f.init().firstOpen, true)
  assert.deepEqual(readFileSync(join(dir, 'session.json')), before)
  const local = { ...relay, base: f.ctx.localCore.url, host_id: 'mmg42klgyqzwneis', core_pub: 'AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8' }
  const custom_entry = { url: local.base, host_id: local.host_id, core_pub: local.core_pub, saved_at: 4 }
  const submit = () => f.send('session.save', { session: { ...local, custom_entry } })
  f.ctx.localCore.installed = true
  assert.equal((await submit()).ok, false, '目录身份不符时保留 A')
  assert.deepEqual(readFileSync(join(dir, 'session.json')), before)
  f.ctx.localCore.hostId = local.host_id
  assert.equal((await submit()).ok, true)
  assert.deepEqual(f.init().session, local)
  assert.equal(f.init().custom_entry, null, '本机绑定不是外部自选入口')
})

test("bridge firstopen.entry rejects relay URLs before probing; firstopen.done accepts a relay session for entry-switch", () => {
  const src = readFileSync(new URL('../src/bridge.ts', import.meta.url), 'utf8');
  assert.match(src, /case 'firstopen\.entry'[\s\S]{0,400}pageEntryUrl\(message\.base\)/);
  assert.match(src, /case 'firstopen\.done'[\s\S]{0,700}entryUrl\(session\?\.base\)[\s\S]{0,300}entryFollowSession\(session!\)/);
  assert.match(src, /case 'firstopen\.show'[\s\S]{0,500}go\(FIRST_OPEN_URL\)/);
  assert.match(src, /case 'clearSession'[\s\S]{0,400}clearLocalForReconfigure\(\)[\s\S]{0,200}go\(FIRST_OPEN_URL\)/);
  assert.match(src, /case 'own_familiar'[\s\S]{0,500}clearLocalForReconfigure\(\)[\s\S]{0,200}go\(FIRST_OPEN_URL \+ '#own'\)/);
});

test('同主机换地址会切入口，失败还原磁盘会话，重置清除自选入口、退休标记和 localStorage', async (t) => {
  const { createRequire } = await import('node:module')
  const { existsSync } = await import('node:fs')
  const require = createRequire(import.meta.url)
  const dir = mkdtempSync(join(tmpdir(), 'familiar-reset-'))
  const handlers = new Map()
  const electron = require.resolve('electron')
  const original = require.cache[electron]
  require.cache[electron] = { exports: {
    app: { getPath: () => dir }, safeStorage: { isEncryptionAvailable: () => false },
    ipcMain: { on() {}, handle: (name, handler) => handlers.set(name, handler) },
  } }
  t.after(() => {
    if (original) require.cache[electron] = original
    else delete require.cache[electron]
    rmSync(dir, { recursive: true, force: true })
  })
  delete require.cache[require.resolve('../dist/bridge.js')]
  delete require.cache[require.resolve('../dist/store.js')]
  const store = require('../dist/store.js')
  const { switchToJoinedCore } = require('../dist/entry-switch.js')
  const { setupBridge } = require('../dist/bridge.js')
  const old = { base: 'https://relay.example/h/ovfhx4r6tihnqhrg', host_id: 'ovfhx4r6tihnqhrg', token: 'old' }
  const next = { ...old, base: 'http://192.168.1.3:18820', token: 'new' }
  const event = { senderFrame: { url: FIRST_OPEN_URL } }
  let snapshot, cleared = 0
  setupBridge({ localCore: { layout: { home: dir } }, switching: () => false, navigate() {},
    entryFollowSession: (_, before) => { snapshot = before }, clearLocalStorage: async () => { cleared++ } })
  const save = session => handlers.get('pam:bridge')(event, { type: 'session.save', session })
  store.saveSession(old)
  await save({ ...old, base: old.base + '/' })
  assert.equal(snapshot, undefined)
  await save(next)
  assert.deepEqual(snapshot, { ...old, base: old.base + '/' })
  assert.deepEqual(store.loadSession(), next)
  await switchToJoinedCore(next, { entry: store.loadEntry, customEntry: store.loadCustomEntry,
    saveEntry: store.saveEntry, saveCustomEntry: store.saveCustomEntry, clearEntry: store.clearEntry,
    restoreSession: () => store.restoreSession(snapshot), load: async () => false, log() {} })
  assert.deepEqual(store.loadSession(), snapshot)
  assert.equal(existsSync(join(dir, 'session.json.bak')), false)
  assert.equal(store.loadEntry(), null)
  store.restoreSession(null)
  assert.equal(store.loadSession(), null)
  store.saveHandledShares(['one'])
  assert.deepEqual(store.loadHandledShares(), ['one'])
  const node = store.loadNodeId()
  const files = ['session.json', 'entry.json', 'custom-entry.json'].flatMap(name => [name, name + '.bak'])
  files.push('retired.json', 'morning_opt_in_done', 'first_run')
  for (const file of files) writeFileSync(join(dir, file), '{}')
  assert.deepEqual(await handlers.get('pam:reconfigure-clear')(event), { ok: true })
  assert.equal(cleared, 1)
  for (const file of files) assert.equal(existsSync(join(dir, file)), false, file)
  assert.equal(store.loadNodeId(), node)
})
