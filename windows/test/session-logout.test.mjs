// Unified logout / bootCache / session.clear parity tests for the Electron bridge.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { createRequire } from 'node:module'
import vm from 'node:vm'

const require = createRequire(import.meta.url)
const handlers = new Map()
let dir = ''
const electronPath = require.resolve('electron')
require.cache[electronPath] = { exports: {
  app: { getPath: (name) => { assert.equal(name, 'userData'); return dir } },
  safeStorage: {
    isEncryptionAvailable: () => true,
    encryptString: (x) => Buffer.from(x).reverse(),
    decryptString: (x) => Buffer.from(x).reverse().toString(),
  },
  ipcMain: { handle: (name, fn) => handlers.set(name, fn), on: (name, fn) => handlers.set(name, fn) },
  clipboard: { readText: () => '', writeText: () => {} },
  Notification: { isSupported: () => false },
} }
const { setupBridge, nativeInit, CLEAR_PAGE_STORAGE_SCRIPT } = require('../dist/bridge.js')
const { FIRST_OPEN_URL, setPendingCoreBase, setChoosingHost } = require('../dist/host.js')
delete require.cache[electronPath]

function fixture(t, opts = {}) {
  dir = mkdtempSync(join(tmpdir(), 'familiar-logout-'))
  const root = dir
  t.after(() => { rmSync(root, { recursive: true, force: true }); setChoosingHost(false); setPendingCoreBase(null) })
  const calls = []
  const stopped = { node: false, clearSession: 0, stop: 0 }
  const transport = {
    generation: 7,
    async clearSession() {
      stopped.clearSession++
      calls.push(['transport.clearSession'])
      if (opts.transportFails) return { ok: false, error: 'clear_failed', retryable: true }
      return { ok: true, cleared: { transport: true, session: true, device_secret: true, tunnel: true, boot_cache: true }, generation: 7 }
    },
    async stop(reason) { stopped.stop++; calls.push(['transport.stop', reason]); return { generation: 8 } },
    saveSession(session, extra) {
      calls.push(['transport.saveSession', session, extra])
      if (opts.saveThrows) throw Object.assign(new Error('disk full'), { code: 'session_save_failed' })
      return { ok: true }
    },
  }
  const node = {
    async stop() {
      stopped.node = true
      calls.push(['node.stop'])
      if (opts.nodeDelayMs) await new Promise((resolve) => setTimeout(resolve, opts.nodeDelayMs))
    },
    ...(opts.nodeMethods ?? {}),
  }
  let scriptResult = opts.scriptResult === undefined ? true : opts.scriptResult
  let scriptThrows = !!opts.scriptThrows
  const frame = {
    url: FIRST_OPEN_URL,
    async executeJavaScript(script) {
      calls.push(['script', script])
      if (scriptThrows) throw new Error('page gone')
      if (script === CLEAR_PAGE_STORAGE_SCRIPT) return scriptResult
      if (opts.scriptReturn !== undefined) return opts.scriptReturn
      return scriptResult
    },
  }
  const event = { senderFrame: frame, sender: { mainFrame: frame, session: { async clearStorageData() {} } } }
  const ctx = {
    localCore: { installed: false, bundled: true, url: 'http://127.0.0.1:18820', hostId: 'hhhh2222aaaa2222' },
    info: { version: '0.5.0', build: 1 }, updater: {},
    navigate: (url) => calls.push(['go', url]),
    entryFollowSession: (s, reload) => calls.push(['follow', s.base, reload]),
    ...(opts.noTransport ? {} : { transport, node }),
  }
  setupBridge(ctx)
  return {
    ctx, event, calls, stopped,
    init() { handlers.get('pam:native-init')(event); return event.returnValue },
    send: (type, options = {}) => handlers.get('pam:bridge')(event, { type, ...options }),
    write: (name, data) => writeFileSync(join(root, name), typeof data === 'string' ? data : JSON.stringify(data)),
    read: (name) => readFileSync(join(root, name), 'utf8'),
    files: () => readdirSync(root).sort(),
  }
}

test('nativeInit injects contract descriptor, strips refresh_token and advertises native_transport/node_projects', (t) => {
  const f = fixture(t)
  f.write('session.json', { base: 'https://core.example', node_id: 'linux-1', access_token: 'a1', refresh_token: 'r1', device_secret: 'pds_1', saved_at: 1 })
  const init = f.init()
  assert.equal(init.platform, process.platform === 'linux' ? 'linux' : 'windows')
  assert.equal(init.session.access_token, 'a1')
  assert.equal('refresh_token' in init.session, false, 'native transport keeps refresh_token out of the page')
  assert.equal('device_secret' in init.session, false, 'native transport keeps device_secret out of the page')
  assert.equal(init.transport.protocol, 1)
  assert.equal(init.transport.mode, 'native')
  assert.deepEqual(init.transport.auth, ['login', 'device', 'refresh', 'join'])
  assert.equal(init.transport.relay_tunnel, true)
  assert.equal(init.transport.ws_tunnel, true)
  assert.ok(init.capabilities.includes('native_transport'))
  assert.ok(init.capabilities.includes('node_projects'))
  assert.ok(init.capabilities.includes('local_core'))
})

test('session.clear stops transport/node, clears session + device secret + page boot cache and returns exact ack', async (t) => {
  const f = fixture(t, { scriptReturn: true })
  const native = { base: 'https://core.example', node_id: 'linux-1', access_token: 'a1', transport_protocol: 1 }
  const saved = await f.send('session.save', { session: native })
  assert.equal(saved.ok, true)
  assert.equal(typeof saved.generation, 'number')
  assert.ok(f.files().includes('session.json'))
  f.write('session.json.bak', native)
  f.write('device-secret.json', { base: '', secret: 'pds_x' })
  f.write('native-session.json', native)
  const reply = await f.send('session.clear', { scope: 'local', clear_boot_cache: true })
  assert.deepEqual(reply, {
    ok: true,
    cleared: { transport: true, session: true, device_secret: true, tunnel: true, boot_cache: true },
    generation: 7,
  })
  assert.equal(f.stopped.clearSession, 1)
  assert.equal(f.stopped.node, true)
  assert.deepEqual(f.files(), [])
  const scriptCall = f.calls.find((c) => c[0] === 'script' && c[1] === CLEAR_PAGE_STORAGE_SCRIPT)
  assert.ok(scriptCall, 'bridge executes the page localStorage purge')
  assert.match(scriptCall[1], /pam\.boot\.v1/)
  assert.match(scriptCall[1], /pam\.participant\.v1/)
  assert.equal(scriptCall[1].includes('localStorage.clear('), false)
})

test('session.clear reports clear_failed/retryable when native purge or page purge fails (still attempts local cleanup)', async (t) => {
  const f = fixture(t, { transportFails: true, scriptReturn: true })
  f.write('session.json.bak', { base: 'https://core.example', node_id: 'linux-1', access_token: 'a', refresh_token: 'r' })
  f.write('device-secret.json', { base: '', secret: 's' })
  const reply = await f.send('session.clear', { scope: 'local' })
  assert.deepEqual(reply, { ok: false, error: 'clear_failed', retryable: true })
  assert.equal(f.stopped.node, true)
  // local cleanup still ran
  assert.equal(f.files().includes('session.json'), false)
  assert.equal(f.files().includes('device-secret.json'), false)

  const f2 = fixture(t, { scriptThrows: true })
  f2.write('session.json', { base: 'https://core.example', node_id: 'linux-1', access_token: 'a', refresh_token: 'r' })
  const reply2 = await f2.send('session.clear', { scope: 'local' })
  assert.deepEqual(reply2, { ok: false, error: 'clear_failed', retryable: true })
  assert.equal(f2.files().includes('session.json'), false)
})

test('session.save accepts native session without refresh_token and hands tokens to native transport', async (t) => {
  const f = fixture(t)
  f.write('session.json', { base: 'https://core.example', node_id: 'linux-1', access_token: 'old', refresh_token: 'r', saved_at: 1 })
  const native = { base: 'https://core.example', node_id: 'linux-1', access_token: 'new', transport_protocol: 1, host_id: undefined }
  const before = f.read('session.json')
  const saved = await f.send('session.save', { session: native })
  assert.equal(saved.ok, true)
  assert.equal(typeof saved.generation, 'number')
  assert.notEqual(f.read('session.json'), before)
  const transportCall = f.calls.find((c) => c[0] === 'transport.saveSession')
  assert.ok(transportCall)
  assert.equal(transportCall[1].access_token, 'new')
})

test('session.save accepts a loopback alias without treating it as a host switch or extending trust to other paths', async (t) => {
  const f = fixture(t)
  f.ctx.localCore.installed = true
  const native = { base: 'http://localhost:18820', node_id: 'win-1', access_token: 'a1', transport_protocol: 1 }
  f.write('session.json', native)
  const alias = { ...native, base: 'http://[::1]:18820', access_token: 'a2' }
  assert.equal((await f.send('session.save', { session: alias })).ok, true)
  assert.equal(f.init().session.base, alias.base)
  assert.equal(f.calls.some(([name]) => name === 'follow'), false)
  for (const base of [alias.base + '/other', 'http://localhost:18821', 'http://127.0.0.2:18820', 'http://remote.example:18820']) {
    assert.equal((await f.send('session.save', { session: { ...alias, base } })).ok, false, base)
  }
})

test('session.clear rejects non-local scope with structured bad_request', async (t) => {
  const f = fixture(t)
  const reply = await f.send('session.clear', { scope: 'global' })
  assert.equal(reply.ok, false)
  assert.equal(reply.error.code, 'bad_request')
})

test('session.clear does not wait for a delayed worker stop before acknowledging', async (t) => {
  const f = fixture(t, { scriptReturn: true, nodeDelayMs: 1800 })
  const started = Date.now()
  const reply = await f.send('session.clear', { scope: 'local', clear_boot_cache: true })
  const elapsed = Date.now() - started
  assert.equal(reply.ok, true)
  assert.equal(reply.cleared.transport, true)
  assert.equal(f.stopped.node, true)
  assert.ok(elapsed < 1000, `logout ack took ${elapsed}ms, must stay well under Web's 1500ms timeout`)
})

test('session.save reports structured session_save_failed when native persistence fails', async (t) => {
  const f = fixture(t, { saveThrows: true })
  const native = { base: 'https://core.example', node_id: 'linux-1', access_token: 'a1', transport_protocol: 1 }
  const reply = await f.send('session.save', { session: native })
  assert.equal(reply.ok, false)
  assert.deepEqual(reply.error, { code: 'session_save_failed' })
})

test('node.projects errors use the structured error envelope and remove-missing is not_found', async (t) => {
  const f = fixture(t, {
    nodeMethods: {
      projects: async () => { throw new Error('invalid_project') },
      addProject: async () => null,
      removeProject: async () => false,
    },
  })
  const getReply = await f.send('node.projects.get')
  assert.equal(getReply.ok, false)
  assert.equal(getReply.error.code, 'invalid_project')
  const addReply = await f.send('node.projects.add')
  assert.equal(addReply.ok, false)
  assert.equal(addReply.error.code, 'cancelled')
  const badRemove = await f.send('node.projects.remove', {})
  assert.equal(badRemove.ok, false)
  assert.equal(badRemove.error.code, 'bad_request')
  const missingRemove = await f.send('node.projects.remove', { project_id: 'prj_missing' })
  assert.equal(missingRemove.ok, false)
  assert.equal(missingRemove.error.code, 'not_found')
  f.ctx.node.addProject = async () => { throw new Error('EACCES C:\\private\\file') }
  assert.deepEqual((await f.send('node.projects.add')).error, { code: 'failed' })
})

test('CLEAR_PAGE_STORAGE_SCRIPT removes pam.boot.v1 + owner keys/drafts but preserves participant and unrelated data', () => {
  class Storage {
    constructor(init) { this.map = new Map(Object.entries(init)) }
    get length() { return this.map.size }
    key(i) { return [...this.map.keys()][i] ?? null }
    getItem(k) { return this.map.has(k) ? this.map.get(k) : null }
    setItem(k, v) { this.map.set(k, String(v)) }
    removeItem(k) { this.map.delete(k) }
  }
  const localStorage = new Storage({
    'pam.boot.v1': '{"stale":1}', 'pam.session': '{"s":1}', 'pam.device_secret': 'pds', 'pam.participant.v1': 'guest-token',
    'pam.draft.abc': 'draft', 'pam.memory.draft.x': 'md', 'unrelated': 'keep',
  })
  const sessionStorage = new Storage({ 'pam.first_send': 'x', 'pam.participant.v1': 'guest-token', 'other': 'keep' })
  const result = vm.runInNewContext(CLEAR_PAGE_STORAGE_SCRIPT, { localStorage, sessionStorage })
  assert.equal(result, true)
  assert.equal(localStorage.getItem('pam.boot.v1'), null)
  assert.equal(localStorage.getItem('pam.session'), null)
  assert.equal(localStorage.getItem('pam.device_secret'), null)
  assert.equal(localStorage.getItem('pam.draft.abc'), null)
  assert.equal(localStorage.getItem('pam.memory.draft.x'), null)
  assert.equal(localStorage.getItem('pam.participant.v1'), 'guest-token')
  assert.equal(localStorage.getItem('unrelated'), 'keep')
  assert.equal(sessionStorage.getItem('pam.first_send'), null)
  assert.equal(sessionStorage.getItem('pam.participant.v1'), 'guest-token')
  assert.equal(sessionStorage.getItem('other'), 'keep')
})
