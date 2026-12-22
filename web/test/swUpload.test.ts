// 干什么：public/sw.js 拦下的上传（POST /v1/files、PUT /v1/uploads）在页面没有 Noise 隧道（回 notunnel / 不应答）时照常走网络，
//         请求体原样发出去；有隧道时请求体整块交给页面。0.3.9.1 Mac 壳里的网页没有隧道，兜底拿读空的请求重发，附件一律传不上（M3）。
// 怎么跑（web/ 下）：npx rolldown test/swUpload.test.ts --file /tmp/swUpload.test.mjs --platform node && node --test /tmp/swUpload.test.mjs
// 需要：web/node_modules；不连 Core，在 node:vm 里跑 sw.js，假 clients / fetch。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import vm from 'node:vm'

const SW = readFileSync(join(process.cwd(), 'public/sw.js'), 'utf8')
const ORIGIN = 'https://familiar.example'

type Reply = 'notunnel' | 'silent' | 'tunnel'
/** 装一个 sw.js：页面按 reply 应答；fetch 记下退回网络时实际发出的请求体 */
function load(reply: Reply) {
  const handlers: Record<string, (e: any) => void> = {}
  const sent: { method: string; body: string }[] = []
  const tunneled: { method: string; path: string; body: number }[] = []
  const page = {
    id: 'p1', frameType: 'top-level',
    postMessage(m: any, transfer: any[]) {
      const port = transfer[0] as MessagePort
      tunneled.push({ method: m.method, path: m.path, body: m.body ? m.body.byteLength : -1 })
      if (reply === 'notunnel') port.postMessage({ t: 'notunnel' })
      else if (reply === 'tunnel') {
        port.postMessage({ t: 'ack' })
        port.postMessage({ t: 'head', status: 200, headers: [['content-type', 'application/json']] })
        port.postMessage({ t: 'data', b: new TextEncoder().encode('{"via":"tunnel"}') })
        port.postMessage({ t: 'end' })
      }
    },
  }
  const self: any = {
    location: { origin: ORIGIN },
    addEventListener: (k: string, f: (e: any) => void) => { handlers[k] = f },
    clients: { matchAll: async () => [page], claim: async () => {} },
    skipWaiting: () => {},
  }
  const fetch = async (r: Request) => {
    sent.push({ method: r.method, body: await r.text() }) // 已读过的请求体在这里会抛 TypeError（WebKit：disturbed or locked）
    return new Response('{"via":"network"}', { status: 200 })
  }
  vm.runInNewContext(SW, { self, fetch, setTimeout, clearTimeout, URL, Response, ReadableStream, MessageChannel, DOMException, TypeError, Set, Error, Promise })
  /** 发一个请求给 SW；它不接（没 respondWith）就返回 null */
  const dispatch = async (req: Request): Promise<Response | null> => {
    let p: Promise<Response> | null = null
    handlers.fetch({ request: req, respondWith: (x: Promise<Response>) => { p = x } })
    return p ? await p : null
  }
  return { dispatch, sent, tunneled }
}

const upload = (method = 'POST', path = '/v1/files?access_token=t') => {
  const fd = new FormData()
  fd.append('file', new File(['长文'.repeat(4000)], 'pasted-text.txt', { type: 'text/plain' }), 'pasted-text.txt')
  return method === 'POST' ? new Request(ORIGIN + path, { method, body: fd }) : new Request(ORIGIN + path, { method, body: new Uint8Array(1024).fill(7) })
}

test('页面没有隧道（notunnel）：POST /v1/files 退回网络，请求体完整发出', async () => {
  const sw = load('notunnel')
  const r = await sw.dispatch(upload())
  assert.equal(r?.status, 200)
  assert.equal(await r!.text(), '{"via":"network"}')
  assert.equal(sw.tunneled.length, 1)
  assert.ok(sw.tunneled[0].body > 24000, '先整块交给页面')
  assert.equal(sw.sent.length, 1)
  assert.equal(sw.sent[0].method, 'POST')
  assert.ok(sw.sent[0].body.includes('pasted-text.txt') && sw.sent[0].body.includes('长文长文'), '网络上发出去的是原样的 multipart')
})

test('分块续传 PUT /v1/uploads 同样：没有隧道时退回网络带上这一块', async () => {
  const sw = load('notunnel')
  const r = await sw.dispatch(upload('PUT', '/v1/uploads/ups_1?offset=0'))
  assert.equal(r?.status, 200)
  assert.equal(sw.sent[0].method, 'PUT')
  assert.equal(sw.sent[0].body.length, 1024)
})

test('页面 1.5 s 不应答：一样退回网络，不报错', async () => {
  const sw = load('silent')
  const r = await sw.dispatch(upload())
  assert.equal(r?.status, 200)
  assert.equal(sw.sent.length, 1)
  assert.ok(sw.sent[0].body.includes('pasted-text.txt'))
})

test('有隧道：走隧道，不再走网络', async () => {
  const sw = load('tunnel')
  const r = await sw.dispatch(upload())
  assert.equal(await r!.text(), '{"via":"tunnel"}')
  assert.equal(sw.sent.length, 0)
})

test('GET 没有隧道照常走网络；名单外的路径不接', async () => {
  const sw = load('notunnel')
  const r = await sw.dispatch(new Request(ORIGIN + '/v1/artifacts/a/thumb'))
  assert.equal(r?.status, 200)
  assert.deepEqual(sw.sent, [{ method: 'GET', body: '' }])
  assert.equal(await sw.dispatch(new Request(ORIGIN + '/v1/health')), null)
  assert.equal(await sw.dispatch(new Request('https://other.example/v1/files', { method: 'POST', body: 'x' })), null)
})
