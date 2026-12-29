// Exercise native reconnect and page replacement with controlled sockets and clock.
// From windows, run npm test after installing the Node dependencies.
// Requires node:test mock timers. No Electron or network connection is used.
import assert from 'node:assert/strict'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { setImmediate as flush } from 'node:timers/promises'
import { NativeCoreTransport } from '../dist/transport/native-transport.js'

const session = { base: 'https://core.invalid', node_id: 'node-1', access_token: 'old', refresh_token: 'refresh-1' }
const hello = { type: 'hello_ok', core_id: 'core-1', seq: 4, role: 'primary' }

function setup(t, platform = 'linux', refresh) {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const userData = mkdtempSync(join(tmpdir(), 'familiar-reconnect-'))
  const sockets = [], tokens = []
  class Socket {
    sent = []
    constructor() { sockets.push(this) }
    send(data) { this.sent.push(JSON.parse(data)) }
    open() { this.readyState = 1; this.onopen({}) }
    frame(data) { this.onmessage({ data: JSON.stringify(data) }) }
    close() { this.readyState = 3 }
    drop(code) { this.close(); this.onclose({ code }) }
  }
  const transport = new NativeCoreTransport({
    platform, userData, WebSocket: Socket, getWebContents: () => null,
    onState() {}, onHello() {}, onEvent() {}, onSession() {},
    fetch: async (url, init) => {
      tokens.push(JSON.parse(init.body).refresh_token)
      assert.equal(url, session.base + '/v1/auth/refresh')
      return refresh ? refresh() : Response.json({ access_token: 'new', refresh_token: 'refresh-2' })
    },
  })
  t.after(() => { transport.stopSync(); rmSync(userData, { recursive: true, force: true }) })
  async function start(binding = session) {
    const started = transport.start(binding, { role: 'reader' })
    const ws = sockets.at(-1)
    ws.open(); ws.frame(hello)
    await started
    return ws
  }
  async function reconnect(code) {
    const ws = await start()
    ws.frame({ type: 'event', event: 'sessions.updated', payload: {}, seq: 4 })
    ws.drop(1006)
    t.mock.timers.tick(1000)
    sockets[1].open()
    sockets[1].frame({ type: 'error', error: { code } })
    await flush()
  }
  return { transport, sockets, tokens, start, reconnect }
}

test('an unreachable alternate cannot hide an expired token on the first route', async (t) => {
  const { start, tokens, sockets } = setup(t)
  const ws = await start({ ...session, roster: [{ core_id: 'c', url: 'https://backup.invalid', priority: 1 }] })
  ws.drop(1006)
  t.mock.timers.tick(1000)
  sockets[1].open(); sockets[1].drop(4401)
  await flush()
  sockets[2].drop(1006)
  await flush()
  assert.deepEqual(tokens, ['refresh-1'])
  sockets[3].open()
  assert.equal(sockets[3].sent[0].access_token, 'new')
  sockets[3].frame(hello)
  await flush()
})

test('a different binding without refresh credentials cannot use the previous page’s token', async (t) => {
  const { start, tokens, sockets, transport } = setup(t)
  await start()
  const ws = await start({ ...session, base: 'https://second.invalid', refresh_token: undefined })
  ws.drop(1006)
  t.mock.timers.tick(1000)
  sockets[2].open(); sockets[2].drop(4401)
  await flush()
  assert.deepEqual(tokens, [])
  assert.equal(transport.status().error, 'needs_join')
})

test('a replacement start while refreshing prevents a late response from reconnecting the old page', async (t) => {
  let release
  const reply = new Promise((resolve) => { release = resolve })
  const { start, tokens, sockets, transport, reconnect } = setup(t, 'windows', () => reply)
  await reconnect('unauthorized')
  assert.deepEqual(tokens, ['refresh-1'])
  await start()
  release(Response.json({ access_token: 'stale', refresh_token: 'stale' }))
  await flush()
  t.mock.timers.tick(60000)
  assert.equal(sockets.length, 3)
  assert.equal(transport.status().state, 'connected')
})

for (const platform of ['windows', 'linux']) {
  test(platform + ' scheduled reconnect refreshes once and resumes the reader with the rotated token', async (t) => {
    const { transport, sockets, tokens, reconnect } = setup(t, platform)
    await reconnect('unauthorized')
    assert.deepEqual(tokens, ['refresh-1'])
    assert.equal(sockets.length, 3)
    sockets[2].open()
    assert.equal(sockets[2].sent[0].access_token, 'new')
    assert.equal(sockets[2].sent[0].connection_role, 'reader')
    assert.equal(sockets[2].sent[0].last_seq, 4)
    sockets[2].frame(hello)
    await flush()
    assert.equal(transport.status().state, 'connected')
    assert.equal(transport.status().error, undefined)
    t.mock.timers.tick(30000)
    assert.equal(sockets.length, 3)
  })
}

test('a rejected refresh stops without attempting to reuse the rejected credentials', async (t) => {
  const { transport, tokens, sockets, reconnect } = setup(t, 'linux', () => Response.json({}, { status: 401 }))
  await reconnect('unauthorized')
  t.mock.timers.tick(60000)
  assert.deepEqual(tokens, ['refresh-1'])
  assert.equal(sockets.length, 2)
  assert.equal(transport.status().state, 'idle')
  assert.equal(transport.status().error, 'needs_join')
})

test('a second handshake rejection stops after one refresh and offers rejoin', async (t) => {
  const { transport, tokens, sockets, reconnect } = setup(t)
  await reconnect('token_expired')
  assert.equal(sockets.length, 3)
  sockets[2].open(); sockets[2].drop(4401)
  await flush()
  t.mock.timers.tick(60000)
  assert.deepEqual(tokens, ['refresh-1'])
  assert.equal(sockets.length, 3)
  assert.equal(transport.status().state, 'idle')
  assert.equal(transport.status().error, 'needs_join')
})

for (const [code, error] of [['device_revoked', 'needs_join'], ['revoked', 'needs_join'], ['wrong_core', 'wrong_core'], ['device_removed', 'removed']]) {
  test(code + ' during reconnect is terminal without token refresh', async (t) => {
    const { transport, tokens, sockets, reconnect } = setup(t)
    await reconnect(code)
    t.mock.timers.tick(60000)
    assert.deepEqual(tokens, [])
    assert.equal(sockets.length, 2)
    assert.equal(transport.status().error, error)
  })
}

test('replacement start settles every old RPC and a reused id belongs only to the new socket', async (t) => {
  const { transport, start } = setup(t)
  const old = await start()
  const settled = []
  for (const id of ['a', 'b']) {
    transport.rpc(id, 'chat.stream').then(() => settled.push('resolved'), (e) => settled.push(e.code))
  }
  const current = await start()
  await flush()
  assert.deepEqual(settled, ['cancelled', 'cancelled'])
  const result = transport.rpc('a', 'core.status')
  old.frame({ type: 'res', id: 'a', ok: true, result: 'stale' })
  current.frame({ type: 'res', id: 'a', ok: true, result: 'new' })
  assert.equal(await result, 'new')
  t.mock.timers.tick(60000)
  assert.deepEqual(current.sent.map((f) => f.method), [undefined, 'core.status'])
})
