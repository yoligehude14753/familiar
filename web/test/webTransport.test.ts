// 干什么：WebTransport（CoreTransport 的浏览器实现）真实单测——request 代理、http/httpStream 的
//   stream body 与 auth:'none'、响应解码、openWs 直连 WebSocket。
// 怎么跑（web/ 下）：bash test/run_all.sh webTransport
// 需要：web/node_modules；不连 Core，用假 CoreClient / fetch / WebSocket。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { WebTransport } from '../src/lib/transport'
import { CoreClient } from '../src/lib/client'
import { fetchWidgetHtml } from '../src/lib/artifactText'
import { gzipSync } from 'node:zlib'

const g = globalThis as any

const widgetPath = '/v1/presentations/wgt_1/html'
const widgetBody = '<html>第七版年报' + '年🧾'.repeat(16500) + '</html>'

test('浏览器读取鉴权快照，地址必须是本卡的相对路径，错误与空文档不进入 iframe', async t => {
  const original = g.fetch
  const c = new CoreClient({ base: 'https://core.test', node_id: 'n', access_token: 'pat_test', roster: [] } as any)
  t.after(() => { g.fetch = original; c.destroy() })
  const controller = new AbortController()
  let calls = 0
  g.fetch = async (url: string, init: RequestInit) => {
    calls++
    assert.equal(url, 'https://core.test' + widgetPath)
    assert.equal(new Headers(init.headers).get('authorization'), 'Bearer pat_test')
    assert.equal(init.signal, controller.signal)
    return new Response(gzipSync(widgetBody))
  }
  const load = (path: string) => fetchWidgetHtml(c, 'wgt_1', path, controller.signal, false)
  for (const path of ['https://example.org' + widgetPath, '//outside.test/a', widgetPath + '?x', '/v1/presentations/wgt_2/html']) {
    await assert.rejects(load(path))
  }
  assert.equal(calls, 0)
  assert.equal(await load(widgetPath), widgetBody)
  for (const response of [new Response('private detail', { status: 503 }), new Response('')]) {
    g.fetch = async () => response
    await assert.rejects(load(widgetPath))
  }
})

for (const platform of ['windows', 'macos', 'android']) {
  test(platform + ' 原生桥声明渲染能力，凭据由壳持有，分段还原 UTF-8 和原始 gzip', async t => {
    const calls: any[] = []
    const bytes = Buffer.from(widgetBody)
    let compressed = false
    g.__PAM_NATIVE__ = { platform, transport: { protocol: 1, mode: 'native' } }
    g.webkit = { messageHandlers: { pam: { postMessage: (m: any) => {
      calls.push(m)
      if (m.type !== 'transport.http.open') return Promise.resolve({ ok: true, result: {} })
      assert.equal(m.auth, 'session')
      assert.equal(m.path, widgetPath)
      assert.equal(m.method, 'GET')
      assert.ok(!new Headers(m.headers).has('authorization'))
      if (compressed) return Promise.resolve({ status: 200, body_base64: gzipSync(widgetBody).toString('base64') })
      const [, a, b] = /^bytes=(\d+)-(\d+)$/.exec(m.headers.Range)!
      const end = Math.min(bytes.length, Number(b) + 1)
      const part = bytes.subarray(Number(a), end)
      queueMicrotask(() => {
        g.pamNative.onTransportHttp({ id: m.id, type: 'transport.http.data', data_base64: part.toString('base64') })
        g.pamNative.onTransportHttp({ id: m.id, type: 'transport.http.end', status: 206,
          headers: { 'content-range': `bytes ${a}-${end - 1}/${bytes.length}` } })
      })
      return Promise.resolve({ ok: true })
    } } } }
    const c = new CoreClient({ base: 'https://core.test', node_id: 'n', access_token: 'pat_test', roster: [] } as any)
    t.after(() => { c.destroy(); delete g.webkit; delete g.__PAM_NATIVE__ })
    c.start()
    const rendering = { supported_presentations: ['html_widget'] }
    await c.request('client.register_capabilities', { client_id: 'n', capabilities: { rendering } })
    const rpc = calls.find(m => m.method === 'client.register_capabilities')
    assert.deepEqual(rpc.params.capabilities.rendering, { ...rendering, lazy_widget_html: true })
    const load = () => fetchWidgetHtml(c, 'wgt_1', widgetPath, new AbortController().signal, true)
    assert.equal(await load(), widgetBody)
    assert.equal(calls.filter(m => m.type === 'transport.http.open').length, 3)
    compressed = true
    assert.equal(await load(), widgetBody)
  })
}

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
