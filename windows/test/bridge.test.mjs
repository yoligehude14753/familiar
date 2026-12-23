// 壳给网页的能力列表：含 mic（Windows 网页录音，语音输入走 Core）；不含 dictation（壳不内置识别引擎）
import assert from "node:assert/strict";
import { test } from "node:test";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { execModeConfirmation } from "../dist/exec-mode-confirmation.js";
import { shellCapabilities } from "../dist/capabilities.js";
import { FIRST_OPEN_URL, isFirstOpen } from "../dist/entry.js";

test("capabilities always include mic, with or without the bundled Core", () => {
  assert.ok(shellCapabilities(false).includes("mic"));
  assert.ok(shellCapabilities(true).includes("mic"));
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

// ---- 经中继加入远端 Core 后，窗口加载 app://familiar/index.html 必须注入 firstOpen:false + session ----

test("nativeInit.firstOpen: bundled page without a session shows first-open; with a session the web app goes straight to the main UI", () => {
  // 与 bridge.ts nativeInit 同一口径：isFirstOpen(hostUrl()) && !session
  const firstOpenFor = (host, session) => isFirstOpen(host) && !session;
  assert.equal(firstOpenFor(FIRST_OPEN_URL, null), true, "no session: show the bundled split page");
  assert.equal(firstOpenFor(`${FIRST_OPEN_URL}#join=abc`, undefined), true);
  const relaySession = { base: "https://relay.example/h/ovfhx4r6tihnqhrg", host_id: "ovfhx4r6tihnqhrg", core_pub: "pub" };
  assert.equal(firstOpenFor(FIRST_OPEN_URL, relaySession), false, "relay session: inject a session and skip the split page so CoreClient connects over Noise WS");
  assert.equal(firstOpenFor(FIRST_OPEN_URL, { base: "https://core.example" }), false);
  assert.equal(firstOpenFor("https://core.example/", relaySession), false, "remote page is never first-open");
  // 源码钉住 bridge.ts 的 nativeInit 真的这么算
  const src = readFileSync(new URL('../src/bridge.ts', import.meta.url), 'utf8');
  assert.match(src, /firstOpen:\s*isFirstOpen\(hostUrl\(\)\)\s*&&\s*!session/);
});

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
  const store = require('../dist/store.js')
  const { switchToJoinedCore } = require('../dist/entry-switch.js')
  const { setupBridge } = require('../dist/bridge.js')
  const old = { base: 'https://relay.example/h/ovfhx4r6tihnqhrg', host_id: 'ovfhx4r6tihnqhrg', token: 'old' }
  const next = { ...old, base: 'http://192.168.1.3:18820', token: 'new' }
  const event = { senderFrame: { url: FIRST_OPEN_URL } }
  require('../dist/host.js').setHostUrl(FIRST_OPEN_URL)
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
