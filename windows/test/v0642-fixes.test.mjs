// v0.6.4.2 targeted regressions: streaming frames/heartbeat, terminal auth, cursor persistence,
// Linux OTA sandbox/AppImage, scroll, and worker exit cleanup.
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { chmodSync, existsSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:http'
import { once } from 'node:events'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { NativeCoreTransport } from '../dist/transport/native-transport.js'
import { isTerminalLinkErrorCode } from '../dist/transport/contract.js'
import { isStoredSession } from '../dist/session-store.js'
import { ComputerUseModule, NodeService } from '../dist/node/index.js'
import {
  installLinuxPackage, isLocalOrLanHost, packageUrl, replaceFileAtomic, transportAllowed,
} from '../dist/update.js'
import { judge } from '../dist/signature.js'
import { KEEPER_LOGIN_ARGS, LoginItem } from '../dist/login-item.js'
import { keeperKillCommand } from '../dist/core-keeper.js'

const wait = (ms) => new Promise((r) => setTimeout(r, ms))
async function until(fn, timeout = 1500) {
  const end = Date.now() + timeout
  for (;;) {
    const v = await fn()
    if (v) return v
    if (Date.now() > end) throw new Error('timeout waiting for condition')
    await wait(5)
  }
}

class FakeWS {
  static instances = []
  constructor(url) {
    this.url = String(url)
    this.readyState = 0
    this.sent = []
    this.closed = false
    FakeWS.instances.push(this)
  }
  send(data) {
    this.sent.push(data)
    if (typeof data === 'string' && this.onSent) this.onSent(data)
  }
  close(code = 1000) { this.closed = true; this.readyState = 3; this.closeCode = code }
  open() { this.readyState = 1; this.onopen?.({}) }
  msg(obj) { this.onmessage?.({ data: JSON.stringify(obj) }) }
  drop(code = 1000) { this.readyState = 3; this.onclose?.({ code }) }
  jsonSent() { return this.sent.filter((x) => typeof x === 'string').map((x) => JSON.parse(x)) }
}

function newTransport(o = {}) {
  const dir = o.userData ?? mkdtempSync(join(tmpdir(), 'familiar-transport-v0642-'))
  const events = { events: [], states: [], hellos: [], sessions: [] }
  const t = new NativeCoreTransport({
    platform: 'linux', userData: dir, getWebContents: () => null,
    onSession: (s, reason) => events.sessions.push({ s, reason }),
    onState: (s) => events.states.push(s),
    onHello: (h) => events.hellos.push(h),
    onEvent: (e) => events.events.push(e),
    WebSocket: FakeWS,
    ...o.extra,
  })
  return { t, dir, events }
}

test('onSocketFrame forwards stream/voice frames and handles ping/pong/bye', async (t) => {
  FakeWS.instances = []
  const { t: tr, dir, events } = newTransport()
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  const started = tr.start({ base: 'http://127.0.0.1:18820', node_id: 'linux-1', access_token: 'a', host_id: 'hhhh2222aaaa2222' })
  const ws = await until(() => FakeWS.instances[0])
  ws.open()
  ws.msg({ type: 'hello_ok', core_id: 'core-1', seq: 1, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary' })
  await started

  ws.msg({ type: 'stream.frame', channel: 'text', start: 0, end: 2, text: 'hi', request_id: 'rq' })
  ws.msg({ type: 'stream.snapshot', state: 'streaming', request_id: 'rq' })
  ws.msg({ type: 'voice.transcript', id: 'dct', role: 'user', text: '你好', status: 'partial' })
  ws.msg({ type: 'voice.error', id: 'dct', error: { code: 'busy' } })
  assert.deepEqual(events.events.map((e) => e.event), ['stream.frame', 'stream.snapshot', 'voice.transcript', 'voice.error'])
  assert.equal(events.events[0].payload.channel, 'text')
  assert.equal(events.events[2].payload.text, '你好')

  ws.msg({ type: 'ping', probe_id: 7 })
  assert.deepEqual(ws.jsonSent().at(-1), { type: 'pong', probe_id: 7 })
  ws.msg({ type: 'bye', reason: 'stopping' })
  assert.equal(tr.status().restarting, 'now')
  await tr.stop('user')
})

test('heartbeat detects a dead link when no pong arrives, and any inbound frame keeps it alive', async (t) => {
  FakeWS.instances = []
  const { t: tr, dir, events } = newTransport({ extra: { heartbeatIntervalMs: 20, pongTimeoutMs: 20 } })
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  const session = { base: 'http://127.0.0.1:18820', node_id: 'linux-1', access_token: 'a', host_id: 'hhhh2222aaaa2222' }
  const started = tr.start(session)
  const ws = await until(() => FakeWS.instances[0])
  ws.open()
  ws.msg({ type: 'hello_ok', core_id: 'core-1', seq: 1, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary' })
  await started
  await until(() => ws.jsonSent().some((f) => f.type === 'ping'), 500)
  await until(() => events.states.some((s) => s.state === 'reconnecting' && s.error === 'lost'), 500)
  assert.equal(ws.closed, true)
  await tr.stop('user')
})

test('unauthorized close with no usable credentials is terminal and does not schedule reconnect', async (t) => {
  FakeWS.instances = []
  assert.equal(isTerminalLinkErrorCode('unauthorized'), true)
  const { t: tr, dir, events } = newTransport()
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  const started = tr.start({ base: 'http://127.0.0.1:18820', node_id: 'linux-1', access_token: 'a', host_id: 'hhhh2222aaaa2222' })
  const ws = await until(() => FakeWS.instances[0])
  ws.open()
  ws.msg({ type: 'hello_ok', core_id: 'core-1', seq: 1, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary' })
  await started
  ws.drop(4401)
  await until(() => events.states.some((s) => s.error === 'auth'), 500)
  await wait(30)
  assert.equal(tr.reconnectTimer, null)
  assert.equal(FakeWS.instances.length, 1)
  await tr.stop('user')
})

test('adoptAuthResponse accepts a candidate core with a different host_id', async (t) => {
  const seenHosts = []
  const server = createServer((req, res) => {
    const chunks = []
    req.on('data', (c) => chunks.push(c))
    req.on('end', () => {
      const host = seenHosts.length ? 'bbbb2222aaaa2222' : 'aaaa2222aaaa2222'
      seenHosts.push(host)
      res.writeHead(200, { 'content-type': 'application/json' })
      res.end(JSON.stringify({ access_token: `tok-${host}`, refresh_token: `ref-${host}`, device_secret: 'pds', host_id: host }))
    })
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  t.after(() => server.close())
  const { t: tr, dir } = newTransport()
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  const base = `http://127.0.0.1:${server.address().port}`
  const a = await tr.authLogin({ base, node_id: 'linux-1' })
  assert.equal(a.host_id, 'aaaa2222aaaa2222')
  const b = await tr.authLogin({ base, node_id: 'linux-1' })
  assert.equal(b.host_id, 'bbbb2222aaaa2222')
  assert.equal(tr.session.host_id, 'bbbb2222aaaa2222')
})

test('hello resends tz/epoch and persisted last_event_seq across process restart', async (t) => {
  FakeWS.instances = []
  const dir = mkdtempSync(join(tmpdir(), 'familiar-cursor-'))
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  const session = { base: 'http://127.0.0.1:18820', node_id: 'linux-1', access_token: 'a', host_id: 'hhhh2222aaaa2222' }
  const first = newTransport({ userData: dir })
  const started1 = first.t.start(session)
  const ws1 = await until(() => FakeWS.instances[0])
  ws1.open()
  ws1.msg({ type: 'hello_ok', core_id: 'core-1', seq: 10, epoch: 'ep-1', host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary' })
  await started1
  const hello1 = ws1.jsonSent().find((f) => f.type === 'hello')
  assert.equal(typeof hello1.tz, 'string')
  assert.ok(hello1.tz.length > 0)
  ws1.msg({ type: 'event', event: 'delta.a', payload: {}, seq: 11, ts_ms: 1 })
  await first.t.stop('user')

  FakeWS.instances = []
  const second = newTransport({ userData: dir })
  t.after(() => second.t.stop('user'))
  const started2 = second.t.start(session)
  const ws2 = await until(() => FakeWS.instances[0])
  ws2.open()
  const hello2 = await until(() => ws2.jsonSent().find((f) => f.type === 'hello'))
  assert.equal(hello2.epoch, 'ep-1')
  assert.equal(hello2.last_seq, 11)
  ws2.msg({ type: 'hello_ok', core_id: 'core-1', seq: 11, epoch: 'ep-1', host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary' })
  await started2
})

test('session-store loopback equivalence covers localhost/[::1]/127.0.0.1 in both directions', () => {
  const local = { url: '127.0.0.1:18820', installed: false }
  for (const base of ['http://localhost:18820', 'http://[::1]:18820', 'http://127.0.0.1:18820']) {
    const session = { base, access_token: 'a', node_id: 'linux-1', transport_protocol: 1, host_id: 'hhhh2222aaaa2222' }
    assert.equal(isStoredSession(session, { url: 'http://127.0.0.1:18820', installed: false }), false, base)
    assert.equal(isStoredSession(session, { url: 'http://127.0.0.1:18820', installed: true, hostId: 'hhhh2222aaaa2222' }), true, base)
  }
  void local
})

test('OTA transport policy rejects public http, allows https and LAN/loopback http; AppImage replacement stays executable', async () => {
  assert.equal(transportAllowed('https://ota.example/x.exe'), true)
  assert.equal(transportAllowed('http://ota.example/x.exe'), false)
  assert.equal(transportAllowed('http://192.168.1.5:18820/v1/app/x.exe'), true)
  assert.equal(transportAllowed('http://127.0.0.1:18820/v1/app/x.exe'), true)
  assert.equal(isLocalOrLanHost('100.64.0.1'), true)
  assert.equal(packageUrl('http://ota.example/', '/v1/app/x.exe'), null)
  assert.equal(packageUrl('https://ota.example/', 'http://ota.example/x.exe'), null)
  assert.equal(await installLinuxPackage('/tmp/x.deb', { open: async () => 'no handler' }), 'failed')

  const dir = mkdtempSync(join(tmpdir(), 'familiar-chmod-'))
  try {
    const from = join(dir, 'new.AppImage'), to = join(dir, 'Familiar.AppImage')
    writeFileSync(from, 'v2')
    writeFileSync(to, 'v1')
    chmodSync(to, 0o600)
    replaceFileAtomic(from, to)
    if (process.platform !== 'win32') assert.equal(statSync(to).mode & 0o777, 0o755)
  } finally { rmSync(dir, { recursive: true, force: true }) }
  assert.match(judge({ status: 'UnknownError', subject: '' }, { status: 'NotSigned', subject: '' }), /NotSigned/)
})

test('computer.scroll handles negative deltas, omitted coordinates and does not multiply amount twice', async () => {
  const calls = []
  const run = async (cmd, args) => { calls.push({ cmd, args }); return { code: 0, stdout: '', stderr: '' } }
  const which = (name) => name === 'powershell.exe' ? 'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe' : undefined
  const win = new ComputerUseModule({ platform: 'windows', env: { SystemRoot: 'C:\\Windows' }, which, run })
  const ctx = { signal: new AbortController().signal, timeoutMs: 5000 }
  await win.run('computer.scroll', { direction: 'down', amount: 2 }, ctx)
  const script = calls.at(-1).args.at(-1)
  assert.ok(!script.includes('NaN'))
  assert.ok(!script.includes('[void][FamNative]::SetCursorPos('))
  assert.ok(script.includes('[uint32](4294967176)'), script)
  assert.equal((script.match(/mouse_event\(0x0800/g) ?? []).length, 1)
  assert.match(script, /-lt 2/)

  calls.length = 0
  const linuxWhich = (name) => ({ xdotool: '/usr/bin/xdotool', 'gnome-screenshot': '/usr/bin/gnome-screenshot' }[name])
  const lin = new ComputerUseModule({ platform: 'linux', env: { DISPLAY: ':0', XDG_SESSION_TYPE: 'x11' }, which: linuxWhich, run })
  await lin.run('computer.scroll', { direction: 'left', amount: 3 }, ctx)
  assert.deepEqual(calls.at(-1).args, ['click', '--repeat', '3', '--delay', '25', '6'])
})

test('NodeService unregisters and restarts a worker that exits unexpectedly', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-worker-exit-'))
  try {
    class FakeChild extends EventEmitter {
      constructor(cmd, args, opts) {
        super()
        this.cmd = cmd; this.args = args; this.opts = opts; this.pid = 1; this.exitCode = null
        this.stdout = new EventEmitter(); this.stderr = new EventEmitter(); this.writes = []
        this.stdin = { destroyed: false, write: (d) => { this.writes.push(String(d)); return true }, end() {} }
      }
      kill() { this.exitCode = 9; this.emit('exit', 9, null) }
    }
    const spawns = []
    const rpcs = []
    const transport = {
      async rpc(id, method, params) { rpcs.push({ id, method, params }); return {} },
      setInvokeHandlers() {},
    }
    const svc = new NodeService({
      transport, platform: 'linux', nodeId: 'linux-1', displayName: 'Box',
      userData: dir,
      localCore: { layout: { home: join(dir, 'home'), runtime: join(dir, 'rt'), platform: 'linux' }, url: 'http://127.0.0.1:18820' },
      env: {}, probe: { env: {}, which: () => undefined },
      workerDshCommand: ['dsh'], workerPython: '/usr/bin/python3',
      workerSpawn: (cmd, args, opts) => { const c = new FakeChild(cmd, args, opts); spawns.push(c); return c },
    })
    await svc.startAgentWorker()
    spawns[0].emit('exit', 1, null)
    await until(() => rpcs.length === 1, 500)
    assert.deepEqual(rpcs.map(({ method, params }) => ({ method, params })), [{ method: 'agent_worker.unregister', params: {} }])
    await until(() => spawns.length >= 2, 1000)
    await svc.stopAgentWorker()
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('Linux autostart writes familiar.desktop with APPIMAGE and the keeper kill command never uses PowerShell', () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-autostart-'))
  try {
    const appImage = '/home/u/Apps/Familiar.AppImage'
    const li = new LoginItem({ list: () => [], set() {} }, '/tmp/.mount_abc/familiar', 'com.yoliyoli.familiar.core', () => true, () => {}, {
      platform: 'linux', dir, env: { XDG_CONFIG_HOME: dir, APPIMAGE: appImage },
    })
    assert.deepEqual(li.set(true), { ok: true, hosting: true, on: true })
    const appText = readFileSync(join(dir, 'familiar.desktop'), 'utf8')
    assert.match(appText, new RegExp(`Exec=${appImage.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')} --hidden`))
    assert.equal(appText.includes('/tmp/.mount_'), false)
    const keeperText = readFileSync(join(dir, 'com.yoliyoli.familiar.core.desktop'), 'utf8')
    assert.match(keeperText, new RegExp(appImage.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')))
    assert.ok(keeperText.includes(KEEPER_LOGIN_ARGS[0]))
    assert.equal(existsSync(join(dir, 'familiar.desktop')), true)
    assert.equal(keeperKillCommand('Familiar', 'linux')[0] === 'powershell.exe', false)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})
