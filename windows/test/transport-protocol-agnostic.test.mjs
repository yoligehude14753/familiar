// Protocol-agnostic native transport: hello passthrough, transparent unknown frames, and strict generation cleanup.
import assert from 'node:assert/strict'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { NativeCoreTransport } from '../dist/transport/native-transport.js'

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
  send(data) { this.sent.push(data) }
  close(code = 1000) { this.closed = true; this.readyState = 3; this.closeCode = code }
  open() { this.readyState = 1; this.onopen?.({}) }
  msg(obj) { this.onmessage?.({ data: JSON.stringify(obj) }) }
  drop(code = 1000) { this.readyState = 3; this.onclose?.({ code }) }
  jsonSent() { return this.sent.filter((x) => typeof x === 'string').map((x) => JSON.parse(x)) }
}

function newTransport(platform = 'linux') {
  const dir = mkdtempSync(join(tmpdir(), `familiar-transport-agnostic-${platform}-`))
  const events = { events: [], states: [], hellos: [], sessions: [] }
  const t = new NativeCoreTransport({
    platform, userData: dir, getWebContents: () => null,
    onSession: (s, reason) => events.sessions.push({ s, reason }),
    onState: (s) => events.states.push(s),
    onHello: (h) => events.hellos.push(h),
    onEvent: (e) => events.events.push(e),
    WebSocket: FakeWS,
  })
  return { t, dir, events }
}

const SESSION = {
  base: 'http://127.0.0.1:18820',
  node_id: 'linux-1',
  access_token: 'acc',
  host_id: 'hhhh2222aaaa2222',
}

for (const platform of ['windows', 'linux']) {
  test(`${platform} hello_ok passthrough keeps unknown fields, min_proto, dict restarting and strips credentials`, async (t) => {
    FakeWS.instances = []
    const { t: tr, dir, events } = newTransport(platform)
    t.after(() => rmSync(dir, { recursive: true, force: true }))
    const started = tr.start(SESSION)
    const ws = await until(() => FakeWS.instances[0])
    ws.open()
    ws.msg({
      type: 'hello_ok', core_id: 'core-1', seq: 10, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary',
      reset: true, min_proto: 1, reset_reason: 'epoch_changed',
      restarting: { state: 'soon', reason: 'upgrade' },
      future_obj: { a: [1, 2], nested: { flag: true } },
      auth: { access_token: 'secret-auth-access', refresh_token: 'secret-auth-refresh' },
      refresh_token: 'secret-refresh', device_secret: 'secret-device', access_token: 'secret-access',
    })
    await started
    const hello = events.hellos[0]
    assert.equal(hello.type, undefined)
    assert.equal('auth' in hello, false)
    assert.equal('refresh_token' in hello, false)
    assert.equal('device_secret' in hello, false)
    assert.equal('access_token' in hello, false)
    assert.equal(hello.min_proto, 1)
    assert.equal(hello.reset_reason, 'epoch_changed')
    assert.deepEqual(hello.restarting, { state: 'soon', reason: 'upgrade' })
    assert.deepEqual(hello.future_obj, { a: [1, 2], nested: { flag: true } })
    // Bridge-required canonical fields remain authoritative.
    assert.equal(hello.coreId, 'core-1')
    assert.equal(hello.seq, 10)
    assert.equal(hello.last_seq, 10)
    assert.equal(hello.resync, true)
    assert.equal(hello.proto, 1)
    assert.equal(hello.role, 'primary')
    assert.equal(hello.host_id, 'hhhh2222aaaa2222')
    await tr.stop('user')
  })
}

test('hello_ok string restarting is passed through verbatim', async (t) => {
  FakeWS.instances = []
  const { t: tr, dir, events } = newTransport('windows')
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  const started = tr.start(SESSION)
  const ws = await until(() => FakeWS.instances[0])
  ws.open()
  ws.msg({
    type: 'hello_ok', core_id: 'core-1', seq: 1, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary',
    restarting: 'soon', min_proto: 1,
  })
  await started
  assert.equal(events.hellos[0].restarting, 'soon')
  assert.equal(events.hellos[0].min_proto, 1)
  await tr.stop('user')
})

test('unknown Core frames are forwarded as temporary events without touching the replay buffer or lastEventSeq', async (t) => {
  FakeWS.instances = []
  const { t: tr, dir, events } = newTransport('linux')
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  const started = tr.start(SESSION)
  const ws = await until(() => FakeWS.instances[0])
  ws.open()
  ws.msg({ type: 'hello_ok', core_id: 'core-1', seq: 1, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary' })
  await started
  ws.msg({ type: 'event', event: 'known.event', payload: { n: 1 }, seq: 5, ts_ms: 100 })
  assert.equal(tr.lastEventSeq, 5)
  const bufferedBefore = tr.eventBuffer.length
  const eventsBefore = events.events.length

  ws.msg({ type: 'future.push', foo: 'bar', nested: { ok: true } })
  assert.equal(events.events.length, eventsBefore + 1)
  const forwarded = events.events.at(-1)
  assert.equal(forwarded.event, 'future.push')
  assert.deepEqual(forwarded.payload, { type: 'future.push', foo: 'bar', nested: { ok: true } })
  assert.equal(forwarded.seq, 0)
  assert.equal(typeof forwarded.ts_ms, 'number')
  assert.equal(tr.lastEventSeq, 5)
  assert.equal(tr.eventBuffer.length, bufferedBefore)
  assert.equal(tr.eventBuffer.some((e) => e.event === 'future.push'), false)

  // Missing / empty type is not a valid frame event.
  ws.msg({ type: '', foo: 1 })
  ws.msg({ foo: 1 })
  assert.equal(events.events.length, eventsBefore + 1)
  await tr.stop('user')
})

test('leaving connected state atomically clears the handshake snapshot', async (t) => {
  FakeWS.instances = []
  const { t: tr, dir, events } = newTransport('windows')
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  const started = tr.start(SESSION)
  const ws1 = await until(() => FakeWS.instances[0])
  ws1.open()
  ws1.msg({
    type: 'hello_ok', core_id: 'core-1', seq: 1, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary',
    naming_asked: true, credential_masking: true, restarting: 'soon',
  })
  await started
  assert.equal(tr.status().coreId, 'core-1')
  assert.equal(tr.status().role, 'primary')
  assert.equal(tr.status().restarting, 'soon')
  assert.equal(tr.status().namingAsked, true)
  assert.equal(tr.status().credentialMasking, true)

  ws1.drop(1006)
  assert.equal(tr.status().state, 'reconnecting')
  assert.equal(tr.status().coreId, undefined)
  assert.equal(tr.status().role, undefined)
  assert.equal(tr.status().restarting, undefined)
  assert.equal(tr.status().namingAsked, undefined)
  assert.equal(tr.status().credentialMasking, undefined)
  await tr.stop('user')
  assert.equal(tr.status().state, 'idle')
  assert.equal(tr.status().coreId, undefined)
  assert.equal(tr.status().role, undefined)
  assert.equal(tr.status().restarting, undefined)
  assert.equal(tr.status().via, undefined)

  // clearSession also leaves no stale handshake snapshot behind.
  FakeWS.instances = []
  const started2 = tr.start(SESSION)
  const ws2 = await until(() => FakeWS.instances[0])
  ws2.open()
  ws2.msg({
    type: 'hello_ok', core_id: 'core-2', seq: 2, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary',
    naming_asked: true, credential_masking: true,
  })
  await started2
  assert.equal(tr.status().coreId, 'core-2')
  await tr.clearSession()
  assert.equal(tr.status().state, 'idle')
  assert.equal(tr.status().coreId, undefined)
  assert.equal(tr.status().role, undefined)
  assert.equal(tr.status().restarting, undefined)
  assert.equal(tr.status().namingAsked, undefined)
  assert.equal(tr.status().credentialMasking, undefined)
  assert.equal(tr.status().via, undefined)
})

test('old generation handshake and frames cannot pollute a newer connection', async (t) => {
  FakeWS.instances = []
  const { t: tr, dir, events } = newTransport('windows')
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  const p1 = tr.start(SESSION)
  const p1Result = p1.then((v) => ({ ok: true, v }), (e) => ({ ok: false, e }))
  const ws1 = await until(() => FakeWS.instances[0])
  ws1.open()

  const p2 = tr.start(SESSION)
  const ws2 = await until(() => FakeWS.instances[1])
  assert.equal(ws1.closed, true)
  const first = await p1Result
  assert.equal(first.ok, false)
  assert.equal(first.e.code, 'cancelled')

  ws2.open()
  ws2.msg({ type: 'hello_ok', core_id: 'core-2', seq: 1, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary' })
  await p2
  const helloCount = events.hellos.length

  ws1.msg({ type: 'hello_ok', core_id: 'stale-core', seq: 99, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'local' })
  ws1.msg({ type: 'event', event: 'stale.event', payload: {}, seq: 99, ts_ms: 1 })
  ws1.drop(1006)
  await wait(20)
  assert.equal(events.hellos.length, helloCount)
  assert.equal(events.events.some((e) => e.event === 'stale.event'), false)
  assert.equal(tr.status().state, 'connected')
  assert.equal(tr.status().coreId, 'core-2')
  await tr.stop('user')
})

test('an invoke result from a previous generation is not sent on the new connection', async (t) => {
  FakeWS.instances = []
  const { t: tr, dir } = newTransport('linux')
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  let release
  const handled = new Promise((resolve) => { release = resolve })
  tr.setInvokeHandlers({
    onInvoke: async () => {
      await handled
      return { ok: true, result: { stale: true } }
    },
  })
  const started1 = tr.start(SESSION)
  const ws1 = await until(() => FakeWS.instances[0])
  ws1.open()
  ws1.msg({ type: 'hello_ok', core_id: 'core-1', seq: 1, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary' })
  await started1
  ws1.msg({ type: 'invoke', id: 'inv-1', command: 'computer.scroll', params: {} })

  const started2 = tr.start(SESSION)
  const ws2 = await until(() => FakeWS.instances[1])
  ws2.open()
  ws2.msg({ type: 'hello_ok', core_id: 'core-2', seq: 1, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary' })
  await started2
  release()
  await wait(30)
  assert.equal(ws2.jsonSent().some((f) => f.type === 'req' && f.method === 'client.invoke.result'), false)
  await tr.stop('user')
})
