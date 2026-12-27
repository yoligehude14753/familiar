// 干什么：WebTransport（CoreTransport 的浏览器实现）真实单测——request 代理、http/httpStream 的
//   stream body 与 auth:'none'、响应解码、openWs 直连 WebSocket。
// 怎么跑（web/ 下）：bash test/run_all.sh webTransport
// 需要：web/node_modules；不连 Core，用假 CoreClient / fetch / WebSocket。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { WebTransport } from '../src/lib/transport'
import { CoreClient } from '../src/lib/client'

const g = globalThis as any

test('WebTransport：request 代理、http/httpStream 保留流式 body、auth:none 不注入令牌、openWs 直连', async () => {
  const sess = { base: 'https://core.test', node_id: 'n', access_token: 'pat', refresh_token: 'r', owner_id: 'o', expires_in: 1, roster: [], saved_at: 0 }
  const t = new WebTransport(sess as any) as any
  const realClient: CoreClient = t.client
  const authCalls: any[] = []
  t.client = {
    request: async (method: string, params?: any) => ({ method, params }),
    cancel() {},
    sendBinary: () => true,
    stop() {},
    httpFetchAuth: async (path: string, init: any) => { authCalls.push({ path, init }); return new Response('auth-body', { status: 200, headers: { 'content-type': 'text/plain' } }) },
    httpUrl: (path: string, opts?: { mode?: string }) => 'https://core.test' + path + (opts?.mode === 'none' ? '' : '#access_token=pat'),
    viaRelay: () => false,
    usesRelayHttp: () => false,
    httpBase: () => 'https://core.test',
  }
  const realFetch = g.fetch
  const fetchCalls: any[] = []
  g.fetch = async (input: any, init: any) => { fetchCalls.push({ input, init }); return new Response('public', { status: 200, headers: { 'x-a': 'b' } }) }
  const realWS = g.WebSocket
  const instances: any[] = []
  try {
    // stream body must not be dropped
    const stream = new ReadableStream<Uint8Array>({ start(c) { c.enqueue(new TextEncoder().encode('chunk')); c.close() } })
    const r = await t.http('/v1/upload', { method: 'POST', body: stream, headers: { 'content-type': 'application/octet-stream' } })
    assert.equal(authCalls.length, 1)
    assert.equal(authCalls[0].path, '/v1/upload')
    assert.equal(authCalls[0].init.method, 'POST')
    assert.equal(authCalls[0].init.body, stream, 'ReadableStream body 必须保留')
    assert.equal(authCalls[0].init.headers['content-type'], 'application/octet-stream')
    assert.equal(r.status, 200)
    assert.deepEqual(r.headers, { 'content-type': 'text/plain' })
    assert.equal(await r.text(), 'auth-body')
    assert.equal(await r.json().catch(() => 'not-json'), 'not-json')
    const r2 = await t.http('/v1/upload', { method: 'POST', body: stream })
    assert.equal(await r2.bodyBase64(), btoa('auth-body'))

    // string / base64 bodies
    await t.http('/v1/x', { method: 'POST', body: 'abc' })
    assert.equal(authCalls[2].init.body, 'abc')
    await t.http('/v1/y', { method: 'POST', bodyBase64: btoa('xyz') })
    assert.equal(new TextDecoder().decode(authCalls[3].init.body), 'xyz')

    // auth:'none' honors unauthenticated browser fetch and strips Authorization
    const r3 = await t.http('/v1/public', { method: 'GET', auth: 'none', headers: { Authorization: 'Bearer stale', 'x-custom': '1' } })
    assert.equal(authCalls.length, 4, 'auth:none 不走 httpFetchAuth')
    assert.equal(fetchCalls.length, 1)
    assert.equal(fetchCalls[0].input, 'https://core.test/v1/public')
    assert.equal(fetchCalls[0].init.method, 'GET')
    assert.equal(fetchCalls[0].init.headers.Authorization, undefined)
    assert.equal(fetchCalls[0].init.headers.authorization, undefined)
    assert.equal(fetchCalls[0].init.headers['x-custom'], '1')
    assert.equal(await r3.text(), 'public')

    // httpStream chunks + progress
    g.fetch = async () => new Response(new ReadableStream({
      start(c) { const e = new TextEncoder(); c.enqueue(e.encode('he')); c.enqueue(e.encode('llo')); c.close() },
    }), { status: 200, headers: { 'content-type': 'text/plain' } })
    const got: string[] = []
    const prog: number[] = []
    const rs = await t.httpStream('/v1/stream', { auth: 'none' }, (b: Uint8Array) => got.push(new TextDecoder().decode(b)), (n: number) => prog.push(n))
    assert.equal(rs.status, 200)
    assert.equal(await rs.text(), 'hello')
    assert.equal(got.join(''), 'hello')
    assert.deepEqual(prog, [2, 5])

    // request proxy
    assert.deepEqual(await t.request('core.status', { a: 1 }), { method: 'core.status', params: { a: 1 } })

    // openWs direct WebSocket path (no tunnel)
    g.WebSocket = class {
      static OPEN = 1
      readyState = 1
      binaryType = ''
      url: string
      onmessage: any
      onclose: any
      onerror: any
      sent: any[] = []
      constructor(url: string, _protocols: string[]) { this.url = url; instances.push(this) }
      send(d: any) { this.sent.push(d) }
      close(code?: number, reason?: string) { this.onclose?.({ code: code ?? 1000, reason: reason ?? '' }) }
    }
    const ws = await t.openWs('/v1/ws', ['pam'])
    assert.equal(instances.length, 1)
    assert.equal(instances[0].url, 'wss://core.test/v1/ws')
    const msgs: any[] = []
    const closes: any[] = []
    ws.onMessage((d: any) => msgs.push(d))
    ws.onClose((c: number, why: string) => closes.push([c, why]))
    instances[0].onmessage?.({ data: 'hi' })
    assert.deepEqual(msgs, ['hi'])
    ws.send('yo')
    assert.deepEqual(instances[0].sent, ['yo'])
    ws.close(1000, 'bye')
    assert.equal(closes.length, 1)
  } finally {
    g.fetch = realFetch
    g.WebSocket = realWS
    t.stop()
    realClient.stop()
  }
})
